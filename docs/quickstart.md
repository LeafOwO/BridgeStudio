# 安装与快速开始

从可信发行渠道取得两个 ZIP 和 `SHA256SUMS`，先核对摘要，再分别解压到新的本地 NTFS 目录。不要覆盖正在使用的实例，也不要在网络共享、压缩包内部或链接目录中运行维护工具。

```powershell
Get-FileHash -Algorithm SHA256 .\BridgeStudio-v0.14.0-*.zip
```

## 本机打开与登录

默认只监听回环地址，Web 端口为 `8196`。在运行 Studio 的电脑上直接打开 `http://127.0.0.1:8196/`，或使用启动窗口显示的实际端口。服务端看到回环来源，且 `Host` 为 `127.0.0.1`、`localhost` 或 `[::1]` 并匹配实际监听端口时，普通直连页面默认建立管理员会话，不用输入令牌。更改端口后，地址栏也要使用新端口。

管理员 token 仍可用于显式认证。首次启动若没有可用身份，Studio 会生成 token 并写入本实例的 `config.json`，不在终端显示。未带有效会话或凭据直接调用受保护 API 不会自动登录。局域网（LAN）和反向代理访问需要认证。

**共享电脑或使用反向代理时，先关闭自动登录。** 在本实例的 `config.json` 中设置以下字段，保留已有其他字段。首次使用可在启动前创建配置；已运行的实例需要完全退出并重启 Studio，单独刷新网页不会生效。

```json
{
  "local_auto_login": false
}
```

如果同机代理去掉转发标记，又把 `Host` 改写为回环主机和实际监听端口，服务端无法区分它和本机直连。已有配置中的显式 `false` 会继续生效。更多说明见[隐私与安全](../SECURITY.md)。

## Windows 便携版

完整解压后打开 `Bridge Studio.exe`。需要 .NET Framework 4.8；桌面窗口需要 Microsoft Edge WebView2 Evergreen Runtime。也可以运行 `启动面板.cmd` 使用系统浏览器。不要拆分 EXE、`runtime` 或 `desktop` 目录。

版本检查：

```powershell
.\runtime\python.exe -I -B -X utf8 py/main.py --version
```

应显示 `agent-bridge 0.14.0`。

## 保留数据卸载

程序根目录的 **卸载 Bridge Studio.exe** 是独立 x64 .NET Framework 4.8 工具，不依赖 Python、WebView、网络或提权。双击后先显示实际包根、待处理文件数量、大小、清单摘要和保留项，确认后才移动程序文件；用户配置、`.state`、库、素材、工作流、外置目录、非随包插件和被修改文件保留。

命令行默认只读预览：

```powershell
& '.\卸载 Bridge Studio.exe' --dry-run | Out-Host
```

预览输出包含绑定包身份和一次性确认票据。正式操作必须使用同一次预览票据：

```powershell
$ticket = Read-Host '输入本次预览 TICKET= 后的值'
& '.\卸载 Bridge Studio.exe' --apply $ticket | Out-Host
```

需要恢复程序时单独预览并确认：

```powershell
& '.\卸载 Bridge Studio.exe' --restore --dry-run | Out-Host
$restoreTicket = Read-Host '输入本次恢复预览 TICKET= 后的值'
& '.\卸载 Bridge Studio.exe' --restore --apply $restoreTicket | Out-Host
```

票据绑定当前用户、包根、版本、清单和计划摘要，过期、重复、变更或跨副本使用都会拒绝。操作前关闭本副本桌面、后台和命令行；占用、链接、哈希异常或无法核实进程时不写入。中断后不要手工猜测，重新运行预览；同一根目录下的 `.bridge-undo-短包标识` 备份长期保留并占用空间，不要删除或运行其中代码。

程序文件移动完成后，卸载器自身和 `MANIFEST.json` 保留。卸载不删除整个目录，也不清理用户数据。重装时把同版可信便携包解压到新的目录；原目录可按备份和恢复流程处理。

## 源码方式

```powershell
python -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r requirements.txt
& $py -I -B -X utf8 py/main.py --version
& $py -I -B -X utf8 py/main.py web --host 127.0.0.1 --open
```

源码声明 Python 3.10+；完整回归需要 Node.js、带 WebP 的 Pillow 和 Windows x64 桌面构建环境。

首次使用建议保持离线，先用一张自备测试图完成扫描、取消和确认入库，再配置外部服务。查看[用户手册](user.md)了解图库、工作流和任务操作。
