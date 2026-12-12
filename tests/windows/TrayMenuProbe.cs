using System;
using System.Drawing;
using System.Windows.Forms;

internal static class TrayMenuProbe
{
    [STAThread]
    static void Main()
    {
        Application.EnableVisualStyles();
        using (var menu = new TrayMenu())
        {
            var work = Screen.PrimaryScreen.WorkingArea;
            menu.Status("后台运行中", MenuHealth.Running);
            menu.Connections(new TrayHost[0]);
            menu.Show(new Point(work.Right - 5, work.Bottom - 5));
            Application.DoEvents();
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
        }
    }
}
