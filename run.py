#!/usr/bin/env python3
# StillDiscount posting agents.
#
#   python run.py dry-run                    today's picks from ./fixtures
#   python run.py dry-run --source mcp       same, from the live admin MCP
#   python run.py dry-run --date 2026-12-28  plan another New York date
#   python run.py dry-run --json             full plan as JSON
#   python run.py snapshot                   save live MCP data into ./fixtures
#   python run.py settings --source mcp      SHADOW: work out the poster-time and template-window changes and save
#                                            them to state/shadow/<date>.json; nothing is sent
#   python run.py settings --source mcp --live   send those changes (posting_setting_set; logs each change_id)
#
# Runs on live data (--source mcp) also add one row each to the agent_weights and agent_plans tables
# (sd_agents/history.py; needs SD_AGENTS_DB_* in .env).
#
# Nothing here posts or edits templates. Settings change only with --live, and only scheduler.posters.times and
# scheduler.social.plan (see sd_agents/settings.py).

import argparse
import asyncio
import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from google.adk.runners import InMemoryRunner
from google.genai import types

from sd_agents import history, settings, state
from sd_agents.agents import build_coordinator
from sd_agents.data import make_source

FOLDER = Path(__file__).resolve().parent
APP = "sd_posting_agents"
USER = "vishwa"


async def dry_run(args):
    source = make_source(args.source, FOLDER / "fixtures")
    runner = InMemoryRunner(agent=build_coordinator(source, use_gemini=args.gemini), app_name=APP)
    day = args.date or dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    session = await runner.session_service.create_session(
        app_name=APP, user_id=USER, state={"run_date": day, "save": not args.no_save})

    message = types.Content(role="user", parts=[types.Part(text="plan today")])
    async for event in runner.run_async(user_id=USER, session_id=session.id, new_message=message):
        if args.verbose and event.content and event.content.parts:
            print(f"[{event.author}] {event.content.parts[0].text}")

    if hasattr(source, "close"):
        await source.close()
    final = await runner.session_service.get_session(app_name=APP, user_id=USER, session_id=session.id)
    return final.state["plan"]


async def snapshot(args):
    # Save a fresh copy of the live data into ./fixtures (read-only calls).
    source = make_source("mcp", FOLDER / "fixtures")
    out = FOLDER / "fixtures"
    out.mkdir(exist_ok=True)
    calls = {
        "top_courses_today.json": ("top_courses", {"range": "today", "sort": "views", "limit": 100}),
        "top_courses_30d.json": ("top_courses", {"days": 30, "sort": "clicks", "limit": 100}),
        "social_clicks_by_hour_30d.json": ("social_clicks_by_hour", {"days": 30}),
        "social_clicks_by_hour_1d.json": ("social_clicks_by_hour", {"days": 1}),
        "clicks_by_source_7d.json": ("clicks_by_source", {"days": 7}),
        "poster_templates_list.json": ("poster_templates_list", {"active": True}),
        "posting_setting_scheduler.posters.times.json": ("posting_setting_get", {"key": "scheduler.posters.times"}),
        "posting_setting_scheduler.social.plan.json": ("posting_setting_get", {"key": "scheduler.social.plan"}),
    }
    keep = ["id", "key", "scheduler_key", "name", "required_courses", "weight", "active", "category", "version"]
    for file_name, (tool, tool_args) in calls.items():
        data = await source.call(tool, **tool_args)
        if tool == "poster_templates_list":
            data = [{k: t.get(k) for k in keep} for t in data]
        if tool == "clicks_by_source":
            data = {"days": data.get("days"), "sources": data.get("sources", [])}
        (out / file_name).write_text(json.dumps(data, indent=1, ensure_ascii=False))
        print("saved", file_name)
    await source.close()


