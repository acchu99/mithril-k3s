import os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(__file__))
from labmod import lab

UID = 1000


def mk(root, pid, argv, comm=None, ppid=1, uid=UID, cgroup="/user.slice/x.scope"):
    d = os.path.join(root, str(pid))
    os.makedirs(d)
    open(os.path.join(d, "cmdline"), "wb").write(b"\0".join(a.encode() for a in argv) + b"\0")
    open(os.path.join(d, "comm"), "w").write((comm or os.path.basename(argv[0]))[:15] + "\n")
    open(os.path.join(d, "status"), "w").write(f"Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
    open(os.path.join(d, "cgroup"), "w").write(f"0::{cgroup}\n")
    open(os.path.join(d, "stat"), "w").write(f"{pid} ({comm or 'x'}) S {ppid} 0 0\n")


class Detector(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.r = self.t.name

    def tearDown(self):
        self.t.cleanup()

    def det(self):
        return lab.detect(self.r, uid=UID)

    def test_steam_match(self):
        mk(self.r, 10, ["reaper", "SteamLaunch", "AppId=999999", "--", "game"])
        self.assertEqual(self.det(), ["steam:999999"])

    def test_steam_ignored_appid(self):
        mk(self.r, 10, ["reaper", "SteamLaunch", "AppId=228980"])
        self.assertEqual(self.det(), [])

    def test_steam_client_alone(self):
        mk(self.r, 10, ["/usr/bin/steam"]); mk(self.r, 11, ["steamwebhelper", "-lang"])
        self.assertEqual(self.det(), [])

    def test_heroic_idle(self):
        mk(self.r, 20, ["/opt/Heroic/heroic"], comm="heroic")
        mk(self.r, 21, ["/opt/Heroic/heroic", "--type=renderer"], comm="heroic", ppid=20)
        self.assertEqual(self.det(), [])

    def test_h1_legendary_launch(self):
        mk(self.r, 20, ["/opt/Heroic/heroic"], comm="heroic")
        mk(self.r, 22, ["legendary", "launch", "Fortnite"], ppid=20)
        self.assertEqual(self.det(), ["heroic:legendary:Fortnite"])

    def test_legendary_list_no_match(self):
        mk(self.r, 20, ["/opt/Heroic/heroic"], comm="heroic")
        mk(self.r, 22, ["legendary", "list"], ppid=20)
        self.assertEqual(self.det(), [])

    def test_gogdl_via_python(self):
        mk(self.r, 20, ["/opt/Heroic/heroic"], comm="heroic")
        mk(self.r, 23, ["python3", "/x/gogdl", "launch", "abc"], comm="python3", ppid=20)
        self.assertEqual(self.det(), ["heroic:gogdl:abc"])

    def test_h2_wine_under_heroic(self):
        mk(self.r, 20, ["/opt/Heroic/heroic"], comm="heroic")
        mk(self.r, 24, ["sh", "-c", "x"], ppid=20)
        mk(self.r, 25, ["wine64-preloader", "C:\\Games\\Game.exe"], comm="wine64-preloader", ppid=24)
        self.assertEqual(self.det(), ["heroic:wine:Game.exe"])

    def test_wine_not_under_heroic(self):
        mk(self.r, 25, ["wine64-preloader", "C:\\Games\\Game.exe"], comm="wine64-preloader")
        self.assertEqual(self.det(), [])

    def test_other_uid(self):
        mk(self.r, 10, ["reaper", "SteamLaunch", "AppId=5"], uid=1001)
        self.assertEqual(self.det(), [])

    def test_dummy_process_name(self):
        mk(self.r, 10, ["reaper", "-c", "import time", "SteamLaunch", "AppId=999999"])
        self.assertEqual(self.det(), ["steam:999999"])

    # --- native Heroic (Arch heroic-games-launcher: electron43 .../app.asar) ---
    ASAR = "/usr/lib/heroic-games-launcher/app.asar"

    def test_native_heroic_ui_alone(self):
        mk(self.r, 30, ["electron43", self.ASAR], comm="electron43")
        mk(self.r, 31, ["electron43", self.ASAR, "--type=gpu-process"], comm="electron43", ppid=30)
        self.assertEqual(self.det(), [])

    def test_native_heroic_legendary_gogdl_nile(self):
        mk(self.r, 30, ["electron43", self.ASAR], comm="electron43")
        mk(self.r, 32, ["/opt/legendary", "launch", "Sugar"], comm="legendary", ppid=30)
        mk(self.r, 33, ["/usr/lib/heroic/gogdl", "launch", "123"], comm="gogdl", ppid=30)
        mk(self.r, 34, ["/usr/lib/heroic/nile", "launch", "amzn1"], comm="nile", ppid=30)
        self.assertEqual(self.det(), ["heroic:legendary:Sugar", "heroic:gogdl:123", "heroic:nile:amzn1"])

    # --- Heroic Flatpak ---
    FP = "app-flatpak-com.heroicgameslauncher.hgl-4242.scope"

    def test_flatpak_heroic_ui_and_bwrap_alone(self):
        mk(self.r, 40, ["bwrap", "--args", "3", "--app-path", "/app", "com.heroicgameslauncher.hgl"], comm="bwrap")
        mk(self.r, 41, ["/app/bin/heroic"], comm="heroic", ppid=40, cgroup=f"/user.slice/{self.FP}")
        mk(self.r, 42, ["/app/bin/heroic", "--type=renderer"], comm="heroic", ppid=41, cgroup=f"/user.slice/{self.FP}")
        self.assertEqual(self.det(), [])

    def test_flatpak_heroic_game_even_if_reparented(self):
        mk(self.r, 41, ["/app/bin/heroic"], comm="heroic", cgroup=f"/user.slice/{self.FP}")
        # reparented to init (ppid 1) but still inside the flatpak scope
        mk(self.r, 43, ["legendary", "launch", "Fortnite"], ppid=1, cgroup=f"/user.slice/{self.FP}")
        mk(self.r, 44, ["wine64-preloader", "Z:\\g\\Game.exe"], comm="wine64-preloader", ppid=1,
           cgroup=f"/user.slice/{self.FP}")
        self.assertEqual(self.det(), ["heroic:legendary:Fortnite", "heroic:wine:Game.exe"])

    def test_wine_outside_any_heroic_still_ignored(self):
        mk(self.r, 45, ["wine64-preloader", "C:\\x\\a.exe"], comm="wine64-preloader", cgroup="/user.slice/other.scope")
        self.assertEqual(self.det(), [])

    def test_steam_webhelper_and_228980(self):
        mk(self.r, 50, ["/usr/lib/steam/steam"], comm="steam")
        mk(self.r, 51, ["steamwebhelper", "-lang=en"], comm="steamwebhelper", ppid=50)
        mk(self.r, 52, ["reaper", "SteamLaunch", "AppId=228980", "--", "x"], ppid=50)
        self.assertEqual(self.det(), [])


if __name__ == "__main__":
    unittest.main()
