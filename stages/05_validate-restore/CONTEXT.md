# 05_validate-restore - checks, troubleshooting, backups, restores

One job: prove a change is sound (all checks), diagnose a misbehaving lab with read-only commands first, and verify that backups really restore. Every other stage ends here.

## Inputs
- Working (this run): the diff under review (`git diff`, `git status --short`), or the symptom the owner reports, or the backup question.
- Reference (every run): `../../_shared/rules.md`
- Reference (every run): `../../_shared/checks.md`
- Reference (as needed): `references/troubleshooting.md`
- Reference (as needed): `references/backup-restore.md`

Do NOT load: stage 01 to 04 references unless a failure points to one (for example check 6 failures go to `../03_k8s-app/references/manifest-rules.md`).

## Process
1. Validation. Run, from the repo root, the commands in `_shared/checks.md`: `kubectl kustomize k8s >/dev/null`, `tests/static/check-manifests.sh` (default mode, and again in the owner's budget mode: `HOMELAB_PROFILE=compact` for a shared 16 GiB desktop, or `HOMELAB_MEM_BUDGET_MI=<MiB>` for a ceiling they chose; ask if you do not know), `tests/static/check-images.sh`, `tests/static/check-admin.sh`, `python3 -m pytest -q tests/unit`, the `bash -n` plus `shellcheck -S warning -x` loop, and `python3 -I _tools/links.py`. Quote every `FAIL` line and the `6 memory budget mode:` line. A skipped tool is reported as skipped, not as passed.
2. Troubleshooting. If a check fails, map the check number to its cause with `references/troubleshooting.md` and fix the change, not the check. If the symptom is on a live machine, ask the owner to run the read-only commands in that file (`lab status`, `lab urls`, `lab limits`, `journalctl ...`) and paste the output; you do not run mutating commands (rules.md section 2).
3. Backup and restore. Use `references/backup-restore.md`. Verifying means reading the latest backup and restore-verify results first (ntfy messages, `journalctl -u homelab-backup`, `journalctl -u homelab-restore-verify`), and only on the owner's say-so starting a run or a scratch restore.
4. Report: command, result and the exact failing line for each check; what you could not run; what only the owner can confirm on the machine.

## Outputs
- A validation report in your reply: each command (and each budget mode run) with PASS, FAIL (with the line) or SKIPPED (with the missing tool).
- Fixes to the working tree for failures that belong to the change. Never an edit that only silences a check.

## Check
Done means: every command in `_shared/checks.md` printed PASS (or its tool was reported missing), `git status --short` shows only intended files, `git diff` contains no secret, and for backup work the latest restore-verify run is `passed` with a snapshot under 72 hours old.
