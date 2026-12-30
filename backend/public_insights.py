"""Summarise public catalog evidence without forwarding text or identifiers to the model."""

import re

PATTERNS = {
    "free": r"free|бесплат|пробн|public",
    "trial": r"\btrial\b|пробн|тестовый период",
    "api": r"\bapi\b|openapi|swagger",
    "automation": r"automation|automated|автоматическ",
    "distribution": r"redistribut|распространение",
    "subscription": r"subscription|подписк",
    "authentication": r"api.key|bearer|авторизац|токен",
    "payment": r"\bpaid\b|purchase|credit card|premium|оплат|купить|\bплатный тариф|₽|\$\d",
    "restricted": r"private use|personal only|no redistribution|запрещ|только для личного",
    "documentation": r"documentation|документац|quickstart",
    "vless": r"\bvless\b",
    "reality": r"\breality\b",
    "vision": r"\bvision\b",
    "tcp": r"\btcp\b",
    "russia": r"\brussia(?:n)?\b|росси[яи]|🇷🇺",
    "vmess": r"\bvmess\b",
    "shadowsocks": r"shadowsocks",
    "trojan": r"\btrojan\b",
    "hysteria2": r"hysteria.?2|\bhy2\b",
    "wireguard": r"wireguard",
    "ikev2": r"ikev2",
    "openvpn": r"openvpn",
    "sing-box": r"sing.box",
    "clash": r"\bclash\b",
    "yaml": r"\byaml\b",
    "json": r"\bjson\b",
    "tuic": r"\btuic\b",
    "base64": r"\bbase64\b",
    "uri": r"\b(?:vless|vmess|ss|trojan|hysteria2|tuic)://",
    "ovpn": r"\.ovpn\b",
    "openapi": r"\b(?:openapi|swagger)\b",
    "quota": r"subscription-userinfo|traffic limit|лимит трафика",
    "manual": r"captcha|ручн[а-я]+ подтверждени",
}
seen = {}


def record(name, description, readme):
    text = (str(description or "")[:500] + " " + readme[:10000]).lower()
    flags = [key for key, pattern in PATTERNS.items() if re.search(pattern, text)]
    if "free" not in flags or not re.fullmatch(
        r"(?:(?:gitlab\.com|codeberg\.org)/)?[\w.-]+(?:/[\w.-]+){1,4}", name
    ):
        return False
    if "payment" in flags or "restricted" in flags:
        seen.pop(name, None)
        return False
    before = seen.pop(name, {})
    seen[name] = {"signals": flags, "reads": before.get("reads", 0) + 1}
    while len(seen) > 60:
        seen.pop(next(iter(seen)))
    return True


def safe_groups(groups):
    return [sorted({s for s in row if s in PATTERNS}) for row in groups[:8]]


def batch():
    groups = []
    for data in reversed(list(seen.values())):
        if data["signals"] not in groups:
            groups.append(data["signals"])
    return safe_groups(groups)


def categories(data, groups):
    rows = []
    if not isinstance(data, list):
        return []
    for i, tag in enumerate(data[: len(groups)]):
        if tag not in (
            "trial-api",
            "public-feed",
            "documentation",
            "unclear",
            "exclude",
        ):
            continue
        # Suggestions are for review only. Neither approval nor URLs come from the model.
        if tag == "trial-api" and not {"trial", "api"}.issubset(groups[i]):
            tag = "unclear"
        if tag == "public-feed" and "subscription" not in groups[i]:
            tag = "unclear"
        rows.append({"signals": groups[i], "type": tag})
    return rows


def overview(classifications):
    mapped = {tuple(x["signals"]): x["type"] for x in classifications}
    return [
        {
            "name": name,
            "reads": item["reads"],
            "signals": item["signals"],
            "kind": mapped.get(tuple(sorted(item["signals"])), "pending"),
            "formats": [s for s in item["signals"] if s in {
                "clash", "sing-box", "json", "yaml", "ovpn", "uri", "base64"
            }],
            "review": advice(item["signals"]),
        }
        for name, item in list(seen.items())[::-1][:12]
    ]


def advice(signals):
    # Never let classification imply authorization or trigger a provider request.
    flags = set(signals)
    if "manual" in flags:
        return "manual"
    if "authentication" in flags:
        return "credentials"
    if {"api", "trial"} <= flags:
        return "trial_docs"
    if "subscription" in flags:
        return "feed_docs"
    return "unknown"
