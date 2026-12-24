"""Set the capacity and the delay of the links with Linux tc.

Lighter than Mininet's TCLink, and LLDP packets go first: a saturated
link must not be mistaken for a failed one.

    tbf 1:       total rate of the interface
      prio 10:   10:1 LLDP, 10:2 priority traffic, 10:3 other traffic
        pfifo    short queues, to keep the delay low when saturated
        netem    instead of pfifo when the link has a delay

The controller carries priority traffic with MPLS labels. The class is in
the 3 TC bits of the label, so the switches of the path do not look at
the IP packet.
"""

import re

# Codes that the terminal of a Docker host adds to the output
TERMINAL_CODES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

# Traffic class written in the labels by the controller
PRIORITY_TC = 5

# Position of the TC bits in a label: 20 bits of label, 3 of TC, 1 of
# end of stack, 8 of TTL
TC_SHIFT = 9
TC_MASK = 0x7 << TC_SHIFT

# A label adds 4 bytes to full-size packets
MTU = 1504

QUEUE_PACKETS = 50


def burst_size(mbps):
    """Bytes sent at once by tbf: at least 10 full-size packets."""
    return max(15000, int(mbps * 1e6 / 8 / 250))


def limit_access(end, mbps):
    """Limit one end of a host link. It carries neither LLDP nor labels."""
    output = end.node.cmd(
        f"{{ tc qdisc del dev {end} root 2>/dev/null; true; }} && "
        f"tc qdisc add dev {end} root handle 1: tbf "
        f"rate {mbps}mbit burst {burst_size(mbps)} limit 100000 && "
        f"tc qdisc add dev {end} parent 1:1 handle 10: "
        f"pfifo limit {QUEUE_PACKETS}"
    )
    output = TERMINAL_CODES.sub("", output).strip()
    if output:
        raise RuntimeError(f"tc failed on {end}: {output}")


def limit_links(net, mbps, delay_ms=0, access_mbps=None):
    """Limit each direction of every switch-to-switch link.

    delay_ms is added to each direction of these links. With access_mbps,
    the links of the hosts are limited too: the last link can then be the
    one that saturates, as when many senders target one receiver.
    Return the number of limited interfaces.
    """
    switches = set(net.switches)
    count = 0
    queue = (
        f"netem delay {delay_ms}ms limit {QUEUE_PACKETS}" if delay_ms
        else f"pfifo limit {QUEUE_PACKETS}"
    )

    for link in net.links:
        ends = (link.intf1, link.intf2)

        if not all(end.node in switches for end in ends):
            if access_mbps:
                for end in ends:
                    limit_access(end, access_mbps)
                    count += 1
            continue

        for end in ends:
            burst = burst_size(mbps)
            output = end.node.cmd(
                f"ip link set dev {end} mtu {MTU} && "
                f"{{ tc qdisc del dev {end} root 2>/dev/null; true; }} && "
                f"tc qdisc add dev {end} root handle 1: tbf "
                f"rate {mbps}mbit burst {burst} limit 100000 && "
                f"tc qdisc add dev {end} parent 1:1 handle 10: prio "
                f"bands 3 priomap {'2 ' * 16}&& "
                f"tc qdisc add dev {end} parent 10:2 handle 20: {queue} && "
                f"tc qdisc add dev {end} parent 10:3 handle 30: {queue} && "
                f"tc filter add dev {end} parent 10: protocol 0x88cc "
                f"prio 1 u32 match u32 0 0 flowid 10:1 && "
                f"tc filter add dev {end} parent 10: protocol 0x8847 "
                f"prio 2 u32 match u32 {PRIORITY_TC << TC_SHIFT:#x} "
                f"{TC_MASK:#x} at 0 flowid 10:2"
            )
            if output.strip():
                raise RuntimeError(f"tc failed on {end}: {output.strip()}")
            count += 1

    return count
