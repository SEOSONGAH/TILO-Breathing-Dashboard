import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dashboard_server import ExperimentController, TailCSV, blender_waveform_normalized, estimate_rr_from_waveform, target_from_baseline, target_from_ratio


class CoreTests(unittest.TestCase):
    def test_target_rate_definition(self):
        rate, period = target_from_baseline(14.2, "slower", 30)
        self.assertAlmostEqual(rate, 9.94)
        self.assertAlmostEqual(period, 60 / 9.94)

    def test_faster_target(self):
        rate, period = target_from_baseline(12, "faster", 25)
        self.assertAlmostEqual(rate, 15)
        self.assertAlmostEqual(period, 4)

    def test_direct_ratio_target(self):
        rate, period = target_from_ratio(12, 70)
        self.assertAlmostEqual(rate, 8.4)
        self.assertAlmostEqual(period, 60 / 8.4)

    def test_blender_waveform_is_bounded(self):
        values = [blender_waveform_normalized(x) for x in np.linspace(0, 1, 501)]
        self.assertGreaterEqual(min(values), 0)
        self.assertLessEqual(max(values), 1)
        self.assertGreater(max(values) - min(values), .9)

    def test_respiration_estimator(self):
        fs = 25.0
        duration = 180
        rr = 12.0
        t = np.arange(0, duration, 1/fs)
        y = np.sin(2 * math.pi * (rr/60) * t) + .05*np.sin(2*math.pi*1.2*t)
        result = estimate_rr_from_waveform(list(zip(t, y)))
        self.assertIsNotNone(result)
        self.assertAlmostEqual(result, rr, delta=.35)

    def test_tail_csv_reads_incrementally(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.csv"
            path.write_text("wall_time,value\n1,2\n", encoding="utf-8")
            tail = TailCSV(path)
            self.assertEqual(tail.read_new()[0]["value"], "2")
            with path.open("a", encoding="utf-8") as handle:
                handle.write("2,3\n")
            self.assertEqual(tail.read_new()[0]["value"], "3")

    def test_end_to_end_simulated_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = root / "recordings" / "2026-10-01_12-00-00"
            (session / "zephyr").mkdir(parents=True)
            (session / "e4" / "csv").mkdir(parents=True)
            breathing = session / "zephyr" / "breathing.csv"
            heart = session / "zephyr" / "hr.csv"
            eda = session / "e4" / "csv" / "gsr.csv"
            breathing.write_text("wall_time,lsl_time,breathing\n", encoding="utf-8")
            heart.write_text("wall_time,lsl_time,heart_rate,respiration_rate,ecg_amplitude_v,ecg_noise_v,hr_low_quality\n", encoding="utf-8")
            eda.write_text("wall_time,eda_us\n", encoding="utf-8")
            controller = ExperimentController(root / "recordings", root / "results", simulation=True)
            try:
                controller.monitor.attach_latest()
                controller.start_baseline()
                with heart.open("a", encoding="utf-8") as h, breathing.open("a", encoding="utf-8") as b, eda.open("a", encoding="utf-8") as e:
                    for i in range(40):
                        h.write(f"{i},{i},72,12,0,0,0\n")
                        b.write(f"{i},{i},{math.sin(i)}\n")
                        e.write(f"{i},1.5\n")
                import time
                time.sleep(.5)
                controller.stop_baseline()
                self.assertAlmostEqual(controller.baseline_rr, 12.0)
                self.assertAlmostEqual(controller.target_rr, 8.4)
                controller.start_test()
                time.sleep(.25)
                controller.stop_test()
                self.assertTrue(any((root / "results").rglob("test_log.csv")))
                self.assertTrue(any((root / "results").rglob("metadata.json")))
            finally:
                controller.close()

    def test_manual_rr_allows_motor_test_without_biosync(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            controller = ExperimentController(root / "missing_recordings", root / "results", simulation=True)
            try:
                controller.set_config({"direction": "slower", "percent": 0})
                controller.set_manual_baseline(12)
                self.assertEqual(controller.baseline_source, "manual_test_value")
                controller.start_test()
                import time
                time.sleep(.12)
                controller.stop_test()
                self.assertTrue(any((root / "results").rglob("test_log.csv")))
            finally:
                controller.close()

    def test_direct_tilo_control_needs_no_sensor_or_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            controller = ExperimentController(root / "missing_recordings", root / "results", simulation=True)
            try:
                controller.start_tilo_control(12, 120, -10, 0)
                import time
                time.sleep(.12)
                state = controller.state()
                self.assertEqual(state["mode"], "control")
                self.assertAlmostEqual(state["control"]["target_rr"], 14.4)
                self.assertGreaterEqual(state["cycle"], 1)
                controller.stop_tilo_control()
                self.assertEqual(controller.state()["mode"], "idle")
                self.assertFalse((root / "results").exists())
            finally:
                controller.close()


if __name__ == "__main__":
    unittest.main()
