#!/usr/bin/env bash
# gitea-mirror.sh - mirror every GitHub repo owned by $GITHUB_MIRROR_OWNER (default YOUR_GITHUB_USER) into Gitea as a
# pull mirror (mirror=true, every 8h, visibility preserved). Idempotent: repos already in Gitea are skipped.
# Usage: gitea-mirror.sh [--dry-run]
#
# GitHub token: a FINE-GRAINED personal access token, never a classic `repo` PAT (classic tokens grant write to
# every repo and would sit, encrypted, in Gitea's DB and in the backups). Create it at
#   GitHub > Settings > Developer settings > Fine-grained tokens
#   Resource owner: YOUR_GITHUB_USER. Repository access: Only select repositories (just the repositories you want mirrored).
#   Repository permissions: Contents = Read-only, Metadata = Read-only. Nothing else.
#   Expiration: 1 year. Rotate yearly: make a new token, write it to the token file, then for each mirror update
#   Settings > Mirror settings > Authorization in Gitea (or delete and re-run this script). Revoke the old one.
# The token is read from $GITHUB_MIRROR_TOKEN or ~/.config/homelab/github-mirror.token (mode 0600/0400).
# Gitea: ~/.config/homelab/gitea.env (0600, written by `lab bootstrap`) with GITEA_TOKEN (admin token, scopes
# write:repository,read:user), optional GITEA_URL (default http://10.43.0.57:3000) and GITEA_OWNER.
#
# Tokens never appear in argv or output: curl reads its Authorization header from a 0600 file (-H @file) and
# the migrate request body (which carries the GitHub token) is a 0600 file, removed after each request.
set -euo pipefail
umask 077

CONF_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/homelab
TOKEN_FILE=$CONF_DIR/github-mirror.token
GITEA_ENV=$CONF_DIR/gitea.env
GH_OWNER=${GITHUB_MIRROR_OWNER:-YOUR_GITHUB_USER}
GH_API=https://api.github.com
INTERVAL=8h
DRY=0

for a in "$@"; do
  case $a in
    --dry-run) DRY=1 ;;
    -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

die() { echo "gitea-mirror: $*" >&2; exit 1; }
for c in curl python3; do command -v "$c" >/dev/null 2>&1 || die "$c not found"; done

mode_of() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }
private_file() { # path: must exist, be ours and not group/world readable
  [ -f "$1" ] || return 1
  [ -O "$1" ] || die "$1 is not owned by $(id -un)"
  case $(mode_of "$1") in 600|400) return 0 ;; *) die "$1 must be mode 0600 (chmod 600 $1)" ;; esac
}
# env_get FILE KEY: last KEY=value line, surrounding quotes stripped; the file is parsed, never sourced
env_get() {
  sed -n "s/^[[:space:]]*$2[[:space:]]*=[[:space:]]*//p" "$1" | tail -n 1 | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/"
}

# ---- tokens
PAT=${GITHUB_MIRROR_TOKEN:-}
if [ -z "$PAT" ]; then
  private_file "$TOKEN_FILE" || die "no GitHub token: set GITHUB_MIRROR_TOKEN or write it to $TOKEN_FILE (0600)"
  IFS= read -r PAT <"$TOKEN_FILE" || true
fi
PAT=${PAT//[[:space:]]/}
[ -n "$PAT" ] || die "GitHub token is empty"
case $PAT in
  github_pat_*) ;;
  gh[pous]_*) die "refusing a classic/OAuth GitHub token: use a fine-grained PAT (Contents + Metadata read-only)" ;;
  *) die "GitHub token does not look like a fine-grained PAT (github_pat_...)" ;;
esac

