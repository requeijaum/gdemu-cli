#!/usr/bin/env python3
"""gdishrink.py - pure Python port of GdiShrinker (GD MENU Card Manager).

Rewrites a GD-ROM dump without the blank padding between its directory
structures and its first file, and without the low density area.  File data
keeps its original LBA, so the filesystem stays valid; the saving comes from
declaring the game data track at a higher LBA instead of storing the empty
sectors that precede it.

This is a line-by-line port of GDMENUCardManager.Core/GdiShrinker.cs
(GD MENU Card Manager / openMenu Virtual Folder Bundle).  It is the same
algorithm the bundle's GUI and GdmCli use, so results are byte-identical.
"""
from __future__ import annotations

import base64
import re
import struct
import zlib
from pathlib import Path

SECTOR = 2048
TOC_LBA = 45000
ALIAS_LENGTH = 32 * SECTOR
SCAN_BLOCK = 512

# Minimal ISO9660 volume, double-deflated, from GdiShrinker.cs
_PACKED_STUB = (
    "eNqruPX29um8yw4iDBc8b7qI7maKNUpyFV8iHO41ZelTn+DpFo6FShP5H27/sekf8xFdRkfvyI8BFu7bju8r/jvJTersCT5GBvzg"
    "RejlKW17DdaLz/7+8fmy2ctu2gXt33/v+Psu93e7o3eZfvn98IdeSc2ntb8qt1eK+r3v83Per/3r4eGLk5efj7sn8/Z8/5/QzXtW"
    "3E69O2WzTLl1oZHU0s+rT5vFXft8J+92aV7S1lNPq3Z2rV+92WKOj16SXM702Udzos59trOoC15i0nW9uXxnzNbTR39+XbB23auf"
    "60LP5RXveqWXLrP65avcvX2vY8zq/5R2m8gsV4rl6U76rqN59w73EvmWakmpt//9lh+2f3x5+j95oCcsYvbetix7XA9ivvlY/2Lf"
    "emOwv9nfXP9/w3bOR6WaswblDKOAWHAg/7tkxo8DNwGBZqUF"
)


def build_stub_data_track() -> bytes:
    return zlib.decompress(zlib.decompress(base64.b64decode(_PACKED_STUB)))


class Track:
    __slots__ = ("number", "lba", "type", "sector_size", "filename", "offset")

    def __init__(self, number, lba, ttype, sector_size, filename, offset=0):
        self.number = number
        self.lba = lba
        self.type = ttype
        self.sector_size = sector_size
        self.filename = filename
        self.offset = offset

    def clone(self):
        return Track(self.number, self.lba, self.type, self.sector_size, self.filename, self.offset)

    def line(self):
        return f"{self.number} {self.lba} {self.type} {self.sector_size} {self.filename} {self.offset}"


def parse_gdi(path: Path) -> list[Track]:
    lines = path.read_text(errors="replace").splitlines()
    tracks = []
    for line in lines[1:]:
        p = line.split()
        if len(p) < 5:
            continue
        tracks.append(Track(int(p[0]), int(p[1]), int(p[2]), int(p[3]), p[4],
                            int(p[5]) if len(p) > 5 else 0))
    return tracks


def compose_gdi(tracks: list[Track]) -> str:
    return "\r\n".join([str(len(tracks))] + [t.line() for t in tracks]) + "\r\n"


class TrackStream:
    """Reads a track stored at 2048/2336/2352 bytes per sector as 2048-byte user data."""

    def __init__(self, track: Track, base: Path):
        self.raw = track.sector_size
        self.header = {2048: 0, 2336: 8, 2352: 16}.get(track.sector_size)
        if self.header is None:
            raise ValueError(f"Track {track.number} uses an unsupported sector size of {track.sector_size}.")
        self.fh = open(base / track.filename, "rb")
        size = self.fh.seek(0, 2)
        whole = size // self.raw
        trailing = size % self.raw - self.header
        self.length = whole * SECTOR + max(0, min(trailing, SECTOR))

    def read(self, offset: int, count: int) -> bytes:
        if count <= 0:
            return b""
        if self.header == 0:                      # 2048-byte sectors: 1:1 file offsets
            self.fh.seek(offset)
            data = self.fh.read(count)
            if len(data) < count:
                data += b"\0" * (count - len(data))
            return data
        sector, within = divmod(offset, SECTOR)
        nsec = (within + count + SECTOR - 1) // SECTOR
        self.fh.seek(sector * self.raw)
        buf = self.fh.read(nsec * self.raw)
        out = bytearray()
        raw, h = self.raw, self.header
        for i in range(nsec):
            s = i * raw + h
            chunk = buf[s:s + SECTOR]
            if len(chunk) < SECTOR:
                chunk += b"\0" * (SECTOR - len(chunk))
            out += chunk
        return bytes(out[within:within + count])

    def close(self):
        self.fh.close()


