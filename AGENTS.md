# mithril-k3s agent workspace

mithril-k3s is a single-node, hardened k3s homelab for Linux: everything runs in a systemd `homelab.slice` whose caps the owner chooses with a hardware profile (`full-host`, uncapped, is the default; `compact` is for a shared 16 GiB desktop), apps run in tiers (`always | pause | ondemand | manual`), Ollama runs on the host, access is over Tailscale, Cloudflare Tunnel is optional. This workspace tells any coding agent how to set it up, adapt it, extend it, verify it and fix it without breaking its invariants. It is guidance only; nothing here runs on a machine.

## Where things live

| Path | What it holds |
|---|---|
| `README.md` | the human install guide; the source of truth for the install steps |
| `bin/` | `lab` CLI (`lab`, `lab.py`), `install-userland.sh`, `gitea-mirror.sh` |
| `admin/` | the only root-touching code: `admin-setup.sh`, `admin-undo.sh`, `libexec/`, `etc/`, `versions.env` |
| `k8s/` | kustomize tree; image pins live only in `k8s/kustomization.yaml` |
| `tests/` | `static/` (3 check scripts) and `unit/` (pytest for `lab`) |
| `stages/` | five task stages, each with its own contract |
| `_shared/` | rules, repo map, check commands: read these before editing |
| `_tools/links.py` | `python3 -I _tools/links.py` confirms every markdown link and `Inputs` path resolves |

## Route by task

| The task is | Go to |
|---|---|
| port to another distro, CPU, disk or GPU; choose a hardware profile or resize caps | [01_adapt-host](stages/01_adapt-host/CONTEXT.md) |
| make the repo yours; first install; secrets and users | [02_customize-bootstrap](stages/02_customize-bootstrap/CONTEXT.md) |
| add or change a Kubernetes app | [03_k8s-app](stages/03_k8s-app/CONTEXT.md) |
| publish apps through Cloudflare Tunnel + Access | [04_cloudflare-access](stages/04_cloudflare-access/CONTEXT.md) |
| run checks, troubleshoot, verify backups and restores | [05_validate-restore](stages/05_validate-restore/CONTEXT.md) |
| anything else | [CONTEXT.md](CONTEXT.md), then [_shared/repo-map.md](_shared/repo-map.md) |

Stage 05 is the gate: every other stage ends by running its checks.

## Rules for agents

Full text and the reasons: [_shared/rules.md](_shared/rules.md).

1. Never commit secrets. Nothing from `~/.config/homelab`, no tokens, passwords, kubeconfigs or restic passwords, in any file.
2. Never touch a live machine without `--dry-run` first, and only with the owner's go-ahead for the real run.
3. Never force-push, never skip hooks, never commit or push unless asked.
4. Never weaken a check to make it pass. Change the check, the code and the docs together, with the reason.
5. Run every check in [_shared/checks.md](_shared/checks.md) before you say you are done, and report failures as they are.
6. Hardware sizing (cores, RAM, caps, memory budget) is the owner's choice, including "no caps at all". Ask which profile they run, or read it from their `limits.conf`; never assume a machine.

Tools that look for a different entry file name: read this file first.
