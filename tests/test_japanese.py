import pytest

from datapulse.errors import DataPulseError
from datapulse.io import load_dataframe
from datapulse.textio import decode_text
from datapulse.unifier.documents import _decode
from datapulse.unifier.heuristic import default_spec
from datapulse.unifier.records import read_raw_records
from datapulse.unifier.spec import apply_spec
from datapulse.unify import name_matches

CSV = "顧客名,数量\n山田商店,3\n"


def test_different_japanese_names_do_not_match():
    assert name_matches(["顧客名", "電話番号"], ["宿泊料金"]) == []


def test_width_variants_of_a_name_match():
    assert name_matches(["ｺｰﾄﾞ", "ＩＤ"], ["コード", "id"])[0]["args"]["new_name"] == "コード"
    assert len(name_matches(["ｺｰﾄﾞ", "ＩＤ"], ["コード", "id"])) == 2


@pytest.mark.parametrize("encoding", ["cp932", "utf-8", "utf-8-sig"])
def test_japanese_csv_is_read_on_both_paths(tmp_path, encoding):
    path = tmp_path / "orders.csv"
    path.write_bytes(CSV.encode(encoding))
    assert list(load_dataframe(path).columns) == ["顧客名", "数量"]
    assert read_raw_records(path, "orders.csv")[0]["顧客名"] == "山田商店"


def test_japanese_text_documents_are_decoded():
    for encoding in ("cp932", "utf-8", "utf-16"):
        assert _decode(CSV.encode(encoding)) == CSV


def test_non_japanese_legacy_bytes_are_still_refused(tmp_path):
    with pytest.raises(UnicodeDecodeError):
        decode_text("café,1\n".encode("latin-1"))
    with pytest.raises(UnicodeDecodeError):
        decode_text("25°C\n".encode("latin-1"))
    path = tmp_path / "x.csv"
    path.write_bytes("café,1\n".encode("latin-1"))
    with pytest.raises(DataPulseError):
        load_dataframe(path)


def test_upload_mapping_keeps_japanese_column_names():
    records = [{"顧客名": "山田", "数量": "3"}]
    spec = default_spec(records)
    spec.validate()
    assert apply_spec(records, spec)[0] == [{"顧客名": "山田", "数量": 3}]
