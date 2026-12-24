"""Local demo: upload orders, check them beside the original, download the import CSV.

    uvicorn server.orders_demo:app --host 127.0.0.1 --port 8010

No AI and no login: keep it on 127.0.0.1.
"""
from __future__ import annotations

import base64
import csv
import datetime as dt
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

import yaml
from fastapi import FastAPI, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field
from PIL import Image

from datapulse.errors import DataPulseError
from datapulse.orders import READERS, Masters, check_order, key
from datapulse.textio import decode_text
from datapulse.orders_form import data_uri, detect, match, read_form
from datapulse.orders_ocr import tesseract
from datapulse.orders_ocr import IMAGES, load_page, read_sheet

ROOT = Path(__file__).resolve().parent.parent
MASTERS = Path(os.getenv("ORDERS_MASTERS", ROOT / "demo_data" / "master"))
ALIASES = Path(os.getenv("ORDERS_ALIASES", ROOT / "demo_data" / "aliases.csv"))
MASTERS_KO = Path(os.getenv("ORDERS_MASTERS_KO", ROOT / "demo_data" / "master_ko"))


FORMS = Path(os.getenv("ORDERS_FORMS", ROOT / "demo_data" / "forms"))
MASTERS_FORM = Path(os.getenv("ORDERS_MASTERS_FORM", ROOT / "demo_data" / "master_form"))


def read_unregistered(page, filename: str):
    """(data set, order, lines) for a printed sheet whose product codes are in one of the masters, else None."""
    for data in ("form", "ja", "ko"):
        if not files(data)[0].exists():
            continue
        m = masters(data)
        template = detect(page, set(m.products))
        if not template:
            continue
        order = read_form(page, template, 0, 0)
        # the customer is printed above the table, as a code or a name
        heading = tesseract(page.crop((0, 0, page.width, int(page.height * 0.2))), 3, "kor" if data == "ko" else "jpn")
        numbers = [n for n in re.findall(r"\d{3,}", heading) if n in m.customer_names]
        order["customer"] = numbers[0] if numbers else re.sub(r"\s", "", heading)
        lines = check_order(order, m, filename)
        for line, picture in zip(lines, order["pictures"]):
            line["画像"] = picture
            reasons = [*line["要確認"].split("/"), "自動検出", "" if line["数量"] else "数量を入力"]
            line["要確認"] = "/".join(dict.fromkeys(r for r in reasons if r))
        return data, order, lines
    return None


def files(data: str) -> tuple[Path, Path]:
    """(master folder, learned spellings) for the Japanese or the Korean order data."""
    if data == "ko":
        return MASTERS_KO, ALIASES.with_name(f"{ALIASES.stem}_ko{ALIASES.suffix}")
    if data == "form":
        return MASTERS_FORM, ALIASES.with_name(f"{ALIASES.stem}_form{ALIASES.suffix}")
    return MASTERS, ALIASES
MAX_BYTES = 10 * 1024 * 1024
COLUMNS = Path(os.getenv("ORDERS_COLUMNS", ROOT / "demo_data" / "columns.yml"))


HISTORY = Path(os.getenv("ORDERS_HISTORY", ROOT / "demo_data" / "history.db"))
MASTER_FILES = {"form": {"products": ("商品マスタ.csv", ["商品コード", "商品名", "単位"]),
                         "customers": ("得意先マスタ.csv", ["得意先コード", "得意先名"])},
                "ja": {"products": ("商品マスタ.csv", ["商品コード", "商品名", "単位"]),
                       "customers": ("得意先マスタ.csv", ["得意先コード", "得意先名"])},
                "ko": {"products": ("상품마스터.csv", ["상품코드", "상품명", "단위"]),
                       "customers": ("거래처마스터.csv", ["거래처코드", "거래처명"])}}


def history() -> sqlite3.Connection:
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(HISTORY, timeout=10)
    db.execute("CREATE TABLE IF NOT EXISTS export (id INTEGER PRIMARY KEY, at TEXT, data TEXT, files TEXT,"
               " customers TEXT, lines INTEGER, csv BLOB)")
    db.execute("CREATE TABLE IF NOT EXISTS sent (export_id INTEGER, line TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS draft (id INTEGER PRIMARY KEY, body TEXT)")
    return db


