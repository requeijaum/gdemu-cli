#!/usr/bin/env python3
"""Shrink every shrinkable folder on a GDEMU card, boot-testing each result in Flycast.

Per folder: shrink (pure-Python GdiShrinker port) -> boot-test the shrunk image in
Flycast -> only then replace the tracks on the card.  Resumable: folders already
shrunk (shrunk.txt / 2048-byte data tracks) are skipped.

Usage: shrink_pipeline.py [card] [--seconds N] [--only 02,05]
"""
import json
import subprocess
import sys
import time
from pathlib import Path

CLI = Path(__file__).resolve().parent.parent / "gdemu_card.py"


def main():
    argv = sys.argv[1:]
    card = None
    seconds = 45
    only = None
    i = 0
    while i < len(argv):
        if argv[i] == "--seconds":
            seconds = int(argv[i + 1]); i += 2
        elif argv[i] == "--only":
            only = {x.strip() for x in argv[i + 1].split(",")}; i += 2
        else:
            card = argv[i]; i += 1

    inspect = [sys.executable, str(CLI), "inspect"] + ([card] if card else []) + ["--json"]
    rows = json.loads(subprocess.run(inspect, capture_output=True, text=True).stdout)
    todo = [r for r in rows if r["folder"] != "01" and not r["shrunk"] and not r["blacklisted"]]
    if only:
        todo = [r for r in todo if r["folder"] in only]

    print(f"{len(todo)} folders to shrink", flush=True)
    for n, r in enumerate(todo, 1):
        t0 = time.time()
        print(f"[{n}/{len(todo)}] {r['folder']} {r['name']} ({r['size']/1e9:.2f}G)", flush=True)
        cmd = [sys.executable, str(CLI), "shrink"] + ([card] if card else []) + [
            "--apply", "--verify", "--verify-seconds", str(seconds), "--only", r["folder"]]
        p = subprocess.run(cmd, capture_output=True, text=True)
        tail = (p.stdout + p.stderr).strip().splitlines()[-4:]
        for line in tail:
            print("   " + line, flush=True)
        print(f"   done in {time.time()-t0:.0f}s rc={p.returncode}", flush=True)


if __name__ == "__main__":
    main()
