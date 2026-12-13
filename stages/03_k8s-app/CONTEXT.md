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
3. Compute the memory cost first. Read the current totals printed by `tests/static/check-manifests.sh` (`req/lim always X/Y Mi, all non-manual up X/Y Mi`) and confirm your container limits fit under the caps (6144 Mi of limits across always + pause + ondemand; see the rules file). If they do not fit, shrink the app, make it `manual` or `ondemand`, or tell the owner; never raise the cap to fit.
4. Copy `templates/*` to `k8s/apps/<app>/`, fill the `__PLACEHOLDERS__`, and follow `references/add-app-checklist.md` for every other file the app touches (kustomization, image pin, host data dir, secrets, backups, Gatus, serve port).
5. Resolve the image digest from the registry (see `references/image-pins.md`) and add it in both places the pin lives. Never invent or copy a digest.
6. Run the checks in `../../_shared/checks.md`; read each `FAIL <check number> ...` line against `references/manifest-rules.md`.

## Outputs
- `k8s/apps/<app>/` plus the edits the checklist lists, uncommitted.
- A report: tier chosen and why, the new totals from check 6, every file touched, and what the owner must do on the machine (`lab apply`, `lab bootstrap` for new secrets, `sudo ./admin/admin-setup.sh` for new host dirs or serve ports, all after `--dry-run`).

## Check
All five commands in `_shared/checks.md` pass, in particular `tests/static/check-manifests.sh` (checks 1-16) and `tests/static/check-images.sh`; and `git diff` contains no secret value and no digest you did not resolve from the registry.
