"""Japanese food-wholesale orders (Excel and e-mail) to order lines with product codes. No AI.

Nothing is guessed: a line that is not certain is marked 要確認 and left out of the import file.
"""
from __future__ import annotations

import csv
import datetime as dt
import difflib
import re
import unicodedata
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from pathlib import Path

import openpyxl

from .errors import DataPulseError
from .textio import read_csv

# the same unit written in Japanese, Korean or English
UNIT_GROUPS = [("ケース", "case", "케이스"), ("箱", "상자", "박스", "box", "boxes"), ("袋", "봉", "bag", "bags"),
               ("本", "병", "bottle", "bottles"), ("束", "단", "묶음", "bunch", "bunches"), ("個", "개", "pc", "pcs"),
               ("パック", "팩", "pack", "packs"), ("缶", "통", "can", "cans"), ("丁", "모"), ("포",), ("판",), ("망",)]
UNITS = "|".join(sorted((u for g in UNIT_GROUPS for u in g), key=len, reverse=True))
_LINE = re.compile(rf"^[・\-*]?\s*(?P<name>.+?)\s*[x×:]?\s*(?P<qty>\d+)\s*(?P<unit>{UNITS})$", re.I)
_DUE = re.compile(r"(\d{1,2})\s*(?:/|月|월)\s*(\d{1,2})\s*[日일]?\s*(?:에\s*)?(?:納品|着|お?届け|납품|delivery)"
                  r"|(?:deliver(?:y)?(?:\s+date)?\s*(?:by|on|:)?)\s*(\d{1,2})/(\d{1,2})", re.I)


def same_unit(written: str, product_unit: str) -> str:
    """The master's spelling of the written unit, or the written unit itself when it means something else."""
    for group in UNIT_GROUPS:
        if written.lower() in group:
            if product_unit in group:
                return product_unit
            return group[0] if group[0] == "ケース" else written
    return written


FIELDS = ["ファイル", "行", "得意先コード", "受注日", "納品日", "記載品名", "商品コード", "数量", "単位",
          "基本数量", "要確認", "候補"]


def key(name: str) -> str:
    """Width, case, spaces and hiragana/katakana do not distinguish product names."""
    text = unicodedata.normalize("NFKC", str(name)).casefold()
    text = "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in text)
    return re.sub(r"\s", "", text)


class Masters:
    def __init__(self, folder: Path, aliases: Path | None = None):
        folder = Path(folder)

        self.lang = "ko" if (folder / "상품마스터.csv").exists() else "ja"
        korean = {"商品マスタ.csv": "상품마스터.csv", "得意先マスタ.csv": "거래처마스터.csv", "過去受注.csv": "과거주문.csv"}
        columns = {"상품코드": "商品コード", "상품명": "商品名", "단위": "単位", "거래처코드": "得意先コード",
                   "거래처명": "得意先名", "수량": "数量", "규격": "規格", "단가": "単価"}

        def rows(name):
            if self.lang == "ko":
                name = korean[name]
                if name == "과거주문.csv" and not (folder / name).exists():
                    return []  # without history the fixed quantity limit applies
            path = folder / name
            if not path.exists():
                raise DataPulseError(f"Master file not found: {path}")
            found = read_csv(path, dtype=str).fillna("").rename(columns=columns).to_dict("records")
            return [{"入数": "1", **r} for r in found]

        self.products = {r["商品コード"]: r for r in rows("商品マスタ.csv")}
        self.names: dict[str, set[str]] = {}
        for code, r in self.products.items():
            self.names.setdefault(key(r["商品名"]), set()).add(code)
        other = folder / ("다국어표기.csv" if self.lang == "ko" else "多言語表記.csv")
        for extra in [p for p in (other if other.exists() else None, aliases) if p]:
            for r in read_csv(extra, dtype=str).to_dict("records"):
                if r["商品コード"] not in self.products:
                    raise DataPulseError(f"Alias points to an unknown product code: {r['商品コード']}")
                self.names.setdefault(key(r["記載品名"]), set()).add(r["商品コード"])
        customers = rows("得意先マスタ.csv")
        self.customers = {key(r["得意先名"]): r["得意先コード"] for r in customers}
        self.customer_names = {r["得意先コード"]: r["得意先名"] for r in customers}
        history: dict[tuple, list[float]] = {}
        for r in rows("過去受注.csv"):
            history.setdefault((r["得意先コード"], r["商品コード"]), []).append(float(r["数量"]))
        self.usual = {k: sorted(v)[len(v) // 2] for k, v in history.items()}

    def customer(self, text: str) -> str:
        if text.strip() in self.customer_names:  # a printed customer code
            return text.strip()
        found = {code for name, code in self.customers.items() if name in key(text)}
        return found.pop() if len(found) == 1 else ""


def _date(value) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value).strip().replace("/", "-"))
    except ValueError:
        return None


