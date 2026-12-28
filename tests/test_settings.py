# Run with: python tests/test_settings.py   (or: python -m pytest -q tests)
# Offline: fixtures and fake clients only. Nothing is sent anywhere.
import asyncio
import copy
import json
import os
import sys
import tempfile
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FOLDER))
os.environ["SD_STATE_DIR"] = tempfile.mkdtemp()  # keep test runs out of ./state

from sd_agents import settings, state  # noqa: E402
from sd_agents.data import FixtureSource, check_tool  # noqa: E402

FIX = FOLDER / "fixtures"
TIMES = json.loads((FIX / "posting_setting_scheduler.posters.times.json").read_text())["value"]
PLAN = json.loads((FIX / "posting_setting_scheduler.social.plan.json").read_text())["value"]
TEMPLATES = json.loads((FIX / "poster_templates_list.json").read_text())
ACTIVE = [t for t in TEMPLATES if t["active"]]
ALLOWED = settings.allowed_template_keys(PLAN, ACTIVE)


def sample_plan(date="2026-12-28"):
    a, b = ACTIVE[0], ACTIVE[1]
    slot = lambda ny, ist, t: {"ny_time": ny, "ist_time": ist, "poster": {"key": t["key"], "scheduler_key": t["scheduler_key"]}}
    # 09:30 IST falls in the morning window, 19:30 IST in the evening window.
    return {"date": date, "slots": [slot("23:00", "09:30", a), slot("09:00", "19:30", b), slot("12:00", "22:30", b)]}


def blocked(fn):
    try:
        fn()
    except settings.WriteBlocked:
        return True
    return False


class FakeWriter:
    def __init__(self):
        self.calls = []

    async def call(self, tool, **args):
        self.calls.append((tool, args))
        return {"change_id": 100 + len(self.calls), "result": {}}


# ---- the write block ----

def test_only_the_two_settings_can_be_written():
    ok_times = {"timezone": "America/New_York", "times": ["09:00", "12:00"]}
    settings.check_write("posting_setting_set", settings.TIMES_KEY, ok_times, TIMES, ALLOWED)
    assert blocked(lambda: settings.check_write("posting_setting_set", "scheduler.social.posting", {"enabled": False}, {}, ALLOWED))
    assert blocked(lambda: settings.check_write("posting_setting_set", "scheduler.social.rules", {"channels": {}}, {}, ALLOWED))


def test_other_tools_are_blocked():
    for tool in ["poster_template_set", "poster_template_update", "fallback_global_set", "undo_change"]:
        assert blocked(lambda: settings.check_write(tool, settings.TIMES_KEY, TIMES, TIMES, ALLOWED)), tool
    # and the read client refuses every write tool unless it was made as the write client
    for tool in ["posting_setting_set", "poster_template_set"]:
        try:
            check_tool(tool)
            raise AssertionError(f"{tool} passed the read-only check")
        except PermissionError:
            pass


def test_poster_times_keep_new_york_and_sane_times():
    w = lambda v: settings.check_write("posting_setting_set", settings.TIMES_KEY, v, TIMES, ALLOWED)
    assert blocked(lambda: w({"timezone": "Asia/Kolkata", "times": ["09:00"]}))
    assert blocked(lambda: w({"timezone": "America/New_York", "times": ["09:07"]}))
    assert blocked(lambda: w({"timezone": "America/New_York", "times": []}))
    assert blocked(lambda: w({"timezone": "America/New_York", "times": ["09:00", "09:00"]}))
    assert blocked(lambda: w({"timezone": "America/New_York", "times": ["09:00"], "enabled": False}))


def test_plan_uses_only_active_templates_and_keeps_its_shape():
    w = lambda v: settings.check_write("posting_setting_set", settings.PLAN_KEY, v, PLAN, ALLOWED)
    inactive = next(t for t in TEMPLATES if not t["active"]) if any(not t["active"] for t in TEMPLATES) else {"key": "not-there"}
    bad = copy.deepcopy(PLAN)
    bad["rules"][0]["then"]["keys"] = [f"scene:{inactive['key']}"]
    assert blocked(lambda: w(bad)), "an inactive template got through"
    tz = copy.deepcopy(PLAN)
    tz["timezone"] = "UTC"
    assert blocked(lambda: w(tz))
    window = copy.deepcopy(PLAN)
    window["rules"][0]["when"]["windows"][0]["start"] = "04:00"
    assert blocked(lambda: w(window))
    fewer = copy.deepcopy(PLAN)
    fewer["rules"] = fewer["rules"][:1]
    assert blocked(lambda: w(fewer))
    otherwise = copy.deepcopy(PLAN)
    otherwise["otherwise"]["keys"] = otherwise["otherwise"]["keys"][:1]
    assert blocked(lambda: w(otherwise))
    good = copy.deepcopy(PLAN)
    good["rules"][0]["then"]["keys"] = [ACTIVE[0]["scheduler_key"]]
    w(good)


def test_propose_builds_times_and_window_templates():
    changes, _ = settings.propose(sample_plan(), TIMES, PLAN, ACTIVE)
    by_key = {c["key"]: c for c in changes}
    assert by_key[settings.TIMES_KEY]["new"] == {"timezone": "America/New_York", "times": ["09:00", "12:00", "23:00"]}
    new_rules = by_key[settings.PLAN_KEY]["new"]["rules"]
    assert new_rules[0]["then"]["keys"] == [ACTIVE[0]["scheduler_key"]]
    assert new_rules[1]["then"]["keys"] == [ACTIVE[1]["scheduler_key"]]
    assert by_key[settings.PLAN_KEY]["new"]["otherwise"] == PLAN["otherwise"]
    assert all(c["reason"] for c in changes)


# ---- shadow mode writes nothing ----

def test_shadow_mode_sends_nothing_and_saves_the_diff():
    writer = FakeWriter()
    record = asyncio.run(settings.apply(sample_plan(), FixtureSource(FIX), mode="shadow", writer=writer))
    assert writer.calls == [], "shadow mode sent something"
    saved = json.loads(Path(record["file"]).read_text())
    assert Path(record["file"]).parent.name == "shadow"
    assert saved["mode"] == "shadow" and len(saved["changes"]) == 2
    assert all({"key", "old", "new", "reason"} <= set(c) for c in saved["changes"])
    assert not any("change_id" in c for c in saved["changes"])


def test_shadow_mode_does_not_build_the_write_client():
    os.environ.pop("SD_MCP_WRITE_AUTH_HEADER", None)  # a live run would fail without it; shadow must not need it
    asyncio.run(settings.apply(sample_plan("2026-12-29"), FixtureSource(FIX), mode="shadow"))
    assert state.path_for("shadow", "2026-12-29.json").exists()
    assert not state.path_for("live", "2026-12-29.json").exists()


def test_live_mode_logs_each_change_id():
    writer = FakeWriter()
    record = asyncio.run(settings.apply(sample_plan("2026-12-30"), FixtureSource(FIX), mode="live", writer=writer))
    assert [t for t, _ in writer.calls] == ["posting_setting_set", "posting_setting_set"]
    assert {a["key"] for _, a in writer.calls} == {settings.TIMES_KEY, settings.PLAN_KEY}
    saved = json.loads(Path(record["file"]).read_text())
    assert [c["change_id"] for c in saved["changes"]] == [101, 102]


def test_live_mode_without_the_write_key_sends_nothing():
    os.environ.pop("SD_MCP_WRITE_AUTH_HEADER", None)
    assert blocked(lambda: asyncio.run(settings.apply(sample_plan("2026-12-31"), FixtureSource(FIX), mode="live")))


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