private_file "$GITEA_ENV" || die "missing $GITEA_ENV (run lab bootstrap)"
GITEA_TOKEN=$(env_get "$GITEA_ENV" GITEA_TOKEN)
GITEA_URL=$(env_get "$GITEA_ENV" GITEA_URL)
GITEA_URL=${GITEA_URL:-http://10.43.0.57:3000}
GITEA_URL=${GITEA_URL%/}
GITEA_OWNER=${GITEA_OWNER:-$(env_get "$GITEA_ENV" GITEA_OWNER)}
[ -n "$GITEA_TOKEN" ] || die "GITEA_TOKEN missing in $GITEA_ENV"

WORK=$(mktemp -d "${TMPDIR:-/tmp}/gitea-mirror.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
printf 'Authorization: Bearer %s\n' "$PAT" >"$WORK/gh.hdr"
printf 'Authorization: token %s\n' "$GITEA_TOKEN" >"$WORK/gt.hdr"

# api HDRFILE METHOD URL [BODYFILE] -> prints the HTTP code; response body in $WORK/body
api() {
  local hdr=$1 method=$2 url=$3 body=${4:-}
  local args=(-sS --max-time 120 -o "$WORK/body" -w '%{http_code}' -X "$method" -H @"$hdr" -H 'Accept: application/json')
  [ "$hdr" = "$WORK/gh.hdr" ] && args+=(-H 'X-GitHub-Api-Version: 2022-11-28')
  [ -n "$body" ] && args+=(-H 'Content-Type: application/json' --data-binary @"$body")
  curl "${args[@]}" "$url" || echo 000
}

# ---- Gitea owner (defaults to the token's user)
if [ -z "$GITEA_OWNER" ]; then
  code=$(api "$WORK/gt.hdr" GET "$GITEA_URL/api/v1/user")
  [ "$code" = 200 ] || die "Gitea /api/v1/user HTTP $code (is Gitea up at $GITEA_URL? token valid?)"
  GITEA_OWNER=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["login"])' "$WORK/body")
fi

# ---- GitHub repos owned by $GH_OWNER that this token can see (name<TAB>private<TAB>clone_url<TAB>description)
: >"$WORK/repos.tsv"
page=1
while :; do
  code=$(api "$WORK/gh.hdr" GET "$GH_API/user/repos?affiliation=owner&visibility=all&per_page=100&page=$page")
  [ "$code" = 200 ] || die "GitHub /user/repos HTTP $code (token expired, or missing Metadata: Read-only?)"
  n=$(python3 - "$WORK/body" "$GH_OWNER" "$WORK/repos.tsv" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
with open(sys.argv[3], "a") as out:
    for r in data:
        if r["owner"]["login"].lower() != sys.argv[2].lower():
            continue
        desc = " ".join((r.get("description") or "").split())[:250]
        out.write("\t".join([r["name"], "true" if r["private"] else "false", r["clone_url"], desc]) + "\n")
print(len(data))
PY
)
  [ "$n" -lt 100 ] && break
  page=$((page + 1))
  [ "$page" -le 20 ] || die "more than 2000 repos? stopping"
done
total=$(wc -l <"$WORK/repos.tsv" | tr -d ' ')
echo "GitHub: $total repo(s) owned by $GH_OWNER visible to the token; Gitea owner: $GITEA_OWNER at $GITEA_URL"
[ "$total" -gt 0 ] || die "token sees no repos owned by $GH_OWNER (check the token's repository selection)"

created=0; skipped=0; failed=0
while IFS=$'\t' read -r name private clone desc; do
  [ -n "$name" ] || continue
  code=$(api "$WORK/gt.hdr" GET "$GITEA_URL/api/v1/repos/$GITEA_OWNER/$name")
  case $code in
    200) echo "  skip    $name (already in Gitea)"; skipped=$((skipped + 1)); continue ;;
    404) ;;
    *) echo "  FAIL    $name (Gitea lookup HTTP $code)" >&2; failed=$((failed + 1)); continue ;;
  esac
  if [ "$DRY" -eq 1 ]; then echo "  would   mirror $name (private=$private, every $INTERVAL)"; continue; fi
  # body built in python from env (the token is never an argument), written 0600, deleted right after use
  MIRROR_PAT=$PAT python3 - "$WORK/req.json" "$name" "$private" "$clone" "$desc" "$GITEA_OWNER" "$INTERVAL" <<'PY'
import json, os, sys
out, name, private, clone, desc, owner, interval = sys.argv[1:8]
body = {"clone_addr": clone, "repo_name": name, "repo_owner": owner, "service": "github",
        "auth_token": os.environ["MIRROR_PAT"], "mirror": True, "mirror_interval": interval,
        "private": private == "true", "description": desc, "wiki": False, "issues": False,
        "labels": False, "milestones": False, "pull_requests": False, "releases": False, "lfs": False}
fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    json.dump(body, f)
PY
  code=$(api "$WORK/gt.hdr" POST "$GITEA_URL/api/v1/repos/migrate" "$WORK/req.json")
  rm -f "$WORK/req.json"
  case $code in
    201) echo "  created $name (private=$private, mirror every $INTERVAL)"; created=$((created + 1)) ;;
    409) echo "  skip    $name (created concurrently)"; skipped=$((skipped + 1)) ;;
    *)
      # Gitea's error message only (never echo the request)
      msg=$(python3 -c 'import json,sys
try: print(json.load(open(sys.argv[1])).get("message", "")[:200])
except Exception: print("")' "$WORK/body")
      echo "  FAIL    $name (migrate HTTP $code: $msg)" >&2; failed=$((failed + 1)) ;;
  esac
done <"$WORK/repos.tsv"

echo "done: $created created, $skipped skipped, $failed failed"
[ "$failed" -eq 0 ]
