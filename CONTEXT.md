# mithril-k3s workspace - the task stages

The flow in one line: adapt the host, make the repo yours, extend or expose it, then validate; stage 05 closes every run.

| Stage | Job |
|---|---|
| `01_adapt-host` | port to other distro, hardware, GPU; choose the hardware profile and caps |
| `02_customize-bootstrap` | replace placeholders, dry-run setup, bootstrap secrets |
| `03_k8s-app` | add or change an app within the tier and memory rules |
| `04_cloudflare-access` | optional public hostnames behind Cloudflare Access |
| `05_validate-restore` | run all checks, troubleshoot, verify backups and restores |

A typical first install runs 01 (only if not CachyOS or NVIDIA), 02, then 05. Adding an app is 03 then 05. Stage 04 is optional and also ends at 05. Stages are routed by task, not run strictly in order.

Each stage's own `CONTEXT.md` holds its inputs, process, outputs and check. Load one stage at a time.

Factory (stable, every run): `_shared/rules.md`, `_shared/repo-map.md`, `_shared/checks.md`, and each stage's `references/`.
Product (new each run): a reviewable, uncommitted diff in the working tree, plus a short report in your reply.

Status is read from the repo itself: `git status --short`, the check scripts' PASS/FAIL lines, and for a live machine `lab status`.

## Deliberate deviations from the usual ICM layout

- No `output/` folders. The product of a run is a diff to the repo (and, for live work, commands handed to the owner), not a file of its own. An empty `output/` would only be noise in a public repo.
- Stage checks name commands, not `check.md` files. The command's PASS/FAIL line is the verdict; report it verbatim.
- No per-tool pointer files (`CLAUDE.md`, `GEMINI.md`, ...) are shipped, to stay tool-neutral. Point your tool at `AGENTS.md`.
- `stages/03_k8s-app/templates/` holds copy-me YAML. It sits outside `k8s/` on purpose so nothing renders or scans it.
