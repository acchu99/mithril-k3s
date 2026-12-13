#!/usr/bin/env bash
# Stage 04 static check: render k8s/ and assert the design's invariants.
# 7 tier convention, 8 PriorityClasses, 9 lab-pauser least privilege + CronJob admission policy (Phases 2-4, M0).
# 10-16 Phases 2-4 apps: core/ondemand classes, tiers + pause order, hostPaths, no literal secrets, container
# hardening, pg_dump CronJob contract, tailscale serve targets; check 4 covers the .56-.63 ClusterIPs and check 6
# the memory budget. Image pins: check-images.sh.
# Memory budget (check 6) depends on the hardware you chose, never on a built-in machine:
#   (default)                          full-host: print the totals, enforce only requests <= limits per container
#   HOMELAB_PROFILE=compact            the 16 GiB shared-desktop preset: always-tier requests <= 1024 Mi, always limits <= 3584 Mi
#                                      (paused MemoryHigh), all non-manual requests <= 3584 Mi, limits <= 6144 Mi (active MemoryMax)
#   HOMELAB_MEM_BUDGET_MI=<MiB>        an explicit ceiling for the limits of every non-manual workload up at once;
#                                      replaces the 6144 of the compact preset when both are set
# Needs kubectl or kustomize; structural checks (2-9) also need python3 with PyYAML
# (skipped with a WARN if PyYAML is missing, e.g. on a bare host). Optional: kubeconform.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
fail=0
say() { printf '%s\n' "$*"; }

if command -v kubectl >/dev/null 2>&1; then render=(kubectl kustomize k8s)
elif command -v kustomize >/dev/null 2>&1; then render=(kustomize build k8s)
else say "FAIL no kubectl or kustomize installed"; exit 1; fi

out=$(mktemp); trap 'rm -f "$out"' EXIT
if "${render[@]}" >"$out"; then say "PASS 1 kustomize renders"; else say "FAIL 1 kustomize render"; exit 1; fi

KC="${KUBECONFORM:-$(command -v kubeconform || true)}"
[ -z "$KC" ] && [ -x "$HOME/.cache/homelab-tools/kubeconform/kubeconform" ] && KC="$HOME/.cache/homelab-tools/kubeconform/kubeconform"
if [ -n "$KC" ]; then
  if "$KC" -strict -summary -ignore-missing-schemas <"$out" >/dev/null; then say "PASS kubeconform"; else say "FAIL kubeconform"; fail=1; fi
else say "skip kubeconform (not installed)"; fi

if ! python3 -c 'import yaml' 2>/dev/null; then
  say "WARN checks 2-16 skipped: python3 PyYAML missing"
  grep -E '^\s*-?\s*image:' "$out" | grep -qE ':latest$' && { say "FAIL 2 :latest image"; fail=1; }
  [ "$fail" = 0 ] && say "check ok (partial)"; exit "$fail"
fi

python3 -I - "$out" <<'PY' || fail=1
import sys, os, re, yaml
docs = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d]
bad = []
def mem(s):
    m = re.fullmatch(r"(\d+)(Mi|Gi)", s); return int(m[1]) * (1024 if m[2] == "Gi" else 1)
cips = {}
# static ClusterIPs: Phase 1 .50-.55, Phases 2-4 .56-.63 (plan section 2). Immich Services stay dynamic.
want = {"glance": ("10.43.0.50", 8080), "open-webui": ("10.43.0.51", 8080), "beszel": ("10.43.0.52", 8090),
        "gatus": ("10.43.0.53", 8080), "ntfy": ("10.43.0.54", 80), "headlamp": ("10.43.0.55", 4466),
        "postgres": ("10.43.0.56", 5432), "gitea": ("10.43.0.57", 3000), "authelia": ("10.43.0.58", 9091),
        "caddy": ("10.43.0.59", 8080), "vaultwarden": ("10.43.0.60", 80), "prometheus": ("10.43.0.61", 9090),
        "grafana": ("10.43.0.62", 3000), "jellyfin": ("10.43.0.63", 8096)}
