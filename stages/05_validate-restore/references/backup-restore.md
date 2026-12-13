# Backup and restore verification

Source of truth: `admin/libexec/homelab-backup`, `homelab-restore-verify`, `homelab-backup-common`, the timers in `admin/etc/systemd/system/`, and `k8s/apps/postgres/pg-dump-cronjob.yaml`. If this file and those disagree, the scripts win.

## What runs, and when (times use the timezone placeholder, `America/New_York` until customized)

| When | What | Where it logs |
|---|---|---|
| 03:00 daily | CronJob `pg-dump` (pause tier, `Forbid`, `startingDeadlineSeconds: 21600`) writes dumps under `/srv/lab/backups/pg` | `kubectl -n lab get cronjob,job`; Gatus heartbeat `backups_pg-dump` |
| 03:30 daily | `homelab-backup.service` (timer `Persistent=true`, in `homelab.slice`) | `journalctl -u homelab-backup`; ntfy `lab-info` ok or `lab-alerts` failed; Gatus heartbeat `backups_restic` |
| 05:00 on the 1st of each month | `homelab-restore-verify.service` | `journalctl -u homelab-restore-verify`; ntfy `lab-info` "restore-verify passed" or `lab-alerts` "FAILED" |

Gatus pages if a heartbeat is missing for 48 hours (two missed nights) or a run reports failure.

## The nightly backup, step by step

1. Takes an exclusive lock on `/run/homelab/backup.lock` (0644; `lab off` waits up to 30 s on it). One backup or verify at a time.
2. Aborts and notifies if `/srv/lab` has under `MIN_FREE_GB` (20) GiB free.
3. Creates one read-only btrfs snapshot of `/srv` through `lab-root snapshot-srv` at the fixed path `/srv/.lab-snapshots/restic` (a stale one is deleted first; the EXIT trap always runs `snapshot-srv-cleanup`). No live SQLite or WAL file is read. The sudoers rule does not allow `snapshot-srv`: only the root service calls it.
4. `restic backup` of the snapshot paths `backups/pg beszel gatus ntfy open-webui gitea authelia vaultwarden adguardhome grafana` (skipped if absent) plus `~/.config/homelab`, to the local repo `/srv/lab/backups/restic-local`. Excluded: `ollama`, `k3s`, `prometheus`, `jellyfin`, `jellyfin-media`, `immich`, the local repo, AdGuard query logs, Open WebUI cache. Then `forget --keep-daily 3 --prune`: a hard 3-day local cap on the same disk.
5. If an rclone remote named `gdrive` exists: `restic copy` to `rclone:gdrive:homelab-restic`, `forget --keep-daily 7 --keep-weekly 4 --keep-monthly 3`, pruned on Sundays. Otherwise the step is a logged no-op.
6. Exit code 3 from restic (some files unreadable) counts as a failure.

The restic password is `/root/.config/homelab/restic.pass`, created only if absent and never removed by `admin-undo.sh`. The owner must keep a copy off the machine. The backup contains `~/.config/homelab` (generated secrets), so every copy is a secret. Optional Mac pull of the Drive repo: `macos/README.md`.

## Monthly restore verification, step by step

1. Waits for the lock (up to 2 h).
2. `restic check --read-data-subset=10%` on the local repo; newest snapshot for host `homelab` tag `homelab` must be at most 72 hours old.
3. Restores the newest snapshot to `/var/tmp/restic-verify` (disk-backed, never the `/tmp` tmpfs), only if the restore size plus 20 GiB spare fits; the EXIT trap always wipes it.
4. `pg_restore --list` on every current `<db>.dump` (needs `pg_restore`, from `postgresql-libs` on Arch; skipped with a warning if absent).
5. `PRAGMA integrity_check` on every SQLite file found by header (needs `sqlite3`; skipped with a warning if absent).
6. If the Drive remote exists: `restic check` (structure only) on it.
7. ntfy pass or fail. A summary reads like `check 10% ok, snapshot Nh old, pg dumps a/b, sqlite c/d; drive: check ok`.

## Verify (owner runs; read-only first)

```bash
sudo journalctl -u homelab-backup -n 50 --no-pager
sudo journalctl -u homelab-restore-verify -n 50 --no-pager
systemctl list-timers 'homelab-*'
sudo restic -r /srv/lab/backups/restic-local --password-file /root/.config/homelab/restic.pass snapshots
```

Check that: the newest snapshot is under 72 hours old; the last restore-verify run said "passed" with `pg dumps a/b` equal and `sqlite c/d` equal; free space on `/srv/lab` is above 20 GiB.

On the owner's go-ahead only (these use disk, CPU and the lock for a while):

```bash
sudo systemctl start homelab-backup.service            # a backup now
sudo systemctl start homelab-restore-verify.service    # a restore test now
```

Prove one file restores, into a scratch directory (never into `/srv/lab`):

```bash
sudo restic -r /srv/lab/backups/restic-local --password-file /root/.config/homelab/restic.pass \
  restore latest --target /var/tmp/restore-probe \
  --include /srv/.lab-snapshots/restic/lab/vaultwarden
sudo rm -rf --one-file-system -- /var/tmp/restore-probe     # when done; look at the path first
```

Snapshot paths start with `/srv/.lab-snapshots/restic/lab/<app>` and the owner's `~/.config/homelab`.

## A real restore (disaster)

Not scripted, on purpose. Outline for the owner: stop the app (`lab pause`, or scale the Deployment to 0), restore the app's directory from the newest good snapshot into a scratch path, compare, then move it into `/srv/lab/<app>` keeping the right owner and, for database directories, a `chattr +C` directory that is empty before files are placed. Start the app and check its Gatus probe. Postgres can also be rebuilt from the `.dump` files in `backups/pg` with `pg_restore`. Plan this with the owner step by step; do not run it unprompted.

## Changing backup behaviour

Edits to the scripts must keep what `tests/static/check-admin.sh` asserts: the lock path equals `BACKUP_LOCK` in `bin/lab.py`, the lock is 0644 and uses `flock -w`, the snapshot goes through `lab-root`, retention `--keep-daily 3 --prune` locally, `MIN_FREE_GB=20`, Drive retention 7/4/3, restore to `/var/tmp/restic-verify`, and the path list neither omits `backups/pg gatus ntfy open-webui gitea authelia vaultwarden adguardhome` nor includes bulky data. Run `tests/static/check-admin.sh` after any change.
