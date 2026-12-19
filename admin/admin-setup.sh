#!/usr/bin/env bash
# admin-setup.sh - the ONE root script for homelab (Phase 1 steps 1-13, Phases 2-4 platform steps 14-18, M4 backup
# timers step 19, M5 AdGuard Home step 20). Idempotent; re-run after `lab bootstrap` to give AdGuard its user.
# Usage: sudo ./admin-setup.sh [--dry-run] [--yes] [--reset-k3s] [--edge-auth|--no-edge-auth] [--profile full-host|compact]
set -uo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=versions.env
. "$HERE/versions.env"

DRY=0; YES=0; RESET=0; EDGE=; PROFILE=${HOMELAB_PROFILE:-}
while [ $# -gt 0 ]; do
  a=$1; shift
  case $a in
    --dry-run) DRY=1 ;;
    --yes) YES=1 ;;
    --reset-k3s) RESET=1 ;;
    --edge-auth) EDGE=1 ;;
    --no-edge-auth) EDGE=0 ;;
    --profile) [ $# -gt 0 ] || { echo "--profile needs a name: full-host or compact" >&2; exit 2; }; PROFILE=$1; shift ;;
    --profile=*) PROFILE=${a#--profile=} ;;
    -h|--help)
      echo "usage: sudo ./admin-setup.sh [--dry-run] [--yes] [--reset-k3s] [--edge-auth|--no-edge-auth] [--profile full-host|compact]"
      echo "  --profile NAME  hardware profile (also HOMELAB_PROFILE=NAME): installs admin/etc/homelab/profiles/NAME.conf as"
      echo "                  /etc/homelab/limits.conf (only if absent) and renders the k3s system-reserved value for it."
      echo "                  full-host (default): homelab.slice is uncapped, the lab may use the whole machine."
      echo "                  compact: a shared 16 GiB desktop (3584M/4G paused, 5G/6G active, 200% CPU, system-reserved 11Gi)."
      echo "                  The choice is remembered in /var/lib/homelab/setup-state; a run without it keeps it."
      echo "  --reset-k3s    stop k3s and MOVE /srv/lab/k3s/{server,agent} to /srv/lab/k3s-old-<timestamp>/ (nothing deleted),"
      echo "                  then start a fresh cluster. Done automatically only while k3s has never worked on this machine."
      echo "  --edge-auth     point tailscale serve :443/:8447 at the Caddy edge proxy (EDGE_SERVE_MAP). Only after the M3 spike passed."
      echo "  --no-edge-auth  point :443/:8447 straight at Glance/Headlamp again (the default; also the M3 rollback)."
      echo "                  The choice is remembered in /var/lib/homelab/setup-state; a run without either flag keeps it."
      exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done
# hardware profile: --profile > HOMELAB_PROFILE > the one recorded by an earlier run > full-host (resolved below, once STATE is known)
PROFILE_ARG=$PROFILE
case $PROFILE_ARG in ''|full-host|compact) ;; *) echo "unknown profile '$PROFILE_ARG' (want full-host or compact)" >&2; exit 2 ;; esac

TS=$(date +%Y%m%d-%H%M%S)
STATE_DIR=/var/lib/homelab
STATE=$STATE_DIR/setup-state
LOG=/var/log/homelab-admin-setup-$TS.log
HOME_U=$(getent passwd "$LAB_USER" 2>/dev/null | cut -d: -f6 || true)
HOME_U=${HOME_U:-/home/$LAB_USER}
TOTAL=21
N=0
FAILS=0
if [ -z "$PROFILE_ARG" ]; then
  PROFILE=$(sed -n 's/^profile://p' "$STATE" 2>/dev/null | tail -1); PROFILE=${PROFILE:-full-host}
  case $PROFILE in full-host|compact) ;; *) PROFILE=full-host ;; esac
else PROFILE=$PROFILE_ARG; fi
case $PROFILE in compact) SYSTEM_RESERVED=$K3S_SYSTEM_RESERVED_COMPACT ;; *) SYSTEM_RESERVED=$K3S_SYSTEM_RESERVED_FULL_HOST ;; esac
declare -a CHECKS=()
ANY_CHANGED=0   # set by install_file; used to decide whether k3s/ollama need a restart

if [ "$DRY" -eq 0 ]; then
  if [ "$(id -u)" -ne 0 ]; then echo "admin-setup.sh: must run as root: sudo ./admin-setup.sh" >&2; exit 1; fi
  exec > >(tee -a "$LOG") 2>&1
fi

step() { N=$1; echo; echo "[$N/$TOTAL] $2"; }
say() { echo "      $*"; }
ok() { say "ok:      $*"; }
changed() { say "changed: $*"; }
skip() { say "skip:    $*"; }
warn() { say "WARN:    $*"; }
fail() { say "FAIL:    $*"; FAILS=$((FAILS+1)); }
die() { echo "FATAL: $*" >&2; exit 1; }
# act DESC CMD... : run unless dry-run
check() { # name expected actual status
  CHECKS+=("$(printf '%-34s %-26s %-26s %s' "$1" "$2" "$3" "$4")")
  [ "$4" = FAIL ] && FAILS=$((FAILS+1))
  return 0
}
state_add() { [ "$DRY" -eq 1 ] && return 0; mkdir -p "$STATE_DIR"; echo "$1" >>"$STATE"; }
# install_file SRC DST MODE : idempotent file install; returns 0 always
install_file() {
  local src=$1 dst=$2 mode=$3
  if [ "$DRY" -eq 1 ]; then say "would:    install $dst ($mode)"; return 0; fi
  if [ -f "$dst" ] && cmp -s "$src" "$dst" && [ "$(stat -c %a "$dst")" = "${mode#0}" ]; then ok "$dst"; return 0; fi
  install -D -m "$mode" -o root -g root "$src" "$dst" && { changed "$dst"; ANY_CHANGED=1; } || fail "$dst"
}
hash_of() { sha256sum "$1" 2>/dev/null | cut -d' ' -f1; }

PROTECT="/etc/sysctl.d/99-hardening.conf /etc/ufw/before.rules"

echo "homelab admin-setup  $TS  (dry-run=$DRY, profile=$PROFILE)"
[ "$DRY" -eq 0 ] && echo "log: $LOG"

# ---------------------------------------------------------------- 1 preflight
step 1 "Preflight"
if [ "$DRY" -eq 1 ]; then
  say "would: check root, SUDO_USER=$LAB_USER, CachyOS, cgroup2, nvidia-smi, repo files, lab installed, pacman -Si, ports"
else
  [ "${SUDO_USER:-}" = "$LAB_USER" ] || die "run via: sudo ./admin-setup.sh as user $LAB_USER (SUDO_USER='${SUDO_USER:-}')"
  grep -qiE 'cachyos' /etc/os-release || die "not CachyOS"
  [ "$(stat -fc %T /sys/fs/cgroup)" = cgroup2fs ] || die "cgroup v2 not mounted"
  nvidia-smi -L >/dev/null 2>&1 || die "nvidia-smi failed (driver not loaded?)"
  for f in admin/libexec/lab-root admin/etc/sudoers.d/50-homelab admin/etc/rancher/k3s/config.yaml k8s/kustomization.yaml; do
    [ -e "$HERE/../$f" ] || [ "$f" = k8s/kustomization.yaml ] || die "missing repo file $f"
  done
  command -v nft >/dev/null || die "nft not found (nftables): needed for the LAN isolation table"
  [ -x "$HOME_U/.local/bin/lab" ] || die "lab not installed: run bin/install-userland.sh as $LAB_USER first"
  for p in 6443 11434; do
    if ss -ltnH "sport = :$p" | grep -q .; then
      ss -ltnpH "sport = :$p" | grep -qE 'k3s|ollama|systemd' || die "port $p in use by something else"
    fi
  done
  grep -sE '^[^#]*net/ipv4/ip_forward=0' /etc/ufw/sysctl.conf && die "/etc/ufw/sysctl.conf sets ip_forward=0; ask the operator"
  pkgs="ollama"; [ "$OLLAMA_BACKEND" = cuda ] && pkgs="ollama ollama-cuda"; [ "$OLLAMA_BACKEND" = vulkan ] && pkgs="ollama ollama-vulkan"
  if [ "$OLLAMA_BACKEND" != upstream ]; then
    # shellcheck disable=SC2086
    pacman -Si $pkgs >/dev/null 2>&1 || die "pacman -Si cannot find $pkgs: run 'sudo pacman -Syu' first"
  fi
  # shellcheck disable=SC2086
  pacman -Si $P24_PKGS >/dev/null 2>&1 || die "pacman -Si cannot find $P24_PKGS: run 'sudo pacman -Syu' first"
  mkdir -p "$STATE_DIR"
  for f in $PROTECT; do [ -e "$f" ] && echo "hash $f $(hash_of "$f")" >>"$STATE.hashes.$TS"; done
  ok "preflight passed; protected-file hashes recorded in $STATE.hashes.$TS"
  if [ "$YES" -eq 0 ]; then
    read -r -p "Continue with the $TOTAL steps? [y/N] " ans </dev/tty
    [ "$ans" = y ] || [ "$ans" = Y ] || die "aborted by user"
  fi
fi

# ---------------------------------------------------------------- 2 packages
step 2 "Packages (pacman -S --needed, never -Sy)"
case $OLLAMA_BACKEND in
  cuda) PKGS="ollama ollama-cuda" ;;
  vulkan) PKGS="ollama ollama-vulkan" ;;
  upstream) PKGS="" ;;
  *) PKGS="ollama ollama-vulkan" ;;
esac
command -v python3 >/dev/null 2>&1 || PKGS="$PKGS python"
if [ "$DRY" -eq 1 ]; then
  say "would:    pacman -S --needed --noconfirm $PKGS"
else
  NEW=""
  for p in $PKGS; do pacman -Q "$p" >/dev/null 2>&1 || NEW="$NEW $p"; done
  if [ -n "$NEW" ]; then
    # shellcheck disable=SC2086
    if pacman -S --needed --noconfirm $PKGS; then changed "installed:$NEW"; state_add "pkgs-new:${NEW// python/}"; else fail "pacman"; fi
  else ok "packages present"; fi
  # shellcheck disable=SC2086
  [ -n "$PKGS" ] && say "$(pacman -Q $PKGS 2>&1 | tr '\n' ' ')"
