using System;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Win32.SafeHandles;

namespace BridgeDesktop
{
    internal sealed class Conflict : InvalidOperationException
    {
        internal Conflict() : base("服务归属或端口冲突。请先关闭旧实例；未接管或强制结束任何进程。") { }
    }

    // All launchers for the same physical copy serialize discovery, bind and stop.
    // Only the Python host owns the pipe. No PID files, HTTP control routes or broker.
    internal sealed class LocalService : IDisposable
    {
        const string Version = "0.21.8";
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern SafeFileHandle CreateFile(string path, uint access, uint share, IntPtr sa,
                                               uint disposition, uint flags, IntPtr template);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
        static extern uint GetFinalPathNameByHandle(SafeFileHandle file, StringBuilder path, uint size, uint flags);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool WaitNamedPipe(string name, uint timeout);
        [DllImport("kernel32.dll")]
        static extern bool GetNamedPipeServerProcessId(SafePipeHandle pipe, out int pid);
        [DllImport("kernel32.dll")]
        static extern bool GetProcessTimes(IntPtr process, out long created, out long exited, out long kernel, out long user);
        [DllImport("advapi32.dll")]
        static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);
        [StructLayout(LayoutKind.Sequential)]
        struct StartupInfoEx
        {
            public int size;
            public IntPtr reserved, desktop, title;
            public int x, y, width, height, columns, rows, fill, flags;
            public short show, reservedSize;
            public IntPtr reservedData, input, output, error, attributes;
        }
        [StructLayout(LayoutKind.Sequential)]
        struct ProcessInfo
        {
            public IntPtr process, thread;
            public int pid, tid;
        }
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool InitializeProcThreadAttributeList(IntPtr list, int count, int flags, ref IntPtr bytes);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool UpdateProcThreadAttribute(IntPtr list, int flags, IntPtr key, IntPtr value,
                                                     IntPtr bytes, IntPtr previous, IntPtr returned);
        [DllImport("kernel32.dll")]
        static extern void DeleteProcThreadAttributeList(IntPtr list);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool CreateProcess(string exe, StringBuilder command, IntPtr processSecurity, IntPtr threadSecurity,
                                         bool inherit, uint flags, IntPtr environment, string cwd,
                                         ref StartupInfoEx info, out ProcessInfo process);
        [DllImport("kernel32.dll")]
        static extern bool CloseHandle(IntPtr handle);
        [DllImport("iphlpapi.dll")]
        static extern uint GetExtendedTcpTable(IntPtr table, ref int size, bool sort,
                                               int family, int tableClass, uint reserved);

