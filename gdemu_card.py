#!/usr/bin/env python3
"""gdemu_card.py - CLI for GDEMU SD cards (openMenu Virtual Folder Bundle).

Subcommands
  inspect   <card>              list folders, sidecars, sizes, shrink eligibility
  verify    <card>              cross-check sidecars vs DISCLIST.TXT, duplicates, missing tracks
  covers    <card>              audit BOX.DAT / ICON.DAT artwork inside the menu image
  shrink    <card> [--apply]    shrink GDIs (pure Python GdiShrinker port, blacklist-aware)
  update    <card> [flags...]   rebuild the menu image + metadata (calls the C# GdmCli)
  add       <card> <path>...    add games (folders, .gdi, .cdi, Redump .cue/.bin, .zip/.rar/.7z)
  convert   <cue|dir> [--out D] Redump GD-ROM CUE/BIN -> GDI folder (no card needed; --shrink --verify)
  remove    <card> <n,n,...>    remove items by SD number
  rename    <card> <ip|folder|file|tosec> [paths...]   (tosec: strip TOSEC tags from newly added items)
  sort      <card>              sort the list
  identity  <card> <n> --serial S --title T   rewrite IP.BIN product/title + DISCDB entry
  patch     <card> [--vga] [--vga-existing] [--region] [--region-existing]
  migrate-discdb <card>         create DISCDB.JSON on the card (one-time)
  themes    <card> [--style ..] list available themes for the menu style
  folder-art <card> list|set <path> <png>|delete <path>
  art       <card> --export <dir> | --import <dir> [--overwrite]
  menu      <card> [--style ..] [--theme ..] [--bgm file] [--no-bgm] [--serial-warning]
  boot-test <disc.gdi>          boot a disc image headless in Flycast and screenshot it
  psdb      <serial>            look a serial up in the bundle's PlayStation gamedb.json
  backup    <card> <dst>        7z each folder to <dst>
  identify  <card|folder|.gdi|.cue>  hash tracks and match against TOSEC + Redump blobs

Card layout (openMenu Virtual Folder Bundle):
  01/            openMenu image (disc.gdi + tracks)
  02..NN/        games, each with disc.gdi + tracks + sidecars:
                 name.txt serial.txt disc.txt type.txt region.txt vga.txt
                 version.txt date.txt folder.txt
  DISCLIST.TXT   generated index
  GDEMU.ini      GDEMU config

Environment
  GDEMU_APP_DIR   folder with GDMENUCardManager.Core.dll + GdmCli.dll
  GDEMU_DOTNET    dotnet executable (default: dotnet)
  GDEMU_WORK      scratch folder for shrink/update temp files
  GDEMU_REDUMP_BLOB  Redump hash index for identify (default: $GDEMU_WORK/dats/redump_dc.bin)
  FLYCAST         Flycast binary for boot-test
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gdishrink  # noqa: E402

APP_DIR = Path(os.environ.get("GDEMU_APP_DIR",
                              "/media/rafaelfrequiao/SSD500/gdemu_card_update-2027/app/GDMENUCardManager.v1.7.4-ateam-linux-x64"))
DOTNET = os.environ.get("GDEMU_DOTNET", "dotnet")
WORK = Path(os.environ.get("GDEMU_WORK", tempfile.gettempdir())) / "gdemu-cli"
FLYCAST = os.environ.get("FLYCAST", "/media/rafaelfrequiao/SSD500/vf_data/flycast/build/flycast")
SIDECARS = ("name.txt", "serial.txt", "disc.txt", "type.txt", "region.txt",
            "vga.txt", "version.txt", "date.txt", "folder.txt", "shrunk.txt",
            "folder_alt1.txt", "folder_alt2.txt", "folder_alt3.txt",
            "folder_alt4.txt", "folder_alt5.txt")


# ---------------------------------------------------------------- helpers
def find_card(arg: str | None) -> Path:
    if arg:
        p = Path(arg)
        if not p.is_dir():
            sys.exit(f"card path not found: {p}")
        return p
    for base in (Path("/media"), Path("/run/media")):
        if not base.is_dir():
            continue
        for ini in base.glob("*/*/GDEMU.ini"):
            return ini.parent
    sys.exit("no mounted card with GDEMU.ini found; pass the path explicitly")


def read_text(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def norm_serial(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def load_blacklist() -> set[str]:
    f = APP_DIR / "gdishrink_blacklist.txt"
    out = set()
    if f.exists():
        for line in f.read_text(errors="replace").splitlines():
            parts = line.split(";")
            if len(parts) >= 2 and parts[1].strip():
                out.add(norm_serial(parts[1]))
    return out


def is_blacklisted(serial: str, blacklist: set[str]) -> bool:
    """Exact match, or the blacklist entry carries a version suffix (T40509D50 vs T40509D)."""
    s = norm_serial(serial)
    if not s:
        return False
    return any(b == s or b.startswith(s) for b in blacklist)


def gdi_serial(gdi: Path) -> str:
    """Product number from the GD-ROM IP.BIN (first sector at LBA 45000)."""
    try:
        tracks = gdishrink.parse_gdi(gdi)
    except Exception:
        return ""
    for t in tracks:
        head = {2048: 0, 2336: 8, 2352: 16}.get(t.sector_size)
        if t.lba != gdishrink.TOC_LBA or head is None:
            continue
        try:
            with open(gdi.parent / t.filename, "rb") as f:
                blob = f.read(head + 0x50)
        except OSError:
            return ""
        ip = blob[head:head + 0x50]
        if ip[:15] != b"SEGA SEGAKATANA":
            return ""
        return ip[0x40:0x50].decode("ascii", "replace").split()[0] \
            if ip[0x40:0x50].split() else ""
    return ""


def folders(card: Path) -> list[Path]:
    return sorted(p for p in card.iterdir() if p.is_dir() and re.fullmatch(r"\d\d", p.name))


def folder_size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def gdi_path(folder: Path) -> Path | None:
    for f in folder.iterdir():
        if f.suffix.lower() == ".gdi":
            return f
    return None


def is_shrunk(folder: Path, blacklist: set[str] | None = None) -> bool:
    """A shrunk GDI: marked by our own shrink (shrunk.txt) or a trimmed 2048-byte data track.

    Native 2048-side GDIs (titles on the gdishrink blacklist, e.g. Atomiswave
    conversions) are NOT shrunk - the sector size alone cannot tell them apart."""
    if (folder / "shrunk.txt").exists():
        return True
    g = gdi_path(folder)
    if not g:
        return False
    if blacklist is None:
        blacklist = load_blacklist()
    if is_blacklisted(read_text(folder / "serial.txt"), blacklist):
        return False
    for line in g.read_text(errors="replace").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 5 and parts[2] == "4" and parts[3] == "2048":
            return True
    return False


def info(folder: Path, blacklist: set[str]) -> dict:
    return {"folder": folder.name, "name": read_text(folder / "name.txt"),
            "serial": read_text(folder / "serial.txt"),
            "disc": read_text(folder / "disc.txt") or "1/1",
            "type": read_text(folder / "type.txt") or "Game",
            "region": read_text(folder / "region.txt"),
            "size": folder_size(folder),
            "gdi": gdi_path(folder).name if gdi_path(folder) else None,
            "shrunk": is_shrunk(folder),
            "blacklisted": is_blacklisted(read_text(folder / "serial.txt"), blacklist)}


def run_gdmcli(card: Path, extra: list[str]) -> int:
    env = dict(os.environ, DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1",
               DOTNET_CLI_HOME=str(APP_DIR.parent.parent / "dotnet" / "home"))
    WORK.mkdir(parents=True, exist_ok=True)
    cmd = [DOTNET, "GdmCli.dll", str(card), "--temp", str(WORK / "tmp")] + extra
    print(" ".join(cmd), file=sys.stderr)
    return subprocess.run(cmd, cwd=APP_DIR, env=env).returncode


def run_gdmcli_standalone(extra: list[str]) -> int:
    """Run GdmCli without a card path (e.g. --convert-cue)."""
    env = dict(os.environ, DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1",
               DOTNET_CLI_HOME=str(APP_DIR.parent.parent / "dotnet" / "home"))
    cmd = [DOTNET, "GdmCli.dll"] + extra
    print(" ".join(cmd), file=sys.stderr)
    return subprocess.run(cmd, cwd=APP_DIR, env=env).returncode


def replace_image(src: Path, out: Path) -> None:
    """Copy the GDI + tracks from <out> over <src>, leaving every other file alone."""
    g = gdi_path(src)
    old_tracks = set()
    if g:
        try:
            old_tracks = {t.filename for t in gdishrink.parse_gdi(g)}
        except Exception:  # noqa: BLE001
            pass
    for f in list(src.iterdir()):
        if f.is_file() and (f.name in old_tracks or (g and f.name.lower() == g.name.lower())):
            f.unlink()
    for f in out.iterdir():
        if f.is_file():
            shutil.copy2(f, src / f.name)


# ---------------------------------------------------------------- commands
def cmd_inspect(args):
    card = find_card(args.card)
    bl = load_blacklist()
    rows = [info(f, bl) for f in folders(card)]
    total = sum(r["size"] for r in rows)
    if args.json:
        print(json.dumps(rows, indent=1, ensure_ascii=False))
        return
    print(f"{'#':>3} {'size':>8} {'sh':>2} {'bl':>2}  {'serial':<12} {'disc':<4} name")
    for r in rows:
        print(f"{r['folder']:>3} {r['size']/1e9:7.2f}G {'Y' if r['shrunk'] else '.':>2} "
              f"{'B' if r['blacklisted'] else '.':>2}  {r['serial']:<12} {r['disc']:<4} {r['name']}")
    print(f"\n{len(rows)} folders, {total/1e9:.1f} GB, "
          f"{sum(r['blacklisted'] for r in rows)} blacklisted, "
          f"{sum(r['shrunk'] for r in rows)} shrunk")


def cmd_verify(args):
    card = find_card(args.card)
    bl = load_blacklist()
    rows = [info(f, bl) for f in folders(card)]
    problems = []
    seen = {}
    for r in rows:
        if not r["gdi"]:
            cdis = sorted(p.name for p in (card / r["folder"]).glob("*.cdi"))
            if not cdis:
                problems.append(f"{r['folder']}: no .gdi")
            # CDI folders are single-file images: nothing to cross-check against a GDI
        else:
            try:
                tracks = gdishrink.parse_gdi(card / r["folder"] / r["gdi"])
            except Exception as e:  # noqa: BLE001
                tracks = []
                problems.append(f"{r['folder']}: unreadable disc.gdi ({e})")
            for i, t in enumerate(tracks):
                f = card / r["folder"] / t.filename
                if not f.exists():
                    problems.append(f"{r['folder']}: track {t.number} missing ({t.filename})")
                    continue
                got = f.stat().st_size
                if got % t.sector_size:
                    problems.append(f"{r['folder']}: track {t.number} size {got} is not a "
                                    f"multiple of {t.sector_size}")
                if i + 1 < len(tracks) and tracks[i + 1].lba > t.lba:
                    span = (tracks[i + 1].lba - t.lba) * t.sector_size
                    if got > span:
                        problems.append(f"{r['folder']}: note: track {t.number} is {got} bytes, "
                                        f"larger than its LBA span ({span}) - extra bytes are ignored by GDEMU")
        if r["blacklisted"] and r["shrunk"]:
            problems.append(f"{r['folder']}: blacklisted ({r['serial']}) but shrunk")
        if r["folder"] == "01":
            continue  # menu folder carries no sidecars
        if not r["name"]:
            problems.append(f"{r['folder']}: no name.txt")
        if not r["serial"]:
            problems.append(f"{r['folder']}: no serial.txt")
        # multi-disc games share a serial; the disc field (1/2, 2/2) tells them apart
        key = (r["serial"].upper(), r["disc"])
        if r["serial"]:
            seen.setdefault(key, []).append(r["folder"])
    for (serial, disc), v in seen.items():
        if len(v) > 1:
            problems.append(f"duplicate {serial} disc {disc}: folders {', '.join(v)}")
    disclist = card / "DISCLIST.TXT"
    if disclist.exists():
        txt = disclist.read_text(errors="replace")
        for r in rows:
            if r["name"] and r["name"] not in txt:
                problems.append(f"{r['folder']}: '{r['name']}' missing from DISCLIST.TXT")
    else:
        problems.append("DISCLIST.TXT missing")
    print(f"{len(rows)} folders checked")
    for p in problems:
        print("  ! " + p)
    if not problems:
        print("  OK")


def _dat_index(image: gdishrink.GdRomImage, lba: int) -> tuple[int, dict]:
    """Parse a BOX.DAT / ICON.DAT header at lba.  Returns (entry_size, {serial: file_number})."""
    head = image.read(lba * gdishrink.SECTOR, 16)
    if head[:4] != b"DAT\x01":
        raise ValueError(f"not a DAT file at LBA {lba}")
    entry_size, count, _ = struct.unpack("<III", head[4:16])
    index = image.read(lba * gdishrink.SECTOR + 16, count * 16)
    out = {}
    for i in range(count):
        rec = index[i * 16:(i + 1) * 16]
        name = rec[:10].split(b"\0")[0].decode("ascii", "replace").strip()
        num = struct.unpack("<I", rec[12:16])[0]
        if name:
            out[norm_serial(name)] = num
    return entry_size, out


def cmd_covers(args):
    card = find_card(args.card)
    bl = load_blacklist()
    rows = [info(f, bl) for f in folders(card) if f.name != "01"]
    menu = next((f for f in folders(card) if read_text(f / "serial.txt").upper() == "NEODC_1"),
                card / "01")
    g = gdi_path(menu)
    if not g:
        sys.exit(f"no menu .gdi in {menu}")
    tracks = gdishrink.parse_gdi(g)
    image = gdishrink.GdRomImage(tracks, menu)
    try:
        files, _ = gdishrink._read_files(image)
        by_name = {name.upper(): (lba, size) for lba, size, name in files}
        need = ("BOX.DAT", "ICON.DAT", "META.DAT")
        missing = [n for n in need if n not in by_name]
        if missing:
            sys.exit("menu image is missing " + ", ".join(missing))
        box_es, box = _dat_index(image, by_name["BOX.DAT"][0])
        icon_es, icon = _dat_index(image, by_name["ICON.DAT"][0])
        problems = []
        for r in rows:
            s = norm_serial(r["serial"])
            if not s:
                continue
            for label, table, es in (("BOX.DAT", box, box_es), ("ICON.DAT", icon, icon_es)):
                if s not in table:
                    problems.append(f"{r['folder']} {r['name']}: {s} missing from {label}")
                    continue
                off = by_name[label][0] * gdishrink.SECTOR + table[s] * es
                chunk = image.read(off, min(es, 4096))
                if not any(chunk):
                    problems.append(f"{r['folder']} {r['name']}: {label} entry is blank")
        print(f"{len(rows)} games, BOX.DAT {len(box)} entries, ICON.DAT {len(icon)} entries")
        for p in problems:
            print("  ! " + p)
        if not problems:
            print("  OK - every game has non-blank box and icon art")
    finally:
        image.close()


def cmd_shrink(args):
    card = find_card(args.card)
    bl = load_blacklist()
    rows = [info(f, bl) for f in folders(card)]
    todo = [r for r in rows if r["folder"] != "01" and not r["shrunk"]
            and r["gdi"] and not (r["blacklisted"] and not args.force)]
    if args.only:
        want = {x.strip() for x in args.only.split(",")}
        todo = [r for r in todo if r["folder"] in want]
    print(f"{len(todo)} folders to shrink ({sum(r['size'] for r in todo)/1e9:.1f} GB)")
    for r in todo:
        print(f"  {r['folder']} {r['name']} {r['size']/1e9:.2f}G"
              + ("  [blacklisted, skipped]" if r["blacklisted"] else ""))
    if not args.apply:
        print("\ndry-run; pass --apply to shrink")
        return
    WORK.mkdir(parents=True, exist_ok=True)
    for r in todo:
        src = card / r["folder"]
        out = WORK / f"shrink_{r['folder']}"
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)
        g = gdi_path(src)
        print(f"shrinking {r['folder']} {r['name']} ...", flush=True)
        ok, msg = gdishrink.shrink(g, out)
        if not ok:
            print("  FAILED:", msg[:200])
            continue
        print("  ", msg[:200])
        if args.verify:
            shot = WORK / "shots" / f"{r['folder']}.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            rc, misses = boot_test(out / g.name, shot, args.verify_seconds)
            print(f"   boot rc={rc} read_misses={misses} shot={shot}", flush=True)
            if rc != 0:
                print("   BOOT FAILED - keeping original")
                continue
        # replace only the old tracks + gdi, keep every sidecar (incl. shrunk.txt)
        replace_image(src, out)
        (src / "shrunk.txt").write_text("")
        shutil.rmtree(out)


def cmd_update(args):
    card = find_card(args.card)
    # --menu may arrive both as the option and inside the pass-through flags
    # (argparse REMAINDER swallows it); strip it from the extras so GdmCli
    # only receives it once.
    extra, i = [], 0
    flags = list(args.flags or [])
    while i < len(flags):
        if flags[i] == "--menu":
            i += 2
            continue
        extra.append(flags[i])
        i += 1
    if args.menu:
        extra += ["--menu", args.menu]
    if args.shrink:
        extra.append("--shrink")
    if args.list:
        extra.append("--list")
    if args.conversion_format:
        extra += ["--conversion-format", args.conversion_format]
    sys.exit(run_gdmcli(card, extra))


IMAGE_SUFFIXES = {".gdi", ".cdi", ".cue", ".chd", ".zip", ".7z", ".rar"}


def _resolve_add_path(pp: Path) -> Path:
    """Descend into a wrapper folder that only holds a single image folder.

    GdmCli's add path only looks at the files directly inside the given folder:
    handed a parent like ``proto/Name (date)/`` that contains a single
    ``... GDI/`` subfolder it fails with the cryptic 'Cant read data from file'.
    Walk down while the folder has no image file and exactly one subfolder.
    """
    cur = pp
    for _ in range(4):
        if not cur.is_dir():
            return cur
        if any(f.is_file() and f.suffix.lower() in IMAGE_SUFFIXES for f in cur.iterdir()):
            return cur
        subdirs = [d for d in cur.iterdir() if d.is_dir() and not d.name.startswith(".")]
        if len(subdirs) != 1:
            return pp
        cur = subdirs[0]
    return cur


def cmd_add(args):
    card = find_card(args.card)
    paths = []
    for p in args.paths:
        pp = _resolve_add_path(Path(p).resolve())
        if str(pp) != str(Path(p).resolve()):
            print(f"   using {pp}")
        cue = None
        if pp.is_file() and pp.suffix.lower() == ".cue":
            cue = pp
        elif pp.is_dir():
            cue = next(iter(sorted(pp.glob("*.cue"))), None)
        if cue and any(t["mode"].endswith("/2048") for t in _cue_layout(cue)):
            # GdiConverter would write a broken GDI for a 2048-sector cue:
            # convert it here (with the fix) and add the GDI folder instead.
            out = WORK / "converted" / (cue.stem + ".gdi")
            if out.exists():
                shutil.rmtree(out)
            out.mkdir(parents=True)
            rc = run_gdmcli_standalone(["--convert-cue", str(cue), str(out)])
            if rc != 0:
                sys.exit(rc)
            g = gdi_path(out)
            if g:
                msg = fix_gdi_2048(cue, g)
                if msg:
                    print(f"   {msg}")
            paths.append(str(out))
            continue
        paths.append(str(pp))
    extra = ["--add"] + paths
    if args.conversion_format:
        extra += ["--conversion-format", args.conversion_format]
    if args.shrink:
        extra.append("--shrink-new")
    sys.exit(run_gdmcli(card, extra))


def _cue_layout(cue: Path) -> list[dict]:
    """Per-track layout of a Redump-style .cue: mode, PREGAP in sectors, HD-area flag."""
    out, hd = [], False
    for line in cue.read_text(errors="replace").splitlines():
        s = line.strip()
        u = s.upper()
        if u.startswith("REM") and "HIGH-DENSITY AREA" in u:
            hd = True
            continue
        m = re.match(r"TRACK\s+(\d+)\s+(\S+)", s)
        if m:
            out.append({"track": int(m.group(1)), "mode": m.group(2).upper(), "pregap": 0, "hd": hd})
            continue
        if out:
            m = re.match(r"PREGAP\s+(\d+):(\d+):(\d+)", s)
            if m:
                out[-1]["pregap"] = (int(m.group(1)) * 60 + int(m.group(2))) * 75 + int(m.group(3))
    return out


def fix_gdi_2048(cue: Path, gdi: Path) -> str | None:
    """Repair the GDI that GDMENUCardManager's GdiConverter writes for a CUE whose
    data tracks are MODE1/2048 (chdman extractcd output, CHD-derived Redump cues).

    Upstream GdiConverter hardcodes SectorSize = 2352, so for such cues it
    (a) writes 2352 in disc.gdi's sector-size column and (b) counts sectors as
    bytes/2352, shifting every later track's LBA (the 2048-byte files then fail
    "size is not multiple of sector size 2352" in Flycast/GDEMU).
    The track files are fine; recompute the LBA from real file sizes + PREGAP
    and write the right sector size.  Returns a message if it changed the GDI.
    """
    layout = _cue_layout(cue)
    if not any(t["mode"].endswith("/2048") for t in layout):
        return None
    raw = gdi.read_text(errors="replace")
    lines = raw.splitlines()
    if not lines:
        return None
    try:
        n = int(lines[0].strip())
    except ValueError:
        return None
    rows = [l.split() for l in lines[1:1 + n]]
    if len(rows) != n or len(rows) != len(layout) or any(len(r) < 5 for r in rows):
        return None
    out, lba, prev_nsec = [], 0, 0
    for i, (row, lay) in enumerate(zip(rows, layout)):
        p = gdi.parent / row[4]
        if not p.is_file():
            return None
        sec = 2048 if lay["mode"].endswith("/2048") else 2352
        nsec = p.stat().st_size // sec
        if i == 0:
            lba = 0
        elif lay["hd"] and not layout[i - 1]["hd"]:
            lba = 45000  # GD-ROM high-density area start
        else:
            lba = lba + prev_nsec + lay["pregap"]
        out.append(f"{row[0]} {lba} {row[2]} {sec} {row[4]} {row[5] if len(row) > 5 else 0}")
        prev_nsec = nsec
    new = str(n) + "\n" + "\n".join(out) + "\n"
    if new.strip() == raw.strip():
        return None
    gdi.write_text(new)
    ndata = sum(1 for t in layout if t["mode"].endswith("/2048"))
    return f"fixed 2048-sector GDI: {ndata} data track(s), LBAs recomputed"


def cmd_convert(args):
    """Redump GD-ROM CUE/BIN -> GDI folder (same converter the card manager uses)."""
    src = Path(args.source).expanduser().resolve()
    if src.is_dir():
        cues = sorted(src.glob("*.cue"))
        if not cues:
            sys.exit(f"no .cue file in {src}")
        cue = cues[0]
        if len(cues) > 1:
            print(f"note: {len(cues)} .cue files, using {cue.name}", file=sys.stderr)
    else:
        cue = src
    if cue.suffix.lower() != ".cue":
        sys.exit(f"expected a .cue file or a folder holding one: {cue}")
    if not cue.is_file():
        sys.exit(f"not found: {cue}")

    out = Path(args.out).expanduser().resolve() if args.out else (WORK / "converted" / cue.stem)
    created = not out.exists()
    if out.exists() and any(out.iterdir()):
        if not args.force:
            sys.exit(f"output folder not empty: {out} (use --force to overwrite)")
        shutil.rmtree(out)
        created = True
    out.mkdir(parents=True, exist_ok=True)

    rc = run_gdmcli_standalone(["--convert-cue", str(cue), str(out)])
    if rc != 0:
        if created:
            shutil.rmtree(out, ignore_errors=True)
        sys.exit(rc)
    g = gdi_path(out)
    if not g:
        sys.exit(f"converter returned 0 but there is no .gdi in {out}")
    print(f"GDI: {out}/{g.name} ({folder_size(out)/1e9:.2f} GB)")
    fixed = fix_gdi_2048(cue, g)
    if fixed:
        print(f"   {fixed}")

    if args.shrink:
        serial = gdi_serial(g)
        if serial and is_blacklisted(serial, load_blacklist()):
            print(f"   blacklisted ({serial}) - shrink skipped, GDI kept unshrunk", flush=True)
            return
        tmp = out.parent / (out.name + ".shrink")
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        ok, msg = gdishrink.shrink(g, tmp)
        print("  " + msg.strip()[:200])
        if not ok:
            shutil.rmtree(tmp)
            sys.exit("shrink failed - GDI left unshrunk")
        if args.verify:
            shot = WORK / "shots" / f"{out.name}.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            brc, misses = boot_test(tmp / g.name, shot, args.verify_seconds)
            print(f"   boot rc={brc} read_misses={misses} shot={shot}")
            if brc != 0:
                shutil.rmtree(tmp)
                sys.exit("boot failed - GDI left unshrunk")
        replace_image(out, tmp)
        (out / "shrunk.txt").write_text("")
        shutil.rmtree(tmp)
        print(f"   shrunk: {folder_size(out)/1e9:.2f} GB")


def cmd_remove(args):
    card = find_card(args.card)
    sys.exit(run_gdmcli(card, ["--remove", args.numbers]))


def cmd_rename(args):
    card = find_card(args.card)
    extra = ["--rename", args.by]
    if args.by == "tosec" and args.paths:
        extra = ["--add"] + [str(Path(p).resolve()) for p in args.paths] + extra
    sys.exit(run_gdmcli(card, extra))


def cmd_identity(args):
    """Rewrite the IP.BIN product/title of one folder and its DISCDB.JSON entry."""
    card = find_card(args.card)
    folder = f"{int(args.folder):02d}"
    d = card / folder
    if not d.is_dir():
        sys.exit(f"identity: no folder {folder} in {card}")
    sys.path.insert(0, str(HERE / "scripts"))
    import patch_ipbin  # noqa: E402
    print(f"patching {d}")
    patch_ipbin.patch_target(d, args.serial, args.title, args.dry_run)
    patch_ipbin.patch_discdb(card, folder, args.serial, args.title, args.dry_run)
    if args.dry_run:
        print("dry-run: nothing written")
    else:
        print(f"now run: gdemu_card.py update {card}")


def cmd_patch(args):
    card = find_card(args.card)
    extra = []
    if args.vga:
        extra.append("--vga-patch")
    if args.vga_existing:
        extra.append("--vga-patch-existing")
    if args.region:
        extra.append("--region-patch")
    if args.region_existing:
        extra.append("--region-patch-existing")
    if not extra:
        sys.exit("patch: pass at least one of --vga/--vga-existing/--region/--region-existing")
    sys.exit(run_gdmcli(card, extra))


def cmd_migrate_discdb(args):
    card = find_card(args.card)
    sys.exit(run_gdmcli(card, ["--migrate-discdb"]))


def cmd_themes(args):
    card = find_card(args.card)
    extra = ["--list-themes"]
    if args.style:
        extra += ["--menu-style", args.style]
    sys.exit(run_gdmcli(card, extra))


def cmd_folder_art(args):
    card = find_card(args.card)
    if args.action == "list":
        sys.exit(run_gdmcli(card, ["--folder-art", "list"]))
    if args.action == "set":
        if not args.path or not args.image:
            sys.exit("folder-art set: need <path> <png>")
        sys.exit(run_gdmcli(card, ["--folder-art", "set", args.path, str(Path(args.image).resolve())]))
    if args.action == "delete":
        if not args.path:
            sys.exit("folder-art delete: need <path>")
        sys.exit(run_gdmcli(card, ["--folder-art", "delete", args.path]))


def cmd_sort(args):
    card = find_card(args.card)
    sys.exit(run_gdmcli(card, ["--sort"]))


def cmd_art(args):
    card = find_card(args.card)
    if args.export:
        sys.exit(run_gdmcli(card, ["--export-art", str(Path(args.export).resolve())]))
    if args.import_dir:
        extra = ["--import-art", str(Path(args.import_dir).resolve())]
        if args.overwrite:
            extra.append("--art-overwrite")
        sys.exit(run_gdmcli(card, extra))
    sys.exit("art: pass --export <dir> or --import <dir>")


def cmd_menu(args):
    card = find_card(args.card)
    extra = []
    if args.style:
        extra += ["--menu-style", args.style]
    if args.theme:
        extra += ["--theme", args.theme]
    if args.bgm:
        extra += ["--bgm", str(Path(args.bgm).resolve())]
    if args.no_bgm:
        extra.append("--no-bgm")
    if args.serial_warning:
        extra.append("--serial-warning")
    if not extra:
        sys.exit("menu: pass at least one of --style/--theme/--bgm/--no-bgm/--serial-warning")
    sys.exit(run_gdmcli(card, extra))


def boot_test(gdi: Path, shot: Path, seconds: int = 45) -> tuple[int, int]:
    """Boot gdi headless in Flycast, screenshot it.  Returns (returncode, read_misses)."""
    log = shot.with_suffix(".log")
    cfg = os.environ.get("FLYCAST_CONFIG_DIR")
    env = dict(os.environ)
    if cfg:
        env["XDG_CONFIG_HOME"] = cfg
    script = (f'"{FLYCAST}" -config audio:backend=null "{gdi}" > "{log}" 2>&1 & '
              f'pid=$!; sleep {seconds}; import -window root "{shot}"; kill $pid 2>/dev/null; wait $pid 2>/dev/null')
    r = subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 640x480x24", "bash", "-c", script], env=env)
    misses = log.read_text(errors="replace").count("Read miss") if log.exists() else -1
    return r.returncode, misses


def cmd_boot_test(args):
    gdi = Path(args.gdi).resolve()
    if not gdi.exists():
        sys.exit(f"not found: {gdi}")
    shot = Path(args.shot).resolve() if args.shot else gdi.parent / "boot.png"
    rc, misses = boot_test(gdi, shot, args.seconds)
    print(f"screenshot: {shot}\nlog: {shot.with_suffix('.log')}\nread misses: {misses}")
    sys.exit(rc)


def cmd_psdb(args):
    db = APP_DIR / "gamedb.json"
    if not db.exists():
        sys.exit(f"gamedb.json not found in {APP_DIR}")
    data = json.loads(db.read_text(errors="replace"))
    want = norm_serial(args.serial)
    hits = []
    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if isinstance(v, str) and norm_serial(v) == want:
                    hits.append(node)
                    return
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(data)
    if not hits:
        print("not found")
        sys.exit(1)
    for h in hits[:5]:
        print(json.dumps(h, ensure_ascii=False))


def cmd_backup(args):
    card = find_card(args.card)
    dst = Path(args.dst)
    dst.mkdir(parents=True, exist_ok=True)
    for f in folders(card):
        name = re.sub(r"[^A-Za-z0-9._-]", "_", read_text(f / "name.txt") or "menu")[:40]
        out = dst / f"{f.name}_{name}.7z"
        if out.exists():
            print("skip", out.name)
            continue
        print("7z", f.name, name, flush=True)
        subprocess.run(["7z", "a", "-t7z", "-mx=1", "-mmt=on", "-bso0", "-bsp0", str(out), str(f)],
                       check=False)


# ---------------------------------------------------- dataset hash lookup
TOSEC_BLOB = APP_DIR / "tosec_dc.bin"
REDUMP_BLOB = Path(os.environ.get("GDEMU_REDUMP_BLOB",
                                  str(WORK.parent / "dats" / "redump_dc.bin")))


def _load_blobs():
    """{label: {t1_crc32: entry}} for whichever blobs exist."""
    sys.path.insert(0, str(HERE / "tools"))
    import dcblob  # noqa: E402
    out = {}
    for label, p in (("tosec", TOSEC_BLOB), ("redump", REDUMP_BLOB)):
        if p.is_file():
            out[label] = dcblob.read_blob(p)
    return out


def _file_hashes(p: Path) -> tuple[int, str, int]:
    import hashlib
    import zlib
    crc = 0
    h = hashlib.md5()
    n = 0
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            crc = zlib.crc32(chunk, crc)
            h.update(chunk)
            n += len(chunk)
    return crc & 0xFFFFFFFF, h.hexdigest(), n


def _tracks_from_cue(cue: Path) -> list[dict]:
    tracks, fname, used = [], None, set()
    for line in cue.read_text(errors="replace").splitlines():
        s = line.strip()
        m = re.match(r'FILE\s+"(.+?)"\s+\S+', s)
        if m:
            fname = m.group(1)
            continue
        m = re.match(r"TRACK\s+(\d+)\s+(\S+)", s)
        if m and fname:
            if fname in used:
                raise SystemExit(f"single-FILE cue (several tracks in {fname}) is not supported: {cue}")
            used.add(fname)
            p = cue.parent / fname
            if not p.is_file():
                raise SystemExit(f"track file missing: {p}")
            crc, md5, size = _file_hashes(p)
            tracks.append({"track": int(m.group(1)), "is_data": not m.group(2).upper().startswith("AUDIO"),
                           "size": size, "crc32": crc, "md5": md5, "file": p.name})
    return tracks


def _tracks_from_gdi(gdi: Path) -> list[dict]:
    out = []
    for t in gdishrink.parse_gdi(gdi):
        p = gdi.parent / t.filename
        if not p.is_file():
            raise SystemExit(f"track file missing: {p}")
        crc, md5, size = _file_hashes(p)
        out.append({"track": t.number, "is_data": t.type == 4, "sector": t.sector_size,
                    "size": size, "crc32": crc, "md5": md5, "file": p.name})
    return out


def _compare(tracks: list[dict], entry: dict) -> tuple[int, int, str]:
    """(matched, total, detail) between the image's tracks and a blob entry."""
    by = {t["track"]: t for t in entry["tracks"]}
    matched, diffs = 0, []
    for t in tracks:
        e = by.get(t["track"])
        if e and e["crc32"] == t["crc32"] and e["size"] == t["size"]:
            matched += 1
        elif e:
            diffs.append(f"t{t['track']} {t['size']}/{e['size']}")
        else:
            diffs.append(f"t{t['track']} extra")
    extra = [n for n in by if n not in {t["track"] for t in tracks}]
    if extra:
        diffs.append("missing " + ",".join(f"t{n}" for n in extra))
    detail = " ".join(diffs[:4]) + (" ..." if len(diffs) > 4 else "")
    return matched, max(len(tracks), len(entry["tracks"])), detail