fi

# ---------------------------------------------------------------- 3 directories
step 3 "Directories under /srv/lab"
mkd() { # path owner mode
  if [ "$DRY" -eq 1 ]; then say "would:    dir $1 $2 $3"; return; fi
  local want_u=${2%%:*} want_g=${2##*:}
  [[ $want_u =~ ^[0-9]+$ ]] || want_u=$(id -u "$want_u" 2>/dev/null || echo "$want_u")
  [[ $want_g =~ ^[0-9]+$ ]] || want_g=$(id -g "$want_g" 2>/dev/null || getent group "$want_g" | cut -d: -f3)
  if [ -d "$1" ] && [ "$(stat -c %u:%g:%a "$1")" = "$want_u:$want_g:${3#0}" ]; then ok "$1"; return; fi
  install -d -m "$3" -o "${2%%:*}" -g "${2##*:}" "$1" && changed "$1" || fail "$1"
}
mkd /srv/lab root:root 0755
mkd /srv/lab/k3s root:root 0700
mkd /srv/lab/ollama ollama:ollama 0750
mkd /srv/lab/ollama/models ollama:ollama 0750
mkd /srv/lab/gatus 1000:1000 0750
mkd /srv/lab/ntfy 1000:1000 0750
mkd /srv/lab/beszel 1000:1000 0750
mkd /srv/lab/filebrowser root:root 0755
mkd /srv/lab/filebrowser/database 1000:1000 0750   # File Browser DB (uid 1000)
mkd /srv/lab/filebrowser/srv 1000:1000 0750        # file root; the owner bind-mounts chosen folders below it
mkd /srv/lab/open-webui root:root 0700
mkd /srv/lab/ollama-ctl root:65534 0750        # socket dir of the optional ollama-ctl bridge (k8s/apps/homelab-control/host)
K3S_DATA=/srv/lab/k3s
# server/db holds kine's sqlite: no copy-on-write on btrfs (only settable while the dir is empty)
k3s_db_dir() {
  mkdir -p "$K3S_DATA/server/db"; chmod 0700 "$K3S_DATA/server" "$K3S_DATA/server/db"
  if [ -z "$(ls -A "$K3S_DATA/server/db")" ]; then chattr +C "$K3S_DATA/server/db" 2>/dev/null && ok "chattr +C db" || warn "chattr +C failed (not btrfs?)"; else skip "db not empty"; fi
}
if [ "$DRY" -eq 1 ]; then say "would:    chattr +C $K3S_DATA/server/db (if empty/new)"
else k3s_db_dir; fi

# ---------------------------------------------------------------- 4 limits + helper
step 4 "limits.conf and lab-root helper"
say "profile: $PROFILE (k3s system-reserved $SYSTEM_RESERVED)"
if [ "$DRY" -eq 1 ]; then say "would:    install admin/etc/homelab/profiles/$PROFILE.conf as /etc/homelab/limits.conf if absent, lab-root, validate"
else
  install -d -m 0755 /etc/homelab
  [ "$(sed -n 's/^profile://p' "$STATE" 2>/dev/null | tail -1)" = "$PROFILE" ] || state_add "profile:$PROFILE"
  if [ -f /etc/homelab/limits.conf ]; then skip "limits.conf exists (kept; the profile only applies to a new file, edit it with: lab limits set KEY VALUE --persist)"
  else install -m 0644 "$HERE/etc/homelab/profiles/$PROFILE.conf" /etc/homelab/limits.conf && changed "limits.conf ($PROFILE)"; fi
  install -d -m 0755 -o root -g root /usr/local/libexec/homelab
  install_file "$HERE/libexec/lab-root" /usr/local/libexec/homelab/lab-root 0755
  /usr/local/libexec/homelab/lab-root validate && ok "limits.conf valid" || fail "limits.conf invalid"
fi

# ---------------------------------------------------------------- 5 units
step 5 "systemd units and drop-ins"
SD=/etc/systemd/system
ANY_CHANGED=0
for f in homelab.slice lab-limits.service lab-fw.service ollama-proxy.socket ollama-proxy.service k3s.service.d/10-homelab.conf ollama.service.d/10-homelab.conf; do
  install_file "$HERE/etc/systemd/system/$f" "$SD/$f" 0644
done
install_file "$HERE/etc/homelab/lab-fw.nft" /etc/homelab/lab-fw.nft 0644
UNITS_CHANGED=$ANY_CHANGED
if [ "$DRY" -eq 1 ]; then say "would:    daemon-reload; enable --now lab-limits.service lab-fw.service (nft table inet lab_fw: early DROP to 10.42/16, 10.43/16, $LAB_NODE_IP unless from lo/cni0/flannel.1)"
else
  systemctl daemon-reload
  systemctl enable --now lab-limits.service && ok "lab-limits.service active" || fail "lab-limits.service"
  nft -c -f /etc/homelab/lab-fw.nft && systemctl enable lab-fw.service && systemctl restart lab-fw.service && ok "lab-fw.service active (nft table inet lab_fw)" || fail "lab-fw.service"
fi

# ---------------------------------------------------------------- 6 kernel
step 6 "Kernel modules and sysctl"
install_file "$HERE/etc/modules-load.d/homelab-k3s.conf" /etc/modules-load.d/homelab-k3s.conf 0644
install_file "$HERE/etc/sysctl.d/90-homelab-k3s.conf" /etc/sysctl.d/90-homelab-k3s.conf 0644
if [ "$DRY" -eq 1 ]; then say "would:    modprobe overlay br_netfilter; sysctl --system"
else modprobe overlay && modprobe br_netfilter && sysctl --system >/dev/null && ok "modules loaded, sysctl applied" || fail "modprobe/sysctl"; fi

# ---------------------------------------------------------------- 7 NM + lab0
step 7 "NetworkManager unmanaged devices and lab0"
install_file "$HERE/etc/NetworkManager/conf.d/90-homelab-k3s.conf" /etc/NetworkManager/conf.d/90-homelab-k3s.conf 0644
if [ "$DRY" -eq 1 ]; then say "would:    nmcli dummy connection lab0 = $LAB_NODE_IP/32; nmcli general reload conf"
else
  nmcli general reload conf
  if nmcli -g NAME connection show | grep -qx lab0; then skip "connection lab0 exists"
  else
    nmcli connection add type dummy ifname lab0 con-name lab0 ipv4.method manual ipv4.addresses "$LAB_NODE_IP/32" ipv6.method disabled connection.autoconnect yes >/dev/null && changed "lab0 created" || fail "nmcli add lab0"
  fi
  # host -> ClusterIP traffic (tailscale serve, NTFY_URL) is routed before kube-proxy's DNAT: keep it off the default route
  if [ "$(nmcli -g ipv4.routes connection show lab0 2>/dev/null)" = "10.43.0.0/16" ]; then ok "lab0 route 10.43.0.0/16"
  else nmcli connection modify lab0 ipv4.routes 10.43.0.0/16 && changed "lab0 route 10.43.0.0/16" && nmcli connection up lab0 >/dev/null || fail "nmcli lab0 route"; fi
  ip -4 -br addr show lab0 2>/dev/null | grep -q "$LAB_NODE_IP/32" || nmcli connection up lab0 >/dev/null || fail "nmcli up lab0"
fi

# ---------------------------------------------------------------- 8 ufw
step 8 "ufw rules (added only)"
ufw_add() { # key then args
  local key=$1; shift
  if [ "$DRY" -eq 1 ]; then say "would:    ufw $*"; return; fi
  if ufw status verbose | grep -qF "$key"; then ok "rule present: $key"; else ufw "$@" >/dev/null && { changed "ufw $*"; state_add "ufw:$key"; } || fail "ufw $*"; fi
}
# port 80 is not opened (nothing serves it; tailscale serve terminates in tailscaled): a deliberate departure from AC2's "80/443"
# Phases 2-4: the serve range is 443,8443:8453 (no 8454). The key is the port spec, so the Phase 1 rule (same comment,
# 443,8443:8447) does not count as present; it is deleted only after the wider rule is in.
ufw_add "443,8443:8453/tcp on tailscale0" allow in on tailscale0 to any port 443,8443:8453 proto tcp comment 'homelab: tailscale serve'
if [ "$DRY" -eq 1 ]; then say "would:    ufw delete allow in on tailscale0 to any port 443,8443:8447 proto tcp (Phase 1 rule, if present)"
elif ufw status verbose | grep -qF "443,8443:8447/tcp on tailscale0"; then
  ufw delete allow in on tailscale0 to any port 443,8443:8447 proto tcp >/dev/null && { changed "replaced Phase 1 rule 443,8443:8447"; state_add "ufw-replaced:443,8443:8447"; } || fail "ufw delete 443,8443:8447"
fi
ufw_add "homelab: pods to apiserver" allow in on cni0 from 10.42.0.0/16 to "$LAB_NODE_IP" port 6443,11434 proto tcp comment 'homelab: pods to apiserver and ollama-proxy'
ufw_add "homelab: pod egress" route allow in on cni0 from 10.42.0.0/16 comment 'homelab: pod egress and pod-to-pod'
# M5 ondemand Prometheus scrapes the kubelet (/metrics, /metrics/cadvisor; RBAC nodes/metrics only) on the node IP
ufw_add "homelab: pods to kubelet" allow in on cni0 from 10.42.0.0/16 to "$LAB_NODE_IP" port 10250 proto tcp comment 'homelab: pods to kubelet (prometheus)'
# AdGuard Home DNS on the tailnet address only. No proto: DNS needs udp AND tcp. The cni0 rule lets the Gatus pod probe it.
ufw_add "homelab: dns tailnet" allow in on tailscale0 to "$TS_IP" port 53 comment 'homelab: dns tailnet (adguard)'
ufw_add "homelab: dns pods" allow in on cni0 from 10.42.0.0/16 to "$TS_IP" port 53 comment 'homelab: dns pods (gatus probe)'

# ---------------------------------------------------------------- 9 ollama
step 9 "Ollama service (backend=$OLLAMA_BACKEND)"
if [ "$DRY" -eq 1 ]; then say "would:    enable --now ollama.service ollama-proxy.socket; check API and GPU line"
else
  [ "$OLLAMA_BACKEND" = upstream ] && warn "upstream backend not automated in this script"
  [ "$OLLAMA_BACKEND" = cuda ] && warn "cuda backend: ollama-cuda 0.40.x has no sm_61 kernels (Pascal GPUs); expect CPU fallback"
  systemctl enable --now ollama.service ollama-proxy.socket || fail "enable ollama"
  [ "$UNITS_CHANGED" -eq 1 ] && systemctl try-restart ollama.service && say "ollama.service restarted if it was running (drop-ins changed)"
  up=0; for _ in $(seq 20); do curl -sf http://127.0.0.1:11434/api/version >/dev/null && { up=1; break; }; sleep 1; done
  [ $up -eq 1 ] && ok "ollama API up on 127.0.0.1" || fail "ollama API not up"
  sleep 3  # the GPU discovery lines are logged just after the API comes up
  J=$(journalctl -u ollama -b --no-pager 2>/dev/null | tail -n 200)
  if [ "$OLLAMA_BACKEND" = vulkan ]; then
    if grep -qiE 'library=Vulkan' <<<"$J" && grep -qiE 'NVIDIA' <<<"$J"; then ok "Vulkan backend sees the NVIDIA GPU"
    else warn "no 'library=Vulkan' + NVIDIA line in the ollama journal; GPU may fall back to CPU (check vulkaninfo --summary, nvidia_icd.json, OLLAMA_VULKAN=1); 'lab bootstrap' re-checks with a real generate"; fi
  elif grep -qiE 'compute.*6\.1|library=cuda' <<<"$J"; then ok "GPU line found (CUDA)"
  else warn "no CUDA GPU line in journal; GPU may fall back to CPU"; fi
fi

# ---------------------------------------------------------------- 10 k3s
step 10 "k3s $K3S_VERSION"
# one cgroup rung is automated: cgroup-root=/homelab (rung 2). The systemd driver turns it into homelab.slice and
# nests homelab-kubepods.slice. "/homelab.slice" (old rung 3) is invalid (kubelet reads homelab.slice.slice); a
# config.yaml that still has it differs from the repo file and is replaced here.
ANY_CHANGED=0
# config.yaml carries @SYSTEM_RESERVED@ (profile $PROFILE: $SYSTEM_RESERVED); render it, then install the result
K3S_CFG_RENDERED=$(mktemp)
sed "s/@SYSTEM_RESERVED@/$SYSTEM_RESERVED/" "$HERE/etc/rancher/k3s/config.yaml" >"$K3S_CFG_RENDERED"
install_file "$K3S_CFG_RENDERED" /etc/rancher/k3s/config.yaml 0600
rm -f "$K3S_CFG_RENDERED"
K3S_CFG_CHANGED=$((ANY_CHANGED | UNITS_CHANGED))
KC="k3s kubectl --kubeconfig /etc/rancher/k3s/k3s.yaml --request-timeout=10s"
K3S_OK_MARK=$K3S_DATA/.homelab-healthy
RESET_DONE=0
# k3s worked here once: a rung was recorded (a stale "cgroup-rung:3" counts as 2), or the marker survived an undo that kept the data
k3s_ever_worked() { grep -qE '^cgroup-rung:[23]$' "$STATE" 2>/dev/null || [ -e "$K3S_OK_MARK" ]; }
# anything under server/ or agent/ besides the empty db dir step 3 creates
k3s_has_state() { [ -n "$(find "$K3S_DATA/server" "$K3S_DATA/agent" -mindepth 1 ! -path "$K3S_DATA/server/db" -print -quit 2>/dev/null)$(ls -A "$K3S_DATA/server/db" 2>/dev/null)" ]; }
crd_established() { $KC get crd addons.k3s.cattle.io -o jsonpath='{.status.conditions[?(@.type=="Established")].status}' 2>/dev/null; }
ks_pods() { $KC -n kube-system get pods --no-headers 2>/dev/null | grep -c .; }
k3s_healthy_now() { systemctl is-active --quiet k3s && [ "$(crd_established)" = True ] && [ "$(ks_pods)" -gt 0 ]; }
# move (never delete) server/ and agent/ to /srv/lab/k3s-old-$TS/: same filesystem, instant, recoverable
k3s_reset() { # reason
  local d what="" dst=/srv/lab/k3s-old-$TS
  if ! k3s_has_state; then skip "k3s reset ($1): nothing under $K3S_DATA to move"; return 0; fi
  for d in server agent; do [ -e "$K3S_DATA/$d" ] && what="$what $d"; done
  if [ "$DRY" -eq 1 ]; then say "would:    reset k3s ($1): stop k3s, k3s-killall.sh, move$what from $K3S_DATA to $dst/"; return 0; fi
  warn "resetting k3s state ($1)"
  systemctl stop k3s 2>/dev/null
  # containers outlive "systemctl stop k3s" (KillMode=process); killall stops them and unmounts their rootfs
  [ -x /usr/local/bin/k3s-killall.sh ] && /usr/local/bin/k3s-killall.sh >/dev/null 2>&1
  if grep -qF " $K3S_DATA/" /proc/self/mountinfo; then fail "k3s reset: still mounted under $K3S_DATA (findmnt -R $K3S_DATA); nothing moved"; return 1; fi
  install -d -m 0700 -o root -g root "$dst" || { fail "k3s reset: mkdir $dst"; return 1; }
  for d in $what; do
    if mv "$K3S_DATA/$d" "$dst/$d"; then changed "moved $K3S_DATA/$d -> $dst/$d"; else fail "k3s reset: mv $K3S_DATA/$d"; return 1; fi
  done
  state_add "k3s-reset:$TS:$1:$dst"
  RESET_DONE=1
  k3s_db_dir
  say "old k3s state kept in $dst (nothing deleted; remove it by hand once k3s works)"
}
if [ "$DRY" -eq 1 ]; then
  say "would:    fetch install.sh@$K3S_VERSION, check sha256, install with SKIP_ENABLE/SKIP_START, verify binary sha256"
  if [ "$RESET" -eq 1 ]; then k3s_reset "--reset-k3s"
  else say "would:    move k3s state aside only if it never worked (no cgroup-rung:2 in $STATE, no $K3S_OK_MARK, not healthy now)"; fi
  say "would:    assert Slice=homelab.slice; enable --now k3s; wait <=240s for k3s up >=70s + node Ready + addons CRD Established + kube-system pods"
  say "would:    check homelab.slice/homelab-kubepods.slice, no top-level kubepods.slice, CoreDNS pid cgroup (rung 2); else diagnostics, stop+disable k3s"
else
  if [ -x /usr/local/bin/k3s ] && [ "$(hash_of /usr/local/bin/k3s)" = "$K3S_BIN_SHA256" ]; then skip "k3s binary already pinned"
  else
    T=$(mktemp -d /tmp/k3s-install.XXXXXX)
    curl -fsSL -o "$T/install.sh" "https://raw.githubusercontent.com/k3s-io/k3s/$K3S_VERSION/install.sh" || die "download install.sh"
    [ "$(hash_of "$T/install.sh")" = "$K3S_INSTALL_SH_SHA256" ] || die "install.sh sha256 mismatch"
    INSTALL_K3S_VERSION=$K3S_VERSION INSTALL_K3S_SKIP_ENABLE=true INSTALL_K3S_SKIP_START=true INSTALL_K3S_EXEC=server sh "$T/install.sh" || die "k3s install"
    rm -rf "$T"
    [ "$(hash_of /usr/local/bin/k3s)" = "$K3S_BIN_SHA256" ] || die "k3s binary sha256 mismatch"
    changed "k3s installed"; state_add "k3s-installed:$K3S_VERSION"
  fi
  systemctl daemon-reload
  [ "$(systemctl show k3s -p Slice --value)" = homelab.slice ] || die "k3s Slice is not homelab.slice"
  # a data-dir that never worked holds no user data: a half-initialised cluster (e.g. killed mid CRD registration)
  # is moved aside automatically. Once k3s has worked, only --reset-k3s does it.
  if [ "$RESET" -eq 1 ]; then k3s_reset "--reset-k3s"
  elif k3s_ever_worked; then ok "k3s worked before: state kept (--reset-k3s to move it aside)"
  elif k3s_has_state && ! k3s_healthy_now; then k3s_reset "auto: k3s never worked on this data-dir"
  fi
  # journal since this start only: a cursor, not a timestamp, so the "context canceled" fatal of our own stop is excluded
  mark_journal() { JCUR=$(journalctl -u k3s -n 1 --show-cursor --no-pager -o cat 2>/dev/null | sed -n 's/^-- cursor: //p'); T0=$(date +%s); }
  k3s_log() { if [ -n "$JCUR" ]; then journalctl -u k3s --after-cursor="$JCUR" --no-pager -o cat 2>/dev/null; else journalctl -u k3s --since "@$T0" --no-pager -o cat 2>/dev/null; fi; }
  k3s_err() { k3s_log | grep -oE 'failed to run Kubelet.*|level=fatal msg=.*' | head -1 | cut -c1-240; }
  k3s_pid() { systemctl show k3s -p MainPID --value 2>/dev/null; }
  # (re)start k3s cleanly: stop first so a crash loop on the old config is not blamed on the new one.
  # --no-block: k3s is Type=notify and a kubelet that never comes up must not hang the script; wait_healthy decides
  k3s_start() { systemctl stop k3s 2>/dev/null; systemctl reset-failed k3s 2>/dev/null; mark_journal; systemctl start --no-block k3s; }
  # "active" and "node Ready" are not enough: k3s reports ready, then exits 60s later if the addons CRD never gets
  # Established (and a stale node object can still say Ready). Pass only when one k3s process has been up >=70s
  # with no fatal line, the node is Ready, the addons CRD is Established and kube-system pods exist.
  # Fails at the first fatal journal line, exit or restart. <=240s, progress every 20s.
  wait_healthy() {
    local i p pid0="" up node crd pods
    WHY=
    for i in $(seq 120); do
      WHY=$(k3s_err); [ -n "$WHY" ] && return 1
      p=$(k3s_pid)
      if [ "${p:-0}" != 0 ]; then
        [ -z "$pid0" ] && pid0=$p
        [ "$p" != "$pid0" ] && { WHY="k3s restarted (MainPID $pid0 -> $p)"; return 1; }
      elif [ -n "$pid0" ] || systemctl is-failed --quiet k3s; then WHY="k3s exited ($(systemctl is-active k3s))"; return 1; fi
      up=$(ps -o etimes= -p "${p:-0}" 2>/dev/null | tr -d ' ')
      node=$($KC get node --no-headers 2>/dev/null | awk '{print $2}' | head -1)
      crd=$(crd_established); pods=$(ks_pods)
      systemctl is-active --quiet k3s && [ "${up:-0}" -ge 70 ] && [ "$node" = Ready ] && [ "$crd" = True ] && [ "$pods" -gt 0 ] && return 0
      [ $((i % 10)) -eq 0 ] && say "waiting $((i * 2))s: k3s=$(systemctl is-active k3s) up=${up:-0}s node=${node:--} addons-crd=${crd:--} kube-system-pods=$pods"
      sleep 2
    done
    WHY="not healthy after 240s"; return 1
  }
  coredns_phase() { $KC -n kube-system get pods -l k8s-app=kube-dns --no-headers 2>/dev/null | awk '{print $3}' | head -1; }
  # <=180s for a Running CoreDNS pod with a running container (other than $1), progress every 20s; sets CID
  wait_coredns() {
    local i ph
    CID=
    for i in $(seq 90); do
      ph=$(coredns_phase)
      CID=$(k3s crictl ps --name coredns --state running -q 2>/dev/null | grep -vxF "${1:-none}" | head -1)
      [ "$ph" = Running ] && [ -n "$CID" ] && return 0
      [ $((i % 10)) -eq 0 ] && say "waiting $((i * 2))s for CoreDNS: pod=${ph:-none} kube-system-pods=$(ks_pods)"
      sleep 2
    done
    return 1
  }
  cgroup_of() { # container id -> the 0:: line of its pid
    local pid; pid=$(k3s crictl inspect -o go-template --template '{{.info.pid}}' "$1" 2>/dev/null)
    case "$pid" in ''|0|*[!0-9]*) return 1 ;; esac
    head -1 "/proc/$pid/cgroup" 2>/dev/null
  }
  NEST='^0::/homelab.slice/homelab-kubepods.slice/'
  check_nesting() {
    local cg old
    [ -d /sys/fs/cgroup/homelab.slice/homelab-kubepods.slice ] || { WHY="/sys/fs/cgroup/homelab.slice/homelab-kubepods.slice does not exist"; return 1; }
    [ ! -d /sys/fs/cgroup/kubepods.slice ] || { WHY="top-level /sys/fs/cgroup/kubepods.slice exists"; return 1; }
    ok "homelab.slice/homelab-kubepods.slice exists, no top-level kubepods.slice"
    if ! wait_coredns; then
      if [ "$(ks_pods)" -eq 0 ]; then WHY="no kube-system pods were created: addons CRD/deploy controller not running"
      else WHY="CoreDNS not Running after 180s (pod: $(coredns_phase))"; fi
      return 1
    fi
    cg=$(cgroup_of "$CID"); say "CoreDNS container ${CID:0:13} cgroup: ${cg:-unreadable}"
    grep -qE "$NEST" <<<"$cg" && return 0
    # a pod started under an older config keeps its cgroup across k3s restarts: judge a fresh one
    old=$CID
    say "deleting CoreDNS to check a fresh pod"
    $KC -n kube-system delete pod -l k8s-app=kube-dns --wait=false >/dev/null 2>&1
    wait_coredns "$old" || { WHY="CoreDNS did not come back Running after delete (pod: $(coredns_phase))"; return 1; }
    cg=$(cgroup_of "$CID"); say "fresh CoreDNS container ${CID:0:13} cgroup: ${cg:-unreadable}"
    grep -qE "$NEST" <<<"$cg" && return 0
    WHY="CoreDNS is not under /homelab.slice/homelab-kubepods.slice/ (${cg:-unreadable})"; return 1
  }
  k3s_diag() {
    say "--- diagnostics ---"
    say "k3s: $(systemctl is-active k3s), MainPID $(k3s_pid)"
    if $KC get --raw /readyz >/dev/null 2>&1; then
      say "addons CRD conditions: $($KC get crd addons.k3s.cattle.io -o jsonpath='{range .status.conditions[*]}{.type}={.status}({.reason}) {end}' 2>&1 | cut -c1-300)"
      say "kubectl get pods -A:"; $KC get pods -A 2>&1 | head -15 | sed 's/^/        /'
    else say "API server not answering (k3s down or restarting)"; fi
    say "crictl ps -a:"; k3s crictl ps -a 2>&1 | head -8 | sed 's/^/        /'
    say "k3s journal since start (fatal/error, last 15):"
    k3s_log | grep -E 'level=(fatal|error)|^Error:' | tail -15 | cut -c1-240 | sed 's/^/        /'
  }
  systemctl enable k3s >/dev/null 2>&1 || fail "enable k3s"
  # config.yaml or a drop-in changed (the old process keeps the old settings), state was reset, or k3s is down / crash-looping
  if [ "$K3S_CFG_CHANGED" -eq 1 ] || [ "$RESET_DONE" -eq 1 ] || ! systemctl is-active --quiet k3s; then k3s_start; say "k3s (re)started"; else mark_journal; fi
  # cgroup ladder: rung 2 passes only if k3s is healthy AND pods nest under homelab.slice
  say "rung 2: $(grep -o 'cgroup-root=[^"]*' /etc/rancher/k3s/config.yaml) (systemd driver: pods in homelab.slice/homelab-kubepods.slice)"
  K3S_FAIL=
  if ! wait_healthy; then K3S_FAIL=k3s; warn "k3s not healthy: $WHY"
  else
    ok "k3s healthy: up, node Ready, addons CRD Established, kube-system pods created"
    grep -q 'SystemdCgroup = true' "$K3S_DATA/agent/etc/containerd/config.toml" 2>/dev/null || warn "containerd not using systemd cgroup driver: design revisit needed"
    check_nesting || { K3S_FAIL=cgroup; warn "rung 2: $WHY"; }
  fi
  if [ -n "$K3S_FAIL" ]; then
    k3s_diag
    if [ "$RESET_DONE" -eq 1 ]; then say "hint: k3s state was already moved aside in this run, so this is not stale state"
    else say "hint: a stale/half-initialised cluster (e.g. \"failed waiting on CRD\") is fixed by: sudo ./admin-setup.sh --reset-k3s (moves $K3S_DATA/server,agent aside, deletes nothing)"; fi
    # never leave k3s crash-looping, or running pods outside the caps: stopped and disabled, after the diagnostics
    systemctl disable --now k3s >/dev/null 2>&1
    if [ "$K3S_FAIL" = cgroup ]; then
      state_add "cgroup-rung:4-needed"
      fail "cgroup nesting failed (rung 2): k3s stopped and disabled. Rung 4 (top-level kubepods.slice, split caps) is NOT automated"
    else
      state_add "k3s-failed:$TS"
      fail "k3s did not become healthy (rung 2, $WHY): k3s stopped and disabled. See diagnostics above"
    fi
  else
    ok "cgroup rung: 2"
    state_add "cgroup-rung:2"
    echo "$TS" >"$K3S_OK_MARK"
  fi
