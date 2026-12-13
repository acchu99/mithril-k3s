#!/usr/bin/env python3
"""lab - homelab control CLI (stdlib only). Launched by bin/lab.

Global flag --dry-run: print every mutating action (kubectl writes, sudo helper,
Ollama unload, ntfy) instead of doing it; state.json is not written.
"""
import fcntl
import json
import os
import base64
import re
import secrets
import stat
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime

HOME = os.path.expanduser("~")
CONF_DIR = os.path.join(HOME, ".config/homelab")
STATE_DIR = os.path.join(HOME, ".local/state/homelab")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
LOCK_FILE = os.path.join(STATE_DIR, "lock")
MEM_LIMIT_MIB = int(os.environ.get("LAB_MEM_LIMIT_MIB", "2800"))  # `lab mem` idle working-set limit (always tier)
EVENTS_LOG = os.path.join(STATE_DIR, "events.log")
LIMITS_CONF = "/etc/homelab/limits.conf"
LAB_ROOT = "/usr/local/libexec/homelab/lab-root"
KUBECTL = "/usr/local/bin/kubectl"
SLICE = "/sys/fs/cgroup/homelab.slice"
# Tier convention (k8s/priorityclasses.yaml): workloads are found by label, inside the namespaces that have a
# lab-pauser Role (k8s/rbac/lab-pauser.yaml); the scoped kubeconfig can see no others.
MANAGED_NS = ("lab", "ai")
TIER = "homelab/tier"                    # always | pause | ondemand | manual
ORDER = "homelab/pause-order"            # annotation: "10" apps (first down, last up), "20" data
GROUP = "homelab/ondemand-group"         # ondemand only: `lab up|down <group>`
DATA_ORDER = 20
PG_DUMP_SEL = "homelab/backup=pg-dump"   # pod label of the 03:00 pg_dump Job (M1)
ONDEMAND_GROUPS = {"monitoring": "Prometheus + Grafana", "media": "Jellyfin"}
# M4 backup: root service, holds an exclusive flock on BACKUP_LOCK (0644, so `lab` can probe it) while restic runs
BACKUP_UNIT = "homelab-backup.service"
BACKUP_LOCK = "/run/homelab/backup.lock"
GUARD_WAIT = 30                          # s: pg_dump before Postgres scales down, restic before `lab off`, drains
HEROIC_FLATPAK = "com.heroicgameslauncher.hgl"

DEFAULTS = {
    "LAB_REPO": os.path.join(HOME, "Developer/mithril-k3s"),
    "TS_HOST": "homelab.tailnet.ts.net",
    "NTFY_URL": "http://10.43.0.54",
    "OLLAMA_URL": "http://127.0.0.1:11434",
    "LAB_RESUME_DELAY": "120",
    "LAB_POLL": "3",
    "LAB_STEAM_IGNORE_APPIDS": "228980",
}
URLS = [  # name, serve port, tier (Phases 2-4 entries answer once their milestone is deployed)
    ("Glance", 443, "always"), ("Open WebUI", 8443, "pause"), ("Beszel", 8444, "always"),
    ("Gatus", 8445, "always"), ("ntfy", 8446, "always"), ("Headlamp", 8447, "pause"),
    ("Gitea", 8448, "pause"), ("Authelia", 8449, "always"), ("AdGuard", 8450, "host"),
    ("Grafana", 8451, "ondemand"), ("Vaultwarden", 8452, "always"), ("Jellyfin", 8453, "ondemand"),
]
SLICE_KEYS = ["AllowedCPUs", "CPUQuota", "MemoryHigh", "MemoryMax", "MemorySwapMax",
              "IOReadBandwidthMax", "IOWriteBandwidthMax"]
# not applied to the slice as they are: the Active* keys are the `lab resume` memory profile (paused = the plain
# Memory* keys), HostReserveMiB bounds MemoryMax; changing any of them needs --persist
OTHER_KEYS = ["ActiveMemoryHigh", "ActiveMemoryMax", "HostReserveMiB",
              "OLLAMA_MAX_LOADED_MODELS", "OLLAMA_KEEP_ALIVE", "PauseAboveC", "ResumeBelowC"]
DRY = False


class LabError(Exception):
    def __init__(self, msg, code=1):
        super().__init__(msg)
        self.code = code


# ---------------------------------------------------------------- config / util
def _read_env(path):
    out = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def cfg():
    c = dict(DEFAULTS)
    c.update(_read_env(os.path.join(CONF_DIR, "lab.env")))
    c.update(_read_env(os.path.join(CONF_DIR, "ntfy.env")))
    for k in list(c):
        if k in os.environ:
            c[k] = os.environ[k]
    return c


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log_event(event, detail=""):
    if DRY:
        return
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(EVENTS_LOG, "a") as f:
            f.write(f"{now()} {event} {detail}\n")
    except OSError:
        pass
    print(f"event: {event} {detail}", flush=True)


def run(cmd, timeout=30, mutating=False, input=None):
    """subprocess wrapper: never a shell. Returns CompletedProcess (rc 127 if missing)."""
    if DRY and mutating:
        print("DRY-RUN:", " ".join(cmd) + (f"   <<< {input.strip()}" if input else ""))
        return subprocess.CompletedProcess(cmd, 0, "", "")
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=input)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]}: not found")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "timeout")


def kubeconfig(automation):
    scoped = os.path.join(HOME, ".kube/lab-pause.yaml")
    admin = os.path.join(HOME, ".kube/config")
    if automation:
        if os.path.exists(scoped):
            return scoped
        if sys.stdin.isatty() and os.path.exists(admin):
            return admin
        return scoped
    return admin if os.path.exists(admin) else scoped


def kubectl(args, automation=False, mutating=False, timeout=30, input=None):
    return run([KUBECTL, "--kubeconfig", kubeconfig(automation)] + args, timeout, mutating, input)


def k3s_active():
    return run(["systemctl", "is-active", "k3s"]).stdout.strip() == "active"


def sudo_root(sub, stdin=None, extra=()):
    return run(["sudo", "-n", LAB_ROOT, sub, *extra], timeout=240, mutating=True, input=stdin)


