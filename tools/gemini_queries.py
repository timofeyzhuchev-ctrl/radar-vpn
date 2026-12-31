"""Standalone adult-operator utility. No Google Search grounding and no RADAR account data."""

import json
import getpass
import sys
import httpx
from backend.search_terms import VOCAB, validated
from backend import public_insights, tg_metrics

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent"
PROMPT = (
    "Suggest up to 12 distinct short GitHub repository search queries for legal "
    "free public VPN directories published with permission to redistribute. "
    "Start with two short queries including russia or russian for verified Russian exit IPs, "
    "especially VLESS REALITY TCP. Prefer exit-country catalogues over entry-only nodes. "
    "Include one query for authorized provider trial APIs, "
    "and one for public multihop nodes. Country words are only discovery clues. "
    "Include official free provider APIs, documented free trials with authorized automation, "
    "and legal public feeds for different protocols. Avoid payment, resellers, secrets, "
    "credentials and personal accounts. Do not output any domain names. "
    "Use plain strings for each query. Each has 2-6 words including free or public. "
    "Choose words exclusively from: " + ", ".join(sorted(VOCAB))
)


def suggest(
    client,
    key,
    *,
    successful=(),
    exhausted=(),
    groups=(),
    classifications=None,
    telegram=None
):
    prompt = PROMPT
    # These lists can only contain vocabulary validated for public repository search.
    for name, values in [
        ("Explore variants of", successful),
        ("Avoid repeating", exhausted),
    ]:
        phrases = validated(list(values)[:5])
        if phrases:
            prompt += "\n" + name + " these queries: " + ", ".join(phrases) + "."

    signals = public_insights.safe_groups(groups)
    if signals:
        prompt += (
            "\nReturn an object with queries (the array above) and classes (one string per signal list, in order). "
            "Classify these public documentation indicators as trial-api, public-feed, documentation, unclear, or exclude. "
            "Do not infer eligibility or approval. Signal lists: " + json.dumps(signals)
        )
    # Constrain the model response independently of the local allowlist.
    queries = {
        "type": "array",
        "minItems": 1,
        "maxItems": 12,
        "items": {"type": "string"},
    }
    schema = queries
    if signals:
        schema = {
            "type": "object",
            "required": ["queries", "classes"],
            "additionalProperties": False,
            "properties": {
                "queries": queries,
                "classes": {
                    "type": "array",
                    "minItems": len(signals),
                    "maxItems": len(signals),
                    "items": {
                        "type": "string",
                        "enum": [
                            "trial-api",
                            "public-feed",
                            "documentation",
                            "unclear",
                            "exclude",
                        ],
                    },
                },
            },
        }
    if telegram is not None:
        if not signals:
            schema = {
                "type": "object",
                "additionalProperties": False,
                "required": ["queries"],
                "properties": {"queries": queries},
            }
        groups = tg_metrics.validated_groups(tg_metrics.signals())
        counts = tg_metrics.totals()
        props = schema["properties"]
        props["telegram"] = {
            "type": "array",
            "minItems": 20,
            "maxItems": 30,
            "items": {"type": "string"},
        }
        props["diagnosis"] = {"type": "string", "enum": list(tg_metrics.DIAG)}
        prompt += (
            "\nAlso return telegram: 20-30 distinct public Telegram search keywords, "
            "each one or two words, e.g. vpn bot, впн, vless. Use only "
            + ", ".join(sorted(tg_metrics.WORDS))
            + ". Include a protocol or VPN word. "
            "Return diagnosis for individual discovery from aggregate counters only. "
            "Use no_data only when all counters are zero. Counters: " + json.dumps(counts)
        )
        if groups:
            props["botClasses"] = {
                "type": "array",
                "minItems": len(groups),
                "maxItems": len(groups),
                "items": {"type": "string", "enum": list(tg_metrics.TAGS)},
            }
            prompt += (
                "\nReturn botClasses, one advisory label per public description signal group. "
                "Use unknown if ambiguous. Never assume consent. Groups: "
                + json.dumps(groups)
            )
        schema["required"] = list(props)
    response = client.post(
        ENDPOINT,
        headers={"x-goog-api-key": key},
        json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": schema,
                "maxOutputTokens": 1500,
            },
        },
    )
    response.raise_for_status()
    parts = response.json()["candidates"][0]["content"]["parts"]
    phrases = json.loads(
        "".join(p.get("text", "") for p in parts if not p.get("thought"))
    )
    if telegram is not None:
        if not isinstance(phrases, dict) or set(phrases) != set(schema["properties"]):
            raise ValueError("schema")
        hints = phrases.pop("botClasses", [])
        if not isinstance(hints, list) or len(hints) != len(groups):
            raise ValueError("schema")
        labels = [
            dict(signals=row, type=tg_metrics.category(tag, row))
            for tag, row in zip(hints, groups)
        ]
        diagnosis = phrases.pop("diagnosis")
        if diagnosis not in tg_metrics.DIAG:
            raise ValueError("diagnosis")
        if not any(counts.values()):
            diagnosis = "no_data"
        telegram.update(
            telegram=tg_metrics.terms(phrases.pop("telegram")),
            botClasses=labels,
            diagnosis=diagnosis,
        )
        if not signals:
            phrases = phrases["queries"]
    if signals:
        if (
            not isinstance(phrases, dict)
            or set(phrases) != {"queries", "classes"}
            or not isinstance(phrases["classes"], list)
            or len(phrases["classes"]) != len(signals)
        ):
            raise ValueError("schema")
        if classifications is not None:
            classifications.extend(
                public_insights.categories(phrases.get("classes"), signals)
            )
        phrases = phrases.get("queries")
    if not isinstance(phrases, list):
        raise ValueError("format")
    output = []
    for phrase in phrases[:12]:
        try:
            output.extend(validated([phrase]))
        except ValueError:
            continue
    return validated(output)


def main():
    if (
        not sys.stdin.isatty()
        or input(
            "Вам есть 18 лет и у проекта отключена оплата? Введите ДА для одного запроса: "
        )
        != "ДА"
    ):
        return 1
    try:
        key = getpass.getpass("Новый ключ Gemini (не сохраняется): ").strip()
        if not key:
            return 1
        with httpx.Client(
            trust_env=False, timeout=25, follow_redirects=False
        ) as client:
            terms = suggest(client, key)
    except Exception:
        print(
            "Запрос не выполнен. Проверьте ключ и квоту. Повтора не будет.",
            file=sys.stderr,
        )
        return 1
    if not terms:
        print("Подходящих фраз нет.", file=sys.stderr)
        return 1
    print(
        "Проверьте фразы перед добавлением в настройки поиска RADAR.", file=sys.stderr
    )
    print("\n".join(terms))
    return 0


if __name__ == "__main__":
    sys.exit(main())
