#!/usr/bin/env python3
"""Measure the real shrunken size of Redump candidate games before copying them.

For every row of a candidates CSV (columns: titulo, status, redump_7z; only rows
whose status is "candidato", and each ';'-separated name in redump_7z) it pulls
the .7z from the ryzen share, extracts it, converts CUE/BIN -> GDI with
`gdemu_card.py convert --shrink`, records the shrunk size and deletes the temp
files.  Names containing "[CDI]" are recorded as-is (CDI does not shrink).

Usage:
  measure_candidates.py CANDIDATES.csv --ryzen-src HOST:DIR --out sizes.tsv \
      [--tmp DIR] [--only "Title,Title"] [--redo]

Writes/appends TSV: title, z7, gb, shrunk, note.  Resumable: z7 names already
present in the TSV are skipped.
"""
import argparse
import csv
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

CLI = Path(__file__).resolve().parent.parent / "gdemu_card.py"
WORK = Path(os.environ.get("GDEMU_WORK", "")) if os.environ.get("GDEMU_WORK") else None


def dsize(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def run(cmd, timeout, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)


def one(title, zname, idx, src, tmp):
    rec = {"title": title, "z7": zname, "gb": "", "shrunk": "", "note": ""}
    zpath = tmp / f"{idx:02d}.7z"
    ext = tmp / f"{idx:02d}"
    out = tmp / f"{idx:02d}_gdi"
    for d in (ext, out):
        shutil.rmtree(d, ignore_errors=True)
    try:
        r = run(["rsync", "-a", f"{src}/{zname}.7z", str(zpath)], timeout=1800)
        if r.returncode != 0:
            rec["note"] = "rsync fail"
            return rec
        ext.mkdir(parents=True)
        r = run(["7z", "x", "-bso0", "-bsp0", "-y", f"-o{ext}", str(zpath)], timeout=900)
        if r.returncode != 0:
            rec["note"] = "7z fail"
            return rec
        zpath.unlink(missing_ok=True)
        if "[CDI]" in zname:
            cdis = list(ext.rglob("*.cdi"))
            if cdis:
                rec["gb"] = rec["shrunk"] = round(sum(c.stat().st_size for c in cdis) / 1e9, 3)
                rec["note"] = "cdi (no shrink)"
            else:
                rec["note"] = "no cdi inside"
            return rec
        cue = next(iter(sorted(ext.rglob("*.cue"))), None)
        if cue is None:
            rec["note"] = "no cue"
            return rec
        r = run([sys.executable, str(CLI), "convert", str(cue.parent),
                 "--out", str(out), "--force", "--shrink"], timeout=3600)
        if r.returncode != 0:
            rec["note"] = ("convert/shrink fail: " + (r.stdout + r.stderr)[-160:]).replace("\n", " ")
            return rec
        rec["gb"] = round(dsize(out) / 1e9, 3)
        rec["shrunk"] = rec["gb"]
    except Exception as e:  # noqa: BLE001
        rec["note"] = f"exc: {e}"
    finally:
        shutil.rmtree(ext, ignore_errors=True)
        shutil.rmtree(out, ignore_errors=True)
        zpath.unlink(missing_ok=True)
    return rec


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("csv")
    ap.add_argument("--ryzen-src", required=True, help="HOST:/path/dir holding the Redump .7z files")
    ap.add_argument("--out", required=True, help="TSV to write/append")
    ap.add_argument("--tmp", help="temp folder (default: $GDEMU_WORK/cand_measure or ./cand_measure)")
    ap.add_argument("--only", help="comma-separated titles to measure (default: all)")
    ap.add_argument("--redo", action="store_true", help="ignore the TSV and measure everything again")
    a = ap.parse_args()

    tmp = Path(a.tmp) if a.tmp else (WORK or Path.cwd()) / "cand_measure"
    out = Path(a.out)
    only = {x.strip() for x in a.only.split(",")} if a.only else None

    jobs = []
    for r in csv.DictReader(open(a.csv, encoding="utf-8")):
        if r.get("status") != "candidato":
            continue
        if only and r["titulo"] not in only:
            continue
        for f in (r.get("redump_7z") or "").split(";"):
            if f.strip():
                jobs.append((r["titulo"], f.strip()))

    done = set()
    if out.exists() and not a.redo:
        done = {line.split("\t")[1] for line in out.read_text().splitlines()[1:] if "\t" in line}
    todo = [(t, z) for t, z in jobs if z not in done]
    print(f"{len(jobs)} images, {len(todo)} to measure", flush=True)
    tmp.mkdir(parents=True, exist_ok=True)
    with open(out, "a" if out.exists() and not a.redo else "w") as fh:
        if not out.exists() or a.redo:
            fh.write("title\tz7\tgb\tshrunk\tnote\n")
        for i, (t, z) in enumerate(jobs, 1):
            if z in done:
                continue
            t0 = time.time()
            rec = one(t, z, i, a.ryzen_src, tmp)
            fh.write(f"{rec['title']}\t{rec['z7']}\t{rec['gb']}\t{rec['shrunk']}\t{rec['note']}\n")
            fh.flush()
            print(f"[{i}/{len(jobs)}] {z[:52]} gdi={rec['gb']} shrunk={rec['shrunk']} "
                  f"{rec['note']} ({time.time()-t0:.0f}s)", flush=True)
    total = 0.0
    for line in out.read_text().splitlines()[1:]:
        try:
            total += float(line.split("\t")[3])
        except (ValueError, IndexError):
            pass
    print(f"TOTAL shrunk: {total:.2f} GB", flush=True)


if __name__ == "__main__":
    main()
