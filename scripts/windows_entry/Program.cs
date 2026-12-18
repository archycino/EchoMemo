using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;

[assembly: System.Reflection.AssemblyCompany("ArchyCino")]
[assembly: System.Reflection.AssemblyProduct("EchoMemo")]
[assembly: System.Reflection.AssemblyCopyright("Copyright (c) 2026 ArchyCino")]

internal static class Program
{
    private const int StdInput = -10;
    private const int StdOutput = -11;
    private const int StdError = -12;
    private const uint Infinite = 0xffffffff;
    private const uint ExtendedStartupInfoPresent = 0x00080000;
    private const uint CreateNoWindow = 0x08000000;
    private const uint StartfUseStdHandles = 0x00000100;
    private const uint ProcThreadAttributeHandleList = 0x00020002;
    private const uint GenericRead = 0x80000000;
    private const uint GenericWrite = 0x40000000;
    private const uint OpenExisting = 3;
    private const uint DuplicateSameAccess = 2;
    private const uint FileShareReadWrite = 3;

    [STAThread]
    public static int Main(string[] args)
    {
        bool interactive = args.Length == 0;
        bool tray = args.Length != 0 && args[0] == "--tray";
        try
        {
            if (!interactive && !tray)
                AttachToParentConsole();

            string executable = typeof(Program).Assembly.Location;
            if (tray)
                return Tray.Run(executable, args);
            if (!interactive && args[0] == "startup")
                return StartupShortcut.Run(executable, args);

            string root = Path.GetDirectoryName(executable);
            string python = RuntimePython(root, interactive);
            Environment.SetEnvironmentVariable("ECHOMEMO_BUNDLE_ROOT", root);
#if ECHOMEMO_SOURCE
            Environment.SetEnvironmentVariable("ECHOMEMO_RELEASE", null);
#else
            Environment.SetEnvironmentVariable("ECHOMEMO_RELEASE", "windows-x64");
#endif
            var command = new StringBuilder(Quote(python) + " -I -X utf8 -m echomemo.portable");
            foreach (string argument in args)
                command.Append(' ').Append(Quote(argument));

            ProcessInformation child = interactive
                ? StartInteractive(python, command)
                : StartWithStandardStreams(python, command);
            CloseHandle(child.Thread);
            try
            {
                if (WaitForSingleObject(child.Process, Infinite) != 0)
                    throw new Win32Exception();
                uint exitCode;
                if (!GetExitCodeProcess(child.Process, out exitCode))
                    throw new Win32Exception();
                return unchecked((int) exitCode);
            }
            finally
            {
                CloseHandle(child.Process);
            }
        }
        catch (Exception error)
        {
            string message = "EchoMemo could not start.\r\n" + error.Message;
            if (interactive)
                MessageBoxW(IntPtr.Zero, message, "EchoMemo", 0x00000010);
            else if (!tray)
                ReportToStandardError(message);
            return 1;
        }
    }

    internal static string RuntimePython(string root, bool gui)
    {
#if ECHOMEMO_SOURCE
        // Only a deliberately built checkout entry can use the editable environment.
        string python = Path.Combine(root, ".venv", "Scripts", gui ? "pythonw.exe" : "python.exe");
        if (!File.Exists(python) || !File.Exists(Path.Combine(root, "src", "echomemo", "portable.py")))
            throw new FileNotFoundException("请在源码仓中运行 uv sync --locked --python 3.12 并核对入口位置。\r\n" + root);
#else
        string pointer = Path.Combine(root, "deployment", "current.txt");
        string version = ReadVersion(pointer);
        string python = Path.Combine(root, "app", version, gui ? "pythonw.exe" : "python.exe");
        if (!File.Exists(python))
            throw new FileNotFoundException("The selected EchoMemo runtime is missing: " + python);
        RequireVisualCpp(Environment.SystemDirectory);
#endif
        return python;
    }

    // Give both desktop and MCP users an actionable error before Python's loader runs.
    internal static void RequireVisualCpp(string systemDirectory)
    {
        foreach (string file in new[] { "vcruntime140.dll", "vcruntime140_1.dll" })
        {
            if (!File.Exists(Path.Combine(systemDirectory, file)))
                throw new FileNotFoundException("缺少 " + file +
                    "。请从微软官网下载并安装 Microsoft Visual C++ v14 x64 运行库后重试。\r\n" +
                    "https://aka.ms/vc14/vc_redist.x64.exe");
        }
    }