fi

# ---------------------------------------------------------------- 11 kubeconfig
step 11 "Kubeconfig for $LAB_USER"
if [ "$DRY" -eq 1 ]; then say "would:    copy /etc/rancher/k3s/k3s.yaml to $HOME_U/.kube/config (0600)"
else
  install -d -m 0700 -o "$LAB_USER" -g "$LAB_USER" "$HOME_U/.kube"
  K="$HOME_U/.kube/config"
  if [ -f "$K" ] && cmp -s /etc/rancher/k3s/k3s.yaml "$K"; then ok "kubeconfig current"
  else
    [ -f "$K" ] && cp -p "$K" "$K.bak-$TS"
    install -m 0600 -o "$LAB_USER" -g "$LAB_USER" /etc/rancher/k3s/k3s.yaml "$K" && changed "$K"
  fi
  sudo -u "$LAB_USER" env KUBECONFIG="$K" /usr/local/bin/kubectl get nodes 2>/dev/null | grep -qw Ready && ok "kubectl as $LAB_USER works" || fail "kubectl as $LAB_USER"
fi

# ---------------------------------------------------------------- 12 tailscale serve
step 12 "tailscale serve"
# edge switch: flag > last recorded choice > off. Off = :443/:8447 straight to Glance/Headlamp (Phase 1 targets).
if [ -z "$EDGE" ]; then
  EDGE=$(sed -n 's/^edge-auth://p' "$STATE" 2>/dev/null | tail -1); EDGE=${EDGE:-0}
