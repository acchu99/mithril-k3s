#!/usr/bin/env python3
"""homelab-control: tiny front proxy for Glance + on/off controls for an allowlist of homelab apps.

- Everything except /control* is reverse-proxied to Glance (GLANCE_UPSTREAM), including SSE streams.
- /control/            dark UI (Glance palette) with per-service toggles + All On / All Off
- /control/api/status  desired/ready replicas per allowlisted service
- POST /control/api/service/<name>  {"action": "on"|"off"}
- POST /control/api/all             {"action": "on"|"off"}
Only the workloads in SERVICES can ever be scaled; the ServiceAccount RBAC enforces the same allowlist.
Stdlib only.
"""
import http.client
import json
import os
import select
import socket
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

PORT = int(os.environ.get("PORT", "8080"))
GLANCE_HOST, GLANCE_PORT = os.environ.get("GLANCE_UPSTREAM", "glance-backend.lab.svc.cluster.local:8080").rsplit(":", 1)
GLANCE_PORT = int(GLANCE_PORT)

SA = "/var/run/secrets/kubernetes.io/serviceaccount"
K8S_HOST = os.environ.get("KUBERNETES_SERVICE_HOST", "kubernetes.default.svc")
K8S_PORT = int(os.environ.get("KUBERNETES_SERVICE_PORT", "443"))

# Allowlist: name -> (title, [(namespace, plural, workload), ...])
SERVICES = {
    "open-webui": ("Open WebUI", [("ai", "deployments", "open-webui")]),
    "gitea": ("Gitea", [("lab", "deployments", "gitea")]),
    "jellyfin": ("Jellyfin", [("lab", "deployments", "jellyfin")]),
    "headlamp": ("Headlamp", [("lab", "deployments", "headlamp")]),
    "grafana": ("Grafana", [("lab", "deployments", "grafana")]),
    "prometheus": ("Prometheus", [("lab", "deployments", "prometheus")]),
    "beszel": ("Beszel", [("lab", "deployments", "beszel")]),
    "ntfy": ("ntfy", [("lab", "deployments", "ntfy")]),
    "gatus": ("Gatus", [("lab", "deployments", "gatus")]),
    "vaultwarden": ("Vaultwarden", [("lab", "deployments", "vaultwarden")]),
    "filebrowser": ("File Browser", [("lab", "deployments", "filebrowser")]),
}
ORDER = list(SERVICES) + ["ollama"]   # ollama = host systemd service via the ollama-ctl Unix socket
PROTECTED = ["Glance", "homelab-control", "cloudflared", "Caddy", "Authelia", "Postgres", "CoreDNS", "AdGuard (host)"]
OLLAMA_SOCK = os.environ.get("OLLAMA_CTL_SOCK", "/srv/lab/ollama-ctl/sock")
# Extra hostnames accepted in the Origin header of POSTs (comma separated, no scheme or port). Needed only when a
# proxy in front (tailscale serve, cloudflared) rewrites Host; the request's own Host is always accepted.
ALLOWED_ORIGIN_HOSTS = {h.strip().lower() for h in os.environ.get("CONTROL_ALLOWED_ORIGIN_HOSTS", "").split(",") if h.strip()}

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "proxy-connection"}

_scale_lock = threading.Lock()


def log(*a):
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), *a, file=sys.stderr, flush=True)


# ---------------- Kubernetes API ----------------
def _k8s(method, path, body=None, ctype=None):
    with open(SA + "/token") as f:
        token = f.read().strip()
    ctx = ssl.create_default_context(cafile=SA + "/ca.crt")
    conn = http.client.HTTPSConnection(K8S_HOST, K8S_PORT, context=ctx, timeout=10)
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = ctype or "application/json"
    try:
        conn.request(method, path, body=data, headers=headers)
        r = conn.getresponse()
        raw = r.read()
        if r.status >= 300:
            raise RuntimeError(f"k8s {method} {path}: HTTP {r.status}")
        return json.loads(raw) if raw else {}
    finally:
        conn.close()


def _scale_path(ns, plural, name):
    return f"/apis/apps/v1/namespaces/{ns}/{plural}/{name}/scale"


def get_scale(ns, plural, name):
    w = _k8s("GET", f"/apis/apps/v1/namespaces/{ns}/{plural}/{name}")
    st = w.get("status", {})
    desired = int(w.get("spec", {}).get("replicas", 0) or 0)
    # pods still around (incl. terminating) so "Off" only shows once they are gone
    present = int(st.get("replicas", 0) or 0)
    ready = int(st.get("readyReplicas", 0) or 0)
    return desired, present, ready


def set_scale(ns, plural, name, n):
    _k8s("PATCH", _scale_path(ns, plural, name), {"spec": {"replicas": n}}, "application/merge-patch+json")


