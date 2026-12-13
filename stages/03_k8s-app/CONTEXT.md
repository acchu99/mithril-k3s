# 03_k8s-app - add or change an app safely

One job: add a Kubernetes app (or change one) so it passes every static check, fits the memory budget, pauses and resumes correctly, and has a pinned image.

## Inputs
- Working (this run): the app (upstream image name and tag, ports, health path, data directory, secrets it needs, who may reach it).
- Reference (every run): `../../_shared/rules.md`
- Reference (every run): `references/manifest-rules.md`
- Reference (every run): `references/image-pins.md`
- Reference (every run): `references/add-app-checklist.md`
- Example (copy, then edit): `templates/deployment.yaml`, `templates/service.yaml`, `templates/kustomization.yaml`
- Example (real, similar): `../../k8s/apps/ntfy/` (always tier, hostPath, ConfigMap), `../../k8s/apps/gitea/` (pause tier)

Do NOT load: all of `k8s/apps/`; open only the app being changed and one similar app. Do not load the other stages.

## Process
1. If the image, its health endpoint, its UID or its data path is unknown, stop and ask. Do not guess a digest.
2. Choose the tier with the table in `references/manifest-rules.md`: `always`, `pause`, `ondemand` or `manual`. Default for a new optional app is `pause` (stopped by `lab pause`) or `manual` (staged at `replicas: 0`).
3. Find the owner's memory budget first; do not assume one. Ask which hardware profile they run (or read `/etc/homelab/limits.conf` on their machine): on a **compact** profile (shared 16 GiB desktop) the app must fit the 6144 MiB budget, checked with `HOMELAB_PROFILE=compact tests/static/check-manifests.sh`; on the default **full-host** profile nothing is capped, so ask for a ceiling they want (or pick one together) and check with `HOMELAB_MEM_BUDGET_MI=<MiB> tests/static/check-manifests.sh`, or just read the totals the default run prints. Compute the cost against that: read `req/lim always X/Y Mi, all non-manual up X/Y Mi` from the script's output and confirm your container limits fit (see the rules file). If they do not fit the owner's budget, shrink the app, make it `manual` or `ondemand`, or tell the owner; changing the owner's budget is their decision, never a way to make a check pass.
4. Copy `templates/*` to `k8s/apps/<app>/`, fill the `__PLACEHOLDERS__`, and follow `references/add-app-checklist.md` for every other file the app touches (kustomization, image pin, host data dir, secrets, backups, Gatus, serve port).
5. Resolve the image digest from the registry (see `references/image-pins.md`) and add it in both places the pin lives. Never invent or copy a digest.
6. Run the checks in `../../_shared/checks.md`; read each `FAIL <check number> ...` line against `references/manifest-rules.md`.

## Outputs
- `k8s/apps/<app>/` plus the edits the checklist lists, uncommitted.
- A report: tier chosen and why, the budget mode used (the `6 memory budget mode:` line) and the new totals from check 6, every file touched, and what the owner must do on the machine (`lab apply`, `lab bootstrap` for new secrets, `sudo ./admin/admin-setup.sh` for new host dirs or serve ports, all after `--dry-run`).

## Check
All the commands in `_shared/checks.md` pass, in particular `tests/static/check-manifests.sh` (checks 1-16) in the owner's budget mode (default, `HOMELAB_PROFILE=compact`, or `HOMELAB_MEM_BUDGET_MI`) and `tests/static/check-images.sh`; and `git diff` contains no secret value and no digest you did not resolve from the registry.
