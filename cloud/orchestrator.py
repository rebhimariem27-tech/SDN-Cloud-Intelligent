#!/usr/bin/env python3
"""Cloud orchestrator for the Fat-Tree Containernet topology."""

import ipaddress
import json
import re
import shlex
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
import yaml

from service_registry import ServiceRegistry


MAC_PATTERN = re.compile(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}")


class CloudOrchestrator:
    def __init__(self, manifest_path, registry_path):
        manifest_path = Path(manifest_path)
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Manifest not found: {manifest_path}")

        with manifest_path.open("r", encoding="utf-8") as stream:
            document = yaml.safe_load(stream) or {}

        if not isinstance(document, dict) or "application" not in document:
            raise ValueError(f"Missing 'application' section in {manifest_path}")

        self.config = document["application"]
        required = (
            "name", "image", "port", "health_path",
            "check_interval", "replicas",
        )
        missing = [field for field in required if field not in self.config]
        if missing:
            raise ValueError(f"Missing manifest fields: {', '.join(missing)}")

        self.service = str(self.config["name"])
        self.image = str(self.config["image"])
        self.port = int(self.config["port"])
        self.health_path = str(self.config["health_path"])
        self.interval = float(self.config["check_interval"])
        self.replicas = list(self.config["replicas"])

        if not 1 <= self.port <= 65535:
            raise ValueError("Manifest port must be between 1 and 65535")
        if self.interval <= 0:
            raise ValueError("check_interval must be greater than zero")
        if not self.health_path.startswith("/"):
            raise ValueError("health_path must start with '/'")
        if not self.replicas:
            raise ValueError("Manifest must define at least one replica")

        self._validate_replicas()
        self.nodes = {}
        self.net = None
        self.registry = ServiceRegistry(registry_path)
        self.stop_event = threading.Event()
        self.thread = None
        self.health_state = {}
        self.registry.clear_service(self.service)
        print("[ORCHESTRATOR] Initialized")

    def _validate_replicas(self):
        names = set()
        required = ("name", "instance", "pod", "switch", "ip", "mac")
        expected_network = ipaddress.ip_network("10.0.0.0/24")

        for replica in self.replicas:
            missing = [field for field in required if field not in replica]
            if missing:
                raise ValueError(
                    f"Replica definition is missing: {', '.join(missing)}"
                )

            name = str(replica["name"])
            if name in names:
                raise ValueError(f"Duplicate replica name: {name}")
            names.add(name)

            try:
                interface = ipaddress.ip_interface(str(replica["ip"]))
            except ValueError as exc:
                raise ValueError(
                    f"Replica {name}: invalid IP/prefix {replica['ip']!r}"
                ) from exc
            if interface.version != 4 or interface.network != expected_network:
                raise ValueError(
                    f"Replica {name}: expected an address in {expected_network}, "
                    f"got {replica['ip']}"
                )

            mac = str(replica["mac"])
            if not MAC_PATTERN.fullmatch(mac):
                raise ValueError(f"Replica {name}: invalid MAC address {mac!r}")

            if not str(replica["switch"]).startswith("e"):
                raise ValueError(
                    f"Replica {name}: switch must be an edge switch, got {replica['switch']}"
                )

    def ensure_image(self):
        """Build the replica image when Docker does not have it yet."""
        found = subprocess.run(
            ["docker", "image", "inspect", self.image], capture_output=True
        )
        if found.returncode:
            print(f"[ORCHESTRATOR] Building image {self.image}...")
            subprocess.run(
                ["docker", "build", "-q", "-t", self.image,
                 str(Path(__file__).resolve().parent)],
                check=True,
            )

    def remove_leftovers(self):
        """Delete the containers of a run that did not stop properly.

        Containernet names them mn.<replica>. Without this, launching the
        topology again would fail on a duplicate name.
        """
        for replica in self.replicas:
            subprocess.run(
                ["docker", "rm", "-f", f"mn.{replica['name']}"],
                capture_output=True,
            )

    def attach(self, net):
        """Create Docker replicas and connect them to their access switches."""
        self.net = net
        self.ensure_image()
        self.remove_leftovers()
        print("[ORCHESTRATOR] Deploying replicas...")

        for replica in self.replicas:
            name = replica["name"]
            if name in net.nameToNode:
                node = net.getNodeByName(name)
            else:
                node = net.addDocker(
                    name,
                    dimage=self.image,
                    dcmd="python3 -u /app/app.py",
                    environment={
                        "INSTANCE_NAME": str(replica["instance"]),
                        "POD_NAME": str(replica["pod"]),
                        "PORT": str(self.port),
                    },
                    publish_all_ports=False,
                )

            switch = net.getNodeByName(replica["switch"])
            if not node.connectionsTo(switch):
                net.addLink(
                    node,
                    switch,
                    addr1=str(replica["mac"]).lower(),
                    params1={"ip": str(replica["ip"])},
                )

            self.nodes[name] = node
            print(f"[ORCHESTRATOR] {name} attached to {replica['switch']}")

    def configure_replicas(self):
        """Set and verify each Docker node's Mininet-facing interface."""
        if self.net is None:
            raise RuntimeError("Call attach(net) before configure_replicas()")

        print("[ORCHESTRATOR] Configuring Docker replica interfaces...")
        for replica in self.replicas:
            name = replica["name"]
            node = self.nodes[name]
            switch = self.net.getNodeByName(replica["switch"])
            connections = node.connectionsTo(switch)
            if not connections:
                raise RuntimeError(f"No Mininet link between {name} and {replica['switch']}")

            docker_intf, _switch_intf = connections[0]
            intf_name = docker_intf.name
            quoted_intf = shlex.quote(intf_name)
            mac_address = str(replica["mac"]).lower()
            ip_address = str(replica["ip"])
            quoted_mac = shlex.quote(mac_address)
            quoted_ip = shlex.quote(ip_address)

            commands = [
                f"ip link set dev {quoted_intf} down",
                f"ip addr flush dev {quoted_intf}",
                f"ip link set dev {quoted_intf} address {quoted_mac}",
                f"ip addr add {quoted_ip} dev {quoted_intf}",
                f"ip link set dev {quoted_intf} up",
            ]
            for command in commands:
                output = node.cmd(command)
                if output and any(marker in output for marker in (
                    "Cannot find device", "RTNETLINK answers",
                    "Operation not permitted", "not permitted",
                )):
                    raise RuntimeError(
                        f"Failed configuring {name}/{intf_name}: {output.strip()}"
                    )

            # Read interface information
            ip_raw = node.cmd(
                f"ip -o -4 addr show dev {quoted_intf}"
            )

            mac_raw = node.cmd(
                f"cat /sys/class/net/{quoted_intf}/address"
            )

            # Remove ANSI terminal escape sequences
            ansi_pattern = r"\x1b\[[0-?]*[ -/]*[@-~]"

            ip_clean = re.sub(ansi_pattern, "", ip_raw)
            mac_clean = re.sub(ansi_pattern, "", mac_raw)

            # Extract the actual IPv4 address
            ip_match = re.search(
                r"\binet\s+(\d{1,3}(?:\.\d{1,3}){3})/\d+",
                ip_clean
            )

            if not ip_match:
                raise RuntimeError(
                    f"{name}: impossible to read IPv4 address. "
                    f"Raw output: {ip_raw!r}"
                )

            actual_ip = ip_match.group(1)
            expected_ip = ip_address.split("/")[0]

            # Extract the actual MAC address
            mac_matches = re.findall(
                r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}",
                mac_clean
            )

            if not mac_matches:
                raise RuntimeError(
                    f"{name}: impossible to read MAC address. "
                    f"Raw output: {mac_raw!r}"
                )

            actual_mac = mac_matches[-1].lower()
            expected_mac = mac_address.lower()

            # Validate IP
            if actual_ip != expected_ip:
                raise RuntimeError(
                    f"{name}: expected IP {expected_ip}, got {actual_ip}"
                )

            # Validate MAC
            if actual_mac != expected_mac:
                raise RuntimeError(
                    f"{name}: expected MAC {expected_mac}, got {actual_mac}"
                )

            print(
                f"[NETWORK] {name}: "
                f"IP={actual_ip} MAC={actual_mac} "
                f"Interface={intf_name}"
            )

    def check_instance(self, replica):
        """Probe HTTP from h1 through the emulated network."""
        name = replica["name"]
        try:
            if self.net is None:
                raise RuntimeError("Network is not attached")
            probe = self.net.get("h1")
            if probe is None:
                raise RuntimeError("Probe host h1 was not found")

            ip = str(ipaddress.ip_interface(replica["ip"]).ip)
            url = f"http://{ip}:{self.port}{self.health_path}"
            probe_script = (
                "import json,sys,urllib.request; "
                "u=sys.argv[1]; "
                "r=urllib.request.urlopen(u,timeout=3); "
                "print(json.dumps({'http_status':r.status," 
                "'body':r.read().decode('utf-8')}))"
            )
            # A separate process: the shell of h1 may be busy with a command
            # typed in the CLI, and the replica would seem to be down.
            process = probe.popen(
                ["python3", "-c", probe_script, url],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            try:
                output = process.communicate(timeout=6)[0].decode().strip()
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise RuntimeError("No answer within 6 s") from None
            if not output:
                raise RuntimeError("HTTP probe returned empty output")

            try:
                result = json.loads(output.splitlines()[-1])
            except (IndexError, json.JSONDecodeError) as exc:
                # The last line of a traceback says what went wrong
                raise RuntimeError(output.splitlines()[-1]) from exc

            if result.get("http_status") != 200:
                raise RuntimeError(result.get("error", f"HTTP status {result.get('http_status')}"))
            try:
                health = json.loads(result.get("body", ""))
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"Health endpoint returned invalid JSON: {result.get('body')!r}") from exc

            if (
                health.get("status") != "healthy"
                or health.get("instance") != replica["instance"]
                or health.get("pod") != replica["pod"]
            ):
                raise RuntimeError(f"Invalid health payload: {health!r}")

            record = {
                "name": name,
                "instance": replica["instance"],
                "pod": replica["pod"],
                "ip": ip,
                "port": self.port,
                "switch": replica["switch"],
                "status": "healthy",
                "last_check": datetime.now(timezone.utc).isoformat(),
            }
            self.registry.register(self.service, record)
            previous_state = self.health_state.get(name)
            self.health_state[name] = "healthy"
            if previous_state != "healthy":
                print(f"[HEALTH CHECK] {name} HEALTHY")
                print(f"[REGISTRY] {name} PUBLISHED")

        except Exception as error:
            self.registry.unregister(self.service, name)
            previous_state = self.health_state.get(name)
            self.health_state[name] = "unhealthy"
            if previous_state != "unhealthy":
                print(f"[HEALTH CHECK] {name} UNHEALTHY: {error}")
                print(f"[REGISTRY] {name} REMOVED")

    def check_all(self):
        for replica in self.replicas:
            self.check_instance(replica)

    def monitor(self):
        while not self.stop_event.wait(self.interval):
            self.check_all()

    def start_monitoring(self):
        if self.thread and self.thread.is_alive():
            print("[ORCHESTRATOR] Health monitoring already running")
            return
        print("[ORCHESTRATOR] Starting health monitoring")
        self.stop_event.clear()
        self.check_all()
        self.thread = threading.Thread(
            target=self.monitor,
            name="cloud-health-monitor",
            daemon=True,
        )
        self.thread.start()

    def stop_monitoring(self):
        self.stop_event.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=max(3, self.interval + 1))
        self.thread = None
        print("[ORCHESTRATOR] Monitoring stopped")














