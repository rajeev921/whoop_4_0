#!/bin/bash
set -eu
umask 077
base="$HOME/Library/Application Support/Strap Lab"
exec "$base/runtime/bin/python" -I -B "$base/Phone/setup_phone.py" address
