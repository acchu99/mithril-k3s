# Repo map - where each concern lives

One home per fact. Open the file named here; do not trust a copy elsewhere.

## Host layer (root, `admin/`)

| Concern | File |
|---|---|
| the one root script (21 steps, idempotent) | `admin/admin-setup.sh`; reverse: `admin/admin-undo.sh` (both take `--dry-run`) |
| version pins, user, tailnet name and IP, serve map, k3s `system-reserved` per profile, snapshot paths | `admin/versions.env` |
| hardware profiles (caps for CPU, memory incl. the paused and active slice profiles, IO, Ollama, thermal) | `admin/etc/homelab/profiles/full-host.conf` (default, uncapped) and `compact.conf` (shared 16 GiB desktop). `admin-setup.sh --profile` installs one as `/etc/homelab/limits.conf` only if absent. `limits.conf.default` is a copy of `full-host.conf` |
| slice and boot application of caps | `admin/etc/systemd/system/homelab.slice` (no caps in the file), `lab-limits.service` (applies `limits.conf` before k3s starts) |
| root helper (fixed-argument sudo target: slice profiles, limits, btrfs snapshot) | `admin/libexec/lab-root` |
| only sudo rule | `admin/etc/sudoers.d/50-homelab` |
| k3s config (CIDRs, `system-reserved` placeholder rendered per profile, `max-pods`, disabled add-ons) | `admin/etc/rancher/k3s/config.yaml` |
| limits validation (user side) | `validate_limits` in `bin/lab.py`; root side `validate_one` in `admin/libexec/lab-root` (keep them equal) |
| LAN isolation of pod and service CIDRs | `admin/etc/homelab/lab-fw.nft`, `lab-fw.service` |
| Glance Service Controls host bridge (optional, toggles `ollama.service` over a Unix socket) | `k8s/apps/homelab-control/host/` (`ollama-ctl.py`, `ollama-ctl.service`, `install-ollama-ctl.sh`); socket dir `/srv/lab/ollama-ctl` made by `admin-setup.sh` step 3 |
| Ollama host service and socket proxy | `admin/etc/systemd/system/ollama.service.d/10-homelab.conf`, `ollama-proxy.*` |
| backups | `admin/libexec/homelab-backup`, `homelab-restore-verify`, `homelab-backup-common`; timers in `admin/etc/systemd/system/homelab-*.timer` |
| AdGuard Home (tailnet DNS) | `admin/etc/adguardhome/AdGuardHome.yaml.template`, `adguardhome.service.d/10-homelab.conf` |

## Userland (no root, `bin/`, `systemd/user/`)

- `bin/lab` is a launcher; the logic is `bin/lab.py` (stdlib only). `bin/install-userland.sh` installs it to `~/.local/bin`, and stages `admin/` and `k8s/` under `~/.local/share/homelab/`.
- `systemd/user/`: `lab-gamewatch.service` (pauses on games), `lab-tempguard.service` + `.timer` (thermal guard), `beszel-agent.service`.
- `bin/gitea-mirror.sh`: Gitea to GitHub mirror helper. `macos/`: optional Mac pull of the off-site backup.

## Cluster (`k8s/`)

- `k8s/kustomization.yaml`: resource list and the `images:` block, the single home of image pins.
- `k8s/namespaces.yaml`: namespaces `lab` and `ai` (the two `lab pause` manages). `k8s/priorityclasses.yaml`: tier convention and the two PriorityClasses. `k8s/rbac/`: `lab-pauser` (least privilege) and Headlamp.
- `k8s/apps/<app>/`: one folder per app (`deployment.yaml` or `statefulset.yaml`, `service.yaml`, `kustomization.yaml`, config files). Apps: glance, homelab-control (Glance front proxy with per-app on/off toggles; optional host bridge `host/ollama-ctl.py`), gatus, ntfy, beszel, headlamp, open-webui, ollama (EndpointSlice to the host), postgres, gitea, authelia, caddy, vaultwarden, cloudflared, monitoring (prometheus + grafana), jellyfin, immich (staged, replicas 0).
- Data lives in hostPaths under `/srv/lab/<app>` (btrfs `@srv` mounted at `/srv`).

## Tests (`tests/`)

- `tests/static/check-manifests.sh`, `check-images.sh`, `check-admin.sh`: run anywhere, no cluster. Details in [checks.md](checks.md).
- `tests/unit/`: pytest for `bin/lab.py` (`test_bootstrap*.py`, `test_detector.py`, `test_labroot.py`, `test_limits.py`, `test_state.py`, `test_tiers.py`; fakes in `fakekube.py`, loader in `labmod.py`).

## Machine-side state (not in the repo)

`~/.config/homelab/` (secrets, `lab.env`), `~/.local/state/homelab/` (`state.json`, `events.log`), `/etc/homelab/limits.conf`, `/var/lib/homelab/setup-state`, `/var/log/homelab-admin-setup-*.log`, `/srv/lab/<app>`, `/srv/lab/backups/restic-local`, `/root/.config/homelab/restic.pass`.
