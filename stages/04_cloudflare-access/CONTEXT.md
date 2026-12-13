# 04_cloudflare-access - optional public hostnames behind Cloudflare Access

One job: publish a short allowlist of apps through Cloudflare Tunnel with Cloudflare Access in front of every hostname, and prove it fails closed. Skip the whole stage if tailnet-only is enough.

## Inputs
- Working (this run): the hostnames to publish and the app behind each; the owner's Cloudflare domain; confirmation that the owner will create the tunnel, the Access applications and the token file themselves.
- Reference (every run): `../../_shared/rules.md`
- Reference (every run): `references/tunnel-and-access.md`
- Reference (as needed): `../03_k8s-app/references/image-pins.md` (to bump or remove the cloudflared image pin)

Do NOT load: other stages, any Cloudflare account detail you were not given. Never ask for, read or store the tunnel token, account ID, zone ID or tunnel ID.

## Process
1. If the owner has not created the tunnel and the Access applications yet, stop and hand over the steps in `references/tunnel-and-access.md`. Order matters: the Access application with an allow policy exists before the public hostname is mapped.
2. Confirm the Open WebUI admin account was created over the tailnet before `chat.` is mapped (the first sign-up becomes admin).
3. The token goes in `~/.config/homelab/cloudflared.token` (0600, owned by the owner, regular file, at most 4096 bytes), typed at a hidden prompt, then `lab bootstrap --dry-run`, then `lab bootstrap`. You never see it.
4. For each hostname, make sure a Gatus canary exists in `k8s/apps/gatus/config.yaml` that expects `[STATUS] == 302` with `ignore-redirect: true` (the five shipped ones are `access-home`, `access-chat`, `access-status`, `access-git`, `access-media`). Add one per new hostname; remove the canary when the hostname is removed. Update Glance links if needed.
5. Run the checks in `../../_shared/checks.md`, the memory budget in the owner's mode (default, `HOMELAB_PROFILE=compact` or `HOMELAB_MEM_BUDGET_MI`; ask which). The tunnel Deployment itself is already in the manifests and must stay inside the `always`-tier rules (it contributes 32 Mi requests and 128 Mi limits to the always tier).
6. Hand the owner the fail-closed verification commands from the reference and ask for the output; do not run them against the owner's domain yourself unless they asked you to.

## Outputs
- Uncommitted edits to `k8s/apps/gatus/config.yaml` (canaries), `k8s/apps/glance/glance.yml` (links) and, only when removing the feature, `k8s/kustomization.yaml` plus `tests/static/check-images.sh`.
- A report listing each hostname, its backing service address, and the verification the owner ran or still has to run.

## Check
All five commands in `_shared/checks.md` pass; for each hostname an unauthenticated request from outside the tailnet returns `302` to the owner's Access login (command in the reference), and the matching `access-*` canary is green in Gatus. A hostname that returns 200 is not gated: stop and tell the owner to remove the public hostname mapping until Access is in place.
