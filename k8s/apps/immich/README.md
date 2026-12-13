# Immich (M6, tier `manual`, staged at `replicas: 0`)

Deferred until you have a large data disk. Immich idles at ~1.1-1.5 GiB, spikes past 2.5 GiB
while indexing, and adds 10-20% of the library in thumbnails/encoded video: on a small system disk with limited
headroom and a small `homelab.slice` (for example the `compact` profile's 4-6 GiB), that risks OOM kills and a full `/`. The manifests are here so enabling it
is a one-day job, not a project.

What is staged (all `homelab/tier: manual`, never touched by `lab pause`/`resume`/`up`/`down`):

| Deployment | Image (pinned in k8s/kustomization.yaml) | Data |
|---|---|---|
| `immich-server` | `ghcr.io/immich-app/immich-server:v3.4.2` | `/srv/lab/immich/library` -> `/data` |
| `immich-postgres` | `ghcr.io/immich-app/postgres:14-vectorchord0.4.3-pgvectors0.2.0` (as in the v3.4.2 compose) | `/srv/lab/immich/postgres` |
| `immich-valkey` | `valkey/valkey:9.2.2` | none (job queue, emptyDir) |

Machine learning is OFF (`IMMICH_MACHINE_LEARNING_ENABLED=false`, no ML Deployment, ML image not pinned). Services
are cluster-internal with dynamic ClusterIPs; no `tailscale serve` port is reserved yet.

## Enabling it (on the SSD day)

1. Mount the SSD and make `/srv/lab/immich` live on it (admin-setup.sh change with an inverse in admin-undo.sh):
   `/srv/lab/immich/library` 1000:1000 0750, `/srv/lab/immich/postgres` 999:999 0700 with `chattr +C` while empty.
2. `lab bootstrap` creates Secret `lab/immich-secrets` (`DB_PASSWORD`). Its hostPath dirs are made when you enable it (not by admin-setup).
3. Pick a static ClusterIP (next free after 10.43.0.63) and a serve port; add both to the plan, `SERVE_MAP`,
   ufw (`443,8443:<port>`) and admin-undo.sh.
4. Re-check the v3.4.2 (or newer) compose file: env names, `UPLOAD_LOCATION` mount point, Postgres image tag.
5. Scale in order: `immich-postgres`, `immich-valkey`, then `immich-server` (`kubectl -n lab scale deploy/<name> --replicas=1`).
6. Decide ML separately (CPU-only ML is another ~1-2 GiB; it would need its own image pin from the digest table).
7. Backups: add `immich/postgres` dumps (not the live dir) and decide whether the library goes to restic/Drive.

Until then: do not scale these up, and do not add `/srv/lab/immich` to `homelab-backup`'s paths.
