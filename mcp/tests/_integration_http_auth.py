"""Exercise the SDK 2.x Streamable HTTP app through the production LoginGuard."""
import asyncio
import os
import sys

import httpx2
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from login_guard import LoginGuard  # noqa: E402
from server import _transport_security, mcp  # noqa: E402


def _auth_fetch(path, token):
    """Deterministic dashboard auth responses; no real credentials are used."""
    if path == "/api/auth/status":
        return 200, {"password_set": True}
    if path == "/api/auth/check":
        if token == "read-key":
            return 200, {"scope": "read"}
        if token == "push-key":
            return 200, {"scope": "push"}
        return 401, {}
    return 404, {}


async def _wait_started(server, task):
    for _ in range(100):
        if server.started:
            return
        if task.done():
            await task
            raise RuntimeError("authenticated MCP test server exited before startup")
        await asyncio.sleep(0.05)
    raise TimeoutError("authenticated MCP test server did not start")


async def main():
    host = "127.0.0.1"
    app = mcp.streamable_http_app(
        host=host,
        transport_security=_transport_security(),
    )
    guarded = LoginGuard(app, "http://127.0.0.1:9800", fetch=_auth_fetch)
    server = uvicorn.Server(uvicorn.Config(
        guarded, host=host, port=0, log_level="warning",
    ))
    task = asyncio.create_task(server.serve())

    try:
        await _wait_started(server, task)
        sockets = server.servers[0].sockets if server.servers else ()
        if not sockets:
            raise RuntimeError("authenticated MCP test server has no listening socket")
        port = sockets[0].getsockname()[1]
        url = "http://%s:%s/mcp" % (host, port)
        timeout = httpx2.Timeout(30, read=300)

        # The real MCP endpoint must reject missing and push-only credentials.
        async with httpx2.AsyncClient(timeout=timeout) as client:
            payload = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "login-guard-smoke", "version": "1"},
                },
            }
            for headers, label in (
                ({}, "missing key"),
                ({"Authorization": "Bearer push-key"}, "push-only key"),
            ):
                response = await client.post(
                    url, json=payload, headers=headers,
                )
                if response.status_code != 401:
                    raise RuntimeError(
                        "%s reached MCP transport: expected 401, got %s"
                        % (label, response.status_code)
                    )
                if response.headers.get("www-authenticate") != "Bearer":
                    raise RuntimeError("%s response omitted WWW-Authenticate" % label)

        # A read-scoped bearer key must pass the same guard and complete a real
        # SDK 2.x initialize + tool call against the running monitor container.
        async with httpx2.AsyncClient(
            headers={"Authorization": "Bearer read-key"},
            timeout=timeout,
        ) as http_client:
            async with streamable_http_client(url, http_client=http_client) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    names = {tool.name for tool in (await session.list_tools()).tools}
                    if "get_snapshot" not in names:
                        raise RuntimeError("authenticated MCP session lacks get_snapshot")
                    result = await session.call_tool("get_snapshot", {})
                    if result.is_error:
                        detail = "\n".join(
                            item.text for item in result.content if hasattr(item, "text")
                        )
                        raise RuntimeError("authenticated get_snapshot failed: " + detail)
                    body = "\n".join(
                        item.text for item in result.content if hasattr(item, "text")
                    )
                    if '"version"' not in body:
                        raise RuntimeError("authenticated get_snapshot has no version")
        print("HTTP MCP LoginGuard: missing key rejected; push-only key rejected; read key accepted")
        print("HTTP MCP LOGIN INTEGRATION OK")
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=10)


if __name__ == "__main__":
    asyncio.run(main())
