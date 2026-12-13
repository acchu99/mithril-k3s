# Manifest rules - what `tests/static/check-manifests.sh` enforces

Numbers below are read from the script as it stands. If a rule here disagrees with the script, the script wins: re-read it, then fix this file.

## Tiers (check 7)

Label `homelab/tier` on both the workload and its pod template, one of:

| Tier | Meaning | Required |
|---|---|---|
| `always` | runs even while gaming (paused) | nothing extra |
| `pause` | scaled to 0 by `lab pause`, back on `lab resume` | annotation `homelab/pause-order: "10"` (apps, scaled down first) or `"20"` (data, down last, up first) |
| `ondemand` | off until `lab up <group>`; returns on resume only if left up | `replicas: 0`; label `homelab/ondemand-group: monitoring` or `media` (the only groups, `ONDEMAND_GROUPS` in `bin/lab.py`); annotation pause-order; `priorityClassName: homelab-ondemand` |
| `manual` | staged, never touched by `lab` | `replicas: 0` |

- Applies to Deployments, StatefulSets and CronJobs (CronJob: label on the CronJob and its job template's pod template; no pause-order annotation; `lab pause` suspends pause-tier CronJobs).
- `lab` finds workloads by label in the namespaces `lab` and `ai` only (`MANAGED_NS`; the `lab-pauser` Roles exist only there, check 9). Put apps there.
- Changing `lab-pauser` RBAC: it may only get/list deployments, statefulsets, jobs, pods; get/update/patch on `*/scale`; get/list/patch on cronjobs; it must not be cluster-wide; the admission policy `lab-pauser-cronjob-suspend-only` must keep `failurePolicy: Fail`, `Deny`, and pin `spec.jobTemplate`.

## PriorityClasses and QoS (checks 8, 10)

`k8s/priorityclasses.yaml`: `homelab-core` value 100000, `PreemptLowerPriority`; `homelab-ondemand` value -100, `preemptionPolicy: Never`; neither is `globalDefault`; core stays below `1000000000`.

- `homelab-core` is a closed list by name: `postgres` (StatefulSet), `vaultwarden`, `authelia`. A pod with that class must be Guaranteed QoS: every container's `requests` equal `limits`, and `limits` set.
- `homelab-ondemand` is a closed list: `prometheus`, `grafana`, `jellyfin`.
- Any other workload must not set either class. To add a new core or ondemand app you must also edit `CORE` / `ONDEMAND` in the check and justify it.
- Tier names for known apps are pinned (check 11 `TIER_OF`): postgres pause/20; gitea, open-webui, headlamp pause/10; authelia, caddy, vaultwarden always; the three `immich-*` manual at replicas 0.

## Memory budget (check 6) - the numbers

Sums container `requests.memory` and `limits.memory` per tier. `replicas: 0` workloads count as one replica. initContainers are not counted. Memory values must be integer `Mi` or `Gi` (`512Mi`, `1Gi`): other forms (`0.5Gi`, `512M`) make the check script crash. The ceiling depends on the owner's hardware, chosen when running the script (it prints `6 memory budget mode: ...`):

| Mode | Command | Caps enforced |
|---|---|---|
| default (`full-host`) | `tests/static/check-manifests.sh` | none; totals are printed. Every container's memory request must be <= its limit |
| compact (shared 16 GiB desktop) | `HOMELAB_PROFILE=compact tests/static/check-manifests.sh` | always-tier requests <= 1024 Mi; always-tier limits <= 3584 Mi (paused `MemoryHigh`); always + pause + ondemand requests <= 3584 Mi (k3s allocatable about 4 Gi); always + pause + ondemand limits <= **6144 Mi** (active `MemoryMax` 6G) |
| explicit | `HOMELAB_MEM_BUDGET_MI=<MiB> tests/static/check-manifests.sh` | always + pause + ondemand limits <= the number you give (replaces the 6144 of compact when both are set) |
| `manual` tier | not counted in any mode; never touched by `lab` | |

The check prints the live totals: `PASS checks 2-16 (req/lim always X/Y Mi, all non-manual up X/Y Mi ...)`. Remaining headroom is the owner's ceiling minus those numbers. Every container needs `requests` and `limits` for both `memory` and `cpu` (check 3).

## Pod hardening (checks 3, 13, 14)

- Deployments: `strategy.type: Recreate`. Every non-init container of non-CronJobs has a `readinessProbe`. Images tagged and never `:latest` (the digest comes from kustomize, see [image-pins.md](image-pins.md)).
- Every container: `securityContext.allowPrivilegeEscalation: false`, `capabilities.drop` includes `ALL`, no `capabilities.add` (only `caddy` may keep `NET_BIND_SERVICE`), not `privileged`. Pod: no `hostNetwork`, `hostPID`, `hostIPC`.
- House style on top of the checks: `automountServiceAccountToken: false`, `enableServiceLinks: false`, `runAsNonRoot` with a numeric `runAsUser`, `seccompProfile: RuntimeDefault`, `readOnlyRootFilesystem: true` where the app allows it, `revisionHistoryLimit: 2`.
- Secrets: env vars named `*PASSWORD`, `*PASSWD`, `*SECRET`, `*TOKEN` or `*_KEY` must use `valueFrom.secretKeyRef`. A `Secret` manifest must have no `data` or `stringData` (check 5). Real values come from `lab bootstrap`.

## hostPath (check 12)

Only `hostPath.path` starting with `/srv/lab/` and `type: Directory` or `File` (never `*OrCreate`). The directory must be created by `admin/admin-setup.sh` (step 3 `mkd`, or the `NOCOW_DIRS` list in step 15 for databases and similar) with the owner equal to the container's UID, because hostPath ignores `fsGroup`. Databases get `chattr +C` while empty. `admin-undo.sh` must keep data dirs.

## Services and ClusterIPs (checks 4, 16)

Static ClusterIPs are unique and in the `want` table (name, IP, first port) in the script:

glance .50:8080, open-webui .51:8080, beszel .52:8090, gatus .53:8080, ntfy .54:80, headlamp .55:4466, postgres .56:5432, gitea .57:3000, authelia .58:9091, caddy .59:8080, vaultwarden .60:80, prometheus .61:9090, grafana .62:3000, jellyfin .63:8096 (all `10.43.0.<n>`). Immich Services use dynamic IPs. A new app gets a dynamic ClusterIP unless it needs a stable target (Gatus probe by IP, `tailscale serve`); then use the next free address (`10.43.0.64`), add it to `want`, and mind check 16: every in-cluster `SERVE_MAP` / `EDGE_SERVE_MAP` target in `admin/versions.env` must be a rendered Service `ip:port`.

## Pg-dump contract (check 15)

`CronJob pg-dump`: `0 3 * * *`, `timeZone`, `concurrencyPolicy: Forbid`, pod labels `homelab/backup: pg-dump` and `homelab/tier: pause`. `lab pause` waits (up to 30 s) for a running pod with that label.

## Not enforced, do not pretend otherwise

NetworkPolicy objects have no effect (`disable-network-policy: true`). Resource caps are per container, not per namespace. `kubeconform` is optional and only runs if installed.
