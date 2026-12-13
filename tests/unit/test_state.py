import os, sys, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(__file__))
from labmod import lab
from fakekube import Clock, FakeKube


class State(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        d = self.t.name
        for n, v in [("STATE_DIR", d), ("STATE_FILE", d + "/state.json"), ("LOCK_FILE", d + "/lock"),
                     ("EVENTS_LOG", d + "/events.log")]:
            p = mock.patch.object(lab, n, v); p.start(); self.addCleanup(p.stop)
        self.calls = []
        for name, ret in [("pause_workloads", True), ("resume_workloads", True), ("unload_models", None)]:
            p = mock.patch.object(lab, name, side_effect=lambda *a, n=name, r=ret: (self.calls.append(n), r)[1])
            p.start(); self.addCleanup(p.stop)
        # the slice profile goes through sudo lab-root: record the profile instead
        p = mock.patch.object(lab, "sudo_root", side_effect=lambda sub, stdin=None, extra=():
                              (self.calls.append(f"{sub}:{','.join(extra)}"), lab.subprocess.CompletedProcess([], 0, "", ""))[1])
        p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(lab, "notify", side_effect=lambda *a: self.calls.append("notify:" + a[0]))
        p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(lab, "read_limits", return_value={"PauseAboveC": "90", "ResumeBelowC": "80"})
        p.start(); self.addCleanup(p.stop)
        lab.DRY = False
        os.environ.pop("LAB_FAKE_TEMP_C", None)

    def tearDown(self):
        self.t.cleanup(); os.environ.pop("LAB_FAKE_TEMP_C", None)

    def tick(self, c):
        os.environ["LAB_FAKE_TEMP_C"] = str(c)
        lab.cmd_tempguard(["tick"])

    def test_pause_resume_cycle(self):
        lab.add_reason("game")
        self.assertIn("pause_workloads", self.calls)
        self.assertTrue(lab.load_state()["paused"])
        self.calls.clear()
        lab.add_reason("game")  # idempotent: no second pause
        self.assertNotIn("pause_workloads", self.calls)
        lab.del_reason("game")
        self.assertIn("resume_workloads", self.calls)
        self.assertFalse(lab.load_state()["paused"])

    def test_slice_lowered_after_scale_down_raised_before_scale_up(self):
        lab.add_reason("game")
        self.assertLess(self.calls.index("unload_models"), self.calls.index("slice:paused"))
        self.assertLess(self.calls.index("pause_workloads"), self.calls.index("slice:paused"))
        self.calls.clear()
        lab.add_reason("manual")  # already paused and live: no second sudo call
        self.assertNotIn("slice:paused", self.calls)
        lab.del_reason("manual"); lab.del_reason("game")
        self.assertLess(self.calls.index("slice:active"), self.calls.index("resume_workloads"))
        self.assertEqual(lab.load_state()["slice"], "active")

    def test_slice_reapplied_after_reboot(self):
        with mock.patch.object(lab, "_boot_id", return_value="boot-1"):
            lab.mutate_state(lambda s: None)
        self.assertIn("slice:active", self.calls)
        self.calls.clear()
        with mock.patch.object(lab, "_boot_id", return_value="boot-1"):
            lab.mutate_state(lambda s: None)
        self.assertNotIn("slice:active", self.calls)
        with mock.patch.object(lab, "_boot_id", return_value="boot-2"):  # rebooted: slice is on boot defaults
            lab.mutate_state(lambda s: None)
        self.assertIn("slice:active", self.calls)

    def test_slice_failure_does_not_block_pause(self):
        lab.sudo_root.side_effect = lambda *a, **k: lab.subprocess.CompletedProcess([], 1, "", "a password is required")
        lab.add_reason("game")
        s = lab.load_state()
        self.assertTrue(s["paused"]); self.assertIsNone(s["slice"])

    def test_two_reasons_need_both_cleared(self):
        lab.add_reason("game"); lab.add_reason("manual"); self.calls.clear()
        lab.del_reason("game")
        self.assertNotIn("resume_workloads", self.calls)
        lab.del_reason("manual")
        self.assertIn("resume_workloads", self.calls)

    def warm(self):
        """Mark the guard as already running (a tick just happened), so hysteresis applies."""
        st = lab.load_state(); st["thermal"]["ts"] = lab.time.time(); lab.save_state(st)

    def test_first_tick_after_boot_pauses_immediately(self):
        self.tick(95)
        self.assertIn("thermal", lab.load_state()["reasons"])

    def test_retry_when_api_was_down(self):
        lab.add_reason("game")  # reconcile mocked ok -> paused
        st = lab.load_state(); st["paused"] = False; lab.save_state(st)  # simulate a failed pause
        self.calls.clear(); self.tick(60)
        self.assertIn("pause_workloads", self.calls)

    def test_thermal_counters(self):
        self.warm()
        self.tick(95); self.tick(95)
        self.assertNotIn("thermal", lab.load_state()["reasons"])
        self.tick(95)
        self.assertIn("thermal", lab.load_state()["reasons"])
        self.assertIn("notify:high", self.calls)
        self.tick(85)  # band holds
        self.assertIn("thermal", lab.load_state()["reasons"])
        for _ in range(4):
            self.tick(70)
        self.assertIn("thermal", lab.load_state()["reasons"])
        self.tick(70)
        s = lab.load_state()
        self.assertNotIn("thermal", s["reasons"]); self.assertFalse(s["paused"])

    def test_thermal_resume_keeps_game_pause(self):
        lab.add_reason("game"); self.warm()
        for _ in range(3): self.tick(95)
        for _ in range(5): self.tick(70)
        s = lab.load_state()
        self.assertIn("game", s["reasons"]); self.assertTrue(s["paused"])


class Scale(unittest.TestCase):
    """pause/resume against a fake kubectl: scale results are checked, replicas live in state.json."""
    def setUp(self):
        lab.DRY = False
        self.k = FakeKube([("lab", "deployment", "headlamp", 1, "pause", 10, None),
                           ("ai", "deployment", "open-webui", 2, "pause", 10, None)])
        p = mock.patch.object(lab, "kubectl", side_effect=self.k); p.start(); self.addCleanup(p.stop)
        clock = Clock()
        for n, f in (("monotonic", clock.monotonic), ("sleep", clock.sleep)):
            p = mock.patch.object(lab.time, n, f); p.start(); self.addCleanup(p.stop)

    def test_replicas_kept_in_state_not_annotations(self):
        s = lab.load_state()
        self.assertTrue(lab.pause_workloads(s))
        self.assertEqual(s["replicas"], {"lab/deployment/headlamp": 1, "ai/deployment/open-webui": 2})
        self.assertTrue(all(e[4] == 0 for e in self.k.log))
        self.assertTrue(lab.resume_workloads(s))
        self.assertIn(("scale", "ai", "deployment", "open-webui", 2), self.k.log)
        self.assertEqual(s["replicas"], {})

    def test_resume_reads_base_replica_keys(self):
        s = lab.load_state()
        self.k.w[("ai", "deployment", "open-webui")]["replicas"] = 0
        s["replicas"] = {"ai/open-webui": 3}  # state.json written by the Phase 1 lab.py mid-pause
        self.assertTrue(lab.resume_workloads(s))
        self.assertEqual(self.k.replicas("ai", "deployment", "open-webui"), 3)
        self.assertEqual(s["replicas"], {})

    def test_failed_scale_is_reported(self):
        self.k.fail_scale = {"ai/deployment/open-webui"}
        self.assertFalse(lab.pause_workloads(lab.load_state()))
        self.assertEqual(self.k.replicas("lab", "deployment", "headlamp"), 0)  # the rest still paused

    def test_unreachable_namespace_is_reported(self):
        self.k.fail_ns = {"ai"}
        self.assertFalse(lab.pause_workloads(lab.load_state()))

    def test_reconcile_does_not_record_paused_on_failure(self):
        self.k.fail_scale = {"lab/deployment/headlamp"}
        with mock.patch.object(lab, "unload_models"), mock.patch.object(lab, "notify"), \
                mock.patch.object(lab, "log_event"), mock.patch.object(lab, "sync_slice"):
            s = lab.load_state(); s["reasons"]["game"] = "x"
            lab.reconcile(s)
        self.assertFalse(s["paused"])


class GamewatchStale(State):
    def test_stale_game_reason_cleared_after_resume_delay(self):
        lab.add_reason("game")  # watcher "restarted": reason persisted, nothing running
        self.calls.clear()
        clock = [0.0]
        ticks = [0]

        def sleep(_):
            ticks[0] += 1
            clock[0] += 10
            if ticks[0] > 5:
                raise KeyboardInterrupt
        with mock.patch.object(lab, "detect", return_value=[]), mock.patch.object(lab.time, "sleep", sleep), \
                mock.patch.object(lab.time, "monotonic", lambda: clock[0]), mock.patch.object(lab, "log_event"):
            with self.assertRaises(KeyboardInterrupt):
                lab.cmd_gamewatch(["--resume-delay", "20", "--poll", "1"])
        self.assertNotIn("game", lab.load_state()["reasons"])
        self.assertIn("resume_workloads", self.calls)


if __name__ == "__main__":
    unittest.main()
