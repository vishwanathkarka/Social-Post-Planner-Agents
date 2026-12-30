# Where the agents get their data from:
#   McpSource     - the live StillDiscount admin MCP (read-only key)
#   FixtureSource - saved JSON files in ./fixtures, for offline runs and tests
# Both only allow the read tools listed below. The one write tool is reachable only through
# sd_agents/settings.py (McpWriter), which checks every write first.

import json
import os
from pathlib import Path

READ_ONLY_TOOLS = {
    "top_courses",
    "new_courses",
    "clicks_by_source",
    "social_clicks_by_hour",
    "poster_templates_list",
    "poster_template_stats",
    "posting_setting_get",
    "job_runs",
}


WRITE_TOOLS = {"posting_setting_set"}


def check_tool(tool, allow_write=False):
    if tool in READ_ONLY_TOOLS or (allow_write and tool in WRITE_TOOLS):
        return
    raise PermissionError(f"tool '{tool}' is not on the read-only allow list")


class FixtureSource:
    name = "fixtures"

    # (tool, range or days) -> file name
    FILES = {
        ("top_courses", "today"): "top_courses_today.json",
        ("top_courses", "30"): "top_courses_30d.json",
        # the snapshot has no "yesterday" file, so offline runs reuse today's
        ("top_courses", "yesterday"): "top_courses_today.json",
        ("social_clicks_by_hour", "30"): "social_clicks_by_hour_30d.json",
        ("social_clicks_by_hour", "1"): "social_clicks_by_hour_1d.json",
        ("clicks_by_source", "7"): "clicks_by_source_7d.json",
        ("poster_templates_list", ""): "poster_templates_list.json",
        ("poster_template_stats", ""): "poster_template_stats.json",
    }

    def __init__(self, folder):
        self.folder = Path(folder)

    async def call(self, tool, **args):
        check_tool(tool)
        if tool == "posting_setting_get":
            file = self.folder / f"posting_setting_{args['key']}.json"
            return json.loads(file.read_text())
        variant = str(args.get("range") or args.get("days") or "")
        file_name = self.FILES.get((tool, variant))
        if not file_name:
            raise FileNotFoundError(f"no fixture for {tool} {args}")
        return json.loads((self.folder / file_name).read_text())


class McpSource:
    # Needs SD_MCP_URL and SD_MCP_AUTH_HEADER, e.g. "Authorization: Bearer <key>"
    name = "mcp"

    def __init__(self, auth_header=None, allow_write=False):
        self.url = os.environ["SD_MCP_URL"]
        self.headers = {}
        self.allow_write = allow_write
        header = auth_header if auth_header is not None else os.environ.get("SD_MCP_AUTH_HEADER", "")
        if ":" in header:
            key, value = header.split(":", 1)
            self.headers[key.strip()] = value.strip()
        self.manager = None

    async def call(self, tool, **args):
        check_tool(tool, self.allow_write)
        if self.manager is None:
            # ADK's own MCP client, so we don't depend on a separate MCP version
            from google.adk.tools.mcp_tool import StreamableHTTPConnectionParams
            from google.adk.tools.mcp_tool.mcp_session_manager import MCPSessionManager
            params = StreamableHTTPConnectionParams(url=self.url, headers=self.headers, timeout=30)
            self.manager = MCPSessionManager(params)
        session = await self.manager.create_session()
        result = await session.call_tool(tool, args)
        if getattr(result, "isError", False) or getattr(result, "is_error", False):
            raise RuntimeError(f"{tool} failed: {result.content}")
        text = "".join(getattr(part, "text", "") for part in result.content)
        return json.loads(text)

    async def close(self):
        if self.manager is not None:
            await self.manager.close()


def make_source(kind, fixtures_folder):
    if kind == "mcp":
        return McpSource()
    return FixtureSource(fixtures_folder)
