# The posting agents, built with Google ADK.
#
# posting_coordinator runs these in order:
#   1. learner              - compares yesterday's predictions with real clicks
#   2. time_planner         - today's posting slots and best hours per platform
#   3. course_picker        - scores today's courses and fills each slot
#   4. poster_picker        - picks a poster template for each slot
#   5. engagement_predictor - predicts visits and enroll clicks
#   6. caption_writer       - Telegram and LinkedIn captions
#   7. plan_writer          - saves the plan (it never posts)
#
# The agents don't call each other. Each one reads what the earlier ones
# put in the session state and adds its own results.

import datetime as dt
import os
from typing import Any
from zoneinfo import ZoneInfo

from google.adk.agents import BaseAgent, LlmAgent, SequentialAgent
from google.adk.events import Event, EventActions
from google.genai import types
from pydantic import ConfigDict

from . import scoring, state

NEW_YORK = ZoneInfo("America/New_York")
INDIA = ZoneInfo("Asia/Kolkata")

PLATFORMS = os.environ.get("SD_PLATFORMS", "telegram,linkedin").split(",")
ROUNDUP_TIMES = os.environ.get("SD_ROUNDUP_TIMES", "18:00").split(",")
ROUNDUP_SIZE = int(os.environ.get("SD_ROUNDUP_SIZE", "4"))
LEARNING_RATE = float(os.environ.get("SD_LEARNING_RATE", "0.3"))


class StepAgent(BaseAgent):
    # Shared base: keeps the data source and builds the event each step returns.
    model_config = ConfigDict(arbitrary_types_allowed=True)
    source: Any = None

    def done(self, ctx, message, changes):
        return Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=types.Content(role="model", parts=[types.Part(text=message)]),
            actions=EventActions(state_delta=changes),
        )


class LearnerAgent(StepAgent):
    async def _run_async_impl(self, ctx):
        today = ctx.session.state.get("run_date") or dt.datetime.now(NEW_YORK).date().isoformat()
        yesterday = (dt.date.fromisoformat(today) - dt.timedelta(days=1)).isoformat()
        plan = state.load_picks(yesterday)
        weights = state.load_weights()

        if not plan:
            yield self.done(ctx, f"No plan saved for {yesterday}; nothing to learn yet.",
                            {"run_date": today, "weights": weights, "learning": {"ran": False}})
            return

        # Real visits per (platform, hour) and the courses that got clicks yesterday.
        hours = await self.source.call("social_clicks_by_hour", days=1)
        actual = {}
        for row in hours["hours"]:
            for platform, visits in row.get("bySource", {}).items():
                actual[(platform, row["hour"])] = visits
        rows = await self.source.call("top_courses", range="yesterday", sort="clicks", limit=100)
        clicked = {r["course_id"] for r in rows["items"] if r.get("clicks", 0) > 0}

        errors_before = []
        errors_after = []
        for slot in plan["slots"]:
            hour = slot["utc_hour"]
            for platform, pred in slot["predictions"].items():
                # Learn the hour's rate. This is fair even in shadow mode,
                # because real posts went out at these hours.
                predicted = pred["base"] * pred["slot_adj"]
                real = actual.get((platform, hour), 0)
                errors_before.append(abs(real - predicted) / max(real, 1))

                hour_weights = weights["slot_adj"].setdefault(platform, {})
                old = hour_weights.get(str(hour), 1.0)
                hour_weights[str(hour)] = scoring.update(old, real, predicted, LEARNING_RATE, 0.3, 3.0)
                errors_after.append(abs(real - pred["base"] * hour_weights[str(hour)]) / max(real, 1))

                # Posters and topics only learn once our own picks were really posted.
                if plan.get("posted"):
                    key = slot["poster"]["key"]
                    old = weights["template"].get(key, 1.0)
                    weights["template"][key] = scoring.update(old, real, pred["visits"], LEARNING_RATE, 0.5, 2.0)

            if plan.get("posted"):
                for course in slot["courses"]:
                    hit = 1.0 if course["course_id"] in clicked else 0.0
                    old = weights["topic"].get(course["topic"], 1.0)
                    weights["topic"][course["topic"]] = scoring.update(old, hit, 0.5, LEARNING_RATE / 2, 0.5, 2.0)

        # How often our picks got clicked, compared with picking at random.
        picked = [c["course_id"] for s in plan["slots"] for c in s["courses"]]
        candidates = plan.get("candidate_ids", [])
        hit_rate = sum(1 for p in picked if p in clicked) / max(len(picked), 1)
        random_rate = sum(1 for c in candidates if c in clicked) / max(len(candidates), 1)

        weights["updated"] = today
        state.save_weights(weights)

        summary = {
            "ran": True,
            "learned_from": yesterday,
            "mode": "posted" if plan.get("posted") else "shadow",
            "slot_error_before": round(sum(errors_before) / max(len(errors_before), 1), 3),
            "slot_error_after": round(sum(errors_after) / max(len(errors_after), 1), 3),
            "pick_hit_rate": round(hit_rate, 2),
            "random_hit_rate": round(random_rate, 2),
        }
        if self.source.name == "fixtures":
            summary["note"] = "demo snapshot: 'yesterday' reuses today's data, so the hit rates prove nothing"
        state.log_learning({"date": today, **summary})

        message = (f"Learned from {yesterday}: slot error {summary['slot_error_before']} -> "
                   f"{summary['slot_error_after']}; picks clicked {hit_rate:.0%} vs random {random_rate:.0%}.")
        yield self.done(ctx, message, {"run_date": today, "weights": weights, "learning": summary})


