# Keeps a history of every run in two MySQL tables (one row each per run, never updated or deleted):
#   agent_weights - the learned hour, template and topic weights after the run
#   agent_plans   - the day's picks, predictions, best hours and the setting changes (shadow, dry-run or live)
# The admin's "Posting agents" page reads them. The state/ files are still written as before.
#
# Uses its own MySQL user (SD_AGENTS_DB_*) that may only INSERT and SELECT on these two tables.
# Without those settings (tests, offline runs) nothing is written. A database problem never stops a run.

import json
import os

TABLE_COLUMNS = {
    "agent_weights": ["run_date", "mode", "source", "slot_weights", "template_weights", "topic_weights", "learned_from"],
    "agent_plans": ["run_date", "mode", "source", "picks", "predictions", "best_hours", "changes", "change_ids"],
}


def configured():
    return all(os.environ.get(k) for k in ("SD_AGENTS_DB_HOST", "SD_AGENTS_DB_USER", "SD_AGENTS_DB_PASSWORD", "SD_AGENTS_DB_NAME"))


def rows_for(plan, mode, weights, changes=None):
    """The two rows a run adds (plain dicts, so they can be checked without a database)."""
    learned = (plan.get("learning") or {}).get("learned_from")
    weight_row = {
        "run_date": plan["date"],
        "mode": mode,
        "source": plan.get("source", ""),
        "slot_weights": json.dumps(weights.get("slot_adj", {}), sort_keys=True),
        "template_weights": json.dumps(weights.get("template", {}), sort_keys=True),
        "topic_weights": json.dumps(weights.get("topic", {}), sort_keys=True),
        "learned_from": learned if learned and len(str(learned)) == 10 else None,
    }
    picks = [{
        "ny_time": s["ny_time"],
        "ist_time": s.get("ist_time"),
        "kind": s.get("kind"),
        "mood": s.get("mood"),
        "poster": {k: s["poster"].get(k) for k in ("key", "scheduler_key", "name", "reason")},
        "courses": [{k: c.get(k) for k in ("course_id", "title", "slug", "topic", "reason")} for c in s.get("courses", [])],
    } for s in plan["slots"]]
    predictions = [{"ny_time": s["ny_time"], **{p: {"visits": v.get("visits"), "enroll_clicks": v.get("enroll_clicks")} for p, v in s.get("predictions", {}).items()}} for s in plan["slots"]]
    change_list = [{k: c.get(k) for k in ("key", "old", "new", "reason", "change_id") if k in c} for c in (changes or [])]
    change_ids = [c["change_id"] for c in change_list if c.get("change_id") is not None]
    plan_row = {
        "run_date": plan["date"],
        "mode": mode,
        "source": plan.get("source", ""),
        "picks": json.dumps(picks, ensure_ascii=False),
        "predictions": json.dumps(predictions),
        "best_hours": json.dumps(plan.get("best_hours_ny", {})),
        "changes": json.dumps(change_list, ensure_ascii=False),
        "change_ids": json.dumps(change_ids) if change_ids else None,
    }
    return weight_row, plan_row


def insert_rows(rows, connect=None):
    """Adds the rows (INSERT only). Returns the new ids, or None when not configured or on a database error."""
    if connect is None:
        if not configured():
            return None
        import pymysql
        connect = lambda: pymysql.connect(  # noqa: E731
            host=os.environ["SD_AGENTS_DB_HOST"], port=int(os.environ.get("SD_AGENTS_DB_PORT") or 3306),
            user=os.environ["SD_AGENTS_DB_USER"], password=os.environ["SD_AGENTS_DB_PASSWORD"],
            database=os.environ["SD_AGENTS_DB_NAME"], charset="utf8mb4", connect_timeout=10)
    try:
        db = connect()
        try:
            ids = {}
            with db.cursor() as cur:
                for table, row in rows:
                    cols = TABLE_COLUMNS[table]
                    cur.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})", [row[c] for c in cols])
                    ids[table] = cur.lastrowid
            db.commit()
            return ids
        finally:
            db.close()
    except Exception as e:  # noqa: BLE001 - history must never stop a run
        print(f"history: not saved ({type(e).__name__}: {str(e)[:120]})")
        return None


def record_run(plan, mode, weights, changes=None, connect=None):
    weight_row, plan_row = rows_for(plan, mode, weights, changes)
    ids = insert_rows([("agent_weights", weight_row), ("agent_plans", plan_row)], connect)
    if ids:
        print(f"history: agent_weights #{ids['agent_weights']}, agent_plans #{ids['agent_plans']} ({mode})")
    elif not configured() and connect is None:
        print("history: database not set up (SD_AGENTS_DB_*), kept state/ files only")
    return ids
