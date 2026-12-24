"""Free, local OCR (Tesseract) for printed order sheets drawn as a ruled table: 品名 | 規格 | 数量 | 単位.

It only handles that layout. Nothing leaves the machine. Every result has to be confirmed by a person.
"""
from __future__ import annotations

import datetime as dt
import difflib
import io
import os
import re
import shutil
import subprocess
import unicodedata
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from .errors import DataPulseError
from .orders import UNITS, Masters, key

IMAGES = (".png", ".jpg", ".jpeg", ".pdf")


def _cut_out_paper(image: Image.Image) -> Image.Image:
    """A photo of a sheet on a darker desk: level it and cut the desk away. Scans are returned unchanged."""
    pixels = np.asarray(image)
    edge = np.concatenate([pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]])
    if np.median(edge) > 150:
        return image
    paper = image.point(lambda v: 255 if v > 140 else 0)
    small = paper.resize((paper.width // 4, paper.height // 4))

    def area(angle):  # the bounding box of the sheet is smallest when it is level
        box = small.rotate(angle, expand=True).point(lambda v: 255 if v > 128 else 0).getbbox()
        return (box[2] - box[0]) * (box[3] - box[1]) if box else float("inf")

    angle = float(min(np.arange(-8, 8.01, 0.2), key=area))
    level = image.rotate(angle, expand=True, fillcolor=0, resample=Image.BICUBIC)
    box = level.point(lambda v: 255 if v > 140 else 0).getbbox()
    if not box:
        return image
    level = level.crop(box)
    inset = level.width // 100
    return level.crop((inset, inset, level.width - inset, level.height - inset))


def load_page(path: Path) -> Image.Image:
    """The first page as a straightened greyscale image 1240 pixels wide."""
    if path.suffix.lower() == ".pdf":
        import pypdfium2

        document = pypdfium2.PdfDocument(path)
        if len(document) != 1:
            raise DataPulseError("PDFは1ページのみ対応しています")
        image = document[0].render(scale=150 / 72).to_pil()
        document.close()
    else:
        image = Image.open(path)
    image = image.convert("L")
    image = _cut_out_paper(image)
    histogram = image.histogram()
    if sum(histogram[20:235]) < 0.001 * image.width * image.height:  # black-and-white scan: remove specks
        image = image.filter(ImageFilter.MedianFilter(3))
    image = image.resize((1240, round(image.height * 1240 / image.width)))
    small = image.resize((620, image.height // 2)).point(lambda v: 255 if v < 160 else 0)

    def sharpness(angle):  # ruled lines are sharpest in the row profile when the page is level
        return np.var(np.asarray(small.rotate(angle), dtype=float).sum(axis=1))

    angle = max(np.arange(-3, 3.01, 0.2), key=sharpness)
    return image.rotate(float(angle), fillcolor=255, resample=Image.BICUBIC)


def tesseract(image: Image.Image, psm: int, lang: str = "jpn", digits: bool = False) -> str:
    command = os.getenv("TESSERACT_CMD") or shutil.which("tesseract")
    if not command or not (os.path.isfile(command) or shutil.which(command)):
        raise DataPulseError("Tesseractが見つかりません。インストールするか TESSERACT_CMD を指定してください")
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    args = [command, "-", "-", "-l", lang, "--psm", str(psm)]
    if digits:
        args += ["-c", "tessedit_char_whitelist=0123456789"]
    done = subprocess.run(args, input=buffer.getvalue(), capture_output=True, timeout=120)
    text = done.stdout.decode("utf-8", errors="replace").strip()
    if done.returncode and not text:
        raise DataPulseError(f"OCRに失敗しました: {done.stderr.decode('utf-8', errors='replace')[-200:]}")
    return unicodedata.normalize("NFKC", text)


def _installed() -> set[str]:
    command = os.getenv("TESSERACT_CMD") or shutil.which("tesseract")
    try:
        done = subprocess.run([command, "--list-langs"], capture_output=True, timeout=30)
    except (OSError, TypeError, subprocess.SubprocessError):
        return set()  # the first real OCR call reports what is wrong
    return set(done.stdout.decode(errors="replace").split())


def _positions(ink: np.ndarray, axis: int, fraction: float) -> list[int]:
    found: list[int] = []
    for index in np.where(ink.mean(axis=axis) > fraction)[0]:
        if not found or index - found[-1] > 6:
            found.append(int(index))
    return found


def _digits(cell: Image.Image) -> tuple[bool, str]:
    """(is anything written, the number read)."""
    ys, xs = np.where(np.asarray(cell) < 160)
    if len(ys) < 40:
        return False, ""
    crop = cell.crop((xs.min(), ys.min(), xs.max() + 1, ys.max() + 1))
    page = Image.new("L", (crop.width + 30, crop.height + 30), 255)
    page.paste(crop, (15, 15))
    return True, tesseract(page.resize((page.width * 3, page.height * 3)), 8, "eng", digits=True)


def _unit(cell: Image.Image, languages: tuple) -> str:
    """A unit is usually one character, which OCR reads best cut tight to its ink."""
    ys, xs = np.where(np.asarray(cell) < 160)
    if len(ys) < 20:
        return ""
    crop = cell.crop((xs.min(), ys.min(), xs.max() + 1, ys.max() + 1))
    page = Image.new("L", (crop.width + 24, crop.height + 24), 255)
    page.paste(crop, (12, 12))
    page = page.resize((page.width * 4, page.height * 4), Image.BICUBIC)
    for language in languages:
        for psm in (10, 8, 7):
            found = re.search(UNITS, re.sub(r"\s", "", tesseract(page, psm, language)), re.I)
            if found:
                return found.group()
    return ""


def _date(text: str, label: str, today: dt.date) -> dt.date | None:
    match = re.search(label + r"\D{0,3}(\d{1,2})[月월/](\d{1,2})[日일]?", text)
    if not match:
        return None
    month, day = map(int, match.groups())
    years = (today.year - 1, today.year, today.year + 1)
    try:
        return min((dt.date(y, month, day) for y in years), key=lambda d: abs((d - today).days))
    except ValueError:
        return None


def read_sheet(path: Path, masters: Masters, today: dt.date | None = None) -> dict:
    """The same shape as the Excel and e-mail readers in `orders`."""
    today = today or dt.date.today()
    # The sheet's main language first. Others only when that finds nothing known: reading all
    # three at once is much less accurate.
    lang, second = ("kor", "jpn") if masters.lang == "ko" else ("jpn", "kor")
    installed = _installed()
    others = tuple(x for x in (second, "eng") if not installed or x in installed)  # a missing extra language is skipped
    image = load_page(path)
    ink = np.asarray(image) < 160
    rows = _positions(ink, 1, 0.55)
    if len(rows) < 3:
        raise DataPulseError("表が見つかりません（罫線のある注文書のみ対応）")
    columns = _positions(ink[rows[0]:rows[-1]], 0, 0.6)
    if len(columns) != 5:
        raise DataPulseError("対応していない様式です（品名・規格・数量・単位の4列が必要）")
    top_part = image.crop((0, 0, image.width, rows[0] - 4))
    header = re.sub(r"[ \t]", "", tesseract(top_part, 6, lang))

    lines, unread, guessed = [], [], set()
    for top, bottom in zip(rows[1:], rows[2:]):
        def cell(i):
            return image.crop((columns[i] + 6, top + 5, columns[i + 1] - 5, bottom - 4))

        written_something, qty = _digits(cell(2))
        if not written_something:
            continue  # a printed item that was not ordered
        name_cell = cell(0)
        big = name_cell.resize((name_cell.width * 2, name_cell.height * 2))
        readings = []
        for language in (lang, *others):
            readings.append(re.sub(r"\s", "", tesseract(big, 7, language)))
            if key(readings[-1]) in masters.names:
                name = readings[-1]
                break
        else:
            name = readings[0]
            for reading in readings:
                close = difflib.get_close_matches(key(reading), list(masters.names), n=1, cutoff=0.6)
                if close and len(masters.names[close[0]]) == 1:
                    name = masters.products[next(iter(masters.names[close[0]]))]["商品名"]
                    guessed.add(len(lines) + 1)
                    break
        unit = _unit(cell(3).crop((0, 0, 110, bottom - top - 9)), (lang, *others))
        lines.append((name, int(qty) if qty else 0, unit))
    found, first_header = {}, header
    patterns = {"customer": r"(?:貴店名|상호|Customer)[:・;.]?(.*?)(?:様|귀하|$)", "ordered": "(?:注文日|주문일|Orderdate)",
                "due": "(?:納品希望日|납품희망일|Deliverydate)"}
    for language in (None, *others):
        if language:
            header = re.sub(r"[ \t]", "", tesseract(top_part, 6, language))
        customer = re.search(patterns["customer"], header, re.I | re.M)
        if customer and masters.customer(customer.group(1)):
            found.setdefault("customer", customer.group(1))
        for name in ("ordered", "due"):
            date = _date(header, patterns[name], today)
            if date:
                found.setdefault(name, date)
        if len(found) == 3:
            break
    return {"customer": found.get("customer", first_header), "ordered": found.get("ordered"), "due": found.get("due"),
            "lines": lines, "unread": unread, "guessed": guessed}