    private static string ReadVersion(string path)
    {
        // Sharing delete access allows the updater to publish a replacement atomically.
        var buffer = new char[132];
        string text;
        using (var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete))
        using (var reader = new StreamReader(file, new UTF8Encoding(false), false))
            text = new string(buffer, 0, reader.ReadBlock(buffer, 0, buffer.Length));
        var match = Regex.Match(text, @"\A\uFEFF?([A-Za-z0-9][A-Za-z0-9._+\-]{0,127})(?:\r?\n)?\z");
        string version = match.Groups[1].Value;
        string stem = version.Split('.')[0];
        if (!match.Success || version.EndsWith(".", StringComparison.Ordinal) ||
            Regex.IsMatch(stem, @"\A(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])\z",
                RegexOptions.IgnoreCase | RegexOptions.CultureInvariant))
            throw new InvalidDataException("Expected a single version directory name in " + path);
        return version;
    }

    // Quote one argument for the Windows CRT, which parses Python's command line.
    internal static string Quote(string argument)
    {
        var quoted = new StringBuilder().Append('"');
        int slashes = 0;
        foreach (char character in argument)
        {
            if (character == '\\')
            {
                slashes++;
                continue;
            }
            quoted.Append('\\', character == '"' ? slashes * 2 + 1 : slashes);
            quoted.Append(character);
            slashes = 0;
        }
        return quoted.Append('\\', slashes * 2).Append('"').ToString();
    }

    private static ProcessInformation StartInteractive(string python, StringBuilder command)
    {
        var startup = new StartupInfoEx();
        startup.Startup.Size = Marshal.SizeOf(typeof(StartupInfo));
        ProcessInformation result;
        if (!CreateProcessW(python, command, IntPtr.Zero, IntPtr.Zero, false, CreateNoWindow,
            IntPtr.Zero, null, ref startup, out result))
            throw CannotStart(python);
        return result;
    }

    private static void ReportToStandardError(string message)
    {
        try
        {
            if (Console.IsErrorRedirected)
            {
                using (var stream = new StreamWriter(Console.OpenStandardError(), new UTF8Encoding(false)))
                    stream.WriteLine(message);
            }
            else
            {
                Console.Error.WriteLine(message);
            }
        }
        catch (IOException)
        {
            // The caller can already have closed its error pipe.
        }
    }

    private static void AttachToParentConsole()
    {
        if (GetConsoleCP() != 0)
            return;

        // Fully redirected launches never need a console. For a shell invocation, preserve
        // any redirected standard handle when filling in missing handles from its console.
        IntPtr input = ValidStandardHandle(StdInput);
        IntPtr output = ValidStandardHandle(StdOutput);
        IntPtr error = ValidStandardHandle(StdError);
        if (input != IntPtr.Zero && output != IntPtr.Zero && error != IntPtr.Zero)
            return;
        if (AttachConsole(Infinite))
        {
            if (input != IntPtr.Zero) SetStdHandle(StdInput, input);
            if (output != IntPtr.Zero) SetStdHandle(StdOutput, output);
            if (error != IntPtr.Zero) SetStdHandle(StdError, error);
        }
    }

    private static IntPtr ValidStandardHandle(int id)
    {
        IntPtr handle = GetStdHandle(id);
        return GetFileType(handle) == 0 ? IntPtr.Zero : handle;
    }

    private static IntPtr InheritableStandardHandle(int id, uint access)
    {
        IntPtr handle = ValidStandardHandle(id);
        bool temporary = handle == IntPtr.Zero;
        if (temporary)
        {
            handle = CreateFileW("NUL", access, FileShareReadWrite, IntPtr.Zero, OpenExisting, 0, IntPtr.Zero);
            if (handle == new IntPtr(-1))
                throw new Win32Exception();
        }
        try
        {
            IntPtr current = GetCurrentProcess();
            IntPtr copy;
            if (!DuplicateHandle(current, handle, current, out copy, 0, true, DuplicateSameAccess))
                throw new Win32Exception();
            return copy;
        }
        finally
        {
            if (temporary)
                CloseHandle(handle);
        }
    }

    private static ProcessInformation StartWithStandardStreams(string python, StringBuilder command)
    {
        var startup = new StartupInfoEx();
        startup.Startup.Size = Marshal.SizeOf(typeof(StartupInfoEx));
        startup.Startup.Flags = StartfUseStdHandles;
        IntPtr list = IntPtr.Zero;
        IntPtr handles = IntPtr.Zero;
        try
        {
            startup.Startup.Input = InheritableStandardHandle(StdInput, GenericRead);
            startup.Startup.Output = InheritableStandardHandle(StdOutput, GenericWrite);
            startup.Startup.Error = InheritableStandardHandle(StdError, GenericWrite);

            // The child must only get the three stream handles. Inheriting the write end
            // of stdin would otherwise prevent an MCP client from disconnecting via EOF.
            handles = Marshal.AllocHGlobal(IntPtr.Size * 3);
            Marshal.WriteIntPtr(handles, IntPtr.Size * 0, startup.Startup.Input);
            Marshal.WriteIntPtr(handles, IntPtr.Size * 1, startup.Startup.Output);
            Marshal.WriteIntPtr(handles, IntPtr.Size * 2, startup.Startup.Error);
            IntPtr size = IntPtr.Zero;
            InitializeProcThreadAttributeList(IntPtr.Zero, 1, 0, ref size);
            if (size == IntPtr.Zero)
                throw new Win32Exception();
            list = Marshal.AllocHGlobal(size);
            if (!InitializeProcThreadAttributeList(list, 1, 0, ref size))
                throw new Win32Exception();
            startup.Attributes = list;
            if (!UpdateProcThreadAttribute(list, 0, new IntPtr(ProcThreadAttributeHandleList),
                handles, new IntPtr(IntPtr.Size * 3), IntPtr.Zero, IntPtr.Zero))
                throw new Win32Exception();

            uint flags = ExtendedStartupInfoPresent;
            if (GetConsoleCP() == 0)
                flags |= CreateNoWindow;
            ProcessInformation result;
            if (!CreateProcessW(python, command, IntPtr.Zero, IntPtr.Zero, true, flags,
                IntPtr.Zero, null, ref startup, out result))
                throw CannotStart(python);
            return result;
        }
        finally
        {
            if (startup.Attributes != IntPtr.Zero) DeleteProcThreadAttributeList(startup.Attributes);
            if (list != IntPtr.Zero) Marshal.FreeHGlobal(list);
            if (handles != IntPtr.Zero) Marshal.FreeHGlobal(handles);
            if (startup.Startup.Input != IntPtr.Zero) CloseHandle(startup.Startup.Input);
            if (startup.Startup.Output != IntPtr.Zero) CloseHandle(startup.Startup.Output);
            if (startup.Startup.Error != IntPtr.Zero) CloseHandle(startup.Startup.Error);
        }
    }

    private static Win32Exception CannotStart(string python)
    {
        int code = Marshal.GetLastWin32Error();
        return new Win32Exception(code, python + ": " + new Win32Exception(code).Message);
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct StartupInfo
    {
        public int Size;
        public IntPtr Reserved, Desktop, Title;
        public uint X, Y, Width, Height, CountX, CountY, FillAttribute, Flags;
        public ushort ShowWindow, ReservedSize;
        public IntPtr ReservedData, Input, Output, Error;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct StartupInfoEx
    {
        public StartupInfo Startup;
        public IntPtr Attributes;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct ProcessInformation
    {
        public IntPtr Process, Thread;
        public uint ProcessId, ThreadId;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
    private static extern bool CreateProcessW(string application, StringBuilder command,
        IntPtr processAttributes, IntPtr threadAttributes, bool inheritHandles, uint flags,
        IntPtr environment, string workingDirectory, ref StartupInfoEx startup, out ProcessInformation result);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool InitializeProcThreadAttributeList(IntPtr list, int count, uint flags, ref IntPtr size);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool UpdateProcThreadAttribute(IntPtr list, uint flags, IntPtr attribute,
        IntPtr value, IntPtr size, IntPtr previous, IntPtr returned);

    [DllImport("kernel32.dll")]
    private static extern void DeleteProcThreadAttributeList(IntPtr list);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetExitCodeProcess(IntPtr process, out uint exitCode);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr handle);

    [DllImport("kernel32.dll")]
    private static extern IntPtr GetStdHandle(int id);

    [DllImport("kernel32.dll")]
    private static extern bool SetStdHandle(int id, IntPtr handle);

    [DllImport("kernel32.dll")]
    private static extern uint GetFileType(IntPtr handle);

    [DllImport("kernel32.dll")]
    private static extern uint GetConsoleCP();

    [DllImport("kernel32.dll")]
    private static extern bool AttachConsole(uint processId);

    [DllImport("kernel32.dll")]
    private static extern IntPtr GetCurrentProcess();

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool DuplicateHandle(IntPtr sourceProcess, IntPtr handle,
        IntPtr targetProcess, out IntPtr copy, uint access, bool inherit, uint flags);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
    private static extern IntPtr CreateFileW(string name, uint access, uint share,
        IntPtr attributes, uint disposition, uint flags, IntPtr template);

    [DllImport("user32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern int MessageBoxW(IntPtr window, string text, string caption, uint options);
}
