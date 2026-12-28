# Run with: python tests/test_history.py   (or: python -m pytest -q tests)
# Offline: a fake database connection only.
import json
import os
import sys
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FOLDER))
for k in ("SD_AGENTS_DB_HOST", "SD_AGENTS_DB_USER", "SD_AGENTS_DB_PASSWORD", "SD_AGENTS_DB_NAME"):
    os.environ.pop(k, None)

from sd_agents import history  # noqa: E402

PLAN = {
    "date": "2026-12-28", "source": "mcp", "best_hours_ny": {"telegram": ["20:00", "09:00"]},
    "learning": {"ran": True, "learned_from": "2026-12-27"},
    "slots": [{"ny_time": "09:00", "ist_time": "19:30", "kind": "single", "mood": "top_rated",
               "poster": {"key": "spotlight", "scheduler_key": "scene:spotlight", "name": "Spotlight", "reason": "fits", "score": 0.6},
               "courses": [{"course_id": "c1", "title": "Python", "slug": "python-1", "topic": "programming", "reason": "clicked", "image": "x"}],
               "predictions": {"telegram": {"visits": 7.8, "enroll_clicks": 3.9, "base": 6}}, "captions": {"telegram": "long text"}}],
}
WEIGHTS = {"slot_adj": {"telegram": {"14": 2.5}}, "template": {"scene:spotlight": 1.2}, "topic": {"programming": 1.1}}
CHANGES = [{"key": "scheduler.social.plan", "old": {"a": 1}, "new": {"a": 2}, "reason": "why", "change_id": 42}]


class FakeCursor:
    def __init__(self, log):
        self.log, self.lastrowid = log, 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params):
        self.log.append((sql, params))
        self.lastrowid += 1


class FakeDb:
    def __init__(self):
        self.log, self.committed, self.closed = [], False, False

    def cursor(self):
        return FakeCursor(self.log)

    def commit(self):
        self.committed = True

    def close(self):
        self.closed = True


def test_rows_hold_weights_picks_predictions_and_changes():
    w, p = history.rows_for(PLAN, "shadow", WEIGHTS, CHANGES)
    assert w["run_date"] == "2026-12-28" and w["mode"] == "shadow" and w["learned_from"] == "2026-12-27"
    assert json.loads(w["slot_weights"]) == {"telegram": {"14": 2.5}} and json.loads(w["template_weights"]) == {"scene:spotlight": 1.2}
    picks = json.loads(p["picks"])
    assert picks[0]["poster"]["scheduler_key"] == "scene:spotlight" and picks[0]["courses"][0]["title"] == "Python"
    assert "captions" not in picks[0] and "image" not in picks[0]["courses"][0], "picks keep only the summary fields"
    assert json.loads(p["predictions"])[0]["telegram"] == {"visits": 7.8, "enroll_clicks": 3.9}
    assert json.loads(p["changes"])[0]["reason"] == "why" and json.loads(p["change_ids"]) == [42]
    _, shadow = history.rows_for(PLAN, "shadow", WEIGHTS, [{k: v for k, v in CHANGES[0].items() if k != "change_id"}])
    assert shadow["change_ids"] is None


def test_only_inserts_into_the_two_tables():
    db = FakeDb()
    ids = history.record_run(PLAN, "shadow", WEIGHTS, CHANGES, connect=lambda: db)
    assert ids == {"agent_weights": 1, "agent_plans": 2} and db.committed and db.closed
    for sql, params in db.log:
        assert sql.startswith("INSERT INTO agent_weights ") or sql.startswith("INSERT INTO agent_plans "), sql
        assert "%s" in sql and all(not isinstance(v, (dict, list)) for v in params), "values are sent as parameters"
    assert not any(word in sql.upper() for sql, _ in db.log for word in ("UPDATE ", "DELETE ", "DROP ", "ALTER "))


def test_a_database_error_never_stops_the_run():
    def broken():
        raise ConnectionError("database is down")
    assert history.record_run(PLAN, "shadow", WEIGHTS, CHANGES, connect=broken) is None


def test_nothing_is_written_when_not_set_up():
    assert not history.configured()
    assert history.record_run(PLAN, "dry-run", WEIGHTS) is None


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok", name)
            except Exception as e:  # noqa: BLE001
                failed += 1
                print("FAIL", name, "-", e)
    sys.exit(1 if failed else 0)
