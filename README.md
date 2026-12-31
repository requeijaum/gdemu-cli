# gdemu-cli

Headless command-line suite for **GDEMU SD cards** running the
[openMenu Virtual Folder Bundle](https://github.com/DerekPascarella/openMenu-Virtual-Folder-Bundle)
by Derek Pascarella (ateam) — inspect, verify, shrink, update, add/remove games,
manage artwork and menu options, back up and boot-test, all without the GUI.

```
gdemu_card.py  →  the CLI (Python 3, stdlib only)
gdishrink.py   →  pure-Python port of the bundle's GdiShrinker (GDI shrink)
cli/GdmCli     →  headless C# wrapper around GDMENUCardManager.Core.dll
tools/         →  dcblob.py (TOSEC/Redump hash blobs), compare_dbs.py,
                  add_boxart.py (append new BOX/ICON entries), mds2cue.py (.mds/.mdf → cue/bin),
                  dctool/ (reference copy of OpenROMs/dctool, see "Why not dctool")
scripts/       →  backup_7z.sh, flycast_boot_test.sh, shrink_pipeline.py, patch_ipbin.py,
                  measure_candidates.py, fetch_candidates.py, verify_card_integrity.py
docs/          →  upstream issue write-up for the dctool shrink bug
```

## Why

The bundle ships a great Avalonia GUI, but on Linux its drive list stays empty
(it filters on `DriveFormat == "msdos"` while vfat mounts report `vfat`), and
anything scripted — shrinking 50 discs, rebuilding the menu, checking covers —
is painful by hand. This suite drives the **same Core library** the GUI uses,
headless, plus a pure-Python shrinker that is byte-identical to the official one.

## Features

| Area | What you get |
|------|--------------|
| Card audit | `inspect` (sizes, sidecars, shrink/blacklist status), `verify` (sidecars, track files present and sized, `(serial, disc)` duplicates, `DISCLIST.TXT`), `covers` (BOX.DAT / ICON.DAT presence and non-blank check) |
| GDI Shrink | `shrink` — pure-Python port of `GdiShrinker.cs`, blacklist-aware, dry-run by default, verifies the last file after writing |
| Menu build | `update` — rebuilds the openMenu (or gdMenu) image, `OPENMENU.INI`, `DISCLIST.TXT/XLSX`, `GDEMU.ini` through the bundle's own `Manager.Save()` |
| Conversion | `convert <cue\|dir>` — Redump GD-ROM CUE/BIN → GDI folder without touching a card (same `GdiConverter` the card manager uses); `--shrink --verify` shrinks and boot-tests it on the spot |
| Library | `add` (folders, `.gdi`, `.cdi`, Redump `.cue/.bin`, `.zip/.rar/.7z`; `--shrink` shrinks while copying), `remove`, `rename` (from IP.BIN / folder / file / TOSEC-stripped), `sort`, `scan-metadata`, `migrate-discdb` |
| Patches | `patch --vga/--vga-existing/--region/--region-existing` (VGA + region-free patches), `--conversion-format ccd\|cdi` for audio-CD/VCD/PS1 conversions |
| Artwork | `art --export <dir>` / `art --import <dir>` (BOX.DAT / META.DAT entries, PNG) |
| Folder art | `folder-art list`, `folder-art set <path> <png>`, `folder-art delete <path>` (openMenu Folders view, `FOLDRART.DAT` / `FOLDRART.MAP`) |
| Menu options | `menu --style folders\|scroll\|grid3\|linedesc --theme <id> --bgm <file> --no-bgm --serial-warning`, `themes [--style …]` |
| Validation | `boot-test` — boots a disc image headless in Flycast (Xvfb) and saves a screenshot + log |
| Safety | `backup` — per-folder 7z archives, skips existing ones |

## Requirements

- Python 3.10+ (stdlib only — no pip installs)
- `7z` (p7zip) for archives and backups
- .NET SDK 10 for `GdmCli` (needed for `update`/`add`/`remove`/`rename`/`sort`/`art`/`menu`/`patch`/`migrate-discdb`/`themes`/`folder-art`/`convert`)
- The bundle: `GDMENUCardManager.v<ver>-ateam-linux-x64.tar.gz` from the
  [releases page](https://github.com/DerekPascarella/openMenu-Virtual-Folder-Bundle/releases)
  (provides `GDMENUCardManager.Core.dll`, `GdmCli` host, `gdishrink_blacklist.txt`, `gamedb.json`)
- Optional: Flycast + `xvfb-run` + ImageMagick `import` for `boot-test`

## Install

```bash
git clone https://github.com/requeijaum/gdemu-cli.git
cd gdemu-cli

# 1. bundle (Core DLL + data files)
mkdir -p ~/gdemu/bundle && cd ~/gdemu/bundle
curl -LO https://github.com/DerekPascarella/openMenu-Virtual-Folder-Bundle/releases/download/1.7.4-ateam/GDMENUCardManager.v1.7.4-ateam-linux-x64.tar.gz
tar xzf GDMENUCardManager.v1.7.4-ateam-linux-x64.tar.gz

# 2. build the headless host into the bundle folder
cd - && dotnet build -c Release cli/GdmCli/GdmCli.csproj -p:AppDir=$HOME/gdemu/bundle/GDMENUCardManager.v1.7.4-ateam-linux-x64

# 3. point the CLI at it
export GDEMU_APP_DIR=$HOME/gdemu/bundle/GDMENUCardManager.v1.7.4-ateam-linux-x64
export GDEMU_DOTNET=dotnet
```

## Quick start

```bash
# what is on the card?
./gdemu_card.py inspect /media/$USER/C48A-DA87

# sanity checks + cover art audit
./gdemu_card.py verify  /media/$USER/C48A-DA87
./gdemu_card.py covers  /media/$USER/C48A-DA87

# back up every folder to 7z (parallel, resumable)
./scripts/backup_7z.sh /media/$USER/C48A-DA87 /mnt/ssd/backup_7z

# shrink (dry-run first, then apply)
./gdemu_card.py shrink /media/$USER/C48A-DA87
./gdemu_card.py shrink /media/$USER/C48A-DA87 --apply --only 02,05,09

# rebuild the openMenu image + metadata
./gdemu_card.py update /media/$USER/C48A-DA87

# add a game, rename everything from IP.BIN, sort, save
./gdemu_card.py add    /media/$USER/C48A-DA87 ~/dumps/NewGame/
./gdemu_card.py rename /media/$USER/C48A-DA87 ip
./gdemu_card.py sort   /media/$USER/C48A-DA87

# artwork and menu options
./gdemu_card.py art  /media/$USER/C48A-DA87 --export ~/art
./gdemu_card.py menu /media/$USER/C48A-DA87 --style grid3 --theme DEFAULT

# does the shrunk disc boot?
./gdemu_card.py boot-test /mnt/ssd/work/shrink_02/disc.gdi --seconds 45
```

## Commands

| Command | Description |
|---------|-------------|
| `inspect <card> [--json]` | List folders, sidecars, sizes, shrink/blacklist flags |
| `verify <card>` | Sidecars present, track files exist and match the GDI, `(serial, disc)` duplicates, names in `DISCLIST.TXT` |
| `covers <card>` | Parse `BOX.DAT`/`ICON.DAT` inside the menu image; every game present and non-blank |
| `shrink <card> [--apply] [--force] [--only 02,05]` | Shrink GDIs with the Python `GdiShrinker` port (dry-run by default) |
| `update <card> [--menu openmenu\|gdmenu] [--shrink] [--list] [flags…]` | Rebuild the menu image + metadata via `GdmCli` |
| `add <card> <path>… [--shrink]` | Add games (folders, `.gdi`, `.cdi`, Redump `.cue/.bin`, `.zip/.rar/.7z`); a Redump GD-ROM `.cue` is converted to GDI on save, `--shrink` shrinks new GDIs while copying. A wrapper folder holding a single image subfolder is resolved automatically (GdmCli only reads files directly inside the folder it is given) |
| `convert <cue\|dir> [--out D] [--force] [--shrink] [--verify] [--verify-seconds N]` | Redump GD-ROM CUE/BIN → GDI folder (no card involved); `--shrink` shrinks in place, `--verify` boot-tests the shrunk image in Flycast first. Needs a `GdmCli` built from this repo (`--convert-cue`; a plain bundle host rejects it with `unknown option`) |
| `remove <card> <n,n,…>` | Remove items by SD number |
| `rename <card> <ip\|folder\|file\|tosec> [paths…]` | Rename titles from IP.BIN, folder name or file name; `tosec` strips TOSEC tags from the folder name of items added in the same run (pass paths to add them first) |
| `sort <card>` | Sort the list |
| `identity <card> <n> --serial S --title T [--dry-run]` | Rewrite the IP.BIN product number/title of one folder (GDI or CDI) and its `DISCDB.JSON` entry, so the art lookup and `DISCLIST.TXT` name match; run `update` afterwards |
| `patch <card> [--vga] [--vga-existing] [--region] [--region-existing]` | Apply VGA / region-free patches |
| `migrate-discdb <card>` | Create `DISCDB.JSON` on the card (one-time migration) |
| `themes <card> [--style …]` | List available themes for the menu style |
| `folder-art <card> list` / `set <path> <png>` / `delete <path>` | Manage openMenu Folders-view artwork |
| `art <card> --export <dir>` / `--import <dir> [--overwrite]` | Export/import artwork PNGs |
| `menu <card> [--style …] [--theme …] [--bgm file] [--no-bgm] [--serial-warning]` | openMenu `DEFAULTS.INI` / `BGM.ADP` options |
| `boot-test <disc.gdi> [--seconds N] [--shot file]` | Headless Flycast boot test + screenshot |
| `psdb <serial>` | Look a serial up in the bundle's PlayStation `gamedb.json` |
| `backup <card> <dst>` | 7z each folder to `<dst>` |
| `identify <card\|folder\|.gdi\|.cue>…` | Hash the tracks (CRC32 + MD5) and look the disc up in the TOSEC and Redump hash blobs |

`update` passes any unknown flag straight to `GdmCli` (`--fat-sort`, `--no-blacklist`,
`--no-lock-check`, `--shrink-new`, `--scan-metadata`, `--export-art`, …).

## Hash blobs (TOSEC / Redump)

Two small binary indexes (format `UDPT`, see `tools/dcblob.py`) hold per-track CRC32/MD5/size:

- `tosec_dc.bin` ships with the bundle: 1538 TOSEC Dreamcast entries. The bundle uses it
  while converting a Redump GD-ROM `.cue` to rebuild the TOSEC-byte-exact GDI tracks
  (`RedumpReconstructor`: pregap/leadout offsets). Its data tracks usually match Redump,
  the audio tracks do not — a Redump CUE converted by `convert` therefore hashes EXACT
  against TOSEC, not against Redump.
- `redump_dc.bin` is built from the Redump Logiqx DAT (1336 discs from 2020-07-11):

```bash
python3 tools/dcblob.py build-redump <Sega - Dreamcast - Datfile.dat> "$GDEMU_WORK/dats/redump_dc.bin" \
        "$GDEMU_APP_DIR/tosec_dc.bin"
```

`python3 tools/compare_dbs.py <tosec_dc.bin> <redump_dc.bin>` prints the dataset
comparison (common track-1 CRC32 keys, how many differ only in audio, data-track size
deltas in sectors).

`identify` prints, per track set, the entry name and `EXACT` or `<matched>/<total>`
with the first diverging tracks (`t2 1589952/1237152` = my size / DAT size).
Shrunk GDIs are skipped: their data tracks are 2048-byte sectors and cannot match the
2352-byte DAT hashes. `identify` accepts a card, a folder, a `disc.gdi` or a `.cue`.

## GDI Shrink — what it does and what to watch for

A GD-ROM dump stores the game files at high LBAs and pads everything before them
with empty sectors. `GdiShrinker` rewrites the disc without that padding:

1. walks the ISO9660 tree to find the first file and the end of the directory structures;
2. scans for the **widest run of blank sectors** between them;
3. writes `track03.iso` (2048-byte sectors) up to the blank run and moves the last
   data track to the first file's LBA — file LBAs never change, so the filesystem stays valid;
4. converts data tracks to 2048 bytes/sector, keeps audio tracks at 2352, replaces the
   low-density area with a minimal stub;
5. reads the highest-LBA file back and compares it with the original.

`gdishrink.py` is a line-by-line port of `GdiShrinker.cs` and produces byte-identical
output (same GDI, same track MD5s) — verified against `GdmCli --shrink` on
Bust-A-Move 4 (1.19 GB → 819 MB) and Aerowings 2 (1.2 GB → 668 MB).

**Blacklist.** `gdishrink_blacklist.txt` (shipped with the bundle) lists discs that must
not be shrunk. Matching normalizes the serial (uppercase, alphanumeric, max 10) and
accepts a version suffix (`T40509D50` matches `T40509D`). `--force` overrides it.

**Why not dctool.** `dctool gdi shrink` (OpenROMs/dctool 2.1.0) anchors on the last
track's LBA and assumes every file lives at or after it. On discs whose files sit in
track03 (e.g. WinCE titles with a small `0WINCEOS.BIN` in the last track) it drops real
file data: Flycast hangs at the WinCE splash with `GDROM Sector Read miss`. Upstream
issue: <https://github.com/OpenROMs/dctool/issues/1>. `tools/dctool/` keeps the binary
for reference only; the CLI never calls it.

**After shrinking**, boot-test in Flycast. Read misses on *blank* sectors (FAD = LBA+150)
are tolerated by the game; misses on sectors that held data mean the shrink is broken.

## Card integrity (structural + hash manifest)

`scripts/verify_card_integrity.py <card>` walks every numbered folder (the openMenu
folder 01 is skipped) and checks:

- `disc.gdi` present (or a `.cdi` for CDI-based folders);
- every track file referenced by the GDI exists and is sector aligned;
- **LBA continuity**: `next.lba == lba + sectors` for consecutive tracks;
- size sanity: `track size == sectors * sector_size`;
- sha256 of every track file, written to a TSV manifest (`--manifest FILE`) so a later
  run can prove the card was not modified (`--no-hash` skips the slow part).

Handy after a long `add`/`update` or a card that was yanked mid-write, and to compare
two cards folder by folder.

## Bulk candidate workflow

`scripts/measure_candidates.py` and `scripts/fetch_candidates.py` drive a candidates
CSV (`titulo,status,redump_7z`, status `candidato`):

- `measure_candidates.py` pulls each `.7z` from a remote share, converts CUE/BIN → GDI
  with `convert --shrink` and records the **real shrunk size** in a TSV — use it to plan
  what fits before copying anything to the card (a Redump archive size says nothing
  about the shrunk GDI size).
- `fetch_candidates.py` does the same plus a Flycast boot-test (`--verify-seconds`) and
  batches the results into a single `gdemu_card.py add`, because the card save (vfat
  directory work over USB2) takes minutes; it stops when free space drops below
  `--min-free-gb`. Both scripts are resumable through a state TSV.

## Serial, title and cover art (IP.BIN identity)

openMenu looks the cover art up by **serial** (the normalized product number) and shows
the **title** from `DISCLIST.TXT`. Both come from the disc's IP.BIN:

- `0x40` product number, 16 bytes = 10-char product space-padded + `Vx.xxx`
- `0x80` title, 128 bytes space padded
- the IP.BIN sits at offset 0 of the data track at LBA 45000 (`track03.iso` / `track3.bin`)
  and also at offset 0 of the low-density `track01` — patch both.

GdmCli re-derives `name.txt` / `serial.txt` from the **IP.BIN** (or from the card's
`DISCDB.JSON` cache when the folder has an entry) on every add/save. Editing only the
sidecar text files is therefore reverted by the next `update`. To give a prototype a
serial/title that matches an art entry:

1. patch the IP.BIN: `product.ljust(10) + old[10:16]` at `0x40`, `title.encode().ljust(0x80, b' ')`
   at `0x80`;
2. write the same `name` / `serial` into the `DISCDB.JSON` entry of that folder;
3. run `update <card>` and confirm with `inspect <card>` + `covers <card>`.

**CDI images carry two `SEGA SEGAKATANA` blocks** (e.g. offsets 1413512 and 1450896).
Patch **only the first one**: rewriting the second breaks the boot (Flycast logs
`REIOS: Boot file '1ST_READ.BIN    ' not found` and floods ~260k `Sector Read miss` with
absurd FADs like `0x20202020`, the space-filled area). A few CDIs only have the block
deep in the file (Agartha E3: 49457880) — scan past the first 8 MB when needed, reading
the head window instead of byte-scanning a 900 MB file on a slow card reader.
Always `boot-test` the patched image (`read misses: 0`).

Saves: the product code stored in the VMU save directory comes from the IP.BIN too, and
USB4Maple backup files are named after the card serial — a custom serial means new saves
carry that serial. Changing the serial of a title that already has saves renames the
backup files, so keep the original serial for retail games.

`scripts/patch_ipbin.py` automates the whole thing (GDI folder or `.cdi`, dry-run
supported); `gdemu_card.py identity <card> <n> --serial S --title T` is the same code as
a subcommand and also rewrites the `DISCDB.JSON` entry:

```bash
scripts/patch_ipbin.py <card>/04 --serial SONICR --title "SONIC R" \
        --discdb <card> --folder 04
gdemu_card.py update <card>
gdemu_card.py inspect <card> && gdemu_card.py covers <card>
```

For a CDI it finds every `SEGA SEGAKATANA` block, patches the first and warns about the
rest; `--discdb/--folder` also rewrites the `DISCDB.JSON` entry so the next `update`
keeps the new name/serial.

## Adding cover art for serials that are not in the bundle DATs

`art --import` only updates entries whose serial already exists. To append a **new**
entry to `BOX.DAT`/`ICON.DAT` inside the bundle's `tools/openMenu/menu_data/`:

```bash
tools/add_boxart.py <bundle>/tools/openMenu/menu_data SONICR:sonicr.png AGARTHA:agartha.png
gdemu_card.py update <card>          # rebuild the menu image from the patched DATs
```

The PNG must be 256x256; `add_boxart.py` encodes the 256 px box and the 128 px icon as
twiddled RGB565 PVRs, backs up both DATs first (`$GDEMU_DAT_BACKUP` or
`./dat_backup/<timestamp>/`) and decodes each entry back to report the mean pixel error.
Needs numpy + Pillow (not stdlib).

## Card layout (openMenu Virtual Folder Bundle)

```
01/            openMenu image (disc.gdi + tracks)
02..NN/        games: disc.gdi + trackNN.bin/.raw/.iso + sidecars
               name.txt serial.txt disc.txt type.txt region.txt vga.txt
               version.txt date.txt folder.txt
DISCLIST.TXT   generated index
GDEMU.ini      GDEMU config
```

- Multi-disc games share `serial.txt`; `disc.txt` is `1/2`, `2/2` — never treat equal
  serials as duplicates, key on `(serial, disc)`.
- Cover art lives inside the menu image (`BOX.DAT`, `ICON.DAT`, `META.DAT` at the ISO9660
  root), not in the game folders.
- The card is usually ~100% full: shrink (or delete) before rebuilding the menu, the new
  openMenu image is ~237 MB.

## Environment variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `GDEMU_APP_DIR` | `/media/$USER/SSD500/gdemu_card_update-2027/app/GDMENUCardManager.v1.7.4-ateam-linux-x64` | Bundle folder with `GDMENUCardManager.Core.dll`, `GdmCli.dll`, `gdishrink_blacklist.txt` |
| `GDEMU_DOTNET` | `dotnet` | dotnet executable |
| `GDEMU_WORK` | `$TMPDIR/gdemu-cli` | Scratch folder for shrink/update temp files |
| `GDEMU_REDUMP_BLOB` | `$GDEMU_WORK/dats/redump_dc.bin` | Redump hash index used by `identify` (built with `tools/dcblob.py build-redump`) |
| `FLYCAST` | `/media/$USER/SSD500/vf_data/flycast/build/flycast` | Flycast binary for `boot-test` |
| `FLYCAST_CONFIG_DIR` | – | Sets `XDG_CONFIG_HOME` for Flycast (BIOS path lives in `emu.cfg`) |
| `GDMCLI_7Z` | `7z` | 7z binary used by `GdmCli` for archives |

## Development

```bash
# rebuild the headless host after editing cli/GdmCli/Program.cs
dotnet build -c Release cli/GdmCli/GdmCli.csproj -p:AppDir=$GDEMU_APP_DIR

# run the shrinker standalone
python3 gdishrink.py /path/to/disc.gdi /path/to/out
```

Pitfalls worth knowing (they cost us hours):

- `Manager.LoadItemsFromCard()` resets `Manager.MenuKindSelected` to `None`; set it
  **after** the load or `Save()` throws `Menu not selected on Settings`.
- `Save()` renumbers folders (a lone `07` becomes `02`) — never assume folder numbers
  survive a save when testing on a copy.
- The GUI's drive list is empty on Linux (`DriveFormat == "msdos"` vs `vfat`); that is
  why this CLI exists.
- `dctool`'s `-o` switch takes no space (`-otestcard`), and its shrink is unsafe (above).
- GdmCli `add` only looks at the files **directly inside** the folder it is given: hand it
  a wrapper folder that contains a single `… GDI/` subfolder and it fails with the cryptic
  `Cant't read data from file`. `add` now descends into such a wrapper automatically.
- Sidecar edits (`name.txt`/`serial.txt`) are overwritten by the next `update` — patch the
  IP.BIN and the card's `DISCDB.JSON` instead (see "Serial, title and cover art").
- An interrupted `update` leaves `GDMCM_SAVE/import-<guid>` on the card; the next run asks
  to discard it (answer yes) and then saves normally. A successful save leaves no
  `GDMCM_SAVE` folder behind.

## English translation patches (.dcp)

Most Dreamcast fan translations (Derek Pascarella / ateaM and friends) ship a **`.dcp`**
file for [Universal Dreamcast Patcher](https://github.com/DerekPascarella/UniversalDreamcastPatcher)
(GPL-3.0). A `.dcp` is a plain **ZIP**:

| entry | meaning |
|-------|---------|
| `<path>.xdelta` | VCDIFF delta against a file already on the disc (decode with `xdelta3 -d -s <orig>`) |
| `<path>` | whole replacement file, or a **new** file to add to the disc |
| `bootsector/IP.BIN` | 32 KiB boot sector that replaces the disc's IP.BIN |

`scripts/patch_dcp.py` applies them without the .NET tool, in two modes:

```bash
# in-place: only IP.BIN, xdeltas whose output keeps the original size, and
# whole files that already exist with the same size (no filesystem rebuild)
scripts/patch_dcp.py <card>/65 patch.dcp <out_dir> [--dry-run]

# rebuild: extract the ISO9660 tree, overlay the whole DCP, remaster with
# mkisofs -C 0,45000 (needed when the DCP adds files or changes sizes)
scripts/patch_dcp.py <card>/04 patch.dcp <out_dir> --rebuild
```

- In-place mode reports `needs rebuild` (exit code 2) for every entry it cannot
  fit — that is the signal to rerun with `--rebuild`.
- **Do not shrink a `--rebuild` output**: `gdishrink` only understands the Redump layout
  (small TOC track at LBA 45000 + a separate game data track); the rebuilt single-data-track
  GDI comes out already small (CvS2 237 MB, VC2 462 MB, Trizeal 202 MB) and shrinking it
  produces `read misses` (1166 / 524 in Flycast). In-place patched GDIs keep the Redump
  layout and can be shrunk normally (Triggerheart 192 MB, 0 misses).
- `--rebuild` keeps the low-density track(s) and the audio tracks of the source GDI
  (audio LBAs shifted by the size delta of the data track), writes the new data
  track at LBA 45000 (`track03.iso`, 2048 B sectors) and puts the IP.BIN in its
  first 16 sectors.
- Verification: `xdelta3 -d` checks the source length and the Adler32 of the output
  window, so a decoded file is self-verified; the patch READMEs also publish the MD5
  of the final `track03.bin` for the `.xdelta` GDI route (only reproducible on the
  original unshrunk Redump/TOSEC track). Always finish with `boot-test`
  (`read misses: 0`).
- Measured on a 50 GB card: Triggerheart Exelica = 2 xdeltas + IP.BIN (in-place, OK),
  Trizeal = 2 xdeltas + IP.BIN + new `0GDTEX.PVR` (needs rebuild), Capcom vs SNK 2 =
  30 xdeltas + 59 new files, Virtua Cop 2 (WinCE) = 12 xdeltas + 278 new files (both
  rebuild, `mkisofs -iso-level 2 -C 0,45000`, booted in Flycast with `read misses: 0`;
  the WinCE title needs ~90 s to reach the ranking screen).

## Other image formats (MIL-CD, MDS/MDF, CloneCD)

`convert`/`add` handle GD-ROM Redump CUE/BIN (a `HIGH-DENSITY AREA` session) and plain
`.gdi`/`.cdi`. Everything else needs one extra step:

| source | route |
|--------|-------|
| `.gdi` / `.cdi` | `add` directly |
| GD-ROM Redump `.cue`/`.bin` | `gdemu_card.py convert <cue> --out <dir>` (GdmCli `--convert-cue`) |
| MIL-CD Redump `.cue`/`.bin` | `redump2cdi --cue x.cue --cdi x.cdi`, then `add` the `.cdi` (`convert` refuses: no `HIGH-DENSITY AREA`) |
| Alcohol `.mds`/`.mdf` | `tools/mds2cue.py x.mds <outdir> "<Base Name>"` → Redump-style cue/bin → `redump2cdi` |
| CloneCD `.ccd`/`.img`/`.sub` | not solved — use the MIL-CD cue version when one exists |

- `redump2cdi` (darc, dreamcast.wiki): https://github.com/darcagn/redump2cdi — `--cue in.cue
  --cdi out.cdi` (`-u` allows unsupported cue commands). Ghost Blade (USA) (Unl) (Rerelease)
  cue/bin → CDI 788 MB in 4 s; Cave Story NXDC `.mds`/`.mdf` → `mds2cue.py` → `redump2cdi`
  → CDI 752 MB in 8 s (boots in Flycast to the NXEngine title screen).
- `tools/mds2cue.py` needs `mds info` from pacnpal/mds (static musl build); `mds convert`
  refuses multi-session images, hence the splitter. Set `GDEMU_MDS` if the binary is not
  in `PATH` or `~/work8/tools/mds/mds`.

## Not covered (GUI-only)

- **App self-update** (`UpdateWizardWindow` / `UpdateManager`): downloads a new bundle
  release from GitHub and overlays the app folder, optionally preserving DATs, themes,
  cheats and settings. The card-side part (rebuilding the openMenu image) is covered by
  `update`; the app-side self-update is not.
- **CHD and CD-ROM conversions**: `convert` covers Redump **GD-ROM** CUE/BIN → GDI (the
  same `GdiConverter` the card manager uses). `ChdConverter`, `Redump2CdiConverter`,
  `Cue2CdiConverter` and `Cue2CcdConverter` (CHD input, CD-ROM/audio-CD/VCD/PS1 → CDI or
  CCD) are only reachable through `add`/`update` (`--conversion-format ccd|cdi` picks the
  target). A CD-ROM `.cue` is still converted to CDI automatically when added.

## Credits

- [Derek Pascarella (ateam)](https://github.com/DerekPascarella) — openMenu Virtual Folder
  Bundle, GD MENU Card Manager, `GdiShrinker` (the algorithm this port follows).
- [OpenROMs/dctool](https://github.com/OpenROMs/dctool) — reference shrinker (bug reported
  upstream, see `docs/issue_dctool_shrink.md`).
- Flycast, openMenu, GDEMU community.

## License

[CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/) — see [LICENSE](LICENSE).
`tools/dctool/` keeps its own license (see `tools/dctool/LICENSE`).
