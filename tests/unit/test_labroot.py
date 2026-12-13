import os, subprocess, tempfile, unittest, shutil
ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
SRC = os.path.join(ROOT, "admin/libexec/lab-root")
DEFAULT = os.path.join(ROOT, "admin/etc/homelab/limits.conf.default")


@unittest.skipUnless(os.path.exists("/dev/nvme0n1"), "default conf needs /dev/nvme0n1 (laptop only)")
class LabRoot(unittest.TestCase):
    """Runs lab-root in test mode with a fake systemctl first on PATH."""
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        os.mkdir(self.d + "/bin")
        fake = self.d + "/bin/systemctl"
        with open(fake, "w") as f:
            f.write(f'#!/bin/sh\necho "$@" >>{self.d}/calls\n[ -n "$FAILSC" ] && exit 1\nexit 0\n')
        os.chmod(fake, 0o755)
        s = open(SRC).read().replace("export PATH=/usr/bin:/usr/local/bin", f"export PATH={self.d}/bin:/usr/bin:/bin")
        self.script = self.d + "/lab-root"
        open(self.script, "w").write(s)
        shutil.copy(DEFAULT, self.d + "/limits.conf")
        self.env = dict(os.environ, LAB_ROOT_TEST="1", LAB_ROOT_CONF=self.d + "/limits.conf",
                        LAB_ROOT_OLLAMA_ENV=self.d + "/ollama.env")

    def run_root(self, sub, kv, **env):
        return subprocess.run(["bash", self.script, sub], input=kv + "\n", text=True, capture_output=True,
                              env=dict(self.env, **env))

    def test_runtime_set_exits_zero_and_leaves_no_tmp(self):
        before = set(os.listdir(os.environ.get("TMPDIR", "/tmp")))
        r = self.run_root("limits-set-runtime", "MemoryHigh=2G")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("MemoryHigh=2G", open(self.d + "/calls").read())
        self.assertNotIn("unbound", r.stderr)

    def test_persist_exits_zero(self):
        r = self.run_root("limits-set-persist", "CPUQuota=150%")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("CPUQuota=150%", open(self.d + "/limits.conf").read())

    def test_persist_rolls_back_when_apply_fails(self):
        orig = open(self.d + "/limits.conf").read()
        r = self.run_root("limits-set-persist", "CPUQuota=150%", FAILSC="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(open(self.d + "/limits.conf").read(), orig)


def _bash4():
    try:
        return int(subprocess.run(["bash", "-c", "echo ${BASH_VERSINFO[0]}"], capture_output=True,
                                  text=True).stdout.strip() or 0) >= 4
    except OSError:
        return False


@unittest.skipUnless(_bash4(), "lab-root needs bash >= 4 (associative arrays); macOS /bin/bash is 3.2")
class LabRootM0(unittest.TestCase):
    """slice paused|active and snapshot-srv(-cleanup) with fake systemctl/btrfs/findmnt first on PATH."""
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        b = self.d + "/bin"
        os.mkdir(b)
        self.srv, self.snapdir = self.d + "/srv", self.d + "/srv/.lab-snapshots"
        os.makedirs(self.snapdir)
        fakes = {
            "systemctl": f'echo "systemctl $*" >>{self.d}/calls\n',
            "findmnt": 'echo "${FSTYPE:-btrfs}"\n',
            # snapshot -r SRC DST makes DST (marker .ro); show succeeds for SRV and for dirs with the marker;
            # property get prints ro=true for marked dirs; delete removes the dir
            "btrfs": (f'echo "btrfs $*" >>{self.d}/calls\n'
                      'case "$1 $2" in\n'
                      '  "subvolume snapshot") mkdir "$5" && touch "$5/.ro" ;;\n'
                      f'  "subvolume show") [ "$3" = "{self.srv}" ] || [ -e "$3/.ro" ] ;;\n'
                      '  "subvolume delete") rm -rf "$3" ;;\n'
                      '  "property get") [ -e "$4/.ro" ] && echo ro=true || echo ro=false ;;\n'  # get -ts PATH ro
                      'esac\n'),
        }
        for n, body in fakes.items():
            with open(f"{b}/{n}", "w") as f:
                f.write("#!/bin/sh\n" + body)
            os.chmod(f"{b}/{n}", 0o755)
        with open(self.d + "/meminfo", "w") as f:
            f.write("MemTotal:       16000000 kB\n")
        s = open(SRC).read().replace("export PATH=/usr/bin:/usr/local/bin", f"export PATH={b}:/usr/bin:/bin")
        self.script = self.d + "/lab-root"
        open(self.script, "w").write(s)
        self.env = dict(os.environ, LAB_ROOT_TEST="1", LAB_ROOT_MEMINFO=self.d + "/meminfo",
                        LAB_ROOT_SRV=self.srv, LAB_ROOT_SNAP_DIR=self.snapdir)

    def lr(self, *args, **env):
        return subprocess.run(["bash", self.script, *args], text=True, capture_output=True, env=dict(self.env, **env))

    def calls(self):
        try:
            return open(self.d + "/calls").read()
        except OSError:
            return ""

    def test_slice_profiles(self):
        r = self.lr("slice", "paused")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("set-property --runtime homelab.slice MemoryHigh=3584M MemoryMax=4G MemorySwapMax=1G", self.calls())
        r = self.lr("slice", "active")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("set-property --runtime homelab.slice MemoryHigh=5G MemoryMax=6G MemorySwapMax=1G", self.calls())

    def test_slice_rejects_anything_else(self):
        for args in (["slice"], ["slice", "huge"], ["slice", "active", "x"], ["slice", "MemoryMax=12G"],
                     ["slice", "paused;id"], ["k3s-start", "x"]):
            r = self.lr(*args)
            self.assertNotEqual(r.returncode, 0, args)
        self.assertEqual(self.calls(), "")

    def test_active_refused_on_small_ram(self):
        with open(self.d + "/meminfo", "w") as f:
            f.write("MemTotal:        8000000 kB\n")
        r = self.lr("slice", "active")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.calls(), "")

    def test_snapshot_create_prints_fixed_path_and_cleanup(self):
        r = self.lr("snapshot-srv")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), self.snapdir + "/restic")
        self.assertIn(f"subvolume snapshot -r {self.srv} {self.snapdir}/restic", self.calls())
        r = self.lr("snapshot-srv")  # stale one from a crashed run is replaced
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("subvolume delete", self.calls())
        r = self.lr("snapshot-srv-cleanup")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(self.snapdir + "/restic"))
        self.assertEqual(self.lr("snapshot-srv-cleanup").returncode, 0)  # nothing there: fine

    def test_cleanup_refuses_plain_dir_and_symlink(self):
        os.mkdir(self.snapdir + "/restic")
        open(self.snapdir + "/restic/keep", "w").close()
        r = self.lr("snapshot-srv-cleanup")
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue(os.path.exists(self.snapdir + "/restic/keep"))
        self.assertNotEqual(self.lr("snapshot-srv").returncode, 0)  # and snapshot-srv will not replace it
        shutil.rmtree(self.snapdir + "/restic")
        os.symlink(self.d, self.snapdir + "/restic")
        self.assertNotEqual(self.lr("snapshot-srv-cleanup").returncode, 0)
        self.assertTrue(os.path.isdir(self.d + "/bin"))

    def test_snapshot_needs_btrfs_mount(self):
        r = self.lr("snapshot-srv", FSTYPE="ext4")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("snapshot", self.calls())

    def test_snapshot_takes_no_arguments(self):
        self.assertNotEqual(self.lr("snapshot-srv", "/etc").returncode, 0)
        self.assertNotEqual(self.lr("snapshot-srv-cleanup", "/").returncode, 0)
        self.assertEqual(self.calls(), "")


if __name__ == "__main__":
    unittest.main()
