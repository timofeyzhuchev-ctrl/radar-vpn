import unittest
from unittest.mock import Mock

from evidence import confirm_recovery, video_summary


class Evidence(unittest.TestCase):
    def test_previous_connection_and_partial_result_are_insufficient(self):
        probe = Mock()
        for sample in ("active connect_ms=90", "active connect_ms=90 waiting_network",
                       "waiting_network inactive connect_ms=99",
                       "waiting_network active connect_ms=50 waiting_network"):
            self.assertIsNone(confirm_recovery(1, sample, probe))
        probe.assert_not_called()

    def test_measure_until_other_app_succeeds(self):
        events = "waiting_network active connect_ms=100"
        probe = Mock()
        self.assertEqual(confirm_recovery(1, events, probe, lambda: 2.5),
                         "reconnect_verified service_ms=100 external_check_upper_ms=1500")
        probe.assert_called_once_with(False)
        with self.assertRaises(RuntimeError):
            confirm_recovery(1, events, Mock(side_effect=RuntimeError("DNS")))
        with self.assertRaises(RuntimeError):
            confirm_recovery(1, events+" stopped:", probe)

    def test_frames_and_duration_are_required(self):
        def sample(size, length, frames):
            return video_summary(f"result_done_{size}_continuous4k_{length}_stalls_2_drops_0_frames_{frames}")
        self.assertIn("no_decoded_frames", sample("0x0", 0, 0))
        self.assertIn("no_decoded_frames", sample("3840x2160", 32, 0))
        self.assertIn("uhd_unconfirmed", sample("1920x1080", 32, 1000))
        self.assertIn("uhd_unconfirmed", sample("3840x2160", 29, 900))
        self.assertIn("uhd_interval_observed", sample("3840x2160", 30, 960))


if __name__ == "__main__":
    unittest.main()
