using System;
using System.Drawing;
using System.Windows.Forms;

internal static class TrayMenuProbe
{
    [STAThread]
    static void Main()
    {
        Application.EnableVisualStyles();
        var work = Screen.PrimaryScreen.WorkingArea;
        var click = new Point(work.Right - 5, work.Bottom - 5);
        using (var menu = new TrayMenu(() => click))
        {
            menu.Status("后台运行中", MenuHealth.Running);
            menu.Connections(new TrayHost[0]);
            menu.Show(click, ToolStripDropDownDirection.AboveLeft);
            Application.DoEvents();
            if (menu.Right != click.X || menu.Bottom != click.Y)
                throw new Exception("The first popup moved away from the click after DPI scaling");
            Size original = menu.Size;
            using (var first = new Bitmap(menu.Width, menu.Height))
            using (var second = new Bitmap(menu.Width, menu.Height))
            {
                menu.DrawToBitmap(first, menu.ClientRectangle);
                menu.Status("后台运行时", MenuHealth.Running);
                menu.DrawToBitmap(second, menu.ClientRectangle);
                bool changed = false;
                for (int y = 0; y < menu.Items[0].Bounds.Bottom; y++)
                    for (int x = 0; x < menu.Width; x++)
                        changed |= first.GetPixel(x, y) != second.GetPixel(x, y);
                if (!changed) throw new Exception("The final status character was clipped");
            }
            if (menu.ConnectionsItem.DropDownItems.Count != 0)
                throw new Exception("An empty connection list must have no submenu entries");

            string longName = new string('长', 100);
            menu.Connections(new[] {
                new TrayHost { Name = "Codex", Version = "1", Count = 2 },
                new TrayHost { Name = longName, Version = "2", Count = 1 }
            });
            menu.ConnectionsItem.ShowDropDown();
            Application.DoEvents();
            var list = menu.ConnectionsItem.DropDown;
            if (menu.Size != original || !work.Contains(menu.Bounds) || !work.Contains(list.Bounds))
                throw new Exception("The menu changed size or crossed the screen edge");
            if (list.Items.Count != 2 || !menu.ConnectionsItem.Text.Contains("3"))
                throw new Exception("Connected assistants and their total must remain available");

            // Match Tray.CloseTray: dismiss the open popup before disposing its native window.
            menu.Close();

            foreach (Screen screen in Screen.AllScreens)
            {
                work = screen.WorkingArea;
                click = new Point(work.Left + 5, work.Top + 5);
                menu.Show(click, ToolStripDropDownDirection.AboveLeft);
                Application.DoEvents();
                if (menu.Location != click || !work.Contains(menu.Bounds))
                    throw new Exception("The menu must flip at the top and left edges of the clicked screen");
                menu.Close();

                click = new Point(work.Right - 5, screen.Bounds.Bottom - 1);
                menu.Show(click, ToolStripDropDownDirection.AboveLeft);
                Application.DoEvents();
                if (menu.Right != click.X || menu.Bottom != Math.Min(click.Y, work.Bottom) ||
                    !work.Contains(menu.Bounds))
                    throw new Exception("The menu must stay above the taskbar on the clicked screen");
                menu.Close();
            }
        }
    }
}
