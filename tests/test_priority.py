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
