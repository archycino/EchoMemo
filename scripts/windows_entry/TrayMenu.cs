using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Globalization;
using System.Linq;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using Microsoft.Win32;

internal enum MenuHealth { Idle, Running, Busy, Failed }

internal sealed class TrayMenu : ContextMenuStrip
{
    internal const int LogicalWidth = 188;
    internal readonly ToolStripMenuItem OpenItem = new ToolStripMenuItem("打开工作台");
    internal readonly ToolStripMenuItem StartupItem = new ToolStripMenuItem("开机自启");
    internal readonly ToolStripMenuItem ExitItem = new ToolStripMenuItem("退出 EchoMemo");
    internal readonly ToolStripMenuItem ConnectionsItem = new ToolStripMenuItem();
    private readonly ToolStripLabel state = new ToolStripLabel { TextAlign = ContentAlignment.MiddleLeft, AutoSize = false };
    private readonly ContextMenuStrip connections = new ContextMenuStrip { ShowImageMargin = false, ShowItemToolTips = true };
    private readonly Func<Point> clickPosition;
    private readonly bool? darkOverride;
    private readonly Font emphasis;
    private MenuRenderer renderer;
    private HostRow[] rows = new HostRow[0];
    private MenuHealth health;
    private int dpi = 96;
    private Point popupLocation;

    internal TrayMenu(Func<Point> clickPosition, bool? dark = null)
    {
        this.clickPosition = clickPosition;
        darkOverride = dark;
        emphasis = new Font(Font, FontStyle.Bold);
        OpenItem.Font = emphasis;
        ConnectionsItem.DropDown = connections;
        Items.AddRange(new ToolStripItem[] { state, ConnectionsItem, new ToolStripSeparator(),
            OpenItem, StartupItem, new ToolStripSeparator(), ExitItem });
        connections.Opening += delegate { FitConnections(); };
        connections.Opened += delegate { StyleWindow(connections); };
        SizeItems();
        UpdateTheme();
        Status("后台未运行", MenuHealth.Idle);
        Connections(null);
    }

    internal void Status(string text, MenuHealth value)
    {
        health = value;
        state.Text = text;
        state.AccessibleName = text;
        state.Invalidate();
    }

    internal void Connections(TrayHost[] hosts, bool pending = false)
    {
        HostRow[] current = hosts == null ? new HostRow[0] : hosts
            .Where(host => host != null && host.Count > 0 && !String.IsNullOrWhiteSpace(host.Name))
            .GroupBy(host => new { Name = host.Name.Trim(), Version = (host.Version ?? "").Trim() })
            .Select(group => new HostRow
            {
                Name = group.Key.Name + (group.Key.Version.Length == 0 ? "" : " " + group.Key.Version),
                Count = group.Sum(host => (long)host.Count)
            })
            .OrderBy(row => row.Name, StringComparer.CurrentCultureIgnoreCase).ToArray();
        ConnectionsItem.Text = hosts == null ? (pending ? "助手连接 · 核对中" : "助手连接 · 未知")
            : current.Length == 0 ? "助手连接 · 无" : "助手连接（" + current.Sum(row => row.Count) + "）";
        ConnectionsItem.Enabled = current.Length != 0;
        if (current.Length == rows.Length &&
            current.Zip(rows, (left, right) => left.Name == right.Name && left.Count == right.Count).All(equal => equal))
            return;
        rows = current;
        FitConnections();
    }

    protected override void OnOpening(System.ComponentModel.CancelEventArgs e)
    {
        UpdateTheme();
        StyleWindow(this);
        // WinForms initially places the previous-sized popup, sometimes on an
        // adjacent monitor. Measure on the clicked monitor while still hidden.
        Point click = clickPosition();
        Screen screen = Screen.FromPoint(click);
        Rectangle work = screen.WorkingArea;
        if (!screen.Equals(Screen.FromHandle(Handle)))
            Location = work.Location;
        int monitorDpi = GetDpiForWindow(Handle);
        dpi = monitorDpi > 0 ? monitorDpi : 96;
        SizeItems();
        Size = GetPreferredSize(Size.Empty);
        popupLocation = new Point(PlaceEdge(click.X, Width, work.Left, work.Right),
                                  PlaceEdge(click.Y, Height, work.Top, work.Bottom));
        base.OnOpening(e);
    }

    protected override void OnOpened(EventArgs e)
    {
        // WinForms restores its initial location between Opening and Opened.
        Location = popupLocation;
        base.OnOpened(e);
    }

    private static int PlaceEdge(int anchor, int length, int start, int end)
    {
        int edge = anchor - length >= start ? anchor - length : anchor;
        return Math.Max(start, Math.Min(edge, end - length));
    }

