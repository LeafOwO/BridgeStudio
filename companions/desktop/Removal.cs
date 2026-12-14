using System;
using System.Drawing;
using System.Linq;
using System.Runtime.Versioning;
using System.Text;
using System.Windows.Forms;

[assembly: TargetFramework(".NETFramework,Version=v4.8")]
namespace BridgeRemoval
{
    static class Removal
    {
        const string Title = "Bridge Studio · 保留数据卸载与恢复";

        [STAThread]
        static int Main(string[] args)
        {
            bool ui = args.Length == 0;
            try
            {
                if (ui)
                {
                    Application.EnableVisualStyles();
                    Application.SetCompatibleTextRenderingDefault(false);
                }
                else
                {
                    // A WinExe may have redirected pipes but no attached console.
                    var utf8 = new UTF8Encoding(false);
                    Console.SetOut(new System.IO.StreamWriter(Console.OpenStandardOutput(), utf8) { AutoFlush = true });
                    Console.SetError(new System.IO.StreamWriter(Console.OpenStandardError(), utf8) { AutoFlush = true });
                }
                return RemovalPlan.Exclusive(delegate { return Run(args); });
            }
            catch (Exception ex)
            {
                string text = "操作未完成。请保留当前目录和程序备份，排除原因后重新预览。\r\n" + ex.Message;
                if (ui) MessageBox.Show(text, Title, MessageBoxButtons.OK, MessageBoxIcon.Warning);
                else Console.Error.WriteLine(text);
                return 1;
            }
        }

        static int Run(string[] args)
        {
            bool ui = args.Length == 0;
            bool restore = !ui && args[0] == "--restore";
            var options = args.Skip(restore ? 1 : 0).ToArray();
            bool preview = options.Length == 1 && options[0] == "--dry-run";
            if (!ui && !preview && !(options.Length == 2 && options[0] == "--apply"))
            {
                Console.Error.WriteLine("[--restore] --dry-run | [--restore] --apply <本次预览票据>");
                return 2;
            }
            if (ui)
            {
                var answer = MessageBox.Show("是否卸载框架和随包插件？\r\n\r\n是：预览卸载（用户数据原位保留）\r\n否：预览恢复程序\r\n取消：退出\r\n\r\n此步骤不修改任何文件。",
                    Title, MessageBoxButtons.YesNoCancel, MessageBoxIcon.Question, MessageBoxDefaultButton.Button3);
                if (answer == DialogResult.Cancel) return 0;
                restore = answer == DialogResult.No;
            }
            string ticket;
            if (ui || preview)
            {
                using (var plan = new RemovalPlan())
                {
                    plan.Scan(restore);
                    if (preview)
                    {
                        Console.WriteLine(plan.Summary);
                        Console.WriteLine(plan.Details);
                        Console.WriteLine("COUNT=" + plan.Count);
                        if (plan.Count > 0) Console.WriteLine("TICKET=" + plan.Preview());
                        return plan.Result;
                    }
                    if (!Confirm(plan, restore)) return 0;
                    ticket = plan.Preview();
                }
            }
            else ticket = options[1];
            using (var plan = new RemovalPlan())
            {
                plan.Scan(restore);
                plan.Commit(ticket);
                string result = (plan.Result == 0 ? "操作完成。" : "仅部分完成：有已改动或缺失的文件，未覆盖。") +
                    "已核验并" + (restore ? "恢复 " : "移入程序备份 ") + plan.Count + " 项。\r\n用户文件原位保留。" +
                    (restore ? "" : "再次双击本工具可恢复。保留备份期间不释放对应磁盘空间。");
                if (ui) MessageBox.Show(result, Title, MessageBoxButtons.OK, MessageBoxIcon.Information);
                else Console.WriteLine(result);
                return plan.Result;
            }
        }

        static bool Confirm(RemovalPlan plan, bool restore)
        {
            using (var form = new Form { Text = Title, StartPosition = FormStartPosition.CenterScreen,
                       ClientSize = new Size(820, 550), MinimumSize = new Size(630, 430), AutoScaleMode = AutoScaleMode.Dpi })
            {
                var text = new TextBox { Dock = DockStyle.Fill, Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical,
                    BackColor = Color.White, Text = plan.Summary + "\r\n\r\n" + plan.Details };
                var panel = new FlowLayoutPanel { Dock = DockStyle.Bottom, Height = 52, Padding = new Padding(6), FlowDirection = FlowDirection.RightToLeft };
                var cancel = new Button { Text = "取消", Width = 100, Height = 32, DialogResult = DialogResult.Cancel };
                var apply = new Button { Text = restore ? "确认恢复程序" : "确认卸载，保留数据", Width = 190, Height = 32,
                    Enabled = plan.Count > 0, DialogResult = DialogResult.OK };
                panel.Controls.Add(cancel);
                panel.Controls.Add(apply);
                form.Controls.Add(text);
                form.Controls.Add(panel);
                form.CancelButton = cancel;
                form.AcceptButton = cancel;
                form.Shown += delegate { text.Select(0, 0); cancel.Focus(); };
                return form.ShowDialog() == DialogResult.OK;
            }
        }
    }
}
