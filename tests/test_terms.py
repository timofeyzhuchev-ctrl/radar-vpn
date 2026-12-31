import unittest
import httpx
import json
from unittest.mock import patch, AsyncMock
from tools.gemini_queries import suggest, PROMPT
from backend import search_terms, app, discovery
from fastapi import HTTPException


class Terms(unittest.IsolatedAsyncioTestCase):
    def test_country_search_uses_daily_terms(self):
        choose = discovery.ai_search.russian_term
        terms = ["free vpn trial api", "free global vless configs"]
        self.assertEqual(choose(terms, 0, scope=True), ("russia free vless configs", "gemini_scoped"))
        self.assertEqual(choose(terms, 0)[1], "default")
        self.assertEqual(choose([], 1, scope=True)[1], "default")
        self.assertEqual(choose(terms + ["public russian nodes"], 0, scope=True),
                         ("public russian nodes", "gemini"))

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

    async def test_admin_only_preview_and_cooldown(self):
        with patch.object(app, "gemini_key", "fixture-private"), patch.object(
            app, "gemini_next", 0
        ), patch.object(
            app, "query_suggestions", return_value=["free vpn servers"]
        ) as generate, patch.dict(
            app.os.environ, ADMIN_TOKEN="t" * 32
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app.app), base_url="https://localhost"
            ) as c:
                path = "/admin/gemini"
                body = {"adultFreeProject": True}
                self.assertEqual((await c.post(path, json=body)).status_code, 401)
                c.headers["Authorization"] = "Bearer " + "t" * 32
                self.assertEqual((await c.post(path, json={})).status_code, 400)
                self.assertEqual(
                    (await c.post(path, json={**body, "prompt": "custom"})).status_code,
                    400,
                )
                generate.assert_not_called()
                r = await c.post(path, json=body)
                self.assertEqual(r.json(), {"terms": ["free vpn servers"]})
                self.assertEqual((await c.post(path, json=body)).status_code, 429)
                generate.assert_called_once_with()

    async def test_no_provider_errors_or_api_key_in_response(self):
        with patch.object(app, "gemini_key", "fixture-private"), patch.object(
            app, "gemini_next", 0
        ), patch.object(
            app, "query_suggestions", side_effect=ValueError("fixture-private")
        ):
            with self.assertRaises(HTTPException) as caught:
                await app.gemini_preview({"adultFreeProject": True})
            self.assertEqual(caught.exception.status_code, 502)
            self.assertNotIn("fixture-private", str(caught.exception))


class Daily(unittest.IsolatedAsyncioTestCase):
    async def test_shared_limit_and_cache(self):
        import asyncio
        from unittest.mock import Mock
        from backend import ai_search as ai, secure

        remote = AsyncMock()
        remote.set.side_effect = [True] + [False] * 9
        generate = Mock(return_value=["public vless verified"])
        with patch.object(ai, "enabled", True), patch.object(
            ai, "state", {}
        ), patch.object(secure, "remote", remote), patch.object(
            secure, "read", AsyncMock(return_value=None)
        ) as read, patch.object(
            secure, "save", AsyncMock()
        ) as save:
            await asyncio.gather(
                *(ai.refresh(generate, lambda s: None) for _ in range(10))
            )
            remote.set.assert_called_with(ai.LEASE, "1", nx=True, ex=86400)
            read.return_value = save.await_args.args[1]
            self.assertEqual(
                await ai.refresh(generate, lambda s: None), ["public vless verified"]
            )
            generate.assert_called_once()
            self.assertEqual(
                ai.select(1, [], ai.state["terms"]), "public vless verified"
            )
            self.assertEqual(
                ai.select(2, [], ai.state["terms"]), search_terms.DEFAULT[0]
            )

    async def test_error_does_not_leak(self):
        from unittest.mock import Mock
        from backend import ai_search as ai, secure

        remote = AsyncMock()
        exc = httpx.HTTPStatusError(
            "test-secret",
            request=httpx.Request("POST", "https://example.invalid"),
            response=httpx.Response(403, text="test-secret"),
        )
        logs = []
        with patch.object(ai, "enabled", True), patch.object(
            ai, "state", {}
        ), patch.object(secure, "remote", remote), patch.object(
            secure, "read", AsyncMock(return_value=None)
        ), patch.object(
            secure, "save", AsyncMock()
        ):
            self.assertFalse(await ai.refresh(Mock(side_effect=exc), logs.append))
            self.assertEqual(logs, ["gemini_http_403_0"])
            self.assertNotIn("test-secret", str(ai.state))

    async def test_no_request_if_disabled_or_redis_missing(self):
        from unittest.mock import Mock
        from backend import ai_search as ai, secure

        generate = Mock()
        with patch.object(secure, "remote", None):
            for enabled in [True, False]:
                with patch.object(ai, "enabled", enabled):
                    self.assertFalse(await ai.refresh(generate, print))
        generate.assert_not_called()
