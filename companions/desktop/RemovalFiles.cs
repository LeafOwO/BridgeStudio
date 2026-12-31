using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using Microsoft.Win32.SafeHandles;

namespace BridgeRemoval
{
    // Pin each ancestor without FILE_SHARE_DELETE. Do not follow reparse points.
    // The handle that was hashed is the handle renamed, with ReplaceIfExists=false.
    sealed class RemovalFiles : IDisposable
    {
        [StructLayout(LayoutKind.Sequential)]
        struct Info
        {
            internal uint Attributes, CreatedLow, CreatedHigh, AccessLow, AccessHigh, WriteLow, WriteHigh;
            internal uint Volume, SizeHigh, SizeLow, Links, IndexHigh, IndexLow;
            internal string Id { get { return Volume.ToString("X8") + IndexHigh.ToString("X8") + IndexLow.ToString("X8"); } }
            internal long Length { get { return ((long)SizeHigh << 32) | SizeLow; } }
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern SafeFileHandle CreateFile(string path, uint access, uint share, IntPtr security,
                                               uint disposition, uint flags, IntPtr template);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool GetFileInformationByHandle(SafeFileHandle h, out Info info);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern uint GetFinalPathNameByHandle(SafeFileHandle h, StringBuilder path, uint count, uint flags);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern uint GetFileType(SafeFileHandle h);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool SetFileInformationByHandle(SafeFileHandle h, int kind, byte[] data, uint size);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool CreateDirectory(string name, IntPtr security);

        readonly List<IDisposable> pins = new List<IDisposable>();
        readonly Dictionary<string, string> directories = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        readonly HashSet<string> identities = new HashSet<string>();
        uint? volume;
        internal readonly string Root;
        internal string RootId { get { return directories[Root]; } }

        internal static void Require(bool condition, string message)
        {
            if (!condition) throw new InvalidDataException(message);
        }

        internal static string Hash(byte[] data)
        {
            using (var sha = SHA256.Create()) return Hex(sha.ComputeHash(data));
        }

        static string Hex(byte[] data) { return BitConverter.ToString(data).Replace("-", "").ToLowerInvariant(); }
        internal static string Hash(FileStream stream)
        {
            stream.Position = 0;
            using (var sha = SHA256.Create()) return Hex(sha.ComputeHash(stream));
        }

        internal RemovalFiles(string root)
        {
            Root = Path.GetFullPath(root).TrimEnd('\\');
            Require(Root.Length > 3 && Root[1] == ':' && Root[2] == '\\' && IntPtr.Size == 8,
                    "仅支持本机 NTFS 子目录中的 x64 便携包。");
            var drive = new DriveInfo(Path.GetPathRoot(Root));
            Require((drive.DriveType == DriveType.Fixed || drive.DriveType == DriveType.Removable)
                    && drive.DriveFormat == "NTFS", "仅支持本机 NTFS 卷。");
        }

        internal void CheckSpace()
        {
            Require(new DriveInfo(Path.GetPathRoot(Root)).AvailableFreeSpace >= 4194304,
                    "事务记录至少需要 4 MiB 可用空间。请释放空间后重试。");
        }

        static IOException Failure(string path, int code)
        {
            return new IOException("无法独占或操作文件，请关闭本副本并检查权限：" + path + "（" +
                                   new Win32Exception(code).Message + "）");
        }

        internal static void CheckVolume(uint expected, uint actual)
        {
            Require(actual == expected, "不允许跨卷操作。");
        }

        Info Inspect(SafeFileHandle handle, string expected, bool directory)
        {
            Info info;
            if (!GetFileInformationByHandle(handle, out info)) throw Failure(expected, Marshal.GetLastWin32Error());
            var path = new StringBuilder(32768);
            uint count = GetFinalPathNameByHandle(handle, path, (uint)path.Capacity, 0);
            Require(count > 0 && count < path.Capacity && String.Equals(path.ToString(), @"\\?\" + expected,
                    StringComparison.OrdinalIgnoreCase), "文件最终位置不匹配：" + expected);
            Require((info.Attributes & 0x440) == 0 && ((info.Attributes & 16) != 0) == directory
                    && GetFileType(handle) == 1 && info.Links == 1 && (info.IndexLow | info.IndexHigh) != 0,
                    "拒绝链接、特殊文件或类型不匹配：" + expected);
            if (volume.HasValue) CheckVolume(volume.Value, info.Volume);
            else volume = info.Volume;
            return info;
        }

