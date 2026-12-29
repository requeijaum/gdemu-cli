#!/usr/bin/env python3
"""Fetch Redump candidate games from a remote share and add them to a GDEMU card.

Reads a candidates CSV (columns: titulo, status, redump_7z; status == "candidato").
For each title's ';'-separated .7z: rsync the archive, extract, convert CUE/BIN ->
GDI with shrink + Flycast boot-test (`convert --shrink --verify`).  Converted GDI
folders are collected in batches and passed to a single `gdemu_card.py add`, so
the slow card save (2+ minutes of vfat directory work on a USB2 reader) happens
once per batch.  "[CDI]" entries are extracted and added as-is.  Conversions run
in parallel (--jobs, default 3); add/save is one batch at a time.  Stops when the
card's free space drops below --min-free-gb.

Usage:
  fetch_candidates.py CARD CANDIDATES.csv --ryzen-src HOST:DIR [--skip-titles "A,B"]
      [--batch 6] [--jobs 3] [--state FILE] [--tmp DIR] [--min-free-gb 0.8]
      [--verify-seconds 45] [--no-verify] [--dry-run]

Resumable: titles already recorded as ok in the state TSV are skipped.
"""
import argparse
import csv
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CLI = Path(__file__).resolve().parent.parent / "gdemu_card.py"
WORK = Path(os.environ.get("GDEMU_WORK", "")) if os.environ.get("GDEMU_WORK") else Path.cwd()


def run(cmd, timeout, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)


def prepare(i, title, names, src, tmp, verify, verify_seconds):
    """Fetch + convert one title's images. Returns (targets, notes); targets None on failure."""
    targets, notes = [], []
    for k, zname in enumerate(names):
        zpath = tmp / f"{i:03d}_a{k}.7z"
        ext = tmp / f"{i:03d}_x{k}"
        out = tmp / f"{i:03d}_g{k}"
        for d in (ext, out):
            shutil.rmtree(d, ignore_errors=True)
        zpath.unlink(missing_ok=True)
        try:
            r = run(["rsync", "-a", f"{src}/{zname}.7z", str(zpath)], timeout=1800)
            if r.returncode != 0:
                notes.append("rsync fail"); return None, notes
            ext.mkdir(parents=True)
            r = run(["7z", "x", "-bso0", "-bsp0", "-y", f"-o{ext}", str(zpath)], timeout=900)
            if r.returncode != 0:
                notes.append("7z fail"); return None, notes
            zpath.unlink(missing_ok=True)
            if "[CDI]" in zname:
                cdis = list(ext.rglob("*.cdi"))
                if not cdis:
                    notes.append("no cdi"); return None, notes
                cdi_dir = tmp / f"{i:03d}_c{k}"
                shutil.rmtree(cdi_dir, ignore_errors=True)
                cdi_dir.mkdir(parents=True)
                dst = cdi_dir / cdis[0].name
                shutil.copy(cdis[0], dst)
                # GdmCli --add needs the .cdi file path itself (a folder holding
                # only a .cdi is rejected: "Could not find file .../dir")
                targets.append(str(dst))
            else:
                cue = next(iter(sorted(ext.rglob("*.cue"))), None)
                if cue is None:
                    notes.append("no cue"); return None, notes
                cmd = [sys.executable, str(CLI), "convert", str(cue.parent),
                       "--out", str(out), "--force", "--shrink"]
                if verify:
                    cmd += ["--verify", "--verify-seconds", str(verify_seconds)]
                r = run(cmd, timeout=3600)
                if r.returncode != 0:
                    notes.append("convert/boot fail: " + (r.stdout + r.stderr)[-160:].replace("\n", " "))
                    return None, notes
                targets.append(str(out))
        except Exception as e:  # noqa: BLE001
            notes.append(f"exc: {e}")
            return None, notes
        finally:
            shutil.rmtree(ext, ignore_errors=True)
            zpath.unlink(missing_ok=True)
    return targets, notes


