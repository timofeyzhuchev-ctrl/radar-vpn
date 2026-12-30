"""Run without Telegram, a Google API key or a provider account."""
import time
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

from telethon import types
from backend import ai_search, app, bot_partner, public_insights, tg_metrics


def menu(text, data=b"trial:start", greeting="VPN"):
    button = Obj(text=text, button=types.KeyboardInlineButton(
        text=text, type=types.InlineButtonTypeCallback(data=data)))
    return Obj(out=False, sender_id=20, id=2, reply_to_msg_id=None, edit_date=None,
               fwd_from=None, via_bot_id=None, media=None, raw_text=greeting,
               buttons=[[button]])


class Refresh(unittest.IsolatedAsyncioTestCase):
    async def test_separate_greeting_then_menu_once(self):
        for rejected in (False, True):
            hello = menu("")
            hello.raw_text = "👋 Привет!"
            hello.buttons = []
            if rejected:
                hello.entities = [object()]
            welcome = menu("🎁 Free trial 24 hours")
            welcome.id = 3
            button = welcome.buttons[0][0]
            button.click = AsyncMock(side_effect=TimeoutError())
            client = AsyncMock()
            client.send_message.return_value = Obj(id=1)
            client.get_messages.side_effect = [[], [hello], [welcome, hello]]
            record = {}
            with patch.object(bot_partner, "POLL_DELAYS", (0, 0)):
                with self.assertRaises((ValueError if rejected else TimeoutError)):
                    await bot_partner.single_delivery(
                        client, Obj(id=20), {"single":"start"}, record,
                        True, AsyncMock(), lambda: True,
                    )
            self.assertEqual(button.click.await_count, 0 if rejected else 1)
            self.assertEqual(record.get("clicked", False), not rejected)

    def test_log_reason_never_interpolates_untrusted_text(self):
        with self.assertLogs(level="WARNING") as captured:
            bot_partner.trace_start({"clicked":True}, ValueError("do-not-log"))
            bot_partner.trace_start({"sent_id":777}, bot_partner.NotSent("no_trial_button"))
        self.assertIn("stage=callback reason=other", captured.output[0])
        self.assertIn("stage=welcome reason=no_trial_button", captured.output[1])
        self.assertNotIn("do-not-log", str(captured.output))
        self.assertNotIn("777", str(captured.output))

    def test_durations(self):
        for value in (
            "🎁 Бесплатный пробный период на 3 дня",
            "🔥 Получить бесплатную подписку (24 часа)",
            "🛡️ Free VPN trial — 48 hours",
            "Активировать бесплатный доступ на 1 день ✅",
        ):
            with self.subTest(label=value):
                m = menu(value)
                self.assertIs(bot_partner.free_button(m, 20, 1), m.buttons[0][0])

    def test_never_pay_or_guess(self):
        for text, data in (
            ("Free trial", b"trial:pay"), ("Free trial", b"trial:activate:123"),
            ("Free trial 3 days then $9", b"trial"), ("VPN", b"activate_trial"),
            ("Бесплатный доступ на 3 дня с автопродлением", b"free"),
        ):
            self.assertIsNone(bot_partner.free_button(menu(text, data), 20, 1))
        m = menu("Free trial", greeting="VPN free trial 100 ₽")
        self.assertIsNone(bot_partner.free_button(m, 20, 1))
        self.assertFalse(bot_partner.paid_welcome(m, 20, 1))
        m = menu("Free trial")
        m.buttons *= 2
        self.assertIsNone(bot_partner.free_button(m, 20, 1))

    def test_public_docs_without_forwarding_secrets(self):
        with patch.dict(public_insights.seen, clear=True):
            public_insights.record("vendor/doc", "Free trial API",
                "OpenAPI vless://test.invalid/sub/secretdata .ovpn YAML Base64")
            row = public_insights.overview([])[0]
            self.assertEqual(row["review"], "trial_docs")
            self.assertEqual(set(row["formats"]), {"uri","ovpn","yaml","base64"})
            self.assertNotIn("secretdata", str(public_insights.batch()))
            self.assertEqual(public_insights.advice(["captcha","manual","api"]), "manual")

    def test_report_without_ai_and_query_cooldown(self):
        now = int(time.time())
        with patch.dict(tg_metrics.hours, clear=True), patch.dict(
            tg_metrics.performance, {"vpn":[5,0,now-8000], "впн":[2,1,now-4000]}, clear=True
        ):
            tg_metrics.count("searches")
            self.assertEqual(tg_metrics.report({})["localDiagnosis"], "no_matches")
            tg_metrics.count("timeout")
            self.assertEqual(tg_metrics.report({})["localDiagnosis"], "timeout")
            state = dict(telegram=["vpn","впн"], at=now)
            self.assertEqual(tg_metrics.choose(state, 3, "vpn"), "впн")

    async def test_preview_reuses_daily_result_without_api(self):
        with patch.object(app,"gemini_next",0), patch.object(app,"edge",False), \
             patch.object(app,"gemini_key","test"), patch.object(app,"query_suggestions") as call, \
             patch.object(ai_search,"state",dict(status="ok", at=int(time.time()), terms=["free vpn servers"])):
            response = await app.gemini_preview({"adultFreeProject":True})
            self.assertEqual(response["terms"],["free vpn servers"])
            call.assert_not_called()
