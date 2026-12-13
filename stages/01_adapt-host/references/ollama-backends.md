# Ollama backends - Vulkan vs the rest

Ollama is a host service, not a pod: `admin/etc/systemd/system/ollama.service.d/10-homelab.conf` runs it in `homelab.slice` bound to `127.0.0.1:11434`, with `OLLAMA_CONTEXT_LENGTH=4096`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MODELS=/srv/lab/ollama/models`. Pods reach it through `ollama-proxy.socket` and the EndpointSlice in `k8s/apps/ollama/`. `OOMScoreAdjust=500`: it is sacrificed first under slice pressure and reloads models on demand.

## Selecting a backend

`OLLAMA_BACKEND` in `admin/versions.env`; `admin/admin-setup.sh` steps 1, 2 and 9 read it.

| Value | Packages (step 2) | Notes |
|---|---|---|
| `vulkan` (default, and the fallback for any other value) | `ollama ollama-vulkan` | the drop-in sets `OLLAMA_VULKAN=1`. Works across GPU generations, including ones recent CUDA builds dropped. Step 9 warns, never fails, if the journal has no `library=Vulkan` plus an `NVIDIA` line. |
| `cuda` | `ollama ollama-cuda` | step 9 warns that the `ollama-cuda` 0.40.x build has no kernels for Pascal (sm_61) GPUs and falls back to CPU. Only for newer NVIDIA GPUs. |
| `upstream` | none | "not automated in this script": the script warns and installs nothing. `OLLAMA_UPSTREAM_VERSION` and `OLLAMA_UPSTREAM_SHA256` in `versions.env` are the pins for you to wire up. |

There is no ROCm or Intel-specific backend in the repo. For AMD or Intel GPUs, Vulkan is the supported path as shipped: keep `vulkan`, relax the step 9 `NVIDIA` grep, and check with `vulkaninfo --summary`. A new backend means a new `case` branch in steps 2 and 9, an environment line in the drop-in, and a note in your report that it is unverified.

## No GPU

Delete the `nvidia-smi -L` preflight line (step 1), keep `OLLAMA_BACKEND=vulkan` (Vulkan then uses a software or integrated device, or Ollama falls back to CPU), and expect slow generation. `lab status` shows `ollama:` loaded models with VRAM use and a `backend:` line taken from the Ollama journal.

## Verify on the machine (owner runs these)

- `journalctl -u ollama -b --no-pager | grep -Ei 'library=|inference compute'`
- `lab status` (backend and `vram:` lines), `lab limits` (Ollama keys).
- `lab bootstrap` pulls a model and does a real generate to re-check the GPU path.
- Env knobs from `limits.conf`: `OLLAMA_MAX_LOADED_MODELS` (1 or 2), `OLLAMA_KEEP_ALIVE` (`-1`, `0` or `N[smh]`).
