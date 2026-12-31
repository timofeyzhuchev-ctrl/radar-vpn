"""Bounded search telemetry. No messages, identifiers or model actions in prompts."""

from collections import Counter
import hashlib
import re
import time

WORDS = frozenset(
    "vpn впн vless vmess reality wireguard openvpn shadowsocks xray v2ray hysteria2 proxy прокси бот bot free trial test пробный бесплатно тест доступ сервер server".split()
)
ANCHORS = WORDS - set(
    "бот bot free trial test пробный бесплатно тест доступ сервер server".split()
)
TRIAL_TERMS = (
    "vpn бот", "free vpn", "vpn пробный", "впн бесплатно",
    "vpn trial", "vpn тест", "впн пробный", "vpn доступ",
)
FLAGS = {
    "trial": r"\btrial\b|пробн|тестов\w* (доступ|период)",
    "paid_only": r"только платн|paid only|no free|без бесплатн",
    "payment": r"оплат|купить|\bpaid\b|₽",
    "partner": r"партн[её]р|partner|reseller",
    "api": r"\bapi\b",
    "free": r"бесплат|\bfree\b",
}
TAGS = ("trial", "paid_only", "partner_api", "unknown")
FIELDS = (
    "searches",
    "matches",
    "new",
    "reviewed",
    "candidates",
    "deferred",
    "paid_name",
    "paid_menu",
    "menu_candidate",
    "approved",
    "paid",
    "restricted",
    "existing",
    "unsupported",
    "menu",
    "compatible",
    "timeout",
    "error",
    "flood",
    "blocked",
    "start_sent",
    "callback_attempt",
    "feed_received",
    "first_verified",
    "no_verified_nodes",
    "no_response",
    "ambiguous_response",
    "pre_start_rejected",
)
DIAG = (
    "no_data",
    "no_matches",
    "filters",
    "menu",
    "timeout",
    "flood",
    "error",
    "compatible",
)
hours = {}
performance = {}
profiles = {}
seen = {}
# Local, bounded distinct counts for the same hour buckets as totals().
# Only the counts leave this module in reports and model prompts.
review_hours = {}


