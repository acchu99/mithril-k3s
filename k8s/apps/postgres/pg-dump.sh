#!/bin/sh
# pg-dump.sh - nightly logical dumps for the pg-dump CronJob (03:00 America/New_York, before the 03:30 restic run).
# Per database: pg_dump -Fc to <db>.dump.tmp, verify with pg_restore --list, then mv to <db>.dump (atomic: restic
# never sees a half-written dump). Today's dump is also hard-linked as <db>.<YYYYMMDD>.dump; dated links older
# than 7 days are pruned. Only when every DB succeeded: write .last_success and push the Gatus heartbeat
# (external endpoint backups_pg-dump, 48h). A failure pushes success=false and exits non-zero.
set -eu
umask 077

OUT=${PG_DUMP_DIR:-/backups}
DBS=${PG_DUMP_DBS:-openwebui gitea}
STAMP=$(date +%Y%m%d)
GATUS_URL=${GATUS_URL:-http://10.43.0.53:8080}

push() { # success(true|false) error-word ; best effort, never fatal. busybox wget has no header-file option, so the
  # push token is in this pod's argv only (single-purpose token).
  [ -n "${GATUS_PUSH_TOKEN:-}" ] || { echo "pg-dump: GATUS_PUSH_TOKEN unset, heartbeat skipped"; return 0; }
  wget -q -T 10 -O /dev/null --header "Authorization: Bearer ${GATUS_PUSH_TOKEN}" --post-data "" \
    "$GATUS_URL/api/v1/endpoints/backups_pg-dump/external?success=$1&error=$2" \
    || echo "pg-dump: gatus heartbeat push failed (ignored)"
}

i=0
until pg_isready -q -h "$PGHOST" -p "${PGPORT:-5432}" -U "$PGUSER"; do
  i=$((i + 1))
  if [ "$i" -ge 24 ]; then echo "pg-dump: postgres not ready after 120s" >&2; push false postgres-not-ready; exit 1; fi
  sleep 5
done

rc=0
for db in $DBS; do
  tmp="$OUT/$db.dump.tmp"
  rm -f "$tmp"
  if pg_dump -Fc -d "$db" -f "$tmp" && [ -s "$tmp" ] && pg_restore --list "$tmp" >/dev/null; then
    mv -f "$tmp" "$OUT/$db.dump"
    ln -f "$OUT/$db.dump" "$OUT/$db.$STAMP.dump"
    echo "pg-dump: $db ok ($(wc -c <"$OUT/$db.dump") bytes)"
  else
    rm -f "$tmp"
    echo "pg-dump: $db FAILED (previous $db.dump kept)" >&2
    rc=1
  fi
done

# roles (SCRAM hashes only) so a restore onto a fresh cluster keeps ownership; same tmp -> mv rule
if pg_dumpall --globals-only -f "$OUT/globals.sql.tmp" && [ -s "$OUT/globals.sql.tmp" ]; then
  mv -f "$OUT/globals.sql.tmp" "$OUT/globals.sql"
else
  rm -f "$OUT/globals.sql.tmp"; echo "pg-dump: globals FAILED" >&2; rc=1
fi

# 7 days of dated copies (hard links: no extra space while the content is unchanged)
find "$OUT" -maxdepth 1 -type f -name '*.[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9].dump' -mtime +6 -exec rm -f {} +

if [ "$rc" -eq 0 ]; then
  date -u +%Y-%m-%dT%H:%M:%SZ >"$OUT/.last_success.tmp" && mv -f "$OUT/.last_success.tmp" "$OUT/.last_success"
  push true ""
  echo "pg-dump: all databases ok"
else
  push false dump-failed
fi
exit "$rc"
