using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32.SafeHandles;
using Timer = System.Windows.Forms.Timer;

internal sealed class Tray : ApplicationContext
{
    private static readonly int[] RetryDelays = { 1000, 3000, 10000 };
    private static readonly TimeSpan StableUptime = TimeSpan.FromMinutes(1);
    private readonly TrayCommand command;
    private readonly SynchronizationContext ui;
    private readonly EventWaitHandle stopSignal;
    private readonly RegisteredWaitHandle stopWait;
    private readonly SessionWindow session;
    private readonly Icon icon;
    private readonly NotifyIcon notification;
    private readonly TrayMenu menu;
    private bool closed;
    private bool sessionEnding;
    private bool allowRecovery;
    private bool stopRequested;
    private bool checkStoppedWorker;
    private bool unconfirmed;
    private int attempts;
    private Timer retryTimer, leftClick;
    private string runningCommand;
    private ProcessWait worker;
    private RegisteredWaitHandle workerWait;
    private Stopwatch workerUptime;
    private int workerPid;
    private long workerCreated;
    private TrayHost[] hosts;
    private string failure;
    private bool startup;
    private bool startupKnown;
    private bool startupOn;
    private bool changingStartup;
    private bool readingDetails;
    private bool menuOpened;
    private int menuVersion, startupVersion;

    internal static int Run(string executable, string[] args)
    {
        var options = new Dictionary<string, string>(StringComparer.Ordinal);
        for (int i = 1; i < args.Length; i++)
        {
            string option = args[i];
            if (option == "--default")
                options.Add(option, "");
            else if ((option == "--config" || option == "--generation" || option == "--key") && i + 1 < args.Length)
                options.Add(option, args[++i]);
            else
                return 2;
        }
        string config, generation, key;
        if (!options.TryGetValue("--config", out config) || !Path.IsPathRooted(config) ||
            !options.TryGetValue("--generation", out generation) || !Regex.IsMatch(generation, @"\A[0-9a-f]{32}\z") ||
            !options.TryGetValue("--key", out key) || !Regex.IsMatch(key, @"\A[0-9a-f]{64}\z"))
            return 2;

        string identity = key + "." + generation;
        using (var generationMutex = new Mutex(false, @"Local\EchoMemo.Tray." + identity))
        using (var configMutex = new Mutex(false, @"Local\EchoMemo.Tray.Config." + key))
        {
            if (!Acquire(generationMutex, 0))
                return 0;
            try
            {
                // A restart signals the old tray before launching this generation.
                if (!Acquire(configMutex, 5000))
                    return 1;
                try { return ShowTray(executable, config, generation, identity, options.ContainsKey("--default")); }
                finally { configMutex.ReleaseMutex(); }
            }
            finally { generationMutex.ReleaseMutex(); }
        }
    }

    private static bool Acquire(Mutex mutex, int timeout)
    {
        try { return mutex.WaitOne(timeout); }
        catch (AbandonedMutexException) { return true; }
    }

