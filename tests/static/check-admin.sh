#!/usr/bin/env bash
# Static checks for admin/: syntax, shellcheck, sudoers lint, dry-run. Runs anywhere.
set -u
cd "$(dirname "$0")/../.." || exit 1
rc=0
bad() { echo "FAIL $1"; rc=1; }
for f in admin/admin-setup.sh admin/admin-undo.sh admin/libexec/lab-root; do
  bash -n "$f" && echo "PASS bash -n $f" || bad "bash -n $f"
done
if command -v shellcheck >/dev/null; then
  for f in admin/admin-setup.sh admin/admin-undo.sh admin/libexec/lab-root; do
    shellcheck -S warning -x "$f" && echo "PASS shellcheck $f" || bad "shellcheck $f"
  done
else echo "SKIP shellcheck (not installed)"; fi
if command -v visudo >/dev/null; then
  visudo -cf admin/etc/sudoers.d/50-homelab >/dev/null && echo "PASS visudo -cf" || bad "visudo -cf"
else echo "SKIP visudo (not installed)"; fi
grep -qE '\*' admin/etc/sudoers.d/50-homelab && bad "sudoers contains wildcard" || echo "PASS sudoers has no wildcard"
admin/admin-setup.sh --dry-run >/dev/null && echo "PASS admin-setup --dry-run" || bad "admin-setup --dry-run"
admin/admin-undo.sh --dry-run >/dev/null && echo "PASS admin-undo --dry-run" || bad "admin-undo --dry-run"
grep -q 'priority raw' admin/etc/homelab/lab-fw.nft && grep -q '10.43.0.0/16' admin/etc/homelab/lab-fw.nft && echo "PASS lab-fw.nft drops pod/service CIDRs at raw" || bad "lab-fw.nft"
grep -q 'ManagedOOMMemoryPressure=' admin/etc/systemd/system/homelab.slice && bad "homelab.slice must not set ManagedOOMMemoryPressure" || echo "PASS homelab.slice has no oomd kill"

# ---- Phases 2-4 platform (M0)
# shellcheck source=../../admin/versions.env
. admin/versions.env
S=admin/etc/sudoers.d/50-homelab; LR=admin/libexec/lab-root; SU=admin/admin-setup.sh; UN=admin/admin-undo.sh
D=admin/etc/systemd/system; PROF=admin/etc/homelab/profiles; LIM=admin/etc/homelab/limits.conf.default
AGH=$D/adguardhome.service.d/10-homelab.conf
lim() { sed -n "s/^$2=//p" "$PROF/$1.conf"; }   # lim PROFILE KEY
uncapped() { case $1 in ''|unset|infinity) return 0 ;; *) return 1 ;; esac; }
mib() { case $1 in *G) echo $(( ${1%G} * 1024 )) ;; *M) echo "${1%M}" ;; esac; }
# sudoers: exactly the two fixed slice profiles; the snapshot subcommands are root-service only
[ "$(grep -cE 'lab-root slice (paused|active)(, \\)?$' "$S")" -eq 2 ] && ! grep -qE 'lab-root slice *(,|\\|$)' "$S" \
  && echo "PASS sudoers: slice paused|active only" || bad "sudoers slice rules"
grep -q 'snapshot-srv' <(grep -v '^#' "$S") && bad "sudoers must not allow snapshot-srv" || echo "PASS sudoers: no snapshot-srv"
# hardware profiles: two presets, full-host (default, nothing capped) and compact (shared 16 GiB desktop). limits.conf.default
# is the full-host preset; the paused/active slice profiles are read from limits.conf by lab-root (no literals there).
cmp -s "$LIM" "$PROF/full-host.conf" && echo "PASS limits.conf.default == profiles/full-host.conf" || bad "limits.conf.default != profiles/full-host.conf"
ROOTKEYS="$(sed -n 's/^SLICE_KEYS="\(.*\)"/\1/p' "$LR") $(sed -n 's/^ALL_KEYS="\(.*\)"/\1/p' "$LR")"
for p in full-host compact; do
  for k in $(sed -n 's/^\([A-Za-z_]*\)=.*/\1/p' "$PROF/$p.conf"); do
    case " $ROOTKEYS " in *" $k "*) ;; *) bad "profile $p: key $k is not known to lab-root" ;; esac
  done
  for k in OLLAMA_MAX_LOADED_MODELS OLLAMA_KEEP_ALIVE PauseAboveC ResumeBelowC; do
    [ -n "$(lim "$p" "$k")" ] || bad "profile $p lacks required key $k"
  done
