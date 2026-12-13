#!/usr/bin/env bash
# Non-root installer for the lab CLI and user units. Idempotent.
# Also stages admin/ and k8s/ under ~/.local/share/homelab/ for review/offline use.
# Units are enabled now: with no k3s they are harmless no-ops (gamewatch records state only,
# tempguard reads the temperature). beszel-agent is enabled but waits for its env file.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BESZEL_VERSION="${BESZEL_VERSION:-0.21.2}"
bin="$HOME/.local/bin"; lib="$HOME/.local/lib/homelab"; units="$HOME/.config/systemd/user"
share="$HOME/.local/share/homelab"; conf="$HOME/.config/homelab"
changed=0
say() { echo "$*"; changed=1; }

py_ok="$(/usr/bin/python3 -c 'import sys; print(int(sys.version_info >= (3, 11)))' 2>/dev/null || echo 0)"
if [ "$py_ok" != 1 ]; then
  echo "python >= 3.11 required: run  sudo pacman -S --needed python" >&2; exit 3
fi
install -d "$bin" "$lib" "$units" "$share" "$conf" "$HOME/.local/state/homelab"

inst() { # src dst mode
  if ! cmp -s "$1" "$2" 2>/dev/null; then install -m "$3" "$1" "$2"; say "installed $2"; fi
}
inst "$repo/bin/lab" "$bin/lab" 0755
inst "$repo/bin/lab.py" "$lib/lab.py" 0644
for u in lab-gamewatch.service lab-tempguard.service lab-tempguard.timer beszel-agent.service; do
  inst "$repo/systemd/user/$u" "$units/$u" 0644
done
if [ ! -e "$conf/lab.env" ]; then
  cat > "$conf/lab.env" <<ENV
LAB_REPO=$repo
TS_HOST=homelab.tailnet.ts.net
NTFY_URL=http://10.43.0.54
OLLAMA_URL=http://127.0.0.1:11434
LAB_RESUME_DELAY=120
LAB_POLL=3
ENV
  say "wrote $conf/lab.env"
fi
for d in admin k8s; do
  if [ -d "$repo/$d" ]; then
    mkdir -p "$share/$d"; cp -a "$repo/$d/." "$share/$d/"; say "staged $d -> $share/$d"
  fi
done

# Beszel agent (upstream binary, sha256 verified)
if [ ! -x "$lib/beszel-agent" ]; then
  tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
  base="https://github.com/henrygd/beszel/releases/download/v$BESZEL_VERSION"
  tarball="beszel-agent_linux_amd64.tar.gz"
  if curl -fsSL -o "$tmp/$tarball" "$base/$tarball" && curl -fsSL -o "$tmp/sums" "$base/beszel_${BESZEL_VERSION}_checksums.txt"; then
    want="$(awk -v f="$tarball" '$2==f {print $1}' "$tmp/sums")"
    got="$(sha256sum "$tmp/$tarball" | awk '{print $1}')"
    if [ -n "$want" ] && [ "$want" = "$got" ]; then
      mkdir "$tmp/x"; tar -xzf "$tmp/$tarball" -C "$tmp/x" beszel-agent
      install -m 0755 "$tmp/x/beszel-agent" "$lib/beszel-agent"; say "installed beszel-agent v$BESZEL_VERSION (sha256 ok)"
    else
      echo "WARN: beszel-agent checksum mismatch or missing; not installed" >&2
    fi
  else
    echo "WARN: could not download beszel-agent; not installed" >&2
  fi
fi

systemctl --user daemon-reload
systemctl --user enable --now lab-gamewatch.service lab-tempguard.timer >/dev/null 2>&1 || echo "WARN: enabling units failed" >&2
systemctl --user enable beszel-agent.service >/dev/null 2>&1 || true
[ "$changed" = 1 ] || echo "nothing to change"
echo "done. try: lab help"
