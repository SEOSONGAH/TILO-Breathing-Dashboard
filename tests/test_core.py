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
                # only the (empty) upload queue may exist; no experiment log is written
                self.assertEqual(list((root / "results").rglob("*.csv")), [])
                self.assertEqual(list((root / "results").rglob("*.json")), [])
            finally:
                controller.close()

    def test_full_participant_session_with_auto_timers(self):
        import json
        import time
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c = ExperimentController(root / "rec", root / "results", simulation=True, simulate_sensors=True)
            c.settings.data.update(baseline_seconds=2, task_seconds=2, rest_seconds=1)
            s = c.session

            def wait_for(stage, timeout=8.0):
                end = time.time() + timeout
                while time.time() < end:
                    with c.lock:
                        if s.d["stage"] == stage:
                            return
                    time.sleep(0.05)
                self.fail(f"stage {stage} not reached (now {s.d['stage']}, error {c.last_error})")

            try:
                order = ["Motion", "Static", "Light+Motion", "Light"]
                with c.lock:
                    s.start("p01", order)
                    s.submit_survey({"kind": "pre", "submission_id": "a", "answers": {
                        f"pss{i}": v for i, v in enumerate([3, 2, 3, 4, 3, 3, 2, 2, 3, 1], 1)}})
                    s.submit_survey({"kind": "pre", "submission_id": "a", "answers": {"pss1": 0}})  # retry ignored
                self.assertEqual(s.d["stage"], "setup")
                time.sleep(1.2)  # let the simulated sensors produce every signal
                with c.lock:
                    s.begin_baseline()
                wait_for("baseline_done")
                self.assertAlmostEqual(c.target_rr, c.baseline_rr * 0.7)
                with c.lock:
                    s.begin_block()
                    self.assertEqual(s.d["stage"], "task_ready")  # waits for the participant's click
                    self.assertEqual(c.mode, "idle")
                    s.cancel_ready()
                    self.assertEqual(s.d["stage"], "block_ready")
                    s.begin_block()
                    s.start_task()
                    s.start_task()  # a double click is harmless
                    aborted_dir = c.test_dir
                    s.end_block("aborted")
                    self.assertEqual(s.d["stage"], "block_ready")
                    self.assertEqual(s.d["block_index"], 0)
                for block in range(4):
                    with c.lock:
                        s.begin_block()
                        s.start_task()
                        self.assertNotEqual(c.test_dir, aborted_dir)
                        self.assertEqual(c.config.condition, order[block])
                        first = s.participant_view()["task"]["items"][0]
                        self.assertNotIn("answer", first)
                        s.answer({"question_id": first["id"], "choice": 2, "rt_ms": 900})
                    wait_for("block_survey")
                    self.assertEqual(c.mode, "idle")
                    with c.lock:
                        s.submit_survey({"kind": "block", "submission_id": f"b{block}", "answers": {"stress": 3}})
                        if block < 3:
                            with self.assertRaises(RuntimeError):
                                s.begin_block()
                    if block < 3:
                        time.sleep(1.3)  # past rest_seconds: rest still waits for the researcher
                        with c.lock:
                            self.assertEqual(s.d["stage"], "rest")
                            s.end_rest()
                            self.assertEqual(s.d["stage"], "block_ready")
                            self.assertGreaterEqual(s.d["blocks"][block]["rest_after_s"], 1.0)
                with c.lock:
                    self.assertEqual(s.d["stage"], "post_survey")
                    s.submit_survey({"kind": "post", "submission_id": "z", "answers": {"u2": 5}})
                    s.end()
                pdir = root / "results" / "p01"
                surveys = [json.loads(x) for x in (pdir / "surveys.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertEqual([r["kind"] for r in surveys], ["pre", "block", "block", "block", "block", "post"])
                self.assertEqual(surveys[0]["pss_total"], 18)  # items 4-8 reversed
                self.assertEqual([r.get("condition") for r in surveys[1:5]], order)
                self.assertEqual(len(list(pdir.rglob("test_log.csv"))), 5)
                self.assertEqual(len(list(pdir.rglob("task_answers.jsonl"))), 4)
                # nothing is uploaded without a Sheets URL, but every record waits in the outbox
                self.assertGreaterEqual(len(list((root / "results" / "_cloud" / "outbox").glob("*.json"))), 6 + 1 + 4 * 3 + 1)
                with self.assertRaises(RuntimeError):
                    with c.lock:
                        s.start("p01")
            finally:
                c.close()

    def test_task_test_session(self):
        """과제 테스트: no pre/post survey, one Static block per test set, its own folder and Sheets tabs."""
        import json
        import time
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c = ExperimentController(root / "rec", root / "results", simulation=True, simulate_sensors=True)
            c.settings.data.update(baseline_seconds=1, task_seconds=60, rest_seconds=0)
            s = c.session
            try:
                sets = list(s.test_sets)
                self.assertIn("ARITH", sets)
                with c.lock:
                    s.start("t01", kind="tasktest")
                    self.assertEqual(s.d["stage"], "setup")
                    self.assertEqual(sorted(s.d["task_sets"]), sorted(sets))
                    self.assertEqual(s.d["order"], ["Static"] * len(sets))
                time.sleep(1.2)
                with c.lock:
                    s.begin_baseline()
                end = time.time() + 8
                while s.d["stage"] != "baseline_done" and time.time() < end:
                    time.sleep(0.05)
                self.assertEqual(s.d["stage"], "baseline_done")
                for block, set_id in enumerate(list(s.d["task_sets"])):
                    with c.lock:
                        s.begin_block()
                        s.start_task()
                        view = s.participant_view()
                        self.assertEqual(view["n_blocks"], len(sets))
                        if set_id == "ARITH":
                            item = view["task"]["items"][0]
                            self.assertNotIn("answer", item)
                            key = s._set(set_id)["items"][0]["answer"]
                            s.answer({"question_id": item["id"], "choice": key})
                            s.answer({"question_id": view["task"]["items"][1]["id"], "choice": key % 4 + 1})
                            self.assertEqual(s.admin_view()["task"]["correct"], 1 + (s._set(set_id)["items"][1]["answer"] == key % 4 + 1))
                        else:
                            q = view["task"]["passages"][0]["questions"][0]
                            s.answer({"question_id": q["id"], "choice": 1})
                        s.end_block("timeout")
                        s.submit_survey({"kind": "block", "submission_id": f"b{block}", "answers": {"stress": 4}})
                        if block < len(sets) - 1:
                            self.assertEqual(s.d["stage"], "rest")
                            s.end_rest()
                with c.lock:
                    self.assertEqual(s.d["stage"], "finished")  # no post survey
                    s.end()
                dirs = list((root / "results" / "_tasktest").iterdir())
                self.assertEqual(len(dirs), 1)
                surveys = [json.loads(x) for x in (dirs[0] / "surveys.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertEqual([r["task_set"] for r in surveys], s.d["task_sets"])
                outbox = [json.loads(p.read_text(encoding="utf-8")) for p in (root / "results" / "_cloud" / "outbox").glob("*.json")]
                self.assertTrue(outbox and all(o["sheet"].startswith("tasktest_") for o in outbox))
                with c.lock:  # the same ID can run again: every task test gets a fresh folder
                    s.start("t01", kind="tasktest")
                    s.end("aborted")
            finally:
                c.close()

    def test_live_biosync_session(self):
        """Fake a recording by the modified BioSync: Zephyr CSVs + e4/live_status.json."""
        import csv
        import json
        import time
        from dashboard_server import BioSyncMonitor

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / "2026-10-09_16-13-36"
            (old / "zephyr").mkdir(parents=True)
            session = root / "2026-10-09_16-39-14"
            (session / "zephyr").mkdir(parents=True)
            (session / "e4").mkdir()
            now = time.time()

            def write(name, header, rows):
                with (session / "zephyr" / name).open("w", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    w.writerow(header)
                    w.writerows(rows)

            write("breathing.csv", ["wall_time", "lsl_time", "breathing"],
                  [[now - 1 + i * 0.1, i, 100 + i] for i in range(11)])
            write("hr.csv", ["wall_time", "lsl_time", "heart_rate", "respiration_rate", "hr_low_quality"],
                  [[now - 0.5, 1, 71, 13.5, 0]])
            write("ecg.csv", ["wall_time", "lsl_time", "ecg_mV"], [[now - 0.2, 1, 0.42]])
            live = [{"observed_at": now - 0.3 + i * 0.1, "status": "streaming", "seen": {"gsr": now, "ppg": now},
                     "eda_us": 0.81 + i / 100} for i in range(3)]
            (session / "e4" / "live_status.json").write_text(json.dumps(live[-1]), encoding="utf-8")
            (session / "e4" / "live_samples.jsonl").write_text(
                "".join(json.dumps(x) + "\n" for x in live), encoding="utf-8")
            # an older session touched later must not win over the newer folder name
            (old / "zephyr" / "hr.csv").write_text("wall_time\n", encoding="utf-8")

            m = BioSyncMonitor(root)
            m.poll()
            self.assertEqual(m.session_dir, session)
            self.assertAlmostEqual(m.latest["eda"], 0.83)
            self.assertEqual(m.e4_source, "live_status")
            self.assertEqual(m.latest["hr"], 71)
            self.assertAlmostEqual(m.latest["ecg"], 0.42)
            self.assertAlmostEqual(m.source_times["ecg"], now - 0.2, places=3)
            self.assertEqual(m.hr_low_quality, 0)
            self.assertTrue(all(m.fresh().values()))

            c = ExperimentController(root, root / "results", simulation=True)
            try:
                c.monitor = m
                with c.lock:
                    c.set_manual_baseline(12)
                    c.config.condition = "Static"
                    c.start_test()
                    c.started_at = now - 0.6
                time.sleep(0.4)
                with c.lock:
                    c.stop_test()
                    out = c.test_dir
                time.sleep(2.6)
                seg = out / "sensor_segments"
                manifest = json.loads((seg / "interval.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["files"]["hr.csv"], 1)
                self.assertEqual(manifest["files"]["ecg.csv"], 1)
                self.assertGreaterEqual(manifest["files"]["breathing.csv"], 5)
                self.assertEqual(manifest["files"]["e4_observations.jsonl"], 3)
                with (out / "test_log.csv").open(encoding="utf-8-sig") as f:
                    row = next(csv.DictReader(f))
                self.assertEqual(row["eda_source"], "live_status")
                self.assertNotEqual(row["eda_us"], "")
                self.assertNotEqual(row["ecg_source_time"], "")
            finally:
                c.close()


if __name__ == "__main__":
    unittest.main()
