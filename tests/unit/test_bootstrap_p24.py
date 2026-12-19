"""Phases 2-4 `lab bootstrap`: credentials, Secrets created only when missing, every Secret the manifests need is
produced, Authelia/AdGuard/Gitea helpers. kubectl is mocked; nothing touches a cluster."""
import base64, glob, json, os, re, stat, sys, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(__file__))
from labmod import lab

CP = lab.subprocess.CompletedProcess
REPO = os.path.join(os.path.dirname(__file__), "..", "..")
# Phase 1 Secrets made elsewhere in bootstrap (open-webui-secret, beszel-admin, ntfy-publisher) or by k8s itself (service-account-token Secrets)
BASE_SECRETS = {("open-webui-secret", "ai"): {"WEBUI_SECRET_KEY"}, ("beszel-admin", "lab"): {"USER_EMAIL", "USER_PASSWORD"},
          ("ntfy-publisher", "lab"): {"NTFY_TOKEN"}, ("lab-pauser-token", "lab"): {"token", "ca.crt"},
          ("headlamp-admin-token", "lab"): {"token"}}   # service-account-token Secrets: the token controller fills them
# admin-setup.sh step 20 accepts exactly this (keep the two in sync)
BCRYPT = r"\$2[aby]\$[0-9]{2}\$[./A-Za-z0-9]{53}"
SAMPLE_BCRYPT = "$2b$10$" + "a" * 22 + "B" * 31


def creds():
    c = {k: f"v-{k.lower()}" for k in lab.CRED_KEYS}
    c.update(lab.CRED_FIXED)
    return c


class Credentials(unittest.TestCase):
    def test_p24_keys_generated_and_urlsafe(self):
        with tempfile.TemporaryDirectory() as d:
            c, new = lab.ensure_credentials(os.path.join(d, "c.env"))
        for k in ("POSTGRES_SUPERUSER_PASSWORD", "POSTGRES_OPENWEBUI_PASSWORD", "POSTGRES_GITEA_PASSWORD",
                  "GITEA_SECRET_KEY", "GITEA_INTERNAL_TOKEN", "GITEA_JWT_SECRET", "AUTHELIA_SESSION_SECRET",
                  "AUTHELIA_STORAGE_ENCRYPTION_KEY", "AUTHELIA_RESET_PASSWORD_JWT_SECRET", "GRAFANA_ADMIN_PASSWORD",
                  "GATUS_PUSH_TOKEN", "IMMICH_DB_PASSWORD"):
            self.assertIn(k, new)
            # 10-app-roles.sh refuses anything outside [A-Za-z0-9_-]
            self.assertRegex(c[k], r"^[A-Za-z0-9_-]{20,}$")
        self.assertEqual(len(c["GITEA_JWT_SECRET"]), 43)

    def test_save_creds_keeps_other_values_and_mode(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "conf", "c.env")
            c1, _ = lab.ensure_credentials(p)
            lab.save_creds(p, {"AUTHELIA_USER_PASSWORD": "pw1"})
            c2 = lab._read_env(p)
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertEqual(c2["AUTHELIA_USER_PASSWORD"], "pw1")
        self.assertEqual(c2["GITEA_SECRET_KEY"], c1["GITEA_SECRET_KEY"])


