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

    def test_cascade_terms_schema_and_catalogue_privacy(self):
        from backend import ai_search

        for host in ("gitlab.com", "codeberg.org"):
            self.assertTrue(
                insights.record(
                    host + "/foo/repo", "free Russia VLESS REALITY TCP Vision", ""
                )
            )
        self.assertEqual(len(insights.batch()), 1)
        for flag in ("russia", "reality", "tcp", "vision"):
            self.assertIn(flag, insights.batch()[0])

        def respond(req):
            schema = json.loads(req.content)["generationConfig"]["responseJsonSchema"]
            classes = schema["properties"]["classes"]
            self.assertEqual((classes["minItems"], classes["maxItems"]), (1, 1))
            self.assertNotIn(b"foo/repo", req.content)
            result = dict(queries=["public vless tcp"], classes=[])
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"parts": [{"text": json.dumps(result)}]}}
                    ]
                },
            )

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            with self.assertRaises(ValueError):
                suggest(client, "unused", groups=insights.batch())
        self.assertEqual(
            ai_search.prioritize(
                ["public vpn", "free trial api", "free russia vless reality tcp"]
            ),
            ["free russia vless reality tcp", "free trial api", "public vpn"],
        )