        static string CanonicalRoot()
        {
            using (var dir = CreateFile(AppDomain.CurrentDomain.BaseDirectory, 0, 7, IntPtr.Zero, 3,
                                        0x02000000, IntPtr.Zero)) // OPEN_EXISTING, BACKUP_SEMANTICS
            {
                var path = new StringBuilder(32768);
                uint n = dir.IsInvalid ? 0 : GetFinalPathNameByHandle(dir, path, (uint)path.Capacity, 0);
                if (n == 0 || n >= path.Capacity) throw new IOException("无法确认工作台根目录。");
                string value = path.ToString();
                if (value.StartsWith(@"\\?\UNC\", StringComparison.OrdinalIgnoreCase)) value = @"\\" + value.Substring(8);
                else if (value.StartsWith(@"\\?\", StringComparison.Ordinal)) value = value.Substring(4);
                return value.TrimEnd('\\') + "\\";
            }
        }

        internal static readonly string Root = CanonicalRoot();
        internal static readonly string Name = InstanceName();
        static readonly string Python = Path.Combine(Root, "runtime", "python.exe");
        static string InstanceName()
        {
            using (var sha = SHA256.Create())
                return "BridgeStudio-" + BitConverter.ToString(sha.ComputeHash(
                    Encoding.UTF8.GetBytes(Root.ToUpperInvariant() + "|" + UserSid()))).Replace("-", "");
        }

        static string UserSid()
        {
            using (var user = WindowsIdentity.GetCurrent()) return user.User.Value;
        }

        // MIB_TCPTABLE_OWNER_PID, AF_INET, TCP_TABLE_OWNER_PID_LISTENER.
        static int Owner(int port)
        {
            int size = 0;
            for (int attempt = 0; attempt < 4; attempt++)
            {
                int capacity = size;
                IntPtr buf = capacity == 0 ? IntPtr.Zero : Marshal.AllocHGlobal(capacity);
                try
                {
                    uint rc = GetExtendedTcpTable(buf, ref size, false, 2, 3, 0);
                    if (rc == 122) continue;
                    if (rc != 0 || capacity < 4) break;
                    int count = Marshal.ReadInt32(buf);
                    if (count < 0 || count > (capacity - 4) / 24) break;
                    int owner = 0;
                    for (int i = 0; i < count; i++)
                    {
                        int row = 4 + i * 24;
                        int ip = Marshal.ReadInt32(buf, row + 4);
                        int bound = (Marshal.ReadByte(buf, row + 8) << 8) | Marshal.ReadByte(buf, row + 9);
                        if (bound != port || (ip != 0 && ip != 0x0100007f)) continue;
                        if (ip == 0 || owner != 0) return -1;
                        owner = Marshal.ReadInt32(buf, row + 20);
                    }
                    return owner;
                }
                finally { if (buf != IntPtr.Zero) Marshal.FreeHGlobal(buf); }
            }
            throw new InvalidOperationException("无法核对工作台端口，请检查本机网络状态。");
        }

        Process server;
        StreamWriter lifetime;
        Task<int> startup;
        int port;
        string mode;
        public event Action Stopped;
        public bool CleanExit { get { return server != null && server.HasExited && server.ExitCode == 0; } }
        public Uri Origin { get; private set; }
        public bool OwnsPort { get { return server != null && !server.HasExited && Owner(port) == server.Id; } }

        void Identify(string line, string challenge)
        {
            string[] fields = (line ?? "").Split(' ');
            long born, end, kernel, user;
            if (fields.Length != 8 || fields[0] != "STUDIO" || fields[1] != challenge ||
                fields[2] != Version || fields[3] != server.Id.ToString() || fields[7] != Name ||
                !GetProcessTimes(server.Handle, out born, out end, out kernel, out user) || fields[4] != born.ToString() ||
                !int.TryParse(fields[5], out port) || port < 1 || port > 65535 ||
                (fields[6] != "background" && fields[6] != "desktop") || server.HasExited ||
                !String.Equals(server.MainModule.FileName, Python, StringComparison.OrdinalIgnoreCase))
                throw new Conflict();
            IntPtr token;
            if (!OpenProcessToken(server.Handle, 8, out token)) throw new Conflict(); // TOKEN_QUERY
            try
            {
                using (var identity = new WindowsIdentity(token))
                    if (identity.User.Value != UserSid()) throw new Conflict();
            }
            finally { CloseHandle(token); }
            mode = fields[6];
        }

        static void Send(NamedPipeClientStream pipe, string text)
        {
            byte[] data = Encoding.ASCII.GetBytes(text);
            if (!pipe.WriteAsync(data, 0, data.Length).Wait(3500)) throw new Conflict();
        }

        bool Discover(string action)
        {
            if (!WaitNamedPipe(@"\\.\pipe\" + Name, 3500))
            {
                if (Marshal.GetLastWin32Error() == 2) return false; // ERROR_FILE_NOT_FOUND only
                throw new Conflict();
            }
            using (var pipe = new NamedPipeClientStream(".", Name, PipeDirection.InOut,
                       PipeOptions.Asynchronous, TokenImpersonationLevel.Identification))
            {
                pipe.Connect(3500);
                int pid;
                if (!GetNamedPipeServerProcessId(pipe.SafePipeHandle, out pid)) throw new Conflict();
                server = Process.GetProcessById(pid);
                string challenge = Guid.NewGuid().ToString("N");
                Send(pipe, "HELLO " + challenge);
                byte[] buffer = new byte[512];
                var reply = pipe.ReadAsync(buffer, 0, buffer.Length);
                if (!reply.Wait(3500) || reply.Result < 2 || buffer[reply.Result - 1] != 10) throw new Conflict();
                Identify(Encoding.ASCII.GetString(buffer, 0, reply.Result - 1), challenge);
                if (!OwnsPort || (action != "--status" && mode != "background")) throw new Conflict();
                if (action == "--stop")
                {
                    Send(pipe, "STOP " + challenge);
                    if (!server.WaitForExit(10000)) throw new TimeoutException("后台仍在结束任务，未强制终止。");
                }
            }
            return true;
        }

        // The UI receives only a short-lived opaque ticket. Paths travel exclusively
        // over a different pipe from the service-lifecycle protocol.
        internal sealed class CopyBatch : IDisposable
        {
            internal readonly string[] Paths;
            readonly System.Collections.Generic.List<FileStream> locks = new System.Collections.Generic.List<FileStream>();

            internal CopyBatch(string[] paths)
            {
                Paths = paths;
                if (paths.Length < 1 || paths.Length > 64 ||
                    paths.Distinct(StringComparer.OrdinalIgnoreCase).Count() != paths.Length) throw new InvalidDataException();
                try
                {
                    foreach (string path in paths)
                    {
                        if (path.Length < 4 || path[1] != ':' || path[2] != Path.DirectorySeparatorChar || path.IndexOf(':', 2) >= 0 ||
                            Path.GetFullPath(path) != path || !System.Text.RegularExpressions.Regex.IsMatch(path,
                            @"\.(?:png|jpe?g|gif|bmp|webp|mp4|webm|mov|mkv)\z",
                            System.Text.RegularExpressions.RegexOptions.IgnoreCase | System.Text.RegularExpressions.RegexOptions.CultureInvariant))
                            throw new InvalidDataException();
                        var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
                        locks.Add(file);
                        var final = new StringBuilder(32768);
                        uint n = GetFinalPathNameByHandle(file.SafeFileHandle, final, (uint)final.Capacity, 0);
                        if (n == 0 || n >= final.Capacity || !String.Equals(final.ToString(), @"\\?\" + path,
                            StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException();
                    }
                }
                catch { Dispose(); throw; }
            }

            public void Dispose()
            {
                foreach (var file in locks) file.Dispose();
                locks.Clear();
            }
        }

        static byte[] Receive(NamedPipeClientStream pipe, int count)
        {
            var bytes = new byte[count];
            int offset = 0;
            while (offset < count)
            {
                var read = pipe.ReadAsync(bytes, offset, count - offset);
                if (!read.Wait(2500) || read.Result == 0) throw new IOException();
                offset += read.Result;
            }
            return bytes;
        }

        internal CopyBatch RedeemCopy(string ticket, string document, string sessionTag)
        {
            using (var pipe = new NamedPipeClientStream(".", Name + "-gallery-copy", PipeDirection.InOut,
                       PipeOptions.Asynchronous, TokenImpersonationLevel.Identification))
            {
                pipe.Connect(800);
                int pid;
                if (!GetNamedPipeServerProcessId(pipe.SafePipeHandle, out pid) || !OwnsPort || pid != server.Id)
                    throw new Conflict();
                Send(pipe, "COPY " + ticket + " " + document + " " + sessionTag);
                int length = BitConverter.ToInt32(Receive(pipe, 4), 0);
                if (length < 1 || length > 512 * 1024) throw new InvalidDataException();
                var paths = new UTF8Encoding(false, true).GetString(Receive(pipe, length)).Split('\n');
                var batch = new CopyBatch(paths);
                try
                {
                    Send(pipe, "LOCKED");
                    if (Encoding.ASCII.GetString(Receive(pipe, 2)) != "OK") throw new InvalidDataException();
                    Send(pipe, "DONE");
                    return batch;
                }
                catch { batch.Dispose(); throw; }
            }
        }

        // Redirecting with Framework Process.Start also passes unrelated inheritable
        // handles (including the caller's capture pipe). Whitelist only our stdio.
        static Process Spawn(AnonymousPipeServerStream input, AnonymousPipeServerStream output)
        {
            var env = new ProcessStartInfo().EnvironmentVariables;
            foreach (string key in env.Keys.Cast<string>().ToArray())
                if (new[] { "AGENT_BRIDGE_", "INTAKE_", "EXTRACTOR_", "PYTHON" }.Any(
                    prefix => key.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))) env.Remove(key);
            env["AGENT_BRIDGE_ROOT"] = Root;
            env["AGENT_BRIDGE_HOME"] = Root;
            var block = new StringBuilder();
            foreach (string key in env.Keys.Cast<string>().OrderBy(k => k, StringComparer.OrdinalIgnoreCase))
                block.Append(key).Append('=').Append(env[key]).Append('\0');
            var cmd = new StringBuilder("\"" + Python + "\" -I -B -X utf8 -u desktop\\desktop_host.py");
            using (var error = new AnonymousPipeServerStream(PipeDirection.In, HandleInheritability.Inheritable))
            {
                var si = new StartupInfoEx {
                    size = Marshal.SizeOf(typeof(StartupInfoEx)), flags = 0x100, // STARTF_USESTDHANDLES
                    input = input.ClientSafePipeHandle.DangerousGetHandle(),
                    output = output.ClientSafePipeHandle.DangerousGetHandle(),
                    error = error.ClientSafePipeHandle.DangerousGetHandle()
                };
                IntPtr bytes = IntPtr.Zero;
                InitializeProcThreadAttributeList(IntPtr.Zero, 1, 0, ref bytes);
                si.attributes = Marshal.AllocHGlobal(bytes);
                IntPtr handles = Marshal.AllocHGlobal(3 * IntPtr.Size);
                IntPtr environment = Marshal.StringToHGlobalUni(block.ToString());
                bool initialized = false;
                try
                {
                    Marshal.Copy(new[] { si.input, si.output, si.error }, 0, handles, 3);
                    initialized = InitializeProcThreadAttributeList(si.attributes, 1, 0, ref bytes);
                    ProcessInfo pi;
                    // PROC_THREAD_ATTRIBUTE_HANDLE_LIST; NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT | UNICODE_ENVIRONMENT.
                    if (!initialized || !UpdateProcThreadAttribute(si.attributes, 0, new IntPtr(0x20002),
                        handles, new IntPtr(3 * IntPtr.Size), IntPtr.Zero, IntPtr.Zero) ||
                        !CreateProcess(Python, cmd, IntPtr.Zero, IntPtr.Zero, true, 0x08080400,
                                       environment, Root, ref si, out pi))
                        throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
                    try { return Process.GetProcessById(pi.pid); }
                    finally { CloseHandle(pi.thread); CloseHandle(pi.process); }
                }
                finally
                {
                    if (initialized) DeleteProcThreadAttributeList(si.attributes);
                    Marshal.FreeHGlobal(si.attributes);
                    Marshal.FreeHGlobal(handles);
                    Marshal.FreeHGlobal(environment);
                    input.DisposeLocalCopyOfClientHandle();
                    output.DisposeLocalCopyOfClientHandle();
                }
            }
        }

        void Launch(string requested, CancellationToken closing)
        {
            if (!File.Exists(Python) || !File.Exists(Path.Combine(Root, "desktop", "desktop_host.py")) ||
                !File.Exists(Path.Combine(Root, "web", "server.py")))
                throw new InvalidOperationException("请从完整的 Bridge Studio 便携版目录启动。");
            var input = new AnonymousPipeServerStream(PipeDirection.Out, HandleInheritability.Inheritable);
            lifetime = new StreamWriter(input, Encoding.ASCII);
            using (var reply = new AnonymousPipeServerStream(PipeDirection.In, HandleInheritability.Inheritable))
            using (var output = new StreamReader(reply, Encoding.ASCII))
            {
                server = Spawn(input, reply);
                var challenge = Guid.NewGuid().ToString("N");
                lifetime.WriteLine(challenge + " " + Name + " " + UserSid() + " " + requested);
                lifetime.Flush();
                var hello = output.ReadLineAsync();
                if (!hello.Wait(15000, closing)) throw new TimeoutException("后台初始化超时，请检查便携版运行时。");
                if (hello.Result == "CONFIG_ERROR") throw new InvalidOperationException("请检查 config.json 格式和 web_port 端口号。");
                if (hello.Result == "PIPE_ERROR") throw new Conflict();
                if (hello.Result == null) throw new InvalidOperationException("后台启动失败，请检查安装是否完整。");
                Identify(hello.Result, challenge);
            }
            if (mode != requested || Owner(port) != 0) throw new Conflict();
            lifetime.WriteLine("START");
            lifetime.Flush();
            var elapsed = Stopwatch.StartNew();
            while (elapsed.ElapsedMilliseconds < 30000)
            {
                if (closing.WaitHandle.WaitOne(80)) closing.ThrowIfCancellationRequested();
                int owner = Owner(port);
                if (owner != 0 && owner != server.Id) throw new Conflict();
                if (server.HasExited) throw new InvalidOperationException("后台提前退出。请检查本版配置、运行时及插件。");
                if (owner == server.Id)
                {
                    if (requested == "background")
                    {
                        lifetime.Write('!');
                        lifetime.Flush();
                        lifetime.Close();
                        lifetime = null;
                    }
                    return;
                }
            }
            throw new TimeoutException("工作台在 30 秒内未就绪，请检查插件后重试。");
        }

        int Execute(string action, CancellationToken closing)
        {
            using (var gate = new Mutex(false, @"Global\" + Name + "-startup"))
            {
                int index;
                try { index = WaitHandle.WaitAny(new WaitHandle[] { gate, closing.WaitHandle }, 50000); }
                catch (AbandonedMutexException) { index = 0; }
                if (index != 0) { closing.ThrowIfCancellationRequested(); throw new Conflict(); }
                try
                {
                    closing.ThrowIfCancellationRequested();
                    if (!Discover(action))
                    {
                        if (action == "--stop" || action == "--status") return 3;
                        Launch(action == "desktop" ? "desktop" : "background", closing);
                    }
                    return 0;
                }
                catch { Release(); throw; }
                finally { gate.ReleaseMutex(); }
            }
        }

        internal static int Command(string[] args)
        {
            if (args.Length != 1 || (args[0] != "--start" && args[0] != "--status" && args[0] != "--stop")) return 2;
            using (var service = new LocalService())
            {
                try
                {
                    int result = service.Execute(args[0], CancellationToken.None);
                    if (result == 3) Console.WriteLine("stopped");
                    else if (args[0] == "--stop") Console.WriteLine("stopped");
                    else Console.WriteLine("{0} pid={1} port={2}", service.mode, service.server.Id, service.port);
                    return result;
                }
                catch (Conflict) { Console.WriteLine("conflict"); return 4; }
                catch (UnauthorizedAccessException) { Console.WriteLine("conflict"); return 4; }
                catch (Exception) { Console.WriteLine("error"); return 1; }
            }
        }

        public async Task Start(CancellationToken closing)
        {
            var ui = SynchronizationContext.Current;
            startup = Task.Run(() => Execute("desktop", closing));
            await startup;
            closing.ThrowIfCancellationRequested();
            Origin = new Uri("http://127.0.0.1:" + port + "/");
            server.Exited += delegate {
                try
                {
                    ui.Post(delegate {
                        var handler = Stopped;
                        if (handler != null) handler();
                    }, null);
                }
                catch (InvalidOperationException) { }
                catch (System.ComponentModel.InvalidAsynchronousStateException) { }
            };
            server.EnableRaisingEvents = true;
            if (!OwnsPort) throw new Conflict();
        }

        void Release()
        {
            try
            {
                if (lifetime != null)
                {
                    try { lifetime.Close(); } catch (IOException) { }
                    lifetime = null;
                    if (server != null) server.WaitForExit(6000); // Only our private child. Never kill by PID or port.
                }
            }
            finally { if (server != null) server.Dispose(); server = null; }
        }

        public void Dispose()
        {
            // FormClosed cancels startup. Wait only for the worker, never for the UI continuation.
            if (startup != null && !startup.IsCompleted)
                try { startup.Wait(); } catch (AggregateException) { }
            Release();
        }
    }
}
