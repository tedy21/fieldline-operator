"""MCP transport for the five tools. Only stdio is wired, for local use.

The network transport, its signatures and any registration with Sim Hours belong to P3.
"""

from typing import Any

import anyio
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool

from fieldline_operator.adapters.simhours import contract
from fieldline_operator.adapters.simhours.endpoint import OperatorEndpoint


def build_server(endpoint: OperatorEndpoint) -> Server[Any, Any]:
    server: Server[Any, Any] = Server("fieldline-operator")

    @server.list_tools()  # type: ignore[no-untyped-call, untyped-decorator]
    async def list_tools() -> list[Tool]:
        return [
            Tool(
                name=name,
                description=contract.DESCRIPTIONS[name],
                inputSchema=contract.INPUTS[name],
                outputSchema=contract.OUTPUTS[name],
            )
            for name in contract.TOOLS
        ]

    # The SDK's own input check would quote the bad value back; the endpoint's does not.
    @server.call_tool(validate_input=False)  # type: ignore[untyped-decorator]
    async def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        # In a thread, so that a slow call cannot keep `stop` waiting.
        return await anyio.to_thread.run_sync(endpoint.call, name, arguments)

    return server


async def serve_stdio(endpoint: OperatorEndpoint) -> None:
    server = build_server(endpoint)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())
