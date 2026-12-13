#!/usr/bin/env bash
# admin-undo.sh - reverse of admin-setup.sh. Idempotent; keeps data unless purge flags.
# Usage: sudo ./admin-undo.sh [--dry-run] [--yes] [--purge-data] [--purge-models]   (--purge = both)
set -uo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=versions.env
. "$HERE/versions.env"
DRY=0; YES=0; PD=0; PM=0
for a in "$@"; do
  case $a in
    --dry-run) DRY=1 ;; --yes) YES=1 ;; --purge-data) PD=1 ;; --purge-models) PM=1 ;;
    --purge) PD=1; PM=1 ;;
    -h|--help) echo "usage: sudo ./admin-undo.sh [--dry-run] [--yes] [--purge-data] [--purge-models]"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done
if [ "$DRY" -eq 0 ] && [ "$(id -u)" -ne 0 ]; then echo "admin-undo.sh: must run as root: sudo ./admin-undo.sh" >&2; exit 1; fi
TS=$(date +%Y%m%d-%H%M%S)
STATE=/var/lib/homelab/setup-state
HOME_U=$(getent passwd "$LAB_USER" 2>/dev/null | cut -d: -f6 || true); HOME_U=${HOME_U:-/home/$LAB_USER}
FAILS=0
N=0; TOTAL=12
step() { N=$1; echo; echo "[$N/$TOTAL] $2"; }
say() { echo "      $*"; }
# r DESC CMD... : run (best effort) unless dry-run
r() { local d=$1; shift; if [ "$DRY" -eq 1 ]; then say "would: $d"; return 0; fi; if "$@" >/dev/null 2>&1; then say "done:  $d"; else say "skip/failed (ok if already gone): $d"; fi; }
hash_of() { sha256sum "$1" 2>/dev/null | cut -d' ' -f1; }

echo "homelab admin-undo  $TS  (dry-run=$DRY purge-data=$PD purge-models=$PM)"
if [ "$DRY" -eq 0 ] && [ "$YES" -eq 0 ]; then
  read -r -p "Remove the homelab root setup? Data kept unless purge flags. [y/N] " ans </dev/tty
  [ "$ans" = y ] || [ "$ans" = Y ] || { echo aborted; exit 1; }
fi

