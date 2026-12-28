import unittest
from unittest.mock import patch
from backend import app, ai_search as ai


class Priority(unittest.TestCase):
    def test_queue(self):
        with patch.object(app, "pool", dict.fromkeys("abcde")), patch.object(
            app, "retry_after", {"a": 1500}
        ), patch.object(app, "settings", {"recheck": 300}):
            due, fresh = app.next_batch(
                1200, [dict(id="b", checked=910), dict(id="c", checked=1190)], 10
            )
            self.assertEqual(due, ["b"])
            self.assertEqual(set(fresh), set("de"))

    def test_feedback(self):
        with patch.object(ai, "stats", {}):
            terms = ["free verified servers", "public vpn api"]
            ai.feedback(terms[0], 3, 1)
            self.assertEqual(ai.select(1, [], terms), terms[1])
            ai.feedback(terms[1], 0, 2)
            self.assertEqual(ai.select(7, [], terms), terms[0])
            ai.feedback(terms[0], 0, 3)
            self.assertEqual(ai.select(10, [], terms), terms[1])

    def test_feedback_uses_no_raw_material(self):
        with patch.object(ai, "stats", {}):
            ai.feedback("https://example.invalid/private", 3, 10)
            ai.feedback("free official trial api", 1, 11)
            ai.feedback("public vless nodes", 0, 12)
            self.assertEqual(
                ai.guidance(),
                dict(
                    successful=["free official trial api"],
                    exhausted=["public vless nodes"],
                ),
            )

    def test_catalog_limits(self):
        with patch.object(ai, "enabled", True), patch.object(
            ai,
            "state",
            {"terms": ["free provider api", "free trial vpn"], "at": ai.time.time()},
        ):
            self.assertEqual(ai.catalog_term("gitlab.com", 0, "base"), "base")
            self.assertEqual(
                ai.catalog_term("gitlab.com", 1, "base"), "free provider api"
            )
            self.assertEqual(
                ai.catalog_term("codeberg.org", 1, "base"), "free trial vpn"
            )
            ai.state["at"] = 0
            self.assertEqual(ai.catalog_term("codeberg.org", 1, "base"), "base")

    def test_restart_hints_never_bypass_fresh_catalog(self):
        valid = "a" * 32
        old = "b" * 32
        absent = "c" * 32
        with patch.object(app, "last_good", {}), patch.object(
            app, "pool", {valid: None, old: None}
        ):
            app.restore_hints(
                {"last_good": {valid: 99999, old: 1, absent: 99998}}, 100000
            )
            self.assertEqual(set(app.last_good), {valid, absent})
            due, candidates = app.next_batch(100000, [], 2)
            self.assertEqual(due, [])
            self.assertEqual(candidates[0], valid)
            self.assertNotIn(absent, candidates)

    def test_public_terms_can_only_select_a_protocol(self):
        with patch.object(ai, "enabled", True), patch.object(
            ai,
            "state",
            {
                "terms": ["free vless trial api", "free wireguard provider"],
                "at": ai.time.time(),
            },
        ):
            self.assertEqual(ai.trial_term(1, 2, "original"), "free vless trial")
            self.assertEqual(ai.trial_term(2, 2, "original"), "free wireguard trial")
            for attempt in (0, 1, 3):
                self.assertEqual(ai.trial_term(1, attempt, "original"), "original")
            ai.state["terms"] = ["free vless trial", "free vpn /start"]
            self.assertEqual(ai.trial_term(1, 2, "original"), "original")
            ai.state.update(terms=["free vless trial"], at=0)
            self.assertEqual(ai.trial_term(1, 2, "original"), "original")
