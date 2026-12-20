#!/usr/bin/env bash
# Static check: every container and initContainer image that `kubectl kustomize k8s` renders is pinned as
# name:tag@sha256:<64 hex>, and every (name, tag, digest) is exactly one of the 20 verified pins below (copied
# verbatim from the Phases 2-4 image-digests table, resolved 2026-12-12 from the live registries).
# Also: the images: list in k8s/kustomization.yaml is exactly that table,
# every pin is used, and no manifest under k8s/ carries a digest of its own (kustomization.yaml is the one home).
# Set HOMELAB_DIGESTS_MD=/path/to/image-digests.md to also compare the table here against that file.
# Needs kubectl (or kustomize) and python3 (stdlib only). Runs anywhere.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

if command -v kubectl >/dev/null 2>&1; then render=(kubectl kustomize k8s)
elif command -v kustomize >/dev/null 2>&1; then render=(kustomize build k8s)
else echo "FAIL no kubectl or kustomize installed"; exit 1; fi
out=$(mktemp); trap 'rm -f "$out"' EXIT
"${render[@]}" >"$out" || { echo "FAIL kustomize render"; exit 1; }

python3 -I - "$out" k8s/kustomization.yaml "${HOMELAB_DIGESTS_MD:-}" <<'PY'
import os, re, sys
render, kfile, md = sys.argv[1], sys.argv[2], sys.argv[3]
PINS = {
    "glanceapp/glance": ("v0.8.8", "sha256:4d7445bc7971836858ffddee5d7501f1efbabb6e694a45b1dde1a789bb1943bb"),
    "ghcr.io/open-webui/open-webui": ("v0.14.0-slim", "sha256:a1f53f3eef2c36ea9881940691eeed6a99fea48288485b78a8d3eba860814a1e"),
    "henrygd/beszel": ("0.21.2", "sha256:b0be90bd4aee2993fde763032a5098ce4386fba43cfe5031ec017b8d9e8c97a2"),
    "twinproduction/gatus": ("v5.38.0", "sha256:085ed63da963728965d00a3c78aa6167e3bf135218485b893201758e079e8415"),
    "binwiederhier/ntfy": ("v2.38.4", "sha256:921f9adcb8687d2e72904519b572f7dafdcba51fc37984d0df5466c88ec15559"),
    "python": ("3.12.16-alpine", "sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc"),
    "ghcr.io/headlamp-k8s/headlamp": ("v0.46.0", "sha256:8a0ef97527544baa2b35825940ddf4db6e2d09c30cd5aa31fd269ff604cc8b75"),
    "postgres": ("17.12-alpine", "sha256:69bacad2d537e24ac7f3e54cf875c3f0c2e8a985a40db3f63d27ab777748cd67"),
    "gitea/gitea": ("1.27.3-rootless", "sha256:1c17ecaead42eb3b5391553d8708103a4beb0e86edf5b9ebc1eb269c318845f2"),
    "authelia/authelia": ("4.39.28", "sha256:bd97cff4fcbf715b5ff1f9ae286afbe6033afce385302520b0368122d43a6f54"),
    "caddy": ("2.11.9-alpine", "sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0"),
    "vaultwarden/server": ("1.37.5-alpine", "sha256:bbe684a02d6b0db54256ff88eac9754f4519284a7b26314afc241fd7d0918191"),
    "prom/prometheus": ("v3.17.0", "sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c"),
    "grafana/grafana": ("13.3.3", "sha256:0446304a3080a17bd1a795e37471547791d04ca3a72f40279013202e04a61e64"),
    "jellyfin/jellyfin": ("12.4", "sha256:fea863d0cd9ec445985d9c75fc6ed64e38a1d2766cf0c250a33d553f4fc1b771"),
    "ghcr.io/immich-app/immich-server": ("v3.4.2", "sha256:fc880c1bf665b4aab1e74c15e56ab871225989cd546536e6b77e771869af06bd"),
    "ghcr.io/immich-app/postgres": ("14-vectorchord0.4.3-pgvectors0.2.0", "sha256:bcf63357191b76a916ae5eb93464d65c07511da41e3bf7a8416db519b40b1c23"),
    "valkey/valkey": ("9.2.2", "sha256:1789cb9924bde095461d6d1f4543deefa5929aaff7808a86f4b8f0f275a60b91"),
    "filebrowser/filebrowser": ("v2.63.23", "sha256:a469ea076d4a1b4b1d86a41d130f2f536cd9da996a2b1fb39c0d7635f9d89b9a"),
    "cloudflare/cloudflared": ("2026.12.0", "sha256:cfe98613e211b393c5dd7dfd7adc4d302a16d87d7601b5f193edf343cc1e0254"),
}
bad = []
# 1 every rendered image line (containers and initContainers, "image:" or "- image:")
imgs = re.findall(r"^\s*(?:-\s+)?image:\s*['\"]?([^\s'\"]+)", open(render).read(), re.M)
if not imgs: bad.append("no image: lines rendered")
used = set()
for img in imgs:
    m = re.fullmatch(r"(.+):([^:@/]+)@(sha256:[0-9a-f]{64})", img)
    if not m:
        bad.append(f"not name:tag@sha256:<64hex>: {img}"); continue
    name, tag, dig = m.groups()
    if name not in PINS: bad.append(f"image not in the verified table: {name}"); continue
    if (tag, dig) != PINS[name]: bad.append(f"{name}: rendered {tag}@{dig}, verified {PINS[name][0]}@{PINS[name][1]}")
    used.add(name)
for n in sorted(set(PINS) - used): bad.append(f"verified pin never rendered: {n}")
# 2 the images: block of k8s/kustomization.yaml is exactly the table
k = open(kfile).read()
blk = k[k.index("\nimages:\n"):]
ents = re.findall(r"-\s+name:\s*(\S+)\s*\n\s+newTag:\s*['\"]?([^\s'\"]+)['\"]?\s*\n\s+digest:\s*(\S+)", blk)
if dict((n, (t, d)) for n, t, d in ents) != PINS or len(ents) != len(PINS):
    bad.append(f"k8s/kustomization.yaml images: ({len(ents)} entries) differs from the verified table ({len(PINS)})")
# 3 no digest or second tag source anywhere else under k8s/
for root, _, files in os.walk("k8s"):
    for f in files:
        p = os.path.join(root, f)
        if p == kfile or not f.endswith((".yaml", ".yml")): continue
        for ln in open(p):
            if re.search(r"^\s*(?:-\s+)?image:.*@sha256:", ln): bad.append(f"{p}: digest outside kustomization.yaml")
# 4 optional: the spec table itself
if md:
    rows = re.findall(r"^\|\s*([^|\s]+)\s*\|\s*([^|\s]+)\s*\|\s*(sha256:[0-9a-f]{64})\s*\|", open(md).read(), re.M)
    if dict((n, (t, d)) for n, t, d in rows) != PINS: bad.append(f"table differs from {md}")
    else: print(f"PASS table == {md} ({len(rows)} rows)")
for b in bad: print("FAIL", b)
print(f"{'FAIL' if bad else 'PASS'} images: {len(imgs)} rendered image refs, {len(used)}/{len(PINS)} verified pins, all name:tag@sha256")
sys.exit(1 if bad else 0)
PY
