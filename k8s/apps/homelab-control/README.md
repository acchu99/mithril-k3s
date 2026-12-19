# homelab-control: Glance Service Controls

A tiny stdlib-only Python reverse proxy that sits in front of Glance and adds a **Service Controls** page: one toggle
per app, plus **All On** / **All Off**, in Glance's dark theme. Glance shows it as an iframe widget (`/control/`).

```
tailscale serve / Caddy / cloudflared -> Service lab/glance (10.43.0.50) -> homelab-control pod
                                                                              |- /control*  -> this app
                                                                              '- everything else (incl. SSE) -> Service glance-backend -> Glance
```

`k8s/apps/glance/service.yaml` selects `homelab-control` instead of `glance`; `service.yaml` here is the direct
`glance-backend` Service used as the upstream. Both entry paths (Cloudflare Access, Authelia/Caddy) keep their existing auth.

## What it can touch

- Only the Deployments in `SERVICES` in `server.py`: open-webui, gitea, jellyfin, headlamp, grafana, prometheus, beszel,
  ntfy, gatus, vaultwarden. `rbac.yaml` grants `get` and `scale` on exactly those names (a unit test keeps the two equal).
- Never Glance, homelab-control, cloudflared, Caddy, Authelia, Postgres, CoreDNS or AdGuard (shown as "protected").
- Optionally host Ollama (see below).

Toggles write the Deployment's `replicas` (1 or 0). They are independent of `lab pause` / `lab resume`: `lab resume`
restores the replica counts `lab pause` saved, so use one or the other for a given app, not both at once.

## Request safety

POSTs need `Content-Type: application/json`, the header `X-Homelab-Control: 1` (forces a CORS preflight, which
cross-site forms cannot pass), an `Origin` whose host equals the request `Host` or is listed in
`CONTROL_ALLOWED_ORIGIN_HOSTS`, and `Sec-Fetch-Site` of `same-origin`/`none`. Set `CONTROL_ALLOWED_ORIGIN_HOSTS` in
`deployment.yaml` to your public Glance name and tailnet name (the placeholders are `home.example.com` and
`homelab.tailnet.ts.net`) when a proxy rewrites `Host`. There is no login of its own: reach it only through the paths above.

## Optional: toggle host Ollama (`host/`)

Ollama runs on the host, so the pod cannot scale it. `host/ollama-ctl.py` is a root systemd service that listens on a
Unix socket (`/srv/lab/ollama-ctl/sock`, `root:65534 0660`, no network listener) and accepts exactly `status`, `on`, `off`:

- `on`: `systemctl enable --now ollama.service ollama-proxy.socket`
- `off`: `systemctl disable --now` of both, then stop `ollama-proxy.service`. The proxy socket is included because a pod
  connecting to the `lab0` address would otherwise socket-activate `ollama-proxy.service`, which `Requires=` Ollama.

`enable`/`disable` make the state survive a reboot. The directory `/srv/lab/ollama-ctl` is created by
`admin/admin-setup.sh` (step 3), because the pod mounts it as a hostPath (static check 12 only allows `/srv/lab/`).
Install the bridge after setup:

```bash
sudo k8s/apps/homelab-control/host/install-ollama-ctl.sh
```

Without the bridge the pod still starts (the directory exists) and the Ollama row shows "Unknown".
To remove it: `sudo systemctl disable --now ollama-ctl && sudo rm /etc/systemd/system/ollama-ctl.service`.

## Changing the allowlist

Edit `SERVICES` in `server.py` **and** `resourceNames` in `rbac.yaml`, then `python3 -m pytest -q tests/unit/test_homelab_control.py`.
The image is `python` (tag and digest pinned in `k8s/kustomization.yaml`; Renovate bumps them). `server.py` is
shipped as a generated ConfigMap, so editing it rolls the pod.
