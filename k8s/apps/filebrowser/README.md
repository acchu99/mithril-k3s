# File Browser

[File Browser](https://github.com/filebrowser/filebrowser) is a small web file manager (browse, upload, download, share, edit). Optional app, tier `pause` (pause-order 10, one replica, stopped by `lab pause`, toggle in Service Controls). Image `filebrowser/filebrowser`, pinned in `k8s/kustomization.yaml`.

## How it is configured

- Runs as UID/GID 1000 (the image's `user`), `runAsNonRoot`, read-only root filesystem, all capabilities dropped. `/config` and `/tmp` are emptyDirs.
- Listens on `0.0.0.0:8080` instead of the image default `:80`, set with env vars (`FB_ADDRESS`, `FB_PORT`); Service `filebrowser` port 8080 -> 8080, dynamic ClusterIP. `FB_ROOT=/srv` is the file root, `FB_DATABASE=/database/filebrowser.db` the SQLite (bolt) database. No config file and no Secret.
- Readiness probes `GET /health`. Not verified against a running pod from this repo: if your build answers differently, change the probe path.
- Auth is File Browser's own login (username + password). Authelia is not wired in.

## Host directories (created by `admin/admin-setup.sh`, owner 1000:1000)

| Host path | In the pod | Holds |
|---|---|---|
| `/srv/lab/filebrowser/database` | `/database` | the user database (backed up by `homelab-backup`) |
| `/srv/lab/filebrowser/srv` | `/srv` | the files the app can see (not backed up by the lab: it is your data) |

## Choosing what is exposed

Expose folders by bind-mounting them as subdirectories of `/srv/lab/filebrowser/srv`:

```bash
sudo mkdir -p /srv/lab/filebrowser/srv/notes /srv/lab/filebrowser/srv/Downloads
sudo mount --bind /path/to/your/notes /srv/lab/filebrowser/srv/notes
# persistent: a line in /etc/fstab
# /path/to/your/notes  /srv/lab/filebrowser/srv/notes  none  bind  0  0
```

The mounted files must be readable (and, to edit, writable) by UID/GID 1000, or be accessible to it through group or ACL. Add `ro` (`mount -o remount,bind,ro`) for read-only folders. Bind-mount individual folders only. Never mount a whole home directory or dotfile directories (`.ssh`, `.config`, `.gnupg`, browser profiles): anyone who logs in to File Browser could read or overwrite them. A bind mount made after the pod started may need a pod restart (`lab pause` then `lab resume`) to become visible.

## First admin user (credentials stay out of git)

On the first start with an empty database File Browser creates `admin` with a random password and prints it once in the pod log (`kubectl -n lab logs deploy/filebrowser`). Log in, create your own user, delete `admin`. To set a known login before first use instead, stop the app (`lab` Service Controls, or scale to 0) so the database is not locked, then run the CLI once against the database directory with any container runtime on the node, with the password from a file or a password manager (never a file in the repo):

```bash
docker run --rm -u 1000:1000 -v /srv/lab/filebrowser/database:/database --entrypoint filebrowser \
  filebrowser/filebrowser:<pinned tag> -d /database/filebrowser.db config init
docker run --rm -u 1000:1000 -v /srv/lab/filebrowser/database:/database --entrypoint filebrowser \
  filebrowser/filebrowser:<pinned tag> -d /database/filebrowser.db users add YOUR_USER "$(cat /path/outside/repo/pass)" --perm.admin
```

The password must be at least 12 characters. Then start the app again. Adjust `--entrypoint` if your build keeps the binary elsewhere.

## Reachability: tailnet only

File Browser is never published through Cloudflare Tunnel (see `k8s/apps/cloudflared`; do not add a hostname for it). It has no `tailscale serve` port because the ufw range `443,8443:8453` is full. Reach it with a port-forward, or publish it on a custom tailnet-only name as below. Glance links to `https://drive.example.com/` as a placeholder.

### Optional: a custom tailnet-only hostname

1. DNS: a DNS-only (not proxied) `A` record `drive.example.com` -> the node's Tailscale IPv4 (`100.x.y.z`). The address is only routable inside your tailnet, so the name is useless outside it.
2. `tailscale serve` terminates TLS on `:443` only for the node's own `*.ts.net` name; other SNI names are rejected. To serve a second name on `:443`, put a small host-level SNI router in front:
   - switch `tailscale serve` `:443` from an HTTPS handler to raw TCP forwarding to the router, bound to `127.0.0.1` only;
   - SNI `drive.example.com` -> a local TLS terminator (for example Caddy, certificate for that name via ACME DNS-01, since the name is not reachable from the internet for HTTP-01), which reverse-proxies to `http://filebrowser.lab.svc.cluster.local:8080` (use the Service's ClusterIP from the host);
   - every other SNI is passed through unchanged (no TLS handling in the router) to a loopback TLS listener that re-creates the previous `tailscale serve` HTTPS handler (`tailscale cert` for the `*.ts.net` name), so the existing apps keep working.
3. Security properties to keep: every listener (router, Caddy, the re-created handler) binds `127.0.0.1` or `tailscale0` only, never `0.0.0.0` or the LAN; the router never terminates or logs TLS payloads; the DNS-01 API token has the minimum zone scope and lives outside git; File Browser's own login stays the only gate, so use a strong password and no shared accounts.

This router is host configuration the owner writes and runs; the repo ships no code for it.
