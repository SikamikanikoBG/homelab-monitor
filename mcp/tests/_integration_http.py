"""MCP Streamable HTTP integration smoke against a running monitor sidecar."""
import asyncio
import os

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def _wait_for_endpoint(url, attempts=30):
    """Wait until the MCP endpoint completes a real initialize request."""
    last_error = None
    for _ in range(attempts):
        try:
            async with streamable_http_client(url) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
            return
        except Exception as exc:
            last_error = exc
            await asyncio.sleep(1)
    raise TimeoutError("MCP HTTP endpoint did not process initialize: %s" % last_error)


def _text(result, name):
    if result.is_error:
        detail = "\n".join(c.text for c in result.content if hasattr(c, "text"))
        raise RuntimeError("%s returned an MCP error: %s" % (name, detail))
    body = "\n".join(c.text for c in result.content if hasattr(c, "text"))
    if not body:
        raise RuntimeError("%s returned no text content" % name)
    return body


async def main():
    url = os.environ.get("HOMELAB_MCP_URL", "http://127.0.0.1:9810/mcp")
    await _wait_for_endpoint(url)

    async with streamable_http_client(url) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            names = {t.name for t in tools}
            required = {"list_hosts", "get_snapshot", "get_ai_models", "get_installed_models"}
            if not required <= names:
                raise RuntimeError("missing MCP tools: %s" % sorted(required - names))

            resources = (await session.list_resources()).resources
            uris = {str(r.uri) for r in resources}
            if not {"homelab://metrics", "homelab://health", "homelab://changelog"} <= uris:
                raise RuntimeError("MCP resource inventory incomplete: %s" % sorted(uris))

            snapshot = _text(await session.call_tool("get_snapshot", {}), "get_snapshot")
            if '"version"' not in snapshot:
                raise RuntimeError("get_snapshot payload has no version")
            changelog = await session.read_resource("homelab://changelog")
            body = changelog.contents[0].text if changelog.contents else ""
            if not body.startswith("#"):
                raise RuntimeError("changelog resource returned no Markdown heading")
            print("HTTP MCP:", len(tools), "tools;", len(uris), "resources; snapshot", len(snapshot), "bytes")
            print("HTTP MCP INTEGRATION OK")


if __name__ == "__main__":
    asyncio.run(main())