def http(method, url, body=None, headers=None, timeout=5):
    req = urllib.request.Request(url, method=method, headers=headers or {},
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode()


# ---------------------------------------------------------------- limits
def read_limits(path=LIMITS_CONF):
    d = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    d[k.strip()] = v.strip()
    except OSError:
        pass
    return d


def _bytes(v):
    return int(v[:-1]) * (1024 ** 3 if v[-1] == "G" else 1024 ** 2)


UNCAPPED = ("", "unset", "infinity")   # any cap key may be empty, `unset` or `infinity`: no cap
DEFAULT_HOST_RESERVE_MIB = 1024         # RAM MemoryMax may never take from the host (HostReserveMiB overrides)


def _uncapped(v):
    return v in UNCAPPED


def _cpus(v):
    """AllowedCPUs list -> set of ids. Syntax and order only; the ids are checked against the online CPUs."""
    out = set()
    for part in v.split(","):
        m = re.fullmatch(r"(0|[1-9]\d{0,4})(?:-(0|[1-9]\d{0,4}))?", part)
        if not m:
            raise ValueError(f"bad AllowedCPUs item {part!r}")
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        if a > b:
            raise ValueError(f"AllowedCPUs range {part!r} is not ordered")
        out.update(range(a, b + 1))
    return out


def _online_cpus():
    """The CPUs online on THIS machine (kernel list); the CPU count if the file is unreadable."""
    try:
        with open("/sys/devices/system/cpu/online") as f:
            return _cpus_loose(f.read().strip())
    except (OSError, ValueError):
        return set(range(os.cpu_count() or 1))


def _cpu_list(ids):
    """{0,1,2,5} -> '0-2,5'"""
    out, ids = [], sorted(ids)
    while ids:
        a = b = ids.pop(0)
        while ids and ids[0] == b + 1:
            b = ids.pop(0)
        out.append(str(a) if a == b else f"{a}-{b}")
    return ",".join(out)


def _is_block(path):
    try:
        return stat.S_ISBLK(os.stat(path).st_mode)
    except OSError:
        return False


def _cpus_loose(v):
    out = set()
    for part in v.split(","):
        a, _, b = part.partition("-")
        out.update(range(int(a), int(b or a) + 1))
    return out


def _memtotal():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return None


def validate_limits(conf, online=None, memtotal=None, check_device=True):
    """Return list of error strings for a full key->value dict. The same rules as lab-root's validate_one, which
    re-checks everything as root. An empty value, `unset` or `infinity` means "no cap" for any cap key."""
    errs = []
    known = set(SLICE_KEYS) | set(OTHER_KEYS)
    for k in conf:
        if k not in known:
            errs.append(f"unknown key {k}")
    if online is None:
        online = _online_cpus()
    cpus = set()
    if not _uncapped(conf.get("AllowedCPUs", "")):
        try:
            cpus = _cpus(conf["AllowedCPUs"])
            if not cpus <= online:
                errs.append(f"AllowedCPUs not a subset of the online CPUs ({_cpu_list(online)})")
        except ValueError as e:
            errs.append(str(e))
    if not _uncapped(conf.get("CPUQuota", "")):
        m = re.fullmatch(r"([1-9]\d{1,5})%", conf["CPUQuota"])
        if not m:
            errs.append("CPUQuota must look like 200%")
        else:
            n = len(cpus) or len(online)
            if not 10 <= int(m.group(1)) <= 100 * n:
                errs.append(f"CPUQuota out of range (10% .. {100 * n}% = 100% x allowed CPUs)")
    mt = memtotal if memtotal is not None else _memtotal()
    M = 1024 ** 2
    reserve = DEFAULT_HOST_RESERVE_MIB * M
    if "HostReserveMiB" in conf:
        if re.fullmatch(r"[1-9]\d{2,6}", conf["HostReserveMiB"]) and int(conf["HostReserveMiB"]) >= 512:
            reserve = int(conf["HostReserveMiB"]) * M
        else:
            errs.append("HostReserveMiB must be an integer >= 512")
    mem = {}
    for k in ("MemoryHigh", "MemoryMax", "MemorySwapMax", "ActiveMemoryHigh", "ActiveMemoryMax"):
        if not _uncapped(conf.get(k, "")):
            if re.fullmatch(r"[1-9]\d{0,6}[MG]", conf[k]):
                mem[k] = _bytes(conf[k])
            else:
                errs.append(f"{k} must be <n>M, <n>G or infinity")
    G = 1024 ** 3
    for hi, mx in (("MemoryHigh", "MemoryMax"), ("ActiveMemoryHigh", "ActiveMemoryMax")):
        if hi in mem and mem[hi] < G:
            errs.append(f"{hi} must be >= 1G")
        if mx in mem and mem[mx] < G:
            errs.append(f"{mx} must be >= 1G")
        if hi in mem and mx in mem and mem[mx] < mem[hi]:
            errs.append(f"{mx} must be >= {hi}")
        if mx in mem and mt and mem[mx] > mt - reserve:
            errs.append(f"{mx} must be <= MemTotal - HostReserveMiB ({(mt - reserve) // M}M)")
    if "MemorySwapMax" in mem and mt and mem["MemorySwapMax"] > mt:
        errs.append("MemorySwapMax must be <= MemTotal")
    for k in ("IOReadBandwidthMax", "IOWriteBandwidthMax"):
        if not _uncapped(conf.get(k, "")):
            m = re.fullmatch(r"(/dev/[A-Za-z0-9._+-]+(?:/[A-Za-z0-9._+-]+)*) [1-9]\d{0,8}[KMG]", conf[k])
            if not m or ".." in m.group(1) or re.search(r"/\.(/|$)", m.group(1)):
                errs.append(f"{k} must look like '/dev/<block device> 150M' (or infinity)")
            elif check_device and not _is_block(m.group(1)):
                errs.append(f"{k}: {m.group(1)} is not a block device")
    if "OLLAMA_MAX_LOADED_MODELS" in conf and conf["OLLAMA_MAX_LOADED_MODELS"] not in ("1", "2"):
        errs.append("OLLAMA_MAX_LOADED_MODELS must be 1 or 2")
    if "OLLAMA_KEEP_ALIVE" in conf and not re.fullmatch(r"-1|0|\d+[smh]", conf["OLLAMA_KEEP_ALIVE"]):
        errs.append("OLLAMA_KEEP_ALIVE must be -1, 0 or N[smh]")
    t = {}
    for k in ("PauseAboveC", "ResumeBelowC"):
        if k in conf:
            if re.fullmatch(r"\d+", conf[k]):
                t[k] = int(conf[k])
            else:
                errs.append(f"{k} must be an integer")
    if "PauseAboveC" in t and t["PauseAboveC"] > 95:
        errs.append("PauseAboveC must be <= 95")
    if "PauseAboveC" in t and "ResumeBelowC" in t and t["PauseAboveC"] < t["ResumeBelowC"] + 5:
        errs.append("PauseAboveC must be >= ResumeBelowC + 5")
    return errs


def default_limits_path():
    return os.path.join(cfg()["LAB_REPO"], "admin/etc/homelab/limits.conf.default")


def cmd_limits(args):
    if args and args[0] == "set":
        return limits_set(args[1:])
    conf = read_limits()
    source = LIMITS_CONF
    if not conf:
        conf = read_limits(default_limits_path())
        source = f"{default_limits_path()} (default; {LIMITS_CONF} absent: admin-setup not run)"
    print(f"configured from: {source}")
    print(f"{'KEY':<26}{'CONFIGURED':<24}{'LIVE':<24}USAGE")
    live = {}
    r = run(["systemctl", "show", "homelab.slice", "-p", "AllowedCPUs", "-p", "MemoryHigh",
             "-p", "MemoryMax", "-p", "MemorySwapMax", "-p", "CPUQuotaPerSecUSec"])
    for line in r.stdout.splitlines():
        k, _, v = line.partition("=")
        live[k] = v
    usage = slice_usage()
    for k in SLICE_KEYS + OTHER_KEYS:
        lv = live.get(k, "-")
        if k == "CPUQuota":
            lv = live.get("CPUQuotaPerSecUSec", "-")
        cv = conf.get(k)
        cv = "-" if cv is None else (cv or "infinity")
        print(f"{k:<26}{cv:<24}{lv or 'infinity':<24}{usage.get(k, '')}")
    for k, v in usage.items():
        if k not in SLICE_KEYS + OTHER_KEYS:
            print(f"  {k}: {v}")
    pkg = package_temp()
    print(f"package temp: {pkg if pkg is not None else 'n/a'} C "
          f"(pause above {conf.get('PauseAboveC', '?')}, resume below {conf.get('ResumeBelowC', '?')})")
    return 0


def _cg(name):
    try:
        with open(os.path.join(SLICE, name)) as f:
            return f.read().strip()
    except OSError:
        return None


def slice_usage():
    u = {}
    cur, high, mx = _cg("memory.current"), _cg("memory.high"), _cg("memory.max")
    swap = _cg("memory.swap.current")
    if cur is None:
        u["slice"] = "homelab.slice not present (admin-setup not run)"
        return u
    u["MemoryHigh"] = f"{int(cur) // 2**20} MiB used / high {high}"
    u["MemorySwapMax"] = f"swap {int(swap or 0) // 2**20} MiB"
    u["pids"] = _cg("pids.current")
    u["AllowedCPUs"] = _cg("cpuset.cpus.effective") or ""
    return u


def limits_set(args):
    persist = "--persist" in args
    args = [a for a in args if a != "--persist"]
    if len(args) != 2:
        raise LabError("usage: lab limits set KEY VALUE [--persist]", 2)
    key, value = args
    if key in SLICE_KEYS + ["ActiveMemoryHigh", "ActiveMemoryMax"] and _uncapped(value):
        value = "infinity"   # one spelling for "no cap": `lab limits set MemoryMax infinity` (or unset / '')
    conf = read_limits() or read_limits(default_limits_path())
    merged = dict(conf)
    merged[key] = value
    errs = validate_limits(merged)
    if errs:
        raise LabError("rejected: " + "; ".join(errs), 1)
    if key in OTHER_KEYS and not persist:
        raise LabError(f"{key} is not a slice key: use --persist", 2)
    print(f"before: {key}={conf.get(key, '-')}")
    r = sudo_root("limits-set-persist" if persist else "limits-set-runtime", f"{key}={value}\n")
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip()
        if "password" in msg or "not allowed" in msg or r.returncode == 127:
            raise LabError(f"sudo helper unavailable (admin-setup not run?): {msg}", 3)
        raise LabError(msg or "lab-root failed", 1)
    print(r.stdout.strip())
    print(f"after:  {key}={value} ({'persisted' if persist else 'runtime only'})")
    return 0


# ---------------------------------------------------------------- temperature
def package_temp():
    if os.environ.get("LAB_FAKE_TEMP_C"):
        return float(os.environ["LAB_FAKE_TEMP_C"])
    base = "/sys/class/hwmon"
    try:
        for h in sorted(os.listdir(base)):
            p = os.path.join(base, h)
            if open(os.path.join(p, "name")).read().strip() != "coretemp":
                continue
            for f in sorted(os.listdir(p)):
                if f.endswith("_label") and open(os.path.join(p, f)).read().strip() == "Package id 0":
                    return int(open(os.path.join(p, f[:-6] + "_input")).read()) / 1000.0
    except OSError:
        pass
    return None


# ---------------------------------------------------------------- state machine
def _lock():
    os.makedirs(STATE_DIR, exist_ok=True)
    fh = open(LOCK_FILE, "w")
    fcntl.flock(fh, fcntl.LOCK_EX)
    return fh


def load_state():
    try:
        with open(STATE_FILE) as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    s.setdefault("reasons", {})
    s.setdefault("hard", False)
    s.setdefault("paused", False)
    s.setdefault("resume_at", None)
    s.setdefault("thermal", {"hot": 0, "cool": 0})
    s.setdefault("replicas", {})      # pause tier: "<ns>/<kind>/<name>" -> replicas before the pause
    s.setdefault("ondemand", {})      # group -> "up" | "down" (last `lab up|down`; absent = down)
    s.setdefault("suspended", [])     # "<ns>/<name>" CronJobs this tool suspended (resume unsuspends only these)
    s.setdefault("slice", None)       # last applied homelab.slice profile, valid for boot id s["slice_boot"]
    return s


def save_state(s):
    if DRY:
        return
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, indent=1)
    os.replace(tmp, STATE_FILE)


def notify(level, title, message):
    c = cfg()
    prio = {"low": "2", "default": "3", "high": "4"}[level]
    topic = "lab-alerts" if level == "high" else "lab-info"
    if DRY:
        print(f"DRY-RUN: ntfy {topic} [{level}] {title}: {message}")
        return
    hdr = {"Title": title, "Priority": prio}
    if c.get("NTFY_TOKEN"):
        hdr["Authorization"] = "Bearer " + c["NTFY_TOKEN"]
    req = urllib.request.Request(f"{c['NTFY_URL']}/{topic}", data=message.encode(), headers=hdr, method="POST")
    try:
        urllib.request.urlopen(req, timeout=5).read()
    except Exception as e:  # never fatal
        print(f"ntfy publish failed (ignored): {e}", file=sys.stderr)


def _items(kinds, selector, field=None):
    """Objects of `kinds` matching a label selector in every managed namespace -> (items, ok).
    A namespace the API refused is skipped and reported via ok=False (a partial pause beats none)."""
    out, ok = [], True
    for ns in MANAGED_NS:
        r = kubectl(["-n", ns, "get", kinds, "-l", selector] + (["--field-selector", field] if field else [])
                    + ["-o", "json"], True)
        if r.returncode != 0:
            ok = False
            continue
        for o in json.loads(r.stdout or "{}").get("items", []):
            o.setdefault("metadata", {})["namespace"] = ns
            out.append(o)
    return out, ok


def _workloads(selector):
    """Deployments and StatefulSets matching selector -> (list of dicts, ok)."""
    items, ok = _items("deployments,statefulsets", selector)
    ws = []
    for o in items:
        md, spec = o["metadata"], o.get("spec", {})
        try:
            order = int((md.get("annotations") or {}).get(ORDER, "10"))
        except ValueError:
            order = 10
        kind = o.get("kind", "Deployment").lower()
        labels = md.get("labels") or {}
        ws.append({"ns": md["namespace"], "kind": kind, "name": md["name"], "replicas": spec.get("replicas", 0),
                   "tier": labels.get(TIER), "group": labels.get(GROUP), "order": order,
                   "key": f"{md['namespace']}/{kind}/{md['name']}", "legacy": f"{md['namespace']}/{md['name']}",
                   "selector": ",".join(f"{k}={v}" for k, v in sorted(
                       ((spec.get("selector") or {}).get("matchLabels") or {}).items()))})
    return ws, ok


def _by_order(ws):
    """[(order, [workloads])] ascending; inside a group by namespace/kind/name for a stable log."""
    groups = {}
    for w in ws:
        groups.setdefault(w["order"], []).append(w)
    return [(o, sorted(groups[o], key=lambda w: w["key"])) for o in sorted(groups)]


def _scale(w, n):
    r = kubectl(["-n", w["ns"], "scale", w["kind"], w["name"], f"--replicas={n}"], True, mutating=True)
    if r.returncode != 0:
        print(f"scale {w['key']} -> {n} failed: {(r.stderr or r.stdout).strip()}", file=sys.stderr)
    return r.returncode == 0


def _poll(cond, timeout):
    """True as soon as cond() holds, False after timeout seconds."""
    end = time.monotonic() + timeout
    while True:
        if cond():
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(2)


def _pods_left(ws):
    for w in ws:
        if not w["selector"]:
            continue
        r = kubectl(["-n", w["ns"], "get", "pods", "-l", w["selector"], "-o", "name"], True)
        if r.returncode == 0 and r.stdout.strip():
            return True
    return False


def _ready(ws):
    for w in ws:
        r = kubectl(["-n", w["ns"], "get", w["kind"], w["name"], "-o", "jsonpath={.status.readyReplicas}"], True)
        if r.returncode != 0 or int(r.stdout.strip() or 0) < 1:
            return False
    return True


def wait_pg_dump(timeout=GUARD_WAIT):
    """Before the data tier scales to 0: give a Running pg_dump Job pod up to timeout s (design decision 2).
    True if none was left running; never blocks the pause beyond the timeout (the dump is atomic: .tmp -> mv)."""
    idle = lambda: not _items("pods", PG_DUMP_SEL, field="status.phase=Running")[0]
    if idle():
        return True
    if DRY:
        print(f"DRY-RUN: a pg_dump Job pod is Running: would wait up to {timeout}s before scaling the data tier")
        return True
    log_event("pause-wait", f"pg_dump Job running: waiting up to {timeout}s before scaling Postgres")
    if _poll(idle, timeout):
        return True
    log_event("pause-wait", "pg_dump still running: scaling Postgres anyway (dump stays .tmp, last good kept)")
    return False