class Secrets(unittest.TestCase):
    def test_database_url_percent_encodes_password(self):
        u = lab.openwebui_db_url("a/b@c:d%e")
        self.assertEqual(u, "postgresql://openwebui:a%2Fb%40c%3Ad%25e@10.43.0.56:5432/openwebui")

    def test_created_only_when_missing_and_never_in_argv(self):
        have = {("postgres-superuser", "lab"), ("gitea-secrets", "lab")}
        applied, calls = [], []
        def kc(args, **kw):
            calls.append(args)
            return CP(args, 0, "", "")
        with mock.patch.object(lab, "secret_exists", side_effect=lambda n, ns: (n, ns) in have), \
             mock.patch.object(lab, "apply_secret", side_effect=lambda n, ns, d: applied.append((n, ns, d))), \
             mock.patch.object(lab, "kubectl", side_effect=kc):
            created = lab.ensure_p24_secrets(creds())
        names = {(n, ns) for n, ns, _ in lab.P24_SECRETS}
        self.assertEqual(set(created), names - have)
        self.assertNotIn(("postgres-superuser", "lab"), [(n, ns) for n, ns, _ in applied])
        # gatus reads its push token at start: restarted only because gatus-push was created here
        self.assertIn(["-n", "lab", "rollout", "restart", "deploy/gatus"], calls)
        for args in calls:
            self.assertFalse(any("v-" in a for a in args), args)

    def test_second_run_creates_nothing(self):
        with mock.patch.object(lab, "secret_exists", return_value=True), \
             mock.patch.object(lab, "apply_secret", side_effect=AssertionError("overwrote a secret")), \
             mock.patch.object(lab, "kubectl", side_effect=AssertionError("restart without a new secret")):
            self.assertEqual(lab.ensure_p24_secrets(creds()), [])

    def test_every_secret_the_manifests_need_is_produced(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML missing")
        made = {(n, ns): set(b(creds())) for n, ns, b in lab.P24_SECRETS}
        made.update(BASE_SECRETS)
        need = {}
        for f in glob.glob(os.path.join(REPO, "k8s", "apps", "*", "*.yaml")):
            for d in yaml.safe_load_all(open(f)):
                if not d or d.get("kind") not in ("Deployment", "StatefulSet", "CronJob"):
                    continue
                ns = d["metadata"]["namespace"]
                pod = d["spec"]["jobTemplate"]["spec"]["template"] if d["kind"] == "CronJob" else d["spec"]["template"]
                for c in pod["spec"].get("containers", []) + pod["spec"].get("initContainers", []):
                    for e in c.get("env", []):
                        ref = e.get("valueFrom", {}).get("secretKeyRef")
                        if ref and not ref.get("optional"):
                            need.setdefault((ref["name"], ns), set()).add(ref["key"])
                for v in pod["spec"].get("volumes", []):
                    if "secret" in v:
                        need.setdefault((v["secret"]["secretName"], ns), set())
                # Authelia reads its secrets as files: every *_FILE path under /secrets is a key
                for c in pod["spec"].get("containers", []):
                    for e in c.get("env", []):
                        m = re.fullmatch(r"/secrets/([A-Z_]+)", str(e.get("value", "")))
                        if e["name"].endswith("_FILE") and m:
                            need.setdefault(("authelia-secrets", ns), set()).add(m.group(1))
        # open-webui's DATABASE_URL comes from the kustomize patch, not the base Deployment
        need.setdefault(("postgres-openwebui", "ai"), set()).add("DATABASE_URL")
        for key, keys in need.items():
            self.assertIn(key, made, f"nothing creates Secret {key}")
            self.assertLessEqual(keys, made[key], f"Secret {key} lacks {keys - made[key]}")


class Hashes(unittest.TestCase):
    OUT = "Digest: $argon2id$v=19$m=32768,t=3,p=2$c2FsdHNhbHQ$aGFzaGhhc2hoYXNo\n"

    def test_parse_authelia_hash(self):
        self.assertEqual(lab.parse_authelia_hash(self.OUT), "$argon2id$v=19$m=32768,t=3,p=2$c2FsdHNhbHQ$aGFzaGhhc2hoYXNo")
        self.assertIsNone(lab.parse_authelia_hash("Error: boom"))

    def test_users_yml(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML missing")
        y = yaml.safe_load(lab.render_authelia_users("labadmin", "$argon2id$v=19$m=1,t=1,p=1$AA$BB"))
        self.assertEqual(y["users"]["labadmin"]["password"], "$argon2id$v=19$m=1,t=1,p=1$AA$BB")
        self.assertEqual(y["users"]["labadmin"]["groups"], ["admins"])

    def test_hash_pod_uses_pinned_image_hardened_and_random(self):
        calls = []
        def kc(args, **kw):
            calls.append((args, kw))
            if args[2] == "get":
                return CP(args, 0, "authelia/authelia:4.39.28@sha256:" + "a" * 64, "")
            return CP(args, 0, self.OUT, "")
        with mock.patch.object(lab, "kubectl", side_effect=kc):
            pw, dg = lab.authelia_hash(["argon2"])
        args, kw = calls[-1]
        self.assertEqual(dg, "$argon2id$v=19$m=32768,t=3,p=2$c2FsdHNhbHQ$aGFzaGhhc2hoYXNo")
        self.assertIn("--rm", args)
        self.assertNotIn("--random", args)
        self.assertIn("--image=authelia/authelia:4.39.28@sha256:" + "a" * 64, args)
        over = json.loads(args[args.index("--overrides") + 1])
        c = over["spec"]["containers"][0]
        self.assertEqual(c["name"], args[3])     # strategic merge by name onto the kubectl run container
        self.assertFalse(c["securityContext"]["allowPrivilegeEscalation"])
        self.assertTrue(over["spec"]["securityContext"]["runAsNonRoot"])

    def test_hash_password_goes_on_stdin_never_argv_or_logs(self):
        calls = []
        def kc(args, **kw):
            calls.append((args, kw))
            if args[2] == "get":
                return CP(args, 0, "authelia/authelia:4.39.28@sha256:" + "a" * 64, "")
            return CP(args, 0, self.OUT, "")
        with mock.patch.object(lab, "kubectl", side_effect=kc):
            pw, dg = lab.authelia_hash(["bcrypt", "--cost", "10"])
        args, kw = calls[-1]
        self.assertGreaterEqual(len(pw), 24)
        self.assertEqual(kw["input"], pw + "\n")                        # sent on stdin
        self.assertFalse([a for a in args if pw in a], "password in kubectl argv / overrides")
        self.assertIn("read -r PW", lab._HASH_SCRIPT)
        self.assertNotIn("export", lab._HASH_SCRIPT)                     # shell var only, not env
        i = args.index("--")
        self.assertEqual(args[i + 1:i + 3], ["sh", "-c"])
        self.assertEqual(args[-3:], ["bcrypt", "--cost", "10"])
        self.assertNotIn(pw, dg)                                         # only the digest is parsed from output

    def test_hash_failure_cleans_up_and_never_prints_password(self):
        calls = []
        def kc(args, **kw):
            calls.append((args, kw))
            if args[2] == "get":
                return CP(args, 0, "authelia/authelia:4.39.28@sha256:" + "a" * 64, "")
            if args[2] == "run":
                return CP(args, 1, "", "boom " + kw["input"].strip())  # worst case: stderr echoes the password
            return CP(args, 0, "", "")
        with mock.patch.object(lab, "kubectl", side_effect=kc):
            with self.assertRaises(lab.LabError) as cm:
                lab.authelia_hash(["argon2"])
        pw = [kw for a, kw in calls if a[2] == "run"][0]["input"].strip()
        self.assertNotIn(pw, str(cm.exception))
        self.assertTrue(any(a[2] == "delete" for a, _ in calls))

    def test_random_password_output_is_rejected(self):
        calls = []
        def kc(args, **kw):
            calls.append((args, kw))
            if args[2] == "get":
                return CP(args, 0, "authelia/authelia:4.39.28@sha256:" + "a" * 64, "")
            if args[2] == "run":
                return CP(args, 0, "Random Password: s3cretpw\n" + self.OUT, "")
            return CP(args, 0, "", "")
        with mock.patch.object(lab, "kubectl", side_effect=kc):
            with self.assertRaises(lab.LabError) as cm:
                lab.authelia_hash(["argon2"])
        self.assertNotIn("s3cretpw", str(cm.exception))
        self.assertTrue(any(a[2] == "delete" for a, _ in calls))

    def test_callers_pass_no_random_flags(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        for n, v in (("CREDS_FILE", d.name + "/conf/credentials.env"), ("ADGUARD_ENV", d.name + "/conf/adguard-user.env"),
                     ("AUTHELIA_USERS", d.name + "/authelia/users.yml")):
            p = mock.patch.object(lab, n, v); p.start(); self.addCleanup(p.stop)
        os.makedirs(d.name + "/authelia", mode=0o700)
        lab.ensure_credentials(lab.CREDS_FILE)
        h = mock.Mock(side_effect=[("pw", "$argon2id$v=19$m=1,t=1,p=1$AA$BB"), ("pw2", SAMPLE_BCRYPT)])
        with mock.patch.object(lab, "authelia_hash", h), mock.patch.object(lab, "kubectl", return_value=CP([], 0, "", "")):
            lab.bootstrap_authelia(creds())
            lab.bootstrap_adguard(creds())
        self.assertEqual(h.call_count, 2)
        for call in h.call_args_list:
            self.assertFalse([a for a in call.args[0] if a.startswith("--random")], call.args[0])

    def test_hash_pod_refuses_unpinned_image(self):
        with mock.patch.object(lab, "kubectl", return_value=CP([], 0, "authelia/authelia:4.39.28", "")):
            with self.assertRaises(lab.LabError):
                lab.authelia_hash(["argon2"])


class Files(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.addCleanup(self.t.cleanup)
        d = self.t.name
        for n, v in (("CREDS_FILE", d + "/conf/credentials.env"), ("ADGUARD_ENV", d + "/conf/adguard-user.env"),
                     ("AUTHELIA_USERS", d + "/authelia/users.yml"), ("GATUS_PUSH_ENV", d + "/conf/gatus-push.env"),
                     ("GITEA_ENV", d + "/conf/gitea.env")):
            p = mock.patch.object(lab, n, v); p.start(); self.addCleanup(p.stop)
        os.makedirs(d + "/authelia", mode=0o700)
        lab.ensure_credentials(lab.CREDS_FILE)

    def test_adguard_env_matches_admin_setup_validation(self):
        with mock.patch.object(lab, "authelia_hash", return_value=("pw-plain", SAMPLE_BCRYPT)):
            lab.bootstrap_adguard(creds())
        env = lab._read_env(lab.ADGUARD_ENV)
        self.assertEqual(stat.S_IMODE(os.stat(lab.ADGUARD_ENV).st_mode), 0o600)
        self.assertRegex(env["ADGUARD_PASSWORD_HASH"], "^" + BCRYPT + "$")
        self.assertRegex(env["ADGUARD_USER"], r"^[a-z][a-z0-9_-]{0,31}$")
        self.assertNotIn("pw-plain", open(lab.ADGUARD_ENV).read())
        self.assertEqual(lab._read_env(lab.CREDS_FILE)["ADGUARD_PASSWORD"], "pw-plain")
        setup = open(os.path.join(REPO, "admin", "admin-setup.sh")).read()
        self.assertIn("^" + BCRYPT + "$", setup)   # the same pattern admin-setup step 20 validates with

    def test_adguard_and_authelia_never_overwrite(self):
        open(lab.ADGUARD_ENV, "w").write("ADGUARD_USER=\"x\"\n")
        open(lab.AUTHELIA_USERS, "w").write("users: {}\n")
        with mock.patch.object(lab, "authelia_hash", side_effect=AssertionError("re-hashed")):
            lab.bootstrap_adguard(creds())
            lab.bootstrap_authelia(creds())
        self.assertEqual(open(lab.AUTHELIA_USERS).read(), "users: {}\n")

    def test_authelia_users_written_private(self):
        with mock.patch.object(lab, "authelia_hash", return_value=("pw", "$argon2id$v=19$m=1,t=1,p=1$AA$BB")), \
             mock.patch.object(lab, "kubectl", return_value=CP([], 0, "", "")):
            lab.bootstrap_authelia(creds())
        self.assertEqual(stat.S_IMODE(os.stat(lab.AUTHELIA_USERS).st_mode), 0o600)
        self.assertIn("$argon2id$", open(lab.AUTHELIA_USERS).read())
        self.assertEqual(lab._read_env(lab.CREDS_FILE)["AUTHELIA_USER_PASSWORD"], "pw")

    def test_gatus_push_env(self):
        with mock.patch.object(lab, "ensure_p24_secrets", return_value=[]):
            lab.bootstrap_p24_secrets(creds())
        self.assertEqual(lab._read_env(lab.GATUS_PUSH_ENV)["GATUS_PUSH_TOKEN"], "v-gatus_push_token")
        self.assertEqual(stat.S_IMODE(os.stat(lab.GATUS_PUSH_ENV).st_mode), 0o600)

    def test_gitea_admin_and_token_once(self):
        tok = "0123456789abcdef0123456789abcdef01234567"
        def kc(args, **kw):
            if args[2] == "get":
                return CP(args, 0, "1", "")
            if args[2] == "rollout":
                return CP(args, 0, "", "")
            sub = args[args.index("gitea") + 1:]
            if sub[:3] == ["admin", "user", "list"]:
                return CP(args, 0, "ID   Username Email\n", "")
            if sub[:3] == ["admin", "user", "create"]:
                return CP(args, 0, "generated random password is 'Gp4ss-w0rd'\nNew user 'labadmin' has been successfully created!\n", "")
            if sub[:3] == ["admin", "user", "generate-access-token"]:
                return CP(args, 0, tok + "\n", "")
            raise AssertionError(args)
        with mock.patch.object(lab, "kubectl", side_effect=kc):
            lab.bootstrap_gitea(creds())
        self.assertEqual(lab._read_env(lab.GITEA_ENV), {"GITEA_URL": "http://10.43.0.57:3000", "GITEA_TOKEN": tok, "GITEA_OWNER": "labadmin"})
        self.assertEqual(lab._read_env(lab.CREDS_FILE)["GITEA_ADMIN_PASSWORD"], "Gp4ss-w0rd")
        self.assertEqual(stat.S_IMODE(os.stat(lab.GITEA_ENV).st_mode), 0o600)

    def test_paused_cluster_skips_postgres_and_gitea(self):
        with mock.patch.object(lab, "kubectl", return_value=CP([], 0, "0", "")) as k:
            lab.bootstrap_postgres()
            lab.bootstrap_gitea(creds())
        self.assertTrue(all(c.args[0][2] == "get" for c in k.call_args_list))


class Cloudflared(unittest.TestCase):
    TOKEN = base64.b64encode(json.dumps({"a": "fake", "t": "fake", "s": "fake"}, separators=(",", ":")).encode()).decode()   # fake

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(lab, "CONF_DIR", self.tmp.name)
        p.start()
        self.addCleanup(p.stop)
        self.path = os.path.join(self.tmp.name, "cloudflared.token")
        self.calls = []

    def put(self, text, mode=0o600):
        with open(self.path, "w") as f:
            f.write(text)
        os.chmod(self.path, mode)

    def kc(self, existing=None, deploy=True):
        def kc(args, **kw):
            self.calls.append((list(args), kw))
            if args[:2] == ["create", "secret"]:
                return CP(args, 0, "apiVersion: v1\nkind: Secret\ndata:\n  token: RENDERED\n", "")
            if args[:1] == ["apply"]:
                return CP(args, 0, "", "")
            if "get" in args and "secret" in args:
                return CP(args, 0, "", "")
            if "get" in args and "deploy" in args:
                return CP(args, 0 if deploy else 1, "", "")
            return CP(args, 0, "", "")
        return kc

    def run_boot(self, **kw):
        import contextlib, io
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(lab, "kubectl", side_effect=self.kc(**kw)), \
             mock.patch.object(lab, "_secret_value", return_value=kw.get("existing")), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                lab.bootstrap_cloudflared()
            finally:
                self.out, self.err = out.getvalue(), err.getvalue()

    def test_present_applies_via_stdin_and_never_leaks(self):
        self.put(self.TOKEN + "\n")
        self.run_boot()
        create = next(c for c in self.calls if c[0][:2] == ["create", "secret"])
        self.assertEqual(create[1]["input"], self.TOKEN)           # trailing newline stripped
        self.assertIn("--from-file=token=/dev/stdin", create[0])
        self.assertIn("--dry-run=client", create[0])
        apply = next(c for c in self.calls if c[0][:1] == ["apply"])
        self.assertIn("RENDERED", apply[1]["input"])
        self.assertTrue(apply[1]["mutating"])
        for argv, _ in self.calls:
            self.assertFalse(any(self.TOKEN in a for a in argv))
        self.assertNotIn(self.TOKEN, self.out + self.err)
        self.assertTrue(any(c[0][-2:] == ["rollout", "restart"] or "deploy/cloudflared" in c[0] for c in self.calls))

    def test_unchanged_secret_is_not_reapplied(self):
        self.put(self.TOKEN)
        self.run_boot(existing=self.TOKEN)
        self.assertFalse(any(c[0][:1] == ["apply"] for c in self.calls))
        self.assertNotIn(self.TOKEN, self.out + self.err)

    def test_no_restart_when_deployment_missing(self):
        self.put(self.TOKEN)
        self.run_boot(deploy=False)
        self.assertFalse(any("rollout" in c[0] for c in self.calls))

    def test_absent_is_a_graceful_skip(self):
        self.run_boot()
        self.assertEqual(self.calls, [])
        self.assertIn("skipped (tunnel not configured)", self.out)

    def test_symlink_refused(self):
        real = os.path.join(self.tmp.name, "real")
        with open(real, "w") as f:
            f.write(self.TOKEN)
        os.chmod(real, 0o600)
        os.symlink(real, self.path)
        self.run_boot()
        self.assertEqual(self.calls, [])
        self.assertIn("refusing", self.err)
        self.assertNotIn(self.TOKEN, self.out + self.err)

    def test_loose_permissions_refused(self):
        for mode in (0o640, 0o644, 0o604):
            self.calls.clear()
            self.put(self.TOKEN, mode)
            self.run_boot()
            self.assertEqual(self.calls, [], oct(mode))
            self.assertIn("too open", self.err)
            self.assertNotIn(self.TOKEN, self.out + self.err)

    def test_malformed_content_fails_without_echo(self):
        for text in ("", "  \n", "abc def"):
            self.put(text)
            with self.assertRaises(lab.LabError) as cm:
                self.run_boot()
            self.assertNotIn("abc", str(cm.exception))
            self.assertEqual(self.calls, [])

    def test_kubectl_failure_message_has_no_token(self):
        self.put(self.TOKEN)
        bad = lambda args, **kw: CP(args, 1, self.TOKEN, self.TOKEN)
        with mock.patch.object(lab, "kubectl", side_effect=bad), \
             self.assertRaises(lab.LabError) as cm:
            lab.bootstrap_cloudflared()
        self.assertNotIn(self.TOKEN, str(cm.exception))

    def test_dry_run_never_reads_or_prints_token(self):
        import contextlib, io
        self.put(self.TOKEN)
        out = io.StringIO()
        with mock.patch.object(lab, "DRY", True), mock.patch.object(lab, "kubectl") as k, \
             contextlib.redirect_stdout(out):
            lab.bootstrap_cloudflared()
        k.assert_not_called()
        self.assertNotIn(self.TOKEN, out.getvalue())

    def test_size_cap_4096_accepted_4097_rejected(self):
        import contextlib, io
        ok = "a" * 4096
        self.put(ok)
        self.assertEqual(lab.read_cloudflared_token(self.path), ok)
        self.put("a" * 4097)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(lab.read_cloudflared_token(self.path))
        self.assertIn("too large", err.getvalue())
        self.assertNotIn("aaaa", err.getvalue())
        self.calls.clear()
        self.run_boot()
        self.assertEqual(self.calls, [])
        self.assertNotIn("aaaa", self.out + self.err)

    def test_size_cap_enforced_on_bytes_read_even_if_fstat_lies(self):
        import contextlib, io
        self.put("a" * 5000)
        real = os.fstat

        def small(fd):
            r = real(fd)
            return os.stat_result((r.st_mode, r.st_ino, r.st_dev, r.st_nlink, r.st_uid, r.st_gid, 10,
                                   r.st_atime, r.st_mtime, r.st_ctime))
        err = io.StringIO()
        with mock.patch.object(lab.os, "fstat", side_effect=small), contextlib.redirect_stderr(err):
            self.assertIsNone(lab.read_cloudflared_token(self.path))
        self.assertIn("too large", err.getvalue())

    def test_open_uses_nonblock_nofollow_rdonly(self):
        self.put(self.TOKEN)
        flags = []
        real = os.open

        def spy(path, fl, *a, **k):
            flags.append(fl)
            return real(path, fl, *a, **k)
        with mock.patch.object(lab.os, "open", side_effect=spy):
            self.assertEqual(lab.read_cloudflared_token(self.path), self.TOKEN)
        self.assertEqual(len(flags), 1)
        for f in (os.O_NOFOLLOW, os.O_NONBLOCK):
            self.assertTrue(flags[0] & f)
        self.assertEqual(flags[0] & os.O_ACCMODE, os.O_RDONLY)

    def test_fifo_refused_without_hanging(self):
        import signal
        os.mkfifo(self.path, 0o600)

        def boom(*_):
            raise AssertionError("open on FIFO hung")
        old = signal.signal(signal.SIGALRM, boom)
        signal.alarm(5)
        try:
            self.run_boot()
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)
        self.assertEqual(self.calls, [])
        self.assertIn("regular file", self.err)

    def test_apply_is_server_side(self):
        self.put(self.TOKEN)
        self.run_boot()
        apply = next(c for c in self.calls if c[0][:1] == ["apply"])
        for flag in ("--server-side", "--force-conflicts", "--field-manager=homelab-bootstrap"):
            self.assertIn(flag, apply[0])
        self.assertFalse(any(self.TOKEN in a for a in apply[0]))


if __name__ == "__main__":
    unittest.main()