def extra_columns() -> list[dict]:
    """The company's own columns, read on every request so that edits show after a page reload."""
    if not COLUMNS.exists():
        return []
    try:
        columns = (yaml.safe_load(COLUMNS.read_text(encoding="utf-8-sig")) or {}).get("columns") or []
        for c in columns:
            if c["from"] not in ("master", "amount", "input") or not c["key"] or not c["label"]["ja"]:
                raise ValueError(c)
            if c["from"] == "master" and not c["field"]:
                raise ValueError(c)
    except (yaml.YAMLError, KeyError, TypeError, ValueError, AttributeError) as exc:
        raise HTTPException(400, "列設定ファイル(columns.yml)に誤りがあります") from exc
    return columns


def cell(column: dict, product: dict, base: int, typed: dict) -> str:
    if column["from"] == "master":
        value = str(product.get(column["field"], ""))
    elif column["from"] == "amount":
        try:
            value = f"{float(product.get('単価', '')) * base:.0f}"
        except ValueError:
            value = ""
    else:
        value = str(typed.get(column["key"], ""))
    # a spreadsheet would run text that starts like a formula
    return "'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value

app = FastAPI(title="受注読み取りデモ")


def masters(data: str = "ja") -> Masters:
    folder, aliases = files(data)
    return Masters(folder, aliases if aliases.exists() else None)