# memory per tier [requests, limits] in Mi; replicas: 0 workloads count as 1 (they can all be up at once)
budget = {t: [0, 0] for t in ("always", "pause", "ondemand", "manual")}
svc_ports = {}
seen = set()
TIERS = ("always", "pause", "ondemand", "manual")
GROUPS = ("monitoring", "media")
pcs = {}
for d in docs:
    k, n = d["kind"], d["metadata"]["name"]
    if k == "PriorityClass":
        pcs[n] = d
    if k in ("Deployment", "StatefulSet", "CronJob"):
        # tier convention (k8s/priorityclasses.yaml)
        md = d["metadata"]; labels = md.get("labels", {}); tier = labels.get("homelab/tier")
        pod = d["spec"]["jobTemplate"]["spec"]["template"] if k == "CronJob" else d["spec"]["template"]
        if tier not in TIERS: bad.append(f"7 {k} {n}: homelab/tier {tier!r} not in {TIERS}")
        if pod["metadata"].get("labels", {}).get("homelab/tier") != tier: bad.append(f"7 {k} {n}: pod template tier differs")
        if k != "CronJob" and tier in ("pause", "ondemand") and (md.get("annotations") or {}).get("homelab/pause-order") not in ("10", "20"):
            bad.append(f"7 {k} {n}: {tier} tier needs annotation homelab/pause-order \"10\" or \"20\"")
        if tier == "ondemand" and labels.get("homelab/ondemand-group") not in GROUPS: bad.append(f"7 {k} {n}: ondemand needs homelab/ondemand-group in {GROUPS}")
        if tier == "manual" and d["spec"].get("replicas") != 0: bad.append(f"7 {k} {n}: manual tier must be replicas: 0")
        if tier == "ondemand" and d["spec"].get("replicas", 1) != 0: bad.append(f"7 {k} {n}: ondemand must default to replicas: 0")
        pc = pod["spec"].get("priorityClassName")
        if pc == "homelab-core":  # Guaranteed QoS: requests == limits for every container
            for c in pod["spec"]["containers"]:
                r = c.get("resources", {})
                if not r.get("limits") or r.get("requests") != r.get("limits"): bad.append(f"7 {n}: homelab-core pod not Guaranteed ({c['name']})")
        if tier == "ondemand" and pc != "homelab-ondemand": bad.append(f"7 {n}: ondemand pods use priorityClassName homelab-ondemand")
    if k in ("Deployment", "StatefulSet", "CronJob"):
        spec = d["spec"]
        pod = spec["jobTemplate"]["spec"]["template"] if k == "CronJob" else spec["template"]
        tier = d["metadata"].get("labels", {}).get("homelab/tier")
        if k == "Deployment" and spec.get("strategy", {}).get("type") != "Recreate": bad.append(f"3 {n}: strategy not Recreate")
        for o in (d, pod):
            if o["metadata"].get("labels", {}).get("homelab/tier") not in TIERS: bad.append(f"3 {n}: tier label")
        ps = pod["spec"]
        inits = ps.get("initContainers", [])
        for c in inits + ps["containers"]:
            init = c in inits
            img = c["image"]
            if ":" not in img.rsplit("/", 1)[-1] or img.endswith(":latest"): bad.append(f"2 {n}: image {img} untagged/latest")
            r = c.get("resources", {})
            for s in ("requests", "limits"):
                for res in ("memory", "cpu"):
                    if res not in r.get(s, {}): bad.append(f"3 {n}/{c['name']}: {s}.{res} missing")
            if k != "CronJob" and not init and "readinessProbe" not in c: bad.append(f"3 {n}: readinessProbe")
            # 14 hardening on every container: no privilege escalation, all capabilities dropped, nothing added
            # (caddy only keeps NET_BIND_SERVICE in the bounding set for its file capability, see its deployment)
            sc = c.get("securityContext", {})
            if sc.get("allowPrivilegeEscalation") is not False: bad.append(f"14 {n}/{c['name']}: allowPrivilegeEscalation must be false")
            if "ALL" not in sc.get("capabilities", {}).get("drop", []): bad.append(f"14 {n}/{c['name']}: capabilities.drop must include ALL")
            if set(sc.get("capabilities", {}).get("add", [])) - ({"NET_BIND_SERVICE"} if n == "caddy" else set()):
                bad.append(f"14 {n}/{c['name']}: capabilities.add not allowed")
            if sc.get("privileged"): bad.append(f"14 {n}/{c['name']}: privileged")
            # 13 no literal secrets: secret-looking env vars come from a Secret (valueFrom), never a value
            for e in c.get("env", []):
                if re.search(r"(PASSWORD|PASSWD|SECRET|TOKEN|_KEY)$", e["name"]) and "value" in e:
                    bad.append(f"13 {n}/{c['name']}: env {e['name']} has a literal value (use secretKeyRef)")
            if all(res in r.get(s, {}) for s in ("requests", "limits") for res in ("memory", "cpu")):
                if mem(r["requests"]["memory"]) > mem(r["limits"]["memory"]): bad.append(f"6 {n}/{c['name']}: memory request above its limit")
            if not init and tier in budget:
                budget[tier][0] += mem(r["requests"]["memory"]); budget[tier][1] += mem(r["limits"]["memory"])
        if ps.get("hostNetwork") or ps.get("hostPID") or ps.get("hostIPC"): bad.append(f"14 {n}: host namespaces")
        # 12 hostPath only under /srv/lab (SSD @srv), never *OrCreate (admin-setup pre-creates, chattr +C on DB dirs).
        for v in ps.get("volumes", []):
            hp = v.get("hostPath")
            if hp is None: continue
            if not hp["path"].startswith("/srv/lab/"): bad.append(f"12 {n}: hostPath {hp['path']} outside /srv/lab")
            if hp.get("type") not in ("Directory", "File"): bad.append(f"12 {n}: hostPath {hp['path']} type {hp.get('type')!r} (want Directory/File)")
    elif k == "Service":
        ip = d["spec"].get("clusterIP")
        if ip:
            if ip in cips: bad.append(f"4 duplicate clusterIP {ip}")
            cips[ip] = n
        svc_ports[n] = (ip, {p["port"] for p in d["spec"]["ports"]})
        if n in want:
            seen.add(n)
            if (ip, d["spec"]["ports"][0]["port"]) != want[n]: bad.append(f"4 {n}: clusterIP/port mismatch")
    elif k == "Secret":
        if d.get("data") or d.get("stringData"): bad.append(f"5 Secret {n} carries data")