else state_add "edge-auth:$EDGE"; fi
# serve_target PORT -> the backend for that port under the current edge choice
serve_target() {
  local e
  if [ "$EDGE" = 1 ]; then for e in $EDGE_SERVE_MAP; do [ "${e%%=*}" = "$1" ] && { echo "${e#*=}"; return; }; done; fi
  for e in $SERVE_MAP; do [ "${e%%=*}" = "$1" ] && { echo "${e#*=}"; return; }; done
}
say "edge auth (:443 via Caddy forward_auth): $([ "$EDGE" = 1 ] && echo ON || echo off)"
# AdGuard Home's UI has no login while its config has no user: :8450 is served only once one exists (step 20
# writes it from the bcrypt hash `lab bootstrap` leaves in ~/.config/homelab/adguard-user.env)
AGH_DIR=/srv/lab/adguardhome
AGH_YAML=$AGH_DIR/AdGuardHome.yaml
AGH_UI_PORT=8450
# The vendor unit runs as the static system user `adguardhome` (pacman sysusers, ProtectSystem=strict); it must own
# its dir and AdGuardHome.yaml or it cannot start or save UI edits. Root never runs the unit (no User=root).
# Idempotent: also repairs a root-owned dir/files left by an earlier run. No user -> FAIL, never a root fallback.
AGH_USER=adguardhome
agh_own() {
  if [ "$DRY" -eq 1 ]; then say "would:    $AGH_DIR and contents -> $AGH_USER:$AGH_USER, dir 0700 (needs the $AGH_USER user from the package)"; return 0; fi
  if ! id -u "$AGH_USER" >/dev/null 2>&1; then
    fail "user $AGH_USER does not exist (package adguardhome not installed? see step 14): refusing to leave $AGH_DIR to root"; return 1; fi
  if [ ! -d "$AGH_DIR" ]; then install -d -m 0700 -o "$AGH_USER" -g "$AGH_USER" "$AGH_DIR" && changed "$AGH_DIR created $AGH_USER 0700" || { fail "create $AGH_DIR"; return 1; }; fi
  if [ -n "$(find "$AGH_DIR" \( ! -user "$AGH_USER" -o ! -group "$AGH_USER" \) -print -quit)" ]; then
    chown -R "$AGH_USER:$AGH_USER" "$AGH_DIR" && changed "$AGH_DIR (and contents) chown $AGH_USER:$AGH_USER" || { fail "chown -R $AGH_DIR"; return 1; }; fi
  [ "$(stat -c %a "$AGH_DIR")" = 700 ] || { chmod 0700 "$AGH_DIR" && changed "$AGH_DIR chmod 0700" || { fail "chmod $AGH_DIR"; return 1; }; }
  [ ! -e "$AGH_YAML" ] || [ "$(stat -c %a "$AGH_YAML")" = 600 ] || chmod 0600 "$AGH_YAML"
  ok "$AGH_DIR owned by $AGH_USER (0700)"
}
agh_has_user() { [ -f "$AGH_YAML" ] && grep -q '^users:' "$AGH_YAML" && ! grep -q '^users: *\[\]' "$AGH_YAML"; }
serve_one() { # port
  local port=$1 tgt; tgt=$(serve_target "$1")
  if tailscale serve status 2>/dev/null | grep -q "http://$tgt"; then ok "serve :$port"
  elif timeout 30 tailscale serve --bg --https="$port" "http://$tgt" >/dev/null 2>&1; then changed "serve :$port -> $tgt"; state_add "serve:$port"
  else
    warn "serve :$port failed. Enable HTTPS certificates in the Tailscale admin console: https://login.tailscale.com/admin/dns -> HTTPS Certificates -> Enable, then run: sudo tailscale cert $TS_HOST (or just re-run admin-setup / lab ...)"
  fi
}
SERVE_SKIPPED=0
if [ "$DRY" -eq 1 ]; then
  for e in $SERVE_MAP; do
    if [ "${e%%=*}" = "$AGH_UI_PORT" ]; then say "would:    tailscale serve --bg --https=$AGH_UI_PORT http://$(serve_target $AGH_UI_PORT) (only once AdGuard Home has a user)"; continue; fi
    say "would:    tailscale serve --bg --https=${e%%=*} http://$(serve_target "${e%%=*}")"
  done
