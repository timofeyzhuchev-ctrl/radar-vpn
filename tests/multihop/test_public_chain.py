"""Exercise live-runner decisions with simulated public feeds and no sockets."""
import contextlib
import io
import unittest
from unittest.mock import patch

from test_cascade_export import sample
from tools import check_public_chain as runner
from backend import cascade


class PublicCheck(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        now = runner.now()
        self.a = sample("RU", "8.8.8.8", now)
        self.b = sample("DE", "1.1.1.1", now)
        self.c = sample("FR", "4.2.2.2", now, 10)
        self.rows = [self.a, self.b, self.c]
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.fetch = self.enterContext(patch.object(runner, "fetch", return_value=dict(
            servers=self.rows, ttl=360)))
        self.verify = self.enterContext(patch.object(cascade, "verify", return_value=dict(
            mbps=2.5, latency=124)))

    def tearDown(self):
        for row in self.rows:
            for field in ("auth", "host"):
                self.assertNotIn(row["node"][field], self.output.getvalue())

    async def test_reverse_and_no_duplicate_after_success(self):
        self.assertTrue(await runner.check("to_ru"))
        self.verify.assert_awaited_once_with(self.b, self.a)

    async def test_skip_private_and_expired(self):
        self.b["trial"] = True
        self.c["expires"] = runner.now() + 2
        self.assertFalse(await runner.check("from_ru"))
        self.verify.assert_not_awaited()

    async def test_failed_exit_and_backup(self):
        self.verify.side_effect = [cascade.CheckFailure("exit_ip"), dict(mbps=5, latency=60)]
        self.assertTrue(await runner.check("from_ru"))
        self.assertEqual(self.verify.await_count, 2)
        self.verify.assert_awaited_with(self.a, self.c)
        self.assertIn("exit_ip", self.output.getvalue())

    async def test_revocation_blocks_success(self):
        def revoke(*args):
            self.a["private"] = True
            return dict(mbps=5, latency=10)

        self.verify.side_effect = revoke
        self.assertFalse(await runner.check("from_ru"))
        self.assertIn("catalogue_changed", self.output.getvalue())

    async def test_baseline_has_no_retry(self):
        self.verify.side_effect = cascade.CheckFailure("baseline")
        self.assertFalse(await runner.check("from_ru"))
        self.verify.assert_awaited_once()

    async def test_only_pair_never_counts_as_its_own_backup(self):
        self.rows.remove(self.c)
        self.verify.side_effect = cascade.CheckFailure("exit_route")
        self.assertFalse(await runner.check("to_ru"))
        self.verify.assert_awaited_once_with(self.b, self.a)
        self.assertIn("no_backup", self.output.getvalue())