for n in want:
    if n not in seen: bad.append(f"4 Service {n} missing")
# 8 PriorityClasses: core above default, ondemand below it and never preempting; neither the global default
core, od = pcs.get("homelab-core"), pcs.get("homelab-ondemand")
if not core or not od: bad.append("8 PriorityClass homelab-core/homelab-ondemand missing")
else:
    if not core["value"] > 0 > od["value"]: bad.append("8 PriorityClass values: want core > 0 > ondemand")
    if od.get("preemptionPolicy") != "Never": bad.append("8 homelab-ondemand must not preempt (preemptionPolicy: Never)")
    if core.get("globalDefault") or od.get("globalDefault"): bad.append("8 homelab PriorityClass must not be globalDefault")
    if core["value"] >= 1000000000: bad.append("8 homelab-core must stay below system-* classes")
# 9 lab-pauser least privilege: writes only on */scale and cronjobs (patch); reads pods/jobs; nothing else
ALLOWED = {("apps", "deployments"): {"get", "list"}, ("apps", "statefulsets"): {"get", "list"},
           ("apps", "deployments/scale"): {"get", "update", "patch"}, ("apps", "statefulsets/scale"): {"get", "update", "patch"},
           ("batch", "cronjobs"): {"get", "list", "patch"}, ("batch", "jobs"): {"get", "list"}, ("", "pods"): {"get", "list"}}
pauser_ns = set()
for d in docs:
    if d["kind"] in ("ClusterRole", "ClusterRoleBinding") and "lab-pauser" in d["metadata"]["name"]: bad.append("9 lab-pauser must not be cluster-wide")
    if d["kind"] == "Role" and d["metadata"]["name"] == "lab-pauser":
        pauser_ns.add(d["metadata"]["namespace"])
        for rule in d["rules"]:
            for g in rule["apiGroups"]:
                for res in rule["resources"]:
                    extra = set(rule["verbs"]) - ALLOWED.get((g, res), set())
                    if extra: bad.append(f"9 lab-pauser {d['metadata']['namespace']}: {g}/{res} {sorted(extra)} not allowed")
