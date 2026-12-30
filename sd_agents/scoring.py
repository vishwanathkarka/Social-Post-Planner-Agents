# All the scoring maths lives here. No network or file access,
# so every rule can be tested on its own.

import hashlib
import math
import re

# Keywords used to guess a course's topic from its title.
TOPICS = {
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

LANGUAGE_TAG = re.compile(r"^\s*\[(AR|FR|ES|TR|DE|PT|IT|JA|RU)\]", re.I)
FOREIGN_WORDS = re.compile(r"\b(cours|avec|pour|und|für|mit|einführen|con|para|curso|ile|yapay|zeka|"
                           r"ingénierie|projets|construye|aplicación|auditoria|avançada|deutsch lernen)\b", re.I)


def get_topic(title):
    text = " " + title.lower() + " "
    best_topic = "other"
    best_count = 0
    for topic, words in TOPICS.items():
        count = 0
        for word in words:
            if re.search(r"(?<![a-z])" + re.escape(word), text):
                count += 1
        if count > best_count:
            best_topic = topic
            best_count = count
    return best_topic


def is_non_english(title):
    if LANGUAGE_TAG.match(title) or FOREIGN_WORDS.search(title):
        return True
    letters = [ch for ch in title if ch.isalpha()]
    if not letters:
        return False
    non_latin = [ch for ch in letters if ord(ch) > 0x024F]
    return len(non_latin) / len(letters) > 0.3


# ---------------- course picker ----------------

# How much each signal counts. The last four are only used when the data has them.
COURSE_WEIGHTS = {
    "interest": 0.35,     # click rate on the site today
    "topic_prior": 0.20,  # how this topic clicked over the last 30 days
    "trend": 0.15,        # topic clicking better today than usual
    "demand": 0.10,       # views today
    "members": 0.05,      # signed-in members clicked it
    "rating": 0.10,
    "reviews": 0.05,
    "price": 0.05,
    "expiry": 0.10,
}


def topic_totals(courses):
    totals = {}
    for course in courses:
        topic = get_topic(course["title"])
        if topic not in totals:
            totals[topic] = {"views": 0, "clicks": 0, "count": 0}
        totals[topic]["views"] += course.get("views", 0)
        totals[topic]["clicks"] += course.get("clicks", 0)
        totals[topic]["count"] += 1
    return totals


def score_courses(candidates, history, topic_weights, skip_ids):
    # Score today's courses. Returns a list of dicts, best first.
    month = topic_totals(history)
    today = topic_totals(candidates)

    best_month_rate = 1
    if month:
        best_month_rate = max(t["clicks"] / t["count"] for t in month.values()) or 1
    max_views = max([c.get("views", 0) for c in candidates] + [1])

    results = []
    for course in candidates:
        if course["course_id"] in skip_ids:
            continue  # posted in the last few days

        views = course.get("views", 0)
        clicks = course.get("clicks", 0)
        topic = get_topic(course["title"])
        parts = {}

        # Smoothed click rate, so 1 click from 1 view doesn't beat 6 from 12.
        click_rate = (clicks + 1) / (views + 5)
        parts["interest"] = min(1.0, click_rate / 0.5)

        if topic in month:
            parts["topic_prior"] = (month[topic]["clicks"] / month[topic]["count"]) / best_month_rate
        else:
            parts["topic_prior"] = 0.3

        if topic in month and month[topic]["views"]:
            month_rate = (month[topic]["clicks"] + 1) / (month[topic]["views"] + 5)
            today_rate = (today[topic]["clicks"] + 1) / (today[topic]["views"] + 5)
            parts["trend"] = max(0.0, min(1.0, 0.5 * today_rate / month_rate))
        else:
            parts["trend"] = 0.5

        parts["demand"] = math.log1p(views) / math.log1p(max_views)  # log so bot spikes don't win
        parts["members"] = 1.0 if course.get("member_clicks") else 0.0

        # Optional fields, only if the data source gives them.
        if course.get("rating") is not None:
            parts["rating"] = max(0.0, (course["rating"] - 3.5) / 1.5)
        if course.get("reviews") is not None:
            parts["reviews"] = min(1.0, math.log1p(course["reviews"]) / math.log1p(5000))
        if course.get("original_price") is not None:
            parts["price"] = min(1.0, math.log1p(course["original_price"]) / math.log1p(200))
        if course.get("hours_left") is not None:
            hours = course["hours_left"]
            parts["expiry"] = 1.0 if hours < 24 else 0.4 if hours < 72 else 0.1

        total = sum(COURSE_WEIGHTS[k] * v for k, v in parts.items())
        weight_sum = sum(COURSE_WEIGHTS[k] for k in parts)
        score = total / weight_sum * topic_weights.get(topic, 1.0)

        if is_non_english(course["title"]):
            score *= 0.6  # our captions are English
            parts["non_english"] = 1.0

        results.append({
            "course_id": course["course_id"],
            "title": course["title"],
            "views": views,
            "clicks": clicks,
            "rating": course.get("rating"),
            "topic": topic,
            "score": round(score, 4),
            "parts": {k: round(v, 3) for k, v in parts.items()},
        })

    for item in results:
        item["reason"] = course_reason(item)
    results.sort(key=lambda item: item["score"], reverse=True)
    return results


def course_reason(item):
    topic = item["topic"].replace("_", " ")
    labels = {
        "interest": f"{item['clicks']} of {item['views']} visitors clicked today",
        "topic_prior": f"{topic} courses clicked well this month",
        "trend": f"{topic} is clicking above its usual rate today",
        "demand": f"{item['views']} views today",
        "members": "signed-in members clicked it",
        "rating": f"rated {item['rating']}",
        "expiry": "coupon ends soon",
    }
    ranked = []
    for key, value in item["parts"].items():
        if key in labels:
            ranked.append((COURSE_WEIGHTS[key] * value, key))
    ranked.sort(reverse=True)
    return "; ".join(labels[key] for _, key in ranked[:2])


# ---------------- poster picker ----------------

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


def slot_mood(india_hour, plan_rules):
    # The posting plan rules are written in India time.
    for rule in plan_rules:
        for window in rule.get("when", {}).get("windows", []):
            start = int(window["start"][:2])
            end = int(window["end"][:2])
            if start <= india_hour < end:
                name = rule.get("name", "").lower()
                if "urgen" in name or "expire" in name:
                    return "urgency"
                if "top rated" in name:
                    return "top_rated"
    return "any"


def name_has_any(name, words):
    name = name.lower()
    return 1.0 if any(word in name for word in words) else 0.0


# Template tags (mood:urgent, ...) that fit each slot mood.
MOOD_TAGS = {"urgency": "mood:urgent", "top_rated": "mood:pro"}
WARMUP_POSTS = 5


def stats_by_key(stats):
    """poster_template_stats rows -> {scheduler key: {"posts": n, "clicks": n}} summed over platforms."""
    out = {}
    for row in (stats or {}).get("rows", []) if isinstance(stats, dict) else []:
        cur = out.setdefault(row["template_key"], {"posts": 0, "clicks": 0})
        cur["posts"] += int(row.get("posts") or 0)
        cur["clicks"] += int(row.get("clicks") or 0)
    return out


def score_posters(templates, course_count, topic, mood, template_weights, used_recently, seed, stats=None):
    """Ranks active templates for a slot. Tags (mood:..., occasion:...) and posting stats are used when present."""
    counts = stats_by_key(stats)
    results = []
    for template in templates:
        if not template.get("active"):
            continue
        needs = template.get("required_courses") or 0
        if course_count == 1 and needs != 1:
            continue
        if course_count > 1 and not (2 <= needs <= course_count):
            continue

        name = template["name"]
        key = template["key"]
        tags = template.get("tags") or []
        mood_fit = name_has_any(name, MOOD_WORDS.get(mood, [])) if mood != "any" else 0.5
        if MOOD_TAGS.get(mood) in tags:
            mood_fit = 1
        topic_fit = name_has_any(name, TOPIC_POSTER_WORDS.get(topic, []))
        learned = template_weights.get(key, 1.0)  # 1.0 means no history yet
        posted = counts.get(template.get("scheduler_key") or f"scene:{key}", {"posts": 0, "clicks": 0})
        fresh = 0.0 if key in used_recently else 1.0
        # Small fixed "random" bit so ties rotate from day to day.
        jitter = int(hashlib.sha1((seed + key).encode()).hexdigest()[:4], 16) / 0xFFFF

        score = 0.30 * mood_fit + 0.25 * topic_fit + 0.25 * min(learned, 2) / 2 + 0.10 * fresh + 0.10 * jitter

        why = []
        if mood_fit == 1:
            why.append(f"fits the {mood.replace('_', ' ')} slot")
        if topic_fit == 1:
            why.append(f"suits {topic.replace('_', ' ')} courses")
        if learned > 1.05:
            why.append("did well before")
        if posted["posts"] < WARMUP_POSTS:
            why.append(f"still in warm-up ({posted['posts']} posts)")
        if not why:
            why.append("fresh template for variety" if fresh else "best remaining fit")

        results.append({
            "key": key,
            "scheduler_key": template.get("scheduler_key"),
            "name": name,
            "required_courses": needs,
            "tags": tags,
            "posts": posted["posts"],
            "clicks": posted["clicks"],
            "score": round(score, 4),
            "reason": ", ".join(why),
        })
    results.sort(key=lambda item: item["score"], reverse=True)
    return results


# ---------------- click predictor ----------------

def hourly_rates(hours_data, days=30):
    # Average visits from our posts per platform per UTC hour, per day.
    rates = {}
    for row in hours_data["hours"]:
        for platform, visits in row.get("bySource", {}).items():
            rates.setdefault(platform, {})[row["hour"]] = visits / days
    return rates


def enroll_rates(source_data):
    # Share of post visits that go on to click Enroll, per platform.
    rates = {}
    for source in source_data.get("sources", []):
        if source.get("kind") == "post" and source.get("visits"):
            rates[source["label"].lower()] = source["clicks"] / source["visits"]
    return rates


def predict(platform, utc_hour, course_score, template_key, rates, slot_adj, template_weights, enroll):
    base = rates.get(platform, {}).get(utc_hour, 0.0)
    adjust = slot_adj.get(platform, {}).get(str(utc_hour), 1.0)
    course_factor = 0.7 + 0.6 * min(1.0, course_score / 0.6)
    poster_factor = template_weights.get(template_key, 1.0)
    visits = base * adjust * course_factor * poster_factor
    return {
        "visits": round(visits, 1),
        "enroll_clicks": round(visits * enroll.get(platform, 0.0), 1),
        "base": round(base, 2),
        "slot_adj": round(adjust, 2),
        "course_mult": round(course_factor, 2),
        "poster_mult": round(poster_factor, 2),
    }


# ---------------- learner ----------------

def update(old, actual, predicted, rate, low, high):
    # Move the weight part of the way towards actual / predicted, within limits.
    ratio = (actual + 1) / (predicted + 1)
    new = old * ratio ** rate
    return round(max(low, min(high, new)), 4)
