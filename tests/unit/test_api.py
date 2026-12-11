import io
import zipfile

from fastapi.testclient import TestClient

from fastmesh1211.app import create_app

client = TestClient(create_app())
AUTH = {"X-FastMesh-Token": "unit-test-token"}


def test_health_is_public_and_minimal():
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_auth_required():
    assert client.get("/gui/windows").status_code == 401
    assert client.get("/gui/windows", headers={"X-FastMesh-Token": "wrong"}).status_code == 401


def test_docs_endpoints_disabled():
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_validation_errors():
    assert client.post("/gui/click", json={"x": 0, "y": 0, "button": "bad"}, headers=AUTH).status_code == 400
    assert client.post("/gui/scroll", json={"x": 0, "y": 0, "amount": 0}, headers=AUTH).status_code == 400
    assert client.post("/gui/focus", json={}, headers=AUTH).status_code == 400
    assert client.post("/gui/launch", json={"program": " "}, headers=AUTH).status_code == 400
    assert client.post("/screenshot?x=0&y=0", json={}, headers=AUTH).status_code == 400


def test_zip_slip_rejected(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../escape.txt", "nope")
    resp = client.post(
        "/files/upload-archive",
        params={"path": str(tmp_path / "dest")},
        content=buf.getvalue(),
        headers=AUTH,
    )
    assert resp.status_code == 400
    assert not (tmp_path / "escape.txt").exists()


def test_file_roundtrip_and_list(tmp_path):
    target = tmp_path / "hello.txt"
    resp = client.post(
        "/files/upload-raw", params={"path": str(target)}, content=b"hello", headers=AUTH
    )
    assert resp.status_code == 200 and resp.json()["size"] == 5
    listed = client.get("/files/list", params={"path": str(tmp_path)}, headers=AUTH)
    assert [e["name"] for e in listed.json()["entries"]] == ["hello.txt"]
    downloaded = client.get("/files/download", params={"path": str(target)}, headers=AUTH)
    assert downloaded.content == b"hello"


def test_legacy_token_header_still_accepted():
    # 400 (validation) rather than 401 proves the legacy header authenticated.
    resp = client.post(
        "/gui/click", json={"x": 0, "y": 0, "button": "bad"},
        headers={"X-Muse-Token": "unit-test-token"},
    )
    assert resp.status_code == 400
