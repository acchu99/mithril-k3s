import os, sys, unittest
sys.path.insert(0, os.path.dirname(__file__))
from labmod import lab

G = 1024 ** 3

# compact: the shared 16 GiB desktop preset (admin/etc/homelab/profiles/compact.conf) with a CPU pin and IO limits added
ON8 = set(range(8)); MT15 = 15 * G
COMPACT = {"AllowedCPUs": "2-3,6-7", "CPUQuota": "200%", "MemoryHigh": "3584M", "MemoryMax": "4G",
           "MemorySwapMax": "1G", "ActiveMemoryHigh": "5G", "ActiveMemoryMax": "6G", "HostReserveMiB": "4096",
           "IOReadBandwidthMax": "/dev/nvme0n1 150M", "IOWriteBandwidthMax": "/dev/nvme0n1 75M",
           "OLLAMA_MAX_LOADED_MODELS": "1", "OLLAMA_KEEP_ALIVE": "5m", "PauseAboveC": "90", "ResumeBelowC": "80"}
# full-host: nothing capped (admin/etc/homelab/profiles/full-host.conf) on a 32-CPU / 64 GiB machine
ON32 = set(range(32)); MT64 = 64 * G
FULL = {"AllowedCPUs": "", "CPUQuota": "", "MemoryHigh": "infinity", "MemoryMax": "infinity",
        "MemorySwapMax": "infinity", "ActiveMemoryHigh": "infinity", "ActiveMemoryMax": "infinity",
        "HostReserveMiB": "1024", "IOReadBandwidthMax": "", "IOWriteBandwidthMax": "",
        "OLLAMA_MAX_LOADED_MODELS": "1", "OLLAMA_KEEP_ALIVE": "5m", "PauseAboveC": "90", "ResumeBelowC": "80"}


def compact(**kw):
    c = dict(COMPACT); c.update(kw)
    return lab.validate_limits(c, online=ON8, memtotal=MT15, check_device=False)


def full(**kw):
    c = dict(FULL); c.update(kw)
    return lab.validate_limits(c, online=ON32, memtotal=MT64, check_device=False)


class Compact(unittest.TestCase):
    def test_default_valid(self):
        self.assertEqual(compact(), [])

    def test_bad(self):
        for kw in [dict(AllowedCPUs="9"), dict(AllowedCPUs="3-2"), dict(AllowedCPUs="0-x"), dict(AllowedCPUs="01"),
                   dict(CPUQuota="5%"), dict(CPUQuota="900%"), dict(CPUQuota="200"),
                   dict(MemoryHigh="500M"), dict(MemoryMax="2G"), dict(MemoryMax="64G"),
                   dict(MemoryMax="12G"), dict(ActiveMemoryMax="12G"), dict(ActiveMemoryMax="4G"),
                   dict(MemorySwapMax="16G"), dict(MemoryHigh="3 G"), dict(MemoryMax="0G"),
                   dict(IOReadBandwidthMax="/dev/nvme0n1p2"), dict(IOWriteBandwidthMax="/etc/passwd 1M"),
                   dict(IOWriteBandwidthMax="/dev/../etc/shadow 1M"), dict(IOReadBandwidthMax="/dev/sda 0M"),
                   dict(IOReadBandwidthMax="/dev/sda 1M; id"), dict(HostReserveMiB="100"), dict(HostReserveMiB="x"),
                   dict(OLLAMA_MAX_LOADED_MODELS="3"), dict(OLLAMA_KEEP_ALIVE="soon"),
                   dict(PauseAboveC="96"), dict(PauseAboveC="82"), dict(ResumeBelowC="x"), dict(Bogus="1")]:
            self.assertTrue(compact(**kw), kw)

    def test_good_variants(self):
        for kw in [dict(AllowedCPUs="0-7", CPUQuota="800%"), dict(MemoryHigh="2G"), dict(MemoryMax="10G"),
                   dict(ActiveMemoryMax="11G"), dict(OLLAMA_MAX_LOADED_MODELS="2"), dict(OLLAMA_KEEP_ALIVE="-1"),
                   dict(OLLAMA_KEEP_ALIVE="0"), dict(PauseAboveC="95", ResumeBelowC="80"),
                   dict(IOReadBandwidthMax="/dev/nvme0n1p2 150M"), dict(HostReserveMiB="2048", MemoryMax="12G")]:
            self.assertEqual(compact(**kw), [], kw)

    def test_host_reserve_is_the_memory_ceiling(self):
        self.assertEqual(compact(MemoryMax="11G"), [])          # 15 GiB - 4096 MiB = 11 GiB
        self.assertTrue(compact(MemoryMax="12G"))
        self.assertEqual(compact(HostReserveMiB="1024", MemoryMax="12G"), [])
        self.assertTrue(compact(HostReserveMiB="1024", MemoryMax="15G"))

    def test_cpu_ids_come_from_the_online_cpus(self):
        self.assertTrue(compact(AllowedCPUs="8"))
        self.assertTrue(compact(AllowedCPUs="0-8", CPUQuota="800%"))
        self.assertTrue(compact(AllowedCPUs="2-3", CPUQuota="300%"))   # 100% x 2 CPUs
        self.assertEqual(compact(AllowedCPUs="2-3", CPUQuota="200%"), [])


