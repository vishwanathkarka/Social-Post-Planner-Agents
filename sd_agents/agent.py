# Entry point for `adk web` and `adk run`.
# Uses the live admin MCP when SD_MCP_URL is set, otherwise the saved fixtures.
import os
from pathlib import Path

from .agents import build_coordinator
from .data import make_source

project_folder = Path(__file__).resolve().parent.parent
source_kind = "mcp" if os.environ.get("SD_MCP_URL") else "fixtures"
root_agent = build_coordinator(make_source(source_kind, project_folder / "fixtures"),
                               use_gemini=bool(os.environ.get("GOOGLE_API_KEY")))
