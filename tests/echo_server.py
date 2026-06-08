"""Minimal MCP server for testing — has one tool that echoes text back."""

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("test-echo")


@mcp.tool()
def echo(text: str) -> str:
    """Echo back the input text."""
    return text


if __name__ == "__main__":
    mcp.run(transport="stdio")
