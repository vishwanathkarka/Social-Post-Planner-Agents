"""Pure scoring functions. No I/O here, so every agent's logic is easy to test
and to explain: each function returns a number plus the reasons behind it."""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------- topics
TOPICS: dict[str, list[str]] = {
    "ai": ["ai", "llm", "gpt", "genai", "generative", "agent", "agentic", "machine learning",
           "ml", "neural", "prompt", "chatbot", "ollama", "deepseek", "midjourney", "nvidia", "mlops"],
    "cloud_devops": ["aws", "azure", "gcp", "google cloud", "az-", "kubernetes", "devops", "terraform",
                     "docker", "cloud", "linux", "server"],
    "security": ["security", "hacking", "cyber", "pentest", "penetration", "comptia", "sc-", "iso 27001",
                 "crisc", "bug bounty", "kali"],
    "data": ["data", "sql", "mysql", "power bi", "excel", "databricks", "spark", "analytics", "big data"],
    "programming": ["python", "java", "javascript", "react", "node", "php", "laravel", "web", "html",
                    "spring", "full stack", "mobile app", "selenium", "qa", "sdet", "cobol", "scraping"],
    "business": ["marketing", "seo", "finance", "management", "leadership", "sales", "salesforce",
                 "business", "product", "youtube", "ads", "banking", "accounting"],
    "languages": ["german", "english", "deutsch", "language"],
    "design": ["design", "ux", "ui", "autocad", "solidworks", "game"],
}

LANG_TAG = re.compile(r"^\s*\[(AR|FR|ES|TR|DE|PT|IT|JA|RU)\]", re.I)


def topic_of(title: str) -> str:
    t = " " + title.lower() + " "
    best, hits = "other", 0
    for topic, words in TOPICS.items():
        n = sum(1 for w in words if re.search(r"(?<![a-z])" + re.escape(w), t))
        if n > hits:
            best, hits = topic, n
    return best


FOREIGN_WORDS = re.compile(r"\b(cours|avec|pour|und|für|mit|einführen|con|para|curso|ile|yapay|zeka|"
                           r"ingénierie|projets|construye|aplicación|auditoria|avançada|deutsch lernen)\b", re.I)


def is_non_english(title: str) -> bool:
    if LANG_TAG.match(title) or FOREIGN_WORDS.search(title):
        return True
    letters = [c for c in title if c.isalpha()]
    return bool(letters) and sum(ord(c) > 0x024F for c in letters) / len(letters) > 0.3


# ---------------------------------------------------------------- course picker
DEFAULT_COURSE_WEIGHTS = {
    "interest": 0.35,     # smoothed click-through on the site today
    "topic_prior": 0.20,  # how this topic clicked over the last 30 days
    "trend": 0.15,        # topic doing better today than its 30-day normal
    "demand": 0.10,       # views today (log, so bot spikes don't dominate)
    "members": 0.05,      # signed-in members clicked it
    # used only when the data source provides them (see README "Data gaps"):
    "rating": 0.10,
    "reviews": 0.05,
    "price": 0.05,
    "expiry": 0.10,
}


@dataclass
class Course:
    course_id: str
    title: str
    views: int = 0
    clicks: int = 0
    member_clicks: int = 0
    rating: float | None = None
    reviews: int | None = None
    original_price: float | None = None
    hours_left: float | None = None
    topic: str = ""
    score: float = 0.0
    parts: dict = field(default_factory=dict)
    reason: str = ""


