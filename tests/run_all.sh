#!/bin/bash
# Runs the end-to-end tests one after the other, inside the lab container.
#
# Usage: tests/run_all.sh [NAME ...]      for example: tests/run_all.sh arp ecmp
# Logs:  data/tests/<date>/<name>.log and summary.txt
cd "$(dirname "$0")/.."
names=("$@")
[ $# -eq 0 ] && names=(arp failures telemetry ecmp congestion prediction qos cloud comparison)
out="data/tests/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$out"
failed=0

for name in "${names[@]}"; do
    # What a crashed run may have left behind
    mn -c > /dev/null 2>&1
    started=$SECONDS
    if python3 "tests/test_$name.py" --python /opt/venv/bin/python > "$out/$name.log" 2>&1; then
        status=PASS
    else
        status=FAIL
        failed=1
    fi
    printf '%-12s %s  %4d s  %s\n' "$name" "$status" $((SECONDS - started)) \
        "$(grep -a 'Reussis' "$out/$name.log" | tail -1)" | tee -a "$out/summary.txt"
done
echo "Logs: $out"
exit $failed
