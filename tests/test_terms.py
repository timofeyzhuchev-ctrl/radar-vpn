import unittest
import httpx
import json
from unittest.mock import patch, AsyncMock
from tools.gemini_queries import suggest, PROMPT
from backend import search_terms, app, discovery
from fastapi import HTTPException


class Terms(unittest.IsolatedAsyncioTestCase):
    def test_only_public_queries(self):
        self.assertEqual(len(search_terms.validated(list(search_terms.DEFAULT))), 12)
        for bad in [
            "http://test.invalid/free",
            "free paid vpn",
            "free /start",
            "free site:test.invalid",
            "free API_KEY",
            "free pass",
            "vpn trial",
            "free @bot",
            None,
        ]:
            with self.assertRaises(ValueError):
                search_terms.validated([bad])

    def test_no_search_tool_or_private_data(self):
        def reply(request):
            self.assertEqual(request.headers["x-goog-api-key"], "test")
            self.assertNotIn("test", str(request.url))
            body = json.loads(request.content)
            self.assertEqual(body["contents"], [{"parts": [{"text": PROMPT}]}])
            self.assertNotIn("tools", body)
            items = [
                "FREE vpn servers",
                "free vpn servers",
                "https://example.invalid",
                "/start",
            ]
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"parts": [{"text": json.dumps(items)}]}}
                    ]
                },
            )

        with httpx.Client(transport=httpx.MockTransport(reply)) as client:
            self.assertEqual(suggest(client, "test"), ["free vpn servers"])

    async def test_reject_before_saving(self):
        with patch.object(app, "persist", AsyncMock()) as persist, patch.object(
            discovery, "custom_terms", []
        ):
            with self.assertRaises(HTTPException):
                await app.action(
                    dict(
                        action="settings", customTerms=["free paid vpn"], **app.settings
                    )
                )
            persist.assert_not_awaited()
            self.assertFalse(discovery.custom_terms)
