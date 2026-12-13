# Security policy

## Reporting a vulnerability

Please report vulnerabilities **privately**. Do not open a public issue or pull request for them.

Use GitHub's private vulnerability reporting: open the repository's **Security** tab, choose **Report a vulnerability**, and fill in the advisory form. Only the maintainers can see it.

Please include:

- what is affected (file, script, manifest or setting) and the version or commit you tested;
- steps to reproduce, or a proof of concept;
- the impact as you see it (for example privilege escalation through `lab-root`, a secret exposed to the LAN, a bypass of the firewall table or Authelia);
- any suggested fix.

## What to expect

- an acknowledgement within 7 days;
- an assessment and a plan or fix timeline within 30 days;
- credit in the advisory if you want it, once a fix is released.

This is a volunteer-maintained project, so these are targets rather than guarantees.

## Secrets

Never commit secrets, tokens, passwords, kubeconfigs or private keys, including in issues, pull requests and logs. Secrets are generated on your machine by `lab bootstrap` and live under `~/.config/homelab` (mode 0600). If you find a real secret in this repository or its history, report it privately as above and rotate it.
