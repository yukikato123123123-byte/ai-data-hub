"""Pre-printed order forms registered on screen: read only the product code of rows where a quantity is written."""
from __future__ import annotations

import base64
import datetime as dt
import io
import json
import re
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from .orders_ocr import tesseract


def data_uri(image: Image.Image) -> str:
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


def _signature(page: Image.Image, qty_boxes: list) -> np.ndarray:
    """A small picture of what is printed, with the handwritten columns blanked."""
    blank = page.copy()
    for x0, y0, x1, y1 in qty_boxes:
        blank.paste(255, (int(x0 * page.width), int(y0 * page.height), int(x1 * page.width), int(y1 * page.height)))
    small = 255 - np.asarray(blank.resize((124, 175), Image.BOX), dtype=float)
    return small - small.mean()


def match(page: Image.Image, folder: Path) -> tuple[dict, int, int] | None:
    """(template, shift right, shift down) of the registered form that looks like this page."""
    best = (0.6, None)
    for path in sorted(Path(folder).glob("*.json")):
        template = json.loads(path.read_text(encoding="utf-8"))
        boxes = [p["qty"] for p in template["columns"]]
        wanted = _signature(Image.open(path.with_suffix(".png")), boxes)
        got = _signature(page, boxes)
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                moved = np.roll(got, (-dy, -dx), axis=(0, 1))
                score = float((moved * wanted).sum() / (np.linalg.norm(moved) * np.linalg.norm(wanted) + 1e-9))
                if score > best[0]:
                    best = (score, (template, round(dx * page.width / 124), round(dy * page.height / 175)))
    return best[1]


def _ink(cell: Image.Image) -> Image.Image | None:
    """The written part of a cell, cut tight, with any ruled line removed. None when the cell is empty."""
    dark = np.asarray(cell) < 160
    dark[dark.mean(axis=1) > 0.75, :] = False
    dark[:, dark.mean(axis=0) > 0.75] = False
    ys, xs = np.where(dark)
    if len(ys) < 25:
        return None
    crop = Image.fromarray(np.where(dark, np.asarray(cell), 255).astype(np.uint8)).crop(
        (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1))
    page = Image.new("L", (crop.width + 30, crop.height + 30), 255)
    page.paste(crop, (15, 15))
    return page.resize((page.width * 4, page.height * 4), Image.BICUBIC)


