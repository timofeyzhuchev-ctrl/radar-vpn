"""Offline screening tests. The result is not a real route test."""

import json
import unittest
from tools.catalog_check import inspect


def sample(region, ip, key):
    return dict(
        id=key,
        country=region,
        checked=901,
        mbps=10,
        youtube=True,
        node=dict(
            host=ip,
            port=443,
            auth="00000000-0000-4000-8000-000000000001",
            sni="example.invalid",
            proto="vless",
            network="tcp",
            security="tls",
        ),
    )


class Preflight(unittest.TestCase):
    def setUp(self):
        self.ru = sample("RU", "11.0.0.1", "first")
        self.foreign = sample("FI", "11.0.0.2", "second")
        self.sources = dict(
            hub={"servers": [self.ru]}, reserve={"servers": [self.foreign]}
        )

    def test_pair_is_not_proof_and_report_contains_no_credentials(self):
        report = inspect(self.sources, 1000)
        self.assertTrue(report["candidatePairOnly"])
        for secret in self.ru["node"].values():
            self.assertNotIn(str(secret), json.dumps(report))

    def test_shared_id_or_host(self):
        self.foreign["id"] = self.ru["id"]
        self.assertFalse(inspect(self.sources, 1000)["candidatePairOnly"])
        self.foreign["id"] = "second"
        self.foreign["node"]["host"] = self.ru["node"]["host"]
        self.assertFalse(inspect(self.sources, 1000)["candidatePairOnly"])

    def test_missing_expired_or_private(self):
        for changes in (
            dict(expires=1000),
            dict(remaining=0),
            dict(checked=640),
            dict(private=False),
            dict(individual=True),
            dict(lease="redacted"),
            dict(trial=True),
            dict(youtube=False),
            dict(node=None),
        ):
            self.sources["hub"]["servers"] = [dict(self.ru, **changes)]
            self.assertFalse(inspect(self.sources, 1000)["candidatePairOnly"])
        self.sources["hub"] = None
        self.assertTrue(inspect(self.sources, 1000)["hub"]["unavailable"])

    def test_reality_and_security(self):
        node = self.ru["node"]
        node.update(security="reality", pbk="a" * 43, sid="01")
        self.assertTrue(inspect(self.sources, 1000)["candidatePairOnly"])
        for changes in (
            dict(host="192.168.10.1"),
            dict(insecure=True),
            dict(sid="1"),
            dict(pbk="bad"),
            dict(network="ws"),
            dict(port=0),
            dict(security="none"),
            dict(auth="bad"),
        ):
            self.ru["node"] = dict(node, **changes)
            self.assertFalse(inspect(self.sources, 1000)["candidatePairOnly"])
