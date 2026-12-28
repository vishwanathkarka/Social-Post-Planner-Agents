# Turns a daily plan into the two scheduler settings the agents may change, and (only with --live) sends them.
#
#   scheduler.posters.times  - when course posters go out (New York time; the time zone never changes)
#   scheduler.social.plan    - which poster templates each time window uses (only templates that are already active)
#
# Everything else is blocked: scheduler.social.posting (posting on/off), scheduler.social.rules, any poster
# template switch, and every tool except posting_setting_set. There are no deletes.
#
# Shadow mode (the default) reads the current values, works out the change and saves old value, new value and
# reason to state/shadow/<date>.json. It sends nothing. Live mode sends each change and logs its change_id.

import json
import os
import re

from . import state

WRITE_TOOL = "posting_setting_set"
TIMES_KEY = "scheduler.posters.times"
PLAN_KEY = "scheduler.social.plan"
ALLOWED_WRITE_KEYS = {TIMES_KEY, PLAN_KEY}
NEW_YORK = "America/New_York"
HHMM = re.compile(r"^([01]\d|2[0-3]):(00|15|30|45)$")


class WriteBlocked(PermissionError):
    pass


def plan_keys(plan_value):
    """Every template key named in a scheduler.social.plan value."""
    keys = []
    for rule in plan_value.get("rules", []):
        keys += rule.get("then", {}).get("keys", [])
    keys += plan_value.get("otherwise", {}).get("keys", [])
    return keys


def allowed_template_keys(current_plan, templates):
    """Active editor templates (scene:<key>) plus the built-in layouts the plan already uses."""
    active = {t.get("scheduler_key") or f"scene:{t['key']}" for t in templates if t.get("active")}
    built_in = {k for k in plan_keys(current_plan) if not k.startswith("scene:")}
    return active | built_in


def check_write(tool, key, new_value, current_value, allowed_keys):
    """Raises WriteBlocked unless this exact write is one the agents may make."""
    if tool != WRITE_TOOL:
        raise WriteBlocked(f"tool '{tool}' may not be used to write (only {WRITE_TOOL})")
    if key not in ALLOWED_WRITE_KEYS:
        raise WriteBlocked(f"setting '{key}' may not be changed by the agents")
    if not isinstance(new_value, dict):
        raise WriteBlocked(f"{key}: the new value must be an object")
    if key == TIMES_KEY:
        if set(new_value) != {"timezone", "times"}:
            raise WriteBlocked(f"{key}: only timezone and times may be sent")
        if new_value["timezone"] != NEW_YORK or current_value.get("timezone") != NEW_YORK:
            raise WriteBlocked(f"{key}: the time zone must stay {NEW_YORK}")
        times = new_value["times"]
        if not isinstance(times, list) or not 1 <= len(times) <= 12 or len(set(times)) != len(times):
            raise WriteBlocked(f"{key}: 1 to 12 different times are needed")
        if not all(isinstance(t, str) and HHMM.match(t) for t in times):
            raise WriteBlocked(f"{key}: times must be HH:MM on a quarter hour")
    if key == PLAN_KEY:
        # Same shape as now: same time zone, same rules and windows, same modes; only the template lists change.
        if new_value.get("timezone") != current_value.get("timezone"):
            raise WriteBlocked(f"{key}: the time zone may not change")
        old_rules, new_rules = current_value.get("rules", []), new_value.get("rules", [])
        if len(old_rules) != len(new_rules):
            raise WriteBlocked(f"{key}: rules may not be added or removed")
        for old, new in zip(old_rules, new_rules):
            if old.get("when") != new.get("when") or old.get("name") != new.get("name"):
                raise WriteBlocked(f"{key}: rule names and windows may not change")
            if new.get("then", {}).get("mode") != old.get("then", {}).get("mode"):
                raise WriteBlocked(f"{key}: a rule's mode may not change")
        if new_value.get("otherwise") != current_value.get("otherwise"):
            raise WriteBlocked(f"{key}: the default (otherwise) list is left as it is")
        unknown = [k for k in plan_keys(new_value) if k not in allowed_keys]
        if unknown:
            raise WriteBlocked(f"{key}: not active templates: {', '.join(sorted(set(unknown)))}")
        extra = set(new_value) - set(current_value)
        if extra:
            raise WriteBlocked(f"{key}: unknown fields {sorted(extra)}")


