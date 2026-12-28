using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading.Tasks;
using GDMENUCardManager.Core;
using GDMENUCardManager.Core.Interface;
using GDMENUCardManager.Core.MenuOptions;

namespace GdmCli
{
    // Headless implementation of the GUI dependency manager: every dialog is
    // answered automatically and logged, so Manager.Save() can run unattended.
    sealed class CliDeps : IDependencyManager
    {
        public bool Verbose = true;
        void Log(string s) { if (Verbose) Console.Error.WriteLine("[dep] " + s); }

        public ValueTask<GdItem[]> GdiShrinkWindowShowDialog(IEnumerable<GdItem> items, string title = null)
        {
            var arr = items.ToArray();
            Log($"GdiShrinkWindowShowDialog({arr.Length} items, '{title}') -> accept all");
            return new ValueTask<GdItem[]>(arr);
        }

        public IProgressWindow CreateAndShowProgressWindow() => new CliProgress();

        public ValueTask<bool> ShowYesNoDialog(string caption, string text)
        {
            Log($"ShowYesNoDialog('{caption}', '{text}') -> yes");
            return new ValueTask<bool>(true);
        }

        public ValueTask ShowWarningDialog(string caption, string text)
        {
            Log($"WARNING '{caption}': {text}");
            return ValueTask.CompletedTask;
        }

        public ValueTask<bool> ShowLockedFilesDialog(Dictionary<string, string> lockedFiles)
        {
            Log("ShowLockedFilesDialog: " + string.Join("; ", lockedFiles.Select(k => k.Key + "=" + k.Value)));
            return new ValueTask<bool>(false);
        }

        public ValueTask<bool> ShowSpaceWarningDialog(SpaceCheckResult spaceCheck)
        {
            Log($"ShowSpaceWarningDialog: avail={spaceCheck.AvailableSpace} need={spaceCheck.TotalNeeded} shortfall={spaceCheck.Shortfall} -> proceed");
            return new ValueTask<bool>(true);
        }

        public ValueTask ShowDiskFullError(string message, string incompleteFolderPath)
        {
            Log($"DISK FULL: {message} ({incompleteFolderPath})");
            return ValueTask.CompletedTask;
        }

        public ValueTask ShowSerialTranslationDialog(IEnumerable<GdItem> translatedItems)
        {
            Log("Serial translations: " + string.Join(", ", translatedItems.Select(i => i.Name + ":" + i.ProductNumber)));
            return ValueTask.CompletedTask;
        }

        public ValueTask<bool> ShowGdemuTypeDialog()
        {
            Log("ShowGdemuTypeDialog -> authentic");
            return new ValueTask<bool>(true);
        }

        public ValueTask<bool> ShowConfigReadOnlyDialog(string configPath, string error)
        {
            Log($"ShowConfigReadOnlyDialog({configPath}): {error} -> proceed without saving settings");
            return new ValueTask<bool>(true);
        }

        public ValueTask<ArchiveAddMode> ShowArchiveAddModeDialog(int compressedInputCount)
        {
            Log($"ShowArchiveAddModeDialog({compressedInputCount} archives) -> ParseNow");
            return new ValueTask<ArchiveAddMode>(ArchiveAddMode.ParseNow);
        }

        // ---- archive support through the 7z CLI -------------------------
        static string SevenZip => Environment.GetEnvironmentVariable("GDMCLI_7Z") ?? "7z";

        static (int code, string stdout, string stderr) Run7z(string args, bool captureStdout = true)
        {
            var psi = new ProcessStartInfo(SevenZip, args)
            {
                RedirectStandardOutput = captureStdout,
                RedirectStandardError = true,
                UseShellExecute = false,
            };
            using var p = Process.Start(psi);
            var errTask = p.StandardError.ReadToEndAsync();
            string output = captureStdout ? p.StandardOutput.ReadToEnd() : "";
            p.WaitForExit();
            return (p.ExitCode, output, errTask.Result);
        }

        static string Q(string s) => "\"" + s.Replace("\"", "\\\"") + "\"";