async def settings_run(args):
    args.gemini, args.no_save, args.verbose = False, True, False
    plan = await dry_run(args)
    source = make_source(args.source, FOLDER / "fixtures")
    try:
        record = await settings.apply(plan, source, mode="live" if args.live else "shadow")
    finally:
        if hasattr(source, "close"):
            await source.close()
    print(f"{record['mode'].upper()} {record['date']}: {len(record['changes'])} change(s) -> {record['file']}")
    if args.source == "mcp":
        history.record_run(plan, record["mode"], state.load_weights(), record["changes"])
    for c in record["changes"]:
        print(f"- {c['key']}: {c['reason']}")
        if c["key"] == settings.TIMES_KEY:
            print(f"    times {c['old'].get('times')} -> {c['new']['times']} ({c['new']['timezone']})")
        else:
            for old, new in zip(c["old"]["rules"], c["new"]["rules"]):
                if old["then"].get("keys") != new["then"].get("keys"):
                    print(f"    {new.get('name')}: {old['then'].get('keys')} -> {new['then'].get('keys')}")
        if "change_id" in c:
            print(f"    change_id {c['change_id']}")
    if not args.live:
        print("Shadow mode: nothing was sent.")


def show(plan):
    print(f"\nStillDiscount posting plan for {plan['date']} (New York)  [data: {plan['source']}, DRY RUN]\n")
    learning = plan.get("learning", {})
    if learning.get("ran"):
        print(f"Learner ({learning['mode']} mode, from {learning['learned_from']}): "
              f"slot error {learning['slot_error_before']} -> {learning['slot_error_after']}; "
              f"our picks clicked {learning['pick_hit_rate']:.0%} vs random {learning['random_hit_rate']:.0%}")
        print(f"  ({learning['note']})\n" if learning.get("note") else "")

    for slot in plan["slots"]:
        lead = slot["courses"][0] if slot["courses"] else {"title": "-", "reason": ""}
        more = f" +{len(slot['courses']) - 1} more" if len(slot["courses"]) > 1 else ""
        predictions = "  ".join(f"{p}: {v['visits']} visits / {v['enroll_clicks']} enrolls"
                                for p, v in slot["predictions"].items())
        print(f"{slot['ny_time']} NY ({slot['ist_time']} IST)  {slot['kind']}, {slot['mood']} slot")
        print(f"  course : {lead['title']}{more}")
        print(f"  poster : {slot['poster']['name']}  [{slot['poster']['key']}]")
        print(f"  predict: {predictions}")
        print(f"  why    : {lead['reason']}; poster {slot['poster']['reason']}\n")

    best = "; ".join(f"{p} {', '.join(h)}" for p, h in plan["best_hours_ny"].items())
    print("Best hours per platform (New York):", best)


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="cmd", required=True)
    dry = commands.add_parser("dry-run")
    dry.add_argument("--source", choices=["fixtures", "mcp"], default="fixtures")
    dry.add_argument("--date")
    dry.add_argument("--json", action="store_true")
    dry.add_argument("--verbose", action="store_true", help="print each agent's message")
    dry.add_argument("--no-save", action="store_true", help="don't save the plan to state/picks")
    dry.add_argument("--gemini", action="store_true", help="also rewrite captions with Gemini (needs GOOGLE_API_KEY)")
    commands.add_parser("snapshot", help="save live admin MCP data into ./fixtures")
    sets = commands.add_parser("settings", help="work out scheduler setting changes (shadow mode unless --live)")
    sets.add_argument("--source", choices=["fixtures", "mcp"], default="mcp")
    sets.add_argument("--date")
    sets.add_argument("--live", action="store_true", help="really send the changes (needs SD_MCP_WRITE_AUTH_HEADER)")
    args = parser.parse_args()

    if args.cmd == "snapshot":
        asyncio.run(snapshot(args))
        return
    if args.cmd == "settings":
        asyncio.run(settings_run(args))
        return
    plan = asyncio.run(dry_run(args))
    if args.source == "mcp":
        history.record_run(plan, "dry-run", state.load_weights())
    if args.json:
        print(json.dumps(plan, indent=1, ensure_ascii=False))
    else:
        show(plan)


if __name__ == "__main__":
    main()
