# A local stand-in for the admin MCP that serves the fixtures.
# Only used to test the live MCP code path without the real server.
import json
import sys
from pathlib import Path

try:
    from mcp.server.mcpserver import MCPServer as FastMCP  # mcp 2.x
except ImportError:
    from mcp.server.fastmcp import FastMCP  # mcp 1.x

FIX = Path(__file__).resolve().parent.parent / "fixtures"
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
mcp = FastMCP("fake-stilldiscount")


def _load(name):
    return json.loads((FIX / name).read_text())


@mcp.tool()
def top_courses(days: int | None = None, range: str | None = None, sort: str | None = None,
                limit: int | None = None) -> str:
    name = {"today": "top_courses_today.json", "yesterday": "top_courses_today.json"}.get(range or "",
                                                                                            "top_courses_30d.json")
    return json.dumps(_load(name))


@mcp.tool()
def social_clicks_by_hour(days: int = 7) -> str:
    return json.dumps(_load("social_clicks_by_hour_1d.json" if days == 1 else "social_clicks_by_hour_30d.json"))


@mcp.tool()
def clicks_by_source(days: int = 7) -> str:
    return json.dumps(_load("clicks_by_source_7d.json"))


@mcp.tool()
def poster_templates_list(active: bool | None = None) -> str:
    return json.dumps(_load("poster_templates_list.json"))


@mcp.tool()
def poster_template_stats(template_key: str | None = None, platform: str | None = None) -> str:
    return json.dumps(_load("poster_template_stats.json"))


@mcp.tool()
def posting_setting_get(key: str) -> str:
    return json.dumps(_load(f"posting_setting_{key}.json"))


if __name__ == "__main__":
    mcp.run(transport="streamable-http", port=PORT)
