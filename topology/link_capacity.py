"""Limit the capacity of the links between switches with Linux tc.

Lighter than Mininet's TCLink, and LLDP packets go first: a saturated
link must not be mistaken for a failed one.

    tbf 1:       total rate of the interface
      prio 10:   10:1 LLDP, 10:2 unused, 10:3 other traffic
        pfifo    short queue, to keep the delay low when saturated
"""

QUEUE_PACKETS = 50


def limit_links(net, mbps):
    """Limit each direction of every switch-to-switch link."""
    switches = set(net.switches)
    count = 0

    for link in net.links:
        ends = (link.intf1, link.intf2)

        if not all(end.node in switches for end in ends):
            continue

        for end in ends:
            # At least 10 full-size packets
            burst = max(15000, int(mbps * 1e6 / 8 / 250))
            output = end.node.cmd(
                f"tc qdisc del dev {end} root 2>/dev/null; "
                f"tc qdisc add dev {end} root handle 1: tbf "
                f"rate {mbps}mbit burst {burst} limit 100000 && "
                f"tc qdisc add dev {end} parent 1:1 handle 10: prio "
                f"bands 3 priomap {'2 ' * 16}&& "
                f"tc qdisc add dev {end} parent 10:3 handle 30: "
                f"pfifo limit {QUEUE_PACKETS} && "
                f"tc filter add dev {end} parent 10: protocol 0x88cc "
                f"prio 1 u32 match u32 0 0 flowid 10:1"
            )
            if output.strip():
                raise RuntimeError(f"tc failed on {end}: {output.strip()}")
            count += 1

    return count
