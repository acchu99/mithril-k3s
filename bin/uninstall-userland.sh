#!/usr/bin/env bash
# Exact reverse of install-userland.sh. Keeps ~/.local/state/homelab unless --purge.
set -euo pipefail
units="$HOME/.config/systemd/user"
systemctl --user disable --now lab-gamewatch.service lab-tempguard.timer beszel-agent.service 2>/dev/null || true
systemctl --user stop lab-tempguard.service 2>/dev/null || true
for u in lab-gamewatch.service lab-tempguard.service lab-tempguard.timer beszel-agent.service; do rm -f "$units/$u"; done
rm -f "$HOME/.local/bin/lab"
rm -rf "$HOME/.local/lib/homelab" "$HOME/.local/share/homelab"
systemctl --user daemon-reload
if [ "${1:-}" = "--purge" ]; then rm -rf "$HOME/.local/state/homelab" "$HOME/.config/homelab"; fi
echo "userland removed"
