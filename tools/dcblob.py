#!/usr/bin/env python3
"""Read/write the "UDPT" Dreamcast hash blobs shipped with the openMenu bundle.

tosec_dc.bin is a compact index of the 31 TOSEC Dreamcast DATs:
    magic  "UDPT" (4 bytes)
    uint32 version (1)
    uint32 gameCount
    per game:
        uint32 t1_crc32                (CRC32 of Track 1)
        uint16 nameLen, name (UTF-8)   (TOSEC/Redump game name)
        uint8  trackCount
        per track:
            uint8  trackNumber
            uint8  isData
            int64  size
            uint32 crc32
            16 bytes md5

`build_redump_blob()` writes a Redump DAT (Logiqx XML) into the same layout so the
same reader/lookup works for both datasets.

Usage:
    dcblob.py info   <blob>
    dcblob.py build-redump <redump.dat> <out.bin>
"""
from __future__ import annotations

import struct
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

MAGIC = b"UDPT"
VERSION = 1


def read_blob(path):
    """Return {t1_crc32: {"name": str, "tracks": [ {track, is_data, size, crc32, md5} ]}}."""
    data = Path(path).read_bytes()
    if data[:4] != MAGIC:
        raise ValueError("not a UDPT blob")
    (ver, count) = struct.unpack_from("<II", data, 4)
    if ver != VERSION:
        raise ValueError(f"unsupported UDPT version {ver}")
    off = 12
    out = {}
    for _ in range(count):
        (t1crc,) = struct.unpack_from("<I", data, off)
        off += 4
        (nlen,) = struct.unpack_from("<H", data, off)
        off += 2
        name = data[off:off + nlen].decode("utf-8", "replace")
        off += nlen
        (tc,) = struct.unpack_from("<B", data, off)
        off += 1
        tracks = []
        for _t in range(tc):
            tnum, isdata = struct.unpack_from("<BB", data, off)
            (size,) = struct.unpack_from("<q", data, off + 2)
            (crc,) = struct.unpack_from("<I", data, off + 10)
            md5 = data[off + 14:off + 30]
            off += 30
            tracks.append({"track": tnum, "is_data": bool(isdata), "size": size,
                           "crc32": crc, "md5": md5.hex()})
        out[t1crc] = {"name": name, "tracks": tracks}
    return out


def write_blob(entries, path):
    """entries: list of dicts {t1_crc32, name, tracks:[{track,is_data,size,crc32,md5}]}"""
    buf = bytearray()
    buf += MAGIC
    buf += struct.pack("<II", VERSION, len(entries))
    for e in entries:
        buf += struct.pack("<I", e["t1_crc32"])
        nb = e["name"].encode("utf-8")
        buf += struct.pack("<H", len(nb)) + nb
        buf += struct.pack("<B", len(e["tracks"]))
        for t in e["tracks"]:
            buf += struct.pack("<BBq", t["track"], 1 if t["is_data"] else 0, t["size"])
            buf += struct.pack("<I", t["crc32"])
            buf += bytes.fromhex(t["md5"])
    Path(path).write_bytes(bytes(buf))


def build_redump_blob(dat_path, out_path, tosec_blob=None):
    """Convert a Redump Logiqx XML DAT into a UDPT blob (one entry per disc).

    A Redump DAT carries no track mode, so `is_data` is taken from the TOSEC
    blob when the same track hash is catalogued there, and guessed otherwise
    (track 1 = data, the rest audio). The guess only matters for display;
    lookups key on CRC32/MD5.
    """
    tosec = read_blob(tosec_blob) if tosec_blob else {}
    tosec_by_track = {}
    for e in tosec.values():
        for t in e["tracks"]:
            tosec_by_track[(t["crc32"], t["size"])] = t["is_data"]

    root = ET.parse(dat_path).getroot()
    entries = []
    skipped = 0
    for game in root.findall("game"):
        name = game.get("name")
        roms = game.findall("rom")
        tracks = []
        t1_crc = None
        for r in roms:
            rn = r.get("name", "")
            if "(Track " not in rn or not rn.lower().endswith(".bin"):
                continue  # .cue entry
            crc_s = r.get("crc")
            md5_s = r.get("md5")
            size_s = r.get("size")
            if not crc_s or not md5_s or not size_s:
                continue
            num = int(rn.split("(Track ")[1].split(")")[0])
            crc = int(crc_s, 16)
            size = int(size_s)
            tracks.append({
                "track": num,
                "is_data": tosec_by_track.get((crc, size), num == 1),
                "size": size,
                "crc32": crc,
                "md5": md5_s,
                "name": rn,
            })
        if not tracks:
            skipped += 1
            continue
        for t in tracks:
            if t["track"] == 1:
                t1_crc = t["crc32"]
        entries.append({"t1_crc32": t1_crc, "name": name, "tracks": tracks})
    write_blob(entries, out_path)
    return len(entries), skipped


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "info"
    if cmd == "info":
        e = read_blob(sys.argv[2])
        print(f"{len(e)} entries")
        for k in list(e)[:2]:
            print(hex(k), e[k]["name"], len(e[k]["tracks"]), "tracks")
            print("  ", e[k]["tracks"][0])
    elif cmd == "build-redump":
        tosec = sys.argv[4] if len(sys.argv) > 4 else None
        n, sk = build_redump_blob(sys.argv[2], sys.argv[3], tosec)
        print(f"wrote {sys.argv[3]}: {n} discs ({sk} without tracks skipped)")
    else:
        sys.exit(__doc__)
