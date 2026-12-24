import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from server import orders_demo  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(orders_demo, "ALIASES", tmp_path / "aliases.csv")
    return TestClient(orders_demo.app)


LINE = {"file": "a.eml", "customer": "C001", "ordered": "2026-12-01", "due": "2026-12-02",
        "written": "玉子", "code": "00134", "qty": 2, "unit": "箱"}


def test_confirmed_lines_are_exported_and_the_spelling_is_learned(client):
    code = next(p["code"] for p in client.get("/api/masters").json()["products"] if p["name"] == "卵")
    response = client.post("/api/export", json=[{**LINE, "code": code}])
    assert response.status_code == 200
    assert f"C001,{code},2" in response.content.decode("cp932")
    assert code in orders_demo.masters().names["玉子"]


@pytest.mark.parametrize("change", [{"code": "x"}, {"qty": 0}, {"customer": ""}, {"unit": "缶"}, {"due": ""}])
def test_invalid_lines_are_refused(client, change):
    assert client.post("/api/export", json=[{**LINE, **change}]).status_code in (400, 422)
    assert not orders_demo.ALIASES.exists()


def test_unsupported_upload(client):
    assert client.post("/api/read", files={"file": ("a.txt", b"x")}).status_code == 400
