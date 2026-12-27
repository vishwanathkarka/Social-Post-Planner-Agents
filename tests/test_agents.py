"""Run: python -m pytest -q tests  (or python tests/test_agents.py)"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["SD_STATE_DIR"] = tempfile.mkdtemp()

from sd_agents import scoring  # noqa: E402
from sd_agents.data import FixtureSource  # noqa: E402


def test_topics_and_language():
    assert scoring.topic_of("AWS Solutions Architect Mock Exams") == "cloud_devops"
    assert scoring.topic_of("Generative AI Engineering: Master Mock Interviews") == "ai"
    assert scoring.is_non_english("[FR] IA Full-Stack avec Ollama")
    assert not scoring.is_non_english("Kubernetes & Cloud Native: CKA/CKAD Mock Exams")


def test_smoothed_ctr_beats_tiny_samples():
    rows = [{"course_id": "a", "title": "Python basics", "views": 1, "clicks": 1},
            {"course_id": "b", "title": "Python advanced", "views": 12, "clicks": 6}]
    ranked = scoring.score_courses(rows, rows, {}, set())
    assert ranked[0].course_id == "b"


def test_read_only_guard():
    src = FixtureSource(ROOT / "fixtures")
    try:
        asyncio.run(src.call("undo_change", change_id=1))
    except PermissionError:
        return
    raise AssertionError("write tool was not blocked")


def test_learner_moves_toward_actual():
    assert scoring.update(1.0, actual=20, predicted=10, lr=0.3, lo=0.3, hi=3) > 1.0
    assert scoring.update(1.0, actual=2, predicted=10, lr=0.3, lo=0.3, hi=3) < 1.0


def test_full_pipeline_dry_run():
    import argparse
    import run
    args = argparse.Namespace(source="fixtures", date="2026-12-27", gemini=False, no_save=False, verbose=False)
    plan = asyncio.run(run.dry_run(args))
    assert len(plan["slots"]) == 5 and plan["posted"] is False
    for s in plan["slots"]:
        assert s["courses"] and s["poster"]["key"] and s["predictions"]["telegram"]["visits"] >= 0
    keys = [s["poster"]["key"] for s in plan["slots"]]
    assert len(set(keys)) == len(keys)  # no template twice in a day


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