def suspend_cronjobs(s):
    """Suspend pause/ondemand-tier CronJobs (pg_dump must not fire at a scaled-down Postgres). Records only the
    ones this call suspended, so a CronJob the operator suspended by hand stays suspended after resume."""
    mine = s.setdefault("suspended", [])
    cjs, ok = _items("cronjobs", f"{TIER} in (pause,ondemand)")
    for c in cjs:
        ns, name = c["metadata"]["namespace"], c["metadata"]["name"]
        if c.get("spec", {}).get("suspend"):
            continue
        r = kubectl(["-n", ns, "patch", "cronjob", name, "--type=merge", "-p", '{"spec":{"suspend":true}}'],
                    True, mutating=True)
        if r.returncode == 0:
            if f"{ns}/{name}" not in mine:
                mine.append(f"{ns}/{name}")
        else:
            ok = False
            print(f"suspend cronjob {ns}/{name} failed: {(r.stderr or r.stdout).strip()}", file=sys.stderr)
    return ok


def unsuspend_cronjobs(s):
    mine = s.setdefault("suspended", [])
    ok = True
    for key in list(mine):
        ns, name = key.split("/", 1)
        r = kubectl(["-n", ns, "patch", "cronjob", name, "--type=merge", "-p", '{"spec":{"suspend":false}}'],
                    True, mutating=True)
        if r.returncode == 0 or "NotFound" in r.stderr:
            mine.remove(key)
        else:
            ok = False
    return ok


def pause_workloads(s=None):
    """Suspend CronJobs, then scale every pause+ondemand Deployment/StatefulSet to 0 in ascending pause-order
    (apps 10 before data 20), letting each group's pods go before the next. pause-tier replicas are remembered in
    state['replicas'] (ondemand comes back from state['ondemand'] instead). Waits for a running pg_dump before the
    data group. Returns False if the API was unreachable or any call failed (caller must not record paused)."""
    s = s if s is not None else load_state()
    saved = s.setdefault("replicas", {})
    ok = suspend_cronjobs(s)
    ws, ok2 = _workloads(f"{TIER} in (pause,ondemand)")
    ok = ok and ok2
    groups = _by_order(ws)
    for i, (order, group) in enumerate(groups):
        if order >= DATA_ORDER and any(w["replicas"] > 0 for w in group):
            wait_pg_dump()
        scaled = []
        for w in group:
            if w["replicas"] <= 0:
                continue
            if w["tier"] == "pause":
                saved.setdefault(w["key"], w["replicas"])  # before scaling: a half-failed pause can still resume
            if _scale(w, 0):
                scaled.append(w)
            else:
                ok = False
        if scaled and i + 1 < len(groups) and not DRY and not _poll(lambda: not _pods_left(scaled), GUARD_WAIT):
            log_event("pause-wait", f"order {order} pods still terminating after {GUARD_WAIT}s; continuing")
    return ok


def resume_workloads(s=None):
    """Reverse of pause_workloads: data (20) first and Ready, then apps (10); ondemand only for groups `lab up`
    left up; CronJobs unsuspended last."""
    s = s if s is not None else load_state()
    saved = s.setdefault("replicas", {})
    want = s.setdefault("ondemand", {})
    ws, ok = _workloads(f"{TIER} in (pause,ondemand)")
    groups = _by_order(ws)[::-1]
    for i, (order, group) in enumerate(groups):
        started = []
        for w in group:
            if w["tier"] == "pause":
                n = saved.get(w["key"], saved.get(w["legacy"], 1))
            elif want.get(w["group"]) == "up":
                n = max(w["replicas"], 1)
            else:
                continue
            if _scale(w, n):
                saved.pop(w["key"], None)
                saved.pop(w["legacy"], None)
                started.append(w)
            else:
                ok = False
        if started and i + 1 < len(groups) and not DRY and not _poll(lambda: _ready(started), GUARD_WAIT):
            log_event("resume-wait", f"order {order} not Ready after {GUARD_WAIT}s; continuing")
    return unsuspend_cronjobs(s) and ok


def _boot_id():
    try:
        with open("/proc/sys/kernel/random/boot_id") as f:
            return f.read().strip()
    except OSError:
        return None


def sync_slice(s, profile):
    """Apply the homelab.slice memory profile (lab-root `slice paused|active`) unless it is already live this
    boot (a reboot falls back to the paused values of limits.conf). A failure only warns: retried next time."""
    boot = _boot_id()
    if s.get("slice") == profile and s.get("slice_boot") == boot:
        return True
    r = sudo_root("slice", extra=(profile,))
    if r.returncode != 0:
        print(f"WARN: homelab.slice {profile} profile not applied (admin-setup run?): "
              f"{(r.stderr or r.stdout).strip()}", file=sys.stderr)
        return False
    s["slice"], s["slice_boot"] = profile, boot
    return True


def unload_models():
    url = cfg()["OLLAMA_URL"]
    try:
        loaded = json.loads(http("GET", url + "/api/ps")).get("models", [])
    except Exception:
        return
    for m in loaded:
        if DRY:
            print(f"DRY-RUN: ollama unload {m.get('name')}")
            continue
        try:
            http("POST", url + "/api/generate", {"model": m["name"], "keep_alive": 0})
        except Exception as e:
            print(f"unload {m.get('name')} failed: {e}", file=sys.stderr)
    if not DRY:
        for _ in range(3):
            try:
                if not json.loads(http("GET", url + "/api/ps")).get("models"):
                    return
            except Exception:
                return
            time.sleep(2)


def reconcile(s):
    """Make reality match s['reasons']. Mutates s; caller saves."""
    # homelab.slice is lowered to the paused profile only AFTER pods are gone and models unloaded (lowering
    # MemoryMax under a full slice would OOM-kill), and raised to active BEFORE anything scales back up.
    if s["reasons"] and not s["paused"]:
        ok = pause_workloads(s)
        unload_models()
        sync_slice(s, "paused")  # even if the API was down: the gaming guarantee does not depend on k3s
        if not ok and not DRY:
            return s  # apiserver unreachable: keep reasons, `lab on` reconciles later
        s["paused"] = True
        notify("low", "Lab paused", "Lab paused (" + ", ".join(f"{k}" for k in s["reasons"]) + ")")
        log_event("pause", ",".join(s["reasons"]))
    elif s["reasons"] and s["paused"]:
        unload_models()  # a model may have been loaded since
        sync_slice(s, "paused")  # no-op unless an earlier attempt failed
    elif not s["reasons"] and s["paused"] and not s["hard"]:
        sync_slice(s, "active")
        if resume_workloads(s) or DRY:
            s["paused"] = False
            notify("low", "Lab resumed", "Lab resumed")
            log_event("resume")
    elif not s["reasons"] and not s["paused"]:
        sync_slice(s, "active")  # first reconcile after boot (slice came up paused) or a failed earlier attempt
    return s


def mutate_state(fn):
    if DRY:
        s = load_state()
        fn(s)
        reconcile(s)
        return s
    fh = _lock()
    try:
        s = load_state()
        fn(s)
        reconcile(s)
        save_state(s)
        return s
    finally:
        fh.close()


def add_reason(reason, label=None):
    def f(s):
        s["reasons"].setdefault(reason, label or now())
    return mutate_state(f)


def del_reason(reason):
    def f(s):
        s["reasons"].pop(reason, None)
    return mutate_state(f)


# ---------------------------------------------------------------- game detection
def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _proc_info(root, pid):
    cmd = _read(f"{root}/{pid}/cmdline")
    status = _read(f"{root}/{pid}/status")
    stat = _read(f"{root}/{pid}/stat")
    comm = _read(f"{root}/{pid}/comm")
    cgroup = _read(f"{root}/{pid}/cgroup")
    if cmd is None or status is None or stat is None:
        return None
    uid = None
    for line in status.decode(errors="replace").splitlines():
        if line.startswith("Uid:"):
            uid = int(line.split()[1])
    tail = stat.decode(errors="replace").rsplit(")", 1)[-1].split()
    ppid = int(tail[1]) if len(tail) > 1 else 0
    argv = [a.decode(errors="replace") for a in cmd.split(b"\0") if a]
    return {"pid": int(pid), "uid": uid, "ppid": ppid, "argv": argv,
            "comm": (comm or b"").decode(errors="replace").strip(),
            "cgroup": (cgroup or b"").decode(errors="replace")}


def detect(proc_root="/proc", uid=None, ignore_appids=("228980",)):
    """Pure function: return list of match labels for game launches owned by uid."""
    uid = os.getuid() if uid is None else uid
    procs = {}
    try:
        names = [n for n in os.listdir(proc_root) if n.isdigit()]
    except OSError:
        return []
    for n in names:
        p = _proc_info(proc_root, n)
        if p and p["uid"] == uid:
            procs[p["pid"]] = p
    def is_heroic_main(p):
        if any("--type=" in a for a in p["argv"]):
            return False
        # native: /usr/bin/heroic -> `electron43 /usr/lib/heroic-games-launcher/app.asar`; also comm "heroic"
        return p["comm"] == "heroic" or any(a.endswith("heroic-games-launcher/app.asar") for a in p["argv"])

    heroic_mains = {pid for pid, p in procs.items() if is_heroic_main(p)}

    def in_heroic_flatpak(p):
        # every process of the sandbox lives in an app-flatpak-<appid>-*.scope cgroup; bwrap argv names the app id
        return HEROIC_FLATPAK in p["cgroup"] or (os.path.basename(p["argv"][0]) in ("bwrap", "flatpak-bwrap")
                                                 and any(HEROIC_FLATPAK in a for a in p["argv"]))

    def under_heroic(p):
        if in_heroic_flatpak(p):
            return True
        cur, hops = p["ppid"], 0
        while cur > 1 and hops < 64:
            if cur in heroic_mains:
                return True
            nxt = procs.get(cur)
            if not nxt:
                return False
            cur, hops = nxt["ppid"], hops + 1
        return False

    matches = []
    for pid, p in sorted(procs.items()):
        argv = p["argv"]
        if not argv or any("--type=" in a for a in argv):
            continue
        base0 = os.path.basename(argv[0])
        if base0 == "reaper" and "SteamLaunch" in argv:
            for a in argv:
                m = re.fullmatch(r"AppId=(\d+)", a)
                if m and m.group(1) not in ignore_appids:
                    matches.append(f"steam:{m.group(1)}")
                    break
            continue
        if not under_heroic(p):
            continue
        base1 = os.path.basename(argv[1]) if len(argv) > 1 else ""
        if (base0 in ("legendary", "gogdl", "nile") or base1 in ("legendary", "gogdl", "nile")) and "launch" in argv:
            i = argv.index("launch")
            store = base0 if base0 in ("legendary", "gogdl", "nile") else base1
            matches.append(f"heroic:{store}:{argv[i + 1] if i + 1 < len(argv) else '?'}")
        elif (re.fullmatch(r"(wine|wine64|wine-preloader|wine64-preloader|proton|umu-run)", p["comm"])
              or re.fullmatch(r"(wine|wine64|wine-preloader|wine64-preloader|proton|umu-run)", base0)
              or any(a.lower().endswith(".exe") for a in argv)):
            exe = next((a for a in argv if a.lower().endswith(".exe")), None)
            label = os.path.basename(exe.replace("\\", "/")) if exe else p["comm"]
            matches.append(f"heroic:wine:{label}")
    return matches


