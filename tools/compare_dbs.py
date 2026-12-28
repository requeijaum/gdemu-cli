#!/usr/bin/env python3
"""Compare the TOSEC and Redump UDPT hash blobs for Dreamcast.

Usage:
    compare_dbs.py <tosec_dc.bin> <redump_dc.bin>

Prints: how many discs exist in each, how many share the track-1 CRC32, and for
those how the per-track hashes line up (data tracks vs audio tracks).
"""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dcblob import read_blob  # noqa: E402


def compare(tosec, redump):
    common = [k for k in redump if k in tosec]
    stats = Counter()
    data_size_delta = Counter()
    for k in common:
        rt = {t["track"]: t for t in redump[k]["tracks"]}
        tt = {t["track"]: t for t in tosec[k]["tracks"]}
        if set(rt) != set(tt):
            stats["track_count_diff"] += 1
            continue
        data_diff = any(rt[n]["crc32"] != tt[n]["crc32"] or rt[n]["size"] != tt[n]["size"]
                        for n in rt if tt[n]["is_data"])
        audio_diff = any(rt[n]["crc32"] != tt[n]["crc32"] or rt[n]["size"] != tt[n]["size"]
                         for n in rt if not tt[n]["is_data"])
        if not data_diff and not audio_diff:
            stats["identical"] += 1
        elif data_diff and not audio_diff:
            stats["data_only_diff"] += 1
        elif audio_diff and not data_diff:
            stats["audio_only_diff"] += 1
        else:
            stats["both_diff"] += 1
        for n in rt:
            if tt[n]["is_data"] and rt[n]["size"] != tt[n]["size"]:
                delta = (rt[n]["size"] - tt[n]["size"]) // 2352
                data_size_delta[delta] += 1
    return {"tosec": len(tosec), "redump": len(redump), "common_t1": len(common),
            "stats": stats, "data_size_delta_sectors": data_size_delta}


if __name__ == "__main__":
    r = compare(read_blob(sys.argv[1]), read_blob(sys.argv[2]))
    print(f"tosec entries : {r['tosec']}")
    print(f"redump entries: {r['redump']}")
    print(f"common track-1 CRC32: {r['common_t1']}")
    for k, v in r["stats"].most_common():
        print(f"  {k}: {v}")
    print("data track size delta (sectors, redump - tosec):",
          dict(r["data_size_delta_sectors"].most_common(6)))
