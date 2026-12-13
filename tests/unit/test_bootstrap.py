import json, os, stat, sys, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(__file__))
from labmod import lab


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


class Bootstrap(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.d = self.t.name
        self.addCleanup(self.t.cleanup)
        self.path = os.path.join(self.d, "conf", "credentials.env")

    def test_credentials_generated_once_and_private(self):
        n = iter(range(1000))
        gen = lambda k: f"secret{next(n)}"
        c1, new1 = lab.ensure_credentials(self.path, gen)
        self.assertEqual(mode(self.path), 0o600)
        self.assertEqual(mode(os.path.dirname(self.path)), 0o700)
        self.assertEqual(set(new1), set(lab.CRED_KEYS) | set(lab.CRED_FIXED))
        c2, new2 = lab.ensure_credentials(self.path, gen)
        self.assertEqual(new2, [])          # idempotent
        self.assertEqual(c1, c2)            # same values on re-run

    def test_missing_key_added_without_rotating_others(self):
        c1, _ = lab.ensure_credentials(self.path, lambda k: "x" * 8)
        lines = [l for l in open(self.path) if not l.startswith("NTFY_PUBLISHER_PASSWORD")]
        open(self.path, "w").writelines(lines)
        c2, new = lab.ensure_credentials(self.path, lambda k: "fresh" * 2)
        self.assertEqual(new, ["NTFY_PUBLISHER_PASSWORD"])
        self.assertEqual(c2["OPEN_WEBUI_SECRET_KEY"], c1["OPEN_WEBUI_SECRET_KEY"])

    def test_write_private_overrides_loose_umask(self):
        old = os.umask(0o000)
        try:
            lab.write_private(self.path, "A=1\n")
        finally:
            os.umask(old)
        self.assertEqual(mode(self.path), 0o600)

    def test_gen_secret_is_random_and_long(self):
        a, b = lab.gen_secret(), lab.gen_secret()
        self.assertNotEqual(a, b)
        self.assertGreaterEqual(len(a), 32)

    def test_kubeconfig_render(self):
        y = lab.render_kubeconfig("https://127.0.0.1:6443", "Q0E=", "tok123")
        for want in ("server: https://127.0.0.1:6443", "certificate-authority-data: Q0E=",
                     "token: tok123", "current-context: lab-pauser", "namespace: lab"):
            self.assertIn(want, y)

    def test_secret_manifest(self):
        m = lab.secret_manifest("n", "ns", {"K": "v"})
        self.assertEqual((m["kind"], m["metadata"]["namespace"], m["stringData"]), ("Secret", "ns", {"K": "v"}))

    def test_parse_ntfy_token(self):
        self.assertEqual(lab.parse_ntfy_token("token tk_abc123XYZ created for user lab-publisher, never expires"), "tk_abc123XYZ")
        self.assertIsNone(lab.parse_ntfy_token("nope"))

    def test_apply_secret_pipes_json_via_stdin_not_argv(self):
        with mock.patch.object(lab, "kubectl", return_value=lab.subprocess.CompletedProcess([], 0, "", "")) as k:
            lab.apply_secret("s", "lab", {"A": "topsecret"})
        args, kw = k.call_args
        self.assertNotIn("topsecret", " ".join(args[0]))
        self.assertEqual(json.loads(kw["input"])["stringData"], {"A": "topsecret"})

    def test_dry_run_needs_no_cluster_and_touches_nothing(self):
        lab.DRY = True
        try:
            with mock.patch.object(lab, "kubectl", side_effect=AssertionError("cluster used")), \
                 mock.patch.object(lab, "run", side_effect=AssertionError("subprocess used")):
                self.assertEqual(lab.cmd_bootstrap([]), 0)
        finally:
            lab.DRY = False


if __name__ == "__main__":
    unittest.main()
