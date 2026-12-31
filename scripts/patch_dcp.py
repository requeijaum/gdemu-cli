#!/usr/bin/env python3
"""Apply a Dreamcast .dcp translation patch to a GDI disc image, in place.

A .dcp file (Universal Dreamcast Patcher format, GPL-3.0) is a plain ZIP holding:

  * ``<path>.xdelta``      VCDIFF delta against a file that already exists on the disc
  * ``<path>``             whole replacement file (or a brand new file)
  * ``bootsector/IP.BIN``  32 KiB boot sector that replaces the disc's IP.BIN

This script applies the part of a DCP that fits *in place*, without rebuilding
the ISO9660 filesystem:

  * IP.BIN  -> written at the start of the data track (LBA 45000)
  * ``*.xdelta`` -> decoded with xdelta3; only accepted when the result keeps the
    exact size of the original file
  * whole files  -> only accepted when the file exists on the disc with the same
    size

Anything that would add a file, create a directory or change a file size is
reported as ``needs rebuild`` (exit code 2) - for those, rebuild the ISO9660
image (e.g. with Universal Dreamcast Patcher) instead.

Both GDI flavours are supported: Redump style (small TOC track at LBA 45000 +
separate game data track) and TOSEC style (one data track at LBA 45000).

Usage:
  patch_dcp.py <disc.gdi|folder> <patch.dcp> <out_dir> [--dry-run]
               [--md5 FILE=HEX ...]
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gdishrink as gd  # noqa: E402

SECTOR = 2048
ALIAS_LENGTH = gd.ALIAS_LENGTH


class Disc:
    """Read/write view over a GDI's logical 2048-byte sectors (absolute LBAs)."""

    def __init__(self, gdi: Path):
        self.gdi = gdi
        self.tracks = gd.parse_gdi(gdi)
        self.image = gd.GdRomImage(self.tracks, gdi.parent)
        self._handles: dict[Path, object] = {}
        self.files = self._walk()

    # -- reading ---------------------------------------------------------
    def read(self, offset: int, count: int) -> bytes:
        return self.image.read(offset, count)

    # -- writing ---------------------------------------------------------
    def _handle(self, path: Path):
        fh = self._handles.get(path)
        if fh is None:
            fh = open(path, "r+b")
            self._handles[path] = fh
        return fh

    def _write_stream(self, stream: gd.TrackStream, offset: int, data: bytes) -> None:
        """Write user data at ``offset`` (byte) inside a track stream."""
        pos = 0
        while pos < len(data):
            abs_off = offset + pos
            sector, intra = divmod(abs_off, SECTOR)
            take = min(SECTOR - intra, len(data) - pos)
            fh = self._handle(Path(stream.fh.name))
            fh.seek(sector * stream.raw + stream.header + intra)
            fh.write(data[pos:pos + take])
            pos += take

    def write(self, offset: int, data: bytes) -> None:
        pos = 0
        while pos < len(data):
            abs_off = offset + pos
            for stream, start in ((self.image.toc, self.image.toc_start),
                                  (self.image.game, self.image.game_start)):
                if stream is None:
                    continue
                if start <= abs_off < start + stream.length:
                    take = min(len(data) - pos, start + stream.length - abs_off)
                    self._write_stream(stream, abs_off - start, data[pos:pos + take])
                    pos += take
                    break
            else:
                if abs_off < ALIAS_LENGTH:
                    take = min(len(data) - pos, ALIAS_LENGTH - abs_off)
                    self._write_stream(self.image.toc, abs_off, data[pos:pos + take])
                    pos += take
                else:
                    raise ValueError(f"offset {abs_off} is outside the stored tracks (blank area)")

    # -- ISO9660 ---------------------------------------------------------
    def _walk(self) -> dict[str, tuple[int, int]]:
        read = self.read
        pvd = read(16 * SECTOR, SECTOR)
        if pvd[1:6] != b"CD001":
            raise ValueError("No ISO9660 primary volume descriptor at sector 16.")
        root = pvd[156:156 + 34]
        root_lba = struct.unpack("<I", root[2:6])[0]
        root_size = struct.unpack("<I", root[10:14])[0]
        files: dict[str, tuple[int, int]] = {}

        def children(lba: int, size: int):
            out = []
            consumed = 0
            sector = lba
            while consumed < size:
                data = read(sector * SECTOR, SECTOR)
                p = 0
                while p < len(data):
                    ln = data[p]
                    if ln == 0:
                        break
                    rec = data[p:p + ln]
                    if len(rec) < 33:
                        break
                    ext = struct.unpack("<I", rec[2:6])[0]
                    length = struct.unpack("<I", rec[10:14])[0]
                    flags = rec[25]
                    nl = rec[32]
                    name = rec[33:33 + nl]
                    if name not in (b"\x00", b"\x01"):
                        out.append((ext, length, bool(flags & 2),
                                    name.decode("ascii", "replace").split(";")[0]))
                    p += ln
                consumed += len(data)
                sector += 1
            return out

        def rec(lba: int, size: int, prefix: str) -> None:
            for ext, length, is_dir, name in children(lba, size):
                path = f"{prefix}/{name}" if prefix else name
                if is_dir:
                    rec(ext, length, path)
                else:
                    files[path] = (ext, length)

        rec(root_lba, root_size, "")
        return files

    def find(self, path: str) -> tuple[str, int, int] | None:
        norm = path.replace("\\", "/").lower()
        for name, (ext, length) in self.files.items():
            if name.lower() == norm:
                return name, ext, length
        return None

    def close(self) -> None:
        for fh in self._handles.values():
            fh.close()
        self.image.close()