else
  for e in $SERVE_MAP; do
    port=${e%%=*}
    if [ "$port" = "$AGH_UI_PORT" ] && ! agh_has_user; then skip "serve :$port (AdGuard Home has no user yet: lab bootstrap, then re-run admin-setup)"; SERVE_SKIPPED=1; continue; fi
    serve_one "$port"
  done
fi

# ---------------------------------------------------------------- 13 sudoers
step 13 "sudoers"
if [ "$DRY" -eq 1 ]; then say "would:    visudo -cf temp copy; install 0440 /etc/sudoers.d/50-homelab; visudo -c"
else
  tmp=$(mktemp)
  sed "s/^labuser /$LAB_USER /" "$HERE/etc/sudoers.d/50-homelab" >"$tmp"
  if ! visudo -cf "$tmp" >/dev/null; then rm -f "$tmp"; die "sudoers snippet invalid; nothing installed"; fi
  if [ -f /etc/sudoers.d/50-homelab ] && cmp -s "$tmp" /etc/sudoers.d/50-homelab; then ok "sudoers current"
  else install -m 0440 -o root -g root "$tmp" /etc/sudoers.d/50-homelab && changed "50-homelab"; fi
  rm -f "$tmp"
  visudo -c >/dev/null && ok "visudo -c passes for whole tree" || { fail "visudo -c failed; removing 50-homelab"; rm -f /etc/sudoers.d/50-homelab; }
fi

# ================================================================ Phases 2-4 platform (M0)
# Steps 14-18 are M0; 19 enables the M4 backup/verify timers, 20 installs and enables AdGuard Home (M5).

# ---------------------------------------------------------------- 14 packages (Phases 2-4)
step 14 "Phases 2-4 packages ($P24_PKGS)"
if [ "$DRY" -eq 1 ]; then
  say "would:    pacman -S --needed --noconfirm $P24_PKGS; record newly installed ones (undo removes only those)"
else
  NEW=""
  for p in $P24_PKGS; do pacman -Q "$p" >/dev/null 2>&1 || NEW="$NEW $p"; done
  if [ -n "$NEW" ]; then
    # shellcheck disable=SC2086
    if pacman -S --needed --noconfirm $P24_PKGS; then changed "installed:$NEW"; state_add "pkgs-p24-new:$NEW"; else fail "pacman $P24_PKGS"; fi
  else ok "packages present"; fi
  # repo versions cannot be pinned with pacman -S: record what is installed
  for p in $P24_PKGS; do v=$(pacman -Q "$p" 2>/dev/null | awk '{print $2}'); [ -n "$v" ] && { say "$p $v"; state_add "pkg-version:$p=$v"; }; done
  # the vendor unit must stay off until step 20 writes AdGuardHome.yaml (it would bind :53/:3000 on every address)
  systemctl is-enabled --quiet adguardhome.service 2>/dev/null && ! grep -qx 'adguard-enabled' "$STATE" 2>/dev/null && warn "adguardhome.service is enabled but M5 has not run: sudo systemctl disable --now adguardhome"
fi

# ---------------------------------------------------------------- 15 data dirs (Phases 2-4)
step 15 "Phases 2-4 data dirs (chattr +C while empty) and snapshot dir"
# chattr +C (no copy-on-write) only takes effect on an EMPTY dir: files created later inherit it. On a dir that
# already holds data it would change nothing for those files, so it is skipped with a WARN (e.g. open-webui when its data dir already exists).
nocow() { # path
  if [ "$DRY" -eq 1 ]; then say "would:    chattr +C $1 (only while empty)"; return; fi
  if lsattr -d "$1" 2>/dev/null | awk '{print $1}' | grep -q C; then ok "nocow $1"
  elif [ -n "$(ls -A "$1" 2>/dev/null)" ]; then warn "$1 is not empty: chattr +C skipped (existing files keep copy-on-write)"
  elif chattr +C "$1" 2>/dev/null; then changed "chattr +C $1"
  else warn "chattr +C $1 failed (not btrfs?)"; fi
}
# owner = the uid the container runs as (hostPath ignores fsGroup). Later passes set runAsUser to match.
#   postgres 70 (postgres:17-alpine), gitea 1000 (rootless image), grafana 472, prometheus 65534 (nobody),
#   vaultwarden/authelia/jellyfin 1000 (run non-root via runAsUser), open-webui root (Phase 1, unchanged)
NOCOW_DIRS="postgres:70:70:0700 vaultwarden:1000:1000:0700 authelia:1000:1000:0700 grafana:472:472:0700 jellyfin:1000:1000:0750 gitea:1000:1000:0750 open-webui:root:root:0700"
for e in $NOCOW_DIRS; do
  IFS=: read -r d u g m <<<"$e"
  mkd "/srv/lab/$d" "$u:$g" "$m"
  nocow "/srv/lab/$d"
done
agh_own    # the pacman package (step 14) created the adguardhome user; the dir is its state dir, not root's
mkd /srv/lab/backups root:root 0750
mkd /srv/lab/backups/pg 70:70 0700            # pg_dump CronJob (postgres image, uid 70)
mkd /srv/lab/backups/restic-local root:root 0700
mkd /srv/lab/prometheus 65534:65534 0750
mkd /srv/lab/jellyfin-media 1000:1000 0755    # Jellyfin media (read-only at /media in the pod); may be a mount of a separate disk
mkd /srv/lab/immich root:root 0750            # staged (replicas: 0) until you have the storage; its subdirs are made that day
mkd "$SNAP_DIR" root:root 0700                # lab-root snapshot-srv puts the one restic snapshot here
say "undo leaves every /srv/lab dir and its data in place"

# ---------------------------------------------------------------- 16 units (Phases 2-4)
step 16 "Phases 2-4 systemd drop-ins and units"
ANY_CHANGED=0
# adguardhome drop-in: rendered with TS_IP (installed now, the unit is enabled only by M5)
AGH_DROPIN=$SD/adguardhome.service.d/10-homelab.conf
if [ "$DRY" -eq 1 ]; then say "would:    render @TS_IP@=$TS_IP into $AGH_DROPIN (0644); unit stays disabled"
else
  tmp=$(mktemp)
  sed "s/@TS_IP@/$TS_IP/g" "$HERE/etc/systemd/system/adguardhome.service.d/10-homelab.conf" >"$tmp"
  install_file "$tmp" "$AGH_DROPIN" 0644
  rm -f "$tmp"
fi
# M4 backup/verify units from admin/etc/systemd/system (installed only if the file exists here); step 19 enables
# the timers. admin-undo.sh carries the same list.
P24_UNITS="homelab-backup.service homelab-backup.timer homelab-restore-verify.service homelab-restore-verify.timer"
for f in $P24_UNITS; do
  [ -f "$HERE/etc/systemd/system/$f" ] && install_file "$HERE/etc/systemd/system/$f" "$SD/$f" 0644
done
if [ "$DRY" -eq 1 ]; then say "would:    daemon-reload if anything changed"
elif [ "$ANY_CHANGED" -eq 1 ]; then systemctl daemon-reload && ok "daemon-reload"; fi

# ---------------------------------------------------------------- 18 snapshot test
step 18 "Backup snapshot (lab-root snapshot-srv / snapshot-srv-cleanup)"
SNAP_RES=SKIP
if [ "$DRY" -eq 1 ]; then say "would:    lab-root snapshot-srv (read-only snapshot of $SRV_MOUNT at $SNAP_DIR/restic), then snapshot-srv-cleanup"
else
  LR=/usr/local/libexec/homelab/lab-root
  if SP=$($LR snapshot-srv 2>&1) && [ "$(btrfs property get -ts "$SP" ro 2>/dev/null)" = ro=true ]; then
    if $LR snapshot-srv-cleanup >/dev/null 2>&1 && [ ! -e "$SP" ]; then SNAP_RES=PASS; ok "read-only snapshot $SP created and deleted"
    else SNAP_RES=FAIL; fail "snapshot-srv-cleanup did not remove $SP"; fi
  else SNAP_RES=FAIL; fail "snapshot-srv: ${SP:-no output}"; fi
