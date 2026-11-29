"""MCP stdio integration check against a running HomeLab Monitor instance.

Run from the mcp/ directory with the SDK installed and HOMELAB_MONITOR_URL set.
HLM_MCP_SMOKE=1 selects the short CI smoke path; without it, the broader
manual integration pass also exercises the larger read-only tools.
"""
import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def _text(result, name):
    if result.is_error:
        detail = "\n".join(c.text for c in result.content if hasattr(c, "text"))
        raise RuntimeError("%s returned an MCP error: %s" % (name, detail))
    body = "\n".join(c.text for c in result.content if hasattr(c, "text"))
    if not body:
        raise RuntimeError("%s returned no text content" % name)
    return body


async def main():
    env = dict(os.environ)
    env["HOMELAB_MONITOR_URL"] = os.environ.get("HOMELAB_MONITOR_URL", "http://localhost:9800")
    env["MCP_TRANSPORT"] = "stdio"
    params = StdioServerParameters(command=sys.executable, args=["server.py"], env=env)
    smoke = os.environ.get("HLM_MCP_SMOKE") == "1"
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            names = {t.name for t in tools}
            required = {"list_hosts", "get_snapshot", "get_ai_models", "get_installed_models"}
            if not required <= names:
                raise RuntimeError("missing MCP tools: %s" % sorted(required - names))
            print("TOOLS:", len(tools), "required read tools present")

            resources = (await session.list_resources()).resources
            uris = {str(r.uri) for r in resources}
            if not {"homelab://metrics", "homelab://health", "homelab://changelog"} <= uris:
                raise RuntimeError("MCP resource inventory incomplete: %s" % sorted(uris))
            print("RESOURCES:", sorted(uris))

            snap = _text(await session.call_tool("get_snapshot", {}), "get_snapshot")
            if '"version"' not in snap:
                raise RuntimeError("get_snapshot payload has no version")
            models = _text(await session.call_tool("get_ai_models", {"range": "24h"}), "get_ai_models")
            print("get_snapshot:", len(snap), "bytes; get_ai_models:", len(models), "bytes")

            if not smoke:
                for name, args in (("get_containers", {}), ("get_services", {}),
                                   ("get_memory", {"range": "24h"}), ("get_gpu", {"range": "24h"}),
                                   ("get_history", {"range": "24h"}), ("scan_disk", {"path": "/"})):
                    body = _text(await session.call_tool(name, args), name)
                    print("%s: %d bytes" % (name, len(body)))

            changelog = await session.read_resource("homelab://changelog")
            body = changelog.contents[0].text if changelog.contents else ""
            if not body.startswith("#"):
                raise RuntimeError("changelog resource returned no Markdown heading")
            print("changelog resource:", body.splitlines()[0])
            print("STDIO MCP INTEGRATION OK")


if __name__ == "__main__":
    asyncio.run(main())
