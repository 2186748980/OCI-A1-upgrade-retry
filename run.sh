#!/bin/bash
# Manual start of the upgrade retry loop (no systemd needed).
# Detaches the process so it survives this shell; check upgrade_retry.log.
#   ./run.sh
set -u
cd "$(dirname "$0")"
if pgrep -f "upgrade_retry.py" >/dev/null; then
    echo "upgrade_retry.py is already running (PID $(pgrep -f 'upgrade_retry.py' | head -1))"
    exit 0
fi
setsid ./venv/bin/python upgrade_retry.py >> upgrade_retry.log 2>&1 < /dev/null &
echo "started upgrade_retry.py, PID $!"
echo "log: $(pwd)/upgrade_retry.log"
