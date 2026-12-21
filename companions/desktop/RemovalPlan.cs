using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

namespace BridgeRemoval
{
    sealed class RemovalPlan : IDisposable
    {
        sealed class Item
        {
            internal string Name, From, To, Id, Digest;
            internal long Length;
            internal FileStream Stream;
        }

        const string Self = "卸载 Bridge Studio.exe";
        const string Manifest = "MANIFEST.json";
        const string Schema = "BridgeRemoval/1";
        readonly RemovalFiles files;
        readonly List<Item> actions = new List<Item>();
        readonly List<string> kept = new List<string>();
        readonly StringBuilder snapshot = new StringBuilder();
        string identity, marker, vaultId, vault, instance;
        bool restore;
        internal string Summary, Digest, Ticket, Details;
        internal int Count { get { return actions.Count; } }
        internal int Result { get { return kept.Count == 0 ? 0 : 5; } }
        internal static readonly string Root = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
        static readonly Encoding Utf8 = new UTF8Encoding(false, true);

        internal RemovalPlan() { files = new RemovalFiles(Root); }
        public void Dispose() { files.Dispose(); }
        static void Check(bool ok, string message) { RemovalFiles.Require(ok, message); }
        static string Hash(string value) { return RemovalFiles.Hash(Utf8.GetBytes(value)); }
        static string UserSid()
        {
            using (var user = WindowsIdentity.GetCurrent()) return user.User.Value;
        }
        static string Instance { get { return "BridgeStudio-" + Hash((Root + "\\").ToUpperInvariant() + "|" + UserSid()).ToUpperInvariant(); } }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool WaitNamedPipe(string name, uint timeout);

