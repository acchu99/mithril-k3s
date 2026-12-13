# Install flow - from clone to a running lab, dry-run first

Mirrors README sections 1 to 6. Blocks 1 to 3 touch no machine state beyond the working tree. Blocks 4 to 6 change the owner's machine: show the dry-run form, get a go-ahead, hand over the real command.

## 1. Clone, then customize
`git clone <your fork>`; replace placeholders ([placeholders.md](placeholders.md)). `bin/install-userland.sh` records the clone path as `LAB_REPO` in `~/.config/homelab/lab.env`.

## 2. Verify on the workstation
The commands in [checks.md](../../../_shared/checks.md). No root, no cluster, any OS with the tools.

## 3. Hardware and distro
If the machine is not CachyOS with an NVIDIA GPU, do [stage 01](../../01_adapt-host/CONTEXT.md) before continuing. Settle the hardware profile with the owner now: `full-host` (default, nothing capped) or `compact` (shared 16 GiB desktop), and any CPU pinning or IO limits they want. Their choice becomes `--profile` in block 5.

## 4. Install the userland (normal user, no root, idempotent)
`bin/install-userland.sh` needs `/usr/bin/python3` >= 3.11. It installs `lab` to `~/.local/bin`, user units (game watcher, temperature guard, Beszel agent), a default `~/.config/homelab/lab.env`, and stages `admin/` and `k8s/` under `~/.local/share/homelab/`. `lab status` afterwards shows k3s absent, which is expected.

## 5. Root setup (once, via sudo, as the user named in `LAB_USER`)
```bash
./admin/admin-setup.sh --dry-run --profile full-host   # prints "would" lines; needs no root; skips the real preflight
sudo ./admin/admin-setup.sh --profile full-host        # real run: confirms, logs to /var/log/homelab-admin-setup-<timestamp>.log
```
Use `--profile compact` (or `HOMELAB_PROFILE=compact`) on a shared 16 GiB desktop; `full-host` is the default when the flag is omitted. The profile installs `/etc/homelab/limits.conf` from `admin/etc/homelab/profiles/<name>.conf` only if that file does not exist yet, and renders the k3s `system-reserved` value (`memory=2Gi` full-host, `memory=11Gi` compact; `admin/versions.env`). It is remembered in `/var/lib/homelab/setup-state`.
- 21 steps, idempotent: preflight, packages, `/srv/lab` dirs, limits and `lab-root`, units and drop-ins, kernel modules and sysctl, NetworkManager and `lab0`, ufw, Ollama, k3s, kubeconfig, tailscale serve, sudoers, host packages, data dirs and snapshot dir, backup snapshot, backup timers, AdGuard Home, linger and self-check.
- Options: `--profile full-host|compact`, `--yes` (no prompt), `--reset-k3s` (moves an old cluster aside, deletes nothing), `--edge-auth` / `--no-edge-auth` (Authelia + Caddy in front of Glance; default off, remembered in `/var/lib/homelab/setup-state`).
- The final PASS/WARN/FAIL table is the verdict. Do not continue past a FAIL. If it warns Tailscale HTTPS is not serving yet: enable HTTPS certificates in the Tailscale admin console, run `sudo tailscale cert <fqdn>`, re-run the script.
- Undo: `./admin/admin-undo.sh --dry-run`, then `sudo ./admin/admin-undo.sh`. Data under `/srv/lab` is kept.

## 6. Bootstrap secrets and users (normal user, no sudo)
```bash
lab apply                    # kubectl apply -k k8s
lab bootstrap --dry-run      # prints the planned steps and phone/restic instructions; touches nothing, needs no cluster
lab bootstrap                # idempotent; interactive where needed
sudo ./admin/admin-setup.sh  # once more: gives AdGuard Home its user and starts it on the Tailscale IP
lab status && lab urls
```
`lab bootstrap` generates everything locally and never prints or commits it: random credentials in `~/.config/homelab/credentials.env` (file 0600, directory 0700), Secrets (`open-webui-secret`, `beszel-admin`, Postgres roles and others), the scoped kubeconfig for the game watcher (`~/.kube/lab-pause.yaml`), ntfy users and token, Beszel agent pairing, an Authelia argon2id and AdGuard bcrypt hash made in a throwaway pod, a Gitea admin and mirror token, the Ollama model pull with a real generate, and (if the file exists) the Cloudflare tunnel token ([stage 04](../../04_cloudflare-access/CONTEXT.md)). It exits non-zero and lists failed steps; re-run after fixing.

Exit codes of `lab`: 0 ok, 1 failure, 2 usage, 3 needs the sudo rule or k3s absent.

## Manual steps no script can do
- Copy `sudo cat /root/.config/homelab/restic.pass` into a password manager that is not on this machine. The backup includes `~/.config/homelab`, so treat every backup copy as secret.
- Open WebUI: the first account that signs up is admin. Do it over the tailnet before any public hostname exists.
- Vaultwarden first account only: `kubectl -n lab set env deploy/vaultwarden SIGNUPS_ALLOWED=true`, sign up on the Vaultwarden port, then `lab apply` to set it back to false. Keep its recovery data outside the lab.
- ntfy phone subscription steps are printed at the end of `lab bootstrap` (and by `--dry-run`).
- Optional off-site copy and Mac pull: `macos/README.md`.
