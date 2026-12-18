"""Verify a Windows project's generated Codex registration over MCP stdio."""

import asyncio
import sys
import tomllib
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main() -> None:
    config = tomllib.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    server = config["mcp_servers"]["ssh_pool"]
    params = StdioServerParameters(command=server["command"], args=server["args"])
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert any(tool.name == "list_targets" for tool in tools.tools)
            result = await session.call_tool("list_targets", {})
            assert not result.isError, result
            print("PASS Windows WSL MCP handshake, tool listing and list_targets")


if __name__ == "__main__":
    asyncio.run(main())
