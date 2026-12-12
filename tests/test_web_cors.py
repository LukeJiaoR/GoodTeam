"""CORS response-header policy, independent of POST execution authority."""

import json
import threading
from http.client import HTTPConnection

import pytest

from goodteam_os import web


# Port policy is independent of the loopback hostname allowlist.
@pytest.mark.parametrize("port,scheme,default_port,hostname", [
    (port, scheme, default_port, "localhost")
    for port in [80, 443, 8788]
    for scheme, default_port in [("http", 80), ("https", 443)]
] + [
    (port, scheme, default_port, hostname)
    for hostname in ["127.0.0.1", "[::1]"]
    for port, scheme, default_port in [(80, "http", 80), (8788, "https", 443)]
])
def test_cors_omitted_port_matches_explicit_scheme_default(port, scheme, default_port, hostname):
    implicit = f"{scheme}://{hostname}"
    explicit = f"{implicit}:{default_port}"
    # HTTPS keeps the existing 443 policy; HTTP matches the listener port.
    allowed = scheme == "https" or port == default_port
    assert web._allowed_cors_origin(implicit, host="127.0.0.1", port=port) == (implicit if allowed else "")
    assert web._allowed_cors_origin(explicit, host="127.0.0.1", port=port) == (explicit if allowed else "")


@pytest.mark.parametrize("origin,allowed", [
    ("http://localhost:8788", True),
    ("https://localhost:443", True),
    ("http://localhost:443", False),
    ("https://localhost:8788", False),
    ("http://localhost:0", False),
    ("https://localhost:0", False),
    ("http://localhost:65535", False),
    ("https://localhost:444", False),
    ("http://untrusted.invalid:8788", False),
    ("ftp://localhost:8788", False),
    ("null", False),
    ("", False),
])
def test_cors_explicit_port_and_origin_policy_is_unchanged(origin, allowed):
    assert web._allowed_cors_origin(origin, host="127.0.0.1", port=8788) == (origin if allowed else "")


@pytest.mark.parametrize("host,origin,allowed", [
    ("dashboard.internal", "http://dashboard.internal:8788", True),
    ("192.168.1.10", "http://192.168.1.10:8788", True),
    ("0.0.0.0", "http://0.0.0.0:8788", False),
    ("::", "http://[::]:8788", False),
    ("0.0.0.0", "http://localhost:8788", True),
    ("::", "http://[::1]:8788", True),
])
def test_cors_configured_host_allowlist_is_unchanged(host, origin, allowed):
    assert web._allowed_cors_origin(origin, host=host, port=8788) == (origin if allowed else "")


def test_http_response_does_not_allow_omitted_default_port_on_nondefault_listener(tmp_path, monkeypatch):
    # Reserve the real listener before starting serve, so its configured port
    # matches the bound origin without an allocate/close/rebind race.
    server = web.ThreadingHTTPServer(("127.0.0.1", 0), web.BaseHTTPRequestHandler)
    serving = threading.Event()
    serve_forever = server.serve_forever

    def reuse_listener(address, handler):
        assert address == server.server_address
        server.RequestHandlerClass = handler
        return server

    def run_listener():
        serving.set()
        serve_forever(poll_interval=0.01)

    monkeypatch.setattr(web, "ThreadingHTTPServer", reuse_listener)
    monkeypatch.setattr(server, "serve_forever", run_listener)
    thread = threading.Thread(
        target=web.serve,
        kwargs={"workspace": tmp_path, "host": "127.0.0.1", "port": server.server_port},
        daemon=True,
    )
    thread.start()
    try:
        assert serving.wait(timeout=5), "Real HTTP service did not start"
        assert server.server_port != 80
        origins = [None, "http://127.0.0.1", "http://127.0.0.1:80", f"http://127.0.0.1:{server.server_port}"]
        for index, origin in enumerate(origins):
            name = f"folder-{index}"
            connection = HTTPConnection(*server.server_address, timeout=5)
            try:
                headers = {"Content-Type": "application/json"}
                if origin is not None:
                    headers["Origin"] = origin
                body = json.dumps({"parent": str(tmp_path), "name": name})
                connection.request("POST", "/api/fs/mkdir", body, headers)
                response = connection.getresponse()
                assert response.status == 200  # CORS headers do not grant POST authority.
                expected = origin if origin == origins[-1] else None
                assert response.getheader("Access-Control-Allow-Origin") == expected
                assert response.getheader("Vary") == ("Origin" if expected else None)
                assert json.loads(response.read()) == {"path": str(tmp_path / name)}
                assert (tmp_path / name).is_dir()
            finally:
                connection.close()
    finally:
        if serving.is_set():
            server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        assert not thread.is_alive()