def preview(path: Path) -> dict:
    if path.suffix.lower() in IMAGES:
        buffer = io.BytesIO()
        load_page(path).save(buffer, "PNG")
        return {"image": "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()}
    if path.suffix.lower() == ".eml":
        from email import policy
        from email.parser import BytesParser

        message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        return {"text": f"件名: {message['Subject']}\n\n{message.get_body(('plain',)).get_content()}"}
    import openpyxl

    book = openpyxl.load_workbook(path, data_only=True, read_only=True)
    text = "\n".join("　".join(str(c) for c in row if c is not None)
                     for row in book.worksheets[0].iter_rows(values_only=True))
    book.close()
    return {"text": text}


STANDARD = [
    {"key": "spec", "from": "master", "field": "規格", "label": {"ja": "規格", "en": "Spec", "ko": "규격"}},
    {"key": "price", "from": "master", "field": "単価", "label": {"ja": "単価", "en": "Unit price", "ko": "단가"}},
    {"key": "amount", "from": "amount", "label": {"ja": "金額", "en": "Amount", "ko": "금액"}},
    {"key": "memo", "from": "input", "label": {"ja": "メモ", "en": "Memo", "ko": "메모"}},
]


class Column(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9_]{1,40}$")
    source: str = Field(alias="from", pattern=r"^(master|amount|input)$")
    field: str = ""
    label: dict[str, str]
    show: bool = True
    csv: bool = True


@app.get("/api/columns")
def get_columns():
    """Every column for the settings screen. A standard one that was removed is offered again, switched off."""
    columns = [{"show": True, "csv": True, **c} for c in extra_columns()]
    keys = {c["key"] for c in columns}
    return columns + [{**c, "show": False, "csv": False} for c in STANDARD if c["key"] not in keys]


@app.post("/api/columns")
def save_columns(columns: list[Column]):
    if len(columns) > 20 or len({c.key for c in columns}) != len(columns):
        raise HTTPException(400, "列の数または名前を確認してください")
    saved = []
    for c in columns:
        label = {k: v.strip()[:30].lstrip("=+-@") for k, v in c.label.items()}
        if not label.get("ja") or (c.source == "master" and not c.field):
            raise HTTPException(400, "列の数または名前を確認してください")
        saved.append({"key": c.key, "from": c.source, **({"field": c.field} if c.field else {}),
                      "label": label, "show": c.show, "csv": c.csv})
    COLUMNS.parent.mkdir(parents=True, exist_ok=True)
    temporary = COLUMNS.with_suffix(".tmp")
    temporary.write_text(yaml.safe_dump({"columns": saved}, allow_unicode=True, sort_keys=False), encoding="utf-8")
    temporary.replace(COLUMNS)
    return {"saved": len(saved)}


@app.get("/api/masters")
def get_masters(data: str = "ja"):
    m = masters(data)
    return {"products": [{"code": c, "name": r["商品名"], "unit": r["単位"], "fields": r} for c, r in m.products.items()],
            "columns": extra_columns(), "customers": [{"code": c, "name": n} for c, n in m.customer_names.items()],
            "units": sorted({r["単位"] for r in m.products.values()} | ({"ケース"} if m.lang == "ja" else set()))}


@app.get("/api/aliases")
def get_aliases(data: str = "ja"):
    """The spellings learned from confirmed corrections."""
    aliases = files(data)[1]
    if not aliases.exists():
        return []
    products = masters(data).products
    with open(aliases, encoding="utf-8-sig", newline="") as handle:
        return [{"written": r["記載品名"], "code": r["商品コード"], "name": products.get(r["商品コード"], {}).get("商品名", "?")}
                for r in csv.DictReader(handle)]


@app.post("/api/read")
def read(file: UploadFile, data_set: str = Form("auto")):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in READERS and suffix not in IMAGES:
        raise HTTPException(400, "対応形式: xlsx, eml, pdf, png, jpg")
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(400, "ファイルが大きすぎます（10MBまで）")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / f"upload{suffix}"
        path.write_bytes(data)
        try:
            registered = None
            if suffix in IMAGES:
                page_image = load_page(path)
                registered = match(page_image, FORMS)
            if registered:
                template, dx, dy = registered
                data = template["data"]
                order = read_form(page_image, template, dx, dy)
                m = masters(data)
                lines = check_order(order, m, Path(file.filename).name)
                for line, picture in zip(lines, order["pictures"]):
                    line["画像"] = picture
                    if not line["数量"]:
                        line["要確認"] = "/".join(dict.fromkeys([*line["要確認"].split("/"), "数量を入力"])).strip("/")
                shown = preview(path)
            else:
                found = []
                for name in (["ja", "ko"] if data_set == "auto" else [data_set]):
                    if not files(name)[0].exists():
                        continue
                    m = masters(name)
                    order = read_sheet(path, m) if suffix in IMAGES else READERS[suffix](path)
                    lines = check_order(order, m, Path(file.filename).name)
                    score = 2 * bool(m.customer(order["customer"])) + sum(bool(x["商品コード"]) for x in lines) / max(len(lines), 1)
                    found.append((score, name, order, lines))
                    if score >= 3:  # customer and every product known: no need to try the other company
                        break
                _, data, order, lines = max(found, key=lambda x: x[0])
                shown = preview(path)
        except DataPulseError as exc:
            if suffix not in IMAGES:
                raise HTTPException(400, str(exc)) from exc
            # an unknown picture can still be typed in beside the original
            data, lines, order = "ja", [], {"unread": [str(exc)]}
            try:
                found = read_unregistered(load_page(path), Path(file.filename).name)
                if found:
                    data, order, lines = found
                shown = preview(path)
            except Exception as again:
                raise HTTPException(400, str(exc)) from again
        except Exception as exc:
            raise HTTPException(400, f"読み取りに失敗しました: {type(exc).__name__}") from exc
    for line in lines:
        line["受注日"], line["納品日"] = str(line["受注日"]), str(line["納品日"])
    draft = {"name": Path(file.filename).name, "data": data, "lines": lines, "unread": order["unread"], "preview": shown}
    with closing(history()) as db, db:
        draft_id = db.execute("INSERT INTO draft (body) VALUES (?)", (json.dumps(draft, ensure_ascii=False),)).lastrowid
    return {"id": draft_id, **draft}


@app.get("/api/drafts")
def list_drafts():
    """Unfinished work, so that reloading the page loses nothing."""
    with closing(history()) as db:
        return [{"id": i, **json.loads(body)} for i, body in db.execute("SELECT id, body FROM draft ORDER BY id")]


class Draft(BaseModel):
    lines: list[dict]
    data: str | None = None


@app.put("/api/drafts/{number}")
def save_draft(number: int, draft: Draft):
    with closing(history()) as db, db:
        row = db.execute("SELECT body FROM draft WHERE id = ?", (number,)).fetchone()
        if not row or len(draft.lines) > 500:
            raise HTTPException(404, "作業データがありません")
        body = {**json.loads(row[0]), "lines": draft.lines}
        if draft.data in MASTER_FILES:
            body["data"] = draft.data
        db.execute("UPDATE draft SET body = ? WHERE id = ?", (json.dumps(body, ensure_ascii=False), number))
    return {"saved": True}


class Merge(BaseModel):
    ids: list[int] = Field(min_length=2, max_length=10)


# header value of a line -> the reason shown while it is missing
HEADER = {"得意先コード": "得意先不明", "受注日": "受注日なし", "納品日": "納品日なし"}


@app.post("/api/drafts/merge")
def merge_drafts(merge: Merge):
    """Several files that are one order (two photos of a sheet, a later addition) become one draft."""
    with closing(history()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        parts = []
        for number in dict.fromkeys(merge.ids):
            row = db.execute("SELECT body FROM draft WHERE id = ?", (number,)).fetchone()
            if not row:
                raise HTTPException(404, "作業データがありません")
            parts.append(json.loads(row[0]))
        if len(parts) < 2 or len({p["data"] for p in parts}) > 1:
            raise HTTPException(400, "会社が違う注文はまとめられません")
        lines = [dict(line) for p in parts for line in p["lines"]]
        shared = {}
        for name in ("得意先コード", "納品日", "受注日"):
            values = sorted({line[name] for line in lines if line[name]})
            if len(values) > 1 and name != "受注日":  # an addition may well be sent a day later
                raise HTTPException(400, "得意先か納品日が違うため、まとめられません")
            shared[name] = values[-1] if values else ""
        for line in lines:  # a second page often has no heading of its own
            reasons = [r for r in line["要確認"].split("/") if r]
            for name, reason in HEADER.items():
                if shared[name]:
                    line[name] = line[name] or shared[name]
                    reasons = [r for r in reasons if r != reason]
            line["要確認"], line["ok"] = "/".join(reasons), False
        body = {"name": " + ".join(p["name"] for p in parts)[:120], "data": parts[0]["data"], "lines": lines,
                "unread": [u for p in parts for u in p["unread"]],
                "preview": {"parts": [{"name": p["name"], "preview": p["preview"]} for p in parts]}, "originals": parts}
        number = db.execute("INSERT INTO draft (body) VALUES (?)", (json.dumps(body, ensure_ascii=False),)).lastrowid
        db.executemany("DELETE FROM draft WHERE id = ?", [(n,) for n in merge.ids])
    return {"id": number, **body}


@app.post("/api/drafts/{number}/split")
def split_draft(number: int):
    """Back to the files as they were before merging."""
    with closing(history()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT body FROM draft WHERE id = ?", (number,)).fetchone()
        originals = json.loads(row[0]).get("originals") if row else None
        if not originals:
            raise HTTPException(404, "作業データがありません")
        restored = [{"id": db.execute("INSERT INTO draft (body) VALUES (?)",
                                      (json.dumps(p, ensure_ascii=False),)).lastrowid, **p} for p in originals]
        db.execute("DELETE FROM draft WHERE id = ?", (number,))
    return restored


@app.delete("/api/drafts/{number}")
def delete_draft(number: int):
    with closing(history()) as db, db:
        db.execute("DELETE FROM draft WHERE id = ?", (number,))
    return {"deleted": True}


class Line(BaseModel):
    file: str
    customer: str
    ordered: dt.date
    due: dt.date
    written: str = ""
    code: str
    qty: int
    unit: str
    extra: dict[str, str] = {}


@app.post("/api/export")
def export(lines: list[Line], data: str = "ja", force: bool = False):
    """Only lines a person confirmed are sent here. They are validated again, and new spellings are learned."""
    m = masters(data)
    aliases = files(data)[1]
    if not lines:
        raise HTTPException(400, "確認済みの行がありません")
    columns = [c for c in extra_columns() if c.get("csv", True)]
    out, learned = [], {}
    for number, line in enumerate(lines, 1):
        product = m.products.get(line.code)
        if not product or line.customer not in m.customers.values() or line.qty <= 0:
            raise HTTPException(400, f"{number}行目: 得意先・商品・数量を確認してください")
        if line.unit == "ケース" and int(product["入数"]) > 1:
            base = line.qty * int(product["入数"])
        elif line.unit == product["単位"]:
            base = line.qty
        else:
            raise HTTPException(400, f"{number}行目: {product['商品名']}の単位は{product['単位']}です")
        if data != "ko":
            for c in columns:
                try:
                    cell(c, product, base, line.extra).encode("cp932")
                except UnicodeEncodeError as exc:
                    raise HTTPException(400, f"{number}行目: Shift-JISのCSVに使えない文字があります") from exc
        out.append([line.file, line.ordered, line.due, line.customer, line.code, base,
                    *(cell(c, product, base, line.extra) for c in columns)])
        written = line.written.removeprefix("いつもの")
        if written and m.names.get(key(written)) != {line.code}:
            learned[key(written)] = (written, line.code)
    text = io.StringIO()
    writer = csv.writer(text)
    header = (["파일", "주문일", "납품일", "거래처코드", "상품코드", "수량"] if data == "ko" else
              ["ファイル", "受注日", "納品日", "得意先コード", "商品コード", "基本数量"])
    language = "ko" if data == "ko" else "ja"
    if data != "ko":
        try:
            "".join(c["label"]["ja"] for c in columns).encode("cp932")
        except UnicodeEncodeError as exc:
            raise HTTPException(400, "列名にShift-JISで使えない文字があります") from exc
    writer.writerow(header + [c["label"].get(language, c["label"]["ja"]) for c in columns])
    writer.writerows(out)
    content = text.getvalue().encode("utf-8-sig" if data == "ko" else "cp932", errors="replace")
    # the same order for the same customer and day counts as already sent, whatever file it came from
    keys = [f"{data}|{r[3]}|{r[1]}|{r[2]}|{r[4]}" for r in out]
    with closing(history()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        repeated = sum(1 for k in keys if db.execute("SELECT 1 FROM sent WHERE line = ?", (k,)).fetchone())
        if repeated and not force:
            raise HTTPException(409, f"出力済みの注文と同じ行が{repeated}行あります")
        number = db.execute("INSERT INTO export (at, data, files, customers, lines, csv) VALUES (?, ?, ?, ?, ?, ?)",
                            (dt.datetime.now().strftime("%Y-%m-%d %H:%M"), data,
                             ", ".join(sorted({x.file for x in lines})),
                             ", ".join(sorted({m.customer_names[x.customer] for x in lines})), len(out), content)).lastrowid
        db.executemany("INSERT INTO sent VALUES (?, ?)", [(number, k) for k in keys])
    if learned:
        rows = {}
        if aliases.exists():
            with open(aliases, encoding="utf-8-sig", newline="") as handle:
                rows = {key(r["記載品名"]): (r["記載品名"], r["商品コード"]) for r in csv.DictReader(handle)}
        rows.update(learned)
        aliases.parent.mkdir(parents=True, exist_ok=True)
        with open(aliases, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["記載品名", "商品コード"])
            writer.writerows(rows.values())
    return Response(content, media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=orders.csv"})


@app.get("/api/history")
def list_history():
    with closing(history()) as db:
        rows = db.execute("SELECT id, at, data, files, customers, lines FROM export ORDER BY id DESC LIMIT 200").fetchall()
    return [dict(zip(("id", "at", "data", "files", "customers", "lines"), r)) for r in rows]


@app.get("/api/history/{number}")
def download_again(number: int):
    with closing(history()) as db:
        row = db.execute("SELECT csv FROM export WHERE id = ?", (number,)).fetchone()
    if not row:
        raise HTTPException(404, "履歴がありません")
    return Response(row[0], media_type="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=orders_{number}.csv"})


def master_file(kind: str, data: str) -> tuple[Path, list[str]]:
    if kind not in ("products", "customers") or data not in MASTER_FILES:
        raise HTTPException(404, "マスタがありません")
    name, required = MASTER_FILES[data][kind]
    return files(data)[0] / name, required


@app.get("/api/master/{kind}")
def download_master(kind: str, data: str = "ja"):
    path = master_file(kind, data)[0]
    if not path.exists():
        raise HTTPException(404, "マスタがありません")
    return Response(path.read_bytes(), media_type="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={kind}_{data}.csv"})


@app.post("/api/master/{kind}")
def upload_master(kind: str, file: UploadFile, data: str = "ja"):
    """Replace one master file, only if the whole new file is usable. The old one is kept as .bak."""
    path, required = master_file(kind, data)
    content = file.file.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise HTTPException(400, "ファイルが大きすぎます（10MBまで）")
    try:
        rows = list(csv.DictReader(io.StringIO(decode_text(content))))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise HTTPException(400, "CSVを読めません（UTF-8 または Shift-JIS）") from exc
    if not rows or any(not (r.get(c) or "").strip() for r in rows for c in required):
        raise HTTPException(400, "必要な列がないか、空欄があります: " + ", ".join(required))
    if len({r[required[0]] for r in rows}) != len(rows):
        raise HTTPException(400, "コードが重複しています")
    if any(r.get("入数") is not None and not (r["入数"] or "").isdigit() for r in rows):
        raise HTTPException(400, "入数は整数にしてください")
    if path.exists():
        shutil.copyfile(path, path.with_name(path.name + ".bak"))
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(content)
    temporary.replace(path)
    return {"rows": len(rows)}


class Form_(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    data: str = Field(pattern="^(ja|ko|form)$")
    image: str = Field(max_length=15_000_000)
    columns: list[dict[str, list[float]]] = Field(min_length=1, max_length=4)
    customer: list[float] | None = None


@app.post("/api/forms/page")
def form_page(file: UploadFile):
    """The straightened picture on which the columns are drawn."""
    suffix = Path(file.filename or "").suffix.lower()
    content = file.file.read(MAX_BYTES + 1)
    if suffix not in IMAGES or len(content) > MAX_BYTES:
        raise HTTPException(400, "対応形式: pdf, png, jpg（10MBまで）")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / f"form{suffix}"
        path.write_bytes(content)
        try:
            return {"image": data_uri(load_page(path))}
        except Exception as exc:
            raise HTTPException(400, f"読み取りに失敗しました: {type(exc).__name__}") from exc


@app.get("/api/forms")
def list_forms():
    return [{"id": p.stem, "name": json.loads(p.read_text(encoding="utf-8"))["name"]} for p in sorted(FORMS.glob("*.json"))]


@app.post("/api/forms")
def save_form(form: Form_):
    boxes = [b for pair in form.columns for b in (pair.get("code"), pair.get("qty"))] + ([form.customer] if form.customer else [])
    if any(not b or len(b) != 4 or not (0 <= b[0] < b[2] <= 1 and 0 <= b[1] < b[3] <= 1) for b in boxes):
        raise HTTPException(400, "列の指定が正しくありません")
    try:
        picture = Image.open(io.BytesIO(base64.b64decode(form.image.split(",", 1)[1]))).convert("L")
    except Exception as exc:
        raise HTTPException(400, "列の指定が正しくありません") from exc
    FORMS.mkdir(parents=True, exist_ok=True)
    number = dt.datetime.now().strftime("%Y%m%d%H%M%S%f")
    picture.save(FORMS / f"{number}.png")
    (FORMS / f"{number}.json").write_text(json.dumps(form.model_dump(exclude={"image"}), ensure_ascii=False), encoding="utf-8")
    return {"id": number}


@app.delete("/api/forms/{number}")
def delete_form(number: str):
    if not number.isdigit():
        raise HTTPException(404, "様式がありません")
    for suffix in (".json", ".png"):
        (FORMS / f"{number}{suffix}").unlink(missing_ok=True)
    return {"deleted": True}


@app.get("/", response_class=HTMLResponse)
def page():
    return (Path(__file__).parent / "orders_demo.html").read_text(encoding="utf-8")
