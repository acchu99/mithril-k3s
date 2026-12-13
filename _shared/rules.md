# Rules for agents - what you must not do, and why

Applies to every stage. The one-line versions are in [AGENTS.md](../AGENTS.md).

## 1. Never commit secrets

- Secrets are generated on the owner's machine by `lab bootstrap` into `~/.config/homelab/` (0600 files) and into Kubernetes Secrets. They never enter the repo.
- Never paste, print, log or commit: anything from `~/.config/homelab`, `credentials.env`, `*.token`, `*.pass`, `*.key`, `*.pem`, kubeconfigs, the restic password (`restic.pass`), a Cloudflare tunnel token, Tailscale auth keys.
- `.gitignore` already blocks those names. Do not add exceptions, and do not rely on it alone: read `git diff` before any commit.
- Manifests: a `Secret` object must carry no `data` or `stringData` (check 5), and secret-looking env vars (`*PASSWORD`, `*PASSWD`, `*SECRET`, `*TOKEN`, `*_KEY`) must use `valueFrom: secretKeyRef`, never `value` (check 13). New secrets are created by a step in `lab bootstrap` in `bin/lab.py`, not by a YAML file.
- Account IDs, zone IDs, tunnel IDs, tailnet names and IPs of a real machine are private too. Use the repo's placeholders in anything you add (see [placeholders](../stages/02_customize-bootstrap/references/placeholders.md)).

## 2. Never touch a live machine without `--dry-run` first

- Read-only and safe: `lab status`, `lab urls`, `lab limits`, `kubectl get ...`, `journalctl`, the check scripts, `./admin/admin-setup.sh --dry-run`, `lab bootstrap --dry-run`.
- Mutating, needs the owner's explicit go-ahead for each real run, after a dry run was shown: `sudo ./admin/admin-setup.sh`, `sudo ./admin/admin-undo.sh`, `lab bootstrap`, `lab apply`, `lab pause|resume|off|on|up|down`, `lab limits set`, `kubectl apply|delete|scale|rollout`, `systemctl start|stop|enable` of homelab units, anything that writes under `/etc`, `/srv` or `~/.config/homelab`.
- `admin/admin-setup.sh --dry-run` only prints "would" lines and skips the real preflight (OS, GPU, `pacman -Si`, ports). A clean dry-run does not prove the host is supported.
- If you have no shell on the target machine, do not guess. Give the owner the exact commands and what to paste back.

## 3. Git hygiene

- Work on a branch. Never force-push, never `--no-verify`, never rewrite published history, never push to the default branch.
- Do not commit or push unless the owner asks. Leave changes in the working tree.
- Never edit a pinned digest by hand to "fix" a check. Renovate bumps `tag` and `digest` together; a new image gets a digest resolved from the registry (see [image pins](../stages/03_k8s-app/references/image-pins.md)).
- Do not replace the placeholders (`YOUR_USER`, `homelab.tailnet.ts.net`, `example.com`, ...) in the shared upstream tree. Replacement is for the owner's own fork.

## 4. Do not weaken checks

- The static checks encode the design (tiers, hardening, ClusterIPs, sudoers without wildcards, and the memory budget of the profile in use). If one fails, fix the change.
- Hardware sizing is the owner's choice, not a rule of the repo: `full-host` (the default) caps nothing and `check-manifests.sh` then only reports the memory totals; `compact` (`HOMELAB_PROFILE=compact`) keeps the 16 GiB shared-desktop budget of 6144 MiB; an owner can set their own ceiling with `HOMELAB_MEM_BUDGET_MI`. Find out which one applies (ask, or read `/etc/homelab/limits.conf`); never assume a machine, and never raise a ceiling just to make a check pass.
- If a check or a limit truly must change, change the number, the code that uses it, the check and the docs together, and say why in your report. Loosening the validators in `lab-root` / `lab.py` is the same: they keep every value pattern-checked, because `lab-root` runs as root.
- NetworkPolicy is not enforced (`disable-network-policy: true`). Never describe the cluster as segmented or add policies and claim isolation.
- The sudoers file `admin/etc/sudoers.d/50-homelab` must stay wildcard-free with fixed arguments. Never widen it.

## 5. Finish properly

- Run every command in [checks.md](checks.md). If a tool is missing (PyYAML, shellcheck, kubectl), say which checks were skipped; a skipped check is not a pass.
- Report what you changed, which checks passed, which failed or were skipped, and what only the owner can verify on the real machine.
- Keep everything you add generic: no real hostnames, tailnet names, IPs, usernames, emails or device names.
