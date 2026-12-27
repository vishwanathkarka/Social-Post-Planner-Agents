"""Entry point for `adk web` / `adk run`: exposes root_agent.

Uses the live admin MCP when SD_MCP_URL is set, else the fixtures snapshot.
"""
import os
from pathlib import Path

from .agents import build_coordinator
from .data import make_source

_root = Path(__file__).resolve().parent.parent
root_agent = build_coordinator(
    make_source("mcp" if os.environ.get("SD_MCP_URL") else "fixtures", _root / "fixtures"),
    use_gemini=bool(os.environ.get("GOOGLE_API_KEY")),
)
