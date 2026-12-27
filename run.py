#!/usr/bin/env python3
"""StillDiscount posting agents - command line.

  python run.py dry-run                     # today's picks from the fixtures snapshot
  python run.py dry-run --source mcp        # same, live from the admin MCP (read-only)
  python run.py dry-run --date 2026-12-28   # plan a given New York date
  python run.py dry-run --json              # full plan as JSON
  python run.py snapshot                    # save live admin MCP data into ./fixtures

Nothing here posts, changes settings or edits templates.
"""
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

ROOT = Path(__file__).resolve().parent


async def dry_run(args) -> dict:
    source = make_source(args.source, ROOT / "fixtures")
    agent = build_coordinator(source, use_gemini=args.gemini)
    runner = InMemoryRunner(agent=agent, app_name="sd_posting_agents")
    day = args.date or dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    session = await runner.session_service.create_session(
        app_name="sd_posting_agents", user_id="vishwa", state={"run_date": day, "save": not args.no_save})
    async for event in runner.run_async(
            user_id="vishwa", session_id=session.id,
            new_message=types.Content(role="user", parts=[types.Part(text="plan today")])):
        if args.verbose and event.content and event.content.parts:
            print(f"[{event.author}] {event.content.parts[0].text}")
    if hasattr(source, "close"):
        await source.close()
    final = await runner.session_service.get_session(
        app_name="sd_posting_agents", user_id="vishwa", session_id=session.id)
    return final.state["plan"]


async def snapshot(args) -> None:
    """Save a fresh copy of the live admin MCP data into ./fixtures (read-only calls)."""
    src = make_source("mcp", ROOT / "fixtures")
    out = ROOT / "fixtures"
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
    for fname, (tool, kw) in calls.items():
        data = await src.call(tool, **kw)
        if tool == "poster_templates_list":
            data = [{k: t.get(k) for k in keep} for t in data]
        if tool == "clicks_by_source":
            data = {"days": data.get("days"), "sources": data.get("sources", [])}
        (out / fname).write_text(json.dumps(data, indent=1, ensure_ascii=False))
        print("saved", fname)
    await src.close()


def show(plan: dict) -> None:
    print(f"\nStillDiscount posting plan for {plan['date']} (New York)  [data: {plan['source']}, DRY RUN]\n")
    lr = plan.get("learning", {})
    if lr.get("ran"):
        print(f"Learner ({lr['mode']} mode, from {lr['learned_from']}): slot error {lr['slot_error_before']} -> "
              f"{lr['slot_error_after']}; our picks clicked {lr['pick_hit_rate']:.0%} vs random {lr['random_hit_rate']:.0%}")
        print(f"  ({lr['note']})\n" if lr.get("note") else "")
    for s in plan["slots"]:
        lead = s["courses"][0] if s["courses"] else {"title": "-", "reason": ""}
        more = f" +{len(s['courses']) - 1} more" if len(s["courses"]) > 1 else ""
        pred = "  ".join(f"{p}: {v['visits']} visits / {v['enroll_clicks']} enrolls" for p, v in s["predictions"].items())
        print(f"{s['ny_time']} NY ({s['ist_time']} IST)  {s['kind']}, {s['mood']} slot")
        print(f"  course : {lead['title']}{more}")
        print(f"  poster : {s['poster']['name']}  [{s['poster']['key']}]")
        print(f"  predict: {pred}")
        print(f"  why    : {lead['reason']}; poster {s['poster']['reason']}\n")
    print("Best hours per platform (New York):",
          "; ".join(f"{p} {', '.join(h)}" for p, h in plan["best_hours_ny"].items()))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dry-run")
    d.add_argument("--source", choices=["fixtures", "mcp"], default="fixtures")
    d.add_argument("--date")
    d.add_argument("--json", action="store_true")
    d.add_argument("--verbose", action="store_true", help="print each agent's message")
    d.add_argument("--no-save", action="store_true", help="don't save the plan to state/picks")
    d.add_argument("--gemini", action="store_true", help="also rewrite captions with Gemini (needs GOOGLE_API_KEY)")
    sub.add_parser("snapshot", help="save live admin MCP data into ./fixtures")
    args = ap.parse_args()
    if args.cmd == "snapshot":
        asyncio.run(snapshot(args))
        return
    plan = asyncio.run(dry_run(args))
    print(json.dumps(plan, indent=1, ensure_ascii=False)) if args.json else show(plan)


if __name__ == "__main__":
    main()