def service_status(name):
    title, targets = SERVICES[name]
    desired = present = ready_pods = 0
    for ns, plural, wl in targets:
        d, p, r = get_scale(ns, plural, wl)
        desired += d
        present += p
        ready_pods += r
    if desired == 0:
        state = "stopping" if present > 0 else "off"
    else:
        state = "running" if ready_pods >= desired else "starting"
    return {"name": name, "title": title, "desired": desired, "ready": ready_pods, "pods": present, "state": state}


def ollama_ctl(cmd):
    """Send one fixed command (status|on|off) to the host bridge over its Unix socket."""
    if cmd not in ("status", "on", "off"):
        raise ValueError("bad ollama command")
    c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    c.settimeout(90)
    try:
        c.connect(OLLAMA_SOCK)
        c.sendall((cmd + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = c.recv(4096)
            if not chunk:
                break
            buf += chunk
    finally:
        c.close()
    d = json.loads(buf.decode() or "{}")
    if "error" in d:
        raise RuntimeError("ollama-ctl: " + str(d["error"]))
    return {"name": "ollama", "title": "Ollama (host)", "desired": d.get("desired", 0),
            "ready": 1 if d.get("state") == "running" else 0, "state": d.get("state", "unknown"),
            "active": d.get("active"), "enabled": d.get("enabled")}


def all_status():
    out, errors = [], []
    for n in ORDER:
        try:
            out.append(ollama_ctl("status") if n == "ollama" else service_status(n))
        except Exception as e:  # noqa: BLE001
            errors.append(n)
            title = "Ollama (host)" if n == "ollama" else SERVICES[n][0]
            out.append({"name": n, "title": title, "desired": None, "ready": None, "state": "unknown"})
            log("status error", n, e)
    return {"services": out, "protected": PROTECTED, "errors": errors}


def scale_service(name, on):
    if name == "ollama":
        ollama_ctl("on" if on else "off")
        return
    for ns, plural, wl in SERVICES[name][1]:
        set_scale(ns, plural, wl, 1 if on else 0)


# ---------------- UI ----------------
PAGE = r"""<!doctype html>
<html lang="en" style="color-scheme:dark"><head><meta charset="utf-8"><meta name="color-scheme" content="dark"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Service controls</title>
<style>
:root{--bg:hsl(240,8%,9%);--widget:hsl(240,8%,10%);--hl:hsl(240,8%,13%);--border:hsl(240,8%,13%);
--primary:hsl(43,50%,70%);--neg:hsl(0,70%,70%);--text:hsl(240,8%,58%);--muted:hsl(240,8%,52%);
--sub:hsl(240,8%,35%);--hi:hsl(240,8%,85%)}
*{box-sizing:border-box}
html{font-size:10px;color-scheme:dark;background:hsl(240,8%,10%)}
body{margin:0;background:hsl(240,8%,10%);color:var(--text);font-family:'JetBrains Mono',ui-monospace,SFMono-Regular,Menlo,monospace;font-size:1.3rem}
.bar{display:flex;align-items:center;justify-content:space-between;gap:1rem;padding:0 2px .9rem}
.bar .lbl{color:var(--muted);font-size:1.2rem;text-transform:uppercase;letter-spacing:.04em}
.btns{display:flex;gap:.6rem}
button{font:inherit;font-size:1.2rem;cursor:pointer;border-radius:5px;border:1px solid var(--border);background:var(--hl);color:var(--hi);padding:.35rem .9rem}
button:hover{border-color:var(--primary)}
button:disabled{opacity:.45;cursor:default}
button.all-on{color:var(--primary)}
button.all-off{color:var(--neg)}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.6rem 1.2rem}
@media (max-width:520px){.grid{grid-template-columns:1fr}}
.row{display:flex;align-items:center;justify-content:space-between;gap:.8rem;padding:.55rem .9rem;border:1px solid hsl(240,8%,16%);border-radius:5px;background:var(--widget)}
.name{color:var(--hi);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.right{display:flex;align-items:center;gap:.9rem}
.badge{font-size:1.1rem;min-width:5.6rem;text-align:right}
.badge.running{color:var(--primary)}
.badge.starting,.badge.stopping{color:var(--muted)}
.badge.off{color:var(--sub)}
.badge.unknown{color:var(--neg)}
.sw{position:relative;width:3.4rem;height:1.8rem;border-radius:1rem;border:1px solid var(--sub);background:var(--bg);padding:0;flex:none;transition:background .15s,border-color .15s}
.sw::after{content:"";position:absolute;top:.2rem;left:.2rem;width:1.2rem;height:1.2rem;border-radius:50%;background:var(--muted);transition:left .15s,background .15s}
.sw[aria-checked=true]{border-color:var(--primary);background:hsl(43,30%,22%)}
.sw[aria-checked=true]::after{left:1.8rem;background:var(--primary)}
.foot{margin-top:.9rem;color:var(--sub);font-size:1.1rem;padding:0 2px}
.foot b{color:var(--muted);font-weight:normal}
#msg{color:var(--neg)}
</style></head>
<body>
<div class="bar"><span class="lbl" id="summary">__SUMMARY__</span>
<div class="btns"><button class="all-on" id="allon">All On</button><button class="all-off" id="alloff">All Off</button></div></div>
<div class="grid" id="grid">__ROWS__</div>
<div class="foot"><span id="msg"></span><span id="prot">__PROT__</span></div>
<script>
const HDR={"Content-Type":"application/json","X-Homelab-Control":"1"};
const LABEL={running:"Running",starting:"Starting",stopping:"Stopping",off:"Off",unknown:"Unknown"};
const label=(s)=>(s.name==="ollama"&&s.state==="off")?"Stopped":(LABEL[s.state]||s.state);
let busy=false, pending={};
function el(t,c){const e=document.createElement(t);if(c)e.className=c;return e}
function render(d){
  const g=document.getElementById("grid");g.textContent="";
  let on=0;
  for(const s of d.services){
    const isOn = pending[s.name]!==undefined ? pending[s.name] : (s.desired||0)>0;
    if(isOn) on++;
    const row=el("div","row"), nm=el("span","name"), rt=el("div","right"), b=el("span","badge "+s.state), sw=el("button","sw");
    nm.textContent=s.title; b.textContent=label(s);
    sw.setAttribute("role","switch"); sw.setAttribute("aria-checked",isOn?"true":"false"); sw.setAttribute("aria-label",s.title);
    sw.disabled=busy||s.state==="unknown";
    sw.onclick=()=>toggle(s.name,!isOn);
    rt.append(b,sw); row.append(nm,rt); g.append(row);
  }
  document.getElementById("summary").textContent=on+" of "+d.services.length+" on";
  document.getElementById("prot").innerHTML="";
  const p=document.getElementById("prot"); p.append("Always on (protected): "); const bb=el("b"); bb.textContent=d.protected.join(", "); p.append(bb);
}
async function refresh(){
  try{const r=await fetch("/control/api/status",{cache:"no-store",credentials:"same-origin"}); if(!r.ok) throw new Error("HTTP "+r.status);
    const d=await r.json(); for(const s of d.services){ if(pending[s.name]!==undefined && ((s.desired||0)>0)===pending[s.name] && (s.state==="running"||s.state==="off")) delete pending[s.name]; }
    render(d); if(!busy) document.getElementById("msg").textContent=d.errors&&d.errors.length?"Status unavailable for: "+d.errors.join(", ")+" ":"";
  }catch(e){document.getElementById("msg").textContent="Cannot reach control service ("+e.message+") ";}
}
async function post(url,body){
  busy=true; document.getElementById("allon").disabled=document.getElementById("alloff").disabled=true;
  try{const r=await fetch(url,{method:"POST",headers:HDR,body:JSON.stringify(body)}); const d=await r.json().catch(()=>({}));
    if(!r.ok) throw new Error(d.error||("HTTP "+r.status)); document.getElementById("msg").textContent="";
  }catch(e){pending={}; document.getElementById("msg").textContent="Failed: "+e.message+" ";}
  busy=false; document.getElementById("allon").disabled=document.getElementById("alloff").disabled=false; await refresh();
}
function toggle(name,on){pending[name]=on; post("/control/api/service/"+encodeURIComponent(name),{action:on?"on":"off"});}
document.getElementById("allon").onclick=()=>{if(confirm("Turn ON all homelab services?")) post("/control/api/all",{action:"on"});};
document.getElementById("alloff").onclick=()=>{if(confirm("Turn OFF all homelab services? Glance and core access stay on.")) post("/control/api/all",{action:"off"});};
refresh(); setInterval(()=>{if(!busy) refresh();}, 4000);
</script></body></html>
"""


import html as _html

LABELS = {"running": "Running", "starting": "Starting", "stopping": "Stopping", "off": "Off", "unknown": "Unknown"}


def render_page():
    d = all_status()
    rows, on = [], 0
    for s in d["services"]:
        is_on = (s["desired"] or 0) > 0
        on += 1 if is_on else 0
        dis = " disabled" if s["state"] == "unknown" else ""
        t = _html.escape(s["title"])
        checked = "true" if is_on else "false"
        rows.append(
            f'<div class="row"><span class="name">{t}</span><div class="right">'
            f'<span class="badge {s["state"]}">{("Stopped" if s["name"] == "ollama" and s["state"] == "off" else LABELS.get(s["state"], s["state"]))}</span>'
            f'<button class="sw" role="switch" aria-checked="{checked}" aria-label="{t}"{dis}></button>'
            f'</div></div>')
    summary = f'{on} of {len(d["services"])} on'
    prot = "Always on (protected): <b>" + _html.escape(", ".join(d["protected"])) + "</b>"
    return PAGE.replace("__ROWS__", "".join(rows)).replace("__SUMMARY__", summary).replace("__PROT__", prot)

# ---------------- HTTP ----------------
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "homelab-control"
    sys_version = ""

    def log_message(self, fmt, *args):
        if self.path.startswith("/control"):
            log(self.client_address[0], fmt % args)

    # helpers
    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 1024:
            raise ValueError("missing or oversized body")
        return json.loads(self.rfile.read(n))

    def _csrf_ok(self):
        # Custom header forces a CORS preflight for cross-origin JS; cross-site forms cannot set it.
        if self.headers.get("X-Homelab-Control") != "1":
            return False
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            return False
        origin = self.headers.get("Origin")
        if origin:
            host = urlsplit(origin).hostname
            req_host = (self.headers.get("Host") or "").split(":")[0]
            # tailscale serve / cloudflared may rewrite Host; CONTROL_ALLOWED_ORIGIN_HOSTS lists the front doors.
            if (host or "").lower() not in ({req_host.lower()} | ALLOWED_ORIGIN_HOSTS):
                return False
        sfs = self.headers.get("Sec-Fetch-Site")
        if sfs and sfs not in ("same-origin", "none"):
            return False
        return True

    # routes
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/control":
            self._send(308, b"", "text/plain", {"Location": "/control/"})
            return
        if path in ("/control/", "/control/index.html"):
            self._send(200, render_page(), "text/html; charset=utf-8", {
                "Content-Security-Policy": "frame-ancestors 'self'",
                "X-Frame-Options": "SAMEORIGIN",
                "Referrer-Policy": "same-origin"})
            return
        if path == "/control/healthz":
            self._send(200, {"ok": True})
            return
        if path == "/control/api/status":
            self._send(200, all_status())
            return
        if path.startswith("/control"):
            self._send(404, {"error": "not found"})
            return
        self._proxy()

    def do_POST(self):
        path = urlsplit(self.path).path
        if not path.startswith("/control"):
            self._proxy()
            return
        if not self._csrf_ok():
            self._send(403, {"error": "forbidden"})
            return
        try:
            body = self._json_body()
            action = body.get("action")
            if action not in ("on", "off"):
                raise ValueError("action must be on or off")
        except Exception:  # noqa: BLE001
            self._send(400, {"error": "bad request"})
            return
        on = action == "on"
        try:
            with _scale_lock:
                if path == "/control/api/all":
                    failed = []
                    for n in ORDER:
                        try:
                            scale_service(n, on)
                        except Exception as e:  # noqa: BLE001
                            failed.append(n)
                            log("scale error", n, e)
                    log("all", action, ("failed=" + ",".join(failed)) if failed else "ok")
                    if failed:
                        self._send(500, {"error": "failed: " + ", ".join(failed)})
                        return
                elif path.startswith("/control/api/service/"):
                    name = path[len("/control/api/service/"):]
                    if name not in ORDER:
                        self._send(404, {"error": "unknown or protected service"})
                        return
                    scale_service(name, on)
                    log("service", name, action)
                else:
                    self._send(404, {"error": "not found"})
                    return
        except Exception as e:  # noqa: BLE001
            log("error", e)
            self._send(502, {"error": "kubernetes api error"})
            return
        self._send(200, all_status())

    def _proxy(self):
        upgrade = (self.headers.get("Upgrade") or "").lower()
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n > 0 else None
        try:
            up = socket.create_connection((GLANCE_HOST, GLANCE_PORT), timeout=15)
        except OSError:
            self._send(502, "Glance unavailable", "text/plain")
            return
        try:
            lines = [f"{self.command} {self.path} HTTP/1.1"]
            for k, v in self.headers.items():
                if k.lower() in HOP and not (upgrade and k.lower() in ("connection", "upgrade")):
                    continue
                lines.append(f"{k}: {v}")
            if upgrade:
                lines.append("Connection: Upgrade")
                lines.append(f"Upgrade: {self.headers.get('Upgrade')}")
            else:
                lines.append("Connection: close")
            up.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + (body or b""))
            up.settimeout(None)
            client = self.connection
            self.close_connection = True
            socks = [up, client]
            while True:
                r, _, _ = select.select(socks, [], [], 300)
                if not r:
                    break
                done = False
                for s in r:
                    try:
                        data = s.recv(65536)
                    except OSError:
                        data = b""
                    if not data:
                        done = True
                        break
                    (client if s is up else up).sendall(data)
                if done:
                    break
        except OSError:
            pass
        finally:
            try:
                up.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            up.close()


def main():
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    log(f"homelab-control listening on :{PORT}, glance upstream {GLANCE_HOST}:{GLANCE_PORT}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