def _digits(image: Image.Image) -> str:
    """What most readings agree on. Thin pen strokes are often only read after being thickened."""
    thick = image.resize((image.width // 2, image.height // 2)).filter(ImageFilter.MinFilter(3))
    readings = [re.sub(r"\D", "", tesseract(picture, psm, "eng", digits=True))
                for picture in (thick, image) for psm in (7, 8)]
    found = [r for r in readings if r]
    return max(found, key=lambda r: (found.count(r), len(r))) if found else ""


def read_form(page: Image.Image, template: dict, dx: int, dy: int, today: dt.date | None = None) -> dict:
    """The same shape as the other order readers. An unreadable quantity stays 0, with a picture of the cell."""
    width, height = page.size

    def box(b):
        return int(b[0] * width) + dx, int(b[1] * height) + dy, int(b[2] * width) + dx, int(b[3] * height) + dy

    lines, pictures = [], []
    for pair in template["columns"]:
        cx0, cy0, cx1, cy1 = box(pair["code"])
        qx0, _, qx1, _ = box(pair["qty"])
        ruled = np.where((np.asarray(page.crop((cx0, cy0, cx1, cy1))) < 160).mean(axis=1) > 0.6)[0]
        edges = [cy0]
        for y in [*(cy0 + ruled), cy1]:
            if y - edges[-1] > 18:
                edges.append(int(y))
            elif len(edges) > 1:
                edges[-1] = int(y)
        for top, bottom in zip(edges, edges[1:]):
            # the unit printed at the right end of the quantity cell is left out
            written = _ink(page.crop((qx0 + 6, top + 5, qx0 + int((qx1 - qx0) * 0.78), bottom - 4)))
            if written is None:
                continue
            code_cell = _ink(page.crop((cx0 + 4, top + 4, cx1 - 4, bottom - 3)))
            code = _digits(code_cell) if code_cell else ""
            qty = _digits(written)
            lines.append((code or "?", int(qty) if 0 < len(qty) <= 4 else 0, ""))
            pictures.append(data_uri(page.crop((qx0, top, qx1, bottom))))
    customer = ""
    if template.get("customer"):
        area = _ink(page.crop(box(template["customer"])))
        customer = _digits(area) if area else ""
    return {"customer": customer, "ordered": today or dt.date.today(), "due": None, "lines": lines, "unread": [],
            "pictures": pictures}


def _long_lines(dark: np.ndarray, minimum: int) -> list[int]:
    """Columns of the picture that hold an unbroken run of ink at least `minimum` long."""
    run = np.zeros(dark.shape[1], dtype=int)
    best = run.copy()
    for row in dark:
        run = (run + 1) * row
        best = np.maximum(best, run)
    groups: list[list[int]] = []  # a thick line covers several neighbouring columns: one line, at its middle
    for x in np.where(best >= minimum)[0]:
        if groups and x - groups[-1][-1] <= 3:
            groups[-1].append(int(x))
        else:
            groups.append([int(x)])
    return [group[len(group) // 2] for group in groups]


def detect(page: Image.Image, codes: set[str]) -> dict | None:
    """A template for an unregistered sheet: the column that holds product codes of this master,
    with the column to its right taken as the quantity. None when no column clearly holds codes."""
    dark = np.asarray(page) < 170
    # a slightly tilted or faint ruled line still counts after being widened by a few pixels
    wide = dark | np.roll(dark, 1, axis=1) | np.roll(dark, -1, axis=1)
    lines = _long_lines(wide, int(page.height * 0.12))
    width, height = page.size
    columns = []
    for i in range(len(lines) - 2):
        x0, x1, x2 = lines[i], lines[i + 1], lines[i + 2]
        if not (50 <= x1 - x0 <= 220 and 40 <= x2 - x1 <= 260):
            continue
        ruled = np.where(dark[:, x0 + 4:x1 - 3].mean(axis=1) > 0.6)[0]
        edges: list[int] = []
        for y in ruled:
            if edges and y - edges[-1] <= 8:
                edges[-1] = int(y)
            else:
                edges.append(int(y))
        cells = [(a, b) for a, b in zip(edges, edges[1:]) if 18 < b - a < 90]
        def read(cell_edges):  # None for an empty cell, else the digits in it
            top, bottom = cell_edges
            cell = _ink(page.crop((x0 + 4, top + 3, x1 - 3, bottom - 2)))
            return None if cell is None else re.sub(r"\D", "", tesseract(cell, 7, "eng", digits=True))

        hits, tried = [], 0
        for index, edge in enumerate(cells):
            found = read(edge)
            if found is None:
                continue
            tried += 1
            if found in codes:
                hits.append(index)
                if len(hits) >= 3:
                    break
            if (tried >= 8 and len(hits) < 2) or tried >= 60:
                break
        if len(hits) >= 3:
            lengths = {len(c) for c in codes}

            def extend(start, step):  # up to the first cell holding something that is not a product code
                end = start
                for index in range(start + step, len(cells) if step > 0 else -1, step):
                    if abs(cells[index][0] - cells[index - step][0]) > 90:
                        break
                    found = read(cells[index])
                    if found is None:
                        continue
                    if len(found) not in lengths:
                        break
                    end = index
                return end

            first, last = cells[extend(hits[0], -1)][0], cells[extend(hits[-1], 1)][1]
            box = (first - 2, last + 2)
            columns.append({"code": [x0 / width, box[0] / height, x1 / width, box[1] / height],
                            "qty": [x1 / width, box[0] / height, x2 / width, box[1] / height]})
    return {"columns": columns, "customer": None} if columns else None
