#!/usr/bin/python3 -I
"""ollama-ctl: host-side bridge that lets the in-cluster homelab-control switch ONLY ollama.service.

Listens on the Unix socket /srv/lab/ollama-ctl/sock (root:65534 0660, no network listener). The directory is
created by admin-setup.sh (or install-ollama-ctl.sh) and bind-mounted into the pod as a hostPath.
Accepts exactly one line per connection, one of:  status | on | off
  status -> report ollama.service ActiveState / UnitFileState
  on     -> systemctl enable --now ollama.service      (+ enable --now ollama-proxy.socket)
  off    -> systemctl disable --now ollama.service     (+ disable --now ollama-proxy.socket)
The proxy socket is handled too because a k3s pod connecting to 10.254.254.1:11434 would otherwise
socket-activate ollama-proxy.service, which Requires=ollama.service and would start Ollama again.
No other unit names or commands are accepted; systemctl is always called with a fixed argv (no shell).
"""
import json
import os
import socket
import subprocess
import sys
import threading

SOCK = os.environ.get("OLLAMA_CTL_SOCK", "/srv/lab/ollama-ctl/sock")
UNIT = "ollama.service"
PROXY_SOCKET = "ollama-proxy.socket"
SYSTEMCTL = "/usr/bin/systemctl"
_lock = threading.Lock()


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def systemctl(*args, check=True):
    r = subprocess.run([SYSTEMCTL, *args], capture_output=True, text=True, timeout=60)
    if check and r.returncode != 0 and args[0] not in ("is-active", "is-enabled"):
        raise RuntimeError(f"systemctl {' '.join(args)} failed: {r.stderr.strip()[:200]}")
    return r.stdout.strip()


def status():
    active = systemctl("is-active", UNIT, check=False)
    enabled = systemctl("is-enabled", UNIT, check=False)
    proxy = systemctl("is-active", PROXY_SOCKET, check=False)
    if active in ("active", "reloading"):
        state = "running"
    elif active == "activating":
        state = "starting"
    elif active == "deactivating":
        state = "stopping"
    else:
        state = "off"
    return {"name": "ollama", "title": "Ollama", "state": state, "active": active,
            "enabled": enabled, "proxy_socket": proxy,
            "desired": 1 if state in ("running", "starting") else 0}


def turn(on):
    if on:
        systemctl("enable", "--now", UNIT)
        systemctl("enable", "--now", PROXY_SOCKET)
    else:
        systemctl("disable", "--now", UNIT)
        systemctl("disable", "--now", PROXY_SOCKET)
        subprocess.run([SYSTEMCTL, "stop", "ollama-proxy.service"], capture_output=True, timeout=60)
    log("ollama ->", "on" if on else "off")
    return status()


def handle(conn):
    try:
        conn.settimeout(5)
        buf = b""
        while b"\n" not in buf and len(buf) < 64:
            chunk = conn.recv(64)
            if not chunk:
                break
            buf += chunk
        cmd = buf.split(b"\n", 1)[0].decode("ascii", "replace").strip()
        if cmd not in ("status", "on", "off"):
            resp = {"error": "unknown command"}
        else:
            with _lock:
                resp = status() if cmd == "status" else turn(cmd == "on")
    except Exception as e:  # noqa: BLE001
        log("error", e)
        resp = {"error": str(e)[:200]}
    try:
        conn.sendall((json.dumps(resp) + "\n").encode())
    except OSError:
        pass
    finally:
        conn.close()


def main():
    try:
        os.unlink(SOCK)
    except FileNotFoundError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o117)
    srv.bind(SOCK)
    os.umask(old)
    os.chmod(SOCK, 0o660)
    srv.listen(8)
    log(f"ollama-ctl listening on {SOCK}")
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=handle, args=(conn,), daemon=True).start()


if __name__ == "__main__":
    main()
