# Checks - the commands that gate every change

Run from the repo root. None needs root or a running cluster. Run all of them before you finish any stage.

```bash
kubectl kustomize k8s >/dev/null           # renders (or: kustomize build k8s >/dev/null)
tests/static/check-manifests.sh            # checks 1-16: tiers, ClusterIPs, hostPaths, secrets, hardening, memory budget
tests/static/check-images.sh               # every image is name:tag@sha256 and exactly one of the verified pins
tests/static/check-admin.sh                # syntax, shellcheck, visudo, no sudoers wildcards, admin dry-runs, backup contracts
python3 -m pytest -q tests/unit            # lab CLI: detector, limits, state, tiers, bootstrap
for f in $(git ls-files '*.sh'); do bash -n "$f" && shellcheck -S warning -x "$f"; done
```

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
| `check-admin.sh` | `bash -n` and shellcheck on `admin/` scripts; `visudo -cf`; no `*` in sudoers; `--dry-run` of setup and undo; slice profiles equal across `limits.conf.default`, `homelab.slice`, `lab-root`, `versions.env`; ufw serve range `443,8443:8453`; backup timers and lock contract; retention numbers; AdGuard template has no credentials |
| `tests/unit` | `lab` limits validation, tier ordering for pause and resume, state file, game detector, bootstrap steps (against a fake kubectl), `lab-root` |

Failure lines start with `FAIL`. Quote them in your report. Full per-stage guidance on reading failures: [05 troubleshooting](../stages/05_validate-restore/references/troubleshooting.md).