    private void FitConnections()
    {
        var work = Visible ? Screen.FromControl(this).WorkingArea : Screen.FromPoint(Cursor.Position).WorkingArea;
        int maximum = Math.Min(Scale(270), work.Width - Scale(12));
        int gutter = Scale(28);
        int content = rows.Length == 0 ? 0 : rows.Max(row => Measure(row.Name + row.Suffix, Font));
        int width = Math.Min(maximum, Math.Max(Scale(128), content + gutter));
        FixedWidth(connections, width);
        connections.SuspendLayout();
        connections.Items.Clear();
        foreach (HostRow row in rows)
        {
            string full = row.Name + row.Suffix;
            string label = FitText(row.Name, row.Suffix, width - gutter, Font);
            connections.Items.Add(new ToolStripLabel(label)
            {
                AccessibleName = full, TextAlign = ContentAlignment.MiddleLeft,
                ToolTipText = label != full ? full : "", AutoSize = false,
                Size = new Size(width - Scale(8), Scale(27))
            });
        }
        connections.ResumeLayout(true);
        if (connections.Visible)
            connections.Size = connections.GetPreferredSize(Size.Empty);
    }

    private static void FixedWidth(Control popup, int width)
    {
        popup.MinimumSize = Size.Empty;
        popup.MaximumSize = new Size(width, 0);
        popup.MinimumSize = new Size(width, 0);
    }

    private void SizeItems()
    {
        int width = Scale(LogicalWidth);
        FixedWidth(this, width);
        state.Size = new Size(width - Scale(31), Scale(29));
        foreach (ToolStripMenuItem item in Items.OfType<ToolStripMenuItem>())
        {
            item.AutoSize = false;
            item.Size = new Size(width - Scale(4), Scale(29));
        }
    }

    private int Scale(int dip) { return (dip * dpi + 48) / 96; }

    private static int Measure(string text, Font font)
    {
        return TextRenderer.MeasureText(text, font, Size.Empty,
            TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix).Width;
    }

    private static string FitText(string heading, string suffix, int width, Font font)
    {
        if (Measure(heading + suffix, font) <= width)
            return heading + suffix;
        int[] starts = StringInfo.ParseCombiningCharacters(heading);
        int low = 0, high = starts.Length - 1;
        while (low < high)
        {
            int middle = (low + high + 1) / 2;
            if (Measure(heading.Substring(0, starts[middle]) + "…" + suffix, font) <= width)
                low = middle;
            else
                high = middle - 1;
        }
        return heading.Substring(0, starts[low]) + "…" + suffix;
    }

