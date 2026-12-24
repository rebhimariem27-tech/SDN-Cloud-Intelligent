#!/usr/bin/env python3
"""Nginx reverse proxy in h16, synchronized with the SDN Cloud registry."""

import fcntl
import ipaddress
import json
import os
import signal
import subprocess
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "cloud" / "registry.json"
# Read by the web dashboard
STATUS = ROOT / "data" / "cloud" / "nginx.json"
SERVICE = "sdn-cloud-web"
RUN = Path("/tmp/sdn-nginx-h16")
CONF = RUN / "nginx.conf"
LISTEN = "10.0.0.16:8088"
INTERVAL = 2
stop = threading.Event()


class RequestCounter:
    """Counts the requests served by each replica, from the access log."""

    def __init__(self, path):
        self.path = path
        self.position = 0
        self.requests = {}

    def read(self):
        try:
            with self.path.open(encoding="utf-8", errors="replace") as log:
                log.seek(self.position)
                for line in log:
                    # After a failure, Nginx lists every server it tried:
                    # the last one answered
                    server = line.split()[-1]
                    self.requests[server] = self.requests.get(server, 0) + 1
                self.position = log.tell()
        except (OSError, IndexError):
            pass
        return self.requests


def publish(servers, counter):
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATUS.with_suffix(".tmp")
    temporary.write_text(json.dumps({
        "address": LISTEN, "servers": list(servers),
        "requests": counter.read(),
    }), encoding="utf-8")
    temporary.replace(STATUS)


def backends():
    data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    instances = data.get("services", {}).get(SERVICE, {}).get("instances", {})
    result = set()
    for record in instances.values():
        if record.get("status") != "healthy":
            continue
        ip = ipaddress.IPv4Address(record["ip"])
        port = int(record["port"])
        if ip not in ipaddress.IPv4Network("10.0.0.0/24"):
            raise ValueError(f"Unexpected backend IP: {ip}")
        if str(ip) == LISTEN.split(":")[0] or not 1 <= port <= 65535:
            raise ValueError(f"Invalid backend: {ip}:{port}")
        result.add(f"{ip}:{port}")
    return tuple(sorted(result))


def render(servers):
    upstream = ""
    location = 'return 503 "No healthy replica available\\n";'
    if servers:
        entries = "\n".join(
            f"    server {server} max_fails=1 fail_timeout=5s;"
            for server in servers
        )
        upstream = f"upstream cloud_web {{\n{entries}\n}}"
        location = """
            proxy_pass http://cloud_web;
            proxy_connect_timeout 2s;
            proxy_read_timeout 5s;
            proxy_send_timeout 5s;
            proxy_next_upstream error timeout http_502 http_503 http_504;
            proxy_next_upstream_tries 2;
            add_header X-Upstream $upstream_addr always;
        """
    return f"""
worker_processes 1;
daemon off;
pid {RUN}/nginx.pid;
error_log {RUN}/error.log warn;
events {{ worker_connections 256; }}
http {{
    log_format sdn '$status $request_time $upstream_addr';
    access_log {RUN}/access.log sdn;
    client_body_temp_path {RUN}/client_body;
    proxy_temp_path {RUN}/proxy;
    {upstream}
    server {{
        listen {LISTEN};
        location / {{
            {location}
        }}
    }}
}}
"""


def apply(servers):
    candidate = RUN / "nginx.candidate.conf"
    candidate.write_text(render(servers), encoding="utf-8")
    subprocess.run(
        ["nginx", "-t", "-p", str(RUN) + "/", "-c", str(candidate)],
        check=True,
    )
    candidate.replace(CONF)


def main():
    RUN.mkdir(exist_ok=True)
    with (RUN / "sync.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (RUN / "sync.pid").write_text(str(os.getpid()))
        (RUN / "access.log").unlink(missing_ok=True)
        counter = RequestCounter(RUN / "access.log")
        process = None
        try:
            current = ()
            try:
                current = backends()
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                print(f"[REGISTRY] Initial read failed: {exc}", flush=True)
            apply(current)
            process = subprocess.Popen(
                ["nginx", "-p", str(RUN) + "/", "-c", str(CONF)]
            )
            print(f"[NGINX] Listening on {LISTEN}; upstreams={current}", flush=True)
            while not stop.wait(INTERVAL):
                if process.poll() is not None:
                    raise RuntimeError(f"Nginx exited: {process.returncode}")
                try:
                    desired = backends()
                    if desired != current:
                        apply(desired)
                        process.send_signal(signal.SIGHUP)
                        current = desired
                        print(f"[NGINX] Upstreams updated: {current}", flush=True)
                    publish(current, counter)
                except (OSError, ValueError, KeyError, TypeError, AttributeError,
                        subprocess.CalledProcessError) as exc:
                    print(f"[REGISTRY] Keeping last valid configuration: {exc}",
                          flush=True)
        finally:
            if process is not None and process.poll() is None:
                process.send_signal(signal.SIGQUIT)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait()
            (RUN / "sync.pid").unlink(missing_ok=True)
            STATUS.unlink(missing_ok=True)


if __name__ == "__main__":
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: stop.set())
    main()
