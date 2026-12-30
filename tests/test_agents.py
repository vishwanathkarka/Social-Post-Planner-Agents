# Run with: python tests/test_agents.py   (or: python -m pytest -q tests)
import argparse
import asyncio
import os
import sys
import tempfile
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FOLDER))
os.environ["SD_STATE_DIR"] = tempfile.mkdtemp()  # keep test runs out of ./state

from sd_agents import scoring  # noqa: E402
from sd_agents.data import FixtureSource  # noqa: E402


def test_topics_and_language():
    assert scoring.get_topic("AWS Solutions Architect Mock Exams") == "cloud_devops"
    assert scoring.get_topic("Generative AI Engineering: Master Mock Interviews") == "ai"
    assert scoring.is_non_english("[FR] IA Full-Stack avec Ollama")
    assert not scoring.is_non_english("Kubernetes & Cloud Native: CKA/CKAD Mock Exams")


def test_smoothed_click_rate_beats_tiny_samples():
    rows = [{"course_id": "a", "title": "Python basics", "views": 1, "clicks": 1},
            {"course_id": "b", "title": "Python advanced", "views": 12, "clicks": 6}]
    ranked = scoring.score_courses(rows, rows, {}, set())
    assert ranked[0]["course_id"] == "b"


def test_write_tools_are_blocked():
    source = FixtureSource(FOLDER / "fixtures")
    try:
        asyncio.run(source.call("undo_change", change_id=1))
    except PermissionError:
        return
    raise AssertionError("write tool was not blocked")


def test_learner_moves_towards_actual():
    assert scoring.update(1.0, actual=20, predicted=10, rate=0.3, low=0.3, high=3) > 1.0
    assert scoring.update(1.0, actual=2, predicted=10, rate=0.3, low=0.3, high=3) < 1.0


def test_full_dry_run():
    import run
    args = argparse.Namespace(source="fixtures", date="2026-12-27", gemini=False, no_save=False, verbose=False)
    plan = asyncio.run(run.dry_run(args))
    assert len(plan["slots"]) == 5
    assert plan["posted"] is False
    for slot in plan["slots"]:
        assert slot["courses"]
        assert slot["poster"]["key"]
        assert slot["predictions"]["telegram"]["visits"] >= 0
    poster_keys = [slot["poster"]["key"] for slot in plan["slots"]]
    assert len(set(poster_keys)) == len(poster_keys)  # no poster twice in a day


def test_poster_scoring_reads_tags_and_stats():
    from sd_agents import scoring
    templates = [
        {"key": "a", "scheduler_key": "scene:a", "name": "Plain card", "active": True, "required_courses": 1, "tags": ["mood:urgent"]},
        {"key": "b", "scheduler_key": "scene:b", "name": "Plain card two", "active": True, "required_courses": 1, "tags": []},
    ]
    stats = {"ready": True, "rows": [{"template_key": "scene:a", "platform": "telegram", "posts": 3, "clicks": 1},
                                     {"template_key": "scene:a", "platform": "linkedin", "posts": 4, "clicks": 0}]}
    ranked = scoring.score_posters(templates, 1, "other", "urgency", {}, set(), "2026-12-30", stats)
    a = next(r for r in ranked if r["key"] == "a")
    b = next(r for r in ranked if r["key"] == "b")
    assert ranked[0]["key"] == "a"  # the mood:urgent tag fits the urgency slot
    assert a["tags"] == ["mood:urgent"] and a["posts"] == 7 and a["clicks"] == 1
    assert "warm-up" in b["reason"] and b["posts"] == 0
    # without stats it still ranks
    assert len(scoring.score_posters(templates, 1, "other", "urgency", {}, set(), "2026-12-30")) == 2


def test_stats_tool_is_read_only():
    from sd_agents.data import READ_ONLY_TOOLS, WRITE_TOOLS
    assert "poster_template_stats" in READ_ONLY_TOOLS
    assert WRITE_TOOLS == {"posting_setting_set"}


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
