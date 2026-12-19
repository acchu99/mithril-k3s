#!/bin/bash
# Installs the ollama-ctl host bridge used by the Glance "Service controls" page (k8s/apps/homelab-control).
# Run as root:  sudo k8s/apps/homelab-control/host/install-ollama-ctl.sh
# Idempotent. Writes only /usr/local/lib/ollama-ctl, /etc/systemd/system/ollama-ctl.service and /srv/lab/ollama-ctl.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }
SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
install -d -m 0755 /usr/local/lib/ollama-ctl
install -m 0755 "$SRC/ollama-ctl.py" /usr/local/lib/ollama-ctl/ollama-ctl.py
install -m 0644 "$SRC/ollama-ctl.service" /etc/systemd/system/ollama-ctl.service
install -d -m 0750 -o root -g 65534 /srv/lab/ollama-ctl
systemd-analyze verify /etc/systemd/system/ollama-ctl.service || true
systemctl daemon-reload
systemctl enable --now ollama-ctl.service
sleep 1
ls -la /srv/lab/ollama-ctl
systemctl is-active ollama-ctl.service
systemctl is-enabled ollama-ctl.service
