import os, subprocess, tempfile, unittest, shutil
ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
SRC = os.path.join(ROOT, "admin/libexec/lab-root")
PROFILES = os.path.join(ROOT, "admin/etc/homelab/profiles")
DEFAULT = os.path.join(ROOT, "admin/etc/homelab/limits.conf.default")


class Base(unittest.TestCase):
    """Runs lab-root in test mode: fake systemctl/btrfs/findmnt first on PATH, conf, meminfo, online CPUs and
    block devices are temp files / hooks (never the real machine)."""
    PROFILE = "full-host"
    MEMKB = 64 * 1024 * 1024        # 64 GiB
    ONLINE = "0-31"

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        b = self.d + "/bin"
        os.mkdir(b)
        self.srv, self.snapdir = self.d + "/srv", self.d + "/srv/.lab-snapshots"
        os.makedirs(self.snapdir)
        fakes = {
            "systemctl": f'echo "systemctl $*" >>{self.d}/calls\n[ -n "$FAILSC" ] && exit 1\nexit 0\n',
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
        self.meminfo(self.MEMKB)
        self.online(self.ONLINE)
        s = open(SRC).read().replace("export PATH=/usr/bin:/usr/local/bin", f"export PATH={b}:/usr/bin:/bin")
        self.script = self.d + "/lab-root"
        open(self.script, "w").write(s)
        shutil.copy(os.path.join(PROFILES, self.PROFILE + ".conf"), self.d + "/limits.conf")
        self.env = dict(os.environ, LAB_ROOT_TEST="1", LAB_ROOT_CONF=self.d + "/limits.conf",
                        LAB_ROOT_OLLAMA_ENV=self.d + "/ollama.env", LAB_ROOT_MEMINFO=self.d + "/meminfo",
                        LAB_ROOT_CPU_ONLINE=self.d + "/online", LAB_ROOT_SRV=self.srv,
                        LAB_ROOT_SNAP_DIR=self.snapdir)

    def meminfo(self, kb):
        with open(self.d + "/meminfo", "w") as f:
            f.write(f"MemTotal:       {kb} kB\n")

    def online(self, v):
        with open(self.d + "/online", "w") as f:
            f.write(v + "\n")

    def conf(self):
        return open(self.d + "/limits.conf").read()

    def lr(self, *args, **env):
        return subprocess.run(["bash", self.script, *args], text=True, capture_output=True, env=dict(self.env, **env))

    def run_root(self, sub, kv, **env):
        return subprocess.run(["bash", self.script, sub], input=kv + "\n", text=True, capture_output=True,
                              env=dict(self.env, **env))

    def calls(self):
        try:
            return open(self.d + "/calls").read()
        except OSError:
            return ""


class LabRootCompact(Base):
    """The compact preset (shared 16 GiB desktop): the old limits stay enforced."""
    PROFILE = "compact"
    MEMKB = 16000000
    ONLINE = "0-7"

    def test_preset_is_valid(self):
        r = self.lr("validate")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_runtime_set_exits_zero_and_leaves_no_tmp(self):
        r = self.run_root("limits-set-runtime", "MemoryHigh=2G")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("MemoryHigh=2G", self.calls())
        self.assertNotIn("unbound", r.stderr)

    def test_persist_exits_zero(self):
        r = self.run_root("limits-set-persist", "CPUQuota=150%")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("CPUQuota=150%", self.conf())

    def test_persist_rolls_back_when_apply_fails(self):
        orig = self.conf()
        r = self.run_root("limits-set-persist", "CPUQuota=150%", FAILSC="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.conf(), orig)

    def test_apply_sets_the_preset_and_leaves_uncapped_keys_reset(self):
        r = self.lr("limits-apply")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls().splitlines()
        for want in ("CPUQuota=200%", "MemoryHigh=3584M", "MemoryMax=4G", "MemorySwapMax=1G",
                     "AllowedCPUs=", "IOReadBandwidthMax=", "IOWriteBandwidthMax="):   # keys the preset leaves out are reset
            self.assertIn(f"systemctl set-property --runtime homelab.slice {want}", calls)
        self.assertTrue(os.path.exists(self.d + "/ollama.env"))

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
        self.meminfo(8000000)   # 7812M - 4096M reserve < 6G
        r = self.lr("slice", "active")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.calls(), "")

    def test_memory_max_over_the_host_reserve_is_rejected(self):
        for v in ("12G", "16G", "64G"):
            r = self.run_root("limits-set-persist", f"MemoryMax={v}")
            self.assertNotEqual(r.returncode, 0, v)
        self.assertIn("MemoryMax=4G", self.conf())
        self.assertEqual(self.run_root("limits-set-persist", "MemoryMax=11G").returncode, 0)

    def test_old_rejections_still_hold(self):
        for kv in ("MemoryHigh=500M", "MemoryMax=2G", "MemorySwapMax=64G", "AllowedCPUs=9", "AllowedCPUs=3-2",
                   "AllowedCPUs=0-x", "CPUQuota=900%", "CPUQuota=5%", "CPUQuota=200", "OLLAMA_MAX_LOADED_MODELS=3",
                   "PauseAboveC=96", "Bogus=1", "IOReadBandwidthMax=/dev/zz 1M", "HostReserveMiB=100"):
            r = self.run_root("limits-set-persist", kv)
            self.assertNotEqual(r.returncode, 0, kv)
        self.assertEqual(self.calls(), "")

    def test_cpu_pin_example_needs_online_cpus_and_bounds_the_quota(self):
        self.assertEqual(self.run_root("limits-set-persist", "AllowedCPUs=2-3,6-7").returncode, 0)
        self.assertNotEqual(self.run_root("limits-set-persist", "CPUQuota=500%").returncode, 0)   # > 4 CPUs
        self.assertEqual(self.run_root("limits-set-persist", "CPUQuota=400%").returncode, 0)
        self.online("0-3")
        self.assertNotEqual(self.run_root("limits-set-persist", "AllowedCPUs=2-3,6-7").returncode, 0)

    def test_io_limit_needs_a_block_device(self):
        self.assertNotEqual(self.run_root("limits-set-persist", "IOReadBandwidthMax=/dev/nvme0n1 150M").returncode, 0)
        r = self.run_root("limits-set-persist", "IOReadBandwidthMax=/dev/nvme0n1 150M", LAB_ROOT_BLOCKDEVS="/dev/nvme0n1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("IOReadBandwidthMax=/dev/nvme0n1 150M", self.conf())


class LabRootFullHost(Base):
    """The default full-host preset: nothing capped; big machines may use all of it."""
    PROFILE = "full-host"

    def test_default_file_is_the_full_host_preset(self):
        self.assertEqual(open(DEFAULT).read(), open(os.path.join(PROFILES, "full-host.conf")).read())

    def test_preset_is_valid(self):
        r = self.lr("validate")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_apply_caps_nothing(self):
        r = self.lr("limits-apply")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls().splitlines()
        for want in ("MemoryHigh=infinity", "MemoryMax=infinity", "MemorySwapMax=infinity", "AllowedCPUs=",
                     "CPUQuota=", "IOReadBandwidthMax=", "IOWriteBandwidthMax="):
            self.assertIn(f"systemctl set-property --runtime homelab.slice {want}", calls)

    def test_slice_profiles_are_uncapped(self):
        for p in ("paused", "active"):
            self.assertEqual(self.lr("slice", p).returncode, 0)
        self.assertEqual(self.calls().splitlines(),
                         ["systemctl set-property --runtime homelab.slice MemoryHigh=infinity MemoryMax=infinity MemorySwapMax=infinity"] * 2)

    def test_slice_profiles_follow_limits_conf(self):
        self.assertEqual(self.run_root("limits-set-persist", "MemoryHigh=32G").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "MemoryMax=40G").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "ActiveMemoryMax=60G").returncode, 0)
        open(self.d + "/calls", "w").close()
        self.lr("slice", "paused")
        self.lr("slice", "active")
        self.assertEqual(self.calls().splitlines(), [
            "systemctl set-property --runtime homelab.slice MemoryHigh=32G MemoryMax=40G MemorySwapMax=infinity",
            "systemctl set-property --runtime homelab.slice MemoryHigh=infinity MemoryMax=60G MemorySwapMax=infinity"])

    def test_big_values_are_accepted(self):
        self.assertEqual(self.run_root("limits-set-persist", "MemoryMax=63G").returncode, 0)
        self.assertEqual(self.run_root("limits-set-runtime", "CPUQuota=3200%").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "CPUQuota=3200%").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "CPUQuota=infinity").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "AllowedCPUs=16-31").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "AllowedCPUs=8-31").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "CPUQuota=2400%").returncode, 0)
        self.assertNotEqual(self.run_root("limits-set-persist", "CPUQuota=3200%").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "MemorySwapMax=16G").returncode, 0)
        self.assertIn("AllowedCPUs=8-31", self.conf())
        self.assertIn("MemoryMax=63G", self.conf())

    def test_quota_above_800_percent_follows_the_cpu_count(self):
        self.assertEqual(self.run_root("limits-set-persist", "CPUQuota=1600%").returncode, 0)
        self.assertNotEqual(self.run_root("limits-set-persist", "CPUQuota=3300%").returncode, 0)
        self.online("0-7")
        self.assertNotEqual(self.run_root("limits-set-persist", "CPUQuota=900%").returncode, 0)

    def test_any_block_device_path_is_accepted(self):
        for dev in ("/dev/sda", "/dev/nvme1n1", "/dev/mapper/vg0-root", "/dev/dm-0", "/dev/vda"):
            r = self.run_root("limits-set-persist", f"IOWriteBandwidthMax={dev} 100M", LAB_ROOT_BLOCKDEVS=dev)
            self.assertEqual(r.returncode, 0, (dev, r.stderr))
        self.assertIn("IOWriteBandwidthMax=/dev/vda 100M", self.conf())
        r = self.run_root("limits-set-runtime", "IOReadBandwidthMax=/dev/sda 1G", LAB_ROOT_BLOCKDEVS="/dev/sda /dev/vda")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("IOReadBandwidthMax=/dev/sda 1G", self.calls())

    def test_not_a_block_device_or_a_bad_path_is_rejected(self):
        for kv in ("IOReadBandwidthMax=/dev/sdz 5M", "IOReadBandwidthMax=/etc/passwd 5M",
                   "IOReadBandwidthMax=/dev/../etc/shadow 5M", "IOReadBandwidthMax=/dev/sda/./x 5M",
                   "IOReadBandwidthMax=/dev/sda 5M;id", "IOReadBandwidthMax=/dev/sda", "IOReadBandwidthMax=/dev/sda 0M"):
            r = self.run_root("limits-set-persist", kv, LAB_ROOT_BLOCKDEVS="/dev/sda /etc/passwd")
            self.assertNotEqual(r.returncode, 0, kv)

    def test_cpu_ids_must_be_online_on_this_machine(self):
        self.online("0-7")
        self.assertNotEqual(self.run_root("limits-set-persist", "AllowedCPUs=8").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "AllowedCPUs=7").returncode, 0)
        self.online("0-3,8-11")
        self.assertEqual(self.run_root("limits-set-persist", "AllowedCPUs=8-11").returncode, 0)
        self.assertNotEqual(self.run_root("limits-set-persist", "AllowedCPUs=3-8").returncode, 0)   # 4-7 are offline
        self.assertNotEqual(self.run_root("limits-set-persist", "AllowedCPUs=0-99999").returncode, 0)
        self.assertNotEqual(self.run_root("limits-set-persist", "AllowedCPUs=007").returncode, 0)

    def test_memory_max_follows_memtotal_minus_host_reserve(self):
        self.assertNotEqual(self.run_root("limits-set-persist", "MemoryMax=64G").returncode, 0)
        self.assertNotEqual(self.run_root("limits-set-persist", "MemoryMax=64513M").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "MemoryMax=64512M").returncode, 0)
        self.assertNotEqual(self.run_root("limits-set-persist", "HostReserveMiB=8192").returncode, 0)   # MemoryMax would no longer fit
        self.assertEqual(self.run_root("limits-set-persist", "MemoryMax=infinity").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "HostReserveMiB=8192").returncode, 0)
        self.assertNotEqual(self.run_root("limits-set-persist", "MemoryMax=60G").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "MemoryMax=56G").returncode, 0)
        self.assertNotEqual(self.run_root("limits-set-persist", "HostReserveMiB=100").returncode, 0)
        self.meminfo(16 * 1024 * 1024)
        self.assertNotEqual(self.run_root("limits-set-persist", "MemoryMax=56G").returncode, 0)

    def test_memory_ordering_still_enforced(self):
        self.assertNotEqual(self.run_root("limits-set-persist", "MemoryHigh=500M").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "MemoryHigh=20G").returncode, 0)
        self.assertNotEqual(self.run_root("limits-set-persist", "MemoryMax=10G").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "MemoryMax=20G").returncode, 0)

    def test_caps_can_be_reset_with_every_spelling(self):
        self.assertEqual(self.run_root("limits-set-persist", "MemoryMax=32G").returncode, 0)
        self.assertEqual(self.run_root("limits-set-persist", "AllowedCPUs=0-15").returncode, 0)
        for kv, expect in (("MemoryMax=infinity", "MemoryMax=infinity"), ("MemoryMax=unset", "MemoryMax=infinity"),
                           ("AllowedCPUs=", "AllowedCPUs=infinity"), ("AllowedCPUs=unset", "AllowedCPUs=infinity")):
            r = self.run_root("limits-set-persist", kv)
            self.assertEqual(r.returncode, 0, (kv, r.stderr))
            self.assertIn(expect, self.conf().splitlines())
        r = self.run_root("limits-set-runtime", "MemoryMax=infinity")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("homelab.slice MemoryMax=infinity", self.calls())
        r = self.run_root("limits-set-runtime", "CPUQuota=")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("homelab.slice CPUQuota=\n", self.calls())

    def test_required_keys_cannot_be_emptied_and_non_slice_keys_need_persist(self):
        for kv in ("OLLAMA_KEEP_ALIVE=", "PauseAboveC=", "HostReserveMiB=", "OLLAMA_MAX_LOADED_MODELS=unset"):
            self.assertNotEqual(self.run_root("limits-set-persist", kv).returncode, 0, kv)
        self.assertNotEqual(self.run_root("limits-set-runtime", "ActiveMemoryMax=8G").returncode, 0)
        self.assertEqual(self.calls(), "")

    def test_stdin_must_be_one_known_key_value(self):
        for kv in ("MemoryMax", "memory=1", "Nope=1", "MemoryMax=1G;id", ""):
            self.assertNotEqual(self.run_root("limits-set-persist", kv).returncode, 0, kv)

    def test_conf_with_a_bad_value_is_refused_by_apply_and_slice(self):
        with open(self.d + "/limits.conf", "a") as f:
            f.write("MemoryMax=bogus\n")
        self.assertNotEqual(self.lr("limits-apply").returncode, 0)
        self.assertNotEqual(self.lr("slice", "paused").returncode, 0)
        self.assertEqual(self.calls(), "")

    def test_test_hooks_are_ignored_for_the_real_run(self):
        # without LAB_ROOT_TEST the helper insists on root (the hook variables alone change nothing)
        env = {k: v for k, v in self.env.items() if k != "LAB_ROOT_TEST"}
        r = subprocess.run(["bash", self.script, "validate"], text=True, capture_output=True, env=env)
        if os.geteuid() != 0:
            self.assertNotEqual(r.returncode, 0)


class LabRootSnapshots(Base):
    """snapshot-srv(-cleanup) with fake btrfs/findmnt."""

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
