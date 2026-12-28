#!/usr/bin/env bash
# Backup every numbered folder of the GDEMU SD card to 7z on SSD500.
# Parallel (N jobs) because the USB2 card reader is the bottleneck, not the CPU.
# Usage: backup_7z.sh [SRC_CARD] [DST_DIR] [LEVEL] [JOBS]
set -u
SRC="${1:-/media/rafaelfrequiao/C48A-DA87}"
DST="${2:-/media/rafaelfrequiao/SSD500/gdemu_card_update-2027/backup_7z}"
LVL="${3:-1}"
JOBS="${4:-4}"
mkdir -p "$DST"
LOG="$DST/backup.log"
touch "$LOG"

one() {
  local d="$1" n name out
  n=$(basename "$d")
  if [ -f "$d/name.txt" ]; then
    name=$(tr -d '\r' < "$d/name.txt" | tr -c 'A-Za-z0-9._-' '_' | cut -c1-40)
  else
    name=""
  fi
  out="$DST/${n}_${name}.7z"
  if [ -s "$out" ]; then echo "SKIP $n" >> "$LOG"; return; fi
  echo "START $n $(date +%T)" >> "$LOG"
  7z a -t7z -mx="$LVL" -mmt=on -bso0 -bsp0 "$out" "$d" >> "$LOG" 2>&1
  echo "DONE $n rc=$? size=$(du -h "$out" 2>/dev/null | cut -f1) $(date +%T)" >> "$LOG"
}
export -f one
export DST LVL LOG

ls -d "$SRC"/[0-9][0-9] | xargs -P "$JOBS" -I{} bash -c 'one "$@"' _ {}
echo "ALL DONE $(date +%T)" >> "$LOG"
