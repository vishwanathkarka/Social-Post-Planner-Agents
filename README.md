# StillDiscount posting agents (Google ADK, read-only)

Picks what to post each day on StillDiscount's social channels: which course,
which poster template, at which New York time, with a predicted click count and
a one-line reason. Next day it compares its predictions with real clicks and
adjusts its weights. **It never posts**: there is no write path in the code.

## Run it

```bash
pip install -r requirements.txt
python run.py dry-run                      # today's picks from the data snapshot in ./fixtures
python run.py dry-run --verbose            # also print each agent's message
python run.py dry-run --json               # full plan (scores, parts, captions) as JSON
python run.py dry-run --date 2026-12-28    # plan a given New York date
python tests/test_agents.py                # tests (no network)
```

Live, against the StillDiscount admin MCP (read-only key):

```bash
export SD_MCP_URL="https://<your admin MCP URL>"
export SD_MCP_AUTH_HEADER="Authorization: Bearer <read-only key>"   # whatever header your MCP expects
python run.py dry-run --source mcp
python run.py snapshot          # refresh ./fixtures from the live MCP (read-only)
```

Browse it in ADK's UI: `adk web` from this folder (agent module `sd_agents`).
Optional Gemini captions: set `GOOGLE_API_KEY` and add `--gemini` (not needed for anything else).

Daily use (cron on the server, New York morning):
```
0 8 * * *  cd /path/sd-posting-agents && python run.py dry-run --source mcp >> logs/plan.log 2>&1
```
Each run first learns from yesterday's saved plan, then plans today and saves `state/picks/<date>.json`.

## What each agent does

| # | Agent | Reads (MCP tools) | Writes to session state |
|---|---|---|---|
| 1 | learner | `social_clicks_by_hour(days=1)`, `top_courses(range=yesterday)` | updated `weights`, `learning` |
| 2 | time_planner | `posting_setting_get(scheduler.posters.times)`, `social_clicks_by_hour(days=30)` | `slots`, `best_hours_ny`, `hourly_rates` |
| 3 | course_picker | `top_courses(range=today)`, `top_courses(days=30)` | courses per slot, score parts, reason |
| 4 | poster_picker | `poster_templates_list(active)`, `posting_setting_get(scheduler.social.plan)` | template per slot, reason |
| 5 | engagement_predictor | `clicks_by_source(days=7)` | visits + enroll clicks per slot and platform |
| 6 | caption_writer | none | Telegram and LinkedIn captions (`{link}` placeholder) |
| 7 | plan_writer | none | saves `state/picks/<date>.json`, `posted: false` |

`posting_coordinator` is an ADK `SequentialAgent` that runs them in that order.

## How the scores work (short)

- **Course score** = weighted mix of smoothed click-through today `(clicks+1)/(views+5)`,
  the topic's clicks over 30 days, today's topic trend vs its 30-day rate, views (log),
  and member clicks. Non-English titles get ×0.6 (captions are English).
  Courses picked in the last 3 saved plans are skipped. Learned topic weights multiply in.
- **Poster score** = fit to the slot's mood (from your posting plan rules: morning
  urgency, evening top rated, read in India time), fit to the course topic, learned
  template weight, freshness (not used in last 3 days), small daily rotation.
  Only active admin templates are picked, so the logo badge rule holds by construction.
  No template is used twice in a day.
- **Prediction** = average visits from posts for that platform at that UTC hour (30 days)
  × learned slot adjustment × course factor (0.7 to 1.3) × learned template weight.
  Enroll clicks = visits × that platform's visit→enroll rate (7 days).
- **Learning** = multiplicative update `w ← w × ((actual+1)/(pred+1))^0.3`, clipped.
  In shadow mode (today) it learns only slot rates, because the hours had real posts
  but not our picks. Template and topic weights learn only from plans marked `posted`.
  It also logs "our picks got clicked X% vs random Y%" to `state/learn_log.jsonl`.

## Data gaps and honest caveats

- The admin MCP has no tool that lists today's new coupons with rating, reviews,
  original price or coupon expiry. So candidates are today's courses that got views
  (`top_courses range=today`). The scorer already accepts `rating`, `reviews`,
  `original_price`, `hours_left` and uses them when present: adding a read-only
  `new_course_list` tool to the admin MCP (from the same API extraction the
  scheduler uses) would switch them on with no other change.
- Hourly clicks peak at the hours you already post, so "best hours" partly reflects
  the current schedule. A fair test needs some posts at new hours (exploration).
- The fixtures are a snapshot from 27 Dec 2026. In fixture mode the learner's
  "yesterday" reuses today's file, so its hit rate is a demo, not evidence.
- Captions use `{link}` because the posting step owns the URL format.

## Turning on posting later (not built)

Add one posting agent after plan_writer that needs a human approval per plan
(e.g. a Telegram message with Approve), and give only that agent a write key.
Then mark plans `posted: true` so the learner can credit templates and topics.

## Scheduler settings (shadow mode first)

```
python run.py settings --source mcp          # SHADOW (default): saves old/new/reason to state/shadow/<date>.json, sends nothing
python run.py settings --source mcp --live   # sends the changes with posting_setting_set and logs each change_id to state/live/<date>.json
```

- Only two settings can change: `scheduler.posters.times` (times only; the time zone stays America/New_York) and
  `scheduler.social.plan` (the template list of each time window, using only active templates or the built-in
  layouts the plan already uses). `scheduler.social.posting`, `scheduler.social.rules`, poster on/off and every
  other tool are blocked in `sd_agents/settings.py`. There are no deletes.
- `--live` needs `SD_MCP_WRITE_AUTH_HEADER` in `.env` (a key with Edit on posting-plan only). Shadow runs use the
  read key and never load the write key.
- Server cron (12:00 UTC, shadow only):
  `0 12 * * * cd /root/sd-posting-agents && set -a && . ./.env && set +a && .venv/bin/python run.py settings --source mcp >> state/settings-shadow.log 2>&1`
