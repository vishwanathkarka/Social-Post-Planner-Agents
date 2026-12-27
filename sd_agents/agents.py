"""The posting agents, built on Google ADK.

posting_coordinator (SequentialAgent)
  1. learner              compares yesterday's predictions with real clicks, updates weights
  2. time_planner         today's posting slots (New York time) + best hours per platform
  3. course_picker        scores today's courses and gives each slot its course(s)
  4. poster_picker        matches an admin poster template to each slot
  5. engagement_predictor predicts visits and enroll clicks per slot and platform
  6. caption_writer       Telegram + LinkedIn captions (template, or Gemini if enabled)
  7. plan_writer          saves the plan to state/picks/<date>.json (never posts)

Steps 1-5 and 7 are deterministic custom agents (BaseAgent) so they run with no
LLM key and give the same answer twice. Agents talk only through session.state.
"""
from __future__ import annotations

import datetime as dt
import os
from typing import Any, AsyncGenerator
from zoneinfo import ZoneInfo

from google.adk.agents import BaseAgent, LlmAgent, SequentialAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event, EventActions
from google.genai import types
from pydantic import ConfigDict

from . import scoring, state

NY = ZoneInfo("America/New_York")
IST = ZoneInfo("Asia/Kolkata")
PLATFORMS = os.environ.get("SD_PLATFORMS", "telegram,linkedin").split(",")
ROUNDUP_TIMES = set(os.environ.get("SD_ROUNDUP_TIMES", "18:00").split(","))
ROUNDUP_SIZE = int(os.environ.get("SD_ROUNDUP_SIZE", "4"))
LEARNING_RATE = float(os.environ.get("SD_LEARNING_RATE", "0.3"))