def md5_file(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(4 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_gdi(target: Path) -> Path:
    if target.is_dir():
        gdis = sorted(target.glob("*.gdi"))
        if len(gdis) != 1:
            raise SystemExit(f"expected exactly one .gdi in {target}, found {len(gdis)}")
        return gdis[0]
    return target


def apply_dcp(disc: Disc, dcp: Path, dry_run: bool, tmp: Path) -> tuple[list[str], list[str]]:
    applied: list[str] = []
    blocked: list[str] = []
    with zipfile.ZipFile(dcp) as z:
        for info in z.infolist():
            name = info.filename
            if info.is_dir():
                continue
            if name.lower() == "bootsector/ip.bin":
                if not dry_run:
                    disc.write(0, z.read(info))
                applied.append("IP.BIN")
                continue
            if name.lower().endswith(".xdelta"):
                target = name[:-7]
                hit = disc.find(target)
                if hit is None:
                    blocked.append(f"{target}: not on disc")
                    continue
                real, ext, length = hit
                orig = disc.read(ext * SECTOR, length)
                src = tmp / "orig.bin"
                patch = tmp / "patch.xdelta"
                out = tmp / "out.bin"
                src.write_bytes(orig)
                patch.write_bytes(z.read(info))
                r = subprocess.run(["xdelta3", "-d", "-f", "-s", str(src), str(patch), str(out)],
                                   capture_output=True, text=True)
                if r.returncode != 0:
                    blocked.append(f"{real}: xdelta failed ({r.stderr.strip().splitlines()[-1] if r.stderr else 'error'})")
                    continue
                new = out.read_bytes()
                if len(new) != length:
                    blocked.append(f"{real}: size {length} -> {len(new)} (needs rebuild)")
                    continue
                if not dry_run:
                    disc.write(ext * SECTOR, new)
                applied.append(f"{real} (xdelta {length} -> {len(new)})")
                continue
            # whole file
            hit = disc.find(name)
            if hit is None:
                blocked.append(f"{name}: new file ({info.file_size} B, needs rebuild)")
                continue
            real, ext, length = hit
            if info.file_size != length:
                blocked.append(f"{real}: size {length} -> {info.file_size} (needs rebuild)")
                continue
            if not dry_run:
                disc.write(ext * SECTOR, z.read(info))
            applied.append(f"{real} (whole file {length} B)")
    return applied, blocked


def _extract_tree(disc: Disc, tree: Path) -> int:
    count = 0
    for path, (ext, length) in disc.files.items():
        target = tree / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(disc.read(ext * SECTOR, length))
        count += 1
    return count


def _apply_to_tree(tree: Path, dcp: Path) -> tuple[list[str], bytes | None]:
    """Overlay a DCP onto an extracted tree.  Returns (log, ip_bin)."""
    log: list[str] = []
    ip_bin = None
    with zipfile.ZipFile(dcp) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            name = info.filename
            if name.lower() == "bootsector/ip.bin":
                ip_bin = z.read(info)
                log.append("IP.BIN")
                continue
            target = tree / name
            if name.lower().endswith(".xdelta"):
                base = tree / name[:-7]
                if not base.exists():
                    raise SystemExit(f"xdelta target missing from disc: {name[:-7]}")
                patch = target
                patch.parent.mkdir(parents=True, exist_ok=True)
                patch.write_bytes(z.read(info))
                out = base.with_suffix(base.suffix + ".new")
                r = subprocess.run(["xdelta3", "-d", "-f", "-s", str(base), str(patch), str(out)],
                                   capture_output=True, text=True)
                patch.unlink()
                if r.returncode != 0:
                    raise SystemExit(f"xdelta failed for {name[:-7]}: {r.stderr.strip()}")
                out.replace(base)
                log.append(f"{name[:-7]} (xdelta)")
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(info))
                log.append(f"{name} ({info.file_size} B)")
    return log, ip_bin


def _track_sectors(track: gd.Track, base: Path) -> int:
    size = (base / track.filename).stat().st_size
    return size // track.sector_size


def rebuild(disc: Disc, dcp: Path, out_dir: Path, label: str = "DREAMCAST") -> list[str]:
    """Full rebuild: extract the ISO9660 tree, overlay the DCP, remaster with mkisofs."""
    tree = out_dir / "_tree"
    iso = out_dir / "_new.iso"
    log: list[str] = []
    log.append(f"extracted {_extract_tree(disc, tree)} files")
    alog, ip_bin = _apply_to_tree(tree, dcp)
    log.append(f"overlaid {len(alog)} DCP entries")
    if ip_bin is None:
        ip_bin = disc.read(0, 32768)
    r = subprocess.run(["mkisofs", "-quiet", "-iso-level", "2", "-V", label,
                        "-C", "0,45000", "-o", str(iso), str(tree)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"mkisofs failed: {r.stderr.strip()}")
    with open(iso, "r+b") as fh:
        fh.seek(0)
        fh.write(ip_bin)
    sectors = iso.stat().st_size // SECTOR

    base = disc.gdi.parent
    low = [t for t in disc.tracks if t.lba < gd.TOC_LBA]
    data = [t for t in disc.tracks if t.type == 4 and t.lba >= gd.TOC_LBA]
    audio = [t for t in disc.tracks if t.type == 0 and t.lba > gd.TOC_LBA]
    new_end = gd.TOC_LBA + sectors

    lines: list[str] = []
    num = 0
    for t in low:
        num += 1
        shutil.copy2(base / t.filename, out_dir / t.filename)
        lines.append(f"{num} {t.lba} {t.type} {t.sector_size} {t.filename} 0")
    num += 1
    data_name = "track03.iso"
    shutil.move(str(iso), str(out_dir / data_name))
    lines.append(f"{num} {gd.TOC_LBA} 4 2048 {data_name} 0")
    # audio tracks: keep their original order and the gaps between them, but move
    # the whole run to start right after the new data track
    prev_end = new_end
    prev_orig_end = None
    for i, t in enumerate(audio):
        gap = 150 if prev_orig_end is None else max(150, t.lba - prev_orig_end)
        lba = prev_end + gap
        num += 1
        name = f"track{num:02d}.raw"
        shutil.copy2(base / t.filename, out_dir / name)
        lines.append(f"{num} {lba} 0 {t.sector_size} {name} 0")
        prev_end = lba + _track_sectors(t, base)
        prev_orig_end = t.lba + _track_sectors(t, base)

    gdi = out_dir / "disc.gdi"
    gdi.write_text(f"{len(lines)}\r\n" + "\r\n".join(lines) + "\r\n")
    shutil.rmtree(tree, ignore_errors=True)
    log.append(f"data track {sectors} sectors, gdi {gdi.name}")
    return log


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Apply a .dcp patch to a GDI in place")
    ap.add_argument("source", type=Path, help="disc.gdi or its folder")
    ap.add_argument("dcp", type=Path, help=".dcp patch file")
    ap.add_argument("out", type=Path, help="output folder (copy of the GDI folder)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--rebuild", action="store_true",
                    help="remaster the ISO9660 image with mkisofs (needed when the DCP adds files)")
    ap.add_argument("--label", default="DREAMCAST", help="volume label for --rebuild")
    ap.add_argument("--md5", action="append", default=[], metavar="FILE=HEX",
                    help="verify the MD5 of a resulting file (repeatable)")
    args = ap.parse_args(argv)

    src_gdi = resolve_gdi(args.source)
    if args.out.exists() and any(args.out.iterdir()):
        raise SystemExit(f"output folder {args.out} is not empty")
    if not args.dry_run:
        args.out.mkdir(parents=True, exist_ok=True)
        if not args.rebuild:
            for item in src_gdi.parent.iterdir():
                if item.is_file():
                    shutil.copy2(item, args.out / item.name)
    work = args.out if not args.dry_run else src_gdi.parent
    gdi = work / src_gdi.name if not args.dry_run else src_gdi

    disc = Disc(src_gdi if args.rebuild else gdi)
    try:
        if args.rebuild:
            if args.dry_run:
                print("dry-run: --rebuild would remaster the ISO9660 image")
            else:
                for line in rebuild(disc, args.dcp, args.out, args.label):
                    print(" ", line)
            applied, blocked = [], []
        else:
            with tempfile.TemporaryDirectory() as td:
                applied, blocked = apply_dcp(disc, args.dcp, args.dry_run, Path(td))
    finally:
        disc.close()

    print(f"applied: {len(applied)}")
    for line in applied:
        print("  +", line)
    if blocked:
        print(f"needs rebuild / skipped: {len(blocked)}")
        for line in blocked:
            print("  !", line)

    rc = 0 if not blocked else 2
    for spec in args.md5:
        name, _, want = spec.partition("=")
        p = (work if not args.dry_run else src_gdi.parent) / name
        if not p.exists():
            print(f"md5 {name}: missing")
            rc = 1
            continue
        got = md5_file(p)
        ok = got.lower() == want.lower()
        print(f"md5 {name}: {got} {'OK' if ok else 'MISMATCH (want ' + want + ')'}")
        if not ok:
            rc = 1
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
