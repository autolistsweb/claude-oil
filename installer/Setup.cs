// Setup.exe for Spider Swarm.
//
// This single file carries the whole project (appended as a zip payload) and:
//   1. installs the swarm into %LOCALAPPDATA%\SpiderSwarm
//   2. finds Python, or downloads it if it is missing
//   3. installs the Python dependencies (numpy)
//   4. finds your MetaTrader 4 data folder(s) and installs the EA + harvest script
//   5. writes swarm_config.json pointed at that MT4 Files folder
//   6. creates a Desktop icon that runs the swarm
//   7. registers the spider-swarm connector with Claude Code
//
// Build with:  package.ps1   (compiles this file, then appends the payload)

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Text;

static class Setup
{
    const string Magic = "SPWZIP01";
    static bool DryRun = false;
    static List<string> Notes = new List<string>();
    static List<string> Warnings = new List<string>();

    static void Main(string[] argv)
    {
        DryRun = argv != null && (Array.IndexOf(argv, "--dry-run") >= 0);
        Console.OutputEncoding = Encoding.UTF8;

        Banner();
        string installDir = Path.Combine(Env("LOCALAPPDATA"), "SpiderSwarm");
        Log("install target : " + installDir);
        Log(DryRun ? "mode: DRY RUN - nothing is written" : "mode: INSTALL");

        // ---- 1. payload -------------------------------------------------
        byte[] payload = ReadPayload();
        if (payload == null)
        {
            Fail("No payload found inside Setup.exe and no payload.zip beside it.");
            return;
        }
        Log("payload        : " + payload.Length + " bytes embedded");

        ExtractZip(payload, installDir);
        Log("extracted      : brain, mt4, docs, config");

        // ---- 2. python --------------------------------------------------
        string python = FindPython();
        if (python == null)
        {
            Warn("Python 3 was not found on PATH.");
            python = DownloadPython();
        }
        if (python == null)
        {
            Fail("Python 3 is required. Install it from https://www.python.org/downloads/ and tick \"Add python.exe to PATH\", then run Setup again.");
            return;
        }
        Log("python         : " + python);

        // ---- 3. dependencies --------------------------------------------
        if (!HasModule(python, "numpy"))
        {
            Log("installing numpy (this can take a minute)...");
            int rc = Run(python, "-m pip install --user -r \"" + Path.Combine(installDir, "requirements.txt") + "\"", installDir);
            if (!HasModule(python, "numpy"))
            {
                if (rc != 0) Warn("pip failed (exit " + rc + "). The brain needs numpy to learn. Offline? Retry once you have internet.");
                else Warn("numpy still not importable after pip. The brain will not run until it is installed.");
            }
            else Log("numpy          : installed");
        }
        else Log("numpy          : already present");

        // ---- 4. MetaTrader ----------------------------------------------
        List<string> terminals = FindMT4Terminals();
        if (terminals.Count == 0)
        {
            Warn("No MetaTrader 4 data folder found under " + Path.Combine(Env("APPDATA"), "MetaQuotes\\Terminal"));
            Warn("Install the EA by hand later: build.ps1 in the install folder does it.");
        }
        else
        {
            ChosenTerminal = terminals.Count == 1 ? terminals[0] : PickTerminal(terminals);
            Log("MT4 terminal   : " + ChosenTerminal);
            InstallMT4(installDir, ChosenTerminal);
        }

        // ---- 5. config ---------------------------------------------------
        string filesDir = ChosenTerminal == null
            ? ""
            : Path.Combine(ChosenTerminal, "MQL4", "Files");
        WriteConfig(installDir, filesDir);

        // ---- 6. shortcuts -------------------------------------------------
        CreateLaunchers(installDir);

        // ---- 7. Claude connector ------------------------------------------
        RegisterConnector(installDir);

        // ---- summary -------------------------------------------------------
        Console.WriteLine();
        Console.WriteLine("---- done ----");
        foreach (string n in Notes) Console.WriteLine("  ok   " + n);
        foreach (string w in Warnings) Console.WriteLine("  note " + w);
        Console.WriteLine();
        Console.WriteLine("Next steps");
        Console.WriteLine("  1. Open MetaTrader 4, Navigator -> Expert Advisors -> right click -> Refresh.");
        Console.WriteLine("     Drag SpiderSwarm onto your GOLD chart and onto your OIL chart.");
        Console.WriteLine("  2. Set SpiderSwarm input InAllowedSymbols to the exact names your broker uses.");
        Console.WriteLine("  3. Navigator -> Scripts -> SpiderHarvest to export bar history.");
        Console.WriteLine("  4. Double-click the Spider Swarm desktop icon to run the spiders.");
        Console.WriteLine();
        Console.WriteLine("Install folder: " + installDir);
        Console.WriteLine("Demo only until you change InAllowLive after paper proof.");
        if (!DryRun) Console.WriteLine();
        Console.WriteLine("Press Enter to close.");
        try { Console.ReadLine(); } catch { }
    }

