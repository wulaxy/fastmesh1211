import io
import zipfile

from fastapi.testclient import TestClient

from fastmesh1211.app import create_app

client = TestClient(create_app(), client=("127.0.0.1", 50000))
AUTH = {"X-FastMesh-Agent-Id": "unit-test"}


def test_health_is_local_and_minimal():
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_auth_required():
    # Unknown overlay device: zero access, structured guidance.
    stranger = TestClient(create_app(),
                          client=("100.99.9.9", 50000))
    resp = stranger.get("/gui/windows")
    assert resp.status_code in (401, 403)
    # A stray credential header grants nothing either.
    resp = stranger.get("/gui/windows",
                        headers={"X-FastMesh-Token": "wrong"})
    assert resp.status_code in (401, 403)
    assert stranger.get("/health").status_code == 403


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


def test_bound_device_needs_no_header():
    # 400 (validation) rather than 401 proves the bound source
    # IP authenticated with no credential header at all.
    resp = client.post(
        "/gui/click", json={"x": 0, "y": 0, "button": "bad"})
    assert resp.status_code == 400
