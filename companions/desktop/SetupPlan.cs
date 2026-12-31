using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

namespace BridgeRemoval
{
    sealed class SetupPlan
    {
        const string Manifest = "MANIFEST.json";
        const string Pending = ".bridge-setup.pending";
        const string App = "Bridge Studio.exe";
        const string Prefix = "BridgeStudio/";
        readonly byte[] payload;
        readonly string digest;
        readonly Dictionary<string, string> incoming;
        internal readonly Version Version;

        static void Check(bool ok, string message) { RemovalFiles.Require(ok, message); }
        static byte[] Bytes(Stream source)
        {
            using (source)
            using (var buffer = new MemoryStream())
            {
                source.CopyTo(buffer);
                return buffer.ToArray();
            }
        }

        static Dictionary<string, string> Map(byte[] data, out Version version)
        {
            var meta = (Dictionary<string, object>)new JavaScriptSerializer().DeserializeObject(Encoding.UTF8.GetString(data));
            var names = (Dictionary<string, object>)meta["files"];
            version = new Version((string)meta["version"]);
            Check((string)meta["profile"] == "portable-win" && names.ContainsKey(App)
                && names.ContainsKey("runtime/python.exe") && names.ContainsKey("卸载 Bridge Studio.exe"),
                "仅支持完整的 Windows 便携包或安装版。");
            var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (var pair in names)
            {
                string name = pair.Key;
                Check(!Path.IsPathRooted(name) && name.Split('/').All(n => n.Length > 0 && n != "." && n != ".."
                    && n.TrimEnd(' ', '.') == n && n.IndexOfAny(Path.GetInvalidFileNameChars()) < 0),
                    "发行清单路径异常。");
                map.Add(name, (string)pair.Value);
            }
            return map;
        }

        internal SetupPlan()
        {
            payload = Bytes(Assembly.GetExecutingAssembly().GetManifestResourceStream("BridgeSetup.Zip"));
            Check(RemovalFiles.Hash(payload) == SetupIdentity.Archive, "安装包校验失败，请重新下载。");
            using (var zip = new ZipArchive(new MemoryStream(payload)))
            {
                byte[] manifest = Bytes(zip.GetEntry(Prefix + Manifest).Open());
                digest = RemovalFiles.Hash(manifest);
                incoming = Map(manifest, out Version);
                incoming.Add(Manifest, digest);
                Check(zip.Entries.Count == incoming.Count, "安装包文件数不符。");
                foreach (var pair in incoming)
                    Check(RemovalFiles.Hash(Bytes(zip.GetEntry(Prefix + pair.Key).Open())) == pair.Value,
                        "安装包文件损坏：" + pair.Key);
            }
        }

        // Moves never replace a file. Keep the original handles until activation succeeds.
        sealed class Change
        {
            internal string From, To, Id, Hash;
            internal FileStream File;
        }

        static Change Open(RemovalFiles fs, string path, bool optional)
        {
            string id;
            var f = fs.Read(path, true, optional, out id);
            if (f == null) return null;
            return new Change { From = path, File = f, Id = id, Hash = RemovalFiles.Hash(f) };
        }

        static void EnsureDirectory(RemovalFiles fs, string path)
        {
            if (fs.PinDirectory(path, true) != null) return;
            EnsureDirectory(fs, Path.GetDirectoryName(path));
            fs.NewDirectory(path);
        }

        Dictionary<string, string> Previous(Change old, string root)
        {
            bool published = old.Hash == digest || SetupIdentity.Portable.Contains(old.Hash);
            Check(old.File.Length <= 2097152 && (published || old.Hash == Registration.Receipt(root)), "无法核实旧版清单。请保留原目录，在新目录安装。");
            old.File.Position = 0;
            byte[] data;
            using (var reader = new BinaryReader(old.File, Encoding.UTF8, true)) data = reader.ReadBytes((int)old.File.Length);
            Version previous;
            var map = Map(data, out previous);
            Check(previous <= Version, "此目录中的版本更高。请勿降级，以免旧程序写入新版数据。");
            // A local receipt cannot grant ownership of any path outside the new payload.
            if (!published)
                foreach (var key in map.Keys.Where(k => !incoming.ContainsKey(k)).ToList()) map.Remove(key);
            return map;
        }

