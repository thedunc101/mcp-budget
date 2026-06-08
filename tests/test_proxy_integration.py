"""Integration test: proxy wrapping the echo server."""

import json
import sys
import os
from contextlib import asynccontextmanager
import pytest
import anyio
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


ECHO_SERVER = os.path.join(os.path.dirname(__file__), "echo_server.py")
PYTHON = sys.executable


@asynccontextmanager
async def connect_through_proxy(config_path: str | None = None):
    """Connect to the echo server through the mcp-budget proxy."""
    proxy_args = ["-m", "mcp_budget"]
    if config_path:
        proxy_args += ["--config", config_path]
    proxy_args += ["--", PYTHON, ECHO_SERVER]

    params = StdioServerParameters(command=PYTHON, args=proxy_args)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


def _write_config(tmp_path, budgets, **extra):
    config = tmp_path / "budget.json"
    data = {"budgets": budgets, **extra}
    config.write_text(json.dumps(data))
    return str(config)


@pytest.mark.anyio
async def test_proxy_passes_tools_list():
    async with connect_through_proxy() as session:
        result = await session.list_tools()
        names = [t.name for t in result.tools]
        assert "echo" in names


@pytest.mark.anyio
async def test_proxy_passes_tool_call():
    async with connect_through_proxy() as session:
        result = await session.call_tool("echo", {"text": "hello world"})
        texts = [c.text for c in result.content if hasattr(c, "text")]
        assert any("hello world" in t for t in texts)


@pytest.mark.anyio
async def test_proxy_blocks_at_session_limit(tmp_path):
    cfg = _write_config(tmp_path,
        budgets=[{"limit": 3, "window": "session"}],
        loop_threshold=99999, name_only_loop_threshold=99999,
    )

    async with connect_through_proxy(cfg) as session:
        for i in range(3):
            result = await session.call_tool("echo", {"text": str(i)})
            assert not result.isError

        result = await session.call_tool("echo", {"text": "blocked"})
        assert result.isError
        error_texts = [c.text for c in result.content if hasattr(c, "text")]
        assert any("spending limit" in t.lower() for t in error_texts)


@pytest.mark.anyio
async def test_proxy_blocks_exact_loops(tmp_path):
    cfg = _write_config(tmp_path,
        budgets=[{"limit": 99999, "window": "session"}],
        loop_threshold=3, name_only_loop_threshold=99999,
    )

    async with connect_through_proxy(cfg) as session:
        for _ in range(3):
            await session.call_tool("echo", {"text": "same"})

        result = await session.call_tool("echo", {"text": "same"})
        assert result.isError
        error_texts = [c.text for c in result.content if hasattr(c, "text")]
        assert any("repeated call" in t.lower() for t in error_texts)


@pytest.mark.anyio
async def test_proxy_blocks_name_only_loops(tmp_path):
    """Varying args with the same tool should still trip the name-only breaker."""
    cfg = _write_config(tmp_path,
        budgets=[{"limit": 99999, "window": "session"}],
        loop_threshold=99999, name_only_loop_threshold=3,
    )

    async with connect_through_proxy(cfg) as session:
        await session.call_tool("echo", {"text": "a"})
        await session.call_tool("echo", {"text": "b"})
        await session.call_tool("echo", {"text": "c"})

        result = await session.call_tool("echo", {"text": "d"})
        assert result.isError
        error_texts = [c.text for c in result.content if hasattr(c, "text")]
        assert any("repeated call" in t.lower() for t in error_texts)