done && echo "PASS both profiles: only lab-root keys, required keys present"
for k in AllowedCPUs CPUQuota MemoryHigh MemoryMax MemorySwapMax ActiveMemoryHigh ActiveMemoryMax IOReadBandwidthMax IOWriteBandwidthMax; do
  uncapped "$(lim full-host "$k")" || bad "full-host caps $k=$(lim full-host "$k")"
done && echo "PASS full-host profile caps nothing (cpus, memory, swap, io)"
# compact: paused <= active, MemoryMax >= MemoryHigh, no machine-specific lines as defaults, host reserve set
CH=$(mib "$(lim compact MemoryHigh)"); CM=$(mib "$(lim compact MemoryMax)"); AH=$(mib "$(lim compact ActiveMemoryHigh)"); AM=$(mib "$(lim compact ActiveMemoryMax)")
{ [ -n "$CH" ] && [ -n "$CM" ] && [ -n "$AH" ] && [ -n "$AM" ] && [ "$CM" -ge "$CH" ] && [ "$AM" -ge "$AH" ] && [ "$AH" -ge "$CH" ] && [ "$AM" -ge "$CM" ]; } \
  && [ -n "$(lim compact MemorySwapMax)" ] && [ -n "$(lim compact HostReserveMiB)" ] && [ -n "$(lim compact CPUQuota)" ] \
  && echo "PASS compact profile: paused (MemoryHigh/Max) <= active (ActiveMemoryHigh/Max), swap, CPUQuota and host reserve set" || bad "compact profile memory keys"
for k in AllowedCPUs IOReadBandwidthMax IOWriteBandwidthMax; do
  [ -z "$(lim compact "$k")" ] || bad "compact sets machine-specific $k as a default (keep it a commented example)"
  grep -q "^#$k=" "$PROF/compact.conf" || bad "compact lacks the commented $k example"
done && echo "PASS compact: AllowedCPUs and IO device lines are commented examples"
# lab-root derives paused/active from limits.conf; nothing hardcoded for one machine
grep -qE '^SLICE_(PAUSED|ACTIVE)=' "$LR" && bad "lab-root hardcodes a slice profile" || echo "PASS lab-root has no hardcoded slice profile"
grep -q 'ActiveMemoryHigh' "$LR" && grep -q 'ActiveMemoryMax' "$LR" && grep -q 'HostReserveMiB' "$LR" && ! grep -q 'MemTotal-4GiB\|total - 4096' "$LR" \
  && echo "PASS lab-root: Active* keys, HostReserveMiB, no fixed 4 GiB host rule" || bad "lab-root slice profile keys / host reserve"
grep -q '0-7' "$LR" && bad "lab-root assumes CPUs 0-7" || echo "PASS lab-root takes CPU ids from the online CPUs"
grep -qE '^SLICE_ACTIVE_MEMORY_(HIGH|MAX)=' admin/versions.env && bad "versions.env still carries SLICE_ACTIVE_MEMORY_*" || echo "PASS versions.env has no slice profile literals"
# the static unit sets no cap (the profile in limits.conf decides, applied by lab-limits.service before k3s starts)
grep -qE '^(MemoryHigh|MemoryMax|MemorySwapMax|AllowedCPUs|CPUQuota|IORead|IOWrite)' $D/homelab.slice && bad "homelab.slice must not set caps (limits.conf decides)" || echo "PASS homelab.slice sets no caps"
# k3s system-reserved: one value per profile in versions.env, rendered into config.yaml (never a literal in the repo file)
CFG=admin/etc/rancher/k3s/config.yaml
grep -qx '  - "system-reserved=@SYSTEM_RESERVED@"' "$CFG" && ! grep -q 'system-reserved=memory' "$CFG" \
  && [[ $K3S_SYSTEM_RESERVED_FULL_HOST =~ ^memory=[0-9]+(Mi|Gi)$ ]] && [[ $K3S_SYSTEM_RESERVED_COMPACT =~ ^memory=[0-9]+(Mi|Gi)$ ]] \
  && echo "PASS k3s system-reserved is rendered per profile ($K3S_SYSTEM_RESERVED_FULL_HOST / $K3S_SYSTEM_RESERVED_COMPACT)" || bad "k3s system-reserved placeholder / versions.env values"
