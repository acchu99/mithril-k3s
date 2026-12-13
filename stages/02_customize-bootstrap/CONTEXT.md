# 02_customize-bootstrap - make it yours, install it, create secrets

One job: replace the placeholders for one owner's fork, then walk the owner through the install and bootstrap sequence with a dry run before every real step.

## Inputs
- Working (this run): the owner's values: Linux login, tailnet MagicDNS name, Tailscale IPv4, domain (only if using Cloudflare), GitHub user or org, IANA timezone, and the hardware profile (`full-host` = no caps, the default, or `compact` = shared 16 GiB desktop; the owner may also want their own CPU/memory/IO caps, see stage 01).
- Reference (every run): `../../_shared/rules.md`
- Reference (every run): `references/placeholders.md`
- Reference (every run): `references/install-flow.md`
- Reference (as needed): `../../README.md` (sections 2 to 6 are the human version of this stage)

Do NOT load: `k8s/` manifests beyond the files `git grep` reports, other stages.

## Process
1. If any owner value is missing, stop and ask. Never guess a tailnet name or IP, and never read them from another repo or from a real machine's captured output. Ask for the hardware profile too: how much RAM and how many cores the machine has, whether it is shared with a desktop or games, and how much the lab may use. Do not assume a size.
2. Work in the owner's fork or a branch, never in the shared upstream tree (rules.md section 3). Do the replacement with the pass in `references/placeholders.md`, which must exclude `README.md` and this workspace.
3. Review what is left with the `git grep` in `references/placeholders.md`. Leave the "do not replace" values alone.
4. Run the checks in `../../_shared/checks.md`, the memory-budget check in the owner's mode (default, `HOMELAB_PROFILE=compact`, or `HOMELAB_MEM_BUDGET_MI`). The static checks assert some placeholder-derived values (timezone, ClusterIPs), and the replacement pass rewrites them consistently; a failure here means a partial replacement.
5. Hand over the install sequence from `references/install-flow.md`, one block at a time. Each block that changes the machine is shown first with its `--dry-run` form. You run only what the owner has approved on a machine you can reach.
6. Remind the owner what is theirs alone: the restic password copy, the Vaultwarden first account, the Open WebUI admin account, and Tailscale HTTPS certificates.

## Outputs
- Uncommitted placeholder replacements in the owner's fork. No secret value in any diff.
- The install transcript summary: which blocks were dry-run, which were run, PASS/WARN/FAIL lines from `admin-setup.sh`, and `lab status` output, with secrets redacted.

## Check
`git grep -nE 'YOUR_|tailnet\.ts\.net|example\.com' -- . ':!README.md' ':!AGENTS.md' ':!CONTEXT.md' ':!stages' ':!_shared'` shows only intentional leftovers (`example.com` when not using Cloudflare, `YOUR_TEAM` text); all five commands in `_shared/checks.md` pass; `git status --short` lists no file from `~/.config/homelab` or any `*.token`, `*.pass`, `*.env` secret.