if pauser_ns != {"lab", "ai"}: bad.append(f"9 lab-pauser Roles in {sorted(pauser_ns)}, want lab, ai (MANAGED_NS)")
vap = [d for d in docs if d["kind"] == "ValidatingAdmissionPolicy" and d["metadata"]["name"] == "lab-pauser-cronjob-suspend-only"]
vapb = [d for d in docs if d["kind"] == "ValidatingAdmissionPolicyBinding" and d["spec"].get("policyName") == "lab-pauser-cronjob-suspend-only"]
if not vap or not vapb: bad.append("9 ValidatingAdmissionPolicy lab-pauser-cronjob-suspend-only + binding missing")
else:
    v = vap[0]["spec"]
    if v.get("failurePolicy") != "Fail" or "Deny" not in vapb[0]["spec"].get("validationActions", []): bad.append("9 VAP must fail closed and Deny")
    if "system:serviceaccount:lab:lab-pauser" not in str(v.get("matchConditions")): bad.append("9 VAP must match the lab-pauser SA")
    if "object.spec.jobTemplate == oldObject.spec.jobTemplate" not in str(v.get("validations")): bad.append("9 VAP must pin spec.jobTemplate")
# 6 memory budget. The ceilings come from the hardware profile you chose (see the header): the compact preset
# (HOMELAB_PROFILE=compact) keeps the paused/gaming state (only always runs, inside MemoryHigh 3584M, small working set)
# and "everything but manual up" (requests fit k3s allocatable, 15Gi - system-reserved 11Gi ~ 4Gi with 512Mi spare;
# limits fit the active MemoryMax 6G); HOMELAB_MEM_BUDGET_MI sets one explicit ceiling for those limits. Without
# either (full-host) the totals are only reported. Every mode keeps requests <= limits for each container.
a_req, a_lim = budget["always"]
up_req = sum(budget[t][0] for t in ("always", "pause", "ondemand"))
up_lim = sum(budget[t][1] for t in ("always", "pause", "ondemand"))
profile = os.environ.get("HOMELAB_PROFILE", "")
explicit = os.environ.get("HOMELAB_MEM_BUDGET_MI", "")
if profile not in ("", "full-host", "compact"): bad.append(f"6 HOMELAB_PROFILE {profile!r}: want full-host or compact")
if explicit and not re.fullmatch(r"[1-9]\d*", explicit): bad.append(f"6 HOMELAB_MEM_BUDGET_MI {explicit!r}: want a positive integer (MiB)")
ceiling = int(explicit) if re.fullmatch(r"[1-9]\d*", explicit) else (6144 if profile == "compact" else None)
if profile == "compact":
    if a_req > 1024: bad.append(f"6 always-tier requests {a_req}Mi > 1Gi")
    if a_lim > 3584: bad.append(f"6 always-tier limits {a_lim}Mi > paused MemoryHigh 3584Mi")
    if up_req > 3584: bad.append(f"6 requests with every non-manual workload up {up_req}Mi > 3.5Gi (allocatable ~4Gi)")
if ceiling is not None and up_lim > ceiling: bad.append(f"6 limits with every non-manual workload up {up_lim}Mi > memory budget {ceiling}Mi")
if explicit and ceiling is not None: mode = f"explicit ceiling {ceiling}Mi (HOMELAB_MEM_BUDGET_MI)" + ("; compact always/requests checks on" if profile == "compact" else "")
elif profile == "compact": mode = "compact preset (limits <= 6144Mi, always <= 3584Mi, requests <= 3584Mi)"
else: mode = "full-host default (totals reported, no ceiling; set HOMELAB_MEM_BUDGET_MI or HOMELAB_PROFILE=compact for one)"
print(f"6 memory budget mode: {mode}")
wl = {(d["kind"], d["metadata"]["name"]): d for d in docs if d["kind"] in ("Deployment", "StatefulSet", "CronJob")}
def pod_of(d): return d["spec"]["jobTemplate"]["spec"]["template"] if d["kind"] == "CronJob" else d["spec"]["template"]
# 10 core vs ondemand classes (design decision 1), by name
CORE = {("StatefulSet", "postgres"), ("Deployment", "vaultwarden"), ("Deployment", "authelia")}
ONDEMAND = {("Deployment", "prometheus"): "monitoring", ("Deployment", "grafana"): "monitoring", ("Deployment", "jellyfin"): "media"}
for key, d in wl.items():
    pc = pod_of(d)["spec"].get("priorityClassName")
    if (pc == "homelab-core") != (key in CORE): bad.append(f"10 {key[1]}: priorityClassName {pc!r} (core = postgres, vaultwarden, authelia)")
    if (pc == "homelab-ondemand") != (key in ONDEMAND): bad.append(f"10 {key[1]}: priorityClassName {pc!r} (ondemand = prometheus, grafana, jellyfin)")
