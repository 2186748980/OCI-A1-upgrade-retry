#!/bin/bash
# Watchdog for oci-upgrade-retry — mirrors the author's "every 20 minutes"
# check (his cloud computer would occasionally kill the service, and the
# watchdog rebuilt/restarted it automatically).
#
# Run by oci-upgrade-retry-watchdog.timer every 20 minutes, or by hand:
#   ./watchdog.sh
#
# Behaviour:
#   * retry service active            -> do nothing
#   * log already says SUCCESS        -> do nothing (upgrade is done)
#   * log shows a FATAL error         -> do nothing (auth/rate-limit: a human
#                                          must fix the credentials first;
#                                          blindly restarting risks lockout)
#   * no ~/.oci/config yet            -> do nothing (nothing to run with)
#   * otherwise (crashed / stopped)   -> systemctl start oci-upgrade-retry
set -u

BASE_DIR="$(cd "$(dirname "$0")" && pwd)"
SERVICE="oci-upgrade-retry"
LOG="$BASE_DIR/upgrade_retry.log"
WATCHDOG_LOG="$BASE_DIR/watchdog.log"
CONFIG="${OCI_CONFIG_FILE:-$HOME/.oci/config}"

ts() { TZ=Asia/Shanghai date '+%Y-%m-%d %H:%M:%S %Z'; }

say() { echo "[$(ts)] $*" | tee -a "$WATCHDOG_LOG"; }

if systemctl is-active --quiet "$SERVICE"; then
    exit 0
fi

if [ -f "$LOG" ] && grep -q "SUCCESS" "$LOG"; then
    say "watchdog: upgrade already SUCCESS, not restarting"
    exit 0
fi

if [ -f "$LOG" ] && tail -n 200 "$LOG" | grep -q "FATAL"; then
    say "watchdog: FATAL error in log, not restarting (fix credentials first)"
    exit 0
fi

if [ ! -f "$CONFIG" ]; then
    say "watchdog: no OCI config at $CONFIG, not starting"
    exit 0
fi

say "watchdog: $SERVICE is not active, starting it"
if systemctl start "$SERVICE"; then
    say "watchdog: $SERVICE started"
else
    say "watchdog: FAILED to start $SERVICE"
fi
