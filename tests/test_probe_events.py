"""Device test helper must never accept a previous tunnel's success."""

import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "network_check", Path(__file__).parent / "device" / "network_check.py"
)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class ProbeEvents(unittest.TestCase):
    old = "100.01 I RadarProbe: tun_dns_ip_youtube_ok"

    def test_old_success_is_not_the_new_result(self):
        with patch.object(check.time, "sleep"), patch.object(
            check,
            "shell",
            side_effect=[
                self.old,
                "",
                self.old,
                self.old + "\n101.01 I RadarProbe: failed_dns",
            ],
        ) as call:
            with self.assertRaisesRegex(RuntimeError, "failed_dns"):
                check.probe(False)
            self.assertNotIn("-W", call.call_args_list[1].args)

    def test_fresh_result_after_old_failure(self):
        old = "90.01 I RadarProbe: failed_network"
        with patch.object(check.time, "sleep"), patch.object(
            check, "shell", side_effect=[old, "", old + "\n" + self.old]
        ), patch("builtins.print") as output:
            check.probe(False)
            self.assertIn("tun_dns_ip_youtube_ok", output.call_args.args[0])

    def test_missing_result_times_out(self):
        with patch.object(check.time, "sleep"), patch.object(
            check, "shell", return_value=self.old
        ):
            with self.assertRaisesRegex(RuntimeError, "probe timeout"):
                check.probe(False)