        internal static int Exclusive(Func<int> action)
        {
            using (var gate = new Mutex(false, @"Global\" + Instance + "-startup"))
            {
                bool entered;
                try { entered = gate.WaitOne(0); }
                catch (AbandonedMutexException) { entered = true; }
                Check(entered, "本副本正在启动或维护，请稍后重试。");
                try { return action(); }
                finally { gate.ReleaseMutex(); }
            }
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        static extern Microsoft.Win32.SafeHandles.SafeProcessHandle OpenProcess(uint access, bool inherit, int pid);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool QueryFullProcessImageName(Microsoft.Win32.SafeHandles.SafeProcessHandle process,
                                                      uint flags, StringBuilder path, ref uint length);

        internal static string ProcessImage(int pid)
        {
            // PROCESS_QUERY_LIMITED_INFORMATION only. No module enumeration or fallback on failure.
            using (var process = OpenProcess(0x1000, false, pid))
            {
                var path = new StringBuilder(32768);
                uint length = (uint)path.Capacity;
                Check(!process.IsInvalid && QueryFullProcessImageName(process, 0, path, ref length)
                      && length > 0 && length < path.Capacity && Path.IsPathRooted(path.ToString()),
                      "无法核实相关进程的运行位置，已停止。请检查进程状态后重新预览。");
                return Path.GetFullPath(path.ToString());
            }
        }

        static void Idle()
        {
            const string message = "请先关闭本副本的桌面、独立后台和命令行，然后重试。";
            Mutex gui;
            if (Mutex.TryOpenExisting(@"Local\" + Instance, out gui)) { gui.Dispose(); throw new IOException(message); }
            bool pipe = WaitNamedPipe(@"\\.\pipe\" + Instance, 1);
            int error = Marshal.GetLastWin32Error();
            Check(!pipe && error == 2, message);
            foreach (string name in new[] { "Bridge Studio", "python", "pythonw" })
                foreach (Process p in Process.GetProcessesByName(name))
                    using (p)
                    {
                        string path;
                        try
                        {
                            path = ProcessImage(p.Id);
                        }
                        catch (IOException)
                        {
                            bool exited = false;
                            try { exited = p.HasExited; } catch { exited = false; }
                            if (exited) continue;
                            // 受保护的系统/其他用户 python 进程无法读取镜像路径，它不可能是本副本的进程；跳过。
                            continue;
                        }
                        Check(!path.StartsWith(Root + "\\", StringComparison.OrdinalIgnoreCase), message);
                    }
        }

        internal void Scan(bool undo)
        {
            restore = undo;
            Idle();
            string rootId = files.PinDirectory(Root, false);
            Check(String.Equals(Assembly.GetExecutingAssembly().Location, Path.Combine(Root, Self), StringComparison.Ordinal),
                  "请在原便携包根目录运行未改名的卸载程序。");
            string template;
            using (var reader = new StreamReader(Assembly.GetExecutingAssembly().GetManifestResourceStream("BridgeRemoval.Map"), Utf8))
                template = reader.ReadToEnd();
            string selfId;
            var self = files.Read(Path.Combine(Root, Self), false, false, out selfId);
            string selfHash = RemovalFiles.Hash(self);
            string expected = template.Replace(new string('#', 64), selfHash);
            Check(files.Control(Path.Combine(Root, Manifest), 2097152).SequenceEqual(Utf8.GetBytes(expected)),
                  "本包清单与卸载器不匹配。请使用原包提供的配套文件。");
            var meta = (Dictionary<string, object>)new JavaScriptSerializer().DeserializeObject(expected);
            var map = (Dictionary<string, object>)meta["files"];
            Check((string)meta["profile"] == "portable-win" && (string)map[Self] == selfHash && map.Remove(Self)
                  && map.ContainsKey("Bridge Studio.exe") && map.ContainsKey("runtime/python.exe"), "包身份无效。");
            identity = Hash(Schema + "\n" + expected);
            instance = Hash(Root.ToUpperInvariant() + "\n" + rootId + "\n" + identity);
            vault = Path.Combine(Root, ".bridge-undo-" + identity.Substring(0, 20));
            vaultId = files.PinDirectory(vault, true);
            marker = Path.Combine(vault, "identity.txt");
            if (vaultId != null)
                Check(files.Control(marker, 512).SequenceEqual(Utf8.GetBytes(instance + ":" + vaultId)),
                      "备份目录身份不匹配，已停止。请保留原目录与程序备份。");
            snapshot.AppendLine(instance).AppendLine(vaultId ?? "-").AppendLine(restore ? "restore" : "remove");
            int slot = 0;
            foreach (string name in map.Keys.OrderBy(n => n, StringComparer.Ordinal))
            {
                Check(!Path.IsPathRooted(name) && name.IndexOfAny(new[] { ':', '\\' }) < 0 &&
                      name.Split('/').All(x => x.Length != 0 && x != "." && x != ".."), "内嵌文件名无效。");
                string local = Path.Combine(Root, name.Replace('/', '\\'));
                string saved = Path.Combine(vault, (++slot).ToString("D5") + ".bin");
                string lid, sid = null;
                FileStream live = files.Read(local, true, true, out lid);
                FileStream backup = vaultId == null ? null : files.Read(saved, true, true, out sid);
                Check(live == null || backup == null, "原位和备份同时存在，拒绝覆盖：" + name);
                string hash = (string)map[name];
                FileStream input = live ?? backup;
                string observed = input == null ? "-" : RemovalFiles.Hash(input);
                snapshot.Append(name).Append('|').Append(live != null ? "active" : backup != null ? "saved" : "missing")
                        .Append('|').Append(lid ?? sid).Append('|').AppendLine(observed);
                if (input == null) { kept.Add("缺失，无法恢复：" + name); continue; }
                if (backup != null) Check(observed == hash, "备份校验异常：" + name);
                if (observed != hash) { kept.Add("已修改，原位保留：" + name); continue; }
                if (restore != (backup != null)) continue;
                if (restore) files.PinDirectory(Path.GetDirectoryName(local), false);
                actions.Add(new Item { Name = name, From = restore ? saved : local, To = restore ? local : saved,
                    Id = lid ?? sid, Stream = input, Length = input.Length, Digest = hash });
            }
            // Disable launchers first. Restore them last and never replace existing files.
            actions.Sort(delegate(Item a, Item b) {
                int cmp = Priority(a.Name).CompareTo(Priority(b.Name));
                if (cmp == 0) cmp = String.CompareOrdinal(a.Name, b.Name);
                return restore ? -cmp : cmp;
            });
            Digest = Hash(snapshot.ToString());
            string verb = restore ? "恢复" : "卸载";
            Summary = "Bridge Studio " + meta["version"] + "  ·  " + verb + "预览\r\n" + Root + "\r\n" +
                "待" + verb + " " + Count + " 个程序文件（" + (actions.Sum(x => x.Length) / 1048576.0).ToString("F1") +
                " MiB），其中插件文件 " + actions.Count(x => x.Name.StartsWith("plugins/")) + " 个；变更或缺失 " + kept.Count + " 个。\r\n" +
                "保留：配置、.state、库、工作流、用户文件、非随包插件、修改项、卸载器和清单。\r\n" +
                "同卷备份（长期保留，不释放磁盘空间）：" + vault + "\r\n计划摘要：" + Digest;
            Details = String.Join("\r\n", kept.Concat(actions.Select(x => verb + "：" + x.Name)));
        }

        static int Priority(string name)
        {
            if (name == "Bridge Studio.exe") return 0;
            if (name == "runtime/python.exe" || name == "py/main.py" || name.EndsWith(".cmd")) return 1;
            return 2;
        }

        internal string Preview()
        {
            string raw = Digest + "|" + DateTime.UtcNow.Ticks + "|" + Guid.NewGuid().ToString("N");
            Ticket = Convert.ToBase64String(ProtectedData.Protect(Utf8.GetBytes(raw), Utf8.GetBytes(instance), DataProtectionScope.CurrentUser));
            return Ticket;
        }

        static void Record(FileStream log, string line)
        {
            byte[] bytes = Utf8.GetBytes(line + "\n");
            log.Write(bytes, 0, bytes.Length);
            log.Flush(true);
        }

        internal void Commit(string ticket)
        {
            Check(Count > 0 && !String.IsNullOrEmpty(ticket) && ticket.Length <= 4096, "没有可执行计划或缺少确认票据。");
            string[] proof = Utf8.GetString(ProtectedData.Unprotect(Convert.FromBase64String(ticket), Utf8.GetBytes(instance),
                                           DataProtectionScope.CurrentUser)).Split('|');
            long time;
            Guid nonce;
            Check(proof.Length == 3 && proof[0] == Digest, "计划或文件已变化，请重新预览。");
            Check(Int64.TryParse(proof[1], out time) && time <= DateTime.UtcNow.Ticks &&
                  DateTime.UtcNow.Ticks - time <= TimeSpan.FromMinutes(5).Ticks, "确认已过期，请重新预览。");
            Check(Guid.TryParseExact(proof[2], "N", out nonce), "确认无效。");
            string record = Path.Combine(vault, nonce.ToString("N") + ".txn");
            Check(record.Length < 248 && marker.Length < 248, "事务路径过长，请使用较短的安装目录。");
            files.CheckSpace();
            Idle();
            if (vaultId == null)
            {
                vaultId = files.NewDirectory(vault);
                using (var stamp = new FileStream(marker, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                {
                    byte[] data = Utf8.GetBytes(instance + ":" + vaultId);
                    stamp.Write(data, 0, data.Length);
                    stamp.Flush(true);
                }
            }
            using (var log = new FileStream(record, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                Record(log, Schema + " " + instance + " " + Digest + " " + (restore ? "restore" : "remove") + " " + Count);
                foreach (Item item in actions)
                {
                    files.Move(item.Stream, item.From, item.To, item.Id, item.Length, item.Digest);
                    Record(log, "OK " + item.Id + " " + item.Name);
                }
                Record(log, "COMPLETE");
            }
        }
    }
}