class GdRomImage:
    """Logical 2048-byte sector view over a GDI (same model as GdRomImage.cs)."""

    def __init__(self, tracks: list[Track], base: Path):
        toc = next((t for t in tracks if t.lba == TOC_LBA), None)
        if toc is None:
            raise ValueError("No track starts at LBA 45000.")
        self.toc = TrackStream(toc, base)
        self.toc_start = TOC_LBA * SECTOR
        self.game = None
        self.game_start = 0
        if len(tracks) > toc.number:
            last = tracks[-1]
            self.game = TrackStream(last, base)
            self.game_start = last.lba * SECTOR
            self.length = self.game_start + self.game.length
        else:
            self.length = self.toc_start + self.toc.length

    def _fill(self, offset: int, count: int) -> bytes:
        if offset < ALIAS_LENGTH:
            take = min(count, ALIAS_LENGTH - offset)
            return self.toc.read(offset, take)
        for stream, start in ((self.toc, self.toc_start), (self.game, self.game_start)):
            if stream is not None and start <= offset < start + stream.length:
                take = min(count, start + stream.length - offset)
                return stream.read(offset - start, take)
        nxt = self.length
        if offset < self.toc_start:
            nxt = min(nxt, self.toc_start)
        if self.game is not None and offset < self.game_start:
            nxt = min(nxt, self.game_start)
        blank = count if nxt >= self.length else min(count, nxt - offset)
        return b"\0" * max(0, blank)

    def read(self, offset: int, count: int) -> bytes:
        available = max(0, min(count, self.length - offset))
        out = bytearray()
        while len(out) < available:
            out += self._fill(offset + len(out), available - len(out))
        return bytes(out)

    def is_blank(self, lba: int, count: int) -> bool:
        data = self.read(lba * SECTOR, count * SECTOR)
        return not any(data)

    def copy_to(self, fh, offset: int, count: int):
        remaining = max(0, min(count, self.length - offset))
        while remaining > 0:
            take = min(4 << 20, remaining)
            fh.write(self.read(offset, take))
            offset += take
            remaining -= take

    def close(self):
        self.toc.close()
        if self.game:
            self.game.close()


def _read_files(image: GdRomImage):
    """Walk the ISO9660 tree.  Returns (files, end_of_directories)."""
    files = []
    end_of_dirs = 0

    def read_sector(sector):
        nonlocal end_of_dirs
        end_of_dirs = max(end_of_dirs, sector + 1)
        return image.read(sector * SECTOR, SECTOR)

    def children(lba, size):
        out = []
        consumed = 0
        sector = lba
        while consumed < size:
            data = read_sector(sector)
            pos = 0
            while pos < len(data):
                ln = data[pos]
                if ln == 0:
                    break
                rec = data[pos:pos + ln]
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
                pos += ln
            consumed += len(data)
            sector += 1
        return out

    pvd = image.read(16 * SECTOR, SECTOR)
    if pvd[1:6] != b"CD001":
        raise ValueError("No ISO9660 primary volume descriptor at sector 16.")
    root = pvd[156:156 + 34]
    root_lba = struct.unpack("<I", root[2:6])[0]
    root_size = struct.unpack("<I", root[10:14])[0]

    visited = {root_lba}

    def walk(lba, size):
        for ext, length, is_dir, name in children(lba, size):
            if is_dir:
                if ext not in visited:
                    visited.add(ext)
                    walk(ext, length)
            else:
                files.append((ext, length, name))

    walk(root_lba, root_size)
    return files, end_of_dirs


