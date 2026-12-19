"""homelab-control (Glance front proxy) and the ollama-ctl host bridge: pure logic, no cluster, no systemd."""
import importlib.util, io, json, os, re, sys, threading, unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(__file__), "..", "..", "k8s", "apps", "homelab-control")


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


control = load("homelab_control_server", "server.py")
ctl = load("ollama_ctl", os.path.join("host", "ollama-ctl.py"))


class Headers(dict):
    def get(self, k, d=None):
        for kk, v in self.items():
            if kk.lower() == k.lower():
                return v
        return d


class Req:
    """Just enough of a request for Handler._csrf_ok."""
    def __init__(self, **h):
        self.headers = Headers({k.replace("_", "-"): v for k, v in h.items()})

    _csrf_ok = control.Handler._csrf_ok


def req(**h):
    return Req(**h)


GOOD = {"X_Homelab_Control": "1", "Content_Type": "application/json", "Host": "glance.lab"}


class Csrf(unittest.TestCase):
    def test_same_origin_post_ok(self):
        self.assertTrue(req(**GOOD)._csrf_ok())
        self.assertTrue(req(Origin="https://glance.lab", Sec_Fetch_Site="same-origin", **GOOD)._csrf_ok())

    def test_missing_header_or_wrong_type(self):
        g = dict(GOOD); del g["X_Homelab_Control"]
        self.assertFalse(req(**g)._csrf_ok())
        g = dict(GOOD, Content_Type="text/plain")
        self.assertFalse(req(**g)._csrf_ok())

    def test_cross_origin_and_cross_site(self):
        self.assertFalse(req(Origin="https://evil.example", **GOOD)._csrf_ok())
        self.assertFalse(req(Sec_Fetch_Site="cross-site", **GOOD)._csrf_ok())

    def test_extra_front_door_hosts(self):
        with mock.patch.object(control, "ALLOWED_ORIGIN_HOSTS", {"home.example.com"}):
            self.assertTrue(req(Origin="https://HOME.example.com", **GOOD)._csrf_ok())
            self.assertFalse(req(Origin="https://other.example.com", **GOOD)._csrf_ok())


class Allowlist(unittest.TestCase):
    def test_rbac_matches_services(self):
        txt = open(os.path.join(ROOT, "rbac.yaml")).read()
        names = set()
        for m in re.finditer(r"resourceNames: \[([^\]]*)\]", txt):
            names |= {n.strip() for n in m.group(1).split(",")}
        self.assertEqual(names, set(control.SERVICES))

    def test_protected_never_scalable(self):
        self.assertEqual(control.ORDER, list(control.SERVICES) + ["ollama"])
        for p in ("glance", "homelab-control", "cloudflared", "caddy", "authelia", "postgres"):
            self.assertNotIn(p, control.ORDER)

    def test_ollama_ctl_rejects_other_commands(self):
        with self.assertRaises(ValueError):
            control.ollama_ctl("restart")


class Status(unittest.TestCase):
    def test_states(self):
        def run(desired, present, ready):
            with mock.patch.object(control, "get_scale", return_value=(desired, present, ready)):
                return control.service_status("gitea")["state"]
        self.assertEqual(run(1, 1, 1), "running")
        self.assertEqual(run(1, 1, 0), "starting")
        self.assertEqual(run(0, 1, 1), "stopping")
        self.assertEqual(run(0, 0, 0), "off")

    def test_scale_patches_replicas(self):
        with mock.patch.object(control, "set_scale") as ss:
            control.scale_service("open-webui", False)
            ss.assert_called_once_with("ai", "deployments", "open-webui", 0)


class OllamaCtl(unittest.TestCase):
    def fake(self, active, enabled="enabled", proxy="active"):
        def f(*args, check=True):
            return {"is-active ollama.service": active, "is-enabled ollama.service": enabled,
                    "is-active ollama-proxy.socket": proxy}[" ".join(args)]
        return f

    def test_status_mapping(self):
        for active, state, desired in (("active", "running", 1), ("activating", "starting", 1),
                                       ("deactivating", "stopping", 0), ("inactive", "off", 0), ("failed", "off", 0)):
            with mock.patch.object(ctl, "systemctl", self.fake(active)):
                s = ctl.status()
            self.assertEqual((s["state"], s["desired"]), (state, desired))

    def test_turn_only_touches_ollama_units(self):
        calls = []
        with mock.patch.object(ctl, "systemctl", lambda *a, check=True: calls.append(a) or "active"), \
             mock.patch.object(ctl.subprocess, "run") as run:
            ctl.turn(False)
            ctl.turn(True)
        units = {a[-1] for a in calls if a[0] in ("enable", "disable")}
        self.assertEqual(units, {"ollama.service", "ollama-proxy.socket"})
        self.assertEqual(run.call_args[0][0], [ctl.SYSTEMCTL, "stop", "ollama-proxy.service"])

    def test_handle_rejects_unknown_command(self):
        class Conn:
            def __init__(self, data): self.data, self.out = data, b""
            def settimeout(self, t): pass
            def recv(self, n): d, self.data = self.data[:n], self.data[n:]; return d
            def sendall(self, b): self.out += b
            def close(self): pass
        c = Conn(b"restart ollama; reboot\n")
        with mock.patch.object(ctl, "systemctl") as sc:
            ctl.handle(c)
        sc.assert_not_called()
        self.assertEqual(json.loads(c.out), {"error": "unknown command"})


if __name__ == "__main__":
    unittest.main()
