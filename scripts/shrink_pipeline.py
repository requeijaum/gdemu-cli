#!/usr/bin/env python3
"""Shrink every shrinkable folder on a GDEMU card, boot-testing each result in Flycast.

Per folder: shrink (pure-Python GdiShrinker port) -> boot-test the shrunk image in
Flycast -> only then replace the tracks on the card.  Resumable: folders already
shrunk (shrunk.txt / 2048-byte data tracks) are skipped.

Usage: shrink_pipeline.py [card] [--seconds N] [--only 02,05] [--jobs N]
"""
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

CLI = Path(__file__).resolve().parent.parent / "gdemu_card.py"


def one(card, r, seconds):
    t0 = time.time()
    cmd = [sys.executable, str(CLI), "shrink"] + ([card] if card else []) + [
        "--apply", "--verify", "--verify-seconds", str(seconds), "--only", r["folder"]]
    p = subprocess.run(cmd, capture_output=True, text=True)
    tail = (p.stdout + p.stderr).strip().splitlines()[-4:]
    return r, p.returncode, tail, time.time() - t0


def main():
    argv = sys.argv[1:]
    card = None
    seconds = 45
    only = None
    jobs = 1
    i = 0
    while i < len(argv):
        if argv[i] == "--seconds":
            seconds = int(argv[i + 1]); i += 2
        elif argv[i] == "--only":
            only = {x.strip() for x in argv[i + 1].split(",")}; i += 2
        elif argv[i] == "--jobs":
            jobs = int(argv[i + 1]); i += 2
        else:
            card = argv[i]; i += 1

    inspect = [sys.executable, str(CLI), "inspect"] + ([card] if card else []) + ["--json"]
    rows = json.loads(subprocess.run(inspect, capture_output=True, text=True).stdout)
    todo = [r for r in rows if r["folder"] != "01" and not r["shrunk"] and not r["blacklisted"]]
    if only:
        todo = [r for r in todo if r["folder"] in only]

    print(f"{len(todo)} folders to shrink, jobs={jobs}", flush=True)
    if jobs <= 1:
        for n, r in enumerate(todo, 1):
            print(f"[{n}/{len(todo)}] {r['folder']} {r['name']} ({r['size']/1e9:.2f}G)", flush=True)
            r, rc, tail, dt = one(card, r, seconds)
            for line in tail:
                print("   " + line, flush=True)
            print(f"   done in {dt:.0f}s rc={rc}", flush=True)
        return

    with ThreadPoolExecutor(max_workers=jobs) as ex:
        futs = {ex.submit(one, card, r, seconds): r for r in todo}
        for n, fut in enumerate(as_completed(futs), 1):
            r, rc, tail, dt = fut.result()
            print(f"[{n}/{len(todo)}] {r['folder']} {r['name']} ({r['size']/1e9:.2f}G)", flush=True)
            for line in tail:
                print("   " + line, flush=True)
            print(f"   done in {dt:.0f}s rc={rc}", flush=True)


if __name__ == "__main__":
    main()