class _SDAgent(BaseAgent):
    """Base for our deterministic agents: holds the read-only data source."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    source: Any = None

    def _event(self, ctx: InvocationContext, text: str, delta: dict) -> Event:
        return Event(author=self.name, invocation_id=ctx.invocation_id,
                     content=types.Content(role="model", parts=[types.Part(text=text)]),
                     actions=EventActions(state_delta=delta))


# ------------------------------------------------------------------ 1. learner
class LearnerAgent(_SDAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        today = ctx.session.state.get("run_date") or dt.datetime.now(NY).date().isoformat()
        yesterday = (dt.date.fromisoformat(today) - dt.timedelta(days=1)).isoformat()
        plan = state.load_picks(yesterday)
        weights = state.load_weights()
        if not plan:
            yield self._event(ctx, f"No plan saved for {yesterday}; nothing to learn yet.",
                              {"run_date": today, "weights": weights, "learning": {"ran": False}})
            return

        hours = await self.source.call("social_clicks_by_hour", days=1)
        actual = {(src, row["hour"]): n for row in hours["hours"] for src, n in row.get("bySource", {}).items()}
        course_rows = (await self.source.call("top_courses", range="yesterday", sort="clicks", limit=100))["items"]
        clicked = {r["course_id"] for r in course_rows if r.get("clicks", 0) > 0}

        errs_before, errs_after = [], []
        for slot in plan["slots"]:
            h = slot["utc_hour"]
            for platform, pred in slot["predictions"].items():
                # Slot rate is fair to learn even in shadow mode: those hours had real posts.
                slot_pred = pred["base"] * pred["slot_adj"]
                a = actual.get((platform, h), 0)
                errs_before.append(abs(a - slot_pred) / max(a, 1))
                adj = weights["slot_adj"].setdefault(platform, {})
                adj[str(h)] = scoring.update(adj.get(str(h), 1.0), a, slot_pred, LEARNING_RATE, 0.3, 3.0)
                errs_after.append(abs(a - pred["base"] * adj[str(h)]) / max(a, 1))
                if plan.get("posted"):
                    # Only once these exact picks were posted can clicks be credited to them.
                    full = pred["visits"]
                    t = weights["template"]
                    t[slot["poster"]["key"]] = scoring.update(t.get(slot["poster"]["key"], 1.0), a, full,
                                                              LEARNING_RATE, 0.5, 2.0)
            if plan.get("posted"):
                for c in slot["courses"]:
                    top = weights["topic"]
                    hit = 1.0 if c["course_id"] in clicked else 0.0
                    top[c["topic"]] = scoring.update(top.get(c["topic"], 1.0), hit, 0.5, LEARNING_RATE / 2, 0.5, 2.0)

        picked = [c["course_id"] for s in plan["slots"] for c in s["courses"]]
        cand = plan.get("candidate_ids", [])
        hit_rate = sum(p in clicked for p in picked) / max(len(picked), 1)
        base_rate = sum(c in clicked for c in cand) / max(len(cand), 1)
        weights["updated"] = today
        state.save_weights(weights)
        summary = {
            "ran": True, "learned_from": yesterday, "mode": "posted" if plan.get("posted") else "shadow",
            "slot_error_before": round(sum(errs_before) / max(len(errs_before), 1), 3),
            "slot_error_after": round(sum(errs_after) / max(len(errs_after), 1), 3),
            "pick_hit_rate": round(hit_rate, 2), "random_hit_rate": round(base_rate, 2),
        }
        if self.source.name == "fixtures":
            summary["note"] = "demo snapshot: 'yesterday' reuses today's data, so the hit rates prove nothing"
        state.log_learning({"date": today, **summary})
        yield self._event(ctx, f"Learned from {yesterday}: slot error {summary['slot_error_before']} -> "
                               f"{summary['slot_error_after']}; picks clicked {hit_rate:.0%} vs random {base_rate:.0%}.",
                          {"run_date": today, "weights": weights, "learning": summary})


# ------------------------------------------------------------------ 2. time planner
class TimePlannerAgent(_SDAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        day = dt.date.fromisoformat(ctx.session.state["run_date"])
        times = (await self.source.call("posting_setting_get", key="scheduler.posters.times"))["value"]
        hours = await self.source.call("social_clicks_by_hour", days=30)
        rates = scoring.hourly_rates(hours)
        adj = ctx.session.state["weights"]["slot_adj"]
        tz = ZoneInfo(times.get("timezone", "America/New_York"))

        slots = []
        for t in times["times"]:
            local = dt.datetime.combine(day, dt.time.fromisoformat(t), tz)
            utc, ist = local.astimezone(dt.timezone.utc), local.astimezone(IST)
            slots.append({"ny_time": t, "utc_hour": utc.hour, "ist_time": ist.strftime("%H:%M"),
                          "kind": "roundup" if t in ROUNDUP_TIMES else "single"})

        best = {}
        for p in PLATFORMS:
            ranked = sorted(range(24), key=lambda h: rates.get(p, {}).get(h, 0) * adj.get(p, {}).get(str(h), 1.0),
                            reverse=True)[:3]
            best[p] = [dt.datetime.combine(day, dt.time(h), dt.timezone.utc).astimezone(NY).strftime("%H:00")
                       for h in ranked]
        text = "Slots (New York): " + ", ".join(s["ny_time"] for s in slots) + \
               ". Best hours: " + "; ".join(f"{p} {', '.join(v)}" for p, v in best.items())
        yield self._event(ctx, text, {"slots": slots, "best_hours_ny": best, "hourly_rates": rates})


# ------------------------------------------------------------------ 3. course picker
class CoursePickerAgent(_SDAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        st = ctx.session.state
        cands = (await self.source.call("top_courses", range="today", sort="views", limit=100))["items"]
        hist = (await self.source.call("top_courses", days=30, sort="clicks", limit=100))["items"]
        recent, _ = state.recent_picks(st["run_date"])
        ranked = scoring.score_courses(cands, hist, st["weights"]["topic"], recent)

        pool, slots, last_topic = list(ranked), [], None
        for s in st["slots"]:
            n = ROUNDUP_SIZE if s["kind"] == "roundup" else 1
            chosen = []
            for _ in range(n):
                if not pool:
                    break
                pick = pool[0]
                # topic variety: if the next slot would repeat a topic, take a close runner-up instead
                if n == 1 and pick.topic == last_topic:
                    alt = next((c for c in pool[1:6] if c.topic != last_topic and c.score >= 0.85 * pick.score), None)
                    pick = alt or pick
                pool.remove(pick)
                chosen.append(pick)
            last_topic = chosen[0].topic if chosen else last_topic
            slots.append({**s, "courses": [{"course_id": c.course_id, "title": c.title, "topic": c.topic,
                                            "score": c.score, "reason": c.reason, "parts": c.parts} for c in chosen]})
        top = ", ".join(f"{c.title[:40]} ({c.score})" for c in ranked[:3])
        yield self._event(ctx, f"Scored {len(ranked)} courses. Top: {top}",
                          {"slots": slots, "candidate_ids": [c["course_id"] for c in cands],
                           "ranked_preview": [{"title": c.title, "score": c.score, "topic": c.topic} for c in ranked[:10]]})


# ------------------------------------------------------------------ 4. poster picker
class PosterPickerAgent(_SDAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        st = ctx.session.state
        templates = await self.source.call("poster_templates_list", active=True)
        plan = (await self.source.call("posting_setting_get", key="scheduler.social.plan"))["value"]
        _, used = state.recent_picks(st["run_date"])
        slots, used_today = [], set()
        for s in st["slots"]:
            mood = scoring.slot_mood(int(s["ist_time"][:2]), plan.get("rules", []))
            lead_topic = s["courses"][0]["topic"] if s["courses"] else "other"
            ranked = scoring.score_posters(templates, len(s["courses"]), lead_topic, mood,
                                           st["weights"]["template"], used | used_today,
                                           seed=st["run_date"] + s["ny_time"])
            ranked = [r for r in ranked if r["key"] not in used_today] or ranked
            pick = ranked[0] if ranked else {"key": None, "name": "none", "reason": "no template fits"}
            used_today.add(pick["key"])
            slots.append({**s, "mood": mood, "poster": pick})
        yield self._event(ctx, "Posters: " + "; ".join(f"{s['ny_time']} {s['poster']['name']}" for s in slots),
                          {"slots": slots})


# ------------------------------------------------------------------ 5. engagement predictor
class EngagementPredictorAgent(_SDAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        st = ctx.session.state
        enroll = scoring.enroll_rates(await self.source.call("clicks_by_source", days=7))
        w = st["weights"]
        slots = []
        for s in st["slots"]:
            score = max((c["score"] for c in s["courses"]), default=0)
            preds = {p: scoring.predict(p, s["utc_hour"], score, s["poster"]["key"], st["hourly_rates"],
                                        w["slot_adj"], w["template"], enroll) for p in PLATFORMS}
            slots.append({**s, "predictions": preds})
        total = sum(p["visits"] for s in slots for p in s["predictions"].values())
        yield self._event(ctx, f"Predicted {total:.0f} visits from today's posts.", {"slots": slots})


# ------------------------------------------------------------------ 6. caption writer
def template_captions(slot: dict) -> dict[str, str]:
    cs = slot["courses"]
    if not cs:
        return {}
    if len(cs) == 1:
        t = cs[0]["title"]
        return {
            "telegram": f"🎓 {t}\n🆓 100% off today on StillDiscount\n👉 {{link}}",
            "linkedin": f"Free today: {t}.\nCoupon is live on StillDiscount while it lasts: {{link}}",
        }
    lines = "\n".join(f"• {c['title']}" for c in cs)
    return {"telegram": f"🎓 Today's free picks\n{lines}\n👉 {{link}}",
            "linkedin": f"{len(cs)} courses you can take free today:\n{lines}\nAll on StillDiscount: {{link}}"}


class CaptionWriterAgent(_SDAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        slots = [{**s, "captions": template_captions(s)} for s in ctx.session.state["slots"]]
        yield self._event(ctx, f"Wrote captions for {len(slots)} slots.", {"slots": slots})


def gemini_caption_agent(model: str = "gemini-2.5-flash") -> LlmAgent:
    """Optional: rewrites captions with Gemini. Needs GOOGLE_API_KEY. Output goes to state['llm_captions']."""
    return LlmAgent(
        name="caption_writer_llm", model=model, output_key="llm_captions",
        instruction=("You write short social captions for StillDiscount, a site listing free course coupons. "
                     "For each slot in {slots}, write one Telegram caption (max 3 lines, may use emoji) and one "
                     "LinkedIn caption (plain, professional). Use only the course titles given. Keep the literal "
                     "token {{link}} where the link goes. Return JSON: [{ny_time, telegram, linkedin}]."),
    )


# ------------------------------------------------------------------ 7. plan writer
class PlanWriterAgent(_SDAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        st = ctx.session.state
        plan = {"date": st["run_date"], "source": self.source.name, "posted": False,
                "slots": st["slots"], "best_hours_ny": st["best_hours_ny"],
                "candidate_ids": st.get("candidate_ids", []), "learning": st.get("learning", {})}
        if st.get("save", True):
            path = state.save_picks(st["run_date"], plan)
            msg = f"Saved plan to {path.name}. Nothing was posted (dry run)."
        else:
            msg = "Plan not saved (--no-save). Nothing was posted."
        yield self._event(ctx, msg, {"plan": plan})


# ------------------------------------------------------------------ assembly
def build_coordinator(source, use_gemini: bool = False) -> SequentialAgent:
    agents: list[BaseAgent] = [
        LearnerAgent(name="learner", source=source,
                     description="Compares yesterday's predicted and real clicks; updates weights."),
        TimePlannerAgent(name="time_planner", source=source,
                         description="Turns the posting times into today's slots; best hours per platform."),
        CoursePickerAgent(name="course_picker", source=source,
                          description="Scores today's courses and assigns them to slots."),
        PosterPickerAgent(name="poster_picker", source=source,
                          description="Picks an admin poster template for each slot."),
        EngagementPredictorAgent(name="engagement_predictor", source=source,
                                 description="Predicts visits and enroll clicks per slot and platform."),
        CaptionWriterAgent(name="caption_writer", source=source,
                           description="Writes Telegram and LinkedIn captions."),
    ]
    if use_gemini:
        agents.append(gemini_caption_agent())
    agents.append(PlanWriterAgent(name="plan_writer", source=source,
                                  description="Saves the plan locally. Never posts."))
    return SequentialAgent(name="posting_coordinator", sub_agents=agents,
                           description="Runs the StillDiscount posting agents in order (read-only).")
