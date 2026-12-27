# StillDiscount posting agents: architecture

## In one paragraph (for interviews)

I built a multi-agent posting system for StillDiscount, my course-coupon site, on Google ADK in Python. A SequentialAgent coordinator runs six agents in order: a learner, a time planner, a course picker, a poster picker, an engagement predictor and a caption writer. They read live data through the site's own admin MCP server with a read-only key and an allow-list of tools: clicks per course, visits per platform and hour, 137 poster templates and the posting rules. Each day it picks a course and a poster for each New York posting slot, predicts visits and enroll clicks per platform, and gives a one-line reason. The next day the learner compares those predictions with real clicks and updates its weights, so the picks improve from data instead of fixed rules. It runs in shadow mode first, with no write access, so its picks can be measured against the current scheduler before it is ever allowed to post behind a human approval.

## Diagram

```
 Trigger: cron 08:00 New York  |  python run.py dry-run  |  adk web
                     |
                     v
   posting_coordinator  (ADK SequentialAgent)
   agents share one session.state; each step is an ADK Event (trace)
                     |
   1. learner ............ yesterday's predictions vs real clicks -> weights
   2. time_planner ....... posting times (NY) -> slots + best hours per platform
   3. course_picker ...... score today's courses -> course(s) per slot + reason
   4. poster_picker ...... admin template per slot (mood, topic, history)
   5. engagement_predictor visits + enroll clicks per slot and platform
   6. caption_writer ..... Telegram + LinkedIn captions (template or Gemini)
   7. plan_writer ........ save plan, posted=false (never posts)
                     |                                   |
        reads (read-only, allow-listed)             writes (local only)
                     v                                   v
   StillDiscount admin MCP                      state/weights.json
     top_courses                                state/picks/<date>.json
     social_clicks_by_hour                      state/learn_log.jsonl
     clicks_by_source
     poster_templates_list
     posting_setting_get
```

## How one daily run works

1. **Learner** loads yesterday's saved plan. It pulls real visits per platform and hour and yesterday's clicked courses, compares them with what it predicted, and nudges the weights: `w = w × ((actual+1)/(predicted+1))^0.3`, clipped to a safe range. It logs the error before and after, and "our picks got clicked X% vs random Y%".
2. **Time planner** reads the posting times (09:00, 12:00, 15:00, 18:00, 20:00 New York), converts each to UTC and India time, and ranks each platform's best hours from 30 days of visits.
3. **Course picker** scores every course seen today: smoothed click-through `(clicks+1)/(views+5)`, the topic's 30-day clicks, today's topic trend, views (log), member clicks, a learned topic weight, and a penalty for non-English titles. It skips courses posted in the last 3 days and avoids the same topic twice in a row. The 18:00 slot is a roundup of 4 courses.
4. **Poster picker** reads the posting plan rules (morning urgency, evening top rated, in India time) to give each slot a mood, then scores every active admin template on mood fit, topic fit, learned performance and freshness. No template twice a day. Because it only picks existing admin templates, the logo badge rule always holds.
5. **Engagement predictor**: visits = average visits for that platform and hour × learned slot factor × course factor × template factor. Enroll clicks = visits × that platform's visit-to-enroll rate.
6. **Caption writer** fills short Telegram and LinkedIn captions, with a `{link}` placeholder for the posting step. With a Gemini key, an optional LlmAgent rewrites them.
7. **Plan writer** saves the whole plan as JSON with `posted: false`.

## Why each choice

- **Google ADK SequentialAgent**: a fixed, ordered pipeline is easier to trust and debug than agents choosing each other at random. Every step emits an Event, so the ADK web UI shows a trace of what each agent read and decided.
- **Deterministic agents for the numbers, LLM only for language**: scoring and prediction must be repeatable, cheap and explainable, and easy to unit test. An LLM adds cost and randomness there. Captions are where language matters, so that is where Gemini plugs in.
- **MCP as the tool layer**: the agents use the same admin MCP that already exists for the site, so there is one audited way into the data. The code has an allow-list of seven read tools, and a test checks that a write tool is refused.
- **Session state as the contract**: agents never call each other. Each reads named keys (`slots`, `weights`, `hourly_rates`) and writes a `state_delta`. That keeps them swappable.
- **JSON files for memory**: weights, daily plans and the learning log are small and easy to read and diff. Moving to Postgres or ClickHouse later only changes `state.py`.
- **Multiplicative updates with clipping**: simple online learning that cannot swing wildly on one odd day, with a learning rate of 0.3.
- **Shadow mode first**: today the agents only plan. The learner learns slot rates in shadow mode (those hours had real posts), and only credits templates and topics once a plan was actually posted. That avoids learning from posts it did not make.
- **New York time**: StillDiscount's posting times are set in New York time, so slots and best hours are shown in New York time too.

## Dry run vs posting

- **Now**: dry run only. Read-only key, no posting code, plan saved locally.
- **Later**: add one posting agent after plan_writer. It sends the plan for human approval (for example an Approve button on Telegram), and only that agent gets a write key. Approved plans are marked `posted: true`, which lets the learner credit templates and topics.

## Known limits and next steps

- The admin MCP has no list of today's new coupons with rating, reviews, original price or expiry. The scorer already accepts those fields: a read-only `new_course_list` tool, fed from the same API extraction the scheduler uses, would switch them on.
- Hourly clicks peak at the hours we already post, so "best hours" is partly the current schedule. Fix: a few exploration posts at new hours.
- Test two posters for the same course and keep the winner (A/B), once posting is on.

## Likely interview questions

**Why several agents and not one big prompt?**
Each agent has one job, its own inputs and outputs, and its own tests. I can improve the poster picker without touching the course scoring, and a failure shows exactly which step broke.

**Why are most agents not LLM calls?**
Picking and predicting is maths on click data. It has to give the same answer twice, cost nothing per run and be explainable. I use the LLM where language matters, the captions.

**How do the agents talk to each other?**
Through ADK session state. The coordinator runs them in order, each one reads keys the earlier ones wrote and returns a state delta in an Event. They never call each other directly.

**How does it learn?**
It saves every prediction per slot and platform. Next day it pulls the real visits and clicks, and moves each weight part of the way toward actual over predicted, clipped so one odd day cannot break it. It logs error before and after, and how often its picks got clicked versus a random pick.

**How do you stop it doing damage?**
Read-only MCP key, an allow-list of read tools in code with a test, no posting code at all, and templates only from the admin so brand rules hold. Posting would be a separate agent behind a human approval with its own key.

**What was the hardest data problem?**
Bias and noise. Clicks peak when we already post, so the data partly reflects our own schedule. Tiny samples like 1 click from 1 view needed smoothing, and bot views needed a log scale so they do not dominate.

## Where the code is

Project files, folder `sd-posting-agents/`: `sd_agents/agents.py` (the agents), `scoring.py` (all scoring maths), `data.py` (MCP and snapshot sources), `state.py` (memory), `run.py` (dry run), `tests/`.