def read_email(path: Path) -> dict:
    message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    part = message.get_body(preferencelist=("plain",))
    if part is None:
        raise DataPulseError(f"{path.name}: no plain-text body")
    ordered = parsedate_to_datetime(message["Date"]).date() if message["Date"] else None
    due, lines, unread = None, [], []
    for raw in part.get_content().splitlines():
        text = unicodedata.normalize("NFKC", raw).strip()
        date_match, line = _DUE.search(text), _LINE.match(text)
        if line:
            lines.append((line["name"], int(line["qty"]), line["unit"]))
        elif date_match and ordered:
            if re.search(r"追加|キャンセル|変更|取消|取り消|추가|취소|변경|add|cancel|change", text, re.I):
                unread.append(text)  # "cancel the 12/23 delivery" also holds a date
            month, day = (int(g) for g in date_match.groups() if g)
            try:
                due = dt.date(ordered.year + (month < ordered.month), month, day)
            except ValueError:
                unread.append(text)
        elif re.search(rf"\d|{UNITS}|追加|キャンセル|変更|取消|추가|취소|변경|add|cancel|change", text, re.I):
            unread.append(text)  # may change the order, so a person has to look
    return {"customer": f"{message['Subject']} {part.get_content()}", "ordered": ordered, "due": due,
            "lines": lines, "unread": unread}


def read_excel(path: Path) -> dict:
    book = openpyxl.load_workbook(path, data_only=True, read_only=True)
    rows = [list(r) for r in book.worksheets[0].iter_rows(values_only=True)]
    book.close()
    head, columns, lines, unread = {}, None, [], []
    for row in rows:
        cells = [str(c).strip() if c is not None else "" for c in row]
        if not any(cells):
            continue
        if columns is None:
            names = {"name": ("商品", "品名", "商品名", "품명", "상품", "item", "product", "name"), "qty": ("個数", "数量", "수량", "qty", "quantity"), "unit": ("単位", "단위", "unit")}
            found = {k: next((i for i, c in enumerate(cells) if c.lower() in v), None) for k, v in names.items()}
            if None not in found.values():
                columns = found
            elif len(row) > 1:
                head[cells[0].lower()] = row[1]
            continue
        name, qty, unit = (cells[columns[k]] if columns[k] < len(cells) else "" for k in ("name", "qty", "unit"))
        qty = unicodedata.normalize("NFKC", qty)
        if name and re.fullmatch(r"\d+(\.0)?", qty):
            lines.append((name, int(float(qty)), unit))
        elif qty or not name:
            unread.append(" ".join(c for c in cells if c))
    if columns is None:
        raise DataPulseError(f"{path.name}: no header row with 商品 / 数量 / 単位")
    def first(*names):
        return next((head[n] for n in names if head.get(n)), None)

    return {"customer": str(first("店名", "상호", "customer", "shop") or ""),
            "ordered": _date(first("注文日", "주문일", "order date")),
            "due": _date(first("お届け日", "納品日", "납품일", "delivery date")), "lines": lines, "unread": unread}


READERS = {".eml": read_email, ".xlsx": read_excel}


