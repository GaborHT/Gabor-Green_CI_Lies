#!/bin/sh
# greenci hook launcher (Linux/macOS).
#
# Every failure path ends with `exit 0` and `{}` on stdout. The harness treats a
# non-zero preToolUse exit as *deny*, so a missing interpreter here would lock the
# agent out of every tool rather than simply skipping the quality gate.
set -u

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
bootstrap="$here/../../hook/src/hook/_bootstrap.py"

# The package venv first: it is the only interpreter guaranteed to have the
# runtime dependencies. Then real names on PATH, newest first.
for candidate in \
    "$here/../../hook/.venv/bin/python" \
    python3.14 python3.13 python3 python
do
    case "$candidate" in
        */*) [ -x "$candidate" ] && exec "$candidate" "$bootstrap" ;;
        *) command -v "$candidate" >/dev/null 2>&1 && exec "$candidate" "$bootstrap" ;;
    esac
done

printf 'greenci hook: no Python interpreter found, so the quality gate did not run.\n' >&2
printf '{}\n'
exit 0
