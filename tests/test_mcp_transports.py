"""Both network transports of mcp/server.py must be served behind LoginGuard.

main() runs against the real SDK app with uvicorn.run replaced, so the test
drives exactly the ASGI app that would have been bound to MCP_PORT."""
import asyncio
import importlib.util
import os
import sys
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER_PY = os.path.join(ROOT, "mcp", "server.py")
sys.path.insert(0, os.path.join(ROOT, "mcp"))
from login_guard import LoginGuard  # noqa: E402

try:
    import uvicorn
    from mcp.server.mcpserver import MCPServer  # noqa: F401
except ImportError:                    # the SDK needs Python 3.10+
    uvicorn = None


def _dashboard_with_login(self, path, token):
    if path == "/api/auth/status":
        return 200, {"password_set": True}
    return (200, {"scope": "read"}) if token == "fixture-read-key" else (401, {})


def _served_app(transport):
    spec = importlib.util.spec_from_file_location("hlm_mcp_server", SERVER_PY)
    server = importlib.util.module_from_spec(spec)
    served = []
    with patch.dict(os.environ, {"MCP_TRANSPORT": transport}), patch.object(sys, "stderr"):
        spec.loader.exec_module(server)
        with patch.object(uvicorn, "run", lambda app, **kw: served.append((app, kw))), \
                patch.object(server.mcp, "run"):       # never bind a real port
            server.main()
    return served


def _status(app, method, path, token=None):
    headers = [(b"host", b"hub:9810"), (b"content-type", b"application/json")]
    if token:
        headers.append((b"authorization", b"Bearer " + token.encode()))
    scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(),
             "root_path": "", "scheme": "http", "query_string": b"", "headers": headers,
             "client": ("192.0.2.1", 5000), "server": ("hub", 9810)}
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message):
        sent.append(message)
    asyncio.run(app(scope, receive, send))
    return sent[0]["status"]


@unittest.skipIf(uvicorn is None, "mcp SDK not installed")
@patch.object(LoginGuard, "_http_get", _dashboard_with_login)
class TestNetworkTransportsAreGuarded(unittest.TestCase):
    def _guarded_app(self, transport):
        served = _served_app(transport)
        self.assertEqual(len(served), 1, "main() did not serve an app through uvicorn.run")
        app, options = served[0]
        self.assertIsInstance(app, LoginGuard)
        self.assertEqual((options["host"], options["port"]), ("0.0.0.0", 9810))
        return app

    def test_sse_stream_and_message_post_need_a_key(self):
        app = self._guarded_app("sse")
        for method, path in (("GET", "/sse"), ("POST", "/messages/")):
            self.assertEqual(_status(app, method, path), 401, (method, path))
            self.assertEqual(_status(app, method, path, "wrong"), 401, (method, path))

    def test_sse_message_post_with_a_read_key_reaches_the_sdk(self):
        app = self._guarded_app("sse")
        # 400 is the SDK's own answer to a POST without a session_id.
        self.assertEqual(_status(app, "POST", "/messages/", "fixture-read-key"), 400)

    def test_streamable_http_needs_a_key(self):
        for transport in ("http", "streamable-http"):
            app = self._guarded_app(transport)
            for method in ("GET", "POST"):
                self.assertEqual(_status(app, method, "/mcp"), 401, (transport, method))


if __name__ == "__main__":
    unittest.main()