def check_order(order: dict, masters: Masters, filename: str) -> list[dict]:
    customer = masters.customer(order["customer"])
    out = []
    for number, (written, qty, unit) in enumerate(order["lines"], 1):
        flags, name = [], written
        if name.startswith("いつもの"):
            name = name.removeprefix("いつもの")
            flags.append("過去受注参照")
        codes = {name} if name in masters.products else masters.names.get(key(name), set())
        if number in order.get("guessed", ()):
            flags.append("OCR推定")
        code = next(iter(codes)) if len(codes) == 1 else ""
        candidates, base = "", qty
        if not code:
            flags.append("商品不明")
            close = difflib.get_close_matches(key(name), list(masters.names), n=3, cutoff=0.4)
            candidates = " ".join(sorted({c for k in close for c in masters.names[k]}))
        else:
            product = masters.products[code]
            unit = same_unit(unit, product["単位"]) if unit or "pictures" not in order else product["単位"]
            if unit == "ケース":
                base = qty * int(product["入数"])
                if int(product["入数"]) <= 1:
                    flags.append("入数未設定")
            elif unit != product["単位"]:
                flags.append("単位違い")
            usual = masters.usual.get((customer, code))
            if qty <= 0 or qty >= (usual * 5 if usual else 10):
                flags.append("数量異常")
        if not customer:
            flags.append("得意先不明")
        if not order["ordered"]:
            flags.append("受注日なし")
        if not order["due"]:
            flags.append("納品日なし")
        if order["unread"]:
            flags.append("未読の行あり")
        out.append(dict(zip(FIELDS, [filename, number, customer, order["ordered"] or "", order["due"] or "",
                                     written, code, qty, unit, base, "/".join(flags), candidates])))
    return out


def convert(folder: Path, masters: Masters) -> tuple[list[dict], dict[str, str]]:
    """All supported orders in a folder. Returns (order lines, problems by file)."""
    lines, problems = [], {}
    for path in sorted(Path(folder).iterdir()):
        reader = READERS.get(path.suffix.lower())
        if reader is None:
            problems[path.name] = "未対応の形式"
            continue
        try:
            order = reader(path)
            lines += check_order(order, masters, path.name)
            if order["unread"] or not order["lines"]:
                problems[path.name] = "要確認の本文: " + (" | ".join(order["unread"]) or "注文行なし")
        except Exception as exc:  # one broken file must not stop the others
            problems[path.name] = f"読み取り失敗: {exc}"
    return lines, problems


def write_outputs(lines: list[dict], problems: dict[str, str], out: Path) -> None:
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)

    def write(name, fields, rows, encoding):
        with open(out / name, "w", encoding=encoding, newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)

    write("確認用_全行.csv", FIELDS, lines, "utf-8-sig")
    write("取込用.csv", ["ファイル", "行", "受注日", "納品日", "得意先コード", "商品コード", "基本数量"],
          [r for r in lines if not r["要確認"]], "cp932")
    write("要確認ファイル.csv", ["ファイル", "理由"],
          [{"ファイル": f, "理由": r} for f, r in problems.items()], "utf-8-sig")


def evaluate(lines: list[dict], truth_csv: Path, files: set[str]) -> dict:
    """Compare with 正解データ.csv, for the given file names (without extension)."""
    truth = {(r["注文番号"], str(r["行"])): r for r in read_csv(truth_csv, dtype=str).fillna("").to_dict("records")
             if r["注文番号"] in files}
    got = {(Path(r["ファイル"]).stem, str(r["行"])): r for r in lines if Path(r["ファイル"]).stem in files}
    result = {"正解の行数": len(truth), "自動確定_正しい": 0, "自動確定_誤り": 0, "要確認": 0, "読み落とし": 0,
              "余分な行": len(got.keys() - truth.keys())}
    for k, t in truth.items():
        row = got.get(k)
        if row is None:
            result["読み落とし"] += 1
        elif row["要確認"]:
            result["要確認"] += 1
        else:
            same = (not t["要確認"] and row["商品コード"] == t["商品コード"] and str(row["基本数量"]) == t["基本数量"]
                    and row["得意先コード"] == t["得意先コード"] and str(row["受注日"]) == t["受注日"]
                    and str(row["納品日"]) == t["納品日"])
            result["自動確定_正しい" if same else "自動確定_誤り"] += 1
    return result