class FullHost(unittest.TestCase):
    def test_default_valid(self):
        self.assertEqual(full(), [])

    def test_everything_can_be_missing(self):
        conf = {k: v for k, v in FULL.items() if k.startswith(("OLLAMA", "Pause", "Resume"))}
        self.assertEqual(lab.validate_limits(conf, online=ON32, memtotal=MT64, check_device=False), [])

    def test_uncapped_spellings(self):
        for k in lab.SLICE_KEYS + ["ActiveMemoryHigh", "ActiveMemoryMax"]:
            for v in ("", "unset", "infinity"):
                self.assertEqual(full(**{k: v}), [], (k, v))
                self.assertEqual(compact(**{k: v}), [], (k, v))

    def test_big_machine_values(self):
        for kw in [dict(AllowedCPUs="0-31"), dict(AllowedCPUs="8-15,24-31", CPUQuota="1600%"),
                   dict(AllowedCPUs="31"), dict(CPUQuota="3200%"), dict(CPUQuota="800%"),
                   dict(MemoryHigh="48G", MemoryMax="63G"), dict(MemoryMax="63G", ActiveMemoryMax="63G"),
                   dict(MemorySwapMax="16G"), dict(MemoryMax="64512M"),
                   dict(IOReadBandwidthMax="/dev/sda 500M"), dict(IOWriteBandwidthMax="/dev/nvme1n1 2G"),
                   dict(IOReadBandwidthMax="/dev/mapper/vg0-root 300M"), dict(IOReadBandwidthMax="/dev/dm-0 50K"),
                   dict(HostReserveMiB="4096", MemoryMax="60G")]:
            self.assertEqual(full(**kw), [], kw)

    def test_still_strict(self):
        for kw in [dict(AllowedCPUs="32"), dict(AllowedCPUs="0-32", CPUQuota="3200%"),
                   dict(AllowedCPUs="3-2"), dict(AllowedCPUs="1,"), dict(AllowedCPUs="99999"),
                   dict(CPUQuota="3201%"), dict(CPUQuota="5%"), dict(CPUQuota="abc"),
                   dict(AllowedCPUs="0-3", CPUQuota="401%"),
                   dict(MemoryMax="64G"), dict(MemoryMax="64513M"), dict(MemoryHigh="500M"),
                   dict(MemoryHigh="40G", MemoryMax="20G"), dict(ActiveMemoryHigh="40G", ActiveMemoryMax="20G"),
                   dict(MemorySwapMax="65G"), dict(MemoryMax="nope"), dict(MemoryHigh="-1G"),
                   dict(IOReadBandwidthMax="sda 500M"), dict(IOReadBandwidthMax="/dev/sda"),
                   dict(IOReadBandwidthMax="/dev/sda/../../etc 5M"), dict(IOReadBandwidthMax="/dev/sda 5M extra"),
                   dict(HostReserveMiB="511"), dict(Bogus="infinity")]:
            self.assertTrue(full(**kw), kw)

    def test_block_device_must_exist(self):
        c = dict(FULL, IOReadBandwidthMax="/dev/definitely-not-a-device 5M")
        self.assertTrue(lab.validate_limits(c, online=ON32, memtotal=MT64, check_device=True))
        c["IOReadBandwidthMax"] = "/dev/null 5M"   # exists, but is a character device
        self.assertTrue(lab.validate_limits(c, online=ON32, memtotal=MT64, check_device=True))

    def test_online_cpus_default_to_this_machine(self):
        self.assertTrue(lab.validate_limits({"AllowedCPUs": "99999"}, check_device=False))
        self.assertEqual(lab.validate_limits({"AllowedCPUs": "0"}, check_device=False), [])


class Helpers(unittest.TestCase):
    def test_cpu_list(self):
        self.assertEqual(lab._cpu_list({0, 1, 2, 5}), "0-2,5")
        self.assertEqual(lab._cpu_list(set(range(32))), "0-31")

    def test_limits_set_normalises_no_cap(self):
        for k in ("MemoryMax", "AllowedCPUs", "IOReadBandwidthMax", "ActiveMemoryMax"):
            for v in ("", "unset", "infinity"):
                self.assertTrue(lab._uncapped(v), (k, v))
        self.assertFalse(lab._uncapped("4G"))


if __name__ == "__main__":
    unittest.main()