        public void ExtractArchive(string archivePath, string extractTo)
        {
            Directory.CreateDirectory(extractTo);
            var (code, _, err) = Run7z($"x -y -bso0 -bsp0 -o{Q(extractTo)} {Q(archivePath)}", false);
            if (code != 0) throw new IOException($"7z failed ({code}): {err.Trim()}");
        }

        public string ExtractArchiveForEntry(string archivePath, string extractTo, ArchiveEntryInfo selectedEntry)
        {
            Directory.CreateDirectory(extractTo);
            var (code, _, err) = Run7z($"e -y -bso0 -bsp0 -o{Q(extractTo)} {Q(archivePath)} {Q(selectedEntry.FullName)}", false);
            if (code != 0) throw new IOException($"7z failed ({code}): {err.Trim()}");
            return Path.Combine(extractTo, Path.GetFileName(selectedEntry.FullName));
        }

        public IReadOnlyList<ArchiveEntryInfo> GetArchiveEntries(string archivePath)
        {
            var (code, output, err) = Run7z($"l -slt -ba {Q(archivePath)}");
            if (code != 0) throw new IOException($"7z failed ({code}): {err.Trim()}");
            var list = new List<ArchiveEntryInfo>();
            string path = null;
            long size = 0;
            bool folder = false;
            int ordinal = 0;
            void Flush()
            {
                if (path != null && !folder)
                    list.Add(new ArchiveEntryInfo(ordinal++, path, size));
                path = null; size = 0; folder = false;
            }
            foreach (var raw in output.Split('\n'))
            {
                var line = raw.TrimEnd('\r');
                if (line.Length == 0) { Flush(); continue; }
                if (line.StartsWith("Path = ")) path = line.Substring(7);
                else if (line.StartsWith("Size = ")) long.TryParse(line.Substring(7), out size);
                else if (line.StartsWith("Folder = ")) folder = line.Substring(9).Trim() == "+";
            }
            Flush();
            return list;
        }

        public byte[] ReadArchiveEntryBytes(string archivePath, ArchiveEntryInfo entry, long maxBytes)
        {
            var (code, output, err) = Run7z($"e -so {Q(archivePath)} {Q(entry.FullName)}");
            if (code != 0) throw new IOException($"7z failed ({code}): {err.Trim()}");
            var bytes = Encoding.Latin1.GetBytes(output);
            if (maxBytes > 0 && bytes.Length > maxBytes)
                Array.Resize(ref bytes, (int)maxBytes);
            return bytes;
        }

        sealed class CliProgress : IProgressWindow
        {
            int total, processed;
            string text = "";
            bool closed;
            public void Close() { closed = true; }
            public void AllowClose() { }
            public bool IsInitialized => true;
            public bool IsVisible => !closed;
            public int TotalItems { get => total; set { total = value; Dump(); } }
            public int ProcessedItems { get => processed; set { processed = value; Dump(); } }
            public string TextContent { get => text; set { text = value; Dump(); } }
            public bool IsIndeterminate { get; set; }
            void Dump() { if (Environment.GetEnvironmentVariable("GDMCLI_PROGRESS") == "1") Console.Error.WriteLine($"[prog] {processed}/{total} {text}"); }
        }
    }

