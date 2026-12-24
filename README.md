<div align="center">

# 🛡️ mithril-k3s

### One Linux box. A hardened k3s homelab that uses all of it, or steps aside while you game.

A self-hosted, single-node k3s homelab with host-level Ollama, tiered apps and your own hardware caps.

![k3s](https://img.shields.io/badge/k3s-single--node-FFC61C?logo=k3s&logoColor=black)
![Kubernetes](https://img.shields.io/badge/Kubernetes-kustomize-326CE5?logo=kubernetes&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-Linux-FCC624?logo=linux&logoColor=black)
![Access](https://img.shields.io/badge/Access-Tailscale-242424?logo=tailscale&logoColor=white)
![MIT License](https://img.shields.io/badge/License-MIT-blue)

</div>

---

## ✨ What it does

A self-hosted, single-node **k3s** homelab for one Linux machine (a server, a mini-PC or a shared gaming desktop), plus a host-level **Ollama**. Everything runs inside a systemd `homelab.slice`. You choose how much of the machine it may take with a **hardware profile**: `full-host` (the default, nothing capped) or `compact` (a shared 16 GiB desktop). On a shared machine the heavy parts are **paused automatically while you game** (Steam/Heroic detection, a thermal guard, or `lab pause`). Apps are reached over your **Tailscale** tailnet; an optional **Cloudflare Tunnel** can publish a short allowlist.

> [!WARNING]
> **Safety note.** `admin/admin-setup.sh` runs as root and changes the host: it installs packages, k3s, a firewall table, sysctls, sudoers rules, systemd units and `tailscale serve` routes. Read it, run `--dry-run` first, and use a machine you are happy to dedicate to this. `admin/admin-undo.sh` reverses it (data under `/srv/lab` is kept). The only sudo rule installed is one root-owned helper with fixed arguments (`admin/etc/sudoers.d/50-homelab`). Nothing is exposed to the LAN or internet except what you add through the Cloudflare option. Secrets are generated on your machine by `lab bootstrap` and never committed. Pins (images, k3s, Ollama) are verified by tests; do not edit digests by hand.

## 🧩 Key Features

What you get, in tiers `always | pause | ondemand | manual`:

| Area | Apps |
|---|---|
| Dashboards and monitoring | Glance (with a Service Controls page: per-app on/off toggles, [details](k8s/apps/homelab-control/README.md)), Gatus, Beszel, Prometheus + Grafana (on demand), Headlamp (tailnet-only, opens without a login prompt) |
| AI | host Ollama (Vulkan by default) + Open WebUI on Postgres |
| Files | File Browser (optional web file manager, tailnet-only, own login, [details](k8s/apps/filebrowser/README.md)) |
| Git, identity, secrets | Gitea (GitHub mirror), Authelia + Caddy (optional edge SSO), Vaultwarden |
| Network | AdGuard Home (tailnet DNS), ntfy push alerts, optional cloudflared tunnel |
| Media and photos | Jellyfin (on demand, direct play only), Immich (staged, replicas 0) |
| Backups | nightly restic of a read-only btrfs snapshot, Postgres dumps, optional Google Drive copy and a macOS pull ([macos/](macos/README.md)) |

## 📋 Prerequisites

**Hardware.** A machine that stays plugged in, an SSD with a btrfs `@srv` subvolume mounted at `/srv` (snapshots for backups use it), and a GPU only if you want GPU-backed Ollama. Size is your choice: the always tier needs about 1 GiB of RAM and every non-manual app up about 5 GiB in limits (the totals `tests/static/check-manifests.sh` prints), so 16 GB works as a shared desktop with the `compact` profile, and a 64 GB / 32-core machine can run uncapped with `full-host`. See [Hardware profiles](#hardware-profiles).

**Linux distribution.** Read this before you start, because the root script is not distro-neutral:

| Distro | Status |
|---|---|
| CachyOS | what it was built and verified on. Works as shipped |
| Arch, EndeavourOS, Manjaro | the `pacman` steps apply. Step 1 of `admin/admin-setup.sh` refuses anything whose `/etc/os-release` does not mention `cachyos`, so relax that one `grep` line. Untested |
| Ubuntu, Debian, Fedora | the userland (`bin/`), manifests (`k8s/`), unit tests and static checks run anywhere, but `admin/admin-setup.sh` installs packages with `pacman` (`ollama`, `restic`, `rclone`, `adguardhome`, `sqlite`, `postgresql-libs`) and `bin/install-userland.sh` hints at pacman. You would port step 2 (and the package preflight) to `apt`/`dnf` yourself. Treat it as a porting job, not a supported target |

Also assumed by the root script as written: cgroup v2, systemd, `ufw`, `nftables`, btrfs on `/srv`, and `nvidia-smi` working (preflight step 1 stops without it; delete that line if you have no NVIDIA GPU and keep `OLLAMA_BACKEND=vulkan`).

**Tools.** `git`, `python3` 3.11+ at `/usr/bin/python3`, `curl`, `sudo`, and `jq` for the Customize snippet. For the checks on your workstation: `kubectl` (or `kustomize`), `python3` with PyYAML and pytest, `shellcheck`, optionally `kubeconform`. k3s, `kubectl`, restic, rclone and Ollama are installed by `admin-setup.sh`, not by you.

**Tailscale (needed for remote access).** Apps are served with `tailscale serve --https=<port>` on your tailnet name, and AdGuard Home binds your Tailscale IP. Install and log in to Tailscale, enable MagicDNS and HTTPS certificates in the admin console, and make sure the machine has a tailnet name. Without Tailscale the cluster still comes up, but the serve routes, the ufw `tailscale0` rules and the DNS listener do not work as shipped.

## ⚠️ Things to know before you deploy

- **Flat pod networking.** k3s runs with `disable-network-policy: true` (`admin/etc/rancher/k3s/config.yaml`), so NetworkPolicy objects are **not enforced**: any pod can reach any other pod and service in the cluster. Isolation relies on the host firewall keeping the cluster off the LAN, per-app credentials and Authelia at the edge, not on in-cluster segmentation. Do not run untrusted workloads here.
- **Memory reservation.** The kubelet's `system-reserved` memory comes from the profile: `memory=2Gi` for `full-host`, `memory=11Gi` for `compact` (`K3S_SYSTEM_RESERVED_FULL_HOST` / `K3S_SYSTEM_RESERVED_COMPACT` in `admin/versions.env`). `admin-setup.sh` renders it into `/etc/rancher/k3s/config.yaml` (the repo file carries a `@SYSTEM_RESERVED@` placeholder). Kubernetes allocatable memory is roughly `MemTotal - system-reserved`, and Ollama's models live outside the kubelet's view: on `full-host` raise the value by what your models need, in `versions.env` before running the setup.
- **Hardware assumptions.** The setup targets CachyOS (Arch-based) and `admin-setup.sh` requires `nvidia-smi` to succeed. No profile pins CPUs or names a disk: both are yours to add (see [Hardware profiles](#hardware-profiles)).
- **Firewall table.** `admin/etc/homelab/lab-fw.nft` drops traffic arriving from outside (LAN, tailnet) that is addressed to the pod and service CIDRs `10.42.0.0/16` and `10.43.0.0/16` (and the internal `lab0` address). Pod and host-originated traffic is not affected. If you change the CIDRs in the k3s config, change them here too.
- **Backups are sensitive.** The restic backup includes `~/.config/homelab` (generated passwords, tokens and kubeconfig material) along with application data. Treat every backup copy, including the off-site one, as a secret, and protect the restic password accordingly.

## 🚀 Quick Start

### 1. Clone

```bash
git clone https://github.com/YOUR_GITHUB_USER/mithril-k3s.git
cd mithril-k3s   # clone anywhere; install-userland.sh records the path as LAB_REPO
```

### 2. Customize

Placeholders are used everywhere (code, manifests, tests, docs) so one find-and-replace pass makes the repo yours and keeps the tests consistent. In the table below the MagicDNS placeholder is written with escaped dots; the literal text in the repo has plain dots.

| Placeholder | Replace with | Where it matters |
|---|---|---|
| `YOUR_USER` | your Linux login (`id -un`) | `LAB_USER` in `admin/versions.env` and `admin/libexec/homelab-backup-common`; docs |
| `homelab\.tailnet\.ts\.net` | your machine's MagicDNS name (`tailscale status --json \| jq -r '.Self.DNSName' \| sed 's/\.$//'`) | `TS_HOST`, every app base URL, Authelia and Caddy host headers, `lab.env` defaults |
| `100.64.0.1` | your Tailscale IPv4 (`tailscale ip -4`) | `TS_IP` in `admin/versions.env` (AdGuard DNS bind, ufw), Gatus DNS probes |
| `example.com` | your domain (only the optional Cloudflare names `home.`, `chat.`, `status.`, `git.`, `media.` use it) | Glance and Gatus links, Renovate, docs |
| `YOUR_GITHUB_USER` | your GitHub user or org | `bin/gitea-mirror.sh` default owner, `renovate.json` |
| `America/New_York` | your IANA timezone | backup timers, `pg-dump` CronJob, AdGuard, Renovate, and the tests that assert them |
| `/srv/lab/jellyfin-media` | keep it. To use a separate disk, mount or bind-mount that disk **at this path** | Jellyfin `media` volume (read-only at `/media`). `tests/static/check-manifests.sh` check 12 only allows `/srv/lab/...` hostPaths |

Leave these alone: `labuser` in `admin/etc/sudoers.d/50-homelab` (a lowercase stand-in that `visudo` accepts; admin-setup rewrites it to `LAB_USER` on install) and the `10.42.x.x`/`10.43.x.x`/`10.254.254.1` cluster addresses.

A copy-pasteable pass (GNU sed; edit the five values):

```bash
LAB=$(id -un)  GH=your-github-name  DOMAIN=example.com  TZNAME=Europe/Berlin
FQDN=$(tailscale status --json | jq -r '.Self.DNSName' | sed 's/\.$//')  TSIP=$(tailscale ip -4 | head -1)

git grep -lIz -e YOUR_USER -e YOUR_GITHUB_USER -e 'homelab\.tailnet\.ts\.net' -e 100.64.0.1 -e example.com -e America/New_York \
    -- . ':!README.md' | xargs -0 sed -i \
  -e "s/YOUR_USER/$LAB/g" -e "s/YOUR_GITHUB_USER/$GH/g" \
  -e "s/homelab\.tailnet\.ts\.net/$FQDN/g" -e "s/100\.64\.0\.1\b/$TSIP/g" \
  -e "s#America/New_York#$TZNAME#g" -e "s/example\.com/$DOMAIN/g"

git grep -nE 'YOUR_|tailnet\.ts\.net|example\.com' -- . ':!README.md'   # review what is left
```

**Hardware profile.** Decide now how much of the machine the lab may take: `full-host` (default) or `compact`, see [Hardware profiles](#hardware-profiles). You pick it in step 5 with `--profile`; limits can be changed later with `lab limits set KEY VALUE --persist`.

Commit your customised copy to your own repo (private is fine) so Renovate and your history track *your* values. Never commit anything from `~/.config/homelab`.

### 3. Verify the repo on your workstation (no root, no cluster)

```bash
kubectl kustomize k8s >/dev/null           # renders
tests/static/check-manifests.sh            # tiers, ClusterIPs, hostPaths, secrets, hardening; prints the memory totals
HOMELAB_PROFILE=compact tests/static/check-manifests.sh    # same, and keeps within the compact 6144 MiB budget
HOMELAB_MEM_BUDGET_MI=8192 tests/static/check-manifests.sh # same, against a ceiling of your own (MiB)
tests/static/check-images.sh               # every image is name:tag@sha256 and one of the verified pins
tests/static/check-admin.sh                # syntax, shellcheck, visudo, no sudoers wildcards, both profiles, admin dry-runs
python3 -m pytest -q tests/unit            # lab CLI: detector, limits (full-host and compact), state, tiers, bootstrap
for f in $(git ls-files '*.sh'); do bash -n "$f" && shellcheck -S warning -x "$f"; done
```

All of these run on any OS with the tools installed (PyYAML is needed for checks 2-16 in `check-manifests.sh`). The memory budget in `check-manifests.sh` follows your hardware choice: by default it only reports the totals, `HOMELAB_PROFILE=compact` enforces the 16 GiB preset, `HOMELAB_MEM_BUDGET_MI` enforces a ceiling you pick.

<a id="hardware-profiles"></a>

## 🎛️ Hardware profiles

`homelab.slice` holds k3s, every pod and Ollama. What it may use is set in `/etc/homelab/limits.conf`, which the setup installs from one of two presets in `admin/etc/homelab/profiles/`:

| | `full-host` (default) | `compact` |
|---|---|---|
| For | a dedicated server or any machine you want to use whole, e.g. 64 GiB / 32 cores | a shared 16 GiB gaming desktop |
| CPU | no pinning, no `CPUQuota` | `CPUQuota=200%` (pinning is a commented example) |
| Memory | no `MemoryHigh` / `MemoryMax` / swap cap | paused `MemoryHigh=3584M`, `MemoryMax=4G`, `MemorySwapMax=1G`; active (`lab resume`) `ActiveMemoryHigh=5G`, `ActiveMemoryMax=6G`; `HostReserveMiB=4096` |
| IO | no limit | no limit (a commented example) |
| k3s `system-reserved` | `memory=2Gi` | `memory=11Gi` |

Choose with `sudo ./admin/admin-setup.sh --profile full-host|compact` (or `HOMELAB_PROFILE=compact`). The choice is remembered in `/var/lib/homelab/setup-state`. The preset is copied to `/etc/homelab/limits.conf` only if that file does not exist yet (an existing one is never overwritten), and the system-reserved value is rendered into the k3s config every run. To switch an installed machine, edit the keys with `lab limits set` (below) and change the reserve in `admin/versions.env` or `/etc/rancher/k3s/config.yaml`, then re-run the setup.

**Go fully uncapped.** Use `full-host`, or on an existing install reset each cap: `lab limits set MemoryHigh infinity --persist`, likewise `MemoryMax`, `MemorySwapMax`, `ActiveMemoryHigh`, `ActiveMemoryMax`, `CPUQuota`, `AllowedCPUs`, `IOReadBandwidthMax`, `IOWriteBandwidthMax`. An empty value, `unset` and `infinity` all mean "no cap". `lab pause` and `lab resume` keep working: the paused profile is the `MemoryHigh` / `MemoryMax` / `MemorySwapMax` keys, the active profile the `Active*` keys, and with nothing capped they change nothing for memory (pods are still paused and resumed).

**Pin CPUs and limit disk IO for your machine.**

```bash
lscpu -e                                   # CPU / CORE columns: pick whole cores (both hyperthread siblings)
lsblk -d -o NAME,TYPE                      # the disk the lab writes to
lab limits set AllowedCPUs 8-31 --persist  # ids must be online on this machine, any number of CPUs
lab limits set CPUQuota 2400% --persist    # at most 100% x the allowed CPUs (24 here); 3200% for all 32
lab limits set IOReadBandwidthMax '/dev/nvme0n1 500M' --persist   # any block device: /dev/sda, /dev/nvme1n1, /dev/mapper/...
lab limits set MemoryMax 56G --persist     # at most MemTotal - HostReserveMiB (default 1024 MiB, minimum 512)
lab limits set HostReserveMiB 8192 --persist   # RAM that MemoryMax may never take from the host
lab limits                                 # configured vs live values
```

Rules enforced both by `lab` and, as root, by `lab-root`: `MemoryHigh` and `MemoryMax` at least 1G, `MemoryMax >= MemoryHigh`, `MemoryMax <= MemTotal - HostReserveMiB`, `MemorySwapMax <= MemTotal`, CPU ids online, IO device an existing block device. The k3s `system-reserved` value per profile is in `admin/versions.env`; on `compact` the lab stays inside 6 GiB (`HOMELAB_PROFILE=compact tests/static/check-manifests.sh` keeps the manifests within it). Existing installs from before profiles keep their `limits.conf`: add `ActiveMemoryHigh` / `ActiveMemoryMax` (and `HostReserveMiB=4096` to keep the old 4 GiB host share) with `lab limits set ... --persist`, otherwise `lab resume` leaves memory uncapped.

## 🛠️ Install

### 4. Install the userland (as your normal user)

```bash
bin/install-userland.sh
```

Installs the `lab` CLI to `~/.local/bin`, the user units (game watcher, temperature guard, Beszel agent), a default `~/.config/homelab/lab.env`, and stages `admin/` and `k8s/` under `~/.local/share/homelab/`. It is idempotent and needs no root. Check with `lab status` (k3s is absent at this point, which is expected).

### 5. Run the root setup (once, as root via sudo)

```bash
sudo ./admin/admin-setup.sh --dry-run      # prints what it would do, changes nothing
sudo ./admin/admin-setup.sh                # the real run (full-host profile); asks to confirm, logs to /var/log/homelab-admin-setup-*.log
sudo ./admin/admin-setup.sh --profile compact   # the same for a shared 16 GiB desktop (or HOMELAB_PROFILE=compact)
```

It must be started with `sudo` from the user named in `LAB_USER` (`SUDO_USER` is checked). In one idempotent run it:

1. preflights (root, OS, cgroup v2, GPU driver, free ports 6443/11434, `pacman -Si` can see every package; run `sudo pacman -Syu` first if it complains) and records hashes of existing hardening files so it can prove it did not touch them;
2. installs packages with `pacman -S --needed` (never `-Sy`): Ollama (+ Vulkan or CUDA backend), restic, rclone, AdGuard Home, sqlite, postgresql-libs;
3. creates `/srv/lab/<app>` directories with the right owners (database dirs get `chattr +C`) and the `homelab.slice` with the caps of your profile (none for `full-host`) and the cgroup layout k3s runs under;
4. installs k3s at a pinned, checksum-verified version with a hardened config (`/etc/rancher/k3s/config.yaml`, `system-reserved` rendered for your profile), sysctls, kernel modules, and an nftables table that keeps pod and service networks off the LAN;
5. opens only the ufw ports it needs on `tailscale0` (443, 8443-8453, DNS 53 on your Tailscale IP);
6. installs Ollama bound to `127.0.0.1:11434` with a socket proxy for the pods, the `lab-root` helper and its single sudoers file (checked with `visudo -cf` first), and the backup and restore-verify timers;
7. writes your kubeconfig to `~/.kube/config` (0600), publishes each app with `tailscale serve --https=<port>`, enables lingering for your user, and prints a PASS/WARN/FAIL self-check table.

Do not continue past a FAIL. If it warns that Tailscale HTTPS is not serving yet, enable HTTPS certificates in the Tailscale admin console and run `sudo tailscale cert <your FQDN>`, then re-run the script (it is safe to re-run). Options: `--profile full-host|compact` (see [Hardware profiles](#hardware-profiles)), `--yes` (no prompt), `--reset-k3s` (move an old cluster aside), `--edge-auth` / `--no-edge-auth` (Authelia + Caddy in front of Glance; optional, leave it off until you have tried the rest of the stack).

To undo: `sudo ./admin/admin-undo.sh` (add `--dry-run` first).

### 6. Bootstrap secrets and users (as your normal user, no sudo)

```bash
lab apply                    # kubectl apply -k k8s
lab bootstrap --dry-run      # shows every step
lab bootstrap                # interactive where needed
sudo ./admin/admin-setup.sh  # once more: gives AdGuard Home its user and starts it on your Tailscale IP
lab status && lab urls
```

`lab bootstrap` is idempotent and generates everything locally: random passwords and keys for Postgres, Gitea, Authelia, Grafana, Gatus and ntfy, the scoped kubeconfig used by the game watcher, the Beszel agent pairing, an Authelia argon2id and an AdGuard bcrypt hash (computed in a throwaway pod), a Gitea admin and mirror token, and the Ollama model pull. Values land in `~/.config/homelab/` as 0600 files (`credentials.env` has the logins) and are never printed or committed. Nothing in the repo carries a real secret; `tests/static/check-manifests.sh` fails on any literal secret in a manifest.

## 🧭 Usage

Useful day-to-day: `lab pause` / `lab resume` (also automatic around games), `lab off [--hard]` / `lab on`, `lab up|down monitoring|media`, `lab limits`, `lab notify`, `lab headlamp-token`. `lab help` lists everything.

Two optional conveniences ship in the tree:

- **Service Controls** (Glance page, `/control/`): per-app on/off toggles and All On / All Off, served by `k8s/apps/homelab-control`. To also toggle host Ollama (persisting across reboots), run `sudo k8s/apps/homelab-control/host/install-ollama-ctl.sh` once. See [its README](k8s/apps/homelab-control/README.md).
- **Headlamp opens without a login prompt.** An init container builds a kubeconfig from the `headlamp-admin-token` Secret (cluster-admin; the Kubernetes token controller fills it in, nothing is in git). That makes Headlamp's reachability the whole security boundary: keep it tailnet-only and never publish it through Cloudflare Tunnel. To get the prompt back, set `-in-cluster` in `k8s/apps/headlamp/deployment.yaml` and drop the init container; `lab headlamp-token` still mints a 24h token.

## ☁️ Optional: Cloudflare Tunnel + Access

Skip this if tailnet-only is enough. The `cloudflared` Deployment ships in the manifests and sits idle until it has a token; it only makes outbound connections.

1. In Cloudflare Zero Trust, create a **Tunnel** (remotely managed) and copy its **token**.
2. Save it where `lab bootstrap` looks, readable only by you:

   ```bash
   # subshell: umask 077 does not leak into your shell, and the token is typed at a hidden prompt (not in history)
   ( umask 077; mkdir -p ~/.config/homelab; read -rsp 'Tunnel token: ' t && printf '%s' "$t" > ~/.config/homelab/cloudflared.token; echo; unset t )
   lab bootstrap          # creates secret lab/cloudflared-token and restarts the deployment on change
   ```

   `lab bootstrap` refuses a token file that is a symlink, not yours, group/world-readable, or over 4 KiB.
3. In the tunnel's **Public Hostnames**, map the names you want (`home.example.com` -> Glance, `chat.example.com` -> Open WebUI, `status.example.com` -> Gatus, `git.example.com` -> Gitea, `media.example.com` -> Jellyfin) to the in-cluster services, for example `http://glance.lab.svc.cluster.local:8080` (see `k8s/apps/*/service.yaml` for names and ports).
4. Put a Cloudflare **Access** application with an allow policy (your identity provider or one-time PIN) in front of every hostname. Your team domain looks like `YOUR_TEAM.cloudflareaccess.com`; none of this lives in the repo.
5. Keep your account ID, zone ID and tunnel ID out of the repo; only the token file above is used.
6. **Create the Open WebUI admin account over the Tailnet first.** Open Open WebUI through its tailnet address and register the admin user *before* you map `chat.example.com` publicly. The first account to sign up becomes the admin, so an exposed, unclaimed instance could be claimed by a stranger.

## 💾 Optional: off-site backups

Nightly restic runs from a read-only snapshot of `/srv` at 03:30 (local repo, 3 days) and a monthly restore test sends an ntfy message. Copy `sudo cat /root/.config/homelab/restic.pass` into a password manager that is *not* on this machine. The Google Drive copy and the macOS pull are set up in [macos/README.md](macos/README.md); the launchd label there is `com.example.homelab-drive-sync`, rename it to your own reverse-DNS if you like.

## 🗂️ Layout

| Path | What it holds |
|---|---|
| `bin/` | `lab` CLI (`lab`, `lab.py`), `install-userland.sh`, `gitea-mirror.sh` |
| `admin/` | the only root-touching code: `admin-setup.sh`, `admin-undo.sh`, `libexec/` helpers, `etc/` files mirrored onto the host, `versions.env` pins |
| `k8s/` | kustomize tree (`kubectl apply -k k8s`); every image pinned `tag@digest` in `k8s/kustomization.yaml` |
| `systemd/user/` | game watcher, temp guard, Beszel agent |
| `macos/` | launchd agent that pulls the off-site backup to a Mac |
| `tests/` | `unit/` and `static/` run anywhere; `e2e/` is for the machine itself |

## 📄 License

[MIT](LICENSE). To report a security issue, see [SECURITY.md](SECURITY.md).
