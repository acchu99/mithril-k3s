# Sizing - hardware profile, CPU pinning, memory caps, IO device, k3s reserved memory

Hardware sizing is the owner's choice. The repo ships two presets in `admin/etc/homelab/profiles/`; neither is a rule. Ask the owner (or read `/etc/homelab/limits.conf` on their machine) which one they run, and what they want to keep for the host.

| Profile | For | CPU | Memory | IO | k3s `system-reserved` |
|---|---|---|---|---|---|
| `full-host` (default) | a dedicated server or any machine the owner wants to use whole, say 64 GiB / 32 cores | no pinning, no `CPUQuota` | no `MemoryHigh` / `MemoryMax` / swap cap, active profile uncapped too | no limit | `memory=2Gi` |
| `compact` | a shared 16 GiB desktop that also games | `CPUQuota=200%` | paused `MemoryHigh=3584M`, `MemoryMax=4G`, `MemorySwapMax=1G`; active `ActiveMemoryHigh=5G`, `ActiveMemoryMax=6G`; `HostReserveMiB=4096` | no limit | `memory=11Gi` |

`compact` ships `AllowedCPUs` and the IO device lines only as commented examples (`#AllowedCPUs=2-3,6-7`, `#IOReadBandwidthMax=/dev/nvme0n1 150M`), because both depend on one machine. Choose the preset at install time with `sudo ./admin/admin-setup.sh --profile full-host|compact` (or `HOMELAB_PROFILE`). It becomes `/etc/homelab/limits.conf` only if that file is absent.

Keys of `limits.conf` (each cap may be empty, `unset` or `infinity` = no cap):

```
AllowedCPUs=   CPUQuota=                         CPU pin and quota
MemoryHigh=    MemoryMax=    MemorySwapMax=      the paused profile (`lab pause`, and what a reboot restores)
ActiveMemoryHigh=  ActiveMemoryMax=              the active profile (`lab resume`), same MemorySwapMax
HostReserveMiB=1024                              RAM MemoryMax may never take from the host (min 512)
IOReadBandwidthMax=  IOWriteBandwidthMax=        '/dev/<block device> <n>[KMG]'
OLLAMA_MAX_LOADED_MODELS=  OLLAMA_KEEP_ALIVE=  PauseAboveC=  ResumeBelowC=
```

`lab-root slice paused|active` reads the paused or active keys from the validated `limits.conf`; there are no memory literals in `lab-root` or `versions.env`.

## Choose each value

- **AllowedCPUs.** `lscpu -e` lists CPU, CORE and SOCKET. Pick whole cores: both hyperthread siblings of each core you give the lab. Ids may be any CPU that is online on this machine (`/sys/devices/system/cpu/online`); there is no fixed upper id. Leave it empty to let the lab use every CPU.
- **CPUQuota.** `NN%`, from 10% up to 100% x the number of allowed CPUs (all online CPUs when `AllowedCPUs` is empty): 3200% is valid on 32 CPUs. Empty means no quota.
- **MemoryHigh / MemoryMax / MemorySwapMax / ActiveMemoryHigh / ActiveMemoryMax.** Format `<n>M`, `<n>G` or `infinity`. Enforced by `lab limits set` and `lab-root validate`: `MemoryHigh >= 1G`; `MemoryMax >= 1G` and `>= MemoryHigh`; `MemoryMax <= MemTotal - HostReserveMiB`; `MemorySwapMax <= MemTotal`. The `Active*` pair follows the same rules.
- **HostReserveMiB.** At least 512, default 1024. On a shared desktop raise it (the `compact` preset uses 4096) so games keep their RAM; on a dedicated 64 GiB machine the default lets `MemoryMax` go up to 63G.
- **IO limits.** `lsblk -d -o NAME,TYPE` names the disk; the value is `/dev/<path> <n>[KMG]` and the path must be an existing block device: `/dev/sda`, `/dev/nvme1n1`, `/dev/vda`, `/dev/mapper/...`. Partitions are accepted by the validator, but the kernel throttles whole disks, so give the disk.
- **k3s reserved memory.** Per profile, in `admin/versions.env` (`K3S_SYSTEM_RESERVED_FULL_HOST`, `K3S_SYSTEM_RESERVED_COMPACT`), rendered into `/etc/rancher/k3s/config.yaml` by `admin-setup.sh` (the repo file holds `@SYSTEM_RESERVED@`). Allocatable memory for pods is roughly `MemTotal - system-reserved`: 15 GiB - 11 GiB, about 4 GiB, on a 16 GiB `compact` host. The kubelet cannot see Ollama's models, so on `full-host` reserve the OS plus the models you load (the default is 2Gi). Pick it so allocatable covers the requests of the apps you run plus a spare.
- **Thermal.** `PauseAboveC <= 95` and `PauseAboveC >= ResumeBelowC + 5`.
- **Ollama.** `OLLAMA_MAX_LOADED_MODELS` is 1 or 2; `OLLAMA_KEEP_ALIVE` is `-1`, `0` or `N[smh]`.

