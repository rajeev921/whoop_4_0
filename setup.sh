#!/usr/bin/env bash
# Set up Strap Lab step by step. Without a step it only prepares the software.
set -euo pipefail
umask 077

here=$(cd -- "$(dirname -- "$0")" && pwd)
runtime="$HOME/Library/Application Support/Strap Lab/runtime/bin/python"
case "${1:-prepare}" in
  prepare|--*)
    [[ "${1:-}" == prepare ]] && shift
    command -v uv >/dev/null || {
      echo 'Missing uv. See INSTALL.md for the tools.' >&2
      exit 1
    }
    # Apple ships an older Python, so let uv provide the right one.
    exec uv run --no-project --python 3.14 python -B "$here/provision_mac.py" prepare "$@"
    ;;
  -h|help)
    sed -n '/^    \.\/setup.* [a-z]/p' "$here/first_run.py" | sed '/ADDRESS$/d'
    ;;
  *)
    [[ -x "$runtime" ]] || {
      echo 'Run ./setup.sh first.' >&2
      exit 1
    }
    exec "$runtime" -B "$here/first_run.py" "$@"
    ;;
esac
