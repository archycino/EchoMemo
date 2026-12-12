using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text;
using System.Text.RegularExpressions;

internal sealed class StartupShortcut
{
    private const string StartArguments = "panel start";
    private const uint RawPath = 4;
    private readonly string executable;
    private readonly string directory;

    internal StartupShortcut(string executable, string directory)
    {
        if (String.IsNullOrEmpty(directory))
            throw new IOException("Could not locate the current user's Windows Startup folder.");
        this.executable = Path.GetFullPath(executable);
        this.directory = Path.GetFullPath(directory);
    }

    private StartupShortcut(string executable) : this(executable,
        Environment.GetFolderPath(Environment.SpecialFolder.Startup, Environment.SpecialFolderOption.DoNotVerify))
    {
    }

    internal static bool IsEnabled(string executable)
    {
        return new StartupShortcut(executable).IsEnabled();
    }

    internal static bool SetEnabled(string executable, bool enabled)
    {
        return new StartupShortcut(executable).SetEnabled(enabled);
    }

    internal static int Run(string executable, string[] args)
    {
        if (args.Length != 2 || (args[1] != "status" && args[1] != "on" && args[1] != "off"))
        {
            Console.Error.WriteLine("Usage: EchoMemo.exe startup status|on|off");
            return 2;
        }

        var startup = new StartupShortcut(executable);
        bool enabled = args[1] == "status" ? startup.IsEnabled() : startup.SetEnabled(args[1] == "on");
        Console.WriteLine(enabled ? "{\"enabled\":true}" : "{\"enabled\":false}");
        return 0;
    }

    internal bool IsEnabled()
    {
        foreach (string path in ShortcutFiles())
            if (StartsDefaultDeployment(path))
                return true;
        return false;
    }

    internal bool SetEnabled(bool enabled)
    {
        if (!enabled)
        {
            foreach (string path in ShortcutFiles())
                if (StartsDefaultDeployment(path))
                    File.Delete(path);
            return IsEnabled();
        }

        if (IsEnabled())
            return true;

        Directory.CreateDirectory(directory);
        string pending = Path.Combine(directory, ".echomemo-" + Guid.NewGuid().ToString("N") + ".tmp");
        try
        {
            WriteShortcut(pending);
            for (int suffix = 1; ; suffix++)
            {
                string name = suffix == 1 ? "EchoMemo.lnk" : "EchoMemo (" + suffix + ").lnk";
                string path = Path.Combine(directory, name);
                if (Directory.Exists(path))
                    continue;
                try
                {
                    // Publish a complete shortcut without overwriting another entry.
                    File.Move(pending, path);
                    break;
                }
                catch (IOException)
                {
                    if (!File.Exists(path) && !Directory.Exists(path))
                        throw;
                    if (StartsDefaultDeployment(path))
                        return true;
                }
            }
            return IsEnabled();
        }
        finally
        {
            File.Delete(pending);
        }
    }

    private string[] ShortcutFiles()
    {
        try
        {
            return Directory.GetFiles(directory, "*.lnk");
        }
        catch (DirectoryNotFoundException)
        {
            return new string[0];
        }
    }

    private bool StartsDefaultDeployment(string path)
    {
        if (!String.Equals(Path.GetExtension(path), ".lnk", StringComparison.OrdinalIgnoreCase))
            return false;
        try
        {
            if ((File.GetAttributes(path) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != 0)
                return false;
        }
        catch (FileNotFoundException)
        {
            return false;
        }
        catch (DirectoryNotFoundException)
        {
            return false;
        }

        var link = (IShellLink)new ShellLink();
        try
        {
            ((IPersistFile)link).Load(path, 0);
            var target = new StringBuilder(32768);
            link.GetPath(target, target.Capacity, IntPtr.Zero, RawPath);
            string recorded = target.ToString();
            if (!String.Equals(recorded, executable, StringComparison.OrdinalIgnoreCase)
                && !String.Equals(Environment.ExpandEnvironmentVariables(recorded), executable,
                    StringComparison.OrdinalIgnoreCase))
                return false;
            var arguments = new StringBuilder(32768);
            link.GetArguments(arguments, arguments.Capacity);
            // Accept the old deployment guide's shortcut and the same command with quoted arguments.
            return Regex.IsMatch(arguments.ToString(), @"\A[ \t]*(?:panel|""panel"")[ \t]+(?:start|""start"")[ \t]*\z");
        }
        catch (COMException)
        {
            // Unreadable or unrelated entries do not belong to this deployment.
            return false;
        }
        finally
        {
            Marshal.FinalReleaseComObject(link);
        }
    }

    private void WriteShortcut(string path)
    {
        var link = (IShellLink)new ShellLink();
        try
        {
            link.SetPath(executable);
            link.SetArguments(StartArguments);
            link.SetWorkingDirectory(Path.GetDirectoryName(executable));
            ((IPersistFile)link).Save(path, false);
        }
        finally
        {
            Marshal.FinalReleaseComObject(link);
        }
    }

    [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
    private class ShellLink
    {
    }

    [ComImport, Guid("000214F9-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IShellLink
    {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder path, int length, IntPtr findData, uint flags);
        void GetIDList(out IntPtr items);
        void SetIDList(IntPtr items);
        void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder description, int length);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string description);
        void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder path, int length);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string path);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder arguments, int length);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string arguments);
        void GetHotkey(out ushort hotkey);
        void SetHotkey(ushort hotkey);
        void GetShowCmd(out int command);
        void SetShowCmd(int command);
        void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder path, int length, out int icon);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string path, int icon);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string path, uint reserved);
        void Resolve(IntPtr window, uint flags);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string path);
    }
}