def distinct_reviews():
    hour = int(time.time() // 3600)
    for key, stamp in list(review_hours.items()):
        if not 0 <= hour - stamp < 24:
            review_hours.pop(key)
    return len(review_hours)


def record_review(uid):
    count("reviewed")
    distinct_reviews()
    key = hashlib.sha256(str(uid).encode()).hexdigest()[:24]
    review_hours.pop(key, None)
    review_hours[key] = int(time.time() // 3600)
    if len(review_hours) > 1024:
        review_hours.pop(next(iter(review_hours)))


def terms(items):
    result = []
    if not isinstance(items, list):
        return result
    for value in items[:30]:
        if not isinstance(value, str) or len(value) > 32:
            continue
        words = value.casefold().split()
        if 1 <= len(words) <= 2 and set(words) <= WORDS and ANCHORS.intersection(words):
            phrase = " ".join(words)
            if phrase not in result:
                result.append(phrase)
    return result


def count(key, n=1):
    if key not in FIELDS or type(n) is not int or n < 0:
        return
    from .daily import calendar
    calendar.add("tg_" + key, n)
    hour = int(time.time() // 3600)
    hours.setdefault(hour, Counter())[key] += n
    for old in list(hours):
        if not 0 <= hour - old < 24:
            hours.pop(old, None)


def totals():
    hour = int(time.time() // 3600)
    result = Counter()
    for h, values in list(hours.items()):
        if 0 <= hour - h < 24:
            result.update(values)
    return {k: result[k] for k in FIELDS}


def choose(state, cursor, default):
    if not 0 <= time.time() - state.get("at", 0) < 86400:
        return default
    candidates = terms(state.get("telegram"))
    if not candidates:
        return default
    fresh = [q for q in candidates if q not in performance]
    if fresh:
        return fresh[0]
    # A repeatedly empty term rests for six hours when other terms exist.
    due = [
        q for q in candidates if time.time() - performance[q][2] >=
        (21600 if performance[q][0] >= 3 and performance[q][1] == 0 else 3600)
    ] or candidates
    if cursor % 3 == 0:
        return min(due, key=lambda q: performance[q][2])

    def rank(q):
        attempts, added, last = performance[q]
        return ((added + 1) / (attempts + 2), -last)

    return max(due, key=rank)


def results(term, users, individual):
    now = int(time.time())
    names = {
        u.username.lower()
        for u in users
        if getattr(u, "bot", False)
        and re.fullmatch("[a-zA-Z0-9_]{3,32}", getattr(u, "username", "") or "")
        and not any(
            getattr(u, k, False) for k in ("fake", "scam", "deleted", "restricted")
        )
    }
    added = sum(now - seen.get(name, 0) >= 7 * 86400 for name in names)
    for name in names:
        seen.pop(name, None)
        seen[name] = now
    while len(seen) > 512:
        seen.pop(next(iter(seen)))
    if individual:
        count("searches")
        count("matches", len(names))
        count("new", added)
    valid = terms([term])
    if valid:
        key = valid[0]
        attempts, total, _ = performance.pop(key, (0, 0, 0))
        performance[key] = [attempts + 1, total + added, now]
        while len(performance) > 96:
            performance.pop(next(iter(performance)))


def observe(name, profile):
    if not re.fullmatch("[a-zA-Z0-9_]{3,32}", name):
        return
    text = (
        (getattr(profile, "about", "") or "")[:500]
        + " "
        + (getattr(getattr(profile, "bot_info", None), "description", "") or "")[:500]
    )
    flags = sorted(k for k, v in FLAGS.items() if re.search(v, text, re.I))
    profiles.pop(name, None)
    profiles[name] = flags
    while len(profiles) > 48:
        profiles.pop(next(iter(profiles)))


def signals():
    groups = []
    for flags in reversed(list(profiles.values())):
        if flags not in groups:
            groups.append(flags)
    return groups[:12]


def validated_groups(groups):
    return [sorted(set(row).intersection(FLAGS)) for row in groups[:12]]


def category(tag, flags):
    if tag == "partner_api" and {"partner", "api"} <= set(flags):
        return tag
    if (
        tag in ("paid_only", "trial")
        and tag in flags
        and not {"paid_only", "trial"} <= set(flags)
    ):
        return tag
    return "unknown"


def diagnosis(counts):
    if counts["flood"]:
        return "flood"
    if counts["timeout"]:
        return "timeout"
    if counts["error"]:
        return "error"
    if counts["compatible"]:
        return "compatible"
    if not counts["searches"]:
        return "no_data"
    if not counts["matches"]:
        return "no_matches"
    if counts["menu"]:
        return "menu"
    return "filters"


def report(state):
    mapped = {tuple(x["signals"]): x["type"] for x in state.get("botClasses", [])}
    return dict(
        counts=totals(),
        uniqueReviews=distinct_reviews(),
        localDiagnosis=diagnosis(totals()),
        dailySnapshot=state.get("counterSnapshot", {}),
        terms=terms(state.get("telegram")),
        ranking=sorted(
            ([k, *v[:2]] for k, v in performance.items()),
            key=lambda row: row[2] / row[1],
            reverse=True,
        )[:10],
        bots=[
            dict(name=name, kind=mapped.get(tuple(flags), "unknown"))
            for name, flags in reversed(list(profiles.items()))
        ][:16],
        diagnosis=state.get("diagnosis"),
        at=state.get("at", 0),
    )


def snapshot():
    distinct_reviews()
    return dict(
        reviewHours=dict(review_hours),
        hours={str(k): dict(v) for k, v in hours.items()},
        performance=performance,
        profiles=profiles,
        seen=seen,
    )


def restore(data):
    hour = int(time.time() // 3600)
    for key, stamp in list(data.get("reviewHours", {}).items())[-1024:]:
        if re.fullmatch("[0-9a-f]{24}", key) and type(stamp) is int and 0 <= hour - stamp < 24:
            review_hours[key] = stamp
    for key, values in data.get("hours", {}).items():
        if key.isdecimal() and 0 <= hour - int(key) < 24:
            hours[int(key)] = Counter(
                {
                    k: v
                    for k, v in values.items()
                    if k in FIELDS and type(v) is int and v >= 0
                }
            )
    for key, values in list(data.get("performance", {}).items())[-96:]:
        if (
            terms([key]) == [key]
            and isinstance(values, list)
            and len(values) == 3
            and all(type(v) is int and v >= 0 for v in values)
            and values[0]
        ):
            performance[key] = values
    for key, flags in list(data.get("profiles", {}).items())[-48:]:
        if re.fullmatch("[a-zA-Z0-9_]{3,32}", key):
            profiles[key] = validated_groups([flags])[0]
    for key, stamp in list(data.get("seen", {}).items())[-512:]:
        if re.fullmatch("[a-z0-9_]{3,32}", key) and type(stamp) is int:
            seen[key] = stamp