    private static int ShowTray(string executable, string config, string generation, string identity, bool startup)
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        using (var tray = new Tray(executable, config, generation, identity, startup))
        {
            // Start the handshake once the UI can receive Windows messages.
            EventHandler begin = null;
            begin = async delegate
            {
                Application.Idle -= begin;
                await tray.RunCommand("status");
            };
            Application.Idle += begin;
            try { Application.Run(tray); }
            finally { Application.Idle -= begin; }
        }
        return 0;
    }

    private Tray(string executable, string config, string generation, string identity, bool startup)
    {
        this.startup = startup;
        command = new TrayCommand(executable, config, generation);
        icon = Icon.ExtractAssociatedIcon(executable) ?? (Icon)SystemIcons.Application.Clone();
        menu = new TrayMenu();
        menu.Opening += delegate { CancelLeftClick(); };
        menu.Opened += delegate
        {
            menuOpened = true;
            menuVersion++;
            ReadDetails();
        };
        menu.Closed += delegate { menuOpened = false; menuVersion++; };
        menu.OpenItem.Click += async delegate
        {
            if (worker == null)
                await RetryNow();
            else
                await RunCommand("open");
        };
        menu.StartupItem.Click += async delegate { await SetStartup(!startupOn); };
        menu.ExitItem.Click += async delegate { await RunCommand("stop"); };
        notification = new NotifyIcon { Icon = icon, ContextMenuStrip = menu };
        notification.MouseClick += QueueLeftClick;
        notification.MouseDoubleClick += async delegate(object sender, MouseEventArgs e)
        {
            if (e.Button != MouseButtons.Left)
                return;
            CancelLeftClick();
            menu.Close();
            if (worker != null && !stopRequested)
                await RunCommand("open");
        };
        ui = new WindowsFormsSynchronizationContext();
        SynchronizationContext.SetSynchronizationContext(ui);
        session = new SessionWindow("EchoMemo.Tray." + identity, SessionChanged);
        stopSignal = new EventWaitHandle(false, EventResetMode.ManualReset, @"Local\EchoMemo.Tray.Stop." + identity);
        stopWait = ThreadPool.RegisterWaitForSingleObject(stopSignal,
            delegate { Post(CloseTray); }, null, Timeout.Infinite, true);
        UpdateMenu();
    }

    private async Task RunCommand(string action)
    {
        if (closed || sessionEnding || runningCommand != null)
            return;
        runningCommand = action;
        if (action == "stop")
        {
            stopRequested = true;
            failure = null;
            allowRecovery = false;
            CancelRetry();
        }
        UpdateMenu();
        try
        {
            TraySnapshot snapshot = await command.Run(action);
            if (closed)
                return;
            if (snapshot.State == "gone" || stopSignal.WaitOne(0))
            {
                CloseTray();
                return;
            }

            ApplyMetadata(snapshot, startupVersion);
            notification.Visible = true;
            if (snapshot.State == "running")
            {
                WatchWorker(snapshot.Pid, snapshot.Created);
                unconfirmed = false;
                allowRecovery = false;
                CancelRetry();
            }
            else if (worker == null && !stopRequested)
                allowRecovery = true;
            failure = snapshot.Error != null || snapshot.State != "running" ? FailureFor(action)
                : stopRequested ? failure : null;
        }
        catch (Exception)
        {
            if (closed)
                return;
            if (!notification.Visible && action == "status")
            {
                CloseTray();
                return;
            }
            failure = FailureFor(action);
            if (worker == null && !stopRequested)
                allowRecovery = true;
        }
        finally
        {
            runningCommand = null;
            if (!closed)
            {
                ScheduleRetry();
                UpdateMenu();
                CheckStoppedWorker();
            }
        }
    }

    private void WatchWorker(int pid, string created)
    {
        long ticks;
        if (pid <= 0 || !Int64.TryParse(created, NumberStyles.None, CultureInfo.InvariantCulture, out ticks) || ticks <= 0)
            throw new InvalidDataException("EchoMemo 后台进程标识无效。");
        if (worker != null && workerPid == pid && workerCreated == ticks)
            return;
        DetachWorker();
        ProcessWait observed = ProcessWait.Open(pid, ticks);
        worker = observed;
        workerPid = pid;
        workerCreated = ticks;
        workerUptime = Stopwatch.StartNew();
        workerWait = ThreadPool.RegisterWaitForSingleObject(observed,
            delegate { Post(() => WorkerExited(observed)); }, null, Timeout.Infinite, true);
        menuVersion++;
        SetHosts(null);
        ReadDetails();
    }

    private void Post(Action action)
    {
        try { ui.Post(delegate { action(); }, null); }
        catch (InvalidOperationException) { } // The message window was destroyed as the tray closed.
    }

    private void WorkerExited(ProcessWait observed)
    {
        if (closed || worker != observed)
            return;
        if (workerUptime.Elapsed >= StableUptime)
            attempts = 0;
        DetachWorker();
        if (stopSignal.WaitOne(0))
        {
            CloseTray();
            return;
        }
        if (stopRequested)
            checkStoppedWorker = true;
        else
        {
            allowRecovery = true;
            failure = "后台异常";
        }
        SetHosts(null);
        menuVersion++;
        ScheduleRetry();
        UpdateMenu();
        CheckStoppedWorker();
    }

    private async void CheckStoppedWorker()
    {
        if (!checkStoppedWorker || closed || sessionEnding || runningCommand != null)
            return;
        checkStoppedWorker = false;
        await RunCommand("status");
    }

    private void DetachWorker()
    {
        if (workerWait != null)
            workerWait.Unregister(null);
        if (worker != null)
            worker.Dispose();
        workerWait = null;
        worker = null;
    }

    private void ScheduleRetry()
    {
        if (!allowRecovery || sessionEnding || runningCommand != null || worker != null ||
            retryTimer != null || attempts >= RetryDelays.Length)
            return;
        retryTimer = new Timer { Interval = RetryDelays[attempts] };
        retryTimer.Tick += async delegate
        {
            CancelRetry();
            attempts++;
            await RunCommand("recover");
        };
        retryTimer.Start();
    }

    private async Task RetryNow()
    {
        if (closed || sessionEnding || worker != null || runningCommand != null)
            return;
        CancelRetry();
        attempts = 0;
        allowRecovery = true;
        await RunCommand("recover");
    }

    private void CancelRetry()
    {
        if (retryTimer == null)
            return;
        retryTimer.Stop();
        retryTimer.Dispose();
        retryTimer = null;
    }

    private void QueueLeftClick(object sender, MouseEventArgs e)
    {
        if (e.Button != MouseButtons.Left || closed || sessionEnding || leftClick != null)
            return;
        Point position = Cursor.Position;
        leftClick = new Timer { Interval = SystemInformation.DoubleClickTime };
        leftClick.Tick += delegate
        {
            CancelLeftClick();
            if (menu.Visible)
                menu.Close();
            else if (!closed && !sessionEnding)
            {
                menu.Show(position);
                SetForegroundWindow(menu.Handle);
            }
        };
        leftClick.Start();
    }

    private void CancelLeftClick()
    {
        if (leftClick == null)
            return;
        leftClick.Stop();
        leftClick.Dispose();
        leftClick = null;
    }

    private void ApplyMetadata(TraySnapshot snapshot, int version)
    {
        if (snapshot.Stopping)
        {
            stopRequested = true;
            allowRecovery = false;
            CancelRetry();
        }
        if (version != startupVersion || changingStartup)
            return;
        if (snapshot.Startup.HasValue)
            startup = snapshot.Startup.Value;
        if (!startup)
            startupKnown = false;
        else if (snapshot.StartupEnabled.HasValue)
        {
            startupOn = snapshot.StartupEnabled.Value;
            startupKnown = true;
        }
    }

    private void SetHosts(TrayHost[] value)
    {
        hosts = value;
        menu.Connections(value);
    }

    private async void ReadDetails()
    {
        if (closed || sessionEnding || !menuOpened || readingDetails || worker == null)
            return;
        readingDetails = true;
        if (hosts == null)
            menu.Connections(null, true);
        int version = menuVersion;
        int startupCheck = startupVersion;
        ProcessWait observed = worker;
        try
        {
            TraySnapshot snapshot = await command.Run("status", true);
            if (!MenuCurrent(version) || worker != observed)
                return;
            if (snapshot.State == "gone")
            {
                CloseTray();
                return;
            }
            ApplyMetadata(snapshot, startupCheck);
            unconfirmed = snapshot.State != "running";
            SetHosts(snapshot.State == "running" ? snapshot.Hosts : null);
        }
        catch (Exception)
        {
            if (MenuCurrent(version) && worker == observed)
            {
                unconfirmed = true;
                SetHosts(null);
            }
        }
        finally
        {
            readingDetails = false;
            if (menuOpened && !closed)
            {
                UpdateMenu();
                if (version != menuVersion)
                    ReadDetails();
            }
        }
    }

    private bool MenuCurrent(int version)
    {
        return !closed && menuOpened && menuVersion == version;
    }

    private async Task SetStartup(bool enabled)
    {
        if (closed || sessionEnding || !startup || changingStartup)
            return;
        startupVersion++;
        changingStartup = true;
        UpdateMenu();
        try
        {
            bool? actual = await command.SetStartup(enabled);
            if (!closed)
            {
                startup = startupKnown = actual.HasValue;
                startupOn = actual.GetValueOrDefault();
                if (failure == "自启设置失败")
                    failure = null;
            }
        }
        catch (Exception)
        {
            if (!closed)
                failure = "自启设置失败";
        }
        finally
        {
            changingStartup = false;
            if (!closed)
                UpdateMenu();
        }
    }

    private static string FailureFor(string action)
    {
        if (action == "open")
            return "工作台打开失败";
        if (action == "stop")
            return "退出未完成";
        return "后台异常";
    }

    private void UpdateMenu()
    {
        bool recovering = retryTimer != null || runningCommand == "recover";
        bool busy = recovering || runningCommand == "status" || runningCommand == "stop";
        bool uncertain = worker != null && unconfirmed;
        string status = runningCommand == "stop" ? "正在退出"
            : recovering ? "正在恢复"
            : runningCommand == "status" ? "正在核对"
            : failure ?? (uncertain ? "状态未确认" : worker != null ? "运行中" : "后台未运行");
        MenuHealth health = busy ? MenuHealth.Busy : failure != null ? MenuHealth.Failed
            : uncertain ? MenuHealth.Busy : worker != null ? MenuHealth.Running : MenuHealth.Idle;
        menu.Status(status, health);
        notification.Text = "EchoMemo · " + status;
        bool available = !sessionEnding && runningCommand == null;
        menu.OpenItem.Text = worker != null ? "打开工作台" : "重试启动后台";
        menu.OpenItem.Enabled = available && !stopRequested && !recovering;
        menu.StartupItem.Visible = startup;
        menu.StartupItem.Enabled = !sessionEnding && startupKnown && !changingStartup;
        menu.StartupItem.Checked = startupOn;
        menu.ExitItem.Enabled = available;
    }

    private async void SessionChanged(bool? endSession)
    {
        if (endSession == true)
            CloseTray();
        else
        {
            sessionEnding = !endSession.HasValue;
            if (sessionEnding)
            {
                CancelRetry();
                CancelLeftClick();
            }
            else if (!notification.Visible && runningCommand == null)
                await RunCommand("status");
            else
            {
                ScheduleRetry();
                CheckStoppedWorker();
            }
            if (!closed)
                UpdateMenu();
        }
    }

    private void CloseTray()
    {
        if (closed)
            return;
        closed = true;
        menu.Close();
        notification.Visible = false;
        ExitThread();
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            closed = true;
            CancelRetry();
            CancelLeftClick();
            DetachWorker();
            stopWait.Unregister(null);
            stopSignal.Dispose();
            notification.Dispose();
            menu.Dispose();
            icon.Dispose();
            session.DestroyHandle();
        }
        base.Dispose(disposing);
    }

    [DllImport("user32.dll")]
    private static extern bool SetForegroundWindow(IntPtr window);

    private sealed class SessionWindow : NativeWindow
    {
        private readonly Action<bool?> sessionChanged;

        internal SessionWindow(string name, Action<bool?> sessionChanged)
        {
            this.sessionChanged = sessionChanged;
            CreateHandle(new CreateParams { Caption = name });
        }

        protected override void WndProc(ref Message message)
        {
            const int WmQueryEndSession = 0x0011;
            const int WmEndSession = 0x0016;
            if (message.Msg == WmQueryEndSession)
            {
                sessionChanged(null);
                message.Result = new IntPtr(1);
            }
            else
            {
                if (message.Msg == WmEndSession)
                    sessionChanged(message.WParam != IntPtr.Zero);
                base.WndProc(ref message);
            }
        }
    }

    private sealed class ProcessWait : WaitHandle
    {
        private ProcessWait(SafeWaitHandle handle)
        {
            SafeWaitHandle = handle;
        }

        internal static ProcessWait Open(int pid, long created)
        {
            const uint Synchronize = 0x00100000;
            const uint QueryLimitedInformation = 0x1000;
            SafeWaitHandle handle = OpenProcess(Synchronize | QueryLimitedInformation, false, pid);
            bool acquired = false;
            try
            {
                long actual, exited, kernel, user;
                if (handle.IsInvalid || !GetProcessTimes(handle, out actual, out exited, out kernel, out user))
                    throw new Win32Exception();
                if (actual != created)
                    throw new InvalidDataException("后台 PID 已由其他进程使用。");
                acquired = true;
                return new ProcessWait(handle);
            }
            finally
            {
                if (!acquired)
                    handle.Dispose();
            }
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern SafeWaitHandle OpenProcess(uint access, bool inherit, int pid);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool GetProcessTimes(SafeWaitHandle process, out long created,
            out long exited, out long kernel, out long user);
    }
}
