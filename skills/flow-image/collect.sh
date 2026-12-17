#!/usr/bin/env bash
# Moves images harvested by harvest.js out of Chrome's download directory
# and into the destination folder (default: ./generated).
#
#   collect.sh <prefix> [dest-dir] [expected-count]
#
# Resolves Chrome's real download directory from its Preferences file rather
# than assuming ~/Downloads, because it is frequently configured elsewhere.
set -uo pipefail

PREFIX="${1:?usage: collect.sh <prefix> [dest-dir] [expected-count]}"
DEST="${2:-generated}"
EXPECT="${3:-0}"

PREFS="$HOME/AppData/Local/Google/Chrome/User Data/Default/Preferences"
DLDIR=""
if [ -f "$PREFS" ]; then
  DLDIR=$(tr ',' '\n' < "$PREFS" \
    | grep -o '"default_directory":"[^"]*"' | head -1 \
    | sed 's/.*:"//; s/"$//' | sed 's|\\|/|g')
fi
[ -z "$DLDIR" ] && DLDIR="$HOME/Downloads"
DLDIR=$(printf '%s' "$DLDIR" | sed 's|//*|/|g; s|/$||')
if [ ! -d "$DLDIR" ]; then
  echo "ERROR: Chrome download directory not found: $DLDIR" >&2
  exit 1
fi

# Wait for Chrome to finish writing. A .crdownload file means still in flight.
for _ in $(seq 1 60); do
  pending=$(ls "$DLDIR"/${PREFIX}-*.crdownload 2>/dev/null | wc -l)
  count=$(ls "$DLDIR"/${PREFIX}-*.* 2>/dev/null | grep -v '\.crdownload$' | wc -l)
  if [ "$pending" -eq 0 ] && [ "$count" -gt 0 ]; then
    if [ "$EXPECT" -eq 0 ] || [ "$count" -ge "$EXPECT" ]; then break; fi
  fi
  sleep 1
done

shopt -s nullglob
files=("$DLDIR"/${PREFIX}-*.*)
found=()
for f in "${files[@]}"; do
  case "$f" in *.crdownload) continue;; esac
  found+=("$f")
done

if [ ${#found[@]} -eq 0 ]; then
  echo "ERROR: no files matching ${PREFIX}-*.* in $DLDIR" >&2
  exit 1
fi

mkdir -p "$DEST"
for f in "${found[@]}"; do
  mv -f "$f" "$DEST/"
  echo "$DEST/$(basename "$f")  $(stat -c%s "$DEST/$(basename "$f")") bytes"
done
echo "collected ${#found[@]} file(s) into $DEST/ (from $DLDIR)"
