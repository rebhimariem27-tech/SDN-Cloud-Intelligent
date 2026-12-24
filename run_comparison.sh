#!/bin/bash
# Full comparison of the three strategies, on any PC with Linux and Docker.
#
#   ./run_comparison.sh                 180 runs, then one file with the results
#   ./run_comparison.sh --seeds 1       18 runs, to try
#   ./run_comparison.sh --import FILE   adds the results of another PC
#
# Other options go to experiments/campaign.py: --name, --scenarios, --strategies.
# After an interruption, start the same command again: it continues.
set -euo pipefail
cd "$(dirname "$0")"

fail() { echo "$*" >&2; exit 1; }
command -v docker > /dev/null || fail "Docker is not installed."
docker info > /dev/null 2>&1 || fail "Docker is not running, or your user may not use it."
docker compose version > /dev/null 2>&1 || fail "Docker Compose is missing."

mkdir -p data
lab() { docker compose exec -T lab "$@"; }

if [ "${1:-}" = --import ]; then
    file=${2:-}
    [ -f "$file" ] || fail "Usage: ./run_comparison.sh --import FILE"
    # One directory, the name of the comparison, and nothing outside it
    names=$(tar -tzf "$file" | cut -d/ -f1 | sort -u)
    [[ "$names" =~ ^[A-Za-z0-9_-]+$ ]] || fail "$file was not made by this script."
    docker compose up -d --build --wait
    lab test ! -e "data/campaign/$names" || fail "data/campaign/$names already exists. Rename or delete it first."
    lab mkdir -p data/campaign
    lab tar -xzf - --no-same-owner -C data/campaign < "$file"
    echo "Imported. Open http://localhost:8050/comparaison.html"
    exit
fi

name=final
for ((i = 1; i < $#; i++)); do
    [ "${!i}" = --name ] && { j=$((i + 1)); name=${!j}; }
done
[[ "$name" =~ ^[A-Za-z0-9_-]+$ ]] || fail "The name may only contain letters, digits, - and _."

echo "Starting the lab container. The first time, building it takes several minutes."
docker compose up -d --build --wait lab
log=data/campaign/$name.log

# Only the program itself, not a command that contains its name
if lab pgrep -f "^python3 experiments/campaign.py" > /dev/null; then
    echo "A comparison is already running: showing its progress."
else
    lab mkdir -p data/campaign
    # Detached: closing this terminal does not stop the runs
    docker compose exec -d lab bash -c 'log=$1; shift; exec python3 experiments/campaign.py "$@" > "$log" 2>&1' \
        campaign "$log" "$@"
    sleep 3
fi

echo "Keep this PC plugged in and do not use it meanwhile."
echo "Ctrl+C only leaves this view: start the same command again to come back."
follow() {
    lab bash -c 'tail -n +1 -f "$1" & while pgrep -f "^python3 experiments/campaign.py" > /dev/null; do sleep 2; done; sleep 1; kill $!' follow "$log"
}
if command -v systemd-inhibit > /dev/null; then
    # Stops the PC from falling asleep while this view is open
    export -f lab follow; export log
    systemd-inhibit --what=sleep:idle --who=SDN --why="Comparison running" bash -c follow || follow
else
    follow
fi

lab grep -q '^Finished' "$log" || fail "The comparison stopped before the end. See $log, then start again."
file=comparison-$name-$(date +%Y%m%d-%H%M).tar.gz
lab tar -czf - -C data/campaign "$name" > "$file"
echo
echo "Results: $file ($(du -h "$file" | cut -f1))"
echo "On the other PC: ./run_comparison.sh --import $file"
