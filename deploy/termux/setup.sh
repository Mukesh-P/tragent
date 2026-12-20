#!/data/data/com.termux/files/usr/bin/bash
#
# Tragent — one-time setup on an Android phone running Termux.
#
#   bash deploy/termux/setup.sh
#
# Installs dependencies, creates the venv, seeds .env, and registers the
# boot + watchdog jobs. Safe to re-run.

set -euo pipefail

say() { printf '\n\033[1m▸ %s\033[0m\n' "$*"; }
warn() { printf '\033[33m  ! %s\033[0m\n' "$*"; }

TRAGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$TRAGENT_DIR"

say "Tragent setup — $TRAGENT_DIR"

# ── 1. System packages ────────────────────────────────────────────────
say "Installing packages (python, git, cronie, termux-api)"
pkg update -y
pkg upgrade -y
pkg install -y python git cronie termux-api libexpat openssl

# numpy MUST come from Termux, not pip. Android's bionic libc lacks the
# `long double` complex math functions (ctanhl, csinhl, ...) that numpy's
# source build calls, so `pip install numpy` fails with:
#     error: call to undeclared library function 'ctanhl'
# Termux ships a patched build; we use that and let the venv see it.
say "Installing prebuilt numpy (pip cannot build it on Android)"
pkg install -y python-numpy

# pydantic-core is Rust, and PyPI has no Android wheel — it needs a toolchain.
if ! python -c "import pydantic_core" 2>/dev/null; then
  say "Installing Rust toolchain (needed to build pydantic-core)"
  pkg install -y rust binutils || warn "rust install failed — pydantic may not build"
fi

# ── 2. Wake lock ──────────────────────────────────────────────────────
# Without this Android suspends the process within minutes of screen-off and
# the watcher silently stops. This is the single most important step.
say "Acquiring wake lock"
termux-wake-lock || warn "termux-wake-lock unavailable — install the Termux:API app"

# ── 3. Python environment ─────────────────────────────────────────────
# --system-site-packages is what lets the venv reach Termux's patched numpy.
# Without it, pip would try to build numpy from source and fail on bionic.
say "Creating virtualenv (with access to Termux's numpy)"
rm -rf .venv
python -m venv --system-site-packages .venv
.venv/bin/pip install --upgrade pip -q

say "Installing Python dependencies (Rust build for pydantic may take a while)"
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-2}"   # a phone is not a build server
.venv/bin/pip install -r requirements-termux.txt

say "Verifying imports"
.venv/bin/python - <<'PYCHECK'
import sys
missing = []
for module in ("numpy", "fastapi", "uvicorn", "pydantic", "pydantic_settings",
               "sqlalchemy", "httpx", "anthropic"):
    try:
        __import__(module)
    except ImportError as exc:
        missing.append(f"{module}: {exc}")
if missing:
    print("MISSING:", *missing, sep="\n  ")
    sys.exit(1)
import numpy
print(f"  all dependencies present (numpy {numpy.__version__})")
PYCHECK

# ── 4. Config ─────────────────────────────────────────────────────────
if [ ! -f .env ]; then
  say "Creating .env"
  cp .env.example .env
  # A phone is on a residential IP and battery — poll a little less eagerly
  # than a laptop, and let the quiet-period backoff do the rest.
  sed -i 's/^NEWS_INTERVAL_SECONDS=.*/NEWS_INTERVAL_SECONDS=600/' .env 2>/dev/null || true
  warn "Edit .env and add ANTHROPIC_API_KEY if you want the agent layer"
fi

# ── 5. Storage access (for backups to shared storage) ─────────────────
if [ ! -d "$HOME/storage" ]; then
  say "Requesting storage permission (accept the Android prompt)"
  termux-setup-storage || warn "storage permission skipped — backups disabled"
fi

# ── 6. First collection ───────────────────────────────────────────────
say "Running first collection (2-4 minutes)"
.venv/bin/python scripts/collect.py || warn "first collection had errors — check above"

# ── 7. Boot + watchdog jobs ───────────────────────────────────────────
say "Installing boot script"
mkdir -p "$HOME/.termux/boot"
cat > "$HOME/.termux/boot/tragent.sh" <<EOF
#!/data/data/com.termux/files/usr/bin/sh
termux-wake-lock
cd "$TRAGENT_DIR"
exec .venv/bin/python -u scripts/watch.py --quiet >> logs/watcher.log 2>&1
EOF
chmod +x "$HOME/.termux/boot/tragent.sh"
mkdir -p logs

say "Installing watchdog (restarts the watcher if it dies)"
crond 2>/dev/null || true
( crontab -l 2>/dev/null | grep -v 'tragent-watchdog' ; \
  echo "*/15 * * * * $TRAGENT_DIR/deploy/termux/watchdog.sh # tragent-watchdog" \
) | crontab -
chmod +x deploy/termux/watchdog.sh

cat <<EOF

  Setup complete.

  Start it now:      ./deploy/termux/watchdog.sh
  Watch it live:     tail -f logs/watcher.log
  Check health:      .venv/bin/python -c "import json,urllib.request as u; \\
                       print(u.urlopen('http://127.0.0.1:8100/api/live').read().decode())"

  Still to do by hand — Android will kill this otherwise:
    1. Install "Termux:Boot" from F-Droid and open it once (enables restart-on-reboot).
    2. Install "Termux:API" from F-Droid (enables the wake lock).
    3. Android Settings > Apps > Termux > Battery > Unrestricted.
    4. Cap charging at ~80% if your phone supports it — see deploy/termux/README.md.

EOF
