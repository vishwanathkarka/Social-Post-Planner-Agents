#!/usr/bin/env python3
# StillDiscount posting agents.
#
#   python run.py dry-run                    today's picks from ./fixtures
#   python run.py dry-run --source mcp       same, from the live admin MCP
#   python run.py dry-run --date 2026-12-28  plan another New York date
#   python run.py dry-run --json             full plan as JSON
#   python run.py snapshot                   save live MCP data into ./fixtures
#
# Nothing here posts, changes settings or edits templates.

import argparse
import asyncio
import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from google.adk.runners import InMemoryRunner
from google.genai import types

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
    args = parser.parse_args()

    if args.cmd == "snapshot":
        asyncio.run(snapshot(args))
        return
    plan = asyncio.run(dry_run(args))
    if args.json:
        print(json.dumps(plan, indent=1, ensure_ascii=False))
    else:
        show(plan)


if __name__ == "__main__":
    main()