def find_widest_blank_run(image: GdRomImage, begin: int, end: int):
    occupied = [begin - 1]
    sector = begin
    while sector < end:
        count = min(SCAN_BLOCK, end - sector)
        data = image.read(sector * SECTOR, count * SECTOR)
        if any(data):
            for i in range(count):
                if any(data[i * SECTOR:(i + 1) * SECTOR]):
                    occupied.append(sector + i)
        sector += count
    occupied.append(end)

    widest = -1
    first_blank = begin
    first_file = end
    for i in range(len(occupied) - 1):
        gap = occupied[i + 1] - occupied[i] - 1
        if gap > widest:
            widest = gap
            first_blank = occupied[i] + 1
            first_file = occupied[i + 1]
    return first_blank, first_file


def shrink(gdi_path: Path, out_dir: Path) -> tuple[bool, str]:
    """Shrink gdi_path into out_dir (must differ).  Returns (ok, message)."""
    gdi_path = Path(gdi_path).resolve()
    src_dir = gdi_path.parent
    out_dir = Path(out_dir).resolve()
    if src_dir == out_dir:
        return False, "The output folder must differ from the source folder."
    out_dir.mkdir(parents=True, exist_ok=True)

    tracks = parse_gdi(gdi_path)
    image = GdRomImage(tracks, src_dir)
    try:
        files, end_of_dirs = _read_files(image)
        if not files:
            return False, "The disc has no files to preserve."

        game_data_lba = tracks[-1].lba
        first_file_lba = min((f[0] for f in files if f[0] >= game_data_lba), default=None)
        if first_file_lba is None:
            return False, "No file starts inside the game data track."
        last_file = max(files, key=lambda f: f[0])
        expected = image.read(last_file[0] * SECTOR, last_file[1])

        first_blank, first_file = find_widest_blank_run(image, end_of_dirs, first_file_lba)

        out_tracks = [t.clone() for t in tracks]
        for t in out_tracks:
            t.filename = str(out_dir / Path(t.filename).name)
        for idx in (0, 2, len(out_tracks) - 1):
            out_tracks[idx].sector_size = SECTOR
            out_tracks[idx].filename = out_tracks[idx].filename.replace(".bin", ".iso")
        if len(tracks) == 3:
            out_tracks.append(Track(4, first_file, 4, SECTOR, str(out_dir / "track04.iso")))
        else:
            out_tracks[-1].lba = first_file

        with open(out_tracks[2].filename, "wb") as fh:
            image.copy_to(fh, TOC_LBA * SECTOR, first_blank * SECTOR - TOC_LBA * SECTOR)
        with open(out_tracks[-1].filename, "wb") as fh:
            image.copy_to(fh, first_file * SECTOR, image.length - first_file * SECTOR)
    finally:
        image.close()

    Path(out_tracks[0].filename).write_bytes(build_stub_data_track())
    Path(out_tracks[1].filename).write_bytes(b"\0" * (300 * 2352))

    for i in range(3, len(tracks) - 1):
        dst = Path(out_tracks[i].filename)
        if not dst.exists():
            src = src_dir / Path(tracks[i].filename).name
            dst.write_bytes(src.read_bytes())

    out_gdi = out_dir / gdi_path.name
    for t in out_tracks:
        t.filename = Path(t.filename).name
    out_gdi.write_bytes(compose_gdi(out_tracks).encode("ascii"))

    # verify the highest placed file reads back identically
    check_tracks = parse_gdi(out_gdi)
    check = GdRomImage(check_tracks, out_dir)
    try:
        cfiles, _ = _read_files(check)
        last = max(cfiles, key=lambda f: f[0])
        actual = check.read(last[0] * SECTOR, last[1])
    finally:
        check.close()
    if actual != expected:
        return False, "The shrunk disc did not read back correctly and may be incomplete."
    return True, f"ok first_blank={first_blank} first_file={first_file}"


if __name__ == "__main__":
    import sys
    if len(sys.argv) != 3:
        sys.exit("usage: gdishrink.py <disc.gdi> <out-dir>")
    ok, msg = shrink(Path(sys.argv[1]), Path(sys.argv[2]))
    print(msg)
    sys.exit(0 if ok else 1)