    static string ChosenTerminal;

    // ---------------------------------------------------------------- payload
    static byte[] ReadPayload()
    {
        string self = Process.GetCurrentProcess().MainModule.FileName;
        byte[] raw = null;
        try { raw = File.ReadAllBytes(self); }
        catch { raw = null; }

        if (raw != null && raw.Length > Magic.Length + 4)
        {
            int len = raw.Length;
            string tail = Encoding.ASCII.GetString(raw, len - Magic.Length, Magic.Length);
            if (tail == Magic)
            {
                int size = BitConverter.ToInt32(raw, len - Magic.Length - 4);
                if (size > 0 && size < len - Magic.Length - 4)
                {
                    byte[] zip = new byte[size];
                    Array.Copy(raw, len - Magic.Length - 4 - size, zip, 0, size);
                    return zip;
                }
            }
        }

        string beside = Path.Combine(Path.GetDirectoryName(self), "payload.zip");
        if (File.Exists(beside)) return File.ReadAllBytes(beside);
        return null;
    }

    static void ExtractZip(byte[] zipBytes, string target)
    {
        using (MemoryStream ms = new MemoryStream(zipBytes))
        using (ZipArchive zip = new ZipArchive(ms, ZipArchiveMode.Read))
        {
            foreach (ZipArchiveEntry entry in zip.Entries)
            {
                if (string.IsNullOrEmpty(entry.Name)) continue;   // directory entry
                string outPath = Path.Combine(target, entry.FullName);
                string dir = Path.GetDirectoryName(outPath);
                if (!DryRun) Directory.CreateDirectory(dir);
                if (DryRun) { Notes.Add("would extract " + entry.FullName); continue; }
                using (Stream src = entry.Open())
                using (Stream dst = File.Create(outPath))
                    src.CopyTo(dst);
            }
        }
    }

    // ---------------------------------------------------------------- python
    static string FindPython()
    {
        foreach (string cand in new string[] { "py", "python", "python3" })
        {
            try
            {
                string outp = Capture(cand, "-c \"import sys;print(sys.executable)\"");
                if (!string.IsNullOrWhiteSpace(outp))
                {
                    string exe = outp.Trim();
                    if (File.Exists(exe)) return exe;
                }
            }
            catch { }
        }
        // launcher forms
        foreach (string flag in new string[] { "-3", "-3.13", "-3.12", "-3.11" })
        {
            try
            {
                string outp = Capture("py", flag + " -c \"import sys;print(sys.executable)\"");
                if (!string.IsNullOrWhiteSpace(outp) && File.Exists(outp.Trim())) return "py " + flag;
            }
            catch { }
        }
        return null;
    }

    static bool HasModule(string python, string module)
    {
        try
        {
            string args = module;
            if (python.StartsWith("py "))
                return Capture("py", python.Substring(3).Split(' ')[0] + " -c \"import " + args + "\"") != null;
            Capture(python, "-c \"import " + args + "\"");
            return true;
        }
        catch { return false; }
    }

