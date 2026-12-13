# Image pins - one home, two mirrors, never by hand

Every container and initContainer image renders as `name:tag@sha256:<64 hex>`. The pin lives in exactly one place; one script mirrors it for verification.

| Place | Role |
|---|---|
| `k8s/kustomization.yaml` `images:` block | the single home: `name`, `newTag`, `digest` per image |
| `k8s/apps/<app>/*.yaml` | name the image with no tag and no digest: `image: ghcr.io/org/app` |
| `tests/static/check-images.sh` `PINS` dict | the verified table (18 entries now); must equal the `images:` block exactly |
| `renovate.json` | bumps `newTag` and `digest` together (kustomize manager, weekly, grouped, never automerged) |

`check-images.sh` fails when: an image is not `name:tag@sha256:<64hex>`; a rendered name is not in `PINS`; tag or digest differs from `PINS`; a `PINS` entry is never rendered; the `images:` block differs from `PINS` (names, tags, digests, count); any `.yaml`/`.yml` under `k8s/` other than `kustomization.yaml` has its own `image: ...@sha256:` line.

## Add a new image

1. Pick an exact release tag. No `latest`, no floating major tag.
2. Resolve the digest of the multi-arch index (manifest list) from the registry, so any node architecture pulls the right image. Any of these prints it:
   - `crane digest <name>:<tag>`
   - `docker buildx imagetools inspect <name>:<tag>` (use the top-level `Digest:`)
   - `skopeo inspect --raw docker://<name>:<tag> | sha256sum`
   Record the date you resolved it in the comment style of `k8s/kustomization.yaml`. Never copy a digest from a chat, a forum or your memory.
3. Append to the `images:` block, keeping one comment line saying what it is for:

   ```yaml
   - name: ghcr.io/org/app
     newTag: 1.2.3
     digest: sha256:<64 hex>
   ```

   Quote numeric-looking tags (`newTag: "12.4"`).
4. Add the same `(tag, digest)` to `PINS` in `tests/static/check-images.sh` under the same `name`, and update the count in its header comment.
5. Run `tests/static/check-images.sh` and `tests/static/check-manifests.sh`.

## Bump or remove an image

- Bump: change `newTag` and `digest` together in `kustomization.yaml`, copy both verbatim into `PINS`. A Renovate pull request edits only `kustomization.yaml`, so `check-images.sh` fails until `PINS` is updated in the same change.
- Remove an app: delete its `- apps/<app>` resource line, its `images:` entry and its `PINS` entry; otherwise the check reports `verified pin never rendered`.
- Pods keep the old image until the owner runs `lab apply` and the Deployment restarts (Recreate strategy).

## Other pins (not images)

`admin/versions.env`: `K3S_VERSION`, `K3S_INSTALL_SH_SHA256`, `K3S_BIN_SHA256` (update all three together, checksums from the release), `OLLAMA_UPSTREAM_VERSION`/`OLLAMA_UPSTREAM_SHA256`. `bin/install-userland.sh`: `BESZEL_VERSION` (downloaded agent is sha256-verified against the release checksums file). Distro packages are not pinnable; setup records installed versions in `/var/lib/homelab/setup-state`.
