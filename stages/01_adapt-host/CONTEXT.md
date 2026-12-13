# 01_adapt-host - port to other distro, CPU, disk, GPU

One job: change the host-specific parts of the repo so `admin/admin-setup.sh` and the caps fit the owner's machine when it is not CachyOS with an NVIDIA GPU, and pick the hardware profile (`full-host` or `compact`) that matches how they want to share it. Cores, RAM and caps are the owner's choice, including "no caps"; do not assume them.

## Inputs
- Working (this run): the owner's host facts (see Process step 1), and the target distro name and version.
- Reference (every run): `../../_shared/rules.md`
- Reference (every run): `references/porting-map.md`
- Reference (every run): `references/sizing.md`
- Reference (as needed): `references/ollama-backends.md`

Do NOT load: `k8s/` manifests, the other stages, the whole of `admin/admin-setup.sh` at once (read the steps named in porting-map).

## Process
1. If host facts are missing, stop and ask the owner to run, on the target machine, and paste back: `cat /etc/os-release`, `lscpu -e`, `lsblk -d -o NAME,TYPE,SIZE`, `findmnt /srv`, `free -b`, `stat -fc %T /sys/fs/cgroup`, `nvidia-smi -L` (or `lspci -k | grep -A3 -Ei 'vga|3d'`), `ls /sys/class/hwmon/*/name`, `command -v ufw nft nmcli tailscale`.
2. Classify each gap using the table in `references/porting-map.md`. For a distro that is not Arch-based, say plainly that this is a porting job and list the steps you will change; do not claim support you cannot test.
3. Ask the owner how the machine is used (dedicated, or shared with a desktop and games) and how much of it the lab may take, then choose the profile and values with `references/sizing.md`: `full-host` (uncapped, default), `compact` (shared 16 GiB desktop), or their own numbers via `lab limits set`. Edit every file that table lists together, never one.
4. Choose the Ollama backend with `references/ollama-backends.md`; default stays `OLLAMA_BACKEND=vulkan` in `admin/versions.env`.
5. Keep changes minimal and guarded: prefer a clearly named variable or a `case` on the package manager over deleting the CachyOS path.
6. Run the checks in `../../_shared/checks.md`, then `./admin/admin-setup.sh --dry-run`. Remember the dry-run skips the real preflight, so list what the owner must confirm on the machine (OS gate, GPU, `pacman -Si` or its replacement, free ports 6443 and 11434).

## Outputs
- Uncommitted edits to `admin/admin-setup.sh`, `admin/versions.env`, `admin/etc/homelab/profiles/*.conf` (and the equal `limits.conf.default`), `admin/libexec/lab-root`, `bin/lab.py`, and the matching static checks, as the sizing and porting tables require. `homelab.slice` and the k3s `config.yaml` template normally need no edit: caps come from `limits.conf`, `system-reserved` from `versions.env`.
- A report: what was changed, what stays untested on the target, and the exact first commands for the owner (`sudo ./admin/admin-setup.sh --dry-run`, then the real run).

## Check
`tests/static/check-admin.sh` passes (it asserts both profiles are consistent with `lab-root`, `homelab.slice` and `versions.env`), `tests/static/check-manifests.sh` check 6 passes in the owner's budget mode (default, `HOMELAB_PROFILE=compact`, or `HOMELAB_MEM_BUDGET_MI=<their ceiling>`), `python3 -m pytest -q tests/unit` passes, and `./admin/admin-setup.sh --dry-run --profile <chosen>` exits 0. Anything only verifiable on the target hardware is listed in the report as unverified.