step 1 "tailscale serve"
# only reset a port whose every handler is ours (a foreign handler on the same port is left alone)
serve_block() { # port -> the handler lines of that port's block in `tailscale serve status`
  tailscale serve status 2>/dev/null | awk -v h="https://$TS_HOST" -v p="$1" '
    $0 ~ "^"h"(:[0-9]+)?( |$)" { inb = ($0 ~ ":"p"( |$)") || (p == 443 && $0 !~ h":[0-9]") ; next }
    /^$/ { inb = 0 } inb { print }'
}
# SERVE_MAP covers 443-8453 (8448-8453 are the Phases 2-4 routes). :443/:8447 count as ours when they point at
# the direct target OR at the Caddy edge (admin-setup --edge-auth); both are turned off here. To go back from the
# edge to direct without a full undo: sudo ./admin-setup.sh --no-edge-auth
edge_of() { local e; for e in $EDGE_SERVE_MAP; do [ "${e%%=*}" = "$1" ] && echo "${e#*=}"; done; }
for e in $SERVE_MAP; do
  port=${e%%=*}; tgt=${e#*=}; etgt=$(edge_of "$port")
  if [ "$DRY" -eq 1 ]; then say "would: serve --https=$port off (only if every handler points at http://$tgt${etgt:+ or http://$etgt})"; continue; fi
  foreign=$(serve_block "$port" | grep -oE 'proxy +[^ ]+' | grep -vxF -e "proxy http://$tgt" -e "proxy http://${etgt:-$tgt}" | head -1)
  if [ -n "$foreign" ]; then say "skip: serve :$port has a handler that is not ours ($foreign)"
  else r "serve --https=$port off" tailscale serve --https="$port" off; fi
done

step 2 "linger"
if [ -f "$STATE" ] && grep -q '^linger-prior:no' "$STATE"; then r "disable-linger $LAB_USER" loginctl disable-linger "$LAB_USER"; else say "skip: setup did not enable linger"; fi

step 3 "sudoers"
r "remove 50-homelab" rm -f /etc/sudoers.d/50-homelab
[ "$DRY" -eq 0 ] && { visudo -c >/dev/null && say "visudo -c ok" || { say "FAIL: visudo -c"; FAILS=$((FAILS+1)); }; }

# ---- Phases 2-4 platform (admin-setup steps 14-18). Runs before step 11 removes lab-root (snapshot cleanup uses it).
step 4 "Phases 2-4: adguardhome, backup timers + scripts, backup snapshot, packages"
# setup step 20 (M5): only a unit setup enabled is disabled; AdGuardHome.yaml (config + user) stays in /srv/lab
AGH_OURS=0
if [ -f "$STATE" ] && grep -qx 'adguard-enabled' "$STATE"; then AGH_OURS=1; r "disable --now adguardhome (enabled by setup)" systemctl disable --now adguardhome.service
elif [ "$DRY" -eq 1 ]; then say "would: disable --now adguardhome (only if setup enabled it)"
else say "skip: setup did not enable adguardhome"; fi
r "remove adguardhome drop-in" rm -f /etc/systemd/system/adguardhome.service.d/10-homelab.conf
r "rmdir adguardhome.service.d (if empty)" rmdir /etc/systemd/system/adguardhome.service.d
# setup steps 16 + 19 (M4): timers first, then their services; same list as admin-setup.sh P24_UNITS
P24_UNITS="homelab-backup.timer homelab-restore-verify.timer homelab-backup.service homelab-restore-verify.service"
for u in $P24_UNITS; do
  if [ -f "/etc/systemd/system/$u" ]; then r "disable --now $u" systemctl disable --now "$u"; r "remove $u" rm -f "/etc/systemd/system/$u"
  elif [ "$DRY" -eq 1 ]; then say "would: disable + remove $u (if installed)"; fi
done
r "daemon-reload" systemctl daemon-reload
r "remove backup scripts" rm -f /usr/local/libexec/homelab/homelab-backup /usr/local/libexec/homelab/homelab-restore-verify /usr/local/libexec/homelab/homelab-backup-common
r "remove restic cache /var/cache/restic (cache only)" rm -rf /var/cache/restic
r "remove backup lock /run/homelab/backup.lock" rm -f /run/homelab/backup.lock
say "kept: /root/.config/homelab/restic.pass (the only key to every backup) and /root/.config/rclone (Drive OAuth): delete by hand if wanted"
say "kept: /srv/lab/adguardhome/AdGuardHome.yaml (AdGuard config + UI user) and /srv/lab/backups/restic-local"
# the snapshot is a read-only copy of @srv, not user data; lab-root deletes only $SNAP_DIR/restic, and only if it is a ro subvolume
if [ -x /usr/local/libexec/homelab/lab-root ] || [ "$DRY" -eq 1 ]; then r "lab-root snapshot-srv-cleanup ($SNAP_DIR/restic)" /usr/local/libexec/homelab/lab-root snapshot-srv-cleanup; fi
r "rmdir $SNAP_DIR (if empty)" rmdir "$SNAP_DIR"
if [ -f "$STATE" ]; then
  P24NEW=$(sed -n 's/^pkgs-p24-new://p' "$STATE" | tr '\n' ' ')
  # shellcheck disable=SC2086
  if [ -n "${P24NEW// /}" ]; then r "pacman -Rns $P24NEW (installed by setup)" pacman -Rns --noconfirm $P24NEW; else say "skip: setup installed none of $P24_PKGS"; fi
else say "no setup-state: $P24_PKGS left installed"; fi
say "kept: /srv/lab/{postgres,vaultwarden,authelia,grafana,jellyfin,jellyfin-media,gitea,adguardhome,backups,prometheus,immich} and their data (never purged here)"

step 5 "k3s"
if [ "$DRY" -eq 1 ]; then say "would: move ~/.kube/config aside if it is the k3s one"
elif [ -f "$HOME_U/.kube/config" ] && [ -f /etc/rancher/k3s/k3s.yaml ] && cmp -s /etc/rancher/k3s/k3s.yaml "$HOME_U/.kube/config"; then
  mv "$HOME_U/.kube/config" "$HOME_U/.kube/config.homelab-removed-$TS" && say "moved kube config aside"
fi
r "disable --now k3s" systemctl disable --now k3s
r "k3s-killall" /usr/local/bin/k3s-killall.sh
r "k3s-uninstall" /usr/local/bin/k3s-uninstall.sh
r "remove k3s drop-in" rm -rf /etc/systemd/system/k3s.service.d
r "remove k3s config" rm -f /etc/rancher/k3s/config.yaml

step 6 "ollama"
r "disable ollama units" systemctl disable --now ollama-proxy.socket ollama-proxy.service ollama.service
r "remove proxy units + drop-in" rm -rf /etc/systemd/system/ollama-proxy.socket /etc/systemd/system/ollama-proxy.service /etc/systemd/system/ollama.service.d
if [ -f "$STATE" ]; then
  NEWPKGS=$(sed -n 's/^pkgs-new://p' "$STATE" | tr '\n' ' ')
  # shellcheck disable=SC2086
  NEWPKGS=${NEWPKGS//python/}  # never remove python: lab and the units need it
  [ -n "${NEWPKGS// /}" ] && r "pacman -Rns $NEWPKGS" pacman -Rns --noconfirm $NEWPKGS
else say "no setup-state: packages left installed"; fi

step 7 "ufw rules"
r "delete tailscale rule 443,8443:8453" ufw delete allow in on tailscale0 to any port 443,8443:8453 proto tcp
r "delete tailscale rule (Phase 1 range)" ufw delete allow in on tailscale0 to any port 443,8443:8447 proto tcp
r "delete tailscale rule (old, with :80)" ufw delete allow in on tailscale0 to any port 80,443,8443:8447 proto tcp
r "delete pods rule" ufw delete allow in on cni0 from 10.42.0.0/16 to "$LAB_NODE_IP" port 6443,11434 proto tcp
r "delete route rule" ufw route delete allow in on cni0 from 10.42.0.0/16
r "delete pods to kubelet rule" ufw delete allow in on cni0 from 10.42.0.0/16 to "$LAB_NODE_IP" port 10250 proto tcp
r "delete dns tailnet rule (udp+tcp)" ufw delete allow in on tailscale0 to "$TS_IP" port 53
r "delete dns pods rule (udp+tcp)" ufw delete allow in on cni0 from 10.42.0.0/16 to "$TS_IP" port 53

step 8 "NetworkManager"
r "delete lab0" nmcli connection delete lab0
r "remove NM conf" rm -f /etc/NetworkManager/conf.d/90-homelab-k3s.conf
r "reload NM" nmcli general reload conf

step 9 "sysctl and modules"
r "remove sysctl/modules files" rm -f /etc/sysctl.d/90-homelab-k3s.conf /etc/modules-load.d/homelab-k3s.conf
r "ip_forward=0" sysctl -w net.ipv4.ip_forward=0 net.bridge.bridge-nf-call-iptables=0
r "modprobe -r br_netfilter" modprobe -r br_netfilter

step 10 "homelab.slice and lab-limits"
r "disable lab-fw (LAN isolation)" systemctl disable --now lab-fw.service
r "delete nft table lab_fw" nft delete table inet lab_fw
r "disable lab-limits" systemctl disable --now lab-limits.service
r "remove units" rm -rf /etc/systemd/system/lab-limits.service /etc/systemd/system/lab-fw.service /etc/systemd/system/homelab.slice /run/systemd/system.control/homelab.slice.d
r "daemon-reload" systemctl daemon-reload

step 11 "helper, conf, data"
r "remove libexec" rm -rf /usr/local/libexec/homelab
r "remove lab-fw.nft, ollama.env, limits.conf.prev" rm -f /etc/homelab/lab-fw.nft /etc/homelab/ollama.env /etc/homelab/limits.conf.prev
[ -f /etc/homelab/limits.conf ] && r "rename limits.conf" mv /etc/homelab/limits.conf "/etc/homelab/limits.conf.removed-$TS"
[ "$PD" -eq 1 ] && r "remove admin-setup logs" sh -c 'rm -f /var/log/homelab-admin-setup-*.log'
[ "$PD" -eq 1 ] && r "purge /srv/lab data dirs" rm -rf /srv/lab/k3s /srv/lab/gatus /srv/lab/ntfy /srv/lab/beszel /srv/lab/open-webui
[ "$PM" -eq 1 ] && r "purge /srv/lab/ollama" rm -rf /srv/lab/ollama
[ "$PD" -eq 0 ] && say "data kept under /srv/lab (use --purge-data)"
# k3s state moved aside by admin-setup --reset-k3s (or its never-worked auto reset): never deleted by this script
for d in /srv/lab/k3s-old-*; do [ -d "$d" ] && say "kept (not touched, even by --purge-data; delete by hand if unneeded): $d"; done
[ "$PM" -eq 0 ] && say "models kept under /srv/lab/ollama (use --purge-models)"
r "remove setup-state" rm -f "$STATE"

step 12 "Final check"
if [ "$DRY" -eq 1 ]; then say "dry-run: skipped"; exit 0; fi
chk() { if eval "$2"; then echo "PASS  $1"; else echo "FAIL  $1"; FAILS=$((FAILS+1)); fi; }
chk "k3s not active" '! systemctl is-active --quiet k3s'
chk "ollama not active" '! systemctl is-active --quiet ollama'
chk "nothing on 6443/11434" '! ss -ltnH "( sport = :6443 or sport = :11434 )" | grep -q .'
chk "homelab.slice gone" '[ ! -f /etc/systemd/system/homelab.slice ]'
chk "lab_fw nft table gone" '! nft list table inet lab_fw'
chk "no homelab ufw rules" '! ufw status verbose | grep -q "homelab:"'
chk "no ufw rule for $TS_IP port 53" '! ufw status verbose | grep -qF "$TS_IP 53"'
chk "adguardhome drop-in gone" '[ ! -e /etc/systemd/system/adguardhome.service.d/10-homelab.conf ]'
chk "backup snapshot gone" '[ ! -e "$SNAP_DIR/restic" ]'
chk "backup timers gone" '! systemctl is-enabled --quiet homelab-backup.timer && ! systemctl is-enabled --quiet homelab-restore-verify.timer && [ ! -e /etc/systemd/system/homelab-backup.timer ] && [ ! -e /etc/systemd/system/homelab-restore-verify.timer ]'
chk "backup scripts gone" '[ ! -e /usr/local/libexec/homelab/homelab-backup ] && [ ! -e /usr/local/libexec/homelab/homelab-restore-verify ]'
chk "adguardhome off (if setup enabled it)" "[ $AGH_OURS -eq 0 ] || ! systemctl is-active --quiet adguardhome"
chk "no serve route on 8448-8453" '! tailscale serve status 2>/dev/null | grep -qE ":84(4[89]|5[0-3])( |$)"'
chk "ip_forward=0" '[ "$(cat /proc/sys/net/ipv4/ip_forward)" = 0 ]'
for f in /etc/sysctl.d/99-hardening.conf /etc/ufw/before.rules; do
  H=$(ls /var/lib/homelab/setup-state.hashes.* 2>/dev/null | tail -1)
  if [ -n "$H" ] && grep -q "^hash $f " "$H"; then chk "untouched $f" "[ \"\$(hash_of $f)\" = \"\$(grep '^hash $f ' $H | cut -d' ' -f3)\" ]"; fi
done
rm -f /var/lib/homelab/setup-state.hashes.*; rmdir /var/lib/homelab /etc/homelab 2>/dev/null
[ "$FAILS" -eq 0 ] && { echo "RESULT: undo complete"; exit 0; } || { echo "RESULT: $FAILS FAIL"; exit 1; }
