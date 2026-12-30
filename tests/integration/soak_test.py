"""PYTHONPATH=tests/device python tests/integration/soak_test.py"""
import unittest
from unittest.mock import Mock, patch
import soak


class Monitor(unittest.TestCase):
    def test_both_addresses_on_same_interface(self):
        v4 = "8: tun0    inet 172.28.8.2/30 scope global"
        v6 = "8: tun0    inet6 fd52:ab01:23:0:0:0:0:2/126 scope global"
        self.assertTrue(soak.tunnel_pair(v4+"\n"+v6))
        self.assertFalse(soak.tunnel_pair(v4+"\n"+v6.replace("tun0","tun1")))
        self.assertFalse(soak.tunnel_pair(v4))
        self.assertEqual(soak.pss("   TOTAL    65100  2  3"), 65100)
        self.assertEqual(soak.pss(" TOTAL PSS:   24200 TOTAL RSS: 90000"), 24200)
        self.assertIsNone(soak.pss("no process"))

    @patch("builtins.print")
    def test_missing_first_measurement_gap_and_restart(self, output):
        times = iter((0,0,1,30,31,90))
        values = dict(foreground=True,paired=True,pss_kib=12345)
        result = soak.observe(90,30,Mock(side_effect=[
            OSError("sensitive"), ("11", values), ("12", values),
        ]), lambda: next(times), lambda delay: None)
        self.assertEqual(result["gaps"], 1)
        self.assertEqual(result["failures"], 1)
        self.assertEqual(result["process_changes"], 1)
        self.assertNotIn("sensitive", str(output.call_args_list))


if __name__ == "__main__":
    unittest.main()