def cmd_gamewatch(args):
    c = cfg()
    poll = float(c["LAB_POLL"])
    delay = float(c["LAB_RESUME_DELAY"])
    once = "--once" in args
    ignore = tuple(x for x in c["LAB_STEAM_IGNORE_APPIDS"].split(",") if x)
    i = 0
    while i < len(args):
        if args[i] == "--poll":
            poll = float(args[i + 1]); i += 1
        elif args[i] == "--resume-delay":
            delay = float(args[i + 1]); i += 1
        i += 1
    if once:
        m = detect(ignore_appids=ignore)
        print("match: " + ", ".join(m) if m else "no match")
        return 0 if m else 1
    print(f"gamewatch: poll={poll}s resume_delay={delay}s", flush=True)
    # after boot/login homelab.slice is on the paused values of limits.conf: one reconcile sets the right profile
    mutate_state(lambda s: None)
    resume_at = None
    # a `game` reason that outlived the watcher (restart/reboot mid-game) must still be cleared by the normal countdown
    gaming = "game" in load_state()["reasons"]
    retry_at = 0.0
    while True:
        m = detect(ignore_appids=ignore)
        st = load_state()
        stuck_pause = st["reasons"] and not st["paused"]
        stuck_resume = not st["reasons"] and st["paused"] and not st["hard"]
        if (stuck_pause or stuck_resume) and time.monotonic() >= retry_at:
            # first pass after boot/login, or the API server was not up yet: keep trying until the state matches
            retry_at = time.monotonic() + 10
            mutate_state(lambda s: None)
        if m:
            resume_at = None
            if not gaming:
                gaming = True
                log_event("game-start", ",".join(m))
                add_reason("game", f"{now()} {m[0]}")
        elif gaming:
            if resume_at is None:
                resume_at = time.monotonic() + delay
                log_event("game-end", f"resume in {delay:.0f}s")
            elif time.monotonic() >= resume_at:
                gaming, resume_at = False, None
                del_reason("game")
        time.sleep(poll)


def cmd_tempguard(args):
    if args[:1] != ["tick"]:
        raise LabError("usage: lab tempguard tick", 2)
    conf = read_limits()
    hi, lo = int(conf.get("PauseAboveC", 90)), int(conf.get("ResumeBelowC", 80))
    t = package_temp()
    if t is None:
        print("tempguard: no temperature source")
        return 0
    fh = None if DRY else _lock()
    try:
        s = load_state()
        th = s["thermal"]
        action = None
        stale = time.time() - th.get("ts", 0) > 300  # first tick after boot/login: no hysteresis wait
        th["ts"] = time.time()
        if t > hi:
            th["hot"], th["cool"] = (3 if stale else th["hot"] + 1), 0
            if th["hot"] >= 3 and "thermal" not in s["reasons"]:
                action = "pause"
        elif t < lo:
            th["cool"], th["hot"] = th["cool"] + 1, 0
            if th["cool"] >= 5 and "thermal" in s["reasons"]:
                action = "resume"
        else:
            th["hot"] = th["cool"] = 0
        if action == "pause":
            s["reasons"]["thermal"] = now()
        elif action == "resume":
            s["reasons"].pop("thermal", None)
        if action:
            reconcile(s)
            if action == "pause":
                notify("high", "Thermal pause", f"Thermal pause: {t:.0f} C")
                log_event("thermal-pause", f"{t:.0f}C")
            else:
                notify("default", "Thermal resume", f"Thermal resume: {t:.0f} C")
                log_event("thermal-resume", f"{t:.0f}C")
        elif s["reasons"] and not s["paused"]:
            reconcile(s)  # a pause that could not reach the API server earlier: retry every tick
        save_state(s)
        print(f"tempguard: {t:.0f}C hot={th['hot']} cool={th['cool']} action={action or 'none'}")
    finally:
        if fh:
            fh.close()
    return 0


# ---------------------------------------------------------------- commands
def cmd_pause_resume(which, args):
    reason = None
    if "--reason" in args:
        reason = args[args.index("--reason") + 1]
    reason = reason or "manual"
    if reason not in ("game", "thermal", "manual"):
        raise LabError("reason must be game|thermal|manual", 2)
    (add_reason if which == "pause" else del_reason)(reason)
    return 0


def cmd_on(args):
    def f(s):
        s["reasons"].pop("manual", None)
        s["hard"] = False
    if not k3s_active():
        r = sudo_root("k3s-start")
        if r.returncode != 0:
            raise LabError("cannot start k3s: " + (r.stderr or r.stdout).strip(), 3)
        if not DRY:
            wait_node_ready(180)
    mutate_state(f)
    notify("low", "Lab on", "lab on")
    return 0


def wait_node_ready(secs):
    end = time.time() + secs
    while time.time() < end:
        r = kubectl(["get", "nodes", "--no-headers"])
        if r.returncode == 0 and " Ready" in r.stdout:
            return True
        time.sleep(3)
    raise LabError("node not Ready in time", 1)


def backup_active():
    """True while the M4 restic backup runs: its unit is up, or another process holds BACKUP_LOCK."""
    if run(["systemctl", "is-active", BACKUP_UNIT]).stdout.strip() in ("active", "activating", "deactivating"):
        return True
    try:
        fd = os.open(BACKUP_LOCK, os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)  # fails while the backup holds its exclusive lock
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def wait_backup(timeout=GUARD_WAIT):
    """`lab off` gives a running restic backup up to timeout s to finish (stale repo locks otherwise)."""
    if not backup_active():
        return True
    if DRY:
        print(f"DRY-RUN: restic backup running: would wait up to {timeout}s")
        return True
    log_event("off-wait", f"restic backup running: waiting up to {timeout}s")
    if _poll(lambda: not backup_active(), timeout):
        return True
    log_event("off-wait", "restic backup still running: continuing (it reads a snapshot; its flock is released on exit)")
    return False


def cmd_up_down(which, args):
    """lab up|down monitoring|media: scale an ondemand group. Remembered in state['ondemand'], so `lab resume`
    brings back only the groups that were up. `lab up` is refused while paused (gaming, thermal, manual, off)."""
    if len(args) != 1 or args[0] not in ONDEMAND_GROUPS:
        raise LabError(f"usage: lab {which} {'|'.join(ONDEMAND_GROUPS)}", 2)
    group = args[0]

    def f(s):
        if which == "up" and (s["reasons"] or s["paused"]):
            why = ", ".join(s["reasons"]) or "resume pending"
            raise LabError(f"lab is paused ({why}): `lab up {group}` refused while paused or gaming; "
                           f"`lab resume` first, or wait for the game to end", 1)
        ws, ok = _workloads(f"{TIER}=ondemand,{GROUP}={group}")
        if not ok:
            raise LabError("cannot reach the API server (k3s down? `lab on`)", 3)
        if not ws:
            raise LabError(f"no ondemand workloads labelled {GROUP}={group} (not deployed yet?)", 1)
        groups = _by_order(ws)
        failed = [w["key"] for _, g in (groups[::-1] if which == "up" else groups) for w in g
                  if not _scale(w, max(w["replicas"], 1) if which == "up" else 0)]
        s["ondemand"][group] = which
        if failed:
            raise LabError("scale failed: " + ", ".join(failed), 1)
        print(f"{group} ({ONDEMAND_GROUPS[group]}): {which}")
    mutate_state(f)
    log_event(f"ondemand-{which}", group)
    return 0


def reassert_scale(s):
    """After `kubectl apply -k` (manifests say replicas 1 for pause, 0 for ondemand): put runtime scale back."""
    if s["paused"]:
        pause_workloads(s)
        return
    for group, st in s["ondemand"].items():
        if st == "up":
            for _, g in _by_order(_workloads(f"{TIER}=ondemand,{GROUP}={group}")[0])[::-1]:
                for w in g:
                    _scale(w, max(w["replicas"], 1))


def cmd_off(args):
    hard = "--hard" in args
    wait_backup()
    add_reason("manual")
    if hard:
        if not DRY:
            # per namespace: the scoped kubeconfig cannot list pods cluster-wide
            _poll(lambda: not _items("pods", f"{TIER} in (pause,ondemand)")[0], GUARD_WAIT)
        notify("default", "Lab off (hard)", "k3s stopping; `lab on` to restore")
        def f(s):
            s["hard"] = True
        mutate_state(f)
        r = sudo_root("k3s-stop")
        if r.returncode != 0:
            raise LabError("k3s-stop failed: " + (r.stderr or r.stdout).strip(), 3)
    return 0


def cmd_status(args):
    s = load_state()
    print(f"k3s:        {'active' if k3s_active() else 'inactive/absent'}")
    r = kubectl(["get", "nodes", "--no-headers"])
    print(f"node:       {r.stdout.strip() if r.returncode == 0 else 'unreachable'}")
    print(f"paused:     {s['paused']}  hard={s['hard']}  reasons={s['reasons'] or '-'}")
    print("ondemand:   " + ", ".join(f"{g}={s['ondemand'].get(g, 'down')}" for g in ONDEMAND_GROUPS)
          + f"   slice profile: {s['slice'] or 'boot default (paused)'}")
    if r.returncode == 0:
        for tier in ("always", "pause", "ondemand", "manual"):
            for ns in MANAGED_NS:
                d = kubectl(["-n", ns, "get", "deployments,statefulsets", "-l", f"{TIER}={tier}", "--no-headers",
                             "-o", "custom-columns=N:.metadata.name,R:.status.readyReplicas,W:.spec.replicas"],
                            True)
                if d.returncode == 0 and d.stdout.strip():
                    print(f"tier {tier} [{ns}]: " + "; ".join(" ".join(x.split()) for x in d.stdout.strip().splitlines()))
    try:
        ps = json.loads(http("GET", cfg()["OLLAMA_URL"] + "/api/ps")).get("models", [])
        print("ollama:     " + (", ".join(f"{m['name']} (vram {m.get('size_vram', 0) // 2**20} of "
                                          f"{m.get('size', 0) // 2**20} MiB)" for m in ps) or "no model loaded"))
        print("backend:    " + gpu_backend_line())
    except Exception:
        print("ollama:     unreachable")
    g = run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader"], 5)
    print(f"vram:       {g.stdout.strip() or 'n/a'}")
    t = package_temp()
    print(f"package:    {f'{t:.0f} C' if t is not None else 'n/a'}")
    u = slice_usage()
    print("slice:      " + (u.get("MemoryHigh") or u.get("slice", "n/a")))
    return 0


def cmd_urls(args):
    ts = cfg()["TS_HOST"]
    for name, port, tier in URLS:
        suffix = "" if port == 443 else f":{port}"
        print(f"{name:<12} https://{ts}{suffix}/   [{tier}]")
    r = run(["tailscale", "serve", "status"], 10)
    if r.returncode == 0:
        print("\n" + r.stdout.strip())
    return 0


def cmd_apply(args):
    repo = cfg()["LAB_REPO"]
    r = kubectl(["apply", "-k", os.path.join(repo, "k8s")], mutating=True, timeout=180)
    print((r.stdout + r.stderr).strip())
    if r.returncode == 0:
        mutate_state(reassert_scale)  # apply resets replicas to the manifests: re-pause, or bring `lab up` groups back
    return r.returncode