grep -qF 'profiles/$PROFILE.conf' "$SU" && grep -qF 's/@SYSTEM_RESERVED@/$SYSTEM_RESERVED/' "$SU" && echo "PASS setup installs the chosen profile and renders system-reserved" || bad "setup profile install / render"
OUT=$(bash "$SU" --dry-run --profile full-host 2>&1)
grep -q 'profile: full-host (k3s system-reserved '"$K3S_SYSTEM_RESERVED_FULL_HOST"')' <<<"$OUT" && echo "PASS dry-run --profile full-host" || bad "dry-run --profile full-host"
# the default is full-host unless this machine's setup-state remembers another choice (a workstation has none)
if [ ! -e /var/lib/homelab/setup-state ] && [ -z "${HOMELAB_PROFILE:-}" ]; then
  OUT=$(bash "$SU" --dry-run 2>&1)
  grep -q 'profile: full-host (' <<<"$OUT" && echo "PASS dry-run: full-host is the default profile" || bad "dry-run default profile"
fi
OUT=$(bash "$SU" --dry-run --profile compact 2>&1)
grep -q 'profile: compact (k3s system-reserved '"$K3S_SYSTEM_RESERVED_COMPACT"')' <<<"$OUT" && echo "PASS dry-run --profile compact" || bad "dry-run --profile compact"
OUT=$(HOMELAB_PROFILE=compact bash "$SU" --dry-run 2>&1)
grep -q 'profile: compact' <<<"$OUT" && echo "PASS dry-run HOMELAB_PROFILE=compact" || bad "dry-run HOMELAB_PROFILE"
bash "$SU" --dry-run --profile nonsense >/dev/null 2>&1 && bad "setup accepted an unknown profile" || echo "PASS setup rejects an unknown profile"
grep -qx "SRV=$SRV_MOUNT" "$LR" && grep -qx "SNAP_DIR=$SNAP_DIR" "$LR" && echo "PASS lab-root SRV/SNAP_DIR == versions.env" || bad "lab-root SRV/SNAP_DIR"
grep -q 'cmd_snapshot_srv() {' "$LR" && grep -qF 'btrfs subvolume snapshot -r "$SRV" "$SNAP"' "$LR" && echo "PASS lab-root snapshot-srv is read-only, fixed path" || bad "lab-root snapshot-srv"
grep -q 'rm -rf' <(sed -n '/^cmd_snapshot_cleanup/,/^}/p' "$LR") && bad "snapshot cleanup must not rm -rf" || echo "PASS snapshot cleanup uses btrfs subvolume delete only"
# OOM order
grep -qx 'OOMScoreAdjust=-500' $D/k3s.service.d/10-homelab.conf && echo "PASS k3s OOMScoreAdjust=-500" || bad "k3s OOMScoreAdjust"
grep -qx 'OOMScoreAdjust=500' $D/ollama.service.d/10-homelab.conf && echo "PASS ollama OOMScoreAdjust=500" || bad "ollama OOMScoreAdjust"
# adguardhome drop-in (design decision 3)
for want in 'After=tailscaled.service' 'Wants=tailscaled.service' 'Slice=homelab.slice' 'OOMScoreAdjust=-300' \
            'Restart=on-failure' 'RestartSec=5' 'ExecStart='; do
  grep -qx "$want" "$AGH" || bad "adguardhome drop-in lacks $want"
done
grep -q '^ExecStart=.* -w /srv/lab/adguardhome -c /srv/lab/adguardhome/AdGuardHome.yaml .*127\.0\.0\.1:3000' "$AGH" \
  && grep -q '^ExecStartPre=.*seq 30.*tailscale0.*@TS_IP@' "$AGH" && echo "PASS adguardhome drop-in" || bad "adguardhome drop-in ExecStart/ExecStartPre"
