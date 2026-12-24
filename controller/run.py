#!/usr/bin/env python3
"""Start the controller. Works with every version of os-ken.

os-ken 4 removed the osken-manager command, so the application is started
from Python.

Usage: python3 controller/run.py [--port 6633]
"""
import argparse
import logging
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from os_ken import cfg
from os_ken.base.app_manager import AppManager
from os_ken.controller import controller  # noqa: F401  registers the options


def main():
    parser = argparse.ArgumentParser(description="Fat-Tree SDN controller")
    parser.add_argument("--port", type=int, default=6633, help="OpenFlow port")
    args = parser.parse_args()

    signal.signal(signal.SIGINT, signal.SIG_DFL)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    cfg.CONF(["--ofp-tcp-listen-port", str(args.port)], project="os_ken")
    AppManager.run_apps(["controller.sdn_controller"])


if __name__ == "__main__":
    main()
