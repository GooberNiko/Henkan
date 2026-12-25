#!/usr/bin/env bash
# Henkan on Linux.   ./henkan.sh            the window
#                    ./henkan.sh convert …  the command line (same as python henkan.py …)
here="$(dirname "$(readlink -f "$0")")"
py="$here/.venv/bin/python"
if [ ! -x "$py" ]; then
    echo "Henkan is not set up yet. Run:  bash \"$here/install.sh\""
    exit 1
fi
if [ $# = 0 ]; then
    exec "$py" "$here/gui.py"
fi
exec "$py" -u "$here/henkan.py" "$@"
