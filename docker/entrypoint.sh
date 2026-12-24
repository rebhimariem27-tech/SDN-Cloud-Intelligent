#!/bin/bash
# Starts the two services the lab depends on, then runs the given command.
set -e

# cgroup v2: a cgroup that holds processes cannot delegate its controllers.
# Move ours aside so that the inner Docker can create containers.
if [ -f /sys/fs/cgroup/cgroup.controllers ]; then
    mkdir -p /sys/fs/cgroup/init
    xargs -rn1 < /sys/fs/cgroup/cgroup.procs > /sys/fs/cgroup/init/cgroup.procs 2>/dev/null || true
    sed -e 's/ / +/g' -e 's/^/+/' /sys/fs/cgroup/cgroup.controllers \
        > /sys/fs/cgroup/cgroup.subtree_control 2>/dev/null || true
fi

# Open vSwitch: the 20 switches of the Fat-Tree.
# ovs-ctl only starts the database. Its next step would insert and remove
# kernel modules, "bridge" included, and the kernel is shared with the host.
# ovs-vswitchd is started directly: the kernel loads openvswitch on demand.
{
    /usr/share/openvswitch/scripts/ovs-ctl start --system-id=random --no-ovs-vswitchd
    ovs-vswitchd unix:/var/run/openvswitch/db.sock --pidfile --detach \
        --log-file=/var/log/openvswitch/ovs-vswitchd.log
} > /var/log/ovs-start.log 2>&1 || { cat /var/log/ovs-start.log; exit 1; }

# Docker inside the lab: the web replicas, isolated from the host's Docker
rm -f /var/run/docker.pid /run/docker/containerd/containerd.pid
dockerd > /var/log/dockerd.log 2>&1 &
for _ in $(seq 60); do
    docker info > /dev/null 2>&1 && break
    sleep 0.5
done
docker info > /dev/null 2>&1 || { tail -30 /var/log/dockerd.log; exit 1; }

touch /run/lab-ready
echo "[LAB] Open vSwitch and Docker are ready"
exec "$@"
