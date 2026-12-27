"""Data access for the agents.

Every agent reads StillDiscount data through one small interface, so the same
agents run against:

* McpSource      - the live StillDiscount admin MCP server (read-only key)
* FixtureSource  - JSON snapshots in ./fixtures (for demos, tests, interviews)

Only tools in READ_ONLY_TOOLS can ever be called. There is no write path here:
the agents cannot post, change settings or edit templates.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Protocol

# The only admin MCP tools the agents are allowed to call.
READ_ONLY_TOOLS = {
    "top_courses",
    "new_courses",
    "clicks_by_source",
    "social_clicks_by_hour",
    "poster_templates_list",
    "posting_setting_get",
    "job_runs",
}


class DataSource(Protocol):
    name: str

    async def call(self, tool: str, **args: Any) -> dict | list: ...


def _check(tool: str) -> None:
    if tool not in READ_ONLY_TOOLS:
        raise PermissionError(f"tool '{tool}' is not on the read-only allow list")


class FixtureSource:
    """Reads ./fixtures/<tool>_<variant>.json. Used for dry runs without the server."""

    name = "fixtures"

    # (tool, important args) -> file
    FILES = {
        ("top_courses", "today"): "top_courses_today.json",
        ("top_courses", "30"): "top_courses_30d.json",
        # demo only: the snapshot has no separate "yesterday" file, so the learner reuses today's
        ("top_courses", "yesterday"): "top_courses_today.json",
        ("social_clicks_by_hour", "30"): "social_clicks_by_hour_30d.json",
        ("social_clicks_by_hour", "1"): "social_clicks_by_hour_1d.json",
        ("clicks_by_source", "7"): "clicks_by_source_7d.json",
        ("poster_templates_list", ""): "poster_templates_list.json",
    }

    def __init__(self, folder: str | Path):
        self.folder = Path(folder)

    async def call(self, tool: str, **args: Any):
        _check(tool)
        if tool == "posting_setting_get":
            return json.loads((self.folder / f"posting_setting_{args['key']}.json").read_text())
        variant = str(args.get("range") or args.get("days") or "")
        fname = self.FILES.get((tool, variant))
        if not fname:
            raise FileNotFoundError(f"no fixture for {tool} {args}")
        return json.loads((self.folder / fname).read_text())


class McpSource:
    """Calls the StillDiscount admin MCP over streamable HTTP.

    Env:
      SD_MCP_URL          e.g. https://admin.stilldiscount.com/mcp
      SD_MCP_AUTH_HEADER  e.g. "Authorization: Bearer <read-only key>"
    """

    name = "mcp"

    def __init__(self, url: str | None = None, auth_header: str | None = None):
        self.url = url or os.environ["SD_MCP_URL"]
        hdr = auth_header or os.environ.get("SD_MCP_AUTH_HEADER", "")
        self.headers = {}
        if ":" in hdr:
            k, v = hdr.split(":", 1)
            self.headers[k.strip()] = v.strip()

        self._manager = None

    async def call(self, tool: str, **args: Any):
        _check(tool)
        # ADK's own MCP session manager, so this follows whatever MCP version ADK ships with.
        if self._manager is None:
            from google.adk.tools.mcp_tool import StreamableHTTPConnectionParams
            from google.adk.tools.mcp_tool.mcp_session_manager import MCPSessionManager
            self._manager = MCPSessionManager(
                StreamableHTTPConnectionParams(url=self.url, headers=self.headers, timeout=30))
        session = await self._manager.create_session()
        res = await session.call_tool(tool, args)
        if getattr(res, "isError", False) or getattr(res, "is_error", False):
            raise RuntimeError(f"{tool} failed: {res.content}")
        text = "".join(getattr(c, "text", "") for c in res.content)
        return json.loads(text)

    async def close(self) -> None:
        if self._manager is not None:
            await self._manager.close()


def make_source(kind: str, fixtures_dir: str | Path) -> DataSource:
    if kind == "mcp":
        return McpSource()
    return FixtureSource(fixtures_dir)