fi

# ---------------------------------------------------------------- 19 backups (M4)
step 19 "Backups: restic scripts, password file, nightly + monthly timers"
# homelab-backup (03:30, after the 03:00 pg_dump CronJob): lab-root snapshot-srv -> restic from the read-only
# snapshot -> 3-day local repo (abort + ntfy below 20 GB free) -> Drive copy once rclone remote gdrive: exists.
# homelab-restore-verify (1st of the month): restic check 10%, restore to /var/tmp/restic-verify, pg/SQLite checks.
RESTIC_PASS=/root/.config/homelab/restic.pass
BACKUP_TIMERS="homelab-backup.timer homelab-restore-verify.timer"
LX=/usr/local/libexec/homelab
if [ "$DRY" -eq 1 ]; then
  say "would:    install $LX/homelab-backup, homelab-restore-verify (0755), homelab-backup-common (0644, sourced)"
  say "would:    create $RESTIC_PASS (0600, random) only if absent; never shown, never replaced"
  say "would:    enable --now $BACKUP_TIMERS"
else
  install_file "$HERE/libexec/homelab-backup" "$LX/homelab-backup" 0755
  install_file "$HERE/libexec/homelab-restore-verify" "$LX/homelab-restore-verify" 0755
  install_file "$HERE/libexec/homelab-backup-common" "$LX/homelab-backup-common" 0644
  install -d -m 0700 -o root -g root /root/.config /root/.config/homelab /var/cache/restic
  if [ -s "$RESTIC_PASS" ]; then ok "$RESTIC_PASS exists (kept)"
  else
    tmp=$(mktemp /root/.config/homelab/.restic.pass.XXXXXX)
    head -c 32 /dev/urandom | base64 >"$tmp" && chmod 0600 "$tmp" && mv -f "$tmp" "$RESTIC_PASS" \
      && { changed "$RESTIC_PASS created (copy it off-box: sudo cat $RESTIC_PASS -> your password manager)"; state_add "restic-pass-created"; } \
      || { rm -f "$tmp"; fail "create $RESTIC_PASS"; }
  fi
  for t in $BACKUP_TIMERS; do
    if systemctl is-enabled --quiet "$t" 2>/dev/null && systemctl is-active --quiet "$t"; then ok "$t enabled"
    elif systemctl enable --now "$t" >/dev/null 2>&1; then changed "$t enabled"; state_add "timer-enabled:$t"
    else fail "enable $t"; fi
  done
fi

# ---------------------------------------------------------------- 20 AdGuard Home (M5)
step 20 "AdGuard Home on $TS_IP:53 (config from template if absent, user from lab bootstrap, unit enabled)"
# The config is AdGuard's own file once installed (UI edits, schema migrations): written from the template ONLY
# when absent, never overwritten, never deleted by admin-undo. A user is added only into an empty `users: []`.
AGH_ENV=$HOME_U/.config/homelab/adguard-user.env
if [ "$DRY" -eq 1 ]; then
  say "would:    render @TS_IP@ into admin/etc/adguardhome/AdGuardHome.yaml.template -> $AGH_YAML (0600) only if absent"
  say "would:    if $AGH_YAML has users: [] and $AGH_ENV holds a valid name + bcrypt hash: add that user"
  say "would:    enable --now adguardhome.service (drop-in from step 16); serve :$AGH_UI_PORT once a user exists"
else
  AGH_RESTART=0
  agh_own || die "AdGuard Home cannot be set up without the $AGH_USER user and dir (fix the FAIL above, re-run)"
  if [ -e "$AGH_YAML" ]; then ok "$AGH_YAML exists (kept)"
  else
    tmp=$(mktemp "$AGH_DIR/.AdGuardHome.yaml.XXXXXX")
    if sed "s/@TS_IP@/$TS_IP/g" "$HERE/etc/adguardhome/AdGuardHome.yaml.template" >"$tmp" \
       && chown "$AGH_USER:$AGH_USER" "$tmp" && chmod 0600 "$tmp" && mv -f "$tmp" "$AGH_YAML"; then
      changed "$AGH_YAML from template"; state_add "adguard-config-created"
    else rm -f "$tmp"; fail "install $AGH_YAML"; fi
  fi
  # the env file is the lab user's: parsed (never sourced), regular file owned by them, both values validated
  agh_get() { sed -n "s/^$1=//p" "$AGH_ENV" | tail -n 1 | sed -e 's/^"\(.*\)"$/\1/'; }
  if agh_has_user; then ok "AdGuard Home has a user"
  elif [ -f "$AGH_ENV" ] && [ ! -L "$AGH_ENV" ] && [ "$(stat -c %U "$AGH_ENV")" = "$LAB_USER" ]; then
    AU=$(agh_get ADGUARD_USER); AH=$(agh_get ADGUARD_PASSWORD_HASH)
    if [[ $AU =~ ^[a-z][a-z0-9_-]{0,31}$ ]] && [[ $AH =~ ^\$2[aby]\$[0-9]{2}\$[./A-Za-z0-9]{53}$ ]] && grep -q '^users: *\[\]' "$AGH_YAML"; then
      tmp=$(mktemp "$AGH_DIR/.AdGuardHome.yaml.XXXXXX")
      systemctl stop adguardhome.service 2>/dev/null
      if awk -v u="$AU" -v h="$AH" '/^users: *\[\]/ { print "users:"; print "  - name: " u; print "    password: " h; next } { print }' "$AGH_YAML" >"$tmp" \
         && chown "$AGH_USER:$AGH_USER" "$tmp" && chmod 0600 "$tmp" && mv -f "$tmp" "$AGH_YAML"; then changed "AdGuard Home user $AU added"; AGH_RESTART=1
      else rm -f "$tmp"; fail "add AdGuard Home user"; fi
    else warn "$AGH_ENV: ADGUARD_USER/ADGUARD_PASSWORD_HASH invalid (want a name and a bcrypt hash): no user added"; fi
  else skip "no AdGuard Home user yet: run lab bootstrap, then re-run admin-setup (UI stays unserved until then)"; fi
  agh_own || die "AdGuard Home ownership not enforced: not starting the unit"   # catches leftover temp files too
  if systemctl is-enabled --quiet adguardhome.service 2>/dev/null; then
    ok "adguardhome.service enabled"
    if [ "$AGH_RESTART" -eq 1 ] || ! systemctl is-active --quiet adguardhome.service; then systemctl restart adguardhome.service || fail "restart adguardhome"; fi
  elif systemctl enable --now adguardhome.service >/dev/null 2>&1; then changed "adguardhome.service enabled"; state_add "adguard-enabled"
  else fail "enable adguardhome.service (journalctl -u adguardhome)"; fi
  if agh_has_user && [ "$SERVE_SKIPPED" -eq 1 ]; then serve_one "$AGH_UI_PORT"; SERVE_SKIPPED=0; fi
fi

# ---------------------------------------------------------------- 21 linger + self-check
step 21 "Linger and self-check"
if [ "$DRY" -eq 1 ]; then say "would:    loginctl enable-linger $LAB_USER; print self-check table"
  echo; echo "dry-run complete: nothing changed."; exit 0
fi
if [ "$(loginctl show-user "$LAB_USER" -p Linger --value 2>/dev/null)" = yes ]; then ok "linger already enabled"; state_add "linger-prior:yes"
else state_add "linger-prior:no"; loginctl enable-linger "$LAB_USER" && changed "linger enabled" || fail "linger"; fi

pf() { [ "$1" = "$2" ] && echo PASS || echo FAIL; }
sp() { systemctl show homelab.slice -p "$1" --value; }
# limits.conf is read as data (never sourced: "150M" in the IO lines would run as a command)
conf() { sed -n "s/^$1=//p" /etc/homelab/limits.conf 2>/dev/null | head -1; }
bytes() { case $1 in *G) echo $(( ${1%G} * 1073741824 )) ;; *M) echo $(( ${1%M} * 1048576 )) ;; *) echo "$1" ;; esac; }
# systemd parses IO{Read,Write}BandwidthMax suffixes as decimal (K=1000, M=1000^2, G=1000^3), unlike Memory*
dbytes() { case $1 in *[Kk]) echo $(( ${1%?} * 1000 )) ;; *[Mm]) echo $(( ${1%?} * 1000000 )) ;; *[Gg]) echo $(( ${1%?} * 1000000000 )) ;; *) echo "$1" ;; esac; }
norm_cpus() { tr ' ' ',' <<<"$1"; }   # systemd prints "2-3 6-7", the conf says "2-3,6-7"
CG=/sys/fs/cgroup/homelab.slice
# an empty value, `unset` or `infinity` in limits.conf means "no cap": systemd then prints infinity (memory), nothing (cpus, io)
unc() { case $1 in ''|unset|infinity) return 0 ;; *) return 1 ;; esac; }
mbytes() { if unc "$1"; then echo infinity; else bytes "$1"; fi; }
MH=$(mbytes "$(conf MemoryHigh)"); MM=$(mbytes "$(conf MemoryMax)"); CQ=$(conf CPUQuota); CQ=${CQ%\%}
# memory is dynamic: the limits.conf paused keys at boot and after `lab pause`, the Active* keys after `lab resume`
AMH=$(mbytes "$(conf ActiveMemoryHigh)"); AMM=$(mbytes "$(conf ActiveMemoryMax)")
pf2() { { [ "$1" = "$3" ] || [ "$2" = "$3" ]; } && echo PASS || echo FAIL; }
check "homelab.slice MemoryMax" "$MM|$AMM" "$(sp MemoryMax)" "$(pf2 "$MM" "$AMM" "$(sp MemoryMax)")"
check "homelab.slice MemoryHigh" "$MH|$AMH" "$(sp MemoryHigh)" "$(pf2 "$MH" "$AMH" "$(sp MemoryHigh)")"
check "homelab.slice MemorySwapMax" "$(mbytes "$(conf MemorySwapMax)")" "$(sp MemorySwapMax)" "$(pf "$(mbytes "$(conf MemorySwapMax)")" "$(sp MemorySwapMax)")"
WCPU=$(conf AllowedCPUs); unc "$WCPU" && WCPU=all; GCPU=$(norm_cpus "$(sp AllowedCPUs)"); GCPU=${GCPU:-all}
check "homelab.slice AllowedCPUs" "$WCPU" "$GCPU" "$(pf "$WCPU" "$GCPU")"
if unc "$CQ"; then WCQ="max 100000"; else WCQ="$((CQ * 1000)) 100000"; fi
check "homelab.slice cpu.max" "$WCQ" "$(cat $CG/cpu.max 2>/dev/null)" "$(pf "$WCQ" "$(cat $CG/cpu.max 2>/dev/null)")"
IOMAX=$(cat $CG/io.max 2>/dev/null)
if unc "$(conf IOReadBandwidthMax)" && unc "$(conf IOWriteBandwidthMax)"; then
  check "homelab.slice io.max" "none" "${IOMAX:-none}" "$([ -z "$IOMAX" ] && echo PASS || echo WARN)"
