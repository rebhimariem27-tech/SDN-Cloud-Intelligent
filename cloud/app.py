from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import socket
import time
import threading

INSTANCE = os.getenv("INSTANCE_NAME", socket.gethostname())
POD = os.getenv("POD_NAME", "unknown")

START_TIME = time.time()
REQUEST_COUNT = 0
LOCK = threading.Lock()


class CloudHandler(BaseHTTPRequestHandler):

    def do_GET(self):
        global REQUEST_COUNT

        if self.path == "/health":
            response = {
                "status": "healthy",
                "instance": INSTANCE,
                "pod": POD
            }
            status_code = 200

        elif self.path == "/" or self.path == "/info":
            with LOCK:
                REQUEST_COUNT += 1
                count = REQUEST_COUNT

            response = {
                "application": "SDN Cloud Application",
                "instance": INSTANCE,
                "pod": POD,
                "requests": count,
                "uptime": round(time.time() - START_TIME, 2)
            }
            status_code = 200

        else:
            response = {"error": "Not found"}
            status_code = 404

        body = json.dumps(response, indent=4).encode()

        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Replica", INSTANCE)
        self.end_headers()

        self.wfile.write(body)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 8080), CloudHandler)

    print("===================================")
    print(" SDN CLOUD APPLICATION STARTED")
    print(f" Instance: {INSTANCE}")
    print(f" Pod: {POD}")
    print(" Port: 8080")
    print("===================================")

    server.serve_forever()