def norm_title(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


# Card header names that differ from the catalogue title (GDMENUCardManager uses the
# disc header name). Used to reconcile a failed add against what actually landed.
ALIASES = {
    "midwaysgreatestarcadehitsvolume1": "greatestarcadehits1",
    "midwaysgreatestarcadehitsvolume2": "greatestarcadehits2",
}


def title_on_card(title, on_card):
    n = norm_title(title)
    return n in on_card or ALIASES.get(n, "") in on_card


def card_names(card):
    """Normalized game names currently on the card (from each numbered folder's name.txt)."""
    out = set()
    for d in Path(card).iterdir():
        if not d.is_dir() or not d.name.isdigit():
            continue
        nf = d / "name.txt"
        try:
            if nf.exists():
                out.add(norm_title(nf.read_text(errors="ignore")))
        except OSError:
            pass
    return out


def flush(card, pending, state_fh):
    """Add the whole batch in one GdmCli call (one copy pass, one card save)."""
    if not pending:
        return
    paths = [p for _, _, ts, _ in pending for p in ts]
    t0 = time.time()
    r = run([sys.executable, str(CLI), "add", str(card)] + paths, timeout=7200)
    ok = r.returncode == 0
    # keep the full output: the last 200 chars were not enough to root-cause a crash
    try:
        with open(WORK / "add_full.log", "a") as lf:
            lf.write(f"===== {time.strftime('%F %T')} rc={r.returncode} paths={len(paths)}\n")
            lf.write((r.stdout or "") + "\n--- stderr ---\n" + (r.stderr or "") + "\n")
    except OSError:
        pass
    note = "" if ok else ("add fail: " + ((r.stdout or "") + (r.stderr or ""))[-600:].replace("\n", " "))
    # a crashed add may still have installed some of the batch: trust the card, not the exit code
    on_card = card_names(card) if not ok else None
    for title, names, ts, prep_notes in pending:
        good = ok or (on_card is not None and title_on_card(title, on_card))
        state_fh.write(f"{title}\t{';'.join(names)}\t{'ok' if good else 'fail'}\t"
                       f"{' | '.join([n for n in [prep_notes, note] if n])}\n")
        state_fh.flush()
        print(f"{'OK  ' if good else 'FAIL'} {title[:52]} ({len(names)} img) {note}", flush=True)
        for t in ts:
            p = Path(t)
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
                try:
                    p.parent.rmdir()
                except OSError:
                    pass
    print(f"  batch of {len(pending)} saved in {time.time()-t0:.0f}s", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("card")
    ap.add_argument("csv")
    ap.add_argument("--ryzen-src", required=True, help="HOST:/path/dir holding the Redump .7z files")
    ap.add_argument("--skip-titles", default="", help="comma-separated titles to leave out")
    ap.add_argument("--batch", type=int, default=6, help="titles per add/save (default 6)")
    ap.add_argument("--jobs", type=int, default=3, help="parallel conversions (default 3)")
    ap.add_argument("--state", help="state TSV (default: $GDEMU_WORK/candidates_added.tsv)")
    ap.add_argument("--tmp", help="temp folder (default: $GDEMU_WORK/cand_fetch)")
    ap.add_argument("--min-free-gb", type=float, default=0.8)
    ap.add_argument("--verify-seconds", type=int, default=45)
    ap.add_argument("--no-verify", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    card = Path(a.card)
    tmp = Path(a.tmp) if a.tmp else WORK / "cand_fetch"
    state = Path(a.state) if a.state else WORK / "candidates_added.tsv"
    skip = {x.strip() for x in a.skip_titles.split(",") if x.strip()}

    groups = []
    for r in csv.DictReader(open(a.csv, encoding="utf-8")):
        if r.get("status") != "candidato":
            continue
        if r["titulo"] in skip:
            continue
        names = [f.strip() for f in (r.get("redump_7z") or "").split(";") if f.strip()]
        if names:
            groups.append((r["titulo"], names))

    done = set()
    if state.exists():
        for line in state.read_text().splitlines()[1:]:
            p = line.split("\t")
            if len(p) >= 3 and p[2] == "ok":
                done.add(p[0])
    todo = [(t, n) for t, n in groups if t not in done]
    print(f"{len(groups)} titles, {len(todo)} to add ({len(done)} already ok)", flush=True)
    if a.dry_run:
        for t, n in todo:
            print("  would add:", t, "<-", "; ".join(n))
        return

    tmp.mkdir(parents=True, exist_ok=True)
    pending, inflight, idx, stop = [], [], 0, False
    with open(state, "a" if state.exists() else "w") as fh, \
            ThreadPoolExecutor(max_workers=max(1, a.jobs)) as ex:
        if not state.exists():
            fh.write("title\tz7\tstatus\tnote\n")
        while True:
            while (not stop and idx < len(todo) and len(inflight) < a.jobs + a.batch):
                t, n = todo[idx]
                idx += 1
                inflight.append((ex.submit(prepare, idx, t, n, a.ryzen_src, tmp,
                                           not a.no_verify, a.verify_seconds),
                                 idx, t, n, time.time()))
            if inflight:
                fut, i, title, names, t0 = inflight.pop(0)
                targets, notes = fut.result()
                if targets is None:
                    fh.write(f"{title}\t{';'.join(names)}\tfail\t{' | '.join(notes)}\n")
                    fh.flush()
                    print(f"[{i}/{len(todo)}] FAIL {title[:48]} {' | '.join(notes)}", flush=True)
                else:
                    print(f"[{i}/{len(todo)}] prepared {title[:48]} ({time.time()-t0:.0f}s)", flush=True)
                    pending.append((title, names, targets, ""))
            if len(pending) >= a.batch or (not inflight and pending and idx >= len(todo)):
                free = shutil.disk_usage(card).free / 1e9
                if free < a.min_free_gb:
                    print(f"STOP: {free:.2f} GB free on card (< {a.min_free_gb})", flush=True)
                    stop = True
                else:
                    flush(card, pending, fh)
                    pending = []
            if stop or (not inflight and idx >= len(todo) and not pending):
                break
    print("ALL DONE, free GB:", round(shutil.disk_usage(card).free / 1e9, 2), flush=True)


if __name__ == "__main__":
    main()