        static int Priority(string name)
        {
            return name == App ? 2 : name == "runtime/python.exe" || name.EndsWith(".cmd") ? 1 : 0;
        }

        internal string Install(string directory, Action<string> report)
        {
            // Two fresh installs in different folders still compete for one Apps entry.
            using (var single = new Mutex(false, @"Local\LeafOwO.BridgeStudio.Setup"))
            {
                bool entered;
                try { entered = single.WaitOne(0); }
                catch (AbandonedMutexException) { entered = true; }
                Check(entered, "另一个安装程序正在运行。");
                try { return InstallExclusive(directory, report); }
                finally { single.ReleaseMutex(); }
            }
        }

        static void WritePendingManifest(string root)
        {
            string marker = Path.Combine(root, Pending);
            string temp = marker + "." + Guid.NewGuid().ToString("N") + ".tmp";
            try
            {
                File.Copy(Path.Combine(root, Manifest), temp, false);
                if (File.Exists(marker)) File.Replace(temp, marker, null);
                else File.Move(temp, marker);
            }
            finally
            {
                try { if (File.Exists(temp)) File.Delete(temp); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }

        string InstallExclusive(string directory, Action<string> report)
        {
            string root = Path.GetFullPath(directory).TrimEnd('\\');
            var gate = new MaintenanceGate(root);
            string warning = "";
            gate.Exclusive(delegate {
                Registration.Check(root);
                gate.Idle();
                string stage = Path.Combine(root, ".bridge-setup-" + Guid.NewGuid().ToString("N"));
                using (var fs = new RemovalFiles(root))
                {
                    report("正在核对原目录和程序文件…");
                    EnsureDirectory(fs, root);
                    Apply(fs, root, stage, gate, report);
                }
                try { Directory.Delete(stage, false); }
                catch (IOException) { warning = "有程序暂存文件保留在 " + stage; }
                catch (UnauthorizedAccessException) { warning = "有程序暂存文件保留在 " + stage; }
                try
                {
                    Registration.Install(root, Version.ToString(), digest);
                }
                catch (Exception failure)
                {
                    string detail = "";
                    try { WritePendingManifest(root); }
                    catch (Exception recovery) { detail = " pending 标记写入失败：" + recovery.GetType().Name; }
                    throw new InvalidOperationException("程序文件已切换，但 Windows 安装登记未完成。请保留安装目录，修复登记后使用同一安装包重试。" + detail, failure);
                }
                try { File.Delete(Path.Combine(root, Pending)); }
                catch (IOException) { warning = "安装登记已完成，但 pending 标记暂未清理。请使用同一安装包重试清理。"; }
                catch (UnauthorizedAccessException) { warning = "安装登记已完成，但 pending 标记暂未清理。请使用同一安装包重试清理。"; }
                try { Registration.CreateShortcut(root); }
                catch (Exception ex) { warning += "\r\n未创建开始菜单入口，请从安装目录启动。\r\n" + ex.Message; }
                return 0;
            });
            return warning;
        }

        Change Stage(RemovalFiles fs, ZipArchive zip, string name, string path)
        {
            using (var dst = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            using (var src = zip.GetEntry(Prefix + name).Open())
            {
                src.CopyTo(dst);
                dst.Flush(true);
            }
            var next = Open(fs, path, false);
            Check(next.Hash == incoming[name], "写入校验失败：" + name);
            return next;
        }

        void Apply(RemovalFiles fs, string root, string stage, MaintenanceGate gate, Action<string> report)
        {
            string control = Path.Combine(root, Manifest);
            string marker = Path.Combine(root, Pending);
            var old = Open(fs, control, true);
            var pending = Open(fs, marker, true);
            Check(pending == null || pending.Hash == digest, "该目录有未完成的安装，请使用上次的安装包重试。");
            Check(old != null || pending != null || !Directory.EnumerateFileSystemEntries(root).Any(),
                  "请选择空目录，或选择旧版 Bridge Studio.exe 和 MANIFEST.json 所在的目录。");
            var previous = old == null ? new Dictionary<string, string>() : Previous(old, root);
            var outgoing = new List<Change>();
            var needed = new List<string>();
            var names = previous.Keys.Union(incoming.Keys, StringComparer.OrdinalIgnoreCase);
            foreach (string name in names.OrderByDescending(Priority))
            {
                if (name == Manifest) continue;
                string local = Path.Combine(root, name.Replace('/', '\\'));
                Check(local.Length < 248, "路径过长，请选用更短的安装目录。");
                var live = Open(fs, local, true);
                string before, after;
                bool known = previous.TryGetValue(name, out before);
                bool wanted = incoming.TryGetValue(name, out after);
                if (live != null)
                {
                    if (pending != null && wanted && live.Hash == after) continue;
                    Check(known && live.Hash == before, "检测到本地改动或同名文件，已停止。请先另存并核对：" + name);
                    if (wanted && after == before && Priority(name) == 0) continue;
                    live.To = Path.Combine(stage, "old-" + outgoing.Count);
                    outgoing.Add(live);
                }
                if (wanted) needed.Add(name);
            }
            // Stage on the same volume. A pending manifest permits a retry after power loss.
            report("正在准备并验证新版本…");
            using (var zip = new ZipArchive(new MemoryStream(payload)))
            {
                long bytes = zip.Entries.Sum(e => e.Length);
                Check(new DriveInfo(Path.GetPathRoot(root)).AvailableFreeSpace > bytes + 16777216, "安装盘空间不足。");
                if (pending == null)
                {
                    // Mark fresh installs before creating any staging directories, too.
                    pending = Stage(fs, zip, Manifest, marker);
                }
                fs.NewDirectory(stage);
                var additions = new List<Change>();
                foreach (string name in needed.OrderBy(Priority))
                {
                    string target = Path.Combine(root, name.Replace('/', '\\'));
                    EnsureDirectory(fs, Path.GetDirectoryName(target));
                    string slot = Path.Combine(stage, "new-" + additions.Count);
                    var next = Stage(fs, zip, name, slot);
                    next.To = target;
                    additions.Add(next);
                }
                gate.Idle();
                report("正在更新程序和开始菜单…");
                if (old != null)
                {
                    old.To = Path.Combine(stage, "old-manifest");
                    outgoing.Add(old);
                }
                // Publish the manifest last. An interrupted switch can only resume with this payload.
                pending.To = control;
                additions.Add(pending);
                var changes = outgoing.Concat(additions).ToArray();
                int moved = 0;
                try
                {
                    foreach (var item in changes)
                    {
                        long length = item.File.Length;
                        fs.Rename(item.File, item.From, item.To, item.Id, length, item.Hash);
                        ++moved; // The rename took effect even if verification now fails.
                        fs.Verify(item.File, item.To, item.Id, length, item.Hash);
                    }
                }
                catch (Exception failure)
                {
                    try
                    {
                        // Do not restore old entry points across a failed rollback.
                        while (moved > 0)
                        {
                            var item = changes[--moved];
                            fs.Move(item.File, item.To, item.From, item.Id, item.File.Length, item.Hash);
                        }
                    }
                    catch (Exception rollback)
                    {
                        throw new AggregateException("安装和回滚均失败。请保留暂存目录并使用同一安装包重试。", failure, rollback);
                    }
                    throw;
                }
                // The manifest is live. A retained slot makes the stage deletion report a warning.
                try
                {
                    foreach (var item in outgoing) fs.Discard(item.File, item.To, item.Id, item.Hash);
                }
                catch (IOException) { return; }
                catch (UnauthorizedAccessException) { return; }
                catch (InvalidDataException) { return; }
            }
        }
    }
}