def topic_stats(rows: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in rows:
        t = topic_of(r["title"])
        s = out.setdefault(t, {"views": 0, "clicks": 0, "n": 0})
        s["views"] += r.get("views", 0)
        s["clicks"] += r.get("clicks", 0)
        s["n"] += 1
    return out


def score_courses(candidates: list[dict], history_30d: list[dict], topic_weights: dict[str, float],
                  recently_posted: set[str], weights: dict | None = None) -> list[Course]:
    w = {**DEFAULT_COURSE_WEIGHTS, **(weights or {})}
    hist = topic_stats(history_30d)
    today = topic_stats(candidates)
    max_hist = max((s["clicks"] / s["n"] for s in hist.values()), default=1) or 1
    max_views = max((c.get("views", 0) for c in candidates), default=1) or 1

    courses: list[Course] = []
    for r in candidates:
        if r["course_id"] in recently_posted:
            continue  # plan: skip courses posted recently
        c = Course(**{k: r.get(k) for k in ("course_id", "title")},
                   views=r.get("views", 0), clicks=r.get("clicks", 0),
                   member_clicks=r.get("member_clicks", 0),
                   rating=r.get("rating"), reviews=r.get("reviews"),
                   original_price=r.get("original_price"), hours_left=r.get("hours_left"))
        c.topic = topic_of(c.title)
        p: dict[str, float] = {}
        # Bayesian-smoothed CTR: 1 click / 5 views prior, so 1/1 doesn't beat 6/12.
        ctr = (c.clicks + 1) / (c.views + 5)
        p["interest"] = min(1.0, ctr / 0.5)
        h = hist.get(c.topic)
        p["topic_prior"] = (h["clicks"] / h["n"]) / max_hist if h else 0.3
        if h and h["views"]:
            hist_ctr = (h["clicks"] + 1) / (h["views"] + 5)
            td = today[c.topic]
            today_ctr = (td["clicks"] + 1) / (td["views"] + 5)
            p["trend"] = max(0.0, min(1.0, 0.5 * today_ctr / hist_ctr))
        else:
            p["trend"] = 0.5
        p["demand"] = math.log1p(c.views) / math.log1p(max_views)
        p["members"] = 1.0 if c.member_clicks else 0.0
        if c.rating is not None:
            p["rating"] = max(0.0, (c.rating - 3.5) / 1.5)
        if c.reviews is not None:
            p["reviews"] = min(1.0, math.log1p(c.reviews) / math.log1p(5000))
        if c.original_price is not None:
            p["price"] = min(1.0, math.log1p(c.original_price) / math.log1p(200))
        if c.hours_left is not None:
            p["expiry"] = 1.0 if c.hours_left < 24 else 0.4 if c.hours_left < 72 else 0.1

        used = {k: v for k, v in p.items() if k in w}
        base = sum(w[k] * v for k, v in used.items()) / sum(w[k] for k in used)
        mult = topic_weights.get(c.topic, 1.0)
        if is_non_english(c.title):
            mult *= 0.6  # English captions; non-English courses click less
            p["non_english"] = 1.0
        c.score = round(base * mult, 4)
        c.parts = {k: round(v, 3) for k, v in p.items()}
        c.reason = _course_reason(c, w)
        courses.append(c)
    courses.sort(key=lambda x: x.score, reverse=True)
    return courses


def _course_reason(c: Course, w: dict) -> str:
    labels = {
        "interest": f"{c.clicks} of {c.views} visitors clicked today",
        "topic_prior": f"{c.topic.replace('_', ' ')} courses clicked well this month",
        "trend": f"{c.topic.replace('_', ' ')} is clicking above its usual rate today",
        "demand": f"{c.views} views today",
        "members": "signed-in members clicked it",
        "rating": f"rated {c.rating}",
        "expiry": "coupon ends soon",
    }
    ranked = sorted(((w.get(k, 0) * v, k) for k, v in c.parts.items() if k in labels), reverse=True)
    return "; ".join(labels[k] for _, k in ranked[:2])


# ---------------------------------------------------------------- poster picker
MOOD_WORDS = {
    "urgency": ["countdown", "24 hours", "calendar", "notification", "clock", "big number", "breaking",
                "caution", "price tag", "coupon", "receipt", "progress"],
    "top_rated": ["top rated", "podium", "award", "hero", "spotlight", "trading cards", "magazine",
                  "museum", "scoreboard"],
}
TOPIC_POSTER_WORDS = {
    "ai": ["brain", "gemini", "holo", "console", "level up", "skill tree", "pixel", "3d"],
    "cloud_devops": ["console", "kanban", "metro", "roadmap", "toolkit", "desk"],
    "security": ["vault", "evidence", "caution", "404", "boss fight", "unmasking"],
    "data": ["big number", "venn", "scoreboard", "checklist", "chart", "progress"],
    "programming": ["search bar", "404", "desk", "console", "chat thread", "notebook"],
    "business": ["newspaper", "receipt", "market", "price", "boarding pass", "whiteboard"],
    "languages": ["alphabet", "passport", "chalkboard", "sticky", "notebook"],
    "design": ["print", "pop art", "pencil", "gallery", "crayon", "scrapbook"],
}


def slot_mood(ist_hour: int, plan_rules: list[dict]) -> str:
    """Read his posting plan (times in India time) and turn a rule into a mood."""
    for rule in plan_rules:
        for win in rule.get("when", {}).get("windows", []):
            a, b = int(win["start"][:2]), int(win["end"][:2])
            if a <= ist_hour < b:
                name = rule.get("name", "").lower()
                if "urgen" in name or "expire" in name:
                    return "urgency"
                if "top rated" in name:
                    return "top_rated"
    return "any"


def _hits(name: str, words: list[str]) -> float:
    n = name.lower()
    return min(1.0, sum(1 for w in words if w in n) / 1.0)


def score_posters(templates: list[dict], n_courses: int, topic: str, mood: str,
                  template_weights: dict[str, float], used_recently: set[str], seed: str) -> list[dict]:
    out = []
    for t in templates:
        if not t.get("active"):
            continue
        need = t.get("required_courses") or 0
        if n_courses == 1 and need != 1:
            continue
        if n_courses > 1 and not (2 <= need <= n_courses):
            continue
        name = t["name"]
        mood_fit = _hits(name, MOOD_WORDS.get(mood, [])) if mood != "any" else 0.5
        topic_fit = _hits(name, TOPIC_POSTER_WORDS.get(topic, []))
        learned = template_weights.get(t["key"], 1.0)  # 1.0 = no evidence yet
        fresh = 0.0 if t["key"] in used_recently else 1.0
        # small deterministic jitter so ties rotate day to day (exploration)
        jitter = int(hashlib.sha1((seed + t["key"]).encode()).hexdigest()[:4], 16) / 0xFFFF
        score = 0.30 * mood_fit + 0.25 * topic_fit + 0.25 * min(learned, 2) / 2 + 0.10 * fresh + 0.10 * jitter
        why = []
        if mood_fit >= 1:
            why.append(f"fits the {mood.replace('_', ' ')} slot")
        if topic_fit >= 1:
            why.append(f"suits {topic.replace('_', ' ')} courses")
        if learned > 1.05:
            why.append("did well before")
        if not why:
            why.append("fresh template for variety" if fresh else "best remaining fit")
        out.append({"key": t["key"], "scheduler_key": t.get("scheduler_key"), "name": name,
                    "required_courses": need, "score": round(score, 4), "reason": ", ".join(why)})
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


# ---------------------------------------------------------------- engagement predictor
def hourly_rates(hours_30d: dict, days: int = 30) -> dict[str, dict[int, float]]:
    """Average visits from posts per platform per UTC hour, per day."""
    rates: dict[str, dict[int, float]] = {}
    for row in hours_30d["hours"]:
        for src, n in row.get("bySource", {}).items():
            rates.setdefault(src, {})[row["hour"]] = n / days
    return rates


def enroll_rates(clicks_by_source: dict) -> dict[str, float]:
    out = {}
    for s in clicks_by_source.get("sources", []):
        if s.get("kind") == "post" and s.get("visits"):
            out[s["label"].lower()] = s["clicks"] / s["visits"]
    return out


def predict(platform: str, utc_hour: int, course_score: float, template_key: str,
            rates: dict, slot_adj: dict, template_weights: dict, enroll: dict) -> dict:
    base = rates.get(platform, {}).get(utc_hour, 0.0)
    adj = slot_adj.get(platform, {}).get(str(utc_hour), 1.0)
    course_mult = 0.7 + 0.6 * min(1.0, course_score / 0.6)
    poster_mult = template_weights.get(template_key, 1.0)
    visits = base * adj * course_mult * poster_mult
    return {"visits": round(visits, 1), "enroll_clicks": round(visits * enroll.get(platform, 0.0), 1),
            "base": round(base, 2), "slot_adj": round(adj, 2), "course_mult": round(course_mult, 2),
            "poster_mult": round(poster_mult, 2)}


# ---------------------------------------------------------------- learner
def update(old: float, actual: float, predicted: float, lr: float, lo: float, hi: float) -> float:
    """Multiplicative update: move part of the way toward actual/predicted."""
    ratio = (actual + 1) / (predicted + 1)
    return round(max(lo, min(hi, old * ratio ** lr)), 4)