class TimePlannerAgent(StepAgent):
    async def _run_async_impl(self, ctx):
        day = dt.date.fromisoformat(ctx.session.state["run_date"])
        setting = await self.source.call("posting_setting_get", key="scheduler.posters.times")
        times = setting["value"]
        hours = await self.source.call("social_clicks_by_hour", days=30)
        rates = scoring.hourly_rates(hours)
        hour_weights = ctx.session.state["weights"]["slot_adj"]
        zone = ZoneInfo(times.get("timezone", "America/New_York"))

        slots = []
        for time_text in times["times"]:
            local = dt.datetime.combine(day, dt.time.fromisoformat(time_text), zone)
            utc = local.astimezone(dt.timezone.utc)
            india = local.astimezone(INDIA)
            slots.append({
                "ny_time": time_text,
                "utc_hour": utc.hour,
                "ist_time": india.strftime("%H:%M"),
                "kind": "roundup" if time_text in ROUNDUP_TIMES else "single",
            })

        # Top 3 hours per platform, shown in New York time.
        best = {}
        for platform in PLATFORMS:
            def hour_value(h):
                return rates.get(platform, {}).get(h, 0) * hour_weights.get(platform, {}).get(str(h), 1.0)
            top_hours = sorted(range(24), key=hour_value, reverse=True)[:3]
            best[platform] = []
            for h in top_hours:
                as_utc = dt.datetime.combine(day, dt.time(h), dt.timezone.utc)
                best[platform].append(as_utc.astimezone(NEW_YORK).strftime("%H:00"))

        message = ("Slots (New York): " + ", ".join(s["ny_time"] for s in slots) +
                   ". Best hours: " + "; ".join(f"{p} {', '.join(h)}" for p, h in best.items()))
        yield self.done(ctx, message, {"slots": slots, "best_hours_ny": best, "hourly_rates": rates})


class CoursePickerAgent(StepAgent):
    async def _run_async_impl(self, ctx):
        st = ctx.session.state
        candidates = (await self.source.call("top_courses", range="today", sort="views", limit=100))["items"]
        history = (await self.source.call("top_courses", days=30, sort="clicks", limit=100))["items"]
        recent_courses, _ = state.recent_picks(st["run_date"])
        ranked = scoring.score_courses(candidates, history, st["weights"]["topic"], recent_courses)

        pool = list(ranked)
        slots = []
        last_topic = None
        for slot in st["slots"]:
            how_many = ROUNDUP_SIZE if slot["kind"] == "roundup" else 1
            chosen = []
            for _ in range(how_many):
                if not pool:
                    break
                pick = pool[0]
                # Avoid the same topic twice in a row if a close runner-up exists.
                if how_many == 1 and pick["topic"] == last_topic:
                    for other in pool[1:6]:
                        if other["topic"] != last_topic and other["score"] >= 0.85 * pick["score"]:
                            pick = other
                            break
                pool.remove(pick)
                chosen.append(pick)
            if chosen:
                last_topic = chosen[0]["topic"]
            courses = []
            for c in chosen:
                courses.append({"course_id": c["course_id"], "title": c["title"], "topic": c["topic"],
                                "score": c["score"], "reason": c["reason"], "parts": c["parts"]})
            slots.append({**slot, "courses": courses})

        top = ", ".join(f"{c['title'][:40]} ({c['score']})" for c in ranked[:3])
        preview = [{"title": c["title"], "score": c["score"], "topic": c["topic"]} for c in ranked[:10]]
        yield self.done(ctx, f"Scored {len(ranked)} courses. Top: {top}", {
            "slots": slots,
            "candidate_ids": [c["course_id"] for c in candidates],
            "ranked_preview": preview,
        })