    static string DownloadPython()
    {
        string url = "https://www.python.org/ftp/python/3.13.0/python-3.13.0-amd64.exe";
        string tmp = Path.Combine(Path.GetTempPath(), "python-3.13.0-amd64.exe");

        if (DryRun) { Notes.Add("would download Python from " + url); return "python"; }

        Console.WriteLine("Downloading Python 3.13 (about 27 MB)...");
        try
        {
            using (System.Net.WebClient wc = new System.Net.WebClient())
            {
                wc.DownloadFile(url, tmp);
            }
        }
        catch (Exception e)
        {
            Warn("Could not download Python: " + e.Message);
            return null;
        }

        Console.WriteLine("Installing Python silently (per-user, added to PATH)...");
        int rc = Run(tmp, "/quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_launcher=1", null);
        if (rc != 0) Warn("Python installer exited with code " + rc);

        // PATH changes need a fresh shell; look in the usual places
        string local = Env("LOCALAPPDATA");
        foreach (string guess in new string[]
        {
            Path.Combine(local, "Programs", "Python", "Python313", "python.exe"),
            Path.Combine(local, "Programs", "Python", "python.exe"),
        })
        {
            if (File.Exists(guess)) return guess;
        }
        return FindPython();
    }

    // ---------------------------------------------------------------- mt4
    static List<string> FindMT4Terminals()
    {
        List<string> found = new List<string>();
        string root = Path.Combine(Env("APPDATA"), "MetaQuotes", "Terminal");
        if (!Directory.Exists(root)) return found;
        foreach (string dir in Directory.GetDirectories(root))
        {
            string name = Path.GetFileName(dir);
            if (name.Equals("Common", StringComparison.OrdinalIgnoreCase)) continue;
            if (name.Equals("Community", StringComparison.OrdinalIgnoreCase)) continue;
            if (name.Equals("Help", StringComparison.OrdinalIgnoreCase)) continue;
            if (Directory.Exists(Path.Combine(dir, "MQL4"))) found.Add(dir);
        }
        return found;
    }

    static string PickTerminal(List<string> terminals)
    {
        Console.WriteLine();
        Console.WriteLine("More than one MetaTrader 4 data folder was found:");
        for (int i = 0; i < terminals.Count; i++)
        {
            string cfg = Path.Combine(terminals[i], "config", "srvcomm.ini");
            Console.WriteLine("  [" + (i + 1) + "] " + Path.GetFileName(terminals[i]) +
                              (File.Exists(cfg) ? "" : "  (no config file)"));
        }
        Console.Write("Which one trades gold and oil? [1] > ");
        string line;
        try { line = Console.ReadLine(); } catch { line = ""; }
        int idx = 0;
        if (!string.IsNullOrWhiteSpace(line)) int.TryParse(line.Trim(), out idx);
        if (idx < 1 || idx > terminals.Count) idx = 1;
        ChosenTerminal = terminals[idx - 1];
        return ChosenTerminal;
    }

