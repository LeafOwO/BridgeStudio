# Windows x64 桌面、后台与保留数据卸载

主入口 `Bridge Studio.exe` 使用 .NET Framework 4.8 和本包运行时。包根另有 **卸载 Bridge Studio.exe**，是独立 x64 .NET Framework 4.8 WinForms 工具，不依赖 Python、WebView、网络或提权。

## 后台运行与托盘

`Bridge Studio.exe --start` 启动独立 `background` 后台时不保留窗口；后台 Web 服务会在 Windows 通知区域添加 Bridge Studio 托盘图标：单击/双击打开面板，右键菜单可打开程序所在目录或退出后台服务。同样，`启动面板.cmd` / `bin\comfyctl-web.cmd` 默认带 `--tray`，`py/main.py web --tray` 可按需启用。桌面窗口模式（`Bridge Studio.exe` 无参数）不添加托盘图标。托盘使用 Python 标准库通过 Win32 API 实现，不依赖 WebView 或第三方包；添加失败时 Web 服务继续运行。

## 卸载器

双击先进入预览，显示核实后的实际包根、程序文件清单、数量、大小、包身份和保留项；只有点击明确确认后才执行。默认保留配置、`.state`、库、素材、工作流、外置数据、非包内插件和修改过的程序文件。卸载器及 `MANIFEST.json` 保留。

在便携包根打开 PowerShell。以下是两种独立操作，只选需要的方向。先预览卸载：

```powershell
& '.\卸载 Bridge Studio.exe' --dry-run | Out-Host
```

核实清单和备份位置后再确认卸载：

```powershell
$ticket = Read-Host '输入本次预览 TICKET= 后的值'
& '.\卸载 Bridge Studio.exe' --apply $ticket | Out-Host
```

需要撤销时，单独在原安装根预览恢复：

```powershell
& '.\卸载 Bridge Studio.exe' --restore --dry-run | Out-Host
```

确认恢复目标无误且本次预览输出了票据后，才执行：

```powershell
$restoreTicket = Read-Host '输入本次恢复预览 TICKET= 后的值'
& '.\卸载 Bridge Studio.exe' --restore --apply $restoreTicket | Out-Host
```

目标必须是可信发行包解压出的本机 NTFS 子目录。程序使用独占互斥和句柄检查；本实例有桌面/后台/命令行、文件占用、链接、跨卷、清单变化、哈希变化或进程路径无法核实时拒绝。它不杀进程、不递归删除、不跟随链接、不读取外部配置决定范围。

程序文件原子移动到包根 `.bridge-undo-短包标识` 固定备份槽，备份长期保留并占用磁盘空间，不在备份目录启动代码。中断后重新预览；恢复仅补缺，冲突拒绝。无代码签名证书，必须从可信发行渠道核对 `SHA256SUMS`。

## 构建

使用独立 Windows x64 构建目录和 `.NET Framework 4.8` 编译器。`tools/portable.py` 先完成框架和桌面文件，再用 `companions/desktop/build_removal.py` 编译并绑定卸载器身份。不要从日用实例或带用户数据的目录打包。完整命令和测试见[构建、测试与发行](../../docs/release.md)。