def _identify_tracks(tracks: list[dict], blobs: dict) -> list[str]:
    key = tracks[0]["crc32"] if tracks else None
    lines = []
    for label, blob in blobs.items():
        e = blob.get(key)
        if not e:
            lines.append(f"{label}: -")
            continue
        m, tot, detail = _compare(tracks, e)
        tag = "EXACT" if m == tot else f"{m}/{tot}"
        lines.append(f"{label}: {tag} {e['name']}" + (f" [{detail}]" if detail else ""))
    return lines


def cmd_identify(args):
    """Hash the tracks of a card/folder/cue and look them up in TOSEC/Redump blobs."""
    blobs = _load_blobs()
    if not blobs:
        sys.exit(f"no hash blob found (tosec: {TOSEC_BLOB}, redump: {REDUMP_BLOB})")
    print("blobs:", ", ".join(f"{k}={len(v)} discs" for k, v in blobs.items()))
    for arg in args.targets:
        p = Path(arg).expanduser().resolve()
        items = []
        if p.is_dir():
            if (p / "disc.gdi").is_file() or gdi_path(p):
                items.append((p.name, p))
            elif list(p.glob("*.cue")):
                items.append((p.name, p))
            else:
                for f in folders(p):
                    if gdi_path(f):
                        items.append((f.name, f))
        elif p.is_file() and p.suffix.lower() in (".gdi", ".cue"):
            items.append((p.stem, p.parent))
        else:
            sys.exit(f"nothing to identify: {p}")
        for label, folder in items:
            if is_shrunk(folder):
                print(f"\n{label} [shrunk: tracks are 2048-byte, not comparable with 2352 DAT hashes]")
                continue
            g = gdi_path(folder)
            cue = next(iter(sorted(folder.glob("*.cue"))), None) if not g else None
            try:
                if g:
                    tracks = _tracks_from_gdi(g)
                    kind = "GDI" + (" (shrunk: hashes not comparable)" if is_shrunk(folder) else "")
                else:
                    tracks = _tracks_from_cue(cue)
                    kind = "CUE/BIN"
            except SystemExit as e:
                print(f"{label}: {e}")
                continue
            print(f"\n{label} [{kind}] {len(tracks)} tracks")
            for line in _identify_tracks(tracks, blobs):
                print("   ", line)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("inspect"); p.add_argument("card", nargs="?"); p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_inspect)

    p = sub.add_parser("verify"); p.add_argument("card", nargs="?")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("covers"); p.add_argument("card", nargs="?")
    p.set_defaults(func=cmd_covers)

    p = sub.add_parser("shrink"); p.add_argument("card", nargs="?")
    p.add_argument("--apply", action="store_true"); p.add_argument("--force", action="store_true")
    p.add_argument("--only", help="comma separated folder numbers")
    p.add_argument("--verify", action="store_true", help="boot-test each shrunk disc in Flycast before replacing")
    p.add_argument("--verify-seconds", type=int, default=45)
    p.set_defaults(func=cmd_shrink)

    p = sub.add_parser("update"); p.add_argument("card", nargs="?")
    p.add_argument("--menu", default="openmenu", choices=["openmenu", "gdmenu"])
    p.add_argument("--shrink", action="store_true"); p.add_argument("--list", action="store_true")
    p.add_argument("--conversion-format", choices=["ccd", "cdi"])
    p.add_argument("flags", nargs=argparse.REMAINDER, help="extra GdmCli flags")
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("add"); p.add_argument("card"); p.add_argument("paths", nargs="+")
    p.add_argument("--conversion-format", choices=["ccd", "cdi"])
    p.add_argument("--shrink", action="store_true", help="shrink newly added GDIs while copying (EnableGDIShrink)")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("convert", help="Redump GD-ROM CUE/BIN -> GDI folder (no card needed)")
    p.add_argument("source", help=".cue file or folder containing one")
    p.add_argument("--out", help="output folder (default: $GDEMU_WORK/gdemu-cli/converted/<cue stem>)")
    p.add_argument("--force", action="store_true", help="overwrite a non-empty output folder")
    p.add_argument("--shrink", action="store_true", help="shrink the converted GDI in place")
    p.add_argument("--verify", action="store_true", help="with --shrink: boot-test in Flycast first")
    p.add_argument("--verify-seconds", type=int, default=45)
    p.set_defaults(func=cmd_convert)

    p = sub.add_parser("remove"); p.add_argument("card"); p.add_argument("numbers")
    p.set_defaults(func=cmd_remove)

    p = sub.add_parser("rename"); p.add_argument("card"); p.add_argument("by", choices=["ip", "folder", "file", "tosec"])
    p.add_argument("paths", nargs="*", help="with 'tosec': folders/files to add first")
    p.set_defaults(func=cmd_rename)

    p = sub.add_parser("identity"); p.add_argument("card")
    p.add_argument("folder", help="SD folder number, e.g. 04")
    p.add_argument("--serial", required=True, help="10-char product number (e.g. SONICR)")
    p.add_argument("--title", required=True, help="title shown in DISCLIST.TXT")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_identity)

    p = sub.add_parser("patch"); p.add_argument("card")
    p.add_argument("--vga", action="store_true"); p.add_argument("--vga-existing", action="store_true")
    p.add_argument("--region", action="store_true"); p.add_argument("--region-existing", action="store_true")
    p.set_defaults(func=cmd_patch)

    p = sub.add_parser("migrate-discdb"); p.add_argument("card", nargs="?")
    p.set_defaults(func=cmd_migrate_discdb)

    p = sub.add_parser("themes"); p.add_argument("card", nargs="?")
    p.add_argument("--style", choices=["folders", "scroll", "grid3", "linedesc"])
    p.set_defaults(func=cmd_themes)

    p = sub.add_parser("folder-art"); p.add_argument("card")
    p.add_argument("action", choices=["list", "set", "delete"])
    p.add_argument("path", nargs="?"); p.add_argument("image", nargs="?")
    p.set_defaults(func=cmd_folder_art)

    p = sub.add_parser("sort"); p.add_argument("card")
    p.set_defaults(func=cmd_sort)

    p = sub.add_parser("art"); p.add_argument("card")
    p.add_argument("--export"); p.add_argument("--import", dest="import_dir")
    p.add_argument("--overwrite", action="store_true")
    p.set_defaults(func=cmd_art)

    p = sub.add_parser("menu"); p.add_argument("card")
    p.add_argument("--style", choices=["folders", "scroll", "grid3", "linedesc"])
    p.add_argument("--theme"); p.add_argument("--bgm")
    p.add_argument("--no-bgm", action="store_true"); p.add_argument("--serial-warning", action="store_true")
    p.set_defaults(func=cmd_menu)

    p = sub.add_parser("boot-test"); p.add_argument("gdi")
    p.add_argument("--seconds", type=int, default=45); p.add_argument("--shot")
    p.set_defaults(func=cmd_boot_test)

    p = sub.add_parser("psdb"); p.add_argument("serial")
    p.set_defaults(func=cmd_psdb)

    p = sub.add_parser("backup"); p.add_argument("card", nargs="?"); p.add_argument("dst")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("identify", help="hash tracks and look them up in the TOSEC/Redump blobs")
    p.add_argument("targets", nargs="+", help="card, folder, .gdi or .cue")
    p.set_defaults(func=cmd_identify)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
