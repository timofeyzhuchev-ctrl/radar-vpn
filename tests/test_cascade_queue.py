"""Local fixtures only. No provider or Telegram requests."""

import unittest
import uuid
from unittest.mock import patch, AsyncMock
from urllib.parse import quote

from backend import app, adapters


def link(label, service="tcp"):
    return (
        "vless://"
        + str(uuid.uuid4())
        + "@example.org:443?security=tls&type="
        + service
        + "#"
        + quote(label)
    )


class CascadeQueue(unittest.IsolatedAsyncioTestCase):
    def test_labels_never_become_evidence(self):
        data = "\n".join(
            link(label) for label in ["🇷🇺", "RU 1", "Москва", "Brazil", "RUB"]
        )
        hints = set()
        result = adapters.records(data, ru_hints=hints)
        self.assertEqual(result, adapters.records(data))
        self.assertEqual(len(result), 5)
        self.assertEqual(len(hints), 3)
        self.assertLessEqual(hints, set(result))
        self.assertTrue(
            all("country" not in v and "checked" not in v for v in result.values())
        )

    def test_hint_requires_admitted_transport_and_exact_node(self):
        hints = set()
        data = link("RU", "ws") + "\n" + link("free") + "\n" + link("RU")
        self.assertEqual(len(adapters.records(data, 2, ru_hints=hints)), 2)
        self.assertFalse(hints)
        self.assertEqual(adapters.records("vless://broken#RU", ru_hints=hints), {})
        self.assertFalse(hints)

    async def test_only_top_level_public_feed(self):
        with patch.object(
            app, "fetch", AsyncMock(return_value=(link("RU"), 0))
        ), patch.object(app, "info", {}):
            public = await app.source("https://example.org/feed")
            self.assertEqual(set(public), public.hints)
            self.assertFalse((await app.source("channel:test")).hints)
            self.assertFalse(
                (await app.source("https://example.org/feed", nested=True)).hints
            )

    def test_budget_and_backoff(self):
        pool = {str(i): ({}, 0) for i in range(30)}
        pool["expired"] = ({}, 100)
        pool["pending"] = ({}, 0)
        pool["known"] = ({}, 0)
        pool["due"] = ({}, 0)
        with patch.object(
            app, "cascade_hints", set(pool) - {"known", "due"}
        ), patch.object(app, "retry_after", {"pending": 500}), patch.object(
            app, "pool", pool
        ), patch.object(
            app, "last_good", {"known": 399}
        ):
            due, fresh = app.next_batch(400, [dict(id="due", checked=1)], 6)
            self.assertEqual(due, ["due"])
            self.assertEqual(fresh[0], "known")
            self.assertEqual(len(fresh), 6)
            self.assertEqual(len(set(fresh)), 6)
            self.assertNotIn("expired", fresh)
            self.assertNotIn("pending", fresh)
            self.assertNotIn("due", fresh)

    def test_bounded_preference_and_no_priority_when_already_served(self):
        pool = {str(i): ({}, 0) for i in range(30)}
        hints = {"0", "1", "2", "3", "4"}
        calls = []

        def sample(keys, owners, count):
            calls.append((set(keys), count))
            return keys[:count]

        with patch.object(app, "pool", pool), patch.object(
            app, "cascade_hints", hints
        ), patch.object(app.discover, "weighted_sample", sample):
            _, fresh = app.next_batch(400, [], 12)
            self.assertEqual(calls[0], (hints, 2))
            self.assertEqual(calls[1][1], 10)
            self.assertFalse(set(fresh[:2]) & calls[1][0])
            calls.clear()
            row = dict(
                id="1",
                checked=399,
                country="RU",
                node=dict(proto="vless", network="tcp"),
            )
            app.next_batch(400, [row], 12)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][1], 12)


async def blocks(*parts):
    for item in parts:
        yield item


class BoundedMirror(unittest.IsolatedAsyncioTestCase):
    async def test_sample_complete_lines_only(self):
        row = (link("RU") + "\n").encode()
        text = await app.feed_text(
            app.discover.MIRROR + "2.txt", blocks(row, b"vless://" + b"a" * 4_000_000)
        )
        self.assertEqual(text.encode(), row)

    async def test_never_truncate_other_hosts_or_manifests(self):
        with self.assertRaisesRegex(ValueError, "size"):
            await app.feed_text(
                app.discover.MIRROR + "1.txt", blocks(b'{"servers": [\n', b" " * 4_000_000)
            )
        with self.assertRaisesRegex(ValueError, "size"):
            await app.feed_text(
                "https://example.org/2.txt", blocks(b"vless://ignored\n", b" " * 8_000_000)
            )

    async def test_small_feed_keeps_final_record_without_newline(self):
        line = link("DE")
        self.assertEqual(
            await app.feed_text(app.discover.MIRROR + "1.txt", blocks(line.encode())),
            line,
        )
