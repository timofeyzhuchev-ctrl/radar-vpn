"""Standalone adult-operator utility. No Google Search grounding and no RADAR account data."""

import json
import getpass
import sys
import httpx
from backend.search_terms import VOCAB, validated

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent"
PROMPT = (
    "Suggest up to 12 distinct short GitHub repository search queries for legal "
    "free public VPN directories published with permission to redistribute. "
    "Include official free provider APIs, documented free trials with authorized automation, "
    "and legal public feeds for different protocols. Avoid payment, resellers, secrets, "
    "credentials and personal accounts. Do not output any domain names. "
    "Output a JSON array of plain strings. Each has 2-6 words including free or public. "
    "Choose words exclusively from: " + ", ".join(sorted(VOCAB))
)


def suggest(client, key, *, successful=(), exhausted=()):
    prompt = PROMPT
    # These lists can only contain vocabulary validated for public repository search.
    for name, values in [
        ("Explore variants of", successful),
        ("Avoid repeating", exhausted),
    ]:
        phrases = validated(list(values)[:5])
        if phrases:
            prompt += "\n" + name + " these queries: " + ", ".join(phrases) + "."

    response = client.post(
        ENDPOINT,
        headers={"x-goog-api-key": key},
        json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "maxOutputTokens": 1500,
            },
        },
    )
    response.raise_for_status()
    parts = response.json()["candidates"][0]["content"]["parts"]
    phrases = json.loads(
        "".join(p.get("text", "") for p in parts if not p.get("thought"))
    )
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