else
  RB=$(dbytes "$(conf IOReadBandwidthMax | awk '{print $2}')"); WB=$(dbytes "$(conf IOWriteBandwidthMax | awk '{print $2}')")
  check "homelab.slice io.max rbps/wbps" "rbps=$RB wbps=$WB" "$(grep -o 'rbps=[0-9a-z]* wbps=[0-9a-z]*' <<<"$IOMAX" | head -1)" "$(grep -q "rbps=$RB wbps=$WB" <<<"$IOMAX" && echo PASS || echo WARN)"
fi
check "homelab.slice hugetlb (kubelet)" "hugetlb" "$(grep -ow hugetlb $CG/cgroup.controllers 2>/dev/null)" "$(! grep -qw hugetlb /sys/fs/cgroup/cgroup.controllers || grep -qw hugetlb $CG/cgroup.controllers 2>/dev/null && echo PASS || echo FAIL)"
check "homelab.slice no oomd kill" "unset/auto" "$(sp ManagedOOMMemoryPressure)" "$([ "$(sp ManagedOOMMemoryPressure)" != kill ] && echo PASS || echo FAIL)"
check "ollama cgroup" "/homelab.slice/" "$(systemctl show ollama -p ControlGroup --value)" "$(systemctl show ollama -p ControlGroup --value | grep -q '^/homelab.slice/' && echo PASS || echo FAIL)"
check "k3s cgroup" "/homelab.slice/k3s.service" "$(systemctl show k3s -p ControlGroup --value)" "$(pf /homelab.slice/k3s.service "$(systemctl show k3s -p ControlGroup --value)")"
check "k3s OOMScoreAdjust" -500 "$(systemctl show k3s -p OOMScoreAdjust --value)" "$(pf -500 "$(systemctl show k3s -p OOMScoreAdjust --value)")"
check "ollama OOMScoreAdjust" 500 "$(systemctl show ollama -p OOMScoreAdjust --value)" "$(pf 500 "$(systemctl show ollama -p OOMScoreAdjust --value)")"
check "adguardhome drop-in" "-300, $TS_IP" "$(grep -c -e '^OOMScoreAdjust=-300$' -e " $TS_IP/" "$AGH_DROPIN" 2>/dev/null) of 2" "$(grep -qx 'OOMScoreAdjust=-300' "$AGH_DROPIN" 2>/dev/null && grep -qF " $TS_IP/" "$AGH_DROPIN" && ! grep -q '@TS_IP@' "$AGH_DROPIN" && echo PASS || echo FAIL)"
check "sudoers: lab-root slice" "paused+active" "$(sudo -n -l -U "$LAB_USER" 2>/dev/null | grep -oE 'lab-root slice (paused|active)' | sort -u | tr '\n' ' ')" "$([ "$(sudo -n -l -U "$LAB_USER" 2>/dev/null | grep -oE 'lab-root slice (paused|active)' | sort -u | wc -l)" -eq 2 ] && echo PASS || echo WARN)"
P24_MISSING=$(for p in $P24_PKGS; do pacman -Q "$p" >/dev/null 2>&1 || echo "$p"; done | tr '\n' ' ')
check "packages $P24_PKGS" installed "${P24_MISSING:-all}" "$([ -z "$P24_MISSING" ] && echo PASS || echo FAIL)"
NOCOW_MISSING=$(for e in $NOCOW_DIRS; do d=/srv/lab/${e%%:*}; lsattr -d "$d" 2>/dev/null | awk '{print $1}' | grep -q C || echo "${e%%:*}"; done | tr '\n' ' ')
check "nocow (chattr +C) db dirs" "all 7" "${NOCOW_MISSING:+no C: }${NOCOW_MISSING:-all}" "$([ -z "$NOCOW_MISSING" ] && echo PASS || echo WARN)"
check "snapshot-srv create+cleanup" "ro snapshot" "$SNAP_RES" "$SNAP_RES"
# M4 backups
LX_MISSING=$(for f in homelab-backup:755 homelab-restore-verify:755 homelab-backup-common:644; do [ "$(stat -c %a "$LX/${f%%:*}" 2>/dev/null)" = "${f#*:}" ] || echo "${f%%:*}"; done | tr '\n' ' ')
check "backup scripts in $LX" "3 installed" "${LX_MISSING:-all}" "$([ -z "$LX_MISSING" ] && echo PASS || echo FAIL)"
check "restic.pass (root 0600)" "root 600" "$(stat -c '%U %a' "$RESTIC_PASS" 2>/dev/null)" "$([ "$(stat -c '%U %a' "$RESTIC_PASS" 2>/dev/null)" = 'root 600' ] && [ -s "$RESTIC_PASS" ] && echo PASS || echo FAIL)"
for t in $BACKUP_TIMERS; do
  check "$t" "enabled active" "$(systemctl is-enabled "$t" 2>&1) $(systemctl is-active "$t" 2>&1)" "$(systemctl is-enabled --quiet "$t" && systemctl is-active --quiet "$t" && echo PASS || echo FAIL)"
