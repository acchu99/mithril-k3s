"""A tiny in-memory kubectl for lab.py tests: Deployments, StatefulSets, CronJobs and pods in lab/ai.
Every mutation is appended to .log in call order, so tests can assert ordering."""
import json, re, subprocess

CP = subprocess.CompletedProcess


def _match(labels, selector):
    for part in re.split(r",(?![^()]*\))", selector):
        m = re.fullmatch(r"\s*(\S+)\s+in\s+\(([^)]*)\)\s*", part)
        if m:
            if labels.get(m.group(1)) not in m.group(2).split(","):
                return False
            continue
        k, _, v = part.partition("=")
        if labels.get(k) != v:
            return False
    return True


class Clock:
    """Fake time.monotonic/time.sleep pair (sleep advances the clock)."""
    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeKube:
    def __init__(self, workloads=(), cronjobs=()):
        # workloads: (ns, kind, name, replicas, tier, order, group)
        self.w = {}
        for ns, kind, name, rep, tier, order, group in workloads:
            labels = {"app.kubernetes.io/name": name, "homelab/tier": tier}
            if group:
                labels["homelab/ondemand-group"] = group
            ann = {"homelab/pause-order": str(order)} if order is not None else {}
            self.w[(ns, kind, name)] = {"replicas": rep, "labels": labels, "ann": ann, "terminating": 0}
        # cronjobs: (ns, name, tier, suspended)
        self.cj = {(ns, name): {"labels": {"homelab/tier": tier}, "suspend": susp} for ns, name, tier, susp in cronjobs}
        self.log = []
        self.fail_scale = set()      # keys "ns/kind/name" whose scale call fails
        self.fail_ns = set()         # namespaces whose every call fails (API refused)
        self.pg_dump_polls = 0       # pod polls that still see a Running pg_dump Job pod
        self.drain_polls = 0         # pod polls a scaled-down workload keeps a terminating pod
        self.pg_polls_seen = 0

    def replicas(self, ns, kind, name):
        return self.w[(ns, kind, name)]["replicas"]

    def __call__(self, args, automation=False, mutating=False, **kw):
        ns, verb = args[1], args[2]
        if ns in self.fail_ns:
            return CP(args, 1, "", "connection refused")
        if verb == "get":
            return self.get(ns, args)
        if verb == "scale":
            kind, name, n = args[3], args[4], int(args[5].split("=")[1])
            if f"{ns}/{kind}/{name}" in self.fail_scale:
                return CP(args, 1, "", "forbidden")
            w = self.w[(ns, kind, name)]
            if n == 0 and w["replicas"] > 0:
                w["terminating"] = self.drain_polls
            w["replicas"] = n
            self.log.append(("scale", ns, kind, name, n))
            return CP(args, 0, "", "")
        if verb == "patch":
            name, body = args[4], json.loads(args[args.index("-p") + 1])
            if (ns, name) not in self.cj:
                return CP(args, 1, "", "NotFound")
            self.cj[(ns, name)]["suspend"] = body["spec"]["suspend"]
            self.log.append(("suspend" if body["spec"]["suspend"] else "unsuspend", ns, name))
            return CP(args, 0, "", "")
        raise AssertionError(args)

    def get(self, ns, args):
        what = args[3]
        sel = args[args.index("-l") + 1] if "-l" in args else ""
        if what == "deployments,statefulsets":
            items = [{"kind": {"deployment": "Deployment", "statefulset": "StatefulSet"}[k],
                      "metadata": {"name": n, "labels": w["labels"], "annotations": w["ann"]},
                      "spec": {"replicas": w["replicas"],
                               "selector": {"matchLabels": {"app.kubernetes.io/name": n}}}}
                     for (wns, k, n), w in sorted(self.w.items()) if wns == ns and _match(w["labels"], sel)]
            return CP(args, 0, json.dumps({"items": items}), "")
        if what == "cronjobs":
            items = [{"metadata": {"name": n, "labels": c["labels"]}, "spec": {"suspend": c["suspend"]}}
                     for (cns, n), c in sorted(self.cj.items()) if cns == ns and _match(c["labels"], sel)]
            return CP(args, 0, json.dumps({"items": items}), "")
        if what == "pods":
            if sel == "homelab/backup=pg-dump":
                running = ns == "lab" and self.pg_dump_polls > 0
                if ns == "lab":
                    self.pg_polls_seen += 1
                    self.pg_dump_polls = max(0, self.pg_dump_polls - 1)
                items = [{"metadata": {"name": "pg-dump-1"}}] if running else []
                return CP(args, 0, json.dumps({"items": items}), "")
            if "-o" in args and args[args.index("-o") + 1] == "name":
                name = sel.split("=", 1)[1]
                left = []
                for (wns, k, n), w in self.w.items():
                    if wns == ns and n == name:
                        if w["replicas"] > 0 or w["terminating"] > 0:
                            left.append(f"pod/{n}-0")
                        w["terminating"] = max(0, w["terminating"] - 1)
                return CP(args, 0, "\n".join(left), "")
            items = [{"metadata": {"name": f"{n}-0"}} for (wns, k, n), w in self.w.items()
                     if wns == ns and _match(w["labels"], sel) and w["replicas"] > 0]
            return CP(args, 0, json.dumps({"items": items}), "")
        if what in ("deployment", "statefulset"):  # -o jsonpath={.status.readyReplicas}
            return CP(args, 0, str(self.w[(ns, what, args[4])]["replicas"]), "")
        raise AssertionError(args)
