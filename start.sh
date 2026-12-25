#!/usr/bin/env bash
# Only reopen an existing recorder. The install and service controls are separate.
set -euo pipefail
umask 077

if (( $# )); then
  echo 'Usage: ./start.sh   (open running Mac dashboard). See INSTALL.md for first launch.' >&2
  exit 2
fi
base="$HOME/Library/Application Support/Strap Lab"
runtime="$base/runtime/bin/python"
app="$base/app-0.7"
if [[ ! -x "$runtime" || ! -f "$app/station.py" ]]; then
  echo 'Strap Lab is not installed. See INSTALL.md, or RECOVERY.md for a replacement Mac.' >&2
  exit 1
fi
if [[ ! -f "$base/collector.lock" || ! -s "$base/running.json" ]]; then
  echo 'The collector is not ready. See RUN-OFFLINE.md for startup checks.' >&2
  exit 1
fi
exec "$runtime" -I -B -c '
import subprocess
import sys
sys.path.insert(0, sys.argv[1])
import station

if not station.locked():
    raise SystemExit("The collector is offline. See RUN-OFFLINE.md for startup checks.")
try:
    station.show()
except (OSError, KeyError, ValueError, subprocess.CalledProcessError):
    raise SystemExit("Could not open the dashboard. See RUN-OFFLINE.md.") from None
' "$app"