## The memory budget the manifests are checked against

`tests/static/check-manifests.sh` check 6 sums container requests and limits per tier (`replicas: 0` workloads count as 1; initContainers excluded; `manual` tier excluded). The ceiling depends on the hardware choice and the script prints `6 memory budget mode: ...`:

| Mode | How to run | What is enforced |
|---|---|---|
| default (`full-host`) | `tests/static/check-manifests.sh` | nothing but internal consistency (a container's memory request <= its limit); the totals are printed |
| `compact` | `HOMELAB_PROFILE=compact tests/static/check-manifests.sh` | always-tier requests <= 1024 Mi; always-tier limits <= 3584 Mi (the paused `MemoryHigh`); requests of always + pause + ondemand <= 3584 Mi (allocatable about 4 Gi, 512 Mi spare); their limits <= 6144 Mi (the active `MemoryMax` of 6G) |
| explicit | `HOMELAB_MEM_BUDGET_MI=<MiB> tests/static/check-manifests.sh` | limits of always + pause + ondemand <= that ceiling (it replaces 6144 when combined with `compact`) |

`lab mem` measures the idle working set against `MEM_LIMIT_MIB` in `bin/lab.py` (2800 by default; set `LAB_MEM_LIMIT_MIB` to match your hardware).

## Edit these together (a sizing change touches all of them)

| Change | Files |
|---|---|
| a preset's values | `admin/etc/homelab/profiles/<name>.conf`; `limits.conf.default` must stay byte-equal to `full-host.conf` (`check-admin.sh` compares them) |
| reserved memory | `K3S_SYSTEM_RESERVED_*` in `admin/versions.env` (the config.yaml template needs no edit) |
| compact budget thresholds | `tests/static/check-manifests.sh` check 6: `1024`, `3584`, `3584`, `6144`, and the compact preset values above |
| a new limits key or rule | `validate_limits` in `bin/lab.py`, `validate_one` in `admin/libexec/lab-root`, both profile files if the key is required, `tests/unit/test_limits.py`, `tests/unit/test_labroot.py` |
| docs | README "Hardware profiles" and "Things to know" |

If the owner's budget has more headroom, you may raise per-app limits in stage 03; never raise a ceiling just to make a new app pass a check you were told to keep (ask which budget applies).

## Already-installed hosts

`admin-setup.sh` step 4 installs `/etc/homelab/limits.conf` only if it is absent ("limits.conf exists (kept)"). Editing a preset does not change a live host. On the machine use `lab limits set KEY VALUE --persist` (slice keys without `--persist` change runtime only; the `Active*`, `HostReserveMiB`, Ollama and thermal keys require `--persist`). `lab limits set MemoryMax infinity` removes a cap. `lab limits` shows configured vs live vs usage. A `limits.conf` written before profiles existed has no `ActiveMemoryHigh` / `ActiveMemoryMax`: add them (or `lab resume` leaves memory uncapped).
