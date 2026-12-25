#!/bin/bash
# Starts FlipStack on a virtual display, with an empty library.
# Fails if it closes, reports an error, can't show its icons, or doesn't create the library.
# Usage: check_startup.sh COMMAND [ARGUMENTS...]
export XDG_DATA_HOME=$(mktemp -d) LIBGL_ALWAYS_SOFTWARE=1
log="$XDG_DATA_HOME/log.txt"

xvfb-run -a timeout 20 "$@" > "$log" 2>&1
status=$?
cat "$log"

if [ $status -ne 124 ]; then echo "FAILED: the app closed by itself (exit code $status)"; exit 1; fi
if grep -q "Traceback" "$log"; then echo "FAILED: the app reported an error"; exit 1; fi
if grep -q "Failed to load icon" "$log"; then echo "FAILED: icons are missing"; exit 1; fi
if [ ! -s "$XDG_DATA_HOME/flipstack/flipstack.db" ]; then echo "FAILED: no library was created"; exit 1; fi
echo "OK: the app started and kept running"