class PosterPickerAgent(StepAgent):
    async def _run_async_impl(self, ctx):
        st = ctx.session.state
        templates = await self.source.call("poster_templates_list", active=True)
        plan = (await self.source.call("posting_setting_get", key="scheduler.social.plan"))["value"]
        try:
            stats = await self.source.call("poster_template_stats")
        except Exception:  # older MCP without the tool, or no stats yet: rank without them
            stats = {"ready": False, "rows": []}
        _, used_recently = state.recent_picks(st["run_date"])

        slots = []
        used_today = set()
        for slot in st["slots"]:
            mood = scoring.slot_mood(int(slot["ist_time"][:2]), plan.get("rules", []))
            topic = slot["courses"][0]["topic"] if slot["courses"] else "other"
            seed = st["run_date"] + slot["ny_time"]
            ranked = scoring.score_posters(templates, len(slot["courses"]), topic, mood,
                                           st["weights"]["template"], used_recently | used_today, seed, stats)
            not_used = [r for r in ranked if r["key"] not in used_today]
            if not_used:
                ranked = not_used
            if ranked:
                pick = ranked[0]
            else:
                pick = {"key": None, "name": "none", "reason": "no template fits"}
            used_today.add(pick["key"])
            slots.append({**slot, "mood": mood, "poster": pick})

        message = "Posters: " + "; ".join(f"{s['ny_time']} {s['poster']['name']}" for s in slots)
        yield self.done(ctx, message, {"slots": slots})


class EngagementPredictorAgent(StepAgent):
    async def _run_async_impl(self, ctx):
        st = ctx.session.state
        enroll = scoring.enroll_rates(await self.source.call("clicks_by_source", days=7))
        weights = st["weights"]

        slots = []
        total = 0
        for slot in st["slots"]:
            best_score = max([c["score"] for c in slot["courses"]] + [0])
            predictions = {}
            for platform in PLATFORMS:
                predictions[platform] = scoring.predict(
                    platform, slot["utc_hour"], best_score, slot["poster"]["key"],
                    st["hourly_rates"], weights["slot_adj"], weights["template"], enroll)
                total += predictions[platform]["visits"]
            slots.append({**slot, "predictions": predictions})

        yield self.done(ctx, f"Predicted {total:.0f} visits from today's posts.", {"slots": slots})


def write_captions(slot):
    # {link} is left for the posting step to fill in.
    courses = slot["courses"]
    if not courses:
        return {}
    if len(courses) == 1:
        title = courses[0]["title"]
        return {
            "telegram": f"🎓 {title}\n🆓 100% off today on StillDiscount\n👉 {{link}}",
            "linkedin": f"Free today: {title}.\nCoupon is live on StillDiscount while it lasts: {{link}}",
        }
    lines = "\n".join(f"• {c['title']}" for c in courses)
    return {
        "telegram": f"🎓 Today's free picks\n{lines}\n👉 {{link}}",
        "linkedin": f"{len(courses)} courses you can take free today:\n{lines}\nAll on StillDiscount: {{link}}",
    }


class CaptionWriterAgent(StepAgent):
    async def _run_async_impl(self, ctx):
        slots = [{**slot, "captions": write_captions(slot)} for slot in ctx.session.state["slots"]]
        yield self.done(ctx, f"Wrote captions for {len(slots)} slots.", {"slots": slots})


def gemini_caption_agent(model="gemini-2.5-flash"):
    # Optional: rewrites the captions with Gemini. Needs GOOGLE_API_KEY.
    return LlmAgent(
        name="caption_writer_llm",
        model=model,
        output_key="llm_captions",
        instruction=("You write short social captions for StillDiscount, a site listing free course coupons. "
                     "For each slot in {slots}, write one Telegram caption (max 3 lines, may use emoji) and one "
                     "LinkedIn caption (plain, professional). Use only the course titles given. Keep the literal "
                     "token {{link}} where the link goes. Return JSON: [{ny_time, telegram, linkedin}]."),
    )


class PlanWriterAgent(StepAgent):
    async def _run_async_impl(self, ctx):
        st = ctx.session.state
        plan = {
            "date": st["run_date"],
            "source": self.source.name,
            "posted": False,
            "slots": st["slots"],
            "best_hours_ny": st["best_hours_ny"],
            "candidate_ids": st.get("candidate_ids", []),
            "learning": st.get("learning", {}),
        }
        if st.get("save", True):
            file = state.save_picks(st["run_date"], plan)
            message = f"Saved plan to {file.name}. Nothing was posted (dry run)."
        else:
            message = "Plan not saved (--no-save). Nothing was posted."
        yield self.done(ctx, message, {"plan": plan})


def build_coordinator(source, use_gemini=False):
    steps = [
        LearnerAgent(name="learner", source=source),
        TimePlannerAgent(name="time_planner", source=source),
        CoursePickerAgent(name="course_picker", source=source),
        PosterPickerAgent(name="poster_picker", source=source),
        EngagementPredictorAgent(name="engagement_predictor", source=source),
        CaptionWriterAgent(name="caption_writer", source=source),
    ]
    if use_gemini:
        steps.append(gemini_caption_agent())
    steps.append(PlanWriterAgent(name="plan_writer", source=source))
    return SequentialAgent(name="posting_coordinator", sub_agents=steps)