def _in_window(hhmm, window):
    return window["start"] <= hhmm < window["end"]


def propose(plan, current_times, current_plan, templates):
    """The changes the plan asks for: a list of {key, old, new, reason}. Unchanged settings are left out."""
    changes = []
    allowed = allowed_template_keys(current_plan, templates)

    times = sorted({s["ny_time"] for s in plan["slots"]})
    new_times = {"timezone": NEW_YORK, "times": times}
    if times and times != current_times.get("times"):
        changes.append({"key": TIMES_KEY, "old": current_times, "new": new_times,
                        "reason": f"post at the {len(times)} New York times the planner picked for {plan['date']}"})

    new_plan = json.loads(json.dumps(current_plan))
    reasons = []
    for rule in new_plan.get("rules", []):
        windows = rule.get("when", {}).get("windows", [])
        picked = []
        for slot in plan["slots"]:
            key = slot["poster"].get("scheduler_key") or f"scene:{slot['poster']['key']}"
            if key in allowed and key not in picked and any(_in_window(slot["ist_time"], w) for w in windows):
                picked.append(key)
        if picked and picked != rule["then"].get("keys"):
            rule["then"]["keys"] = picked
            reasons.append(f"{rule.get('name', 'window')}: {', '.join(picked)}")
    if reasons:
        changes.append({"key": PLAN_KEY, "old": current_plan, "new": new_plan,
                        "reason": "use the templates the planner picked for each window - " + "; ".join(reasons)})
    return changes, allowed


async def read_current(source):
    times = await source.call("posting_setting_get", key=TIMES_KEY)
    social_plan = await source.call("posting_setting_get", key=PLAN_KEY)
    templates = await source.call("poster_templates_list", active=True)
    return times.get("value", times), social_plan.get("value", social_plan), templates


async def apply(plan, source, mode="shadow", writer=None):
    """Shadow: save what would change to state/shadow/<date>.json and send nothing. Live: send each change and log
    its change_id to state/live/<date>.json. Every change is checked by check_write first, in both modes."""
    current_times, current_plan, templates = await read_current(source)
    changes, allowed = propose(plan, current_times, current_plan, templates)
    current = {TIMES_KEY: current_times, PLAN_KEY: current_plan}
    for c in changes:
        check_write(WRITE_TOOL, c["key"], c["new"], current[c["key"]], allowed)

    record = {"date": plan["date"], "mode": mode, "changes": changes}
    if mode == "live":
        writer = writer or McpWriter(allowed, current)
        for c in changes:
            result = await writer.call(WRITE_TOOL, key=c["key"], value=c["new"])
            c["change_id"] = result.get("change_id")
            print(f"sent {c['key']}: change_id {c['change_id']}")
    folder = "live" if mode == "live" else "shadow"
    path = state.path_for(folder, f"{plan['date']}.json")
    path.write_text(json.dumps(record, indent=1, ensure_ascii=False))
    record["file"] = str(path)
    return record


class McpWriter:
    """The only client that can write: posting_setting_set with the write key (SD_MCP_WRITE_AUTH_HEADER)."""

    def __init__(self, allowed_keys, current):
        from .data import McpSource
        header = os.environ.get("SD_MCP_WRITE_AUTH_HEADER", "")
        if not header:
            raise WriteBlocked("SD_MCP_WRITE_AUTH_HEADER is not set")
        self._mcp = McpSource(auth_header=header, allow_write=True)
        self._allowed_keys = allowed_keys
        self._current = current

    async def call(self, tool, **args):
        check_write(tool, args.get("key"), args.get("value"), self._current.get(args.get("key"), {}), self._allowed_keys)
        return await self._mcp.call(tool, **args)

    async def close(self):
        await self._mcp.close()