    static void InstallMT4(string installDir, string terminal)
    {
        string experts = Path.Combine(terminal, "MQL4", "Experts");
        string scripts = Path.Combine(terminal, "MQL4", "Scripts");
        string files = Path.Combine(terminal, "MQL4", "Files");

        foreach (string d in new string[] { experts, scripts, files })
            if (!DryRun) Directory.CreateDirectory(d);

        CopyIfExists(installDir, Path.Combine("mt4", "SpiderSwarm.mq4"), experts);
        CopyIfExists(installDir, Path.Combine("mt4", "SpiderSwarm.ex4"), experts);
        // SpiderHarvest has OnStart() -> it is a script, not an expert
        CopyIfExists(installDir, Path.Combine("mt4", "SpiderHarvest.mq4"), scripts);
        CopyIfExists(installDir, Path.Combine("mt4", "SpiderHarvest.ex4"), scripts);

        Notes.Add("EA installed into " + experts);
        Notes.Add("harvest script installed into " + scripts);
        Notes.Add("data folder " + files);

        // recompile here so MetaEditor validates against this exact build
        string metaeditor = FindMetaEditor();
        if (metaeditor != null)
        {
            Log("compiling with " + Path.GetFileName(metaeditor) + " ...");
            CompileOne(metaeditor, Path.Combine(experts, "SpiderSwarm.mq4"));
            CompileOne(metaeditor, Path.Combine(scripts, "SpiderHarvest.mq4"));
        }
        else Warn("metaeditor.exe not found - open MetaEditor (F4) and compile SpiderSwarm.mq4 and SpiderHarvest.mq4 once.");
    }

    static string FindMetaEditor()
    {
        List<string> guesses = new List<string>();
        foreach (string pf in new string[] { Env("ProgramFiles"), Env("ProgramFiles(x86)") })
        {
            if (string.IsNullOrEmpty(pf) || !Directory.Exists(pf)) continue;
            foreach (string d in Directory.GetDirectories(pf))
            {
                string name = Path.GetFileName(d);
                if (name.IndexOf("MetaTrader", StringComparison.OrdinalIgnoreCase) < 0) continue;
                guesses.Add(Path.Combine(d, "metaeditor.exe"));
            }
        }
        foreach (string g in guesses) if (File.Exists(g)) return g;
        return null;
    }

    static void CompileOne(string metaeditor, string source)
    {
        if (DryRun || !File.Exists(source)) return;
        string log = Path.Combine(Path.GetDirectoryName(source),
                                  "compile_" + Path.GetFileNameWithoutExtension(source) + ".log");
        try { if (File.Exists(log)) File.Delete(log); } catch { }
        Run(metaeditor, "/compile:\"" + source + "\" /log:\"" + log + "\"", null);
        if (!File.Exists(log)) return;
        string text = "";
        try { text = File.ReadAllText(log, Encoding.Unicode); } catch { text = File.ReadAllText(log); }
        if (text.Contains(": error")) Warn("MetaEditor errors in " + Path.GetFileName(source) + " - open MetaEditor to see them.");
    }

    static void CopyIfExists(string installDir, string relative, string targetDir)
    {
        string src = Path.Combine(installDir, relative);
        if (!File.Exists(src)) return;
        if (DryRun) { Notes.Add("would copy " + Path.GetFileName(src) + " -> " + targetDir); return; }
        File.Copy(src, Path.Combine(targetDir, Path.GetFileName(src)), true);
    }

    // ---------------------------------------------------------------- config
    static void WriteConfig(string installDir, string filesDir)
    {
        string path = Path.Combine(installDir, "swarm_config.json");
        string existing = null;
        try { if (File.Exists(path)) existing = File.ReadAllText(path); } catch { }

        // keep the user's own symbols if they already edited them
        string symbols = "[\"XAUUSD\", \"USOil\"]";
        if (existing != null)
        {
            int a = existing.IndexOf("\"symbols\"", StringComparison.Ordinal);
            if (a >= 0)
            {
                int open = existing.IndexOf('[', a);
                int close = open >= 0 ? existing.IndexOf(']', open) : -1;
                if (open >= 0 && close > open)
                    symbols = existing.Substring(open, close - open + 1);
            }
        }

        string json = "{\n" +
            "  \"mt4_files_dir\": " + Quote(filesDir) + ",\n" +
            "  \"symbols\": " + symbols + ",\n" +
            "  \"timeframes\": [\"M1\", \"M5\", \"M15\", \"M30\", \"H1\"],\n" +
            "  \"timezone_offset_hours\": 0,\n" +
            "  \"min_net_score\": 0.35,\n" +
            "  \"learning_rate\": 0.05,\n" +
            "  \"poll_seconds\": 1.0,\n" +
            "  \"state_save_seconds\": 30,\n" +
            "  \"trade_mode\": \"paper\"\n" +
            "}\n";

        if (DryRun) { Notes.Add("would write " + path); return; }
        File.WriteAllText(path, json, new UTF8Encoding(false));
        Notes.Add("config written to " + path);
    }

