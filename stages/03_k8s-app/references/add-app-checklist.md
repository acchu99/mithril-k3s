# Add-an-app checklist - every file an app can touch

Work top to bottom; skip a row only when its "when" does not apply. Each row names the check that guards it.

| # | File | Change | When | Guard |
|---|---|---|---|---|
| 1 | `k8s/apps/<app>/deployment.yaml` (or `statefulset.yaml`), `service.yaml`, `kustomization.yaml` | copy `../templates/`, fill placeholders | always | `check-manifests.sh` 1-5, 7, 12-14 |
| 2 | `k8s/kustomization.yaml` | add `- apps/<app>` to `resources:`; add the `images:` entry | always | `check-images.sh` |
| 3 | `tests/static/check-images.sh` | add the `PINS` entry, update the count in its header | new image | `check-images.sh` |
| 4 | `admin/admin-setup.sh` | create `/srv/lab/<app>` with the container UID (`mkd`, step 3; or `NOCOW_DIRS` in step 15 for databases) | hostPath data | `check-admin.sh` (chattr +C list, undo keeps data), check 12 |
| 5 | `admin/admin-undo.sh` | nothing: undo must keep data dirs. Do not add `rm -rf /srv/lab/<app>` | hostPath data | `check-admin.sh` |
| 6 | `bin/lab.py` `P24_SECRETS` and a `tests/unit/test_bootstrap_p24.py` case | secrets the app reads; also add keys to `CRED_KEYS`; any DB or user setup is a bootstrap step | app needs credentials | unit tests; checks 5 and 13 |
| 7 | `k8s/apps/postgres/initdb/10-app-roles.sh` | a role and database for the app, with its password from a Secret | app uses the shared Postgres | review; `lab bootstrap --dry-run` |
| 8 | `admin/libexec/homelab-backup` `SRV_PATHS` | add `<app>` if its data must survive; never add re-creatable or bulky data (`ollama`, `k3s`, `prometheus`, `jellyfin`, `immich`) | stateful app | `check-admin.sh` backup-paths checks |
| 9 | `k8s/apps/gatus/config.yaml` | add an endpoint; `group:` equals the tier; `alerts: [{type: ntfy}]` only for `always` tier (pause and ondemand never page) | always | review |
| 10 | `admin/versions.env` `SERVE_MAP`, `bin/lab.py` `URLS` | a `tailscale serve` port, only if it must be reachable on the tailnet; ports must sit inside the ufw range `443,8443:8453`, and 8453 is taken. A port beyond it needs `admin-setup.sh` and `admin-undo.sh` ufw rules (exact inverses) and `check-admin.sh` updated | tailnet access | check 16, `check-admin.sh` ufw checks |
| 11 | `k8s/apps/glance/glance.yml` | a dashboard link | optional | none |
| 12 | `README.md` app table | one line | public change | none |

## Decide before writing YAML

- **Tier.** Anything that must survive gaming: `always`, and on a `compact` profile it counts against the paused caps (always-tier limits <= 3584 Mi, requests <= 1024 Mi; `HOMELAB_PROFILE=compact`). On `full-host` there is no paused cap unless the owner set one. Most apps: `pause`. Heavy and occasional: `ondemand` in group `monitoring` or `media`; a new group means editing `GROUPS` in the check, `ONDEMAND_GROUPS` in `bin/lab.py` and tests. Not ready or too big: `manual` at `replicas: 0`, like Immich.
- **Memory.** Start from the template's `64Mi` request and `256Mi` limit and measure; then fit the owner's budget in check 6: 6144 Mi on a compact profile, or the ceiling the owner gives you with `HOMELAB_MEM_BUDGET_MI` on the default profile ([manifest-rules.md](manifest-rules.md)). Ask which applies. Requests must equal limits only for `homelab-core` pods (Guaranteed QoS); other apps stay Burstable.
- **Reachability.** In-cluster only by default. Tailnet: item 10. Public: [stage 04](../../04_cloudflare-access/CONTEXT.md); never publish an app that has no login of its own or Access in front of it.
- **State.** Prefer the shared Postgres (`postgres` StatefulSet, pause/20) over a new database per app. Run a pause-tier app with `pause-order: "10"` so it stops before and starts after Postgres.
- **NetworkPolicy** would do nothing here. Say so if asked for isolation.

## After the files

1. `_shared/checks.md` commands, all green.
2. Hand the owner the order: `./admin/admin-setup.sh --dry-run` then the real run (only if you changed host dirs, ports or ufw), `lab apply`, `lab bootstrap --dry-run` then `lab bootstrap` (only if secrets changed), `lab status`, `lab urls`.
