using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Text;
using System.Threading.Tasks;

internal sealed class TrayCommand
{
    private static readonly UTF8Encoding Utf8 = new UTF8Encoding(false, true);
    private readonly string executable;
    private readonly string root;
    private readonly string selection;

    internal TrayCommand(string executable, string config, string generation)
    {
        this.executable = executable;
        root = Path.GetDirectoryName(executable);
        selection = " --config " + Program.Quote(config) + " --generation " + generation;
    }

    internal async Task<TraySnapshot> Run(string action, bool details = false)
    {
        TraySnapshot snapshot = await RunWorker(action, details).ConfigureAwait(false);
        if (details && snapshot.Startup == true && !snapshot.Stopping)
        {
            try
            {
                snapshot.StartupEnabled = await Task.Run(() => StartupShortcut.IsEnabled(executable)).ConfigureAwait(false);
            }
            catch (Exception error)
            {
                snapshot.Error = error.Message;
            }
        }
        return snapshot;
    }

    internal async Task<bool?> SetStartup(bool enabled)
    {
        TraySnapshot snapshot = await RunWorker(enabled ? "startup-on" : "startup-off", false).ConfigureAwait(false);
        if (!String.IsNullOrWhiteSpace(snapshot.Error))
            throw new InvalidOperationException(snapshot.Error);
        return snapshot.StartupEnabled;
    }

    private async Task<TraySnapshot> RunWorker(string action, bool details)
    {
        var start = new ProcessStartInfo
        {
            FileName = Program.RuntimePython(root, false),
            Arguments = "-I -X utf8 -m echomemo.portable __tray " + action + selection
                + (details ? " --details" : ""),
            WorkingDirectory = root,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Utf8,
            StandardErrorEncoding = Utf8
        };
        start.EnvironmentVariables["ECHOMEMO_BUNDLE_ROOT"] = root;
        var exited = new TaskCompletionSource<bool>();
        using (var process = new Process { StartInfo = start, EnableRaisingEvents = true })
        {
            process.Exited += delegate { exited.TrySetResult(true); };
            if (!process.Start())
                throw new InvalidOperationException("无法启动 EchoMemo 后台管理命令。");
            process.StandardInput.Close();
            Task<string> output = process.StandardOutput.ReadToEndAsync();
            Task<string> errors = process.StandardError.ReadToEndAsync();
            await Task.WhenAll(exited.Task, output, errors).ConfigureAwait(false);
            if (process.ExitCode != 0)
                throw new InvalidOperationException(String.IsNullOrWhiteSpace(errors.Result)
                    ? "EchoMemo 后台管理命令失败。" : errors.Result.Trim());

            var serializer = new DataContractJsonSerializer(typeof(TraySnapshot));
            using (var buffer = new MemoryStream(Utf8.GetBytes(output.Result)))
            {
                var snapshot = (TraySnapshot)serializer.ReadObject(buffer);
                if (snapshot == null || (snapshot.State != "running" &&
                    snapshot.State != "gone" && snapshot.State != "retry"))
                    throw new InvalidDataException("EchoMemo 后台管理命令返回了无效状态。");
                return snapshot;
            }
        }
    }
}

[DataContract]
internal sealed class TraySnapshot
{
    [DataMember(Name = "state")]
    internal string State { get; set; }

    [DataMember(Name = "pid")]
    internal int Pid { get; set; }

    [DataMember(Name = "created")]
    internal string Created { get; set; }

    [DataMember(Name = "error")]
    internal string Error { get; set; }

    [DataMember(Name = "startup")]
    internal bool? Startup { get; set; }

    [DataMember(Name = "startup_enabled")]
    internal bool? StartupEnabled { get; set; }

    [DataMember(Name = "stopping")]
    internal bool Stopping { get; set; }

    [DataMember(Name = "hosts")]
    internal TrayHost[] Hosts { get; set; }
}

[DataContract]
internal sealed class TrayHost
{
    [DataMember(Name = "name")]
    internal string Name { get; set; }

    [DataMember(Name = "version")]
    internal string Version { get; set; }

    [DataMember(Name = "count")]
    internal int Count { get; set; }
}