def cmd_notify(args):
    if len(args) < 3 or args[0] not in ("low", "default", "high"):
        raise LabError("usage: lab notify {low|default|high} TITLE MESSAGE", 2)
    notify(args[0], args[1], " ".join(args[2:]))
    return 0


def cmd_mem(args):
    n, interval = 1, 1.0
    if "--samples" in args:
        n = int(args[args.index("--samples") + 1])
    if "--interval" in args:
        interval = float(args[args.index("--interval") + 1])
    vals = []
    for i in range(n):
        cur = _cg("memory.current")
        if cur is None:
            raise LabError("homelab.slice not present", 3)
        stat = dict(l.split() for l in (_cg("memory.stat") or "").splitlines() if l)
        swap = int(_cg("memory.swap.current") or 0)
        ws = int(cur) - int(stat.get("inactive_file", 0)) + swap
        vals.append(ws / 2**20)
        if i < n - 1:
            time.sleep(interval)
    mx = max(vals)
    print(f"samples={n} max={mx:.0f} MiB mean={sum(vals) / n:.0f} MiB (limit {MEM_LIMIT_MIB})")
    print("PASS" if mx <= MEM_LIMIT_MIB else "FAIL")
    return 0 if mx <= MEM_LIMIT_MIB else 1


# ---------------------------------------------------------------- bootstrap
SECRETS_DIR = os.path.join(CONF_DIR, "secrets")
CREDS_FILE = os.path.join(CONF_DIR, "credentials.env")
SCOPED_KUBECONFIG = os.path.join(HOME, ".kube/lab-pause.yaml")
BESZEL_ENV = os.path.join(CONF_DIR, "beszel-agent.env")
BESZEL_HUB_URL = "http://10.43.0.52:8090"
BESZEL_USER_COLLECTION = "users"        # PocketBase auth collection behind the Beszel hub
HEADLAMP_TOKEN_FILE = os.path.join(SECRETS_DIR, "headlamp-token")
MODELS = ("llama3.2:3b", "qwen2.5:3b")
DEPLOYS = [("lab", "ntfy"), ("lab", "gatus"), ("lab", "beszel"), ("lab", "glance"),
           ("lab", "headlamp"), ("ai", "open-webui"),
           ("lab", "authelia"), ("lab", "caddy"), ("lab", "vaultwarden"), ("lab", "gitea")]
# generated once, kept forever: name -> bytes of entropy (None = fixed value). token_urlsafe output is
# [A-Za-z0-9_-] only: safe unquoted in env files, psql variables (10-app-roles.sh checks it) and URLs.
CRED_KEYS = {"OPEN_WEBUI_SECRET_KEY": 32, "BESZEL_PASSWORD": 18, "NTFY_ADMIN_PASSWORD": 18,
             "NTFY_PUBLISHER_PASSWORD": 18, "BESZEL_AGENT_TOKEN": 24,
             # Phases 2-4
             "POSTGRES_SUPERUSER_PASSWORD": 32, "POSTGRES_OPENWEBUI_PASSWORD": 24, "POSTGRES_GITEA_PASSWORD": 24,
             "GITEA_SECRET_KEY": 32,            # encrypts stored mirror credentials: never rotate
             "GITEA_INTERNAL_TOKEN": 48,
             "GITEA_JWT_SECRET": 32,            # 43 chars: the base64url length Gitea expects
             "AUTHELIA_SESSION_SECRET": 48,
             "AUTHELIA_STORAGE_ENCRYPTION_KEY": 48,   # rotate only with `authelia storage encryption change-key`
             "AUTHELIA_RESET_PASSWORD_JWT_SECRET": 48,
             "GRAFANA_ADMIN_PASSWORD": 18, "GATUS_PUSH_TOKEN": 32, "IMMICH_DB_PASSWORD": 24}
CRED_FIXED = {"BESZEL_EMAIL": "admin@homelab.lan", "NTFY_ADMIN_USER": "admin",
              "NTFY_PUBLISHER_USER": "lab-publisher",
              "GRAFANA_ADMIN_USER": "admin", "AUTHELIA_USER": "labadmin", "GITEA_ADMIN_USER": "labadmin",
              "ADGUARD_USER": "admin"}
# Phases 2-4 Secrets: (name, namespace, credentials -> data). Created only when missing (never overwritten, so
# nothing churns); values come from credentials.env. Not created: vaultwarden (no secret: ADMIN_TOKEN unset),
# the optional Authelia OIDC keys and headlamp-oidc (OIDC is off; set up manually).
PG_HOST = "10.43.0.56:5432"


def openwebui_db_url(pw):
    return f"postgresql://openwebui:{urllib.parse.quote(pw, safe='')}@{PG_HOST}/openwebui"


P24_SECRETS = [
    ("postgres-superuser", "lab", lambda c: {"POSTGRES_PASSWORD": c["POSTGRES_SUPERUSER_PASSWORD"]}),
    ("postgres-openwebui", "lab", lambda c: {"PASSWORD": c["POSTGRES_OPENWEBUI_PASSWORD"]}),
    ("postgres-openwebui", "ai", lambda c: {"DATABASE_URL": openwebui_db_url(c["POSTGRES_OPENWEBUI_PASSWORD"])}),
    ("postgres-gitea", "lab", lambda c: {"PASSWORD": c["POSTGRES_GITEA_PASSWORD"]}),
    ("gitea-secrets", "lab", lambda c: {"SECRET_KEY": c["GITEA_SECRET_KEY"], "INTERNAL_TOKEN": c["GITEA_INTERNAL_TOKEN"],
                                        "JWT_SECRET": c["GITEA_JWT_SECRET"]}),
    ("authelia-secrets", "lab", lambda c: {"SESSION_SECRET": c["AUTHELIA_SESSION_SECRET"],
                                           "STORAGE_ENCRYPTION_KEY": c["AUTHELIA_STORAGE_ENCRYPTION_KEY"],
                                           "RESET_PASSWORD_JWT_SECRET": c["AUTHELIA_RESET_PASSWORD_JWT_SECRET"]}),
    ("grafana-admin", "lab", lambda c: {"GF_SECURITY_ADMIN_USER": c["GRAFANA_ADMIN_USER"],
                                        "GF_SECURITY_ADMIN_PASSWORD": c["GRAFANA_ADMIN_PASSWORD"]}),
    ("gatus-push", "lab", lambda c: {"GATUS_PUSH_TOKEN": c["GATUS_PUSH_TOKEN"]}),
    ("immich-secrets", "lab", lambda c: {"DB_PASSWORD": c["IMMICH_DB_PASSWORD"]}),
]
# a newly created Secret that a running pod reads only at start: restart that Deployment
P24_RESTART = {("gatus-push", "lab"): "gatus"}
GATUS_PUSH_ENV = os.path.join(CONF_DIR, "gatus-push.env")      # read (parsed) by the root backup scripts
GITEA_ENV = os.path.join(CONF_DIR, "gitea.env")                # read by bin/gitea-mirror.sh
ADGUARD_ENV = os.path.join(CONF_DIR, "adguard-user.env")       # read (parsed, validated) by admin-setup step 20
AUTHELIA_USERS = "/srv/lab/authelia/users.yml"                 # hostPath type File: Authelia starts once it exists
GITEA_URL = "http://10.43.0.57:3000"
RESTIC_PASS = "/root/.config/homelab/restic.pass"
PLAN = [
    "kubectl apply -k <repo>/k8s (namespaces, RBAC, workloads)",
    f"credentials: create {CREDS_FILE} (0600, dir 0700) with random values for any missing key; never printed",
    "secrets: open-webui-secret (ai), beszel-admin (lab)",
    f"scoped kubeconfig for gamewatch/tempguard from lab-pauser-token -> {SCOPED_KUBECONFIG} (0600), verified",
    "ntfy: wait Ready; exec `ntfy user add/change-pass` (admin + lab-publisher), `ntfy access`, one publisher token",
    f"ntfy: write NTFY_TOKEN/NTFY_URL to {os.path.join(CONF_DIR, 'ntfy.env')} (0600); secret ntfy-publisher (lab) for Gatus; restart gatus on change",
    "beszel: wait Ready; fetch hub public key + universal token via API; write beszel-agent.env (0600); restart user unit",
    f"headlamp: token for ServiceAccount headlamp-admin -> {HEADLAMP_TOKEN_FILE} (0600)",
    f"ollama: pull {MODELS[0]} (fallback {MODELS[1]}) via 127.0.0.1:11434 unless present; tiny generate; GPU check (size_vram)",
    "Phases 2-4 secrets (only the missing ones): " + ", ".join(f"{n} ({ns})" for n, ns, _ in P24_SECRETS)
    + f"; gatus-push token also to {GATUS_PUSH_ENV} (0600)",
    "postgres: wait Ready (skipped while paused); exec 10-app-roles.sh (idempotent roles/DBs openwebui, gitea)",
    f"authelia: if {AUTHELIA_USERS} is missing, argon2id hash from a throwaway pod (pinned authelia image, --random); "
    "write users.yml (0600); password -> credentials.env",
    f"adguard: if {ADGUARD_ENV} is missing, bcrypt hash the same way -> that file (0600); `sudo ./admin-setup.sh` installs it",
    f"gitea: wait Ready; create admin {CRED_FIXED['GITEA_ADMIN_USER']} (random password) and a mirror token -> {GITEA_ENV} (0600), once",
    f"restic: print where the password is ({RESTIC_PASS}, root) and how to copy it off-box; never read here",
    "cloudflared: if ~/.config/homelab/cloudflared.token exists (regular file you own, 0600, not a symlink) apply it as secret "
    "cloudflared-token (lab) via stdin; restart deploy/cloudflared on change; absent = skipped; token never printed",
    "wait for all deployments Ready (timeouts), print URL table, credential file paths and phone subscription steps",
]


def gen_secret(nbytes=24):
    return secrets.token_urlsafe(nbytes)