    static class Program
    {
        static void Usage()
        {
            Console.WriteLine(@"GdmCli - headless GD MENU Card Manager (openMenu Virtual Folder Bundle)

Usage:
  GdmCli <card-path> [options]

Card / menu:
  --menu <openmenu|gdmenu>   Menu type to write (default: openmenu)
  --temp <dir>               Temp folder (default: $TMPDIR or /tmp)
  --list                     Only load and print the card contents, do not save
  --json                     With --list, print JSON
  --no-lock-check            Disable file/folder lock check
  --fat-sort                 Enable FAT sort

Shrink / patches:
  --shrink                   Shrink existing GDIs (EnableGDIShrinkExisting)
  --shrink-new               Shrink newly added GDIs (EnableGDIShrink)
  --no-blacklist             Ignore gdishrink_blacklist.txt
  --vga-patch                Apply VGA patch to newly added games
  --vga-patch-existing       Apply VGA patch to existing games
  --region-patch             Apply region-free patch to newly added games
  --region-patch-existing    Apply region-free patch to existing games
  --conversion-format <ccd|cdi>  Format for audio-CD/VCD/PS1 conversions (default ccd)

Items:
  --add <path>...            Add games (folders, .gdi, .cdi, .zip/.rar/.7z)
  --remove <n,n,...>         Remove items by SD number (e.g. 07,12)
  --sort                     Sort the list (SortList)
  --rename <ip|folder|file|tosec>
                             Rename titles from IP.BIN, folder name, file name,
                             or (tosec) from the folder name with TOSEC suffixes
                             stripped — only for items added in the same run
  --scan-metadata            Scan IP.BIN metadata for items that need it
  --migrate-discdb           Create DISCDB.JSON on the card (one-time migration)

Artwork (BOX.DAT / ICON.DAT / META.DAT):
  --export-art <dir>         Export artwork to PNG files
  --import-art <dir>         Import BOX.DAT/META.DAT entries from a folder
  --art-overwrite            With --import-art, overwrite existing entries

Folder art (openMenu Folders view, FOLDRART.DAT / FOLDRART.MAP):
  --folder-art list          List folder-art entries (key, path, ok/orphan)
  --folder-art set <path> <png>   Assign a PNG to a folder path (e.g. Games\Action\US)
  --folder-art delete <path> Delete the entry for a folder path

Menu options (openMenu DEFAULTS.INI / BGM.ADP):
  --menu-style <folders|scroll|grid3|linedesc>
  --theme <id>               Theme id (default DEFAULT)
  --list-themes              List available themes for the style and exit
  --bgm <file>               Enable background music from this file
  --no-bgm                   Disable background music
  --serial-warning           Show the serial-on-SD warning

Standalone (no card needed):
  --convert-cue <cue> <outdir>
                             Convert a Redump GD-ROM CUE/BIN to a GDI folder
                             (disc.gdi + track files), same code path the
                             card manager uses when adding a .cue

Other:
  --verbose / --quiet        Print (or silence) dependency-manager dialog calls
");
        }

        // Convert a Redump GD-ROM CUE/BIN dump to a GDI folder without touching a card.
        // Same GdiConverter the card manager uses when a .cue is added to the list.
        static async Task<int> ConvertCueToGdi(string cuePath, string outDir)
        {
            cuePath = Path.GetFullPath(cuePath);
            outDir = Path.GetFullPath(outDir);
            if (!File.Exists(cuePath)) { Console.Error.WriteLine("[convert] cue not found: " + cuePath); return 2; }
            if (!GdiConverter.IsGdRomCue(cuePath))
            {
                Console.Error.WriteLine("[convert] not a GD-ROM CUE/BIN (no HIGH-DENSITY AREA comment): " + cuePath);
                return 3;
            }
            Directory.CreateDirectory(outDir);
            Console.Error.WriteLine($"[convert] {cuePath} -> {outDir}");
            var (ok, msg) = await GdiConverter.ConvertToGdi(cuePath, outDir);
            if (!ok) { Console.Error.WriteLine("[convert] FAILED: " + msg); return 1; }
            Console.Error.WriteLine("[convert] OK " + msg);
            return 0;
        }

        static async Task<int> Main(string[] args)
        {
            if (args.Length == 0 || args[0] is "-h" or "--help") { Usage(); return 0; }

            string card = null, temp = null;
            var menu = MenuKind.openMenu;
            bool listOnly = false, json = false, verbose = true;
            bool shrinkExisting = false, shrinkNew = false, blacklist = true, lockCheck = true, fatSort = false;
            var addPaths = new List<string>();
            var removeNums = new List<int>();
            bool sort = false, scanMetadata = false;
            RenameBy? renameBy = null;
            bool renameTosec = false, migrateDiscDb = false, listThemes = false;
            bool vgaPatch = false, vgaPatchExisting = false, regionPatch = false, regionPatchExisting = false;
            string conversionFormat = null;
            string folderArtCmd = null, folderArtPath = null, folderArtImage = null;
            string exportArt = null, importArt = null;
            bool artOverwrite = false;
            string menuStyle = null, theme = null, bgm = null;
            bool noBgm = false, serialWarning = false;
            string convertCue = null, convertOut = null;

            for (int i = 0; i < args.Length; i++)
            {
                switch (args[i])
                {
                    case "--menu": menu = args[++i].ToLowerInvariant() == "gdmenu" ? MenuKind.gdMenu : MenuKind.openMenu; break;
                    case "--temp": temp = args[++i]; break;
                    case "--shrink": shrinkExisting = true; break;
                    case "--shrink-new": shrinkNew = true; break;
                    case "--no-blacklist": blacklist = false; break;
                    case "--no-lock-check": lockCheck = false; break;
                    case "--fat-sort": fatSort = true; break;
                    case "--list": listOnly = true; break;
                    case "--json": json = true; break;
                    case "--verbose": verbose = true; break;
                    case "--quiet": verbose = false; break;
                    case "--add":
                        while (i + 1 < args.Length && !args[i + 1].StartsWith("--")) addPaths.Add(args[++i]);
                        break;
                    case "--remove":
                        foreach (var part in args[++i].Split(',', StringSplitOptions.RemoveEmptyEntries))
                            if (int.TryParse(part.Trim(), out var n)) removeNums.Add(n);
                        break;
                    case "--sort": sort = true; break;
                    case "--scan-metadata": scanMetadata = true; break;
                    case "--rename":
                        var rv = args[++i].ToLowerInvariant();
                        if (rv == "tosec") renameTosec = true;
                        else renameBy = rv switch
                        {
                            "ip" => RenameBy.Ip,
                            "folder" => RenameBy.Folder,
                            "file" => RenameBy.File,
                            var other => throw new ArgumentException("unknown --rename value: " + other),
                        };
                        break;
                    case "--migrate-discdb": migrateDiscDb = true; break;
                    case "--list-themes": listThemes = true; break;
                    case "--vga-patch": vgaPatch = true; break;
                    case "--vga-patch-existing": vgaPatchExisting = true; break;
                    case "--region-patch": regionPatch = true; break;
                    case "--region-patch-existing": regionPatchExisting = true; break;
                    case "--conversion-format": conversionFormat = args[++i].ToLowerInvariant(); break;
                    case "--folder-art":
                        folderArtCmd = args[++i].ToLowerInvariant();
                        if (folderArtCmd == "set") { folderArtPath = args[++i]; folderArtImage = args[++i]; }
                        else if (folderArtCmd == "delete") folderArtPath = args[++i];
                        else if (folderArtCmd != "list") throw new ArgumentException("unknown --folder-art action: " + folderArtCmd);
                        break;
                    case "--export-art": exportArt = args[++i]; break;
                    case "--import-art": importArt = args[++i]; break;
                    case "--art-overwrite": artOverwrite = true; break;
                    case "--menu-style": menuStyle = args[++i].ToLowerInvariant(); break;
                    case "--theme": theme = args[++i]; break;
                    case "--bgm": bgm = args[++i]; break;
                    case "--no-bgm": noBgm = true; break;
                    case "--serial-warning": serialWarning = true; break;
                    case "--convert-cue": convertCue = args[++i]; convertOut = args[++i]; break;
                    default:
                        if (args[i].StartsWith("--")) { Console.Error.WriteLine("unknown option " + args[i]); return 2; }
                        card = args[i]; break;
                }
            }
            if (convertCue != null)
                return await ConvertCueToGdi(convertCue, convertOut);
            if (card == null) { Usage(); return 2; }
            card = Path.GetFullPath(card);
            if (!Directory.Exists(card)) { Console.Error.WriteLine("card path not found: " + card); return 2; }
            temp ??= Environment.GetEnvironmentVariable("TMPDIR") ?? Path.GetTempPath();
            Directory.CreateDirectory(temp);

            var deps = new CliDeps { Verbose = verbose };
            Manager.sdPath = card;
            var m = Manager.CreateInstance(deps, new[] { ".zip", ".rar", ".7z" });
            m.EnableGDIShrink = shrinkNew;
            m.EnableGDIShrinkExisting = shrinkExisting;
            m.EnableGDIShrinkBlackList = blacklist;
            m.EnableLockCheck = lockCheck;
            m.EnableFatSort = fatSort;
            m.TruncateMenuGDI = true;
            m.EnableVgaPatch = vgaPatch;
            m.EnableVgaPatchExisting = vgaPatchExisting;
            m.EnableRegionPatch = regionPatch;
            m.EnableRegionPatchExisting = regionPatchExisting;
            if (conversionFormat != null)
                m.ConversionFormat = conversionFormat switch
                {
                    "ccd" => DiscConversionFormat.Ccd,
                    "cdi" => DiscConversionFormat.Cdi,
                    var other => throw new ArgumentException("unknown --conversion-format: " + other),
                };

            Console.Error.WriteLine($"card={card} menu={menu} temp={temp}");
            await m.LoadItemsFromCard();
            // LoadItemsFromCard resets MenuKindSelected to None; set it afterwards
            Manager.MenuKindSelected = menu;
            m.InitializeBoxDat();

            if (listOnly)
            {
                if (json)
                {
                    Console.WriteLine("[" + string.Join(",\n", m.ItemList.Select(it =>
                        $"{{\"sd\":{it.SdNumber},\"name\":\"{Esc(it.Name)}\",\"serial\":\"{Esc(it.ProductNumber)}\",\"disc\":\"{Esc(it.Disc)}\",\"size\":\"{it.Length}\",\"location\":\"{Esc(it.Location)}\"}}")) + "]");
                }
                else
                {
                    foreach (var it in m.ItemList)
                        Console.WriteLine($"{it.SdNumber:00} | {it.Name} | {it.ProductNumber} | {it.Disc} | {it.Length} | {it.Location}");
                }
                return 0;
            }

            if (addPaths.Count > 0)
            {
                var res = await m.AddGames(addPaths.ToArray(), -1, AddGamesUndoProfile.Picker,
                    new Progress<string>(s => Console.Error.WriteLine("[add] " + s)));
                foreach (var (item, idx) in res.AddedItems)
                    Console.Error.WriteLine($"[add] + {item.Name} ({item.ProductNumber}) at {idx}");
                foreach (var bad in res.Invalid)
                    Console.Error.WriteLine("[add] invalid: " + bad);
                foreach (var (p, msg) in res.InvalidDetails)
                    Console.Error.WriteLine($"[add] invalid: {p}: {msg}");
                foreach (var u in res.UnsupportedRedumpGdi)
                    Console.Error.WriteLine("[add] unsupported redump gdi: " + u);
                if (res.AddedItems.Count == 0 && res.Invalid.Count > 0)
                    return 1;
            }

            if (removeNums.Count > 0)
            {
                var victims = m.ItemList.Where(it => removeNums.Contains(it.SdNumber)).ToList();
                foreach (var it in victims)
                {
                    Console.Error.WriteLine($"[remove] - {it.SdNumber:00} {it.Name}");
                    m.ItemList.Remove(it);
                }
                if (victims.Count == 0)
                    Console.Error.WriteLine("[remove] nothing matched");
            }

            if (renameBy.HasValue)
            {
                await m.RenameItems(m.ItemList, renameBy.Value);
                Console.Error.WriteLine($"[rename] applied {renameBy.Value}");
            }

            if (scanMetadata)
            {
                var need = m.GetItemsNeedingMetadataScan();
                if (need.Count > 0)
                    await m.PerformMetadataScan(need, new Progress<(int current, int total, string name)>(
                        p => Console.Error.WriteLine($"[scan] {p.current}/{p.total} {p.name}")));
                Console.Error.WriteLine($"[scan] {need.Count} item(s) scanned");
            }

            if (renameTosec)
            {
                // Same defaults as the GUI's Batch Rename dialog: only items not yet on
                // the card (SdNumber == 0), name taken from the folder, TOSEC tags stripped.
                // On-card folders are numbered (02, 03...) so renaming from them is useless.
                var n = await m.BatchRenameItems(true, false, true, true);
                Console.Error.WriteLine($"[rename] tosec applied to {n} item(s)");
                if (n == 0)
                    Console.Error.WriteLine("[rename] nothing to rename: --rename tosec only touches items added in the same run (use --add <dir> --rename tosec)");
            }

            if (migrateDiscDb)
            {
                var needed = await m.CheckDiscDbMigrationNeeded();
                Console.Error.WriteLine($"[discdb] migration needed={needed}");
                if (needed)
                {
                    await m.PerformDiscDbMigration();
                    Console.Error.WriteLine("[discdb] migrated");
                }
            }

            if (listThemes)
            {
                var mo = m.CreateMenuOptionsManager();
                var cfg = mo.Load();
                var style = menuStyle != null ? ParseStyle(menuStyle) : cfg.Style;
                foreach (var t in mo.GetThemesForStyle(style))
                    Console.WriteLine($"{style}\t{t.Id}\t{t.DisplayName}\t{(t.BuiltIn ? "builtin" : "custom")}");
                return 0;
            }

            if (folderArtCmd != null)
            {
                var fa = m.FolderArtDat;
                // openMenu hashes the exact string written to OPENMENU.INI (backslash separators)
                if (folderArtPath != null) folderArtPath = folderArtPath.Replace('/', '\\');
                if (folderArtCmd == "list")
                {
                    var paths = m.GetAllFolderArtPaths();
                    foreach (var k in fa.GetAllKeys())
                    {
                        var p = fa.GetPathForKey(k);
                        Console.WriteLine($"{k}\t{p}\t{(paths.Contains(p) ? "ok" : "orphan")}");
                    }
                    return 0;
                }
                if (folderArtCmd == "set")
                {
                    var pvr = PvrEncoder.EncodeFromFile(folderArtImage);
                    fa.SetArtworkForFolder(folderArtPath, pvr);
                    fa.HasUnsavedChanges = true;
                    Console.Error.WriteLine($"[folder-art] set {folderArtPath} ({pvr.Length} bytes)");
                }
                else if (folderArtCmd == "delete")
                {
                    fa.DeleteEntryForFolder(folderArtPath);
                    fa.HasUnsavedChanges = true;
                    Console.Error.WriteLine($"[folder-art] deleted {folderArtPath}");
                }
            }

            if (sort)
            {
                await m.SortList();
                Console.Error.WriteLine("[sort] done");
            }

            if (exportArt != null)
            {
                var (ok, err, count) = m.ExportArtworkToPngs(exportArt);
                Console.Error.WriteLine($"[art] export ok={ok} count={count} {err}");
                if (!ok) return 1;
            }

            if (importArt != null)
            {
                var (ok, err, box, meta) = m.ImportDatEntries(importArt, artOverwrite);
                Console.Error.WriteLine($"[art] import ok={ok} box={box} meta={meta} {err}");
                if (!ok) return 1;
            }

            if (menuStyle != null || theme != null || bgm != null || noBgm || serialWarning)
            {
                var mo = m.CreateMenuOptionsManager();
                var cfg = mo.Load();
                if (menuStyle != null)
                {
                    cfg.Style = ParseStyle(menuStyle);
                    cfg.ForceStyleTheme = true;
                }
                if (theme != null) cfg.ThemeId = theme;
                if (noBgm) cfg.BgmEnabled = false;
                if (serialWarning) cfg.SerialSdWarning = true;
                var r = await mo.SaveAsync(cfg, bgm);
                Console.Error.WriteLine($"[menu-options] saved style={cfg.Style} theme={cfg.ThemeId} bgm={cfg.BgmEnabled} ({r})");
            }

            var ok2 = await m.Save(temp);
            Console.Error.WriteLine(ok2 ? "SAVE OK" : "SAVE FAILED");
            return ok2 ? 0 : 1;
        }

        static string Esc(string s) => (s ?? "").Replace("\\", "\\\\").Replace("\"", "\\\"");

        static MenuStyle ParseStyle(string s) => s switch
        {
            "folders" => MenuStyle.Folders,
            "scroll" => MenuStyle.Scroll,
            "grid3" => MenuStyle.Grid3,
            "linedesc" => MenuStyle.LineDesc,
            var other => throw new ArgumentException("unknown --menu-style: " + other),
        };
    }
}
