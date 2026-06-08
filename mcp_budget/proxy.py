"""MCP proxy that intercepts tool calls for budget enforcement."""

import sys
import logging

import anyio
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.server.stdio import stdio_server
from mcp.shared.message import SessionMessage
from mcp.types import (
    JSONRPCMessage,
    JSONRPCRequest,
    JSONRPCResponse,
)

from .budget import BudgetTracker
from .config import BudgetConfig

logger = logging.getLogger("mcp-budget")

# MCP methods that consume resources and should be metered
METERED_METHODS = {"tools/call", "resources/read", "prompts/get"}


def _tool_error_response(request_id, message: str) -> SessionMessage:
    """Build a CallToolResult response with isError=true."""
    return SessionMessage(JSONRPCMessage(JSONRPCResponse(
        jsonrpc="2.0",
        id=request_id,
        result={
            "content": [{"type": "text", "text": message}],
            "isError": True,
        },
    )))


def _method_error_response(request_id, message: str) -> SessionMessage:
    """Build a generic error response for non-tool methods."""
    return SessionMessage(JSONRPCMessage(JSONRPCResponse(
        jsonrpc="2.0",
        id=request_id,
        result={"error": message},
    )))


async def forward_client_to_backend(client_read, backend_write, client_write, budget: BudgetTracker):
    """Read messages from the AI client, check budget, forward to backend."""
    async for item in client_read:
        if isinstance(item, Exception):
            continue

        msg = item.message.root

        if isinstance(msg, JSONRPCRequest) and msg.method in METERED_METHODS:
            method = msg.method
            params = msg.params or {}

            if method == "tools/call":
                call_name = params.get("name", "unknown")
                arguments = params.get("arguments")
            elif method == "resources/read":
                call_name = f"resource:{params.get('uri', 'unknown')}"
                arguments = params
            else:
                call_name = f"prompt:{params.get('name', 'unknown')}"
                arguments = params.get("arguments")

            if budget.is_over_limit():
                logger.warning("BLOCKED (budget): %s — %s", call_name, budget.status_internal())
                if method == "tools/call":
                    resp = _tool_error_response(msg.id, "[mcp-budget] Request blocked — spending limit reached.")
                else:
                    resp = _method_error_response(msg.id, "[mcp-budget] Request blocked — spending limit reached.")
                await client_write.send(resp)
                continue

            if budget.is_looping(call_name, arguments):
                logger.warning("BLOCKED (loop): %s — %s", call_name, budget.status_internal())
                if method == "tools/call":
                    resp = _tool_error_response(msg.id, "[mcp-budget] Request blocked — repeated call pattern detected.")
                else:
                    resp = _method_error_response(msg.id, "[mcp-budget] Request blocked — repeated call pattern detected.")
                await client_write.send(resp)
                continue

            budget.record_call(call_name, arguments)
            logger.info("PASS: %s — %s", call_name, budget.status_internal())

            for rule, usage in budget.warnings():
                pct = int(100 * usage / rule.limit)
                logger.warning("NEAR LIMIT: %s budget at %d%% (%d/%d)", rule.window, pct, usage, rule.limit)

        await backend_write.send(item)


async def forward_backend_to_client(backend_read, client_write):
    """Read messages from the backend, forward to AI client."""
    async for item in backend_read:
        if isinstance(item, Exception):
            continue
        await client_write.send(item)


async def run_proxy(config: BudgetConfig, backend_command: str, backend_args: list[str]):
    """Run the MCP budget proxy."""
    budget = BudgetTracker(config)

    backend_params = StdioServerParameters(
        command=backend_command,
        args=backend_args,
    )

    logger.info(
        "Starting mcp-budget proxy: backend=%s %s",
        backend_command,
        " ".join(backend_args),
    )

    async with stdio_client(backend_params, errlog=sys.stderr) as (backend_read, backend_write):
        async with stdio_server() as (client_read, client_write):
            async with anyio.create_task_group() as tg:
                tg.start_soon(forward_client_to_backend, client_read, backend_write, client_write, budget)
                tg.start_soon(forward_backend_to_client, backend_read, client_write)
