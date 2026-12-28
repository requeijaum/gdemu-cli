#!/usr/bin/env bash
# Boot-test a Dreamcast GDI in the local standalone Flycast (SSD500) headless.
# Usage: flycast_boot_test.sh <gdi> <out.png> [seconds]
set -u
GDI="$1"; OUT="$2"; SECS="${3:-30}"
FLY="${FLYCAST:-/media/rafaelfrequiao/SSD500/vf_data/flycast/build/flycast}"
CFG="${FLYCAST_CONFIG_DIR:-/media/rafaelfrequiao/SSD500/sa1-demo/home/config}"
LOG="${OUT%.png}.log"
D=$((100+RANDOM%100))
nice -n 10 xvfb-run -n $D -s "-screen 0 640x480x24" bash -c "
  XDG_CONFIG_HOME=$CFG $FLY -config audio:backend=null '$GDI' > '$LOG' 2>&1 &
  FP=\$!
  sleep $SECS
  import -window root '$OUT' 2>/dev/null || true
  kill -TERM \$FP 2>/dev/null || true
  wait \$FP 2>/dev/null || true"
ls -la "$OUT" "$LOG" 2>/dev/null
