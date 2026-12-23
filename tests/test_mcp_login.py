"""The MCP side of the login (#354): homelab_client sends a bearer token when one
is configured (and nothing otherwise), supports an in-process transport, and the
HTTP port's LoginGuard passes everything while no password is set and demands a
read/admin key once one is."""
import asyncio
import importlib.util
import json
import os
import sys
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "mcp"))
import homelab_client as hc  # noqa: E402
from login_guard import LoginGuard  # noqa: E402


class _Resp:
    status = 200

    def __init__(self, body=b"{}"):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestClientToken(unittest.TestCase):
    def setUp(self):
        hc.set_transport(None)         # the agent's tests may have installed the in-process one

    def _headers_sent(self, env):
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen.update(dict(req.header_items()))
            return _Resp()
        with patch.dict(os.environ, env, clear=False), patch("urllib.request.urlopen", fake_urlopen):
            for k in ("HOMELAB_API_TOKEN", "HLM_INTERNAL_TOKEN"):
                if k not in env:
                    os.environ.pop(k, None)
            hc._get("/api/fleet")
        return seen

    def test_no_token_no_header(self):
        self.assertNotIn("Authorization", self._headers_sent({}))

    def test_api_token_sent(self):
        self.assertEqual(self._headers_sent({"HOMELAB_API_TOKEN": "hlm_abc"})["Authorization"], "Bearer hlm_abc")

    def test_internal_token_sent(self):
        self.assertEqual(self._headers_sent({"HLM_INTERNAL_TOKEN": "int"})["Authorization"], "Bearer int")

    def test_transport_hook(self):
        try:
            hc.set_transport(lambda path: (200, '{"hosts": []}'))
            self.assertEqual(hc._get("/api/fleet"), {"hosts": []})
            hc.set_transport(lambda path: (403, "{}"))
            with self.assertRaises(hc.MonitorError):
                hc._get("/api/backup")
        finally:
            hc.set_transport(None)


def _run(guard, headers=()):
    out = []

    async def app(scope, receive, send):
        out.append("app")

    async def send(msg):
        out.append(msg)
    guard.app = app
    asyncio.run(guard({"type": "http", "headers": list(headers)}, None, send))
    return out


class TestLoginGuard(unittest.TestCase):
    def test_passes_through_without_password(self):
        g = LoginGuard(None, "http://x", fetch=lambda p, t: (200, {"password_set": False}))
        self.assertEqual(_run(g), ["app"])

    def test_requires_read_key_with_password(self):
        def fetch(path, token):
            if path == "/api/auth/status":
                return 200, {"password_set": True}
            return (200, {"scope": "read"}) if token == "good" else (401, {})
        g = LoginGuard(None, "http://x", fetch=fetch)
        out = _run(g)
        self.assertEqual(out[0]["status"], 401)
        self.assertIn(b"HOMELAB_API_TOKEN", out[1]["body"])
        self.assertEqual(_run(g, [(b"authorization", b"Bearer good")]), ["app"])
        self.assertEqual(_run(g, [(b"authorization", b"Bearer bad")])[0]["status"], 401)

    def test_push_key_not_enough(self):
        def fetch(path, token):
            return (200, {"password_set": True}) if path == "/api/auth/status" else (200, {"scope": "push"})
        g = LoginGuard(None, "http://x", fetch=fetch)
        self.assertEqual(_run(g, [(b"authorization", b"Bearer k")])[0]["status"], 401)

    def test_lifespan_passes(self):
        g = LoginGuard(None, "http://x", fetch=lambda p, t: (200, {"password_set": True}))
        out = []

        async def app(scope, receive, send):
            out.append(scope["type"])
        g.app = app
        asyncio.run(g({"type": "lifespan"}, None, None))
        self.assertEqual(out, ["lifespan"])


class _Dashboard:
    """Fixture: a status endpoint whose answer the test can change."""

    def __init__(self, status=0, password_set=False):
        self.status, self.password_set, self.status_calls = status, password_set, 0

    def __call__(self, path, token):
        if path == "/api/auth/status":
            self.status_calls += 1
            return self.status, {"password_set": self.password_set} if self.status == 200 else {}
        return (200, {"scope": "read"}) if token == "good" else (401, {})


