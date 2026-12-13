import os, sys, unittest
sys.path.insert(0, os.path.dirname(__file__))
from labmod import lab

ON = set(range(8)); MT = 15 * 1024 ** 3
BASE = {"AllowedCPUs": "2-3,6-7", "CPUQuota": "200%", "MemoryHigh": "3584M", "MemoryMax": "4G",
        "MemorySwapMax": "1G", "IOReadBandwidthMax": "/dev/nvme0n1 150M",
        "IOWriteBandwidthMax": "/dev/nvme0n1 75M", "OLLAMA_MAX_LOADED_MODELS": "1",
        "OLLAMA_KEEP_ALIVE": "5m", "PauseAboveC": "90", "ResumeBelowC": "80"}


def errs(**kw):
    c = dict(BASE); c.update(kw)
    return lab.validate_limits(c, online=ON, memtotal=MT, check_device=False)


class Limits(unittest.TestCase):
    def test_default_valid(self):
        self.assertEqual(errs(), [])

    def test_bad(self):
        for kw in [dict(AllowedCPUs="9"), dict(AllowedCPUs="3-2"), dict(AllowedCPUs=""),
                   dict(CPUQuota="5%"), dict(CPUQuota="900%"), dict(CPUQuota="200"),
                   dict(MemoryHigh="500M"), dict(MemoryMax="2G"), dict(MemoryMax="64G"),
                   dict(MemoryMax="12G"), dict(MemorySwapMax="8G"), dict(MemoryHigh="3 G"),
                   dict(IOReadBandwidthMax="/dev/nvme0n1p2 150M"), dict(IOWriteBandwidthMax="/dev/zz 1M"),
                   dict(OLLAMA_MAX_LOADED_MODELS="3"), dict(OLLAMA_KEEP_ALIVE="soon"),
                   dict(PauseAboveC="96"), dict(PauseAboveC="82"), dict(ResumeBelowC="x"), dict(Bogus="1")]:
            self.assertTrue(errs(**kw), kw)

    def test_good_variants(self):
        for kw in [dict(AllowedCPUs="0-7", CPUQuota="800%"), dict(MemoryHigh="2G"), dict(MemoryMax="10G"),
                   dict(OLLAMA_MAX_LOADED_MODELS="2"), dict(OLLAMA_KEEP_ALIVE="-1"), dict(OLLAMA_KEEP_ALIVE="0"),
                   dict(PauseAboveC="95", ResumeBelowC="80")]:
            self.assertEqual(errs(**kw), [], kw)


if __name__ == "__main__":
    unittest.main()