def write_private(path, text, dir_mode=0o700):
    """Write text to path as 0600 (parent dir 0700 when created here). Atomic, umask-proof."""
    d = os.path.dirname(path)
    os.makedirs(d, mode=dir_mode, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def render_env(d, header=""):
    lines = [header] if header else []
    lines += [f'{k}="{v}"' for k, v in d.items()]
    return "\n".join(lines) + "\n"


def ensure_credentials(path, gen=gen_secret):
    """Idempotent: keep existing values, generate only missing ones. Returns (dict, [generated keys])."""
    cur = _read_env(path)
    new = []
    for k, v in CRED_FIXED.items():
        if k not in cur:
            cur[k] = v
            new.append(k)
    for k, n in CRED_KEYS.items():
        if k not in cur:
            cur[k] = gen(n)
            new.append(k)
    if new:
        write_private(path, render_env(cur, "# homelab first-login credentials (0600). Generated by `lab bootstrap`."))
    return cur, new


def render_kubeconfig(server, ca_b64, token, user="lab-pauser", namespace="lab"):
    return f"""apiVersion: v1
kind: Config
clusters:
- name: homelab
  cluster:
    server: {server}
    certificate-authority-data: {ca_b64}
contexts:
- name: lab-pauser
  context: {{cluster: homelab, user: {user}, namespace: {namespace}}}
current-context: lab-pauser
users:
- name: {user}
  user:
    token: {token}
"""


def secret_manifest(name, namespace, data):
    return {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": namespace},
            "type": "Opaque", "stringData": dict(data)}


def parse_ntfy_token(output):
    m = re.search(r"\b(tk_[A-Za-z0-9]+)", output)
    return m.group(1) if m else None


def _step(msg):
    print(f"\n== {msg}", flush=True)


def _need(r, what):
    if r.returncode != 0:
        raise LabError(f"{what} failed: {(r.stderr or r.stdout).strip()[-400:]}", 1)
    return r


def apply_secret(name, namespace, data):
    r = kubectl(["apply", "-f", "-"], mutating=True, input=json.dumps(secret_manifest(name, namespace, data)))
    _need(r, f"apply secret {namespace}/{name}")


def secret_exists(name, namespace):
    return kubectl(["-n", namespace, "get", "secret", name, "-o", "name"]).returncode == 0


def wait_ready(ns, name, timeout=300):
    r = kubectl(["-n", ns, "rollout", "status", f"deploy/{name}", f"--timeout={timeout}s"], timeout=timeout + 15)
    return r.returncode == 0


def _scoped_kubeconfig():
    end = time.time() + 60
    while time.time() < end:
        r = kubectl(["-n", "lab", "get", "secret", "lab-pauser-token", "-o", "json"])
        if r.returncode == 0:
            d = json.loads(r.stdout).get("data", {})
            if d.get("token") and d.get("ca.crt"):
                srv = kubectl(["config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"]).stdout.strip()
                return render_kubeconfig(srv or "https://127.0.0.1:6443", d["ca.crt"],
                                         base64.b64decode(d["token"]).decode())
        time.sleep(2)
    raise LabError("lab-pauser-token has no token yet (is the apply done?)", 1)


def bootstrap_scoped_kubeconfig():
    _step("scoped kubeconfig for gamewatch/tempguard")
    text = _scoped_kubeconfig()
    try:
        same = open(SCOPED_KUBECONFIG).read() == text
    except OSError:
        same = False
    if same:
        print(f"unchanged: {SCOPED_KUBECONFIG}")
    else:
        write_private(SCOPED_KUBECONFIG, text)
        print(f"wrote {SCOPED_KUBECONFIG} (0600)")
    ok = run([KUBECTL, "--kubeconfig", SCOPED_KUBECONFIG, "-n", "lab", "get", "deploy"]).returncode == 0
    denied = run([KUBECTL, "--kubeconfig", SCOPED_KUBECONFIG, "-n", "lab", "get", "secrets"]).returncode != 0
    print(f"scope check: can list deployments={ok}, cannot read secrets={denied}")
    if not (ok and denied):
        raise LabError("scoped kubeconfig does not behave as least-privilege", 1)


def _ntfy(args, env=None, timeout=60):
    cmd = ["-n", "lab", "exec", "deploy/ntfy", "--"]
    if env:
        cmd += ["env"] + [f"{k}={v}" for k, v in env.items()]
    return kubectl(cmd + ["ntfy"] + args, timeout=timeout)


def bootstrap_ntfy(creds):
    _step("ntfy users, publisher token, Gatus secret")
    if not wait_ready("lab", "ntfy", 180):
        raise LabError("ntfy not Ready", 1)
    users = _ntfy(["user", "list"]).stdout
    for user, pw_key, role in ((creds["NTFY_ADMIN_USER"], "NTFY_ADMIN_PASSWORD", "admin"),
                               (creds["NTFY_PUBLISHER_USER"], "NTFY_PUBLISHER_PASSWORD", "user")):
        env = {"NTFY_PASSWORD": creds[pw_key]}
        if re.search(rf"user {re.escape(user)}\b", users):
            _need(_ntfy(["user", "change-pass", user], env), f"ntfy change-pass {user}")
        else:
            _need(_ntfy(["user", "add", f"--role={role}", user], env), f"ntfy add {user}")
        print(f"ntfy user {user} ({role}) ok")
    pub = creds["NTFY_PUBLISHER_USER"]
    _need(_ntfy(["access", pub, "lab-*", "write-only"]), "ntfy access")
    ntfy_env = os.path.join(CONF_DIR, "ntfy.env")
    cur = _read_env(ntfy_env)
    token = cur.get("NTFY_TOKEN")
    if not token or token not in _ntfy(["token", "list", pub]).stdout:
        r = _need(_ntfy(["token", "add", "--label=lab-notify", pub]), "ntfy token add")
        token = parse_ntfy_token(r.stdout + r.stderr)
        if not token:
            raise LabError("could not parse ntfy token from `ntfy token add`", 1)
        print("created a new publisher token")
    out = {"NTFY_URL": cur.get("NTFY_URL", "http://10.43.0.54"), "NTFY_TOKEN": token}
    if cur != out:
        write_private(ntfy_env, render_env(out, "# lab notify publisher token (0600)"))
        print(f"wrote {ntfy_env}")
    changed = not secret_exists("ntfy-publisher", "lab") or _secret_value("ntfy-publisher", "lab", "NTFY_TOKEN") != token
    if changed:
        apply_secret("ntfy-publisher", "lab", {"NTFY_TOKEN": token})
        _need(kubectl(["-n", "lab", "rollout", "restart", "deploy/gatus"], mutating=True), "restart gatus")
        print("secret ntfy-publisher updated; gatus restarted")
    else:
        print("secret ntfy-publisher current")


def _secret_value(name, ns, key):
    r = kubectl(["-n", ns, "get", "secret", name, "-o", "jsonpath={.data." + key + "}"])
    try:
        return base64.b64decode(r.stdout).decode() if r.returncode == 0 and r.stdout else None
    except ValueError:
        return None


def _beszel_api(path, token=None, body=None):
    hdr = {"Content-Type": "application/json"}
    if token:
        hdr["Authorization"] = token
    return json.loads(http("POST" if body is not None else "GET", BESZEL_HUB_URL + path, body, hdr, timeout=15))


def bootstrap_beszel(creds):
    _step("Beszel agent pairing")
    if not wait_ready("lab", "beszel", 240):
        raise LabError("beszel not Ready", 1)
    try:
        tok = None
        for _ in range(10):  # the first-user creation runs right after the hub starts
            try:
                tok = _beszel_api(f"/api/collections/{BESZEL_USER_COLLECTION}/auth-with-password",
                                  body={"identity": creds["BESZEL_EMAIL"], "password": creds["BESZEL_PASSWORD"]})["token"]
                break
            except Exception:
                time.sleep(3)
        if not tok:
            raise RuntimeError("login to the hub failed")
        key = _beszel_api("/api/beszel/getkey", tok)["key"]
        ut = _beszel_api(f"/api/beszel/universal-token?token={creds['BESZEL_AGENT_TOKEN']}&enable=1&permanent=1", tok)
        agent_token = ut.get("token") or creds["BESZEL_AGENT_TOKEN"]
    except Exception as e:
        print(f"WARN: automatic Beszel pairing failed ({e}).\n"
              f"      Manual: open the hub, log in as {creds['BESZEL_EMAIL']} (password in {CREDS_FILE}),\n"
              f"      Add System -> copy the public key and token into {BESZEL_ENV} as KEY=/TOKEN=,\n"
              f"      HUB_URL={BESZEL_HUB_URL}; then: systemctl --user restart beszel-agent")
        return
    text = render_env({"HUB_URL": BESZEL_HUB_URL, "TOKEN": agent_token, "KEY": key}, "# beszel-agent pairing (0600)")
    try:
        same = open(BESZEL_ENV).read() == text
    except OSError:
        same = False
    if not same:
        write_private(BESZEL_ENV, text)
        print(f"wrote {BESZEL_ENV}")
    r = run(["systemctl", "--user", "restart" if not same else "start", "beszel-agent.service"], mutating=True)
    print("beszel-agent " + ("restarted" if r.returncode == 0 else f"restart failed: {r.stderr.strip()}"))


# ---------------------------------------------------------------- bootstrap: Phases 2-4
def save_creds(path, updates):
    """Add/replace keys in credentials.env (0600), keeping every other value."""
    cur = _read_env(path)
    cur.update(updates)
    write_private(path, render_env(cur, "# homelab first-login credentials (0600). Generated by `lab bootstrap`."))


def ensure_p24_secrets(creds):
    """Create each Phases 2-4 Secret that does not exist yet (never overwrite). Returns the created (name, ns)."""
    created = []
    for name, ns, build in P24_SECRETS:
        if secret_exists(name, ns):
            continue
        apply_secret(name, ns, build(creds))
        created.append((name, ns))
        print(f"created secret {ns}/{name}")
        dep = P24_RESTART.get((name, ns))
        if dep:
            kubectl(["-n", ns, "rollout", "restart", f"deploy/{dep}"], mutating=True)
            print(f"  {ns}/{dep} restarted to read it")
    if not created:
        print("Phases 2-4 secrets: all present (unchanged)")
    return created


def write_if_changed(path, text):
    try:
        same = open(path).read() == text
    except OSError:
        same = False
    if not same:
        write_private(path, text)
    return not same


def bootstrap_p24_secrets(creds):
    _step("Phases 2-4 secrets")
    ensure_p24_secrets(creds)
    if write_if_changed(GATUS_PUSH_ENV, render_env({"GATUS_PUSH_TOKEN": creds["GATUS_PUSH_TOKEN"]},
                                                   "# Gatus push token for the host backup heartbeat (0600)")):
        print(f"wrote {GATUS_PUSH_ENV}")


def _replicas(ns, kind, name):
    r = kubectl(["-n", ns, "get", kind, name, "-o", "jsonpath={.spec.replicas}"])
    return int(r.stdout) if r.returncode == 0 and r.stdout.strip().isdigit() else None


def bootstrap_postgres():
    _step("Postgres app roles and databases")
    n = _replicas("lab", "statefulset", "postgres")
    if not n:
        print("postgres is scaled to 0 (paused) or absent: skipped; re-run `lab bootstrap` after `lab resume`")
        return
    r = kubectl(["-n", "lab", "rollout", "status", "statefulset/postgres", "--timeout=240s"], timeout=255)
    if r.returncode != 0:
        raise LabError("postgres not Ready (missing secret? `kubectl -n lab describe pod postgres-0`)", 1)
    # initdb runs the script on an empty data dir only; this makes it idempotent on an existing one too
    r = _need(kubectl(["-n", "lab", "exec", "postgres-0", "--", "/docker-entrypoint-initdb.d/10-app-roles.sh"], timeout=60),
              "10-app-roles.sh")
    print((r.stdout.strip().splitlines() or ["roles ok"])[-1])


def parse_authelia_hash(output):
    """`authelia crypto hash generate <alg> --password ...` prints 'Digest: Y'. Only the digest is parsed."""
    dg = re.search(r"Digest:\s*(\S+)", output)
    return dg.group(1) if dg else None


# Runs inside the pod: the password is read from stdin into an unexported shell variable, so it is never in the
# pod spec, kubectl argv or env, and the only thing printed is the digest line.
_HASH_SCRIPT = 'IFS= read -r PW && exec authelia crypto hash generate "$@" --password="$PW" --no-confirm'


def authelia_hash(alg_args):
    """Hash a fresh random password with the pinned Authelia image in a throwaway pod (the Authelia Deployment
    itself cannot be used: it waits for users.yml). The password is generated here and sent on the pod's stdin;
    `--random` is not used because it prints the password to container stdout, which the CRI writes to
    /var/log/pods on the node. The plaintext never leaves this process except as that stdin stream."""
    img = kubectl(["-n", "lab", "get", "deploy", "authelia", "-o",
                   "jsonpath={.spec.template.spec.containers[0].image}"]).stdout.strip()
    if "@sha256:" not in img:
        raise LabError("authelia Deployment image not found (apply -k first)", 1)
    pw = secrets.token_urlsafe(18)                      # 24 chars, 144 bits
    name = "authelia-hash-" + secrets.token_hex(3)
    over = {"spec": {"automountServiceAccountToken": False, "enableServiceLinks": False,
                     "securityContext": {"runAsNonRoot": True, "runAsUser": 1000, "runAsGroup": 1000,
                                         "seccompProfile": {"type": "RuntimeDefault"}},
                     "containers": [{"name": name, "securityContext": {
                         "allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                         "capabilities": {"drop": ["ALL"]}},
                         "resources": {"requests": {"memory": "96Mi", "cpu": "100m"},
                                       "limits": {"memory": "128Mi", "cpu": "500m"}}}]}}
    r = kubectl(["-n", "lab", "run", name, "--rm", "-i", "--quiet", "--restart=Never", f"--image={img}",
                 "--override-type=strategic", "--overrides", json.dumps(over), "--command", "--",
                 "sh", "-c", _HASH_SCRIPT, "hash", *alg_args], timeout=300, input=pw + "\n")
    # Any --random* flag makes authelia ignore --password and print its own; never accept that digest.
    randomized = "Random Password" in (r.stdout or "") or "Random Password" in (r.stderr or "")
    dg = None if randomized else parse_authelia_hash(r.stdout)
    if not dg:
        kubectl(["-n", "lab", "delete", "pod", name, "--ignore-not-found", "--wait=false"])
        err = ("authelia generated its own random password (a --random* flag is set); output discarded" if randomized
               else (r.stderr or "no Digest in output").replace(pw, "<redacted>").strip()[-200:])
        raise LabError(f"authelia hash pod failed: {err}", 1)
    return pw, dg


def render_authelia_users(user, digest):
    return ("# Authelia users (file backend). Written by `lab bootstrap`; never committed. Change the password with\n"
            "# `authelia crypto hash generate argon2` and restart deploy/authelia (watch: false).\n"
            f"users:\n  {user}:\n    displayname: \"{user}\"\n    password: \"{digest}\"\n"
            f"    email: {user}@homelab.lan\n    groups: [admins]\n")


def bootstrap_authelia(creds):
    _step("Authelia user")
    d = os.path.dirname(AUTHELIA_USERS)
    if os.path.exists(AUTHELIA_USERS):
        print(f"unchanged: {AUTHELIA_USERS}")
        return
    if not os.access(d, os.W_OK):
        print(f"WARN: cannot write {d} as {os.environ.get('USER', 'this user')} (it is uid 1000's, 0700).\n"
              f"      Manual: create users.yml there with the digest from\n"
              f"      pipe a password you chose into a throwaway pod (never --random: it logs the password on the node):\n"
              f"      read -rs PW; echo \"$PW\" | kubectl -n lab run authelia-hash --rm -i --quiet --restart=Never "
              f"--image=<authelia image> --command -- sh -c 'IFS= read -r PW && exec authelia crypto hash generate "
              f"argon2 --password=\"$PW\" --no-confirm'")
        return
    pw, dg = authelia_hash(["argon2", "--variant", "argon2id", "--iterations", "3", "--memory", "32768",
                            "--parallelism", "2"])
    user = creds["AUTHELIA_USER"]
    save_creds(CREDS_FILE, {"AUTHELIA_USER_PASSWORD": pw})
    write_private(AUTHELIA_USERS, render_authelia_users(user, dg), dir_mode=0o700)
    print(f"wrote {AUTHELIA_USERS} (0600); login {user}, password AUTHELIA_USER_PASSWORD in {CREDS_FILE}")
    kubectl(["-n", "lab", "rollout", "restart", "deploy/authelia"], mutating=True)


def bootstrap_adguard(creds):
    _step("AdGuard Home UI user")
    if os.path.exists(ADGUARD_ENV):
        print(f"unchanged: {ADGUARD_ENV} (`sudo ./admin-setup.sh` installs it if AdGuard has no user yet)")
        return
    pw, dg = authelia_hash(["bcrypt", "--cost", "10"])
    if not re.fullmatch(r"\$2[aby]\$\d\d\$[./A-Za-z0-9]{53}", dg):
        raise LabError("unexpected bcrypt digest format from authelia", 1)
    save_creds(CREDS_FILE, {"ADGUARD_PASSWORD": pw})
    write_private(ADGUARD_ENV, render_env({"ADGUARD_USER": creds["ADGUARD_USER"], "ADGUARD_PASSWORD_HASH": dg},
                                          "# AdGuard Home UI user (0600): name + bcrypt hash; admin-setup step 20 reads it"))
    print(f"wrote {ADGUARD_ENV}; password ADGUARD_PASSWORD in {CREDS_FILE}.\n"
          "      Next: `sudo ./admin-setup.sh` adds the user to AdGuardHome.yaml and serves :8450")


def parse_gitea_password(output):
    m = re.search(r"generated random password is '([^']+)'", output)
    return m.group(1) if m else None


def _gitea(args, timeout=60):
    return kubectl(["-n", "lab", "exec", "deploy/gitea", "--", "gitea", *args], timeout=timeout)


def bootstrap_gitea(creds):
    _step("Gitea admin and mirror token")
    if not _replicas("lab", "deployment", "gitea"):
        print("gitea is scaled to 0 (paused) or absent: skipped; re-run `lab bootstrap` after `lab resume`")
        return
    if not wait_ready("lab", "gitea", 300):
        raise LabError("gitea not Ready", 1)
    user = creds["GITEA_ADMIN_USER"]
    listing = _need(_gitea(["admin", "user", "list", "--admin"]), "gitea admin user list").stdout
    if re.search(rf"^\s*\d+\s+{re.escape(user)}\s", listing, re.M):
        print(f"gitea admin {user} exists")
    else:
        r = _need(_gitea(["admin", "user", "create", "--admin", "--username", user, "--email", f"{user}@homelab.lan",
                          "--random-password", "--must-change-password=false"]), "gitea admin user create")
        pw = parse_gitea_password(r.stdout + r.stderr)
        if pw:
            save_creds(CREDS_FILE, {"GITEA_ADMIN_PASSWORD": pw})
        print(f"created gitea admin {user}" + (f" (password GITEA_ADMIN_PASSWORD in {CREDS_FILE})" if pw else
                                               " (password not parsed: reset with `gitea admin user change-password`)"))
    if os.path.exists(GITEA_ENV):
        print(f"unchanged: {GITEA_ENV}")
        return
    tok = _need(_gitea(["admin", "user", "generate-access-token", "--username", user, "--token-name",
                        f"lab-mirror-{datetime.now():%Y%m%d%H%M%S}", "--scopes", "write:repository,read:user", "--raw"]),
                "gitea generate-access-token").stdout.strip().splitlines()[-1:]
    if not tok or not re.fullmatch(r"[0-9a-f]{40}", tok[0]):
        raise LabError("could not parse the gitea access token", 1)
    write_private(GITEA_ENV, render_env({"GITEA_URL": GITEA_URL, "GITEA_TOKEN": tok[0], "GITEA_OWNER": user},
                                        "# Gitea admin API token for bin/gitea-mirror.sh (0600)"))
    print(f"wrote {GITEA_ENV}. Mirrors: put the fine-grained GitHub PAT in {os.path.join(CONF_DIR, 'github-mirror.token')}"
          " (0600), then run bin/gitea-mirror.sh")


def restic_steps():
    return ["Backups (restic, root):",
            f"  password: {RESTIC_PASS} (created by admin-setup, root 0600). Copy it off-box ONCE:",
            f"    sudo cat {RESTIC_PASS}   -> your password manager (not Vaultwarden: it is inside the backup)",
            "  off-site: the Drive copy starts once root has an rclone remote named gdrive (see macos/README.md)."]


CLOUDFLARED_TOKEN_MAX = 4096


def cloudflared_token_path():
    return os.path.join(CONF_DIR, "cloudflared.token")


def read_cloudflared_token(path):
    """Token string, or None (with a message) if the file is absent or unsafe; LabError if the content is malformed.
    Opens with O_NOFOLLOW and checks the open fd, so a symlink cannot be followed or swapped in; O_NONBLOCK keeps a FIFO
    from hanging the open (it is then refused as not a regular file). Files over 4096 bytes are refused."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        print(f"cloudflared: no {path}: skipped (tunnel not configured)")
        return None
    except OSError as e:
        print(f"cloudflared: refusing {path}: not a plain readable file ({e.strerror}); skipped", file=sys.stderr)
        return None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            print(f"cloudflared: refusing {path}: must be a regular file owned by you; skipped", file=sys.stderr)
            return None
        if st.st_mode & 0o077:
            print(f"cloudflared: refusing {path}: mode {stat.S_IMODE(st.st_mode):04o} is too open "
                  f"(run `chmod 600 {path}`); skipped", file=sys.stderr)
            return None
        if st.st_size > CLOUDFLARED_TOKEN_MAX:
            print(f"cloudflared: refusing {path}: too large (over {CLOUDFLARED_TOKEN_MAX} bytes); skipped", file=sys.stderr)
            return None
        data = f.read(CLOUDFLARED_TOKEN_MAX + 1)
    if len(data) > CLOUDFLARED_TOKEN_MAX:
        print(f"cloudflared: refusing {path}: too large (over {CLOUDFLARED_TOKEN_MAX} bytes); skipped", file=sys.stderr)
        return None
    try:
        token = data.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise LabError(f"{path} must hold the tunnel token alone (plain text)", 1) from None
    if not token or re.search(r"\s", token):
        raise LabError(f"{path} must hold the tunnel token alone (non-empty, no inner whitespace)", 1)
    return token


def bootstrap_cloudflared():
    _step("cloudflared tunnel token")
    if DRY:
        print("DRY-RUN: would apply secret lab/cloudflared-token from the token file (content never printed)")
        return
    token = read_cloudflared_token(cloudflared_token_path())
    if token is None:
        return
    # The token travels only on stdin and in kubectl's stdout; the errors below never include either.
    r = kubectl(["create", "secret", "generic", "cloudflared-token", "-n", "lab", "--from-file=token=/dev/stdin",
                 "--dry-run=client", "-o", "yaml"], input=token)
    if r.returncode != 0 or not r.stdout:
        raise LabError(f"render secret cloudflared-token failed (rc {r.returncode})", 1)
    if _secret_value("cloudflared-token", "lab", "token") == token:
        print("secret cloudflared-token current")
        return
    # server-side apply: no kubectl.kubernetes.io/last-applied-configuration annotation, so the token is not copied
    a = kubectl(["apply", "--server-side", "--force-conflicts", "--field-manager=homelab-bootstrap", "-f", "-"],
                mutating=True, input=r.stdout)
    if a.returncode != 0:
        raise LabError(f"apply secret lab/cloudflared-token failed (rc {a.returncode})", 1)
    if kubectl(["-n", "lab", "get", "deploy", "cloudflared", "-o", "name"]).returncode == 0:
        _need(kubectl(["-n", "lab", "rollout", "restart", "deploy/cloudflared"], mutating=True), "restart cloudflared")
        print("secret cloudflared-token updated; cloudflared restarted")
    else:
        print("secret cloudflared-token updated")


def make_headlamp_token(duration="24h"):
    r = kubectl(["-n", "lab", "create", "token", "headlamp-admin", f"--duration={duration}"])
    if r.returncode != 0:
        raise LabError("cannot create Headlamp token: " + (r.stderr or r.stdout).strip(), 1)
    write_private(HEADLAMP_TOKEN_FILE, r.stdout.strip() + "\n")
    return r.stdout.strip()


def cmd_headlamp_token(args):
    """Writes a fresh 24h token to a 0600 file and prints the path; --print puts the token on stdout."""
    tok = make_headlamp_token()
    print(tok if "--print" in args else f"{HEADLAMP_TOKEN_FILE} (24h token, 0600; `lab headlamp-token --print` for stdout)")
    return 0


def ollama_models():
    try:
        return [m["name"] for m in json.loads(http("GET", cfg()["OLLAMA_URL"] + "/api/tags")).get("models", [])]
    except Exception:
        return None


def pull_model(model):
    req = urllib.request.Request(cfg()["OLLAMA_URL"] + "/api/pull", method="POST",
                                 data=json.dumps({"model": model, "stream": True}).encode())
    last = ""
    with urllib.request.urlopen(req, timeout=3600) as r:
        for raw in r:
            ev = json.loads(raw)
            if ev.get("error"):
                raise LabError(f"pull {model}: {ev['error']}", 1)
            line = ev.get("status", "")
            if ev.get("total"):
                line += f" {ev.get('completed', 0) * 100 // ev['total']}%"
            if line != last:
                print("  " + line, flush=True)
                last = line


def gpu_backend_line():
    j = run(["journalctl", "-u", "ollama", "-b", "--no-pager", "-g", "library=|vulkan|inference compute"], 10).stdout
    hits = [l.split("]", 1)[-1].strip() for l in j.splitlines() if re.search(r"library=|inference compute", l)]
    return (hits[-1][:110] if hits else "no backend line in journal (journalctl access?)")


def bootstrap_ollama():
    _step("Ollama model and GPU check")
    have = ollama_models()
    if have is None:
        print("WARN: ollama API not reachable on 127.0.0.1:11434; skipping")
        return
    model = next((m for m in MODELS if m in have), None)
    for cand in ([] if model else MODELS):
        try:
            print(f"pulling {cand}")
            pull_model(cand)
            model = cand
            break
        except (LabError, OSError) as e:
            print(f"WARN: {cand}: {e}")
    if not model:
        print("WARN: no model available")
        return
    print(f"model present: {model}")
    try:
        http("POST", cfg()["OLLAMA_URL"] + "/api/generate",
             {"model": model, "prompt": "hi", "stream": False, "keep_alive": "30s",
              "options": {"num_predict": 4}}, timeout=300)
        ps = json.loads(http("GET", cfg()["OLLAMA_URL"] + "/api/ps")).get("models", [])
        vram = max([m.get("size_vram", 0) for m in ps] or [0])
        print(f"GPU check: size_vram={vram // 2**20} MiB -> " +
              ("PASS (model is on the GPU)" if vram > 0 else
               "FAIL (CPU only: check OLLAMA_VULKAN=1 and `journalctl -u ollama`)"))
        print("backend: " + gpu_backend_line())
    except Exception as e:
        print(f"WARN: generate/GPU check failed: {e}")


def phone_steps(creds, ts):
    return ["iPhone (ntfy iOS app):",
            "  1. App Store: install ntfy; Tailscale must be installed and connected on the phone",
            f"  2. ntfy -> Settings -> Default server (or 'Use another server' when subscribing): https://{ts}:8446",
            f"  3. Login: user {creds['NTFY_ADMIN_USER']}, password = NTFY_ADMIN_PASSWORD in {CREDS_FILE}",
            "  4. Subscribe to topics: lab-alerts (pauses, thermal, Gatus failures), lab-info (resume/status)",
            "  Instant iOS push: the server relays a poll-request hint (topic hash, no message content) via",
            "  upstream-base-url https://ntfy.sh; the phone then fetches the message from the tailnet server.",
            "  The phone must be on Tailscale to read messages. Android needs no relay."]


def cmd_bootstrap(args):
    c = cfg()
    if DRY:
        print("bootstrap --dry-run: planned actions (nothing touched, no cluster needed)")
        for i, p in enumerate(PLAN, 1):
            print(f"  {i}. {p}")
        print("\nPhone (ntfy):")
        print("\n".join("  " + l for l in phone_steps(CRED_FIXED, c["TS_HOST"])))
        print("\n" + "\n".join(restic_steps()))
        return 0
    if not os.path.exists(os.path.join(HOME, ".kube/config")):
        raise LabError("~/.kube/config missing: run admin-setup first", 3)
    if not k3s_active():
        raise LabError("k3s is not running: `lab on` (or re-run admin-setup)", 3)
    if kubectl(["get", "nodes", "--no-headers"]).returncode != 0:
        raise LabError("kubectl cannot reach the cluster", 3)
    _step("apply manifests")
    _need(kubectl(["apply", "-k", os.path.join(c["LAB_REPO"], "k8s")], mutating=True, timeout=180), "kubectl apply -k")
    _step("credentials and secrets")
    os.makedirs(SECRETS_DIR, mode=0o700, exist_ok=True)
    os.chmod(CONF_DIR, 0o700)
    creds, new = ensure_credentials(CREDS_FILE)
    print(f"{CREDS_FILE}: {'generated ' + ', '.join(new) if new else 'unchanged'}")
    if not secret_exists("open-webui-secret", "ai"):
        apply_secret("open-webui-secret", "ai", {"WEBUI_SECRET_KEY": creds["OPEN_WEBUI_SECRET_KEY"]})
        print("created secret ai/open-webui-secret")
    beszel_sec = {"USER_EMAIL": creds["BESZEL_EMAIL"], "USER_PASSWORD": creds["BESZEL_PASSWORD"]}
    if not secret_exists("beszel-admin", "lab"):
        apply_secret("beszel-admin", "lab", beszel_sec)
        kubectl(["-n", "lab", "rollout", "restart", "deploy/beszel"], mutating=True)
        print("created secret lab/beszel-admin; beszel restarted")
    failures = []
    for name, fn in (("scoped kubeconfig", bootstrap_scoped_kubeconfig),
                     ("ntfy", lambda: bootstrap_ntfy(creds)),
                     ("beszel", lambda: bootstrap_beszel(creds)),
                     ("headlamp", lambda: (_step("Headlamp login token"),
                                           make_headlamp_token(), print(f"token file: {HEADLAMP_TOKEN_FILE}"))),
                     ("ollama", bootstrap_ollama),
                     ("phases 2-4 secrets", lambda: bootstrap_p24_secrets(creds)),
                     ("postgres", bootstrap_postgres),
                     ("authelia", lambda: bootstrap_authelia(creds)),
                     ("adguard", lambda: bootstrap_adguard(creds)),
                     ("gitea", lambda: bootstrap_gitea(creds)),
                     ("cloudflared", bootstrap_cloudflared)):
        try:
            fn()
        except LabError as e:
            print(f"FAIL {name}: {e}", file=sys.stderr)
            failures.append(name)
    _step("waiting for deployments")
    for ns, d in DEPLOYS:
        okd = wait_ready(ns, d, 240)
        print(f"  {ns}/{d}: {'Ready' if okd else 'NOT READY'}")
        if not okd:
            failures.append(f"{ns}/{d}")
    _step("done")
    cmd_urls([])
    print(f"\ncredentials:   {CREDS_FILE}\nheadlamp:      {HEADLAMP_TOKEN_FILE}\nntfy token:    {os.path.join(CONF_DIR, 'ntfy.env')}"
          f"\nbeszel agent:  {BESZEL_ENV}\nkubeconfig:    {SCOPED_KUBECONFIG}"
          f"\ngitea token:   {GITEA_ENV}\nadguard user:  {ADGUARD_ENV}\ngatus push:    {GATUS_PUSH_ENV}")
    print("Open WebUI: the first account you sign up becomes admin. Beszel login: " + creds["BESZEL_EMAIL"])
    print(f"Grafana ({creds['GRAFANA_ADMIN_USER']}), Authelia ({creds['AUTHELIA_USER']}), Gitea ({creds['GITEA_ADMIN_USER']}), "
          f"AdGuard ({creds['ADGUARD_USER']}): passwords in {CREDS_FILE}.")
    print("Vaultwarden: first account only: kubectl -n lab set env deploy/vaultwarden SIGNUPS_ALLOWED=true, sign up on :8452,"
          " then `lab apply` (back to false).")
    print("\n" + "\n".join(restic_steps()))
    print("\nPhone (ntfy):")
    print("\n".join("  " + l for l in phone_steps(creds, c["TS_HOST"])))
    if failures:
        print("\nFAILED: " + ", ".join(failures), file=sys.stderr)
        return 1
    return 0


HELP = """lab - homelab control
  lab status                         k3s, pause state, tiers, Ollama, temp, slice memory
  lab limits                         caps: configured vs live vs usage
  lab limits set KEY VALUE [--persist]
  lab pause [--reason game|thermal|manual]   lab resume [--reason ...]
                                     pause: suspend CronJobs, scale pause+ondemand tiers to 0 (order 10 then 20),
                                     slice -> paused profile; resume: reverse order, slice -> active profile
  lab up|down monitoring|media       ondemand groups (Prometheus+Grafana | Jellyfin); `up` refused while paused
  lab off [--hard]   lab on          manual soft pause / k3s stop (hard); restore (waits <=30s for restic)
  lab urls                           tailnet URLs and `tailscale serve status`
  lab apply                          kubectl apply -k k8s
  lab gamewatch [--poll S] [--resume-delay S] [--once]
  lab tempguard tick                 one temperature-guard step
  lab notify low|default|high TITLE MSG
  lab mem [--samples N --interval S] idle RAM measurement (limit 2800 MiB)
  lab headlamp-token [--print]       24h Headlamp login token (file path; --print for stdout)
  lab bootstrap [--dry-run]          one-time idempotent setup after admin-setup (secrets, ntfy, Beszel, model,
                                     Postgres roles, Authelia/AdGuard/Gitea users); then re-run admin-setup once
Global: --dry-run prints mutating actions instead of doing them.
Exit codes: 0 ok, 1 failure, 2 usage, 3 needs sudo rule / k3s absent."""


def main(argv=None):
    global DRY
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--dry-run" in argv:
        DRY = True
        argv.remove("--dry-run")
    if not argv or argv[0] in ("help", "-h", "--help"):
        print(HELP)
        return 0
    cmd, rest = argv[0], argv[1:]
    table = {
        "status": cmd_status, "limits": cmd_limits, "gamewatch": cmd_gamewatch,
        "tempguard": cmd_tempguard, "on": cmd_on, "off": cmd_off, "urls": cmd_urls,
        "apply": cmd_apply, "notify": cmd_notify, "mem": cmd_mem, "bootstrap": cmd_bootstrap,
        "headlamp-token": cmd_headlamp_token,
        "pause": lambda a: cmd_pause_resume("pause", a),
        "resume": lambda a: cmd_pause_resume("resume", a),
        "up": lambda a: cmd_up_down("up", a),
        "down": lambda a: cmd_up_down("down", a),
    }
    if cmd not in table:
        print(f"lab: unknown command {cmd!r}\n\n{HELP}", file=sys.stderr)
        return 2
    try:
        return table[cmd](rest) or 0
    except LabError as e:
        print(f"lab: {e}", file=sys.stderr)
        return e.code
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
