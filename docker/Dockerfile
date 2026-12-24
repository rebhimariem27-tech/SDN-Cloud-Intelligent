# Lab image: everything the network needs, with fixed versions.
# Nothing is installed on the host.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    container=docker

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential git ca-certificates python3 python3-dev python3-venv \
        openvswitch-switch iproute2 iputils-ping net-tools ethtool iptables kmod \
        procps psmisc socat sudo curl tcpdump iperf3 nginx-light docker.io \
    && rm -rf /var/lib/apt/lists/*

# Containernet is Mininet plus Docker hosts. The commit is fixed because its
# main branch moves.
ARG CONTAINERNET_COMMIT=8e0aabef8f23def3961b30897dd486191d9bd693
RUN git clone https://github.com/containernet/containernet /opt/containernet \
    && git -C /opt/containernet checkout -q $CONTAINERNET_COMMIT \
    && python3 -m venv /opt/venv \
    && make -C /opt/containernet mnexec \
    && install /opt/containernet/mnexec /usr/local/bin/mnexec

ENV VIRTUAL_ENV=/opt/venv PATH=/opt/venv/bin:$PATH

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
    && pip install --no-cache-dir /opt/containernet \
    && ln -s /opt/venv /root/sdn-env

# Local time in the logs and measurements
RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY docker/entrypoint.sh /usr/local/bin/lab-entrypoint
RUN chmod +x /usr/local/bin/lab-entrypoint

WORKDIR /workspace
ENTRYPOINT ["lab-entrypoint"]
CMD ["sleep", "infinity"]