    // ---------------------------------------------------------------- launchers
    static void CreateLaunchers(string installDir)
    {
        string brain = Path.Combine(installDir, "brain");

        string runBat = Path.Combine(installDir, "Run_SpiderSwarm.bat");
        string stopBat = Path.Combine(installDir, "Stop_SpiderSwarm.bat");
        string trainBat = Path.Combine(installDir, "Train_SpiderSwarm.bat");

        string pythonCmd = FindPythonInvocation();

        string run =
            "@echo off\r\n" +
            "title Spider Swarm\r\n" +
            "cd /d \"" + brain + "\"\r\n" +
            "echo Starting the spider swarm. Press Ctrl+C in this window to stop it.\r\n" +
            pythonCmd + " bridge.py\r\n";

        string train =
            "@echo off\r\n" +
            "title Spider Swarm - walk-forward training\r\n" +
            "cd /d \"" + brain + "\"\r\n" +
            pythonCmd + " run_swarm.py --export-weights\r\n" +
            "echo.\r\n" +
            "pause\r\n";

        string stop =
            "@echo off\r\n" +
            "taskkill /f /im pythonw.exe >nul 2>&1\r\n" +
            "wmic process where \"CommandLine like '%%bridge.py%%'\" call terminate >nul 2>&1\r\n" +
            "echo Spider swarm stopped.\r\n" +
            "timeout /t 2 >nul\r\n";

        if (DryRun)
        {
            Notes.Add("would write launchers in " + installDir);
            return;
        }
        File.WriteAllText(runBat, run, Encoding.ASCII);
        File.WriteAllText(trainBat, train, Encoding.ASCII);
        File.WriteAllText(stopBat, stop, Encoding.ASCII);

        string desktop = Path.Combine(Env("USERPROFILE"), "Desktop");
        if (Directory.Exists(desktop))
        {
            MakeShortcut(Path.Combine(desktop, "Spider Swarm.lnk"), runBat, "Run the spider swarm");
            Notes.Add("desktop icon: Spider Swarm");
        }
        else Warn("Desktop folder not found - run " + runBat + " instead.");

        string startMenu = Path.Combine(Env("APPDATA"), "Microsoft", "Windows", "Start Menu", "Programs", "Spider Swarm");
        Directory.CreateDirectory(startMenu);
        MakeShortcut(Path.Combine(startMenu, "Spider Swarm.lnk"), runBat, "Run the spider swarm");
        MakeShortcut(Path.Combine(startMenu, "Train swarm.lnk"), trainBat, "Walk-forward training");
        MakeShortcut(Path.Combine(startMenu, "Stop swarm.lnk"), stopBat, "Stop the swarm");
        Notes.Add("Start Menu folder: Spider Swarm");
    }

    static string FindPythonInvocation()
    {
        // a "py -3" style launcher survives PATH refresh better than an absolute path
        try
        {
            Capture("py", "-3 -c \"import sys\"");
            return "py -3";
        }
        catch { }
        try
        {
            Capture("python", "--version");
            return "python";
        }
        catch { }
        return "python";
    }

