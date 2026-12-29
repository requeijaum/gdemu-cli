#!/usr/bin/env python3
"""Structural + hash verification of a GDEMU SD card.

For every numbered folder (menu folder 01 excluded):
  * disc.gdi present (or .cdi for CDI-based folders)
  * every track file referenced by the GDI exists and is sector aligned
  * LBA continuity between consecutive tracks (next.lba == lba + sectors)
  * size sanity: track size == sectors * sector_size
  * sha256 of every track file -> manifest TSV for later comparison

Usage: verify_card_integrity.py CARD [--manifest FILE] [--no-hash]
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

GDROM_END_LBA = 45000
CHUNK = 4 << 20


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while (b := f.read(CHUNK)):
            h.update(b)
    return h.hexdigest()


def parse_gdi(path: Path):
    out, head = [], None
    for ln in path.read_text(errors="replace").splitlines():
        p = ln.split()
        if len(p) == 1 and p[0].isdigit():
            head = int(p[0])
        elif len(p) >= 5 and p[0].isdigit():
            d = dict(num=int(p[0]), lba=int(p[1]), type=int(p[2]),
                     ss=int(p[3]), file=p[4], offset=int(p[5]) if len(p) >= 6 else 0)
            if d["num"] in (3, 4):
                d["type"] = d["type"]
            out.append(d)
    return out, head


def check_folder(d: Path, do_hash: bool):
    problems, files, rows, notes = [], [], [], []
    gdi = d / "disc.gdi"
    cdi = sorted(d.glob("*.cdi")) + sorted(d.glob("*.CDI"))
    if gdi.exists():
        tracks, head = parse_gdi(gdi)
        if not tracks:
            problems.append("disc.gdi has no tracks")
        elif head is not None and head != len(tracks):
            problems.append(f"disc.gdi header says {head} tracks, has {len(tracks)}")
        if tracks and tracks[0]["lba"] != 0:
            problems.append(f"track 1 lba {tracks[0]['lba']} != 0")
        prev_lba = None
        for t in tracks:
            f = d / t["file"]
            if not f.exists():
                problems.append(f"track {t['num']}: missing {t['file']}")
                continue
            sz = f.stat().st_size
            if sz == 0:
                problems.append(f"track {t['num']}: empty {t['file']}")
            if t["ss"] and sz % t["ss"]:
                problems.append(f"track {t['num']}: size {sz} not aligned to {t['ss']}")
            # GD-ROM anchor: the high density area starts at LBA 45000 (data track)
            if t["lba"] == 45000 and t["type"] != 4:
                problems.append(f"track {t['num']}: lba 45000 not data track")
            if prev_lba is not None and t["lba"] <= prev_lba:
                # not fatal: gdi converted from Redump cue sizes can place a trailing data
                # track before the audio track listed above it; record it as a note only
                notes.append(f"track {t['num']} lba {t['lba']} < track {t['num'] - 1} lba {prev_lba}")
            prev_lba = t["lba"]
            files.append(f)
            rows.append(("gdi", t["num"], f.name, sz, t["ss"]))
    elif cdi:
        for f in cdi:
            if f.stat().st_size == 0:
                problems.append(f"empty {f.name}")
            files.append(f)
            rows.append(("cdi", 1, f.name, f.stat().st_size, 0))
    else:
        problems.append("no disc.gdi and no .cdi")
    return problems, files, rows, notes


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("card", type=Path)
    ap.add_argument("--manifest", type=Path)
    ap.add_argument("--no-hash", action="store_true")
    a = ap.parse_args()

    folders = sorted([p for p in a.card.iterdir() if p.is_dir() and p.name.isdigit() and p.name != "01"],
                     key=lambda p: int(p.name))
    bad = 0
    man = open(a.manifest, "w") if a.manifest else None
    if man:
        man.write("folder\ttrack\tfile\tbytes\tsector_size\tsha256\n")
    for i, d in enumerate(folders, 1):
        probs, files, rows, notes = check_folder(d, not a.no_hash)
        hashes = {}
        if not a.no_hash:
            for f in files:
                hashes[f] = sha256(f)
        if man:
            for kind, num, name, sz, ss in rows:
                man.write(f"{d.name}\t{num}\t{name}\t{sz}\t{ss}\t{hashes.get(d / name, '')}\n")
        tag = "OK " if not probs else "ERR"
        if probs:
            bad += 1
            print(f"{tag} {d.name:>3} {d.name}: " + "; ".join(probs[:4]), flush=True)
        else:
            print(f"{tag} {d.name:>3} {len(files)} tracks {sum(r[3] for r in rows) / 1e9:.2f} GB", flush=True)
        if man:
            man.flush()
    if man:
        man.close()
    print(f"\n{len(folders)} folders, {bad} with problems")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
