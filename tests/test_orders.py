import datetime as dt
from email.message import EmailMessage

import openpyxl
import pytest

from datapulse.orders import Masters, convert, write_outputs


@pytest.fixture
def masters(tmp_path):
    folder = tmp_path / "master"
    folder.mkdir()
    for name, text in {
        "商品マスタ.csv": "商品コード,商品名,単位,入数\n001,トマト,箱,1\n002,しめじ,袋,30\n",
        "得意先マスタ.csv": "得意先コード,得意先名\nC1,食堂テスト\n",
        "過去受注.csv": "得意先コード,商品コード,数量\nC1,001,2\n",
    }.items():
        (folder / name).write_text(text, encoding="cp932")
    return Masters(folder)


def email(folder, body, subject="注文（食堂テスト）"):
    folder.mkdir(exist_ok=True)
    message = EmailMessage()
    message["Subject"], message["Date"] = subject, "Thu, 31 Dec 2026 17:00:00 +0900"
    message.set_content(body, charset="utf-8")
    (folder / "a.eml").write_bytes(bytes(message))
    return folder


def test_email_lines_case_units_and_new_year(tmp_path, masters):
    lines, problems = convert(email(tmp_path / "in", "1/2納品でお願いします。\nとまと　２箱\nしめじ 1ケース\n"), masters)
    assert [(r["商品コード"], r["基本数量"], r["要確認"]) for r in lines] == [("001", 2, ""), ("002", 30, "")]
    assert lines[0]["納品日"] == dt.date(2027, 1, 2) and not problems


@pytest.mark.parametrize("body,flag", [
    ("1/2納品\nトマト 20箱", "数量異常"),
    ("1/2納品\nパクチー 1袋", "商品不明"),
    ("1/2納品\nいつものトマト 2箱", "過去受注参照"),
    ("次の便で\nトマト 2箱", "納品日なし"),
    ("1/2納品\nトマト 2袋", "単位違い"),
    ("1/2納品\nトマト 2箱\n追加でしめじもください", "未読の行あり"),
])
def test_uncertain_lines_are_never_imported(tmp_path, masters, body, flag):
    lines, problems = convert(email(tmp_path / "in", body), masters)
    assert flag in lines[0]["要確認"]
    write_outputs(lines, problems, tmp_path / "out")
    assert len((tmp_path / "out" / "取込用.csv").read_text(encoding="cp932").splitlines()) == 1


def test_excel_with_header_block(tmp_path, masters):
    folder = tmp_path / "in"
    folder.mkdir()
    book = openpyxl.Workbook()
    for row in [["店名", "食堂テスト"], ["注文日", "2026-12-01"], ["お届け日", "2026-12-02"], [],
                ["商品", "個数", "単位"], ["トマト", 3, "箱"]]:
        book.active.append(row)
    book.save(folder / "a.xlsx")
    lines, problems = convert(folder, masters)
    assert [(r["得意先コード"], r["商品コード"], r["数量"], r["要確認"]) for r in lines] == [("C1", "001", 3, "")]
    assert not problems


def test_korean_email_and_masters(tmp_path):
    folder = tmp_path / "master_ko"
    folder.mkdir()
    (folder / "상품마스터.csv").write_text("상품코드,상품명,단위\n101,배추,망\n", encoding="utf-8-sig")
    (folder / "거래처마스터.csv").write_text("거래처코드,거래처명\nK1,시험식당\n", encoding="utf-8-sig")
    orders = email(tmp_path / "in", "1월 2일 납품으로 부탁합니다.\n배추 3망\n", subject="주문 (시험식당)")
    lines, problems = convert(orders, Masters(folder))
    assert [(r["得意先コード"], r["商品コード"], r["数量"], r["単位"], r["要確認"]) for r in lines] == [("K1", "101", 3, "망", "")]
    assert lines[0]["納品日"] == dt.date(2027, 1, 2) and not problems