        SafeFileHandle Open(string path, bool folder, bool moving, bool optional)
        {
            Require(path.Length < 248, "安装路径过长，请使用较短的本机目录。");
            uint access = folder ? 0x80u : (moving ? 0x80010000u : 0x80000000u);
            uint share = moving ? 0u : 1u;
            var handle = CreateFile(path, access, share, IntPtr.Zero, 3, 0x00200000u | (folder ? 0x02000000u : 0u), IntPtr.Zero);
            if (!handle.IsInvalid) return handle;
            int error = Marshal.GetLastWin32Error();
            handle.Dispose();
            if (optional && (error == 2 || error == 3)) return null;
            throw Failure(path, error);
        }

        internal string PinDirectory(string path, bool optional)
        {
            string id;
            if (directories.TryGetValue(path, out id)) return id;
            string parent = Path.GetDirectoryName(path);
            if (parent != null && parent.Length > 3 && PinDirectory(parent, optional) == null) return null;
            var h = Open(path, true, false, optional);
            if (h == null) return null;
            pins.Add(h);
            Info info = Inspect(h, path, true);
            directories.Add(path, info.Id);
            return info.Id;
        }

        internal string NewDirectory(string path)
        {
            PinDirectory(Path.GetDirectoryName(path), false);
            if (!CreateDirectory(path, IntPtr.Zero)) throw Failure(path, Marshal.GetLastWin32Error());
            return PinDirectory(path, false);
        }

        internal FileStream Read(string path, bool moving, bool optional, out string id)
        {
            id = null;
            if (PinDirectory(Path.GetDirectoryName(path), optional) == null) return null;
            var h = Open(path, false, moving, optional);
            if (h == null) return null;
            try
            {
                Info info = Inspect(h, path, false);
                id = info.Id;
                Require(identities.Add(id), "重复的文件标识：" + path);
                var stream = new FileStream(h, FileAccess.Read, 65536, false);
                pins.Add(stream);
                return stream;
            }
            catch { h.Dispose(); throw; }
        }

        internal byte[] Control(string path, int limit)
        {
            string id;
            var input = Read(path, false, false, out id);
            Require(input.Length <= limit, "控制文件大小异常。");
            using (var data = new MemoryStream()) { input.CopyTo(data); return data.ToArray(); }
        }

        internal void Move(FileStream stream, string from, string to, string id, long length, string digest)
        {
            Rename(stream, from, to, id, length, digest);
            Verify(stream, to, id, length, digest);
        }

        internal void Verify(FileStream stream, string path, string id, long length, string digest)
        {
            Info info = Inspect(stream.SafeFileHandle, path, false);
            Require(info.Id == id && info.Length == length && Hash(stream) == digest, "移动文件核验失败：" + path);
        }

        internal void Rename(FileStream stream, string from, string to, string id, long length, string digest)
        {
            Require(directories.ContainsKey(Path.GetDirectoryName(to)), "目标父目录未锁定。");
            Verify(stream, from, id, length, digest);
            var handle = stream.SafeFileHandle;
            // FILE_RENAME_INFO on x64: flags=0, RootDirectory=NULL, DWORD length, UTF-16 path.
            byte[] name = Encoding.Unicode.GetBytes(to);
            byte[] rename = new byte[20 + name.Length + 2];
            Buffer.BlockCopy(BitConverter.GetBytes(name.Length), 0, rename, 16, 4);
            Buffer.BlockCopy(name, 0, rename, 20, name.Length);
            if (!SetFileInformationByHandle(handle, 3, rename, (uint)rename.Length))
                throw Failure(from, Marshal.GetLastWin32Error());
        }

        internal void CheckDiscard(FileStream stream, string path)
        {
            Require((Inspect(stream.SafeFileHandle, path, false).Attributes & (uint)FileAttributes.ReadOnly) == 0,
                    "只读文件无法移除，未开始卸载。请先检查文件属性：" + path);
        }

        // Delete only a still-exclusive, verified program file, never a directory or a path lookup.
        internal void Discard(FileStream stream, string path, string id, string digest)
        {
            var handle = stream.SafeFileHandle;
            Require(Inspect(handle, path, false).Id == id && Hash(stream) == digest, "文件已变化：" + path);
            if (!SetFileInformationByHandle(handle, 4, new byte[] { 1 }, 1))
                throw Failure(path, Marshal.GetLastWin32Error());
            stream.Dispose();
        }

        public void Dispose()
        {
            for (int i = pins.Count - 1; i >= 0; i--) pins[i].Dispose();
            pins.Clear();
        }
    }
}
