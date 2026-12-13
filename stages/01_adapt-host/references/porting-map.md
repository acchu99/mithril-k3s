# Porting map - every host-specific assumption, and where it lives

Shipped target: CachyOS (Arch-based), NVIDIA GPU, Intel CPU (for the thermal guard), btrfs `@srv` at `/srv`, systemd, cgroup v2, ufw, nftables, NetworkManager, Tailscale. CPU count, RAM and disk are not assumed: the owner picks a hardware profile (see [sizing](sizing.md)). Unit tests, manifests and static checks run on any OS; only the host layer below is ported.

Line numbers drift; search for the quoted text.

## Distro and package manager

| Assumption | Where | Port by |
|---|---|---|
| OS gate: `grep -qiE 'cachyos' /etc/os-release \|\| die "not CachyOS"` | `admin/admin-setup.sh` step 1 | Arch-family: relax the pattern (untested). Others: replace with a check for your supported IDs. |
| Package presence: `pacman -Si $pkgs`, `pacman -Si $P24_PKGS` | step 1 | your manager's "can I see these packages" query |
| Install: `pacman -S --needed --noconfirm $PKGS` (never `-Sy`), `pacman -Q` | step 2, step 14, self-check table near the end | `apt-get install -y` / `dnf install -y` with an "already installed" test; keep it idempotent |
| Package names: `ollama`, `ollama-vulkan` or `ollama-cuda`; `P24_PKGS="restic rclone adguardhome sqlite postgresql-libs"` | step 2, `admin/versions.env` | map each name. `sqlite` gives `sqlite3`, `postgresql-libs` gives `pg_restore` (used by `homelab-restore-verify`). Ollama and AdGuard Home are often not in distro repos: use the upstream installer (see [ollama-backends](ollama-backends.md)), verify its checksum, and pin it like `K3S_*` in `versions.env`. |
| `adguardhome` system user and vendor unit come from the Arch package | step 20, `admin/etc/systemd/system/adguardhome.service.d/10-homelab.conf`, `agh_own` | create the user and unit yourself; `check-admin.sh` asserts the drop-in never sets `User=` |
| Undo removes only packages that setup installed: `pacman -Rns` | `admin/admin-undo.sh` (state lines `pkgs-new:` and `pkgs-p24-new:` in `/var/lib/homelab/setup-state`) | mirror your install/remove commands |
| Python hint `sudo pacman -S --needed python`; `/usr/bin/python3` >= 3.11 required | `bin/install-userland.sh`, `bin/lab` launcher | change the hint; keep `/usr/bin/python3` or edit the launcher and installer together |
| Protected hardening files whose hashes are recorded: `/etc/sysctl.d/99-hardening.conf`, `/etc/ufw/before.rules` | `PROTECT=` in `admin/admin-setup.sh` | adjust to the files your distro actually has |

## Hardware

| Assumption | Where | Port by |
|---|---|---|
| NVIDIA required: `nvidia-smi -L \|\| die "nvidia-smi failed"` | step 1 | no NVIDIA GPU: delete that line, keep `OLLAMA_BACKEND=vulkan` or accept CPU inference. `lab status` already prints `vram: n/a` without `nvidia-smi`. |
| Vulkan journal check expects an `NVIDIA` line (warns only) | step 9 | relax the `grep` for AMD or Intel; it never fails the run |
| Thermal guard reads Intel `coretemp` hwmon, label `Package id 0` | `package_temp()` in `bin/lab.py` | AMD (`k10temp`) and others return no temperature, so `lab tempguard` never acts. Add your sensor there and a unit test in `tests/unit/test_detector.py` or `test_tiers.py` style fakes (`LAB_FAKE_TEMP_C` fakes it). |
| `AllowedCPUs` ids | `_cpus()` / `validate_limits` in `bin/lab.py`, `cpus_online` in `admin/libexec/lab-root` | nothing to port: ids are checked against this machine's online CPUs (`/sys/devices/system/cpu/online`), any count works. `CPUQuota` is bounded by 100% x the allowed (or online) CPUs |
| IO limit device | `validate_limits` in `bin/lab.py`, `validate_one` and `is_blockdev` in `admin/libexec/lab-root` | nothing to port: any existing block device path (`/dev/sda`, `/dev/nvme1n1`, `/dev/vda`, `/dev/mapper/...`) passes the pattern and block-device test. The profiles leave the IO keys empty (compact has commented examples) |
| RAM headroom for the host | `HostReserveMiB` in `limits.conf` (default 1024, min 512), `validate_one` / `validate_limits` | set the key for the machine; `MemoryMax <= MemTotal - HostReserveMiB` |
| btrfs `@srv` mounted at `/srv` | `SRV_MOUNT`, `SNAP_DIR` in `admin/versions.env`; `lab-root snapshot-srv`; `chattr +C` on DB dirs; `homelab-backup` | no btrfs: `chattr +C` only warns, but the read-only snapshot the nightly backup depends on does not exist. Replace the snapshot mechanism in `lab-root` and keep the "fixed path, read-only, cleaned by an EXIT trap" contract that `check-admin.sh` asserts. This is the deepest change; say so. |
| NetworkManager creates a dummy `lab0` interface at `10.254.254.1/32` with a `10.43.0.0/16` route; k3s `node-ip` and `flannel-iface` use it | step 7, `admin/etc/NetworkManager/conf.d/90-homelab-k3s.conf`, `admin/etc/rancher/k3s/config.yaml` | systemd-networkd or other: create an equivalent persistent dummy interface and mark `cni0`, `flannel*`, `veth*` unmanaged |
| ufw and nftables present | step 8, `admin/etc/homelab/lab-fw.nft`, `lab-fw.service` | firewalld hosts: translate the ufw rules (kept in `admin-setup.sh` and exactly inverted in `admin-undo.sh`, asserted by `check-admin.sh`) |
| cgroup v2 and systemd | step 1 gate; `cgroup-root=/homelab` kubelet arg | not portable; stop and tell the owner |
| Steam and Heroic game detection | `cmd_gamewatch` in `bin/lab.py` (`SteamLaunch`, Flatpak id `com.heroicgameslauncher.hgl`, `LAB_STEAM_IGNORE_APPIDS`) | other launchers: extend the detector and `tests/unit/test_detector.py`; `lab pause` works manually regardless |

## Do not change when porting

`10.42.0.0/16`, `10.43.0.0/16`, `10.254.254.1`, the `labuser` stand-in in `admin/etc/sudoers.d/50-homelab`, the ClusterIP table (see [03 manifest rules](../../03_k8s-app/references/manifest-rules.md)), and the ufw serve range `443,8443:8453` unless you also edit setup, undo and `check-admin.sh`.