# no tailnet address baked into admin/etc (rendered from versions.env at install time)
grep -rqE '100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]+\.[0-9]+' admin/etc && bad "tailnet IP literal under admin/etc" || echo "PASS no tailnet IP under admin/etc"
# firewall: lab-fw.nft never touches DNS to the tailnet address
grep -qE 'dport[^;]*\b53\b|tailscale0|100\.' admin/etc/homelab/lab-fw.nft && bad "lab-fw.nft touches :53/tailscale0/100.x" || echo "PASS lab-fw.nft leaves tailscale0/cni0 :53 alone"
grep -qE 'iifname \{[^}]*"cni0"' admin/etc/homelab/lab-fw.nft && echo "PASS lab-fw.nft accepts cni0 first" || bad "lab-fw.nft cni0 accept"
# ufw: serve range 443,8443:8453 (no 8454), port 53 rules without a proto (udp AND tcp), exact inverses in undo
grep -q 'port 443,8443:8453 proto tcp' "$SU" && ! grep -qE '^[^#]*port [0-9,:]*8454' "$SU" && echo "PASS ufw serve range 443,8443:8453" || bad "ufw serve range"
for port in $(for e in $SERVE_MAP; do echo "${e%%=*}"; done); do
  [ "$port" = 443 ] || { [ "$port" -ge 8443 ] && [ "$port" -le 8453 ]; } || bad "SERVE_MAP port $port outside ufw 443,8443:8453"
done && echo "PASS every SERVE_MAP port inside the ufw range"
for r in 'allow in on tailscale0 to "$TS_IP" port 53' 'allow in on cni0 from 10.42.0.0/16 to "$TS_IP" port 53'; do
  grep -F "$r" "$SU" | grep -q 'proto' && bad "setup: '$r' must not set proto (dns is udp+tcp)"
  grep -qF "ufw_add \"homelab: dns" "$SU" && grep -qF "$r" "$SU" || bad "setup lacks: $r"
  grep -qF "ufw delete $r" "$UN" || bad "undo lacks: ufw delete $r"
done && echo "PASS ufw port 53 rules (tailscale0 + cni0, udp+tcp) with exact undo"
grep -qF 'ufw delete allow in on tailscale0 to any port 443,8443:8453 proto tcp' "$UN" && echo "PASS undo deletes 443,8443:8453" || bad "undo 443,8443:8453"
# listener allowlist
grep -qF 'LISTEN_ALLOW="$TS_IP:53 127.0.0.1:3000"' "$SU" && grep -qF "ss -lunH 'sport = :53'" "$SU" && echo "PASS listener allowlist $TS_IP:53 (tcp+udp), 127.0.0.1:3000" || bad "listener allowlist"
# chattr +C on the 7 db dirs; undo never removes Phases 2-4 data dirs
for d in postgres vaultwarden authelia grafana jellyfin gitea open-webui; do
  grep -q "NOCOW_DIRS=.*\b$d:" "$SU" || bad "chattr +C missing for $d"
done && echo "PASS chattr +C list (7 db dirs, only while empty)"
grep -qE 'rm -rf[^#]*/srv/lab/(postgres|vaultwarden|authelia|grafana|jellyfin|gitea|adguardhome|backups|prometheus|immich)' "$UN" && bad "undo deletes Phases 2-4 data" || echo "PASS undo keeps Phases 2-4 data dirs"
# edge switch defaults off and is reversible
OUT=$(bash "$SU" --dry-run 2>&1)
grep -q 'serve --bg --https=443 http://10.43.0.50:8080' <<<"$OUT" && grep -q 'https=8453 http://10.43.0.63:8096' <<<"$OUT" && echo "PASS dry-run: edge off by default, 8448-8453 served" || bad "dry-run serve map"
grep -q 'https=8450 .*only once AdGuard Home has a user' <<<"$OUT" && echo "PASS dry-run: :8450 (AdGuard UI) gated on a user" || bad "dry-run :8450 gate"
OUT=$(bash "$SU" --dry-run --edge-auth 2>&1)
# design decision 4.3: only Glance (:443) goes through Caddy forward_auth; Headlamp (:8447) stays direct
grep -q 'https=443 http://10.43.0.59:8080' <<<"$OUT" && grep -q 'https=8447 http://10.43.0.55:4466' <<<"$OUT" && echo "PASS dry-run --edge-auth: :443 via Caddy, :8447 direct" || bad "dry-run --edge-auth"
[ "$EDGE_SERVE_MAP" = "443=10.43.0.59:8080" ] && echo "PASS EDGE_SERVE_MAP is :443 only (no forward_auth in front of Headlamp)" || bad "EDGE_SERVE_MAP must be 443=10.43.0.59:8080 only"
OUT=$(bash "$UN" --dry-run 2>&1)
grep -q 'https=8453 off' <<<"$OUT" && grep -q 'http://10.43.0.59:8080' <<<"$OUT" && grep -q 'snapshot-srv-cleanup' <<<"$OUT" && echo "PASS undo dry-run: 8448-8453 + edge routes, snapshot cleanup" || bad "undo dry-run"

