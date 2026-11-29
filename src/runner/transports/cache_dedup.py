"""The cluster dedup pass over Snakemake's output cache, one shell run per collect."""

from __future__ import annotations

import math
import shlex
from dataclasses import dataclass

# Only provenance keys, as Snakemake fills `tmp*` directories before renaming them in.
_KEY_GLOB = "[0-9a-f]" * 64 + "*"

# One outcome letter per file on stdout, C claimed, W swapped, S skipped, F failed.
_PER_FILE = r"""
n=0
for f; do
    [ "$(date +%s)" -lt "$deadline" ] || exit 0
    n=$((n + 1))
    rel=${f#output-cache/}
    ptr=index/$rel
    if [ -f "$ptr" ] && read -r h s < "$ptr" &&
        [ "$f" -ef "objects/${h%"${h#??}"}/$h" ]; then
        echo S
        continue
    fi
    out=$(sha256sum "$f" 2>/dev/null) || { echo F; continue; }
    h=${out%% *}
    h=${h#\\}
    case $h in
        *[!0-9a-f]*|'') echo F; continue ;;
    esac
    [ ${#h} -eq 64 ] || { echo F; continue; }
    s=$(wc -c < "$f" | tr -d ' \t')
    case $s in
        *[!0-9]*|'') echo F; continue ;;
    esac
    dir=objects/${h%"${h#??}"}
    blob=$dir/$h
    mkdir -p "$dir" || { echo F; continue; }
    if ln "$f" "$blob" 2>/dev/null; then
        chmod 0444 "$blob" || { echo F; continue; }
        o=C
    elif [ "$f" -ef "$blob" ]; then
        chmod 0444 "$blob" || { echo F; continue; }
        o=S
    else
        t=$tmp/$$.$n
        if ! { ln "$blob" "$t" && mv -f "$t" "$f"; }; then
            rm -f "$t"
            echo F
            continue
        fi
        o=W
    fi
    # mirror_hashes.parse_pointers is the one reader of this index/<rel> format.
    t=$tmp/$$.$n.ptr
    if ! { printf '%s %s\n' "$h" "$s" > "$t" &&
        mkdir -p "${ptr%/*}" && mv -f "$t" "$ptr"; }; then
        rm -f "$t"
        echo F
        continue
    fi
    echo "$o"
done
"""

SCRIPT = f"""
cd "$1" 2>/dev/null && [ -d output-cache ] || exit 0
tmp=.dedup-tmp
if ! err=$(mkdir -p "$tmp" 2>&1); then
    echo "SKIP cannot create the dedup directories: $err"
    exit 0
fi
find "$tmp" -mindepth 1 -type f -mmin +60 -delete 2>/dev/null
probe=
for e in output-cache/{_KEY_GLOB}; do
    [ -e "$e" ] || continue
    probe=$(find "$e" -type f -print 2>/dev/null | head -n 1)
    [ -n "$probe" ] && break
done
[ -n "$probe" ] || exit 0
if ! err=$(ln "$probe" "$tmp/probe.$$" 2>&1); then
    echo "SKIP hardlink probe failed: $err"
    exit 0
fi
rm -f "$tmp/probe.$$"
if ! err=$(mkdir -p objects index 2>&1); then
    echo "SKIP cannot create the dedup directories: $err"
    exit 0
fi
deadline=$(($(date +%s) + $2))
export tmp deadline
for e in output-cache/{_KEY_GLOB}; do
    [ "$(date +%s)" -lt "$deadline" ] || break
    [ -e "$e" ] || continue
    find "$e" -type f -exec sh -c {shlex.quote(_PER_FILE)} sh {{}} +
done
"""


@dataclass(frozen=True)
class DedupReport:
    """What one pass did per file, `skip_reason` when it did not run at all."""

    claimed: int = 0
    swapped: int = 0
    skipped: int = 0
    failed: int = 0
    skip_reason: str | None = None


def dedup_command(cache_root: str, budget: float) -> str:
    """The shell command running the pass over `cache_root` within `budget` seconds.

    The script stops taking new files at the deadline, and `timeout` cuts the
    file in hand.
    """
    return (
        f"timeout {budget} sh -c {shlex.quote(SCRIPT)} sh "
        f"{shlex.quote(cache_root)} {math.ceil(budget)}"
    )


def parse_report(stdout: str) -> DedupReport:
    """Count the pass's outcome lines, so a pass cut by its budget still reports."""
    counts = {"C": 0, "W": 0, "S": 0, "F": 0}
    reason = None
    for line in stdout.splitlines():
        if line in counts:
            counts[line] += 1
        elif line.startswith("SKIP "):
            reason = line.removeprefix("SKIP ").strip()
    return DedupReport(
        claimed=counts["C"],
        swapped=counts["W"],
        skipped=counts["S"],
        failed=counts["F"],
        skip_reason=reason,
    )
