import gzip
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from fastmesh1211.client import FastMesh1211Client, FastMesh1211Error


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    connections = 0
    requests = []
    fail_next_gets = 0

    def setup(self):
        super().setup()
        type(self).connections += 1

    def log_message(self, *args):
        pass

    def _reply(self, status, payload, gzip_it=False):
        body = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
        if gzip_it:
            body = gzip.compress(body)
            headers["Content-Encoding"] = "gzip"
        headers["Content-Length"] = str(len(body))
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        type(self).requests.append(
            (self.command, self.path, dict(self.headers)))
        if type(self).fail_next_gets > 0:
            type(self).fail_next_gets -= 1
            self._reply(503, {"detail": "busy", "code": "service_unavailable",
                              "message": "busy"})
            return
        if self.path == "/close":
            self.close_connection = True
            self._reply(200, {"status": "closing"})
        elif self.path == "/big":
            self._reply(200, {"data": "x" * 5000}, gzip_it=True)
        else:
            self._reply(200, {"status": "ok"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        type(self).requests.append(
            (self.command, self.path, dict(self.headers)))
        self._reply(503, {"detail": "busy", "code": "service_unavailable",
                          "message": "busy"})


def make_server():
    Handler.connections = 0
    Handler.requests = []
    Handler.fail_next_gets = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_client_reuses_connection_no_credential_header():
    server, url = make_server()
    try:
        with FastMesh1211Client(url, proxy="",
                                agent_id="agent-a") as client:
            assert client.health() == {"status": "ok"}
            assert client.health() == {"status": "ok"}
            assert client.health() == {"status": "ok"}
        # Keep-alive: three requests, one TCP connection.
        assert Handler.connections == 1
        assert client.connections_opened == 1
        headers = Handler.requests[0][2]
        assert "X-FastMesh-Token" not in headers
        assert headers["X-FastMesh-Agent-Id"] == "agent-a"
        assert headers["Accept-Encoding"] == "gzip"
    finally:
        server.shutdown()


def test_client_decodes_gzip():
    server, url = make_server()
    try:
        with FastMesh1211Client(url, proxy="") as client:
            result = client.request("GET", "/big")
        assert result["data"] == "x" * 5000
    finally:
        server.shutdown()


def test_client_retries_idempotent_get_on_503():
    server, url = make_server()
    try:
        Handler.fail_next_gets = 2
        with FastMesh1211Client(url, proxy="", retries=2) as client:
            assert client.health() == {"status": "ok"}
        assert len(Handler.requests) == 3
    finally:
        server.shutdown()


def test_client_never_retries_post():
    server, url = make_server()
    try:
        with FastMesh1211Client(url, proxy="", retries=3) as client:
            try:
                client.click(1, 2)
                raise AssertionError("expected FastMesh1211Error")
            except FastMesh1211Error as exc:
                assert exc.status == 503
                assert exc.code == "service_unavailable"
                assert exc.message == "busy"
        assert len(Handler.requests) == 1
    finally:
        server.shutdown()


def test_client_recovers_from_dropped_keepalive():
    server, url = make_server()
    try:
        with FastMesh1211Client(url, proxy="") as client:
            assert client.request("GET", "/close") == {"status": "closing"}
            # Server closed the pooled connection; next call (even a
            # POST) must transparently open a fresh one.
            assert client.health() == {"status": "ok"}
        assert Handler.connections == 2
    finally:
        server.shutdown()