# ---- Phases 2-4 M4 backups (step 19) and M5 AdGuard Home (step 20)
BK=admin/libexec/homelab-backup; RV=admin/libexec/homelab-restore-verify; BC=admin/libexec/homelab-backup-common
for f in "$BK" "$RV" bin/gitea-mirror.sh; do
  /bin/bash -n "$f" && echo "PASS bash -n $f" || bad "bash -n $f"
  [ -x "$f" ] || bad "$f not executable"
  if command -v shellcheck >/dev/null; then shellcheck -S warning -x "$f" && echo "PASS shellcheck $f" || bad "shellcheck $f"; fi
done
# unit names: setup and undo carry the same list, every listed unit exists in admin/etc, every homelab-* unit is listed
SU_UNITS=$(sed -n 's/^P24_UNITS="\(.*\)"/\1/p' "$SU" | tr ' ' '\n' | sort | tr '\n' ' ')
UN_UNITS=$(sed -n 's/^P24_UNITS="\(.*\)"/\1/p' "$UN" | tr ' ' '\n' | sort | tr '\n' ' ')
FS_UNITS=$(cd $D && ls homelab-*.service homelab-*.timer | sort | tr '\n' ' ')
[ "$SU_UNITS" = "$UN_UNITS" ] && [ "$SU_UNITS" = "$FS_UNITS" ] && echo "PASS P24 units: setup == undo == admin/etc ($SU_UNITS)" || bad "P24_UNITS setup '$SU_UNITS' undo '$UN_UNITS' files '$FS_UNITS'"
grep -qF 'BACKUP_TIMERS="homelab-backup.timer homelab-restore-verify.timer"' "$SU" && grep -q 'systemctl enable --now "$t"' "$SU" && echo "PASS setup enables both backup timers" || bad "setup backup timers"
grep -qx 'OnCalendar=\*-\*-\* 03:30:00 America/New_York' $D/homelab-backup.timer && grep -qx 'Persistent=true' $D/homelab-backup.timer && echo "PASS backup timer 03:30 America/New_York, persistent" || bad "backup timer schedule"
grep -qx 'OnCalendar=\*-\*-01 05:00:00 America/New_York' $D/homelab-restore-verify.timer && echo "PASS restore-verify monthly" || bad "restore-verify timer"
for f in homelab-backup homelab-restore-verify homelab-backup-common; do
  grep -qF "\$HERE/libexec/$f\" \"\$LX/$f\"" "$SU" || bad "setup does not install $f"
  grep -qF "/usr/local/libexec/homelab/$f" "$UN" || bad "undo does not remove $f"
