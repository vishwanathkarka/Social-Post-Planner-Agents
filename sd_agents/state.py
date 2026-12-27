# Saved memory between runs, as plain JSON files in ./state:
#   weights.json         - what the learner has learned so far
#   picks/<date>.json    - each day's plan with its predictions
#   learn_log.jsonl      - one line per learning run

import json
import os
from pathlib import Path

DEFAULT_DIR = Path(__file__).resolve().parent.parent / "state"
STATE_DIR = Path(os.environ.get("SD_STATE_DIR", DEFAULT_DIR))


def path_for(*parts):
    path = STATE_DIR.joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def load_weights():
    weights = {"slot_adj": {}, "template": {}, "topic": {}, "updated": None}
    file = path_for("weights.json")
    if file.exists():
        weights.update(json.loads(file.read_text()))
    return weights


def save_weights(weights):
    path_for("weights.json").write_text(json.dumps(weights, indent=1, sort_keys=True))


def save_picks(day, plan):
    file = path_for("picks", f"{day}.json")
    file.write_text(json.dumps(plan, indent=1, ensure_ascii=False))
    return file


def load_picks(day):
    file = path_for("picks", f"{day}.json")
    if file.exists():
        return json.loads(file.read_text())
    return None


def recent_picks(before_day, days=3):
    # Course ids and poster keys used in the last few saved plans.
    folder = path_for("picks", "x").parent
    files = sorted(f for f in folder.glob("*.json") if f.stem < before_day)[-days:]
    courses = set()
    posters = set()
    for file in files:
        plan = json.loads(file.read_text())
        for slot in plan.get("slots", []):
            for course in slot["courses"]:
                courses.add(course["course_id"])
            posters.add(slot["poster"]["key"])
    return courses, posters


def log_learning(entry):
    with path_for("learn_log.jsonl").open("a") as file:
        file.write(json.dumps(entry) + "\n")
