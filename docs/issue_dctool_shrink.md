## Summary

`dctool gdi shrink` silently drops file data when the disc's files do not live in the last track. It assumes every file is at or beyond the last track's LBA and treats everything between the end of the TOC and that LBA as padding.

## Repro

Disc: Bust-A-Move 4 (US), product `T-8117N`, 26 tracks, 1.19 GB.

Original `disc.gdi` (relevant lines):

```
3 45000 4 2352 track03.bin 0      (765,630,096 bytes = 325,523 sectors, LBA 45000..370522)
26 548106 4 2352 track26.bin 0    (2,455,488 bytes = 1,044 sectors)
```

ISO9660 root directory of the original (parsed from track03):

```
0GDTEX.PVR;1   ext=334180  size=131104
0WINCEOS.BIN;1 ext=548106  size=1830912
IMAGE/         ext=45021   (566 files, LBA 334245..351150)
WAVE/          ext=45035   (750 files, LBA 351176..358976)
WINCE/         ext=45053   (97 files, LBA 358981..370361; BM4.EXE at 359175)
```

So the game files are in track03 (LBA 334180..370361); the last track only holds `0WINCEOS.BIN`.

Command:

```
dctool gdi shrink 07/disc.gdi out/ --json
```

Result reported by dctool:

```
first_file_sector = 548106
last_toc_sector   = 45056
```

Output GDI:

```
3 45000 4 2048 track03.iso 0     (114,688 bytes = 56 sectors -> LBA 45000..45055)
26 548106 4 2048 track26.iso 0   (2,138,112 bytes = 1,044 sectors)
```

The ISO9660 directory in the shrunk `track03.iso` still points to the original LBAs (`0GDTEX.PVR` ext=334180, `BM4.EXE` ext=359175), but no data track covers LBA 45056..370672 anymore (the audio tracks start at 370673). All of IMAGE/, WAVE/ and WINCE/ are gone.

## Symptom in an emulator

Booting the shrunk GDI in Flycast (standalone, current master) reaches the Windows CE splash and then hangs:

```
[GDROM] Sector Read miss FAD: 45206..45210
[GDROM] Sector Read miss FAD: 359325..359332
```

The original GDI boots to the title/loading screen with no read misses.

## Cause

`src/gdi_shrink.cpp`:

```cpp
const uint64_t last_track_lba = static_cast<uint64_t>(itracks.back().lba);
int64_t cursor = static_cast<int64_t>(files.size()) - 1;
uint64_t first_file_sector = files[cursor]->record.ex_loc;
while (first_file_sector < last_track_lba) {
  --cursor;
  ...
  first_file_sector = files[cursor]->record.ex_loc;
}
```

This picks the lowest-LBA file that is still `>= last_track_lba` (here `0WINCEOS.BIN` at 548106) and then writes only `[last_toc_sector, first_file_sector)` for track03 and `[first_file_sector, end)` for the last track. Any file located between the TOC and the last track's LBA is discarded.

## Suggested fix

Instead of anchoring on the last track's LBA, find the widest run of *blank* sectors between the end of the directory structures and the first occupied sector (or verify that every sector in the dropped range is blank before dropping it). The GDI Shrink implementation in GD MENU Card Manager (`GdiShrinker.FindWidestBlankRun`) does exactly that: it scans for blank runs and only removes the widest one, then verifies the last file after writing. That implementation shrinks the same disc to 819 MB (it moves track26 to LBA 334180, the first file) and the result boots to the title screen in Flycast — it logs 5 read misses at FAD 45206..45210 (blank sectors 45056..45060 that the game probes), but the game continues normally.

## Environment

- dctool 2.1.0, linux-x64 release binary
- Disc: Bust-A-Move 4 (US, T-8117N), 26 tracks, 1.19 GB