done && echo "PASS setup installs / undo removes the 3 backup scripts"
grep -qx 'Slice=homelab.slice' $D/homelab-backup.service && grep -qx 'Slice=homelab.slice' $D/homelab-restore-verify.service && echo "PASS backup units in homelab.slice" || bad "backup units slice"
# contracts the backup must keep with M0 (lab.py lock, lab-root snapshot) and design decision 2
LP=bin/lab.py
LOCKP=$(sed -n 's/^LOCK=\([^ ]*\).*/\1/p' "$BC")
grep -qF "BACKUP_LOCK = \"$LOCKP\"" "$LP" && echo "PASS backup lock $LOCKP == lab.py BACKUP_LOCK" || bad "backup lock '$LOCKP' != lab.py BACKUP_LOCK"
grep -q 'chmod 0644 "$LOCK"' "$BC" && grep -q 'flock -w' "$BC" && ! grep -qE 'flock +-n' "$BC" && echo "PASS lock 0644 + flock -w (lab off can probe it)" || bad "lock contract (0644, flock -w)"
grep -q "ReadWritePaths=.*-/run/homelab" $D/homelab-backup.service && echo "PASS backup unit may write /run/homelab" || bad "backup unit ReadWritePaths /run/homelab"
grep -qx "SNAP=\$SNAP_PARENT/restic" "$BC" && grep -qx "SNAP_PARENT=$SNAP_DIR" "$BC" && grep -q '"$LAB_ROOT" snapshot-srv)' "$BC" && grep -q '"$LAB_ROOT" snapshot-srv-cleanup' "$BC" \
  && ! grep -q 'btrfs subvolume \(snapshot\|delete\)' "$BK" "$BC" && echo "PASS backup snapshot via lab-root snapshot-srv at $SNAP_DIR/restic" || bad "backup snapshot must go through lab-root ($SNAP_DIR/restic)"
grep -q -- '--keep-daily 3 --prune' "$BK" && grep -qx 'MIN_FREE_GB=20' "$BC" && grep -q -- '--keep-daily 7 --keep-weekly 4 --keep-monthly 3' "$BK" && echo "PASS restic 3-day local cap, <20 GB guard, Drive 7d/4w/3m" || bad "restic retention / free-space guard"
grep -qx 'VERIFY_DIR=/var/tmp/restic-verify .*' "$BC" || grep -q '^VERIFY_DIR=/var/tmp/restic-verify' "$BC" && ! grep -qE 'VERIFY_DIR=/tmp' "$BC" && echo "PASS restore to /var/tmp/restic-verify (not tmpfs)" || bad "restore dir"
for p in backups/pg gatus ntfy open-webui gitea authelia vaultwarden adguardhome; do
  grep -q "^SRV_PATHS=.*\b$p\b" "$BK" || bad "backup paths lack $p"
done && echo "PASS restic backs up pg dumps + app state + adguardhome"
grep -q '^SRV_PATHS=.*\b\(ollama\|k3s\|prometheus\|jellyfin-media\|immich\)\b' "$BK" && bad "backup paths include bulky/re-creatable data" || echo "PASS restic excludes ollama/k3s/prometheus/media/immich"
# restic password: created only if absent, never removed by undo
grep -q 'if \[ -s "$RESTIC_PASS" \]; then ok' "$SU" && echo "PASS restic.pass created only if absent" || bad "restic.pass must never be replaced"
grep -qE 'rm [^#]*restic\.pass' "$UN" && bad "undo removes restic.pass" || echo "PASS undo keeps restic.pass"
# ufw: kubelet rule for the ondemand Prometheus, with its exact inverse
grep -qF 'allow in on cni0 from 10.42.0.0/16 to "$LAB_NODE_IP" port 10250 proto tcp' "$SU" && grep -qF 'ufw delete allow in on cni0 from 10.42.0.0/16 to "$LAB_NODE_IP" port 10250 proto tcp' "$UN" \
  && echo "PASS ufw pods->kubelet 10250 with exact undo" || bad "ufw kubelet rule / undo"
