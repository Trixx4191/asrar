from mcp.server.fastmcp import FastMCP

mcp = FastMCP("Asrar MCP test server")


@mcp.tool()
def echo(value: str) -> str:
    """Return the input value with an echo prefix."""
    return f"echo: {value}"


if __name__ == "__main__":
    mcp.run(transport="stdio")
