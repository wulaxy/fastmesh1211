import json

from muse_agent.client import MuseAgentClient


class FakeResponse:
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self): return json.dumps({"status": "ok"}).encode()


class FakeOpener:
    def __init__(self): self.request = None
    def open(self, request, timeout=None):
        self.request = request
        return FakeResponse()


def test_client_builds_authenticated_request():
    client = MuseAgentClient("http://127.0.0.1:8001/", "secret-token", proxy="")
    fake = FakeOpener()
    client._opener = fake
    assert client.health() == {"status": "ok"}
    assert fake.request.full_url == "http://127.0.0.1:8001/health"
    assert fake.request.headers["X-muse-token"] == "secret-token"
