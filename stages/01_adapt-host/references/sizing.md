# Sizing - CPU pinning, memory caps, IO device, k3s reserved memory

Shipped defaults (`admin/etc/homelab/limits.conf.default`), tuned for a 4-core / 8-thread CPU, 16 GB RAM, one NVMe disk:

```
AllowedCPUs=2-3,6-7          CPUQuota=200%
MemoryHigh=3584M             MemoryMax=4G            MemorySwapMax=1G
IOReadBandwidthMax=/dev/nvme0n1 150M      IOWriteBandwidthMax=/dev/nvme0n1 75M
OLLAMA_MAX_LOADED_MODELS=1   OLLAMA_KEEP_ALIVE=5m
PauseAboveC=90               ResumeBelowC=80
```

Slice profiles: **paused** = the three memory values above (also what a reboot restores); **active** = `MemoryHigh=5G MemoryMax=6G` (`SLICE_ACTIVE_MEMORY_HIGH/MAX` in `admin/versions.env`), applied at runtime by `lab resume` through `lab-root slice active`.

## Choose each value

- **AllowedCPUs.** `lscpu -e` lists CPU, CORE and SOCKET. Pick whole cores: both hyperthread siblings of each core you give the lab (shipped: CPUs 2-3 and 6-7, the hyperthread siblings of two cores on that CPU's numbering). Leave the rest to the desktop and games. Ids must be online and, as shipped, within 0-7 (see [porting map](porting-map.md)).
- **CPUQuota.** `NN%` or `NNN%`, from 10% to 100% x the number of allowed CPUs. Shipped 200% on 4 CPUs.
- **MemoryHigh / MemoryMax / MemorySwapMax.** Format `<n>M` or `<n>G`. Rules enforced by `lab limits set` and `lab-root validate`: `MemoryHigh >= 1G`; `MemoryMax >= MemoryHigh`; `MemoryMax <= MemTotal - 4 GiB`; `MemorySwapMax <= 4G`. Gaming-safe paused values should leave most RAM to the host.
- **IO limits.** `lsblk -d -o NAME,TYPE` gives the whole disk; value is `/dev/<disk> <n>M`; the device must exist. Partitions (`nvme0n1p2`) are rejected.
- **k3s reserved memory.** `system-reserved=memory=11Gi` in `admin/etc/rancher/k3s/config.yaml` (`kubelet-arg`). Allocatable memory for pods is roughly `MemTotal - system-reserved`: 15 GiB - 11 GiB, about 4 GiB, on the 16 GB reference. Pick the reservation so allocatable is at least the requests budget below plus a spare.
- **Thermal.** `PauseAboveC <= 95` and `PauseAboveC >= ResumeBelowC + 5`.
- **Ollama.** `OLLAMA_MAX_LOADED_MODELS` is 1 or 2; `OLLAMA_KEEP_ALIVE` is `-1`, `0` or `N[smh]`.

## The memory budget these values must satisfy

`tests/static/check-manifests.sh` check 6 (sums container requests and limits per tier; `replicas: 0` workloads count as 1; initContainers excluded; `manual` tier excluded from the sums):

| Rule | Limit |
|---|---|
| always-tier requests | <= 1024 Mi |
| always-tier limits | <= 3584 Mi (the paused `MemoryHigh`) |
| requests, always + pause + ondemand | <= 3584 Mi (allocatable about 4 Gi, 512 Mi spare) |
| limits, always + pause + ondemand | <= 6144 Mi (the active `MemoryMax` of 6G) |

`lab mem` measures idle working set against `MEM_LIMIT_MIB = 2800` in `bin/lab.py`.

## Edit these together (a sizing change touches all of them)

| Change | Files |
|---|---|
| paused memory profile | `admin/etc/homelab/limits.conf.default`, `admin/etc/systemd/system/homelab.slice`, `SLICE_PAUSED` in `admin/libexec/lab-root`. `check-admin.sh` fails if any differs. |
| active memory profile | `SLICE_ACTIVE_MEMORY_HIGH/MAX` in `admin/versions.env`, `SLICE_ACTIVE` in `admin/libexec/lab-root` |
| reserved memory | `admin/etc/rancher/k3s/config.yaml`, then the numbers in check 6 and its message text |
| budget thresholds | `tests/static/check-manifests.sh` check 6: `1024`, `3584`, `3584`, `6144` |
| CPU or IO | `limits.conf.default` only, unless the port needs wider regexes (see porting map) |
| docs | the README Prerequisites and Things to know sections state 16 GB and 11Gi: update them in the owner's fork |

If the new budget has more headroom, you may raise per-app limits in stage 03; never raise the check thresholds just to make a new app fit.

## Already-installed hosts

`admin-setup.sh` step 4 installs `/etc/homelab/limits.conf` only if it is absent ("limits.conf exists (kept)"). Editing `.default` does not change a live host. On the machine use `lab limits set KEY VALUE --persist` (slice keys without `--persist` change runtime only; Ollama and thermal keys require `--persist`). `lab limits` shows configured vs live vs usage.
