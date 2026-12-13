# Cloudflare Tunnel + Access - how it is wired and how to verify it

## What ships

- `k8s/apps/cloudflared/deployment.yaml`: Deployment `cloudflared` in `lab`, tier `always`, 1 replica, `Recreate`. Image `cloudflare/cloudflared` (pin in `k8s/kustomization.yaml`). Args `tunnel --no-autoupdate --metrics 127.0.0.1:2000 run`. No Service, no inbound port: it only makes outbound connections.
- Token: env `TUNNEL_TOKEN` from Secret `cloudflared-token`, key `token`, marked `optional: true`. Without the Secret the pod still starts and cloudflared exits with a clear error instead of sitting in `CreateContainerConfigError`: nothing is published until a token exists.
- Resources: requests 10m / 32Mi, limits 500m / 128Mi. Hardened: non-root uid 65532, `readOnlyRootFilesystem`, drop ALL, `automountServiceAccountToken: false`, 16Mi `emptyDir` on `/tmp`.
- Probes: readiness is an exec of `cloudflared tunnel --metrics 127.0.0.1:2000 ready`. There is deliberately no liveness or startup probe: a WAN or edge outage must never restart the container.
- Gatus canaries in `k8s/apps/gatus/config.yaml`, group `external`, interval 5m, `client.ignore-redirect: true`, condition `[STATUS] == 302`, alert via ntfy (default alert: failure threshold 3, so about 15 minutes of failures pages): `access-home`, `access-chat`, `access-status`, `access-git`, `access-media`. Plus an `example.com` external probe (HTTP 200 and certificate expiry over 336h).

## Token handling by `lab bootstrap`

Step "cloudflared tunnel token" (`bootstrap_cloudflared` in `bin/lab.py`, tests in `tests/unit/test_bootstrap_p24.py`):

- reads `~/.config/homelab/cloudflared.token`; absent means skipped, silently fine.
- refuses (and skips with a message) a file that is a symlink, not a regular file, not owned by you, group or world accessible, or larger than 4096 bytes.
- creates Secret `lab/cloudflared-token` (key `token`) through stdin, so the token is never in argv, never printed; if the Secret already holds the same value it says `secret cloudflared-token current`; otherwise it applies it and runs `rollout restart deploy/cloudflared`.
- `lab bootstrap --dry-run` prints `DRY-RUN: would apply secret lab/cloudflared-token from the token file (content never printed)`.

The owner creates the file, never you:

```bash
( umask 077; mkdir -p ~/.config/homelab; read -rsp 'Tunnel token: ' t && printf '%s' "$t" > ~/.config/homelab/cloudflared.token; echo; unset t )
lab bootstrap --dry-run
lab bootstrap
```

`cloudflared.token` and `*.token` are in `.gitignore`. The restic backup includes `~/.config/homelab`, so the token is in every backup copy.

## Owner's Cloudflare steps (dashboard, not in the repo)

1. Zero Trust: create a remotely managed **Tunnel**; copy its token (to the file above).
2. **Access first.** Create an Access application with an allow policy (identity provider or one-time PIN) for every hostname you will publish.
3. Then, in the tunnel's Public Hostnames, map names to in-cluster services:

| Hostname | Service |
|---|---|
| `home.example.com` | `http://glance.lab.svc.cluster.local:8080` |
| `chat.example.com` | `http://open-webui.ai.svc.cluster.local:8080` |
| `status.example.com` | `http://gatus.lab.svc.cluster.local:8080` |
| `git.example.com` | `http://gitea.lab.svc.cluster.local:3000` |
| `media.example.com` | `http://jellyfin.lab.svc.cluster.local:8096` |

   Names and ports come from `k8s/apps/*/service.yaml`. Replace `example.com` through the customize pass ([placeholders](../../02_customize-bootstrap/references/placeholders.md)). Your Access team domain is `YOUR_TEAM.cloudflareaccess.com`; it is not stored in the repo.
4. Keep account ID, zone ID and tunnel ID out of the repo and out of chat; only the token file is used.
5. Create the Open WebUI admin over the tailnet before mapping `chat.`.

Pause behaviour: Open WebUI and Gitea are `pause` tier and Jellyfin is `ondemand`, so while the lab is paused those hostnames reach a scaled-to-zero service. Glance, Gatus and the tunnel itself stay up.

## Verify fail-closed (owner runs these from outside the tailnet)

```bash
for h in home chat status git media; do
  curl -s -o /dev/null -w "$h %{http_code} %{redirect_url}\n" "https://$h.example.com/"
done
```

Expected for every line: `302` and a redirect URL on your Access team domain. `curl` does not follow redirects by default, which is what the Gatus canary does too (`ignore-redirect: true`). Any `200`, `401` from the app, or app content means that hostname is not gated.

What each failure looks like:

| Situation | Outcome |
|---|---|
| no token file or Secret | pod starts, cloudflared exits with an error, no tunnel, nothing public |
| token present, Access app missing for a mapped hostname | request reaches the app: status is not 302, the `access-*` canary goes red and ntfy pages after 3 failures. Remove the public hostname mapping first, then fix Access |
| tunnel down | check `kubectl -n lab get deploy cloudflared` and the tunnel status in the dashboard; the canaries test gating, not liveness |
| Access policy too broad | canaries cannot see this (they send no identity). Review the allow policy in the dashboard |

`lab status` lists the always tier including `cloudflared`; `kubectl -n lab logs deploy/cloudflared` shows connection errors (they contain no token).

## Turn it off or remove it

- Off: deleting `~/.config/homelab/cloudflared.token` alone does not stop a running tunnel. Remove the public hostnames in the dashboard, then delete the Secret (`kubectl -n lab delete secret cloudflared-token`) and restart or scale down the Deployment. Both are live changes: owner's go-ahead first. Confirm with the curl loop (it should no longer return an Access redirect for removed names).
- Remove from the repo: delete `- apps/cloudflared` from `k8s/kustomization.yaml`, delete the `cloudflare/cloudflared` entries from the `images:` block and from `PINS` in `tests/static/check-images.sh`, delete the `access-*` canaries and Glance links, then run all checks. Get the owner's approval first.
