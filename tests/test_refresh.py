import unittest
from unittest.mock import AsyncMock, patch

import httpx
from backend import subscription as sub, trials


class Refresh(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.src = "bot:feed"
        self.s = dict(
            source=self.src,
            generation=3,
            phase="held",
            link="https://provider.invalid/path",
            enabled=True,
            nodes=[{"id": "old"}],
            reports=[{"checked": 1}],
        )
        self.enterContext(patch.object(trials, "state", self.s))
        self.enterContext(patch.dict(sub.rules, {self.src: {"auto": True}}))
        self.wait = self.enterContext(patch.object(sub.asyncio, "sleep", AsyncMock()))
        self.download = self.enterContext(patch.object(sub, "download", AsyncMock()))
        self.send = self.enterContext(patch.object(sub, "messages", AsyncMock()))
        self.log = []

    def tearDown(self):
        self.send.assert_not_awaited()

    async def test_retry_only_the_previously_issued_feed(self):
        result = ({}, 0, 200)
        self.download.side_effect = [httpx.ConnectTimeout("offline"), result]
        self.assertEqual(await sub.refresh_feed(self.s, self.log.append), result)
        self.assertEqual(self.download.await_count, 2)
        self.assertEqual(len(set(repr(c) for c in self.download.await_args_list)), 1)
        self.assertEqual(self.log, ["trial_feed_retry"])

    async def test_bounded_failure(self):
        self.download.side_effect = httpx.ReadTimeout("offline")
        with self.assertRaises(httpx.ReadTimeout):
            await sub.refresh_feed(self.s, self.log.append)
        self.assertEqual(self.download.await_count, 2)
        self.wait.assert_awaited_once()

    async def test_stop_if_revoked_expired_exhausted_or_superseded(self):
        self.download.side_effect = httpx.ReadTimeout("offline")
        for changes in (
            dict(phase="paused"),
            dict(remaining=0),
            dict(expires=1),
            dict(generation=4),
            dict(link=None),
        ):
            self.download.reset_mock()
            with patch.object(trials, "state", dict(self.s, **changes)):
                self.assertIsNone(await sub.refresh_feed(self.s, self.log.append))
            self.download.assert_awaited_once()

    async def test_denial_stays_closed_across_two_worker_cycles(self):
        async def update(gen, **fields):
            self.assertEqual(gen, 3)
            self.s.update(fields)

        self.download.side_effect = httpx.HTTPStatusError(
            "denied",
            request=httpx.Request("GET", self.s["link"]),
            response=httpx.Response(403),
        )
        with patch.object(trials, "finish", update), patch.object(
            sub.secure, "session", None
        ):
            for _ in range(2):
                await sub.cycle(
                    [self.src], lambda url: [url], self.log.append, AsyncMock()
                )
        self.download.assert_awaited_once()
        self.assertEqual(self.s["reason"], "feed_denied")
        self.assertFalse(self.s["nodes"] or self.s["reports"])

    async def test_no_retries_after_rate_limit_or_tls_failure(self):
        for error in (
            httpx.HTTPStatusError(
                "rate",
                request=httpx.Request("GET", self.s["link"]),
                response=httpx.Response(429),
            ),
            httpx.ConnectError("TLS"),
        ):
            self.download.reset_mock()
            self.download.side_effect = error
            with self.assertRaises(type(error)):
                await sub.refresh_feed(self.s, self.log.append)
            self.download.assert_awaited_once()
        self.wait.assert_not_awaited()