    static void MakeShortcut(string lnkPath, string target, string description)
    {
        string workDir = Path.GetDirectoryName(target);
        string script =
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('" + lnkPath.Replace("'", "''") + "'); " +
            "$s.TargetPath='" + target.Replace("'", "''") + "'; " +
            "$s.WorkingDirectory='" + workDir.Replace("'", "''") + "'; " +
            "$s.Description='" + description.Replace("'", "''") + "'; " +
            "$s.Save()";
        try { Run("powershell.exe", "-NoProfile -ExecutionPolicy Bypass -Command \"" + script + "\"", null); }
        catch { }
        if (!File.Exists(lnkPath))
        {
            // fall back to a plain .bat shortcut so the user still has a way in
            string alt = Path.ChangeExtension(lnkPath, ".bat");
            try { File.WriteAllText(alt, "@echo off\r\ncall \"" + target + "\"\r\n", Encoding.ASCII); } catch { }
        }
    }

    // ---------------------------------------------------------------- claude
    static void RegisterConnector(string installDir)
    {
        string connector = Path.Combine(installDir, "brain", "connector.py");
        if (!File.Exists(connector)) return;

        string claude = null;
        foreach (string cand in new string[] { "claude" })
        {
            try { Capture(cand, "--version"); claude = cand; break; }
            catch { }
        }
        if (claude == null)
        {
            Warn("Claude Code CLI not on PATH - the connector is ready at " + connector);
            Warn("Add it later with:  claude mcp add spider-swarm -- python \"" + connector + "\"");
            return;
        }

        if (DryRun) { Notes.Add("would register MCP connector"); return; }

        int rc = Run(claude, "mcp add spider-swarm -- python \"" + connector + "\"", null);
        if (rc == 0) Notes.Add("connector registered with Claude Code as \"spider-swarm\"");
        else Warn("Could not auto-register the connector (exit " + rc + "). Add it yourself:  claude mcp add spider-swarm -- python \"" + connector + "\"");
    }

    // ---------------------------------------------------------------- plumbing
    static string Env(string name)
    {
        string v = Environment.GetFolderPath(
            name == "LOCALAPPDATA" ? Environment.SpecialFolder.LocalApplicationData :
            name == "APPDATA" ? Environment.SpecialFolder.ApplicationData :
            name == "USERPROFILE" ? Environment.SpecialFolder.UserProfile :
            Environment.SpecialFolder.ProgramFiles);
        if (string.IsNullOrEmpty(v)) v = Environment.GetEnvironmentVariable(name) ?? "";
        return v;
    }

    static string Quote(string s) { return "\"" + s.Replace("\\", "\\\\") + "\""; }

    static int Run(string exe, string args, string workDir)
    {
        try
        {
            ProcessStartInfo psi = new ProcessStartInfo(exe, args);
            psi.UseShellExecute = false;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            if (!string.IsNullOrEmpty(workDir)) psi.WorkingDirectory = workDir;
            using (Process p = Process.Start(psi))
            {
                p.WaitForExit(900000);
                return p.HasExited ? p.ExitCode : -1;
            }
        }
        catch { return -1; }
    }

    static string Capture(string exe, string args)
    {
        ProcessStartInfo psi = new ProcessStartInfo(exe, args);
        psi.UseShellExecute = false;
        psi.RedirectStandardOutput = true;
        psi.RedirectStandardError = true;
        psi.CreateNoWindow = true;
        using (Process p = Process.Start(psi))
        {
            string outp = p.StandardOutput.ReadToEnd();
            p.WaitForExit(60000);
            if (!p.HasExited || p.ExitCode != 0) throw new Exception("exit " + p.ExitCode);
            return outp;
        }
    }

    static void Banner()
    {
        Console.WriteLine();
        Console.WriteLine("  SPIDER SWARM - installer");
        Console.WriteLine("  45 spiders, one per pattern. Gold + Oil only. MetaTrader 4.");
        Console.WriteLine();
    }

    static void Log(string s) { Console.WriteLine("  " + s); }
    static void Warn(string s) { Warnings.Add(s); Console.WriteLine("  NOTE  " + s); }
    static void Fail(string s)
    {
        Console.WriteLine();
        Console.WriteLine("  STOPPED: " + s);
        Console.WriteLine();
        Console.WriteLine("Press Enter to close.");
        try { Console.ReadLine(); } catch { }
    }
}