class TestLoginGuardStartState(unittest.TestCase):
    """Until the dashboard has answered once, the guard can't know whether a
    login exists, so it serves nothing."""

    def test_503_until_the_dashboard_has_answered(self):
        for status in (0, 401, 500):
            g = LoginGuard(None, "http://x", fetch=_Dashboard(status))
            for headers in ([], [(b"authorization", b"Bearer good")]):
                out = _run(g, headers)
                self.assertEqual(out[0]["status"], 503)
                self.assertIn((b"content-type", b"application/json"), out[0]["headers"])
                self.assertEqual(json.loads(out[1]["body"])["error"], "dashboard_unreachable")
                self.assertNotIn("app", out)

    def test_unknown_status_is_not_cached(self):
        for password_set in (False, True):
            dashboard = _Dashboard(0, password_set)
            g = LoginGuard(None, "http://x", fetch=dashboard)
            self.assertEqual(_run(g)[0]["status"], 503)
            dashboard.status = 200
            out = _run(g)
            self.assertEqual(dashboard.status_calls, 2)
            if password_set:
                self.assertEqual(out[0]["status"], 401)
            else:
                self.assertEqual(out, ["app"])

    def test_last_known_value_kept_when_dashboard_goes_away(self):
        for password_set in (False, True):
            dashboard = _Dashboard(200, password_set)
            g = LoginGuard(None, "http://x", fetch=dashboard)
            with patch("login_guard.time.monotonic", return_value=1000.0):
                first = _run(g)
            dashboard.status = 0
            with patch("login_guard.time.monotonic", return_value=2000.0):
                later = _run(g)
            self.assertEqual(dashboard.status_calls, 2)
            if password_set:
                self.assertEqual((first[0]["status"], later[0]["status"]), (401, 401))
            else:
                self.assertEqual((first, later), (["app"], ["app"]))

    def test_404_means_a_dashboard_without_login(self):
        dashboard = _Dashboard(404)
        g = LoginGuard(None, "http://x", fetch=dashboard)
        with patch("login_guard.time.monotonic", return_value=1000.0):
            self.assertEqual((_run(g), _run(g)), (["app"], ["app"]))
        self.assertEqual(dashboard.status_calls, 1)       # cached like a 200

    def test_404_after_a_login_was_seen_does_not_open_the_guard(self):
        dashboard = _Dashboard(200, password_set=True)
        g = LoginGuard(None, "http://x", fetch=dashboard)
        with patch("login_guard.time.monotonic", return_value=1000.0):
            _run(g)
        dashboard.status = 404
        with patch("login_guard.time.monotonic", return_value=2000.0):
            self.assertEqual(_run(g)[0]["status"], 401)
        self.assertEqual(dashboard.status_calls, 2)

    def test_lifespan_passes_before_the_dashboard_has_answered(self):
        dashboard = _Dashboard(0)
        g = LoginGuard(None, "http://x", fetch=dashboard)
        out = []

        async def app(scope, receive, send):
            out.append(scope["type"])
        g.app = app
        asyncio.run(g({"type": "lifespan"}, None, None))
        self.assertEqual((out, dashboard.status_calls), (["lifespan"], 0))


class TestLoginGuardKeyCheck(unittest.TestCase):
    """401 means the dashboard refused the key. When it did not answer the
    check, the guard says 503 and asks again on the next request (#406)."""

    GOOD = [(b"authorization", b"Bearer good")]

    def setUp(self):
        self.answer, self.checks = (200, {"scope": "read"}), 0

        def fetch(path, token):
            if path == "/api/auth/status":
                return 200, {"password_set": True}
            self.checks += 1
            return self.answer
        self.guard = LoginGuard(None, "http://x", fetch=fetch)

    def _at(self, now):
        with patch("login_guard.time.monotonic", return_value=now):
            return _run(self.guard, self.GOOD)

    def test_unanswered_check_is_503_and_not_cached(self):
        for answer in ((0, {}), (500, {}), (502, {})):
            with self.subTest(answer=answer):
                self.setUp()
                self.assertEqual(self._at(1000.0), ["app"])
                self.answer = answer
                out = self._at(1061.0)
                self.assertEqual(out[0]["status"], 503)
                self.assertEqual(json.loads(out[1]["body"])["error"], "dashboard_unreachable")
                self.assertNotIn("app", out)
                self.answer = (200, {"scope": "read"})
                self.assertEqual(self._at(1062.0), ["app"])
                self.assertEqual(self.checks, 3)

    def test_cached_key_still_passes_while_the_dashboard_is_away(self):
        self.assertEqual(self._at(1000.0), ["app"])
        self.answer = (0, {})
        self.assertEqual(self._at(1059.0), ["app"])
        self.assertEqual(self.checks, 1)

    def test_refused_key_is_401_and_cached(self):
        for answer in ((401, {}), (403, {}), (200, {"scope": "push"})):
            with self.subTest(answer=answer):
                self.setUp()
                self.answer = answer
                self.assertEqual(self._at(1000.0)[0]["status"], 401)
                self.assertEqual(self._at(1030.0)[0]["status"], 401)
                self.assertEqual(self.checks, 1)


if __name__ == "__main__":
    unittest.main()