for key, grp in ONDEMAND.items():
    d = wl.get(key)
    if not d or d["metadata"]["labels"].get("homelab/ondemand-group") != grp or d["spec"].get("replicas") != 0:
        bad.append(f"10 {key[1]}: want tier ondemand, group {grp}, replicas 0")
# 11 tiers and pause order of the apps lab pause/resume orders; Immich staged (manual, replicas 0)
TIER_OF = {"postgres": ("pause", "20"), "gitea": ("pause", "10"), "open-webui": ("pause", "10"), "headlamp": ("pause", "10"),
           "authelia": ("always", None), "caddy": ("always", None), "vaultwarden": ("always", None),
           "immich-server": ("manual", None), "immich-postgres": ("manual", None), "immich-valkey": ("manual", None)}
for (k, n), d in wl.items():
    if n not in TIER_OF: continue
    t, o = TIER_OF[n]
    got = (d["metadata"]["labels"].get("homelab/tier"), (d["metadata"].get("annotations") or {}).get("homelab/pause-order"))
    if got != (t, o): bad.append(f"11 {k} {n}: tier/pause-order {got}, want {(t, o)}")
    if t == "manual" and d["spec"].get("replicas") != 0: bad.append(f"11 {n}: Immich must stay replicas: 0")
for n in TIER_OF:
    if not any(wn == n for _, wn in wl): bad.append(f"11 workload {n} missing")
# 15 pg_dump CronJob: 03:00 America/New_York, never overlapping, pause tier, the pod label lab.py waits on
pg = wl.get(("CronJob", "pg-dump"))
if not pg: bad.append("15 CronJob pg-dump missing")
else:
    s = pg["spec"]; pl = pod_of(pg)["metadata"]["labels"]
    if (s.get("schedule"), s.get("timeZone"), s.get("concurrencyPolicy")) != ("0 3 * * *", "America/New_York", "Forbid"):
        bad.append("15 pg-dump: want schedule 0 3 * * *, timeZone America/New_York, concurrencyPolicy Forbid")
    if pl.get("homelab/backup") != "pg-dump" or pl.get("homelab/tier") != "pause": bad.append("15 pg-dump pod labels homelab/backup=pg-dump, homelab/tier=pause")
# 16 every in-cluster tailscale serve target (admin/versions.env SERVE_MAP, EDGE_SERVE_MAP) is a rendered Service ip:port
env = open("admin/versions.env").read()
targets = []
for key in ("SERVE_MAP", "EDGE_SERVE_MAP"):
    m = re.search(rf'^{key}="([^"]*)"', env, re.M)
    if not m: bad.append(f"16 {key} missing in admin/versions.env"); continue
    targets += [e.split("=", 1) for e in m.group(1).split()]
by_ip = {ip: ports for ip, ports in svc_ports.values() if ip}
for port, tgt in targets:
    ip, tp = tgt.rsplit(":", 1)
    if ip.startswith("10.43.") and int(tp) not in by_ip.get(ip, set()): bad.append(f"16 serve :{port} -> {tgt}: no such Service ip:port")
for b in bad: print("FAIL", b)
print(f"{'FAIL' if bad else 'PASS'} checks 2-16 (req/lim always {a_req}/{a_lim}Mi, all non-manual up {up_req}/{up_lim}Mi; "
      "tiers, PriorityClasses, lab-pauser RBAC + VAP, ClusterIPs, hostPaths, secrets, hardening, pg-dump, serve map)")
sys.exit(1 if bad else 0)
PY
[ "$fail" = 0 ] && say "check ok" || say "check FAILED"
exit "$fail"
