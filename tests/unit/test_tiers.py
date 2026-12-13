"""M0 tiers: label-driven discovery, ordered pause/resume over Deployments + StatefulSets, CronJob suspend,
pg_dump and restic waits, ondemand groups, `lab apply` re-assert. kubectl is FakeKube; time is a fake clock."""
import fcntl, os, sys, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(__file__))
from labmod import lab
from fakekube import Clock, FakeKube

CP = lab.subprocess.CompletedProcess
PHASES_2_4 = [
    ("ai", "deployment", "open-webui", 1, "pause", 10, None),
    ("lab", "deployment", "headlamp", 1, "pause", 10, None),
    ("lab", "deployment", "gitea", 1, "pause", 10, None),
    ("lab", "statefulset", "postgres", 1, "pause", 20, None),
    ("lab", "deployment", "prometheus", 0, "ondemand", 10, "monitoring"),
    ("lab", "deployment", "grafana", 0, "ondemand", 10, "monitoring"),
    ("lab", "deployment", "jellyfin", 0, "ondemand", 10, "media"),
    ("lab", "deployment", "glance", 1, "always", None, None),
    ("lab", "deployment", "immich-server", 0, "manual", None, None),
]
CRONJOBS = [("lab", "pg-dump", "pause", False), ("lab", "by-hand", "pause", True), ("lab", "probe", "always", False)]


