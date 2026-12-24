"""Settings shared by several modules of the controller."""

import os


def read_capacity():
    """Capacity of the links between switches in Mb/s, 0 if not limited."""
    try:
        return max(0.0, float(os.environ.get("SDN_LINK_CAPACITY", 0)))
    except ValueError:
        return 0.0