    private void UpdateTheme()
    {
        bool dark = darkOverride.GetValueOrDefault();
        if (!darkOverride.HasValue)
        {
            try
            {
                dark = Object.Equals(Registry.GetValue(
                    @"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                    "AppsUseLightTheme", 1), 0);
            }
            catch (System.Security.SecurityException) { }
            catch (UnauthorizedAccessException) { }
        }
        renderer = new MenuRenderer(this, dark && !SystemInformation.HighContrast, SystemInformation.HighContrast);
        Renderer = connections.Renderer = renderer;
        BackColor = connections.BackColor = renderer.Surface;
        ForeColor = connections.ForeColor = renderer.Text;
    }

    private void StyleWindow(ToolStripDropDown popup)
    {
        int dark = renderer.Dark ? 1 : 0;
        int corner = renderer.HighContrast ? 1 : 3;
        Color border = renderer.Border;
        int color = border.R | (border.G << 8) | (border.B << 16);
        DwmSetWindowAttribute(popup.Handle, 20, ref dark, sizeof(int));
        DwmSetWindowAttribute(popup.Handle, 33, ref corner, sizeof(int));
        DwmSetWindowAttribute(popup.Handle, 34, ref color, sizeof(int));
    }

    protected override void Dispose(bool disposing)
    {
        base.Dispose(disposing);
        if (disposing && emphasis != null)
            emphasis.Dispose();
    }

    private sealed class HostRow
    {
        internal string Name;
        internal long Count;
        internal string Suffix { get { return Count > 1 ? " · " + Count + "个连接" : ""; } }
    }

    private sealed class MenuRenderer : ToolStripProfessionalRenderer
    {
        private readonly TrayMenu owner;
        private readonly Color hover, disabled, selectedText;
        internal readonly Color Surface, Border, Text;
        internal readonly bool Dark, HighContrast;

        internal MenuRenderer(TrayMenu owner, bool dark, bool highContrast)
        {
            this.owner = owner;
            Dark = dark;
            HighContrast = highContrast;
            RoundedEdges = false;
            Surface = highContrast ? SystemColors.Menu : dark ? Color.FromArgb(38, 38, 40) : Color.FromArgb(250, 250, 251);
            Border = highContrast ? SystemColors.MenuText : dark ? Color.FromArgb(78, 78, 81) : Color.FromArgb(216, 218, 223);
            Text = highContrast ? SystemColors.MenuText : dark ? Color.FromArgb(246, 246, 247) : Color.FromArgb(29, 30, 33);
            hover = highContrast ? SystemColors.Highlight : dark ? Color.FromArgb(63, 63, 66) : Color.FromArgb(235, 236, 239);
            disabled = highContrast ? SystemColors.GrayText : dark ? Color.FromArgb(170, 170, 176) : Color.FromArgb(105, 107, 113);
            selectedText = highContrast ? SystemColors.HighlightText : Text;
        }

        protected override void OnRenderToolStripBackground(ToolStripRenderEventArgs e)
        {
            using (var fill = new SolidBrush(Surface))
                e.Graphics.FillRectangle(fill, e.AffectedBounds);
        }

        protected override void OnRenderImageMargin(ToolStripRenderEventArgs e)
        {
            using (var fill = new SolidBrush(Surface))
                e.Graphics.FillRectangle(fill, e.AffectedBounds);
        }

        protected override void OnRenderToolStripBorder(ToolStripRenderEventArgs e)
        {
            using (var pen = new Pen(Border))
                e.Graphics.DrawRectangle(pen, 0, 0, e.ToolStrip.Width - 1, e.ToolStrip.Height - 1);
        }

        protected override void OnRenderMenuItemBackground(ToolStripItemRenderEventArgs e)
        {
            if (!e.Item.Selected && !e.Item.Pressed)
                return;
            using (var fill = new SolidBrush(hover))
                e.Graphics.FillRectangle(fill, new Rectangle(Point.Empty, e.Item.Size));
        }

        protected override void OnRenderItemText(ToolStripItemTextRenderEventArgs e)
        {
            e.TextColor = !e.Item.Enabled ? disabled : e.Item.Selected || e.Item.Pressed ? selectedText : Text;
            if (e.Item is ToolStripMenuItem)
            {
                // WinForms measures a single line at the top of our taller menu rows.
                // Give the text the same vertical bounds as the check mark.
                Rectangle text = e.TextRectangle, row = e.Item.ContentRectangle;
                e.TextRectangle = new Rectangle(text.Left, row.Top, text.Width, row.Height);
            }
            if (e.Item == owner.state)
            {
                e.TextColor = HighContrast ? Text : disabled;
                int diameter = owner.Scale(7);
                int left = e.TextRectangle.Left + owner.Scale(3);
                using (var fill = new SolidBrush(StatusColor()))
                {
                    SmoothingMode old = e.Graphics.SmoothingMode;
                    e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
                    e.Graphics.FillEllipse(fill, left, (e.Item.Height - diameter) / 2, diameter, diameter);
                    e.Graphics.SmoothingMode = old;
                }
                int inset = owner.Scale(16);
                Rectangle text = e.TextRectangle;
                e.TextRectangle = Rectangle.FromLTRB(text.Left + inset, text.Top,
                    e.Item.Width - owner.Scale(3), text.Bottom);
            }
            base.OnRenderItemText(e);
        }

        protected override void OnRenderArrow(ToolStripArrowRenderEventArgs e)
        {
            e.ArrowColor = !e.Item.Enabled ? disabled : e.Item.Selected || e.Item.Pressed ? selectedText : Text;
            base.OnRenderArrow(e);
        }

        protected override void OnRenderSeparator(ToolStripSeparatorRenderEventArgs e)
        {
            int y = e.Item.Height / 2;
            using (var pen = new Pen(Border))
                e.Graphics.DrawLine(pen, owner.Scale(7), y, e.Item.Width - owner.Scale(8), y);
        }

        protected override void OnRenderItemCheck(ToolStripItemImageRenderEventArgs e)
        {
            float unit = owner.dpi / 96f;
            float x = e.ImageRectangle.Left + e.ImageRectangle.Width / 2f;
            float y = e.Item.ContentRectangle.Top + e.Item.ContentRectangle.Height / 2f;
            var smoothing = e.Graphics.SmoothingMode;
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            using (var pen = new Pen(!e.Item.Enabled ? disabled : e.Item.Selected ? selectedText : Text, 1.4f * unit))
                e.Graphics.DrawLines(pen, new[] { new PointF(x - 4.5f * unit, y),
                    new PointF(x - 1.5f * unit, y + 3 * unit), new PointF(x + 4.5f * unit, y - 3.5f * unit) });
            e.Graphics.SmoothingMode = smoothing;
        }

        private Color StatusColor()
        {
            if (HighContrast)
                return Text;
            switch (owner.health)
            {
                case MenuHealth.Running: return Dark ? Color.FromArgb(103, 218, 165) : Color.FromArgb(25, 133, 83);
                case MenuHealth.Busy: return Dark ? Color.FromArgb(252, 194, 88) : Color.FromArgb(170, 100, 5);
                case MenuHealth.Failed: return Dark ? Color.FromArgb(255, 150, 150) : Color.FromArgb(182, 40, 49);
                default: return disabled;
            }
        }
    }

    [DllImport("user32.dll")]
    private static extern int GetDpiForWindow(IntPtr window);

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, int size);
}
