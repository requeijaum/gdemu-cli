#!/usr/bin/env python3
"""Patch the product number (serial) and title inside a Dreamcast IP.BIN.

openMenu looks cover art up by the normalized product number and shows the title from
DISCLIST.TXT; GdmCli re-derives `name.txt`/`serial.txt` from the disc's IP.BIN (or the
card's DISCDB.JSON) on every add/save. To give a prototype a serial/title that matches an
art entry, patch the IP.BIN itself.

IP.BIN layout (first 512 bytes of the boot sector):
  0x00  "SEGA SEGAKATANA "        16 bytes (compare 15)
  0x40  product number, 16 bytes  10-char product, space padded, + "Vx.xxx" version
  0x80  title, 128 bytes          space padded

Where the IP.BIN lives:
  * GDI: at offset 0 of the low-density track01 and of the data track at LBA 45000
    (track03.iso / track3.bin) - both are patched.
  * CDI: the magic occurs TWICE (e.g. 1413512 and 1450896). Patch ONLY the first one;
    rewriting the second breaks the boot (Flycast: "Boot file '1ST_READ.BIN    ' not
    found" + ~260k Sector Read miss with FAD 0x20202020). A few CDIs only carry the
    block deep in the file (Agartha E3: 49457880) - the whole file is scanned then.

Usage:
  patch_ipbin.py <folder|disc.gdi|disc.cdi> --serial SONICR --title "SONIC R"
                 [--discdb CARD --folder 04] [--dry-run]

--discdb/--folder also rewrites the name/serial of that folder in the card's
DISCDB.JSON cache, otherwise the next `update` restores the old values.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

MAGIC = b"SEGA SEGAKATANA"
PRODUCT_OFF = 0x40
TITLE_OFF = 0x80
TITLE_LEN = 0x80
HEAD_WINDOW = 8 << 20  # CDI scan window (first occurrence is in the first MBs)


def _find_offsets(path: Path) -> list[int]:
    """Offsets of the SEGAKATANA magic in a CDI (head window first, then full file)."""
    size = path.stat().st_size
    out: list[int] = []
    with open(path, "rb") as fh:
        head = fh.read(min(HEAD_WINDOW, size))
    start = 0
    while True:
        i = head.find(MAGIC, start)
        if i < 0:
            break
        out.append(i)
        start = i + 1
    if out:
        return out
    # deep IP.BIN (Agartha E3): stream the file in 4 MB chunks
    with open(path, "rb") as fh:
        pos = 0
        tail = b""
        while True:
            buf = fh.read(4 << 20)
            if not buf:
                break
            data = tail + buf
            s = 0
            while True:
                i = data.find(MAGIC, s)
                if i < 0:
                    break
                off = pos - len(tail) + i
                if off >= 0:
                    out.append(off)
                s = i + 1
            tail = data[-len(MAGIC):]
            pos += len(buf)
    return out


def _is_gdi_ipbin_file(path: Path) -> bool:
    if path.suffix.lower() not in (".iso", ".bin", ".raw"):
        return False
    try:
        with open(path, "rb") as fh:
            return fh.read(len(MAGIC)) == MAGIC
    except OSError as e:
        print(f"  warning: cannot read {path.name} ({e}); skipped", file=sys.stderr)
        return False


def patch_at(path: Path, off: int, serial: str, title: str, dry_run: bool = False) -> tuple[str, str]:
    with open(path, "r+b" if not dry_run else "rb") as fh:
        fh.seek(off + PRODUCT_OFF)
        old = fh.read(0x10)
        new_product = serial.encode("ascii").ljust(10, b" ") + old[10:16]
        fh.seek(off + TITLE_OFF)
        old_title = fh.read(TITLE_LEN)
        new_title = title.encode("ascii").ljust(TITLE_LEN, b" ")
        if not dry_run:
            fh.seek(off + PRODUCT_OFF)
            fh.write(new_product)
            fh.seek(off + TITLE_OFF)
            fh.write(new_title)
    return old.decode("ascii", "replace"), old_title.rstrip(b"\0 ").decode("ascii", "replace")


def patch_target(target: Path, serial: str, title: str, dry_run: bool = False) -> bool:
    if len(serial) > 10:
        sys.exit(f"serial too long (max 10): {serial!r}")
    if len(title) > TITLE_LEN:
        sys.exit(f"title too long (max {TITLE_LEN}): {title!r}")
    if target.is_dir():
        images = [p for p in sorted(target.iterdir()) if p.suffix.lower() in (".gdi", ".cdi")]
        if not images:
            sys.exit(f"no .gdi/.cdi in {target}")
        image = images[0]
        if image.suffix.lower() == ".gdi":
            files = [p for p in sorted(target.iterdir()) if _is_gdi_ipbin_file(p)]
            if not files:
                sys.exit(f"no IP.BIN track found in {target}")
            for f in files:
                old_p, old_t = patch_at(f, 0, serial, title, dry_run)
                print(f"  {f.name}: {old_p!r} -> {serial!r} | {old_t!r} -> {title!r}")
            return True
        target = image
    if target.suffix.lower() == ".gdi":
        return patch_target(target.parent, serial, title, dry_run)
    offs = _find_offsets(target)
    if not offs:
        sys.exit(f"no SEGA SEGAKATANA block in {target}")
    if len(offs) > 1:
        print(f"  note: {len(offs)} SEGAKATANA blocks at {offs}; patching only the first "
              f"(the second one breaks the boot)")
    old_p, old_t = patch_at(target, offs[0], serial, title, dry_run)
    print(f"  {target.name} @{offs[0]}: {old_p!r} -> {serial!r} | {old_t!r} -> {title!r}")
    return True


def patch_discdb(card: Path, folder: str, serial: str, title: str, dry_run: bool = False) -> None:
    db_path = card / "DISCDB.JSON"
    if not db_path.exists():
        sys.exit(f"no DISCDB.JSON in {card} (run: gdemu_card.py migrate-discdb {card})")
    db = json.loads(db_path.read_text())
    items = db.get("items", db)
    entry = items.get(folder)
    if entry is None:
        sys.exit(f"folder {folder!r} not in DISCDB.JSON")
    print(f"  DISCDB {folder}: {entry.get('name')!r}/{entry.get('serial')!r} -> {title!r}/{serial!r}")
    entry["name"] = title
    entry["serial"] = serial
    if not dry_run:
        db_path.write_text(json.dumps(db, indent=2))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("target", help="folder with disc.gdi/disc.cdi, or the image file")
    ap.add_argument("--serial", required=True, help="10-char product number (e.g. SONICR)")
    ap.add_argument("--title", required=True, help="title shown in DISCLIST.TXT")
    ap.add_argument("--discdb", help="card folder with DISCDB.JSON to update too")
    ap.add_argument("--folder", help="folder number inside DISCDB.JSON (e.g. 04)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if bool(args.discdb) != bool(args.folder):
        sys.exit("--discdb and --folder go together")
    target = Path(args.target)
    print(f"patching {target}")
    patch_target(target, args.serial, args.title, args.dry_run)
    if args.discdb:
        patch_discdb(Path(args.discdb), args.folder, args.serial, args.title, args.dry_run)
    if args.dry_run:
        print("dry-run: nothing written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
