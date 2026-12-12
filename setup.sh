#!/usr/bin/env bash
# Prepare software only. Private restoration and login registration are separate.
set -euo pipefail
umask 077

command -v python3 >/dev/null || {
  echo 'Missing python3. See RECOVERY.md for prerequisites.' >&2
  exit 1
}
exec python3 -B "$(dirname -- "$0")/provision_mac.py" prepare "$@"