# AdGuard Home: template only (no IP, no credentials), installed only if absent, never removed; listener contract
AT=admin/etc/adguardhome/AdGuardHome.yaml.template
grep -qx 'users: \[\]' "$AT" && echo "PASS AdGuard template has no users (no credentials in git)" || bad "AdGuard template users"
grep -A1 '^  bind_hosts:' "$AT" | grep -qx '    - @TS_IP@' && grep -qx '  address: 127.0.0.1:3000' "$AT" && grep -qx '  port: 53' "$AT" && echo "PASS AdGuard binds @TS_IP@:53, UI 127.0.0.1:3000" || bad "AdGuard listeners"
grep -q '127\.0\.0\.53' <(grep -v '^ *#' "$AT") && bad "AdGuard upstream must never be 127.0.0.53" || echo "PASS AdGuard upstreams avoid 127.0.0.53"
grep -qx '    - https://dns.cloudflare.com/dns-query' "$AT" && grep -qx '    - https://dns.quad9.net/dns-query' "$AT" && grep -qF "'||home.arpa^\$dnsrewrite=NXDOMAIN'" "$AT" && echo "PASS AdGuard DoH upstreams + local home.arpa" || bad "AdGuard upstreams/home.arpa"
grep -qF 'if [ -e "$AGH_YAML" ]; then ok "$AGH_YAML exists (kept)"' "$SU" && echo "PASS AdGuardHome.yaml written only if absent" || bad "AdGuardHome.yaml must never be overwritten"
grep -qE 'rm [^#]*AdGuardHome\.yaml' "$UN" && bad "undo removes AdGuardHome.yaml" || echo "PASS undo keeps AdGuardHome.yaml"
grep -q 'state_add "adguard-enabled"' "$SU" && grep -q "grep -qx 'adguard-enabled'" "$UN" && echo "PASS adguardhome enabled by setup -> disabled by undo (only then)" || bad "adguard-enabled state pairing"
grep -qF '[[ $AH =~ ^\$2[aby]\$[0-9]{2}\$[./A-Za-z0-9]{53}$ ]]' "$SU" && grep -qF '[ "$(stat -c %U "$AGH_ENV")" = "$LAB_USER" ]' "$SU" && echo "PASS AdGuard user env validated (owner, bcrypt shape) and parsed, never sourced" || bad "AdGuard user env validation"
grep -qE '^\s*(\.|source) .*adguard-user' "$SU" && bad "setup sources adguard-user.env" || true
# AdGuard Home ownership: the vendor unit runs as the pacman `adguardhome` user, never root
grep -qE '^\s*User=' "$AGH" && bad "adguardhome drop-in must not set User= (vendor User=adguardhome stays)" || echo "PASS adguardhome drop-in leaves the vendor User= alone"
grep -qx 'ReadWritePaths=/srv/lab/adguardhome' "$AGH" && echo "PASS adguardhome drop-in ReadWritePaths=/srv/lab/adguardhome" || bad "adguardhome ReadWritePaths"
grep -qE 'mkd /srv/lab/adguardhome ' "$SU" && bad "adguardhome dir must be created by agh_own (adguardhome:adguardhome), not mkd root" || echo "PASS adguardhome dir not made root-owned"
grep -qF 'chown -R "$AGH_USER:$AGH_USER" "$AGH_DIR"' "$SU" && grep -qF 'install -d -m 0700 -o "$AGH_USER" -g "$AGH_USER" "$AGH_DIR"' "$SU" \
  && grep -qF 'does not exist (package adguardhome not installed?' "$SU" && echo "PASS agh_own: chown -R + 0700, clear failure when the user is missing" || bad "agh_own"
[ "$(grep -c 'chown "$AGH_USER:$AGH_USER" "$tmp" && chmod 0600 "$tmp" && mv -f "$tmp" "$AGH_YAML"' "$SU")" -eq 2 ] \
  && echo "PASS both AdGuardHome.yaml writes chown adguardhome + 0600 before mv" || bad "AdGuardHome.yaml writes must chown to adguardhome"
[ "$(grep -c '^  agh_own ||' "$SU")" -ge 2 ] && echo "PASS step 20 enforces ownership before and after the writes" || bad "step 20 agh_own calls"
grep -qE "= 'root 600'.*AGH_YAML|AGH_YAML.*= 'root 600'" "$SU" && bad "self-check still expects root 600 for AdGuardHome.yaml" || echo "PASS self-check does not expect root-owned AdGuardHome.yaml"
grep -qF "'adguardhome 700'" "$SU" && grep -qF "'adguardhome 600'" "$SU" && grep -qF 'systemctl show adguardhome -p User --value' "$SU" && echo "PASS self-check: dir adguardhome 700, yaml adguardhome 600, unit User=adguardhome" || bad "AdGuard ownership self-check rows"
grep -qE 'chown[^#]*/srv/lab/adguardhome|chown[^#]*AGH_' "$UN" && bad "undo must not touch adguardhome ownership/data" || echo "PASS undo leaves /srv/lab/adguardhome alone"
# undo: every Phases 2-4 data dir and jellyfin-media kept
grep -qE 'rm -rf[^#]*/srv/lab/jellyfin-media' "$UN" && bad "undo deletes jellyfin-media" || echo "PASS undo keeps jellyfin-media"
exit $rc