class Base(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.addCleanup(self.t.cleanup)
        d = self.t.name
        for n, v in [("STATE_DIR", d), ("STATE_FILE", d + "/state.json"), ("LOCK_FILE", d + "/lock"),
                     ("EVENTS_LOG", d + "/events.log"), ("BACKUP_LOCK", d + "/backup.lock")]:
            p = mock.patch.object(lab, n, v); p.start(); self.addCleanup(p.stop)
        lab.DRY = False
        self.k = FakeKube(PHASES_2_4, CRONJOBS)
        self.clock = Clock()
        self.sudo = []
        for target, attr, fn in (
                (lab, "kubectl", self.k),
                (lab.time, "monotonic", self.clock.monotonic), (lab.time, "sleep", self.clock.sleep),
                (lab, "unload_models", lambda: None), (lab, "notify", lambda *a: None),
                (lab, "sudo_root", lambda sub, stdin=None, extra=(): (self.sudo.append([sub, *extra]), CP([], 0, "", ""))[1])):
            p = mock.patch.object(target, attr, side_effect=fn); p.start(); self.addCleanup(p.stop)

    def scales(self):
        return [(e[2], e[3], e[4]) for e in self.k.log if e[0] == "scale"]

    def idx(self, entry):
        return self.k.log.index(entry)


class OrderedPause(Base):
    def test_pause_order_apps_then_data_and_cronjobs_first(self):
        lab.add_reason("game")
        s = lab.load_state()
        self.assertTrue(s["paused"])
        # CronJobs suspended before anything scales; only the unsuspended pause-tier one
        self.assertEqual(self.k.log[0], ("suspend", "lab", "pg-dump"))
        self.assertNotIn(("suspend", "lab", "by-hand"), self.k.log)
        self.assertNotIn(("suspend", "lab", "probe"), self.k.log)
        # every order-10 app is down before the order-20 StatefulSet
        pg = self.idx(("scale", "lab", "statefulset", "postgres", 0))
        for name, ns in (("open-webui", "ai"), ("headlamp", "lab"), ("gitea", "lab")):
            self.assertLess(self.idx(("scale", ns, "deployment", name, 0)), pg)
        self.assertEqual(s["replicas"], {"ai/deployment/open-webui": 1, "lab/deployment/headlamp": 1,
                                         "lab/deployment/gitea": 1, "lab/statefulset/postgres": 1})
        self.assertEqual(s["suspended"], ["lab/pg-dump"])
        # always and manual untouched
        self.assertEqual(self.k.replicas("lab", "deployment", "glance"), 1)
        self.assertNotIn("immich-server", [e[1] for e in self.scales()])
        self.assertEqual(self.sudo, [["slice", "paused"]])

    def test_resume_reverse_order_data_first_cronjobs_last(self):
        lab.add_reason("game"); self.k.log.clear(); self.sudo.clear()
        lab.del_reason("game")
        s = lab.load_state()
        self.assertFalse(s["paused"])
        self.assertEqual(self.sudo, [["slice", "active"]])
        pg = self.idx(("scale", "lab", "statefulset", "postgres", 1))
        for name, ns in (("open-webui", "ai"), ("headlamp", "lab"), ("gitea", "lab")):
            self.assertGreater(self.idx(("scale", ns, "deployment", name, 1)), pg)
        self.assertEqual(self.k.log[-1], ("unsuspend", "lab", "pg-dump"))
        self.assertNotIn(("unsuspend", "lab", "by-hand"), self.k.log)  # suspended by hand: stays suspended
        self.assertEqual(s["replicas"], {}); self.assertEqual(s["suspended"], [])
        # ondemand was never `lab up`: stays at 0
        for n in ("prometheus", "grafana", "jellyfin"):
            self.assertEqual(self.k.replicas("lab", "deployment", n), 0)

    def test_resume_restores_previous_replica_counts(self):
        self.k.w[("lab", "deployment", "gitea")]["replicas"] = 2
        lab.add_reason("manual"); lab.del_reason("manual")
        self.assertEqual(self.k.replicas("lab", "deployment", "gitea"), 2)
        self.assertEqual(self.k.replicas("lab", "statefulset", "postgres"), 1)

    def test_apps_drain_before_data_scales(self):
        self.k.drain_polls = 3  # each app keeps a terminating pod for 3 polls
        lab.add_reason("game")
        pg = self.idx(("scale", "lab", "statefulset", "postgres", 0))
        self.assertGreater(pg, 0)
        self.assertGreaterEqual(self.clock.t, 2)  # it waited for the pods
        self.assertLess(self.clock.t, lab.GUARD_WAIT + 3)


class PgDumpWait(Base):
    def test_waits_for_running_pg_dump_before_postgres(self):
        self.k.pg_dump_polls = 3  # the Job pod is Running for three polls
        lab.add_reason("game")
        self.assertEqual(self.k.replicas("lab", "statefulset", "postgres"), 0)
        self.assertGreaterEqual(self.k.pg_polls_seen, 4)
        self.assertTrue(4 <= self.clock.t < lab.GUARD_WAIT)
        self.assertIn("pg_dump Job running", open(lab.EVENTS_LOG).read())

    def test_gives_up_after_30s_and_still_pauses(self):
        self.k.pg_dump_polls = 10 ** 6
        lab.add_reason("game")
        self.assertGreaterEqual(self.clock.t, lab.GUARD_WAIT)
        self.assertLess(self.clock.t, lab.GUARD_WAIT + 5)
        self.assertEqual(self.k.replicas("lab", "statefulset", "postgres"), 0)
        self.assertTrue(lab.load_state()["paused"])
        self.assertIn("scaling Postgres anyway", open(lab.EVENTS_LOG).read())

    def test_no_wait_when_no_dump(self):
        lab.add_reason("game")
        self.assertEqual(self.clock.t, 0)


class Ondemand(Base):
    def test_up_down_monitoring(self):
        self.assertEqual(lab.cmd_up_down("up", ["monitoring"]), 0)
        self.assertEqual(self.k.replicas("lab", "deployment", "prometheus"), 1)
        self.assertEqual(self.k.replicas("lab", "deployment", "grafana"), 1)
        self.assertEqual(self.k.replicas("lab", "deployment", "jellyfin"), 0)
        self.assertEqual(lab.load_state()["ondemand"], {"monitoring": "up"})
        lab.cmd_up_down("down", ["monitoring"])
        self.assertEqual(self.k.replicas("lab", "deployment", "grafana"), 0)
        self.assertEqual(lab.load_state()["ondemand"], {"monitoring": "down"})

    def test_up_refused_while_paused(self):
        lab.add_reason("game"); self.k.log.clear()
        with self.assertRaises(lab.LabError) as e:
            lab.cmd_up_down("up", ["media"])
        self.assertIn("refused while paused", str(e.exception))
        self.assertIn("game", str(e.exception))
        self.assertEqual(self.k.log, [])
        self.assertEqual(lab.load_state()["ondemand"], {})
        self.assertEqual(lab.main(["up", "media"]), 1)

    def test_down_allowed_while_paused(self):
        lab.cmd_up_down("up", ["media"]); lab.add_reason("game")
        self.assertEqual(lab.cmd_up_down("down", ["media"]), 0)
        lab.del_reason("game")
        self.assertEqual(self.k.replicas("lab", "deployment", "jellyfin"), 0)

    def test_pause_scales_ondemand_and_resume_brings_back_only_up_groups(self):
        lab.cmd_up_down("up", ["monitoring"])
        lab.add_reason("thermal")
        for n in ("prometheus", "grafana"):
            self.assertEqual(self.k.replicas("lab", "deployment", n), 0)
        self.assertNotIn("lab/deployment/grafana", lab.load_state()["replicas"])  # ondemand not in pause replicas
        lab.del_reason("thermal")
        for n in ("prometheus", "grafana"):
            self.assertEqual(self.k.replicas("lab", "deployment", n), 1)
        self.assertEqual(self.k.replicas("lab", "deployment", "jellyfin"), 0)

    def test_usage_and_unknown_group(self):
        self.assertEqual(lab.main(["up", "photos"]), 2)
        self.assertEqual(lab.main(["down"]), 2)

    def test_group_not_deployed(self):
        del self.k.w[("lab", "deployment", "jellyfin")]
        with self.assertRaises(lab.LabError) as e:
            lab.cmd_up_down("up", ["media"])
        self.assertIn("not deployed", str(e.exception))


class ApplyReassert(Base):
    def test_apply_while_paused_rescales_to_zero(self):
        lab.add_reason("game")
        self.k.w[("ai", "deployment", "open-webui")]["replicas"] = 1  # apply put the manifest's replicas back
        with mock.patch.object(lab, "kubectl", side_effect=lambda a, *x, **k: CP(a, 0, "applied", "") if a[0] == "apply" else self.k(a, *x, **k)):
            self.assertEqual(lab.cmd_apply([]), 0)
        self.assertEqual(self.k.replicas("ai", "deployment", "open-webui"), 0)
        self.assertEqual(lab.load_state()["replicas"]["ai/deployment/open-webui"], 1)

    def test_apply_keeps_up_groups_up(self):
        lab.cmd_up_down("up", ["media"])
        self.k.w[("lab", "deployment", "jellyfin")]["replicas"] = 0  # manifest says 0
        with mock.patch.object(lab, "kubectl", side_effect=lambda a, *x, **k: CP(a, 0, "applied", "") if a[0] == "apply" else self.k(a, *x, **k)):
            lab.cmd_apply([])
        self.assertEqual(self.k.replicas("lab", "deployment", "jellyfin"), 1)


class BackupWait(Base):
    def setUp(self):
        super().setUp()
        self.active = []
        p = mock.patch.object(lab, "run", side_effect=lambda cmd, *a, **k: CP(cmd, 0, (self.active.pop(0) if self.active else "inactive") + "\n", ""))
        p.start(); self.addCleanup(p.stop)

    def test_off_waits_for_backup_unit(self):
        self.active = ["active", "active", "active"]
        lab.cmd_off([])
        self.assertTrue(4 <= self.clock.t < lab.GUARD_WAIT)
        self.assertIn("manual", lab.load_state()["reasons"])
        self.assertIn("restic backup running", open(lab.EVENTS_LOG).read())

    def test_off_gives_up_after_30s(self):
        self.active = ["active"] * 1000
        lab.cmd_off([])
        self.assertGreaterEqual(self.clock.t, lab.GUARD_WAIT)
        self.assertIn("manual", lab.load_state()["reasons"])

    def test_off_no_wait_when_idle(self):
        lab.cmd_off([])
        self.assertEqual(self.clock.t, 0)

    def test_lock_held_counts_as_active(self):
        with open(lab.BACKUP_LOCK, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertTrue(lab.backup_active())
        self.assertFalse(lab.backup_active())  # file present, lock released

    def test_missing_lock_file_is_idle(self):
        self.assertFalse(lab.backup_active())


class Discovery(Base):
    def test_label_driven_not_hardcoded(self):
        self.k.w[("ai", "statefulset", "vector-db")] = {"replicas": 1, "terminating": 0, "ann": {"homelab/pause-order": "20"},
                                                        "labels": {"app.kubernetes.io/name": "vector-db", "homelab/tier": "pause"}}
        lab.add_reason("manual")
        self.assertIn(("ai", "statefulset", "vector-db"), [(e[1], e[2], e[3]) for e in self.k.log if e[0] == "scale"])

    def test_missing_order_annotation_defaults_to_apps(self):
        self.k.w[("lab", "deployment", "headlamp")]["ann"] = {}
        ws, ok = lab._workloads("homelab/tier in (pause,ondemand)")
        self.assertTrue(ok)
        self.assertEqual({w["name"]: w["order"] for w in ws}["headlamp"], 10)

    def test_dry_run_changes_nothing(self):
        # like lab.run under --dry-run: mutating kubectl calls are printed, not executed
        dry = lambda a, automation=False, mutating=False, **k: CP(a, 0, "", "") if mutating else self.k(a)
        lab.DRY = True
        try:
            with mock.patch("builtins.print"), mock.patch.object(lab, "kubectl", side_effect=dry):
                lab.add_reason("game")
        finally:
            lab.DRY = False
        self.assertEqual(self.k.replicas("lab", "statefulset", "postgres"), 1)
        self.assertFalse(os.path.exists(lab.STATE_FILE))


if __name__ == "__main__":
    unittest.main()
