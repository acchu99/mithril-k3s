# Placeholders - what they are, where they live, how to replace them

The README section "2. Customize" is the human version and holds the canonical table and the sed pass. This file adds where each value lands and how to verify. Placeholders are deliberate so one find-and-replace keeps code, manifests and tests consistent.

| Placeholder | Meaning | Where it lands (search, do not trust this list to be complete) |
|---|---|---|
| `YOUR_USER` | Linux login that runs `sudo ./admin/admin-setup.sh` (`id -un`) | `LAB_USER` in `admin/versions.env` and `admin/libexec/homelab-backup-common`; `bin/gitea-mirror.sh`; `macos/README.md` |
| `homelab.tailnet.ts.net` | the machine's MagicDNS name (no trailing dot) | `TS_HOST` in `admin/versions.env`; defaults in `bin/lab.py` and the `lab.env` written by `bin/install-userland.sh`; Authelia, Caddy, Gitea, Open WebUI, Vaultwarden, Grafana, Beszel, Jellyfin, Glance, Gatus and ntfy config |
| `100.64.0.1` | the machine's Tailscale IPv4 (`tailscale ip -4`) | `TS_IP` in `admin/versions.env` (AdGuard DNS bind, ufw port 53 rules); Gatus DNS probes |
| `example.com` | your domain; only the optional Cloudflare names use it | Glance and Gatus links, Renovate, and a few app configs (`git grep -n example.com` lists them) |
| `YOUR_GITHUB_USER` | GitHub user or org for the mirror and Renovate | `bin/gitea-mirror.sh`, `renovate.json` |
| `America/New_York` | IANA timezone | backup and restore-verify timers (`OnCalendar=... America/New_York`), the `pg-dump` CronJob `timeZone`, AdGuard template, Renovate, `TZ` settings in some app manifests, and the tests that assert them (`tests/static/check-manifests.sh` check 15, `tests/static/check-admin.sh`) |
| `YOUR_TEAM` | your Cloudflare Access team name (`YOUR_TEAM.cloudflareaccess.com`) | documentation only; nothing in the repo uses it |
| `/srv/lab/jellyfin-media` | media path | keep it. For a separate disk, mount it at this path. Check 12 only allows hostPaths under `/srv/lab/` |

## Never replace

- `labuser` in `admin/etc/sudoers.d/50-homelab`: a lowercase stand-in `visudo` accepts; `admin-setup.sh` rewrites it to `LAB_USER` at install.
- `10.42.0.0/16`, `10.43.x.x` (ClusterIPs, asserted by `check-manifests.sh` check 4), `10.254.254.1` (`LAB_NODE_IP`).
- Anything in `README.md`: it documents the placeholders and must keep them.
- This workspace (`AGENTS.md`, `CONTEXT.md`, `stages/`, `_shared/`): it documents the placeholders too.

## The pass, with this workspace excluded

Same as the README snippet (GNU sed; edit the five values), with the extra exclusions:

```bash
LAB=$(id -un)  GH=your-github-name  DOMAIN=example.com  TZNAME=Europe/Berlin
FQDN=$(tailscale status --json | jq -r '.Self.DNSName' | sed 's/\.$//')  TSIP=$(tailscale ip -4 | head -1)

git grep -lIz -e YOUR_USER -e YOUR_GITHUB_USER -e homelab.tailnet.ts.net -e 100.64.0.1 -e example.com -e America/New_York \
    -- . ':!README.md' ':!AGENTS.md' ':!CONTEXT.md' ':!stages' ':!_shared' ':!_tools' | xargs -0 sed -i \
  -e "s/YOUR_USER/$LAB/g" -e "s/YOUR_GITHUB_USER/$GH/g" \
  -e "s/homelab\.tailnet\.ts\.net/$FQDN/g" -e "s/100\.64\.0\.1\b/$TSIP/g" \
  -e "s#America/New_York#$TZNAME#g" -e "s/example\.com/$DOMAIN/g"
```

Notes: `git grep` only sees tracked files, so `git add -N` or commit the workspace first if you want the exclusions to matter; if the workspace is untracked it is already untouched. On macOS use `sed -i ''` (BSD) or install GNU sed. If you do not use Cloudflare, leave `example.com` alone: it still renders and the `access-*` canaries are the only probes that use it (see [stage 04](../../04_cloudflare-access/CONTEXT.md)).

## Verify

```bash
git grep -nE 'YOUR_|tailnet\.ts\.net|example\.com' -- . ':!README.md' ':!AGENTS.md' ':!CONTEXT.md' ':!stages' ':!_shared'
git grep -n '100\.64\.0\.1' -- . ':!README.md' ':!stages' ':!_shared'
```

Then the checks in [checks.md](../../../_shared/checks.md). Commit the customised copy to the owner's own repo (private is fine). Never commit anything from `~/.config/homelab`.