done
check "backup lock dir writable path" "/run/homelab" "$(sed -n 's/^LOCK=\([^ ]*\).*/\1/p' "$LX/homelab-backup-common" 2>/dev/null)" "$(grep -q '^LOCK=/run/homelab/backup.lock' "$LX/homelab-backup-common" 2>/dev/null && echo PASS || echo FAIL)"
# M5 AdGuard Home
check "$AGH_DIR (adguardhome 0700)" "adguardhome 700" "$(stat -c '%U %a' "$AGH_DIR" 2>/dev/null)" "$([ "$(stat -c '%U %a' "$AGH_DIR" 2>/dev/null)" = 'adguardhome 700' ] && echo PASS || echo FAIL)"
check "AdGuardHome.yaml (adguardhome 0600)" "adguardhome 600" "$(stat -c '%U %a' "$AGH_YAML" 2>/dev/null)" "$([ "$(stat -c '%U %a' "$AGH_YAML" 2>/dev/null)" = 'adguardhome 600' ] && echo PASS || echo FAIL)"
check "adguardhome runs as (not root)" "adguardhome" "$(systemctl show adguardhome -p User --value 2>/dev/null)" "$([ "$(systemctl show adguardhome -p User --value 2>/dev/null)" = adguardhome ] && echo PASS || echo FAIL)"
check "AdGuardHome.yaml binds $TS_IP" "$TS_IP" "$(grep -A1 '^  bind_hosts:' "$AGH_YAML" 2>/dev/null | tail -1 | tr -d ' -')" "$(grep -A1 '^  bind_hosts:' "$AGH_YAML" 2>/dev/null | tail -1 | grep -qF "$TS_IP" && ! grep -q '127\.0\.0\.53' "$AGH_YAML" && echo PASS || echo FAIL)"
check "adguardhome.service" "enabled active" "$(systemctl is-enabled adguardhome 2>&1) $(systemctl is-active adguardhome 2>&1)" "$(systemctl is-enabled --quiet adguardhome && systemctl is-active --quiet adguardhome && echo PASS || echo FAIL)"
check "adguardhome OOMScoreAdjust" -300 "$(systemctl show adguardhome -p OOMScoreAdjust --value)" "$(pf -300 "$(systemctl show adguardhome -p OOMScoreAdjust --value)")"
check "adguardhome in homelab.slice" homelab.slice "$(systemctl show adguardhome -p Slice --value)" "$(pf homelab.slice "$(systemctl show adguardhome -p Slice --value)")"
check "AdGuard UI user (:$AGH_UI_PORT served)" "user" "$(agh_has_user && echo user || echo none)" "$(agh_has_user && echo PASS || echo WARN)"
check "ufw pods to kubelet :10250" "1 rule" "$(grep -c 'homelab: pods to kubelet' <<<"$(ufw status verbose)")" "$(ufw status verbose | grep -qF 'homelab: pods to kubelet' && echo PASS || echo FAIL)"
check "ip_forward" 1 "$(cat /proc/sys/net/ipv4/ip_forward)" "$(pf 1 "$(cat /proc/sys/net/ipv4/ip_forward)")"
check "bridge-nf-call-iptables" 1 "$(cat /proc/sys/net/bridge/bridge-nf-call-iptables 2>/dev/null)" "$(pf 1 "$(cat /proc/sys/net/bridge/bridge-nf-call-iptables 2>/dev/null)")"
check "lab0 address" "$LAB_NODE_IP/32" "$(ip -4 -br addr show lab0 2>/dev/null | awk '{print $3}')" "$(pf "$LAB_NODE_IP/32" "$(ip -4 -br addr show lab0 2>/dev/null | awk '{print $3}')")"
UFW=$(ufw status verbose)
check "ufw homelab rules (>=5)" ">=5" "$(grep -c 'homelab:' <<<"$UFW")" "$([ "$(grep -c 'homelab:' <<<"$UFW")" -ge 5 ] && echo PASS || echo FAIL)"
check "ufw tailscale serve range" "443,8443:8453/tcp" "$(grep -oE '443,8443:[0-9]+/tcp on tailscale0' <<<"$UFW" | sort -u | tr '\n' ' ')" "$(grep -qF '443,8443:8453/tcp on tailscale0' <<<"$UFW" && ! grep -qF '443,8443:8447/tcp on tailscale0' <<<"$UFW" && echo PASS || echo FAIL)"
check "ufw dns 53 (tailscale0, cni0)" "2 rules" "$(grep -cE 'homelab: dns (tailnet|pods)' <<<"$UFW")" "$(grep -qF 'homelab: dns tailnet' <<<"$UFW" && grep -qF 'homelab: dns pods' <<<"$UFW" && echo PASS || echo FAIL)"
check "ufw defaults" "deny/deny" "$(ufw status verbose | sed -n 's/^Default: \([a-z]*\) (incoming), [a-z]* (outgoing), \([a-z]*\) (routed)/\1\/\2/p')" "$(ufw status verbose | grep -q 'deny (incoming).*deny (routed)' && echo PASS || echo FAIL)"
O_LISTEN=$(ss -ltnpH 'sport = :11434')
O_OWN=$(grep '"ollama"' <<<"$O_LISTEN" | awk '{print $4}' | tr '\n' ' ')
O_OTHER=$(grep -v '"ollama"' <<<"$O_LISTEN" | awk '{print $4}' | grep . | tr '\n' ' ')
check "ollama itself loopback only" "127.0.0.1:11434" "$O_OWN" "$([ -n "$O_OWN" ] && ! tr ' ' '\n' <<<"$O_OWN" | grep . | grep -qv '^127\.0\.0\.1:' && echo PASS || echo FAIL)"
check "proxy socket only on lab0" "$LAB_NODE_IP:11434" "${O_OTHER:-none}" "$([ "${O_OTHER% }" = "$LAB_NODE_IP:11434" ] && echo PASS || echo FAIL)"
# explicit allowlist: AdGuard DNS on the tailnet address, AdGuard UI on loopback (behind tailscale serve :8450)
LISTEN_ALLOW="$TS_IP:53 127.0.0.1:3000"
UNEXP=$(ss -ltnH | awk '{print $4}' | grep -vxF -e "$TS_IP:53" -e 127.0.0.1:3000 | grep -vE '^(127\.|\[::1\]|10\.254\.254\.1:|100\.)' | grep -vE ':(22|6443|10250)$' | sort -u | tr '\n' ' ')
check "listener audit (non-loopback)" "22,6443,10250 + allowlist" "${UNEXP:-ok}" "$([ -z "$UNEXP" ] && echo PASS || echo WARN)"
# port 53 (tcp AND udp) and 3000 may only be bound where the allowlist says; none yet is fine (AdGuard is enabled in M5).
# systemd-resolved's 127.0.0.53/54 stubs are loopback and ignored.
L53=$( { ss -ltnH 'sport = :53'; ss -lunH 'sport = :53'; } | awk '{print $4}' | grep -vE '^(127\.|\[::1\])' | sort -u | tr '\n' ' ')
L3000=$(ss -ltnH 'sport = :3000' | awk '{print $4}' | sort -u | tr '\n' ' ')
check "dns :53 only on $TS_IP (tcp+udp)" "$TS_IP:53 or none" "${L53:-none}" "$([ -z "$(tr ' ' '\n' <<<"$L53" | grep . | grep -vxF "$TS_IP:53")" ] && echo PASS || echo FAIL)"
check "adguard UI :3000 loopback only" "127.0.0.1:3000 or none" "${L3000:-none}" "$([ -z "$(tr ' ' '\n' <<<"$L3000" | grep . | grep -vxF 127.0.0.1:3000)" ] && echo PASS || echo FAIL)"
say "listener allowlist: $LISTEN_ALLOW"
FWT=$(nft list table inet lab_fw 2>&1)
# the LAN isolation table must never drop DNS to the tailnet address (tailscale0 clients, cni0 Gatus probe)
FW53=$(grep -nE 'dport[^;]*\b53\b|tailscale0|100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.' <<<"$FWT" | tr '\n' ' ')
check "lab_fw leaves tailscale0/cni0 :53" "no 53/tailscale0/100.64/10" "${FW53:-clean}" "$([ -z "$FW53" ] && grep -qE 'iifname \{[^}]*"cni0"' <<<"$FWT" && echo PASS || echo FAIL)"
# nft coalesces the adjacent 10.42.0.0/16 and 10.43.0.0/16 into 10.42.0.0/15 when it prints the set
FW_CIDR=0; { grep -qF '10.42.0.0/15' <<<"$FWT" || { grep -qF '10.42.0.0/16' <<<"$FWT" && grep -qF '10.43.0.0/16' <<<"$FWT"; }; } && FW_CIDR=1
check "LAN isolation (nft lab_fw)" "prerouting raw drop" "$(grep -c 'drop' <<<"$FWT") drop rule(s)" "$(grep -q 'hook prerouting priority raw' <<<"$FWT" && [ "$FW_CIDR" -eq 1 ] && grep -qw drop <<<"$FWT" && echo PASS || echo FAIL)"
check "k3s node Ready" Ready "$(k3s kubectl --kubeconfig /etc/rancher/k3s/k3s.yaml get node --no-headers 2>/dev/null | awk '{print $2}')" "$(pf Ready "$(k3s kubectl --kubeconfig /etc/rancher/k3s/k3s.yaml get node --no-headers 2>/dev/null | awk '{print $2}')")"
# node Ready alone is not enough (k3s exits 60s after start when the addons CRD never gets Established)
check "k3s active" active "$(systemctl is-active k3s 2>&1)" "$(pf active "$(systemctl is-active k3s 2>&1)")"
check "k3s addons CRD Established" True "$(crd_established)" "$(pf True "$(crd_established)")"
KSR=$($KC -n kube-system get pods --no-headers 2>/dev/null | grep -c ' Running ')
check "kube-system pods Running" ">=1" "$KSR" "$([ "$KSR" -ge 1 ] && echo PASS || echo FAIL)"
check "homelab-kubepods.slice" present "$([ -d $CG/homelab-kubepods.slice ] && echo present || echo absent)" "$([ -d $CG/homelab-kubepods.slice ] && echo PASS || echo FAIL)"
check "no top-level kubepods.slice" absent "$([ -d /sys/fs/cgroup/kubepods.slice ] && echo present || echo absent)" "$([ -d /sys/fs/cgroup/kubepods.slice ] && echo FAIL || echo PASS)"
NSERVE=$(( $(wc -w <<<"$SERVE_MAP" | tr -d ' ') - SERVE_SKIPPED ))
TSS=$(tailscale serve status 2>/dev/null)
TSN=$(grep -c 'https://' <<<"$TSS")
check "tailscale serve entries" "$NSERVE" "$TSN" "$([ "$TSN" -ge "$NSERVE" ] && echo PASS || echo WARN)"
check "serve :443 target (edge $EDGE)" "$(serve_target 443)" "$(grep -oF "http://$(serve_target 443)" <<<"$TSS" | head -1)" "$(grep -qF "http://$(serve_target 443)" <<<"$TSS" && echo PASS || echo WARN)"
check "funnel off" "no funnel" "$(tailscale funnel status 2>&1 | head -1)" "$(tailscale funnel status 2>&1 | grep -qi 'funnel on' && echo FAIL || echo PASS)"
check "sudoers valid" ok "$(visudo -c >/dev/null 2>&1 && echo ok || echo bad)" "$(visudo -c >/dev/null 2>&1 && echo PASS || echo FAIL)"
check "k3s enabled at boot" enabled "$(systemctl is-enabled k3s 2>&1)" "$(pf enabled "$(systemctl is-enabled k3s 2>&1)")"
check "ollama enabled at boot" enabled "$(systemctl is-enabled ollama 2>&1)" "$(pf enabled "$(systemctl is-enabled ollama 2>&1)")"
check "ollama OLLAMA_VULKAN" 1 "$(systemctl show ollama -p Environment --value | grep -o 'OLLAMA_VULKAN=1')" "$([ "$OLLAMA_BACKEND" != vulkan ] || systemctl show ollama -p Environment --value | grep -q 'OLLAMA_VULKAN=1' && echo PASS || echo FAIL)"
check "ollama backend sees GPU" "Vulkan+NVIDIA" "$(journalctl -u ollama -b --no-pager 2>/dev/null | grep -ci 'library=Vulkan')" "$(journalctl -u ollama -b --no-pager 2>/dev/null | grep -qi 'library=Vulkan' && echo PASS || echo WARN)"
check "linger" yes "$(loginctl show-user "$LAB_USER" -p Linger --value)" "$(pf yes "$(loginctl show-user "$LAB_USER" -p Linger --value)")"
for f in $PROTECT; do
  want=$(grep "^hash $f " "$STATE.hashes.$TS" 2>/dev/null | cut -d' ' -f3)
  [ -n "$want" ] && check "untouched $(basename "$f")" "${want:0:12}" "$(hash_of "$f" | cut -c1-12)" "$(pf "$want" "$(hash_of "$f")")"
done

echo; echo "Self-check"
printf '%-34s %-26s %-26s %s\n' CHECK EXPECTED ACTUAL RESULT
for c in "${CHECKS[@]}"; do echo "$c"; done
echo "timestamp=$TS" >>"$STATE"
echo
if [ "$FAILS" -gt 0 ] || printf '%s\n' "${CHECKS[@]}" | grep -q ' FAIL$'; then
  echo "RESULT: FAIL ($FAILS failing steps/checks). Log: $LOG"; exit 1
fi
echo "RESULT: no FAIL. Log: $LOG"
if [ "${TSN:-0}" -lt "$NSERVE" ]; then
  echo "NOTE: tailscale HTTPS is not serving yet. Enable HTTPS certificates in the Tailscale admin console: https://login.tailscale.com/admin/dns -> HTTPS Certificates -> Enable, then run: sudo tailscale cert $TS_HOST (or just re-run admin-setup / lab ...)"
fi
echo "Next, as $LAB_USER:  lab bootstrap"
agh_has_user || echo "Then re-run: sudo ./admin-setup.sh  (adds the AdGuard Home user lab bootstrap prepared and serves :$AGH_UI_PORT)"
grep -qx 'restic-pass-created' "$STATE" 2>/dev/null && echo "Backups: copy the restic password off-box once: sudo cat $RESTIC_PASS  (password manager, not Vaultwarden)"
exit 0
