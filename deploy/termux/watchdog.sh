#!/data/data/com.termux/files/usr/bin/bash
#
# Restart the watcher if it isn't running. Registered as a */15 cron job by
# setup.sh, so a crash or an Android OOM kill self-heals within 15 minutes.
#
# Also the manual way to start it:  ./deploy/termux/watchdog.sh

set -uo pipefail

TRAGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$TRAGENT_DIR"
mkdir -p logs

# Already alive? Nothing to do.
if pgrep -f "scripts/watch.py" > /dev/null 2>&1; then
  exit 0
fi

# A lock file left by a killed process would block startup — clear it if the
# owning pid is gone.
if [ -f .tragent.lock ]; then
  pid="$(awk '{print $1}' .tragent.lock 2>/dev/null)"
  if [ -n "${pid:-}" ] && ! kill -0 "$pid" 2>/dev/null; then
    rm -f .tragent.lock
  fi
fi

termux-wake-lock 2>/dev/null || true

echo "$(date '+%Y-%m-%d %H:%M:%S') watchdog: starting watcher" >> logs/watcher.log
nohup .venv/bin/python -u scripts/watch.py --quiet >> logs/watcher.log 2>&1 &

# Keep the log from eating the phone's storage.
if [ -f logs/watcher.log ] && [ "$(wc -c < logs/watcher.log)" -gt 10485760 ]; then
  tail -c 2097152 logs/watcher.log > logs/watcher.log.tmp
  mv logs/watcher.log.tmp logs/watcher.log
fi
