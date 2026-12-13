# Checks - the commands that gate every change

Run from the repo root. None needs root or a running cluster. Run all of them before you finish any stage.

```bash
kubectl kustomize k8s >/dev/null           # renders (or: kustomize build k8s >/dev/null)
tests/static/check-manifests.sh            # checks 1-16: tiers, ClusterIPs, hostPaths, secrets, hardening; memory totals (default, no ceiling)
tests/static/check-images.sh               # every image is name:tag@sha256 and exactly one of the verified pins
tests/static/check-admin.sh                # syntax, shellcheck, visudo, no sudoers wildcards, both profiles, admin dry-runs, backup contracts
python3 -m pytest -q tests/unit            # lab CLI: detector, limits (full-host and compact), state, tiers, bootstrap, lab-root
for f in $(git ls-files '*.sh'); do bash -n "$f" && shellcheck -S warning -x "$f"; done
python3 -I _tools/links.py                 # every markdown link and Inputs path resolves (0 broken)
```

The memory budget of `check-manifests.sh` depends on the owner's hardware, so run it in the mode that matches their profile (and in the default mode as well):

```bash
tests/static/check-manifests.sh                              # default / full-host: totals reported, no ceiling
HOMELAB_PROFILE=compact tests/static/check-manifests.sh      # compact (16 GiB shared desktop): limits <= 6144 Mi, always <= 3584 Mi, requests <= 3584 Mi
HOMELAB_MEM_BUDGET_MI=6144 tests/static/check-manifests.sh   # an explicit ceiling in MiB for "every non-manual workload up" (any number)
```

Each run prints `6 memory budget mode: ...` so the report can say which budget was applied. If you do not know the owner's profile, ask; do not pick a ceiling yourself.

Before the first commit of new files, `git ls-files` does not list them: add them with `git add -N <path>` (intent to add, nothing is committed) or run `shellcheck` on them by path.

## Tool needs

- `kubectl` or `kustomize` (`check-manifests.sh` and `check-images.sh` render `k8s/`; each prints `FAIL no kubectl or kustomize installed` otherwise). `check-admin.sh` does not need either.
- `python3` with PyYAML for `check-manifests.sh` checks 2-16. Without PyYAML it prints `WARN checks 2-16 skipped` and `check ok (partial)`: that is not a pass. `check-images.sh` needs only the standard library. `pytest` for the unit tests.
- `shellcheck` (and `visudo` for `check-admin.sh`; each is reported `SKIP` if absent). Optional `kubeconform`, found via `$KUBECONFORM`, `PATH`, or `~/.cache/homelab-tools/kubeconform/kubeconform`.
- Optional: `HOMELAB_DIGESTS_MD=/path/to/table.md tests/static/check-images.sh` also compares the pin table to a markdown table you keep.

## What each script proves

| Script | Proves |
|---|---|
| `check-manifests.sh` | 1 renders; 2 no untagged or `:latest` image; 3 Recreate strategy, tier labels, cpu and memory requests and limits on every container, readinessProbe on non-CronJob containers; 4 static ClusterIPs unique and as expected; 5 no Secret carries data; 6 memory budget; 7 tier convention; 8 PriorityClasses; 9 `lab-pauser` RBAC and its admission policy; 10 core and ondemand classes by name; 11 tier and pause order of known apps; 12 hostPath only under `/srv/lab/`, type Directory or File; 13 no literal secret env; 14 container hardening; 15 `pg-dump` CronJob contract; 16 every tailscale serve target is a rendered Service |
| `check-images.sh` | every rendered image is `name:tag@sha256:<64 hex>`; the `images:` block of `k8s/kustomization.yaml` equals the verified table in the script (18 pins); every pin is used; no manifest under `k8s/` carries its own digest |
| `check-admin.sh` | `bash -n` and shellcheck on `admin/` scripts; `visudo -cf`; no `*` in sudoers; `--dry-run` of setup and undo (including `--profile compact` and `HOMELAB_PROFILE`); both profile files only use `lab-root` keys, `full-host` caps nothing, `compact` keeps AllowedCPUs and IO device lines as commented examples, `limits.conf.default` equals `full-host.conf`, `homelab.slice` sets no caps, `lab-root` has no hardcoded slice profile, `system-reserved` is rendered per profile; ufw serve range `443,8443:8453`; backup timers and lock contract; retention numbers; AdGuard template has no credentials |
| `tests/unit` | `lab` limits validation in both modes (uncapped full-host: empty/`infinity` caps, CPU ids above 7, any block device, quotas above 800%, big `MemoryMax`; compact: the 16 GiB limits and rejections), tier ordering for pause and resume, state file, game detector, bootstrap steps (against a fake kubectl), `lab-root` (fake `systemctl`, temp conf, meminfo, online-CPU file and block-device hooks; no real device needed) |

Failure lines start with `FAIL`. Quote them in your report. Full per-stage guidance on reading failures: [05 troubleshooting](../stages/05_validate-restore/references/troubleshooting.md).
