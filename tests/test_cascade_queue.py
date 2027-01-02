"""Local fixtures only. No provider or Telegram requests."""

import asyncio
import json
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

    def test_only_admitted_structured_public_names_raise_priority(self):
        sample = dict(type="vless", server="example.org", port=443,
                      uuid=str(uuid.uuid4()), tls=True)
        for field, label in (("name","🇷🇺"),("tag","Moscow"),("country","RU")):
            with self.subTest(field=field):
                entry = dict(sample, **{field:label})
                for catalog in (
                    {"outbounds":[entry]}, {"proxies":[entry]},
                    dict(free_public=True, redistribution=True, servers=[dict(entry, free=True)])
                ):
                    data = json.dumps(catalog)
                    hints = set()
                    parsed = adapters.records(data, ru_hints=hints)
                    self.assertEqual(len(parsed), 1)
                    self.assertEqual(hints, set(parsed))
                    self.assertEqual(parsed, adapters.records(data))
                    self.assertNotIn("country", next(iter(parsed.values())))
        yaml_feed = (
            "proxies:\n  - name: 'Москва'\n    type: vless\n    tls: true\n"
            "    port: 443\n    server: example.org\n    uuid: " + sample["uuid"]
        )
        yaml_hints = set()
        parsed = adapters.records(yaml_feed, ru_hints=yaml_hints)
        self.assertEqual(len(yaml_hints), 1)
        self.assertEqual(set(parsed), yaml_hints)
        hints = set()
        entries = [dict(sample, tag="RU", **mods) for mods in (
            {"network":"ws"}, {"tls":False}, {"skip-cert-verify":True})]
        adapters.records(json.dumps({"outbounds":entries}), ru_hints=hints)
        adapters.records(json.dumps({"servers":[dict(sample, free=True, country="RU")]}),
                         ru_hints=hints)
        self.assertFalse(hints)

    @staticmethod
    def report(key, host):
        return dict(id=key, checked=399, country="RU", youtube=True, mbps=8,
                    node=dict(proto="vless", network="tcp", security="tls",
                              host=host, sni="example.org", port=443, auth=str(uuid.uuid4())))

    def test_independent_reserve_and_backoff(self):
        pool = {k: (dict(host=host), 0) for k,host in [
            ("a","11.1.1.1"), ("b","11.1.1.1"), ("c","11.1.1.2"), ("d","11.1.1.3"),
            ("e","11.1.1.4")]}
        with patch.object(app, "pool", pool), patch.object(
            app, "cascade_hints", set(pool)
        ), patch.object(app, "retry_after", {"d":500}), patch.object(
            app.discover, "weighted_sample", side_effect=lambda keys, owners, n: sorted(keys)[:n]
        ):
            _, fresh = app.next_batch(400, [], 6)
            self.assertEqual([pool[k][0]["host"] for k in fresh[:2]],
                             ["11.1.1.1","11.1.1.2"])
            valid = self.report("first","11.1.1.1")
            for other in (self.report("duplicate","11.1.1.1"),
                          dict(self.report("empty","11.1.1.2"), remaining=0),
                          dict(self.report("old","11.1.1.2"), expires=399),
                          dict(self.report("private","11.1.1.2"), individual=True)):
                _, fresh = app.next_batch(400, [valid,other], 6)
                self.assertEqual(fresh[0], "c")
                self.assertNotIn("d", fresh)
                self.assertEqual(set(fresh), set("abce"))
                self.assertEqual(len(fresh),4)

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
            served = [self.report("1","11.1.1.1"), self.report("2","11.1.1.2")]
            app.next_batch(400, served, 12)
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


