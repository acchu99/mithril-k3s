# Troubleshooting - from a failing check or a symptom to a cause

## A. A check fails (repo only, no machine needed)

| Output | Likely cause | Fix |
|---|---|---|
| `FAIL no kubectl or kustomize installed` | tool missing | install one; report it |
| `WARN checks 2-16 skipped: python3 PyYAML missing` / `check ok (partial)` | no PyYAML | `python3 -m pip install pyyaml`; a partial run is not a pass |
| `FAIL 2 ... untagged/latest` | image has no tag in a rendered manifest | add the pin in `k8s/kustomization.yaml` ([image-pins](../../03_k8s-app/references/image-pins.md)) |
| `FAIL 3 <app>: strategy not Recreate`, `requests.memory missing`, `readinessProbe`, `tier label` | template steps skipped | compare with `k8s/apps/ntfy/deployment.yaml` |
| `FAIL 4 ... clusterIP/port mismatch` or `Service <n> missing` | a ClusterIP, first port or Service name changed | restore it, or update the `want` table deliberately |
| `FAIL 5 Secret ... carries data` | a literal secret in YAML | remove it; create it in `lab bootstrap` |
| `FAIL 6 ... memory budget`, `> paused MemoryHigh`, `always-tier requests` | the manifests exceed the budget you ran against (`6 memory budget mode:` says which: compact preset or `HOMELAB_MEM_BUDGET_MI`) | read the printed totals; shrink, change tier or stop, or confirm with the owner that the budget is what they want. See [manifest-rules](../../03_k8s-app/references/manifest-rules.md). Crash on a memory value means non `Mi`/`Gi` units |
| `FAIL 6 HOMELAB_PROFILE ...` / `HOMELAB_MEM_BUDGET_MI ...: want a positive integer` | bad environment value | use `full-host`, `compact`, or a whole number of MiB |
| `FAIL 6 <app>/<container>: memory request above its limit` | request > limit | fix the container's resources |
| `FAIL 7 ... homelab/tier` or `pause-order` or `ondemand-group` | tier convention | label both workload and pod template; add the annotation |
| `FAIL 8 ...` | PriorityClass values or `preemptionPolicy` | restore `k8s/priorityclasses.yaml` |
| `FAIL 9 ...` | `lab-pauser` Role or admission policy widened | revert the RBAC change |
| `FAIL 10 ...` / `FAIL 11 ...` | a class or tier on an app outside the closed lists | remove the class, or edit the lists with a reason |
| `FAIL 12 ... hostPath` | path outside `/srv/lab/` or `*OrCreate` | fix path and type |
| `FAIL 13 ... literal value` | secret-looking env with `value:` | use `secretKeyRef` |
| `FAIL 14 ...` | missing drop ALL, privilege escalation, host namespaces | fix `securityContext` |
| `FAIL 16 serve :<port> -> ...` | `SERVE_MAP` points at a Service that does not render | fix `admin/versions.env` or the Service |
| `not name:tag@sha256:...`, `image not in the verified table`, `verified pin never rendered`, `images: ... differs` | pin mismatch | update `images:` and `PINS` together |
| `FAIL limits.conf.default != profiles/full-host.conf`, `profile ...: key ... is not known to lab-root`, `full-host caps ...`, `compact profile memory keys`, `homelab.slice must not set caps` and similar | a profile file, `lab-root`, `homelab.slice` or `versions.env` out of step | edit the files together, see [sizing](../../01_adapt-host/references/sizing.md) |
| `FAIL k3s system-reserved placeholder / versions.env values`, `dry-run --profile compact` | `config.yaml` lost its `@SYSTEM_RESERVED@` placeholder, or `K3S_SYSTEM_RESERVED_*` is not `memory=<n>Mi\|Gi` | restore the placeholder, fix `versions.env` |
| `FAIL ... sudoers`, `visudo -cf` | a wildcard or syntax error in `50-homelab` | never add `*`; fixed arguments only |
| `FAIL admin-setup --dry-run` | a script edit broke dry-run | run `./admin/admin-setup.sh --dry-run` and read the error |
| pytest failures in `test_limits.py`, `test_tiers.py`, `test_bootstrap*.py` | behavior change in `bin/lab.py` | fix the code or update the test with the new contract |

## B. Live symptoms (owner runs; all read-only)

```bash
lab status          # k3s, pause state and reasons, tier tables, Ollama model/backend/VRAM, temperature, slice memory
lab urls            # tailnet URLs and `tailscale serve status`
lab limits          # configured vs live vs usage per cap
lab mem             # idle working set vs its limit (2800 MiB, or LAB_MEM_LIMIT_MIB)
kubectl -n lab get pods -o wide   &&   kubectl -n ai get pods
kubectl -n lab describe pod <name>        # events: scheduling, OOMKilled, probe failures
journalctl -u k3s -b --no-pager | tail -n 100
journalctl -u ollama -b --no-pager | tail -n 100
systemctl --user status lab-gamewatch.service lab-tempguard.timer
cat ~/.local/state/homelab/events.log | tail -n 50     # pause/resume history and reasons
ls /var/log/homelab-admin-setup-*.log                  # one log per admin-setup run
```

| Symptom | Look at | Typical cause |
|---|---|---|
| everything stopped, apps at 0 replicas | `lab status` paused line and reasons | `game`, `thermal` or `manual` reason; `lab resume` clears it (the game watcher resumes after `LAB_RESUME_DELAY`, 120 s default) |
| pods Pending or evicted, `ondemand` first | `kubectl describe`, `lab limits` | slice at `MemoryMax` (only if the owner's profile caps it; `full-host` does not), or the kubelet's allocatable (`MemTotal - system-reserved`) is used up; ondemand pods are preemptible by design; `lab down monitoring\|media` |
| `lab up` refused | `lab status` | refused while paused; resume first |
| `lab: ... needs sudo rule / k3s absent` (exit 3) | `~/.kube/config`, `systemctl status k3s`, `/usr/local/libexec/homelab/lab-root` | admin-setup not run, or k3s stopped by `lab off --hard`; `lab on` |
| Ollama slow, CPU only | `lab status` backend line, `journalctl -u ollama` | no `library=Vulkan` line; see [ollama-backends](../../01_adapt-host/references/ollama-backends.md) |
| a pod CrashLoop after `lab bootstrap` | `kubectl logs`, the secret it reads | missing Secret key; `lab bootstrap` is idempotent, re-run after the cause is fixed |
| Gatus red for pause/ondemand apps | expected while paused or `down` | only `always` and external probes page |
| backup alert (`backups_restic`, `pg-dump`) | `journalctl -u homelab-backup`, Gatus group `backups` | see [backup-restore](backup-restore.md) |
| cannot reach apps off the tailnet | `lab urls`, `tailscale serve status`, ufw on `tailscale0` | serve routes or ufw range `443,8443:8453`; HTTPS certificates not enabled |
| `admin-setup.sh` stops at preflight | the `FATAL:` line | OS gate, `nvidia-smi`, `pacman -Si`, port 6443 or 11434 in use, `ip_forward=0` in ufw sysctl |

Never fix a live machine by editing files under `/etc` by hand if the repo owns them: change the repo file and re-run `admin-setup.sh` (idempotent, dry-run first).
