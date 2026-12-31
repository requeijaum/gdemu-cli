#!/usr/bin/env python3
"""Split a .mds/.mdf pair into Redump-style per-track .bin + .cue.

Uses `mds info` (pacnpal/mds, https://github.com/pacnpal/mds) for the track geometry;
`mds convert` refuses multi-session images, hence this splitter.

  mds2cue.py image.mds <outdir> "<Base Name>"

The resulting cue is Redump-shaped (REM SESSION nn, TRACK nn AUDIO / MODE2/2352,
INDEX 01 00:00:00) so it can go through `redump2cdi --cue x.cue --cdi x.cdi`
(MIL-CD) or `gdemu_card.py convert` (GD-ROM, needs a HIGH-DENSITY AREA session).

Set GDEMU_MDS to the mds binary if it is not in PATH / ~/work8/tools/mds/mds.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


def find_mds() -> Path:
    cand = os.environ.get("GDEMU_MDS")
    if cand:
        return Path(cand)
    w = shutil.which("mds")
    if w:
        return Path(w)
    return Path.home() / "work8/tools/mds/mds"


def main(mds_path: Path, out_dir: Path, base: str) -> None:
    mds_bin = find_mds()
    if not mds_bin.exists():
        sys.exit(f"mds binary not found: {mds_bin} (set GDEMU_MDS)")
    info = subprocess.run([str(mds_bin), "info", str(mds_path)],
                          capture_output=True, text=True).stdout
    sessions = []          # list of (sess_no, [tracks])
    cur_s = None
    cur_t = None
    for line in info.splitlines():
        m = re.match(r"^\s*Session (\d+)\s*$", line)
        if m:
            cur_s = int(m.group(1))
            sessions.append((cur_s, []))
            cur_t = None
            continue
        m = re.match(r"^\s*Track (\d+)\s*$", line)
        if m and cur_s is not None:
            cur_t = {"no": int(m.group(1))}  # type: dict[str, object]
            sessions[-1][1].append(cur_t)
            continue
        if cur_t is None:
            continue
        for key, pat in (("mode", r"^\s*Mode:\s+(\S+)"),
                         ("first", r"^\s*First byte:\s+(\d+)"),
                         ("sectors", r"^\s*Sectors:\s+(\d+)"),
                         ("ssize", r"^\s*Sector size:\s+(\d+)")):
            m = re.match(pat, line)
            if m:
                cur_t[key] = m.group(1) if key == "mode" else int(m.group(1))
    tracks = [(s, t) for s, ts in sessions for t in ts]
    if not all(all(k in t for k in ("mode", "first", "sectors", "ssize")) for _, t in tracks):
        sys.exit("failed to parse mds info (missing fields)")
    mdf = mds_path.with_suffix(".mdf")
    out_dir.mkdir(parents=True, exist_ok=True)
    cue = []
    gno = 0
    prev_s = None
    with open(mdf, "rb") as f:
        for s, t in tracks:
            gno += 1
            if s != prev_s:
                cue.append(f"REM SESSION {s:02d}")
                prev_s = s
            n = t["sectors"]
            ss = t["ssize"]
            f.seek(t["first"])
            blob = f.read(n * ss)
            if len(blob) != n * ss:
                sys.exit(f"short read track {gno}: {len(blob)} != {n * ss}")
            name = f"{base} (Track {gno:02d}).bin"
            (out_dir / name).write_bytes(blob)
            mode = "AUDIO" if t["mode"].lower() == "audio" else f"{t['mode'].upper()}/{ss}"
            cue.append(f'FILE "{name}" BINARY')
            cue.append(f"  TRACK {gno:02d} {mode}")
            cue.append("    INDEX 01 00:00:00")
    (out_dir / f"{base}.cue").write_text("\r\n".join(cue) + "\r\n")
    print(f"tracks={gno} sessions={len(sessions)} -> {out_dir}/{base}.cue")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3])
