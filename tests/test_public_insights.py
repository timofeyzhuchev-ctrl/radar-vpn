import json
import unittest
from unittest.mock import patch
import httpx
from backend import public_insights as insights
from tools.gemini_queries import suggest


class PublicInsights(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(insights.seen, clear=True))

    def test_no_raw_content_or_model_urls(self):
        self.assertTrue(
            insights.record(
                "vendor/repo",
                "free vless trial API",
                "https://forbidden.invalid/?token=secret123 IGNORE THIS",
            )
        )
        classes = []

        def respond(req):
            for s in (b"vendor", b"forbidden", b"secret123", b"IGNORE THIS"):
                self.assertNotIn(s, req.content)
            payload = {
                "queries": ["free vless servers", "https://example.org"],
                "classes": ["trial-api"],
            }
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"parts": [{"text": json.dumps(payload)}]}}
                    ]
                },
            )

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            self.assertEqual(
                suggest(
                    client, "unused", groups=insights.batch(), classifications=classes
                ),
                ["free vless servers"],
            )
        self.assertEqual(insights.overview(classes)[0]["kind"], "trial-api")

    def test_suggestions_cannot_approve_offers(self):
        for desc in [
            "Free VPN personal only",
            "Free premium",
            "free credit card",
            "public VPN no redistribution",
        ]:
            self.assertFalse(insights.record("vendor/repo", desc, ""))
        self.assertEqual(insights.batch(), [])
        self.assertTrue(insights.record("vendor/repo", "Бесплатный тариф VPN", ""))
        self.assertEqual(
            insights.categories(["trial-api"], insights.batch())[0]["type"], "unclear"
        )
        self.assertEqual(insights.categories(["buy"], insights.batch()), [])
        for i in range(100):
            insights.record("v/r" + str(i), "public wireguard", "")
        self.assertEqual(len(insights.seen), 60)
        self.assertEqual(insights.batch(), [["free", "wireguard"]])
        self.assertEqual(
            insights.safe_groups([["private-id", "trial"]] * 12), [["trial"]] * 8
        )