class Scheduling(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for key, value in dict(
            pool={}, owners={}, cascade_hints=set(), retry_after={}, last_good={},
            full=app.collections.deque(), pending=set(), scan_generation=0,
            signals=asyncio.Event(),
        ).items():
            self.enterContext(patch.object(app, key, value))

    @staticmethod
    def batch(text, expiry=0):
        hints = set()
        nodes = adapters.records(text, ru_hints=hints)
        return app.PublicBatch(nodes, expiry, hints)

    def test_duplicate_beyond_capacity_can_only_add_hint(self):
        url = link("RU")
        original = self.batch(url.split("#")[0], 410)
        key, = original
        app.merge_source("https://example.org/one", original, 400, limit=1)
        self.assertFalse(app.cascade_hints)
        second = self.batch(link("RU") + "\n" + url, 800)
        app.merge_source("https://example.org/two", second, 400, limit=1)
        self.assertEqual(app.cascade_hints, {key})
        self.assertEqual(app.pool, original)
        self.assertEqual(app.owners, {key: "https://example.org/one"})
        self.assertEqual(app.next_batch(410, [], 6), ([], []))

    def test_reject_nonpublic_expired_or_incompatible_hints(self):
        public, other = "https://example.org/one", "https://example.org/two"
        for a, b, end, expiry in (
            ("channel:test", other, 0, 0), (public, "bot:test", 0, 0),
            (public, other, 0, 400), (public, other, 400, 0),
        ):
            url = link("RU")
            app.merge_source(a, self.batch(url.split("#")[0], end), 400)
            app.merge_source(b, self.batch(url, expiry), 400)
        udp = self.batch(link("RU").replace("#", "&flow=xtls-rprx-vision-udp443#"))
        self.assertTrue(udp)
        app.merge_source(public, udp, 400)
        self.assertFalse(app.cascade_hints)

    def test_same_key_different_credentials_cannot_donate_hint(self):
        batch = self.batch(link("RU"))
        key, = batch
        app.pool[key] = (dict(batch[key][0], auth=str(uuid.uuid4())), 0)
        app.owners[key] = "https://example.org/original"
        app.merge_source("https://example.org/duplicate", batch, 400)
        self.assertFalse(app.cascade_hints)
        self.assertNotEqual(app.pool[key], batch[key])

    def test_pick_different_feeds_and_hosts_before_second_host_on_same_feed(self):
        first, second = app.discover.RU_FEEDS[:2]
        app.owners.update(a=first, b=first, c=second, d=second)
        for k in app.owners:
            app.pool[k] = (dict(host=k + ".example.org"), 0)
        app.cascade_hints.update(app.pool)
        chosen = app.cascade_priority(set(app.pool), [], 400, 6)
        self.assertEqual([app.owners[k] for k in chosen], [first, second])
        self.assertEqual(len(set(chosen)), 2)

    def test_no_duplicate_probes_and_oldest_renewal_keeps_its_slot(self):
        for k, host in zip("abc", ["11.1.1.1", "11.1.1.1", "11.1.1.2"]):
            app.pool[k] = (dict(host=host), 0)
        app.cascade_hints.update(app.pool)
        def order(verified, budget=6):
            return app.probe_order(["old", "due"], ["x", "a", "b", "c", "a"],
                                   verified, 400, budget)
        self.assertEqual(order([]), ["old", "a", "c", "due", "x", "b"])
        one = CascadeQueue.report("live", "11.1.1.1")
        two = CascadeQueue.report("spare", "11.1.1.2")
        self.assertEqual(order([one]), ["old", "c", "due", "x", "a", "b"])
        self.assertEqual(order([one, dict(two, expires=400)]), order([one]))
        self.assertEqual(order([one, two]), ["old", "due", "x", "a", "b", "c"])
        self.assertEqual(order([], 3), order([one, two]))

    async def test_deadline_also_limits_overdue_renewals(self):
        with patch.object(app, "time") as timer, patch.object(app, "check") as probe:
            timer.monotonic.side_effect = [0, 0, 45]
            checked = await app.check_queue(list(range(100)), None, bounded=True)
        self.assertEqual(checked, 2)
        self.assertEqual([args.args[0] for args in probe.await_args_list], [0, 1])

    async def test_cancel_then_restart_cannot_resume_old_chunk(self):
        async def process(key, direct):
            if key == 0:
                await app.action({"action": "cancel"})
                await app.action({"action": "all"})

        with patch.object(app, "check", side_effect=process), patch.object(app, "persist"):
            checked = await app.check_queue(list(range(12)), None, bounded=False,
                                            generation=app.scan_generation)
            self.assertEqual(checked, 2)
            self.assertEqual(app.pending, {"all"})
            self.assertEqual(await app.check_queue([2, 3, 4], None, bounded=False,
                                                   generation=app.scan_generation), 3)
            self.assertEqual(await app.check_queue([2, 3, 4], None, bounded=True), 3)

    async def test_cancel_during_persist_cannot_resurrect_scan(self):
        async def save():
            await app.action({"action": "cancel"})

        with patch.object(app, "persist", side_effect=save):
            reply = await app.action({"action": "all"})
        self.assertEqual(reply, {"queued": "cancel"})
        self.assertFalse(app.pending)
        self.assertFalse(app.signals.is_set())
