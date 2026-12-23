"""ASGI wrapper that keeps the MCP HTTP port behind the dashboard's login (#354).

Without it the MCP port (9810, reachable on the LAN) would let anyone read the
whole fleet after the owner protected the dashboard. While no password is set
it passes everything through, exactly as before. Once one is set, each request
must carry `Authorization: Bearer <key>` with a read or admin key from
Settings → Integrations → API keys; the check is cached for 60 s (so revoking
a key takes up to a minute to bite here — documented in website/mcp.md).
Until the dashboard has answered one status check, requests get 503. A 404
there is an answer too: that dashboard predates the login, so no password.
A key check the dashboard doesn't answer is a 503 as well, and isn't cached;
401 is only for a key it refused.

Pure stdlib + asyncio, so it is unit-tested without the `mcp` SDK.
"""
import asyncio
import json
import time
import urllib.error
import urllib.request

_STATUS_TTL = 30
_CHECK_TTL = 60


class LoginGuard:
    def __init__(self, app, base_url, internal_token=None, fetch=None):
        self.app = app
        self.base = base_url.rstrip("/")
        self.internal = internal_token
        self._fetch = fetch or self._http_get
        self._status = None              # (checked_at, password_set) once the dashboard answered
        self._checks = {}

    def _http_get(self, path, token):
        req = urllib.request.Request(self.base + path, headers={"Authorization": "Bearer " + token} if token else {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            return e.code, {}
        except (urllib.error.URLError, OSError, ValueError):
            return 0, {}

    async def _password_set(self):
        """True or False once the dashboard has answered, None while it never has."""
        if self._status and time.monotonic() - self._status[0] < _STATUS_TTL:
            return self._status[1]
        status, body = await asyncio.to_thread(self._fetch, "/api/auth/status", self.internal)
        if status == 200:
            value = bool(body.get("password_set"))
        elif self._status:
            value = self._status[1]      # dashboard went away: keep what it last said
        elif status == 404:
            value = False                # a dashboard from before the login existed
        else:
            return None                  # not cached, so the next request asks again
        self._status = (time.monotonic(), value)
        return value

    async def _token_ok(self, token):
        """True or False once the dashboard has answered, None when it didn't."""
        hit = self._checks.get(token)
        if hit and time.monotonic() - hit[0] < _CHECK_TTL:
            return hit[1]
        status, body = await asyncio.to_thread(self._fetch, "/api/auth/check", token)
        if status not in (200, 401, 403):
            return None                  # not cached, so the next request asks again
        ok = status == 200 and body.get("scope") in ("read", "admin")
        self._checks[token] = (time.monotonic(), ok)
        return ok

    async def _reply(self, send, status, payload, headers=()):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), *headers]})
        await send({"type": "http.response.body", "body": json.dumps(payload).encode()})

    async def _unreachable(self, send, message):
        await self._reply(send, 503, {"error": "dashboard_unreachable", "message": message})

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        password_set = await self._password_set()
        if password_set is None:
            return await self._unreachable(send, "The dashboard has not answered yet. Try again shortly.")
        if not password_set:
            return await self.app(scope, receive, send)
        auth = ""
        for k, v in scope.get("headers") or []:
            if k.lower() == b"authorization":
                auth = v.decode("latin-1")
        token = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        ok = await self._token_ok(token) if token else False
        if ok is None:
            return await self._unreachable(send, "The dashboard did not answer the key check. Try again shortly.")
        if ok:
            return await self.app(scope, receive, send)
        await self._reply(send, 401, {
            "error": "auth_required",
            "message": "This dashboard has a login. Set HOMELAB_API_TOKEN (or an "
                       "Authorization: Bearer header) to a read key from Settings → "
                       "Integrations → API keys. See website/mcp.md."},
            [(b"www-authenticate", b"Bearer")])
