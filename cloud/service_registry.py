import json
import os
import threading


class ServiceRegistry:
    def __init__(self, path):
        self.path = os.fspath(path)
        self._lock = threading.RLock()

        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)

        if not os.path.exists(self.path):
            self._write({"services": {}})

    def _read(self):
        """Read the registry and normalize it to the current data structure."""
        if not os.path.exists(self.path):
            return {"services": {}}

        with open(self.path, "r", encoding="utf-8") as file:
            data = json.load(file)

        if not isinstance(data, dict):
            raise ValueError("The service registry must contain a JSON object")

        # Support both the new format and the previous format:
        # {service: {instance_name: instance_record}}
        raw_services = data.get("services", data)
        if not isinstance(raw_services, dict):
            raise ValueError("The 'services' registry entry must be a JSON object")

        normalized_services = {}
        for service_name, service_data in raw_services.items():
            if not isinstance(service_data, dict):
                raise ValueError(
                    f"Invalid registry entry for service {service_name!r}"
                )

            if "instances" in service_data:
                instances = service_data["instances"]
            else:
                # Convert an entry from the previous registry format.
                instances = service_data

            if not isinstance(instances, dict):
                raise ValueError(
                    f"Invalid instances entry for service {service_name!r}"
                )

            normalized_services[service_name] = {"instances": instances}

        return {"services": normalized_services}

    def _write(self, data):
        """Write the registry atomically to avoid partially written JSON."""
        temporary = self.path + ".tmp"

        with open(temporary, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=4)
            file.write("\n")

        os.replace(temporary, self.path)

    def clear_service(self, service_name):
        with self._lock:
            data = self._read()
            data.setdefault("services", {})[service_name] = {"instances": {}}
            self._write(data)

    def register(self, service_name, instance_record):
        name = instance_record.get("name")

        if not name:
            raise ValueError(
                "An instance record must contain a non-empty 'name'"
            )

        with self._lock:
            data = self._read()

            service = data.setdefault(
                "services", {}
            ).setdefault(
                service_name, {"instances": {}}
            )

            instances = service.setdefault("instances", {})

            # Check whether the replica already exists.
            is_new = name not in instances

            # Always refresh the information and last_check.
            instances[name] = instance_record

            self._write(data)

            # Display REGISTERED only on the first registration.
            if is_new:
                print(
                    f"[REGISTRY] REGISTERED {name} - "
                    f"{instance_record.get('ip')}"
                )

            return is_new

    def unregister(self, service_name, name):
        with self._lock:
            data = self._read()
            services = data.setdefault("services", {})
            service = services.setdefault(
                service_name, {"instances": {}}
            )
            instances = service.setdefault("instances", {})

            if name in instances:
                del instances[name]
                self._write(data)
                print(f"[REGISTRY] REMOVED {name}")

    def get_services(self, service_name):
        with self._lock:
            data = self._read()
            service = data.get("services", {}).get(service_name, {})
            return service.get("instances", {})


