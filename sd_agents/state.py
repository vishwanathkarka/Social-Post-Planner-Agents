"""Long-term memory: plain JSON files in ./state (easy to inspect and diff).

state/weights.json            learned multipliers (slot, template, topic)
state/picks/YYYY-MM-DD.json   each day's plan with its predictions
state/learn_log.jsonl         one line per learning run (error before/after)
"""
from __future__ import annotations

import json
import os
from pathlib import Path

STATE_DIR = Path(os.environ.get("SD_STATE_DIR", Path(__file__).resolve().parent.parent / "state"))

EMPTY_WEIGHTS = {"slot_adj": {}, "template": {}, "topic": {}, "updated": None}


def _p(*parts: str) -> Path:
    path = STATE_DIR.joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def load_weights() -> dict:
    f = _p("weights.json")
    return {**EMPTY_WEIGHTS, **json.loads(f.read_text())} if f.exists() else json.loads(json.dumps(EMPTY_WEIGHTS))


def save_weights(w: dict) -> None:
    _p("weights.json").write_text(json.dumps(w, indent=1, sort_keys=True))


def save_picks(day: str, plan: dict) -> Path:
    f = _p("picks", f"{day}.json")
    f.write_text(json.dumps(plan, indent=1, ensure_ascii=False))
    return f


def load_picks(day: str) -> dict | None:
    f = _p("picks", f"{day}.json")
    return json.loads(f.read_text()) if f.exists() else None


def recent_picks(before_day: str, days: int = 3) -> tuple[set[str], set[str]]:
    """Course ids and template keys used in the last few saved plans."""
    folder = _p("picks", "x").parent
    files = sorted(f for f in folder.glob("*.json") if f.stem < before_day)[-days:]
    courses, templates = set(), set()
    for f in files:
        for s in json.loads(f.read_text()).get("slots", []):
            courses.update(c["course_id"] for c in s["courses"])
            templates.add(s["poster"]["key"])
    return courses, templates


def log_learning(entry: dict) -> None:
    with _p("learn_log.jsonl").open("a") as fh:
        fh.write(json.dumps(entry) + "\n")
