# 安装与快速开始

从可信发行渠道取得所需 ZIP 和独立的 `SHA256SUMS`，在下载目录执行下方命令并按文件名逐一核对摘要。匹配后解压到新的本地 NTFS 目录。不要覆盖正在使用的实例，也不要在网络共享、压缩包内部或链接目录中运行维护工具。

```powershell
Get-FileHash -Algorithm SHA256 .\BridgeStudio-v0.21.5-*.zip
```

便携用户只需选择 Windows ZIP；开发者按需另取源码 ZIP。浏览器可直接打开包根的 `00-使用与维护手册.html`。第一次使用先看[从一张图开始](user.md)；需要本地助手时看[AI 指南](../FOR_AI.md)。

## 本机打开与登录

默认只监听回环地址，Web 端口为 `8196`。在运行 Studio 的电脑上直接打开 `http://127.0.0.1:8196/`。桌面窗口本身不显示端口；需要核对实际端口时，查看实例 `config.json` 的 `web_port`，或运行 `Bridge Studio.exe --status`（独立后台会在输出中给出 `port=`），`启动面板.cmd` / Python 前台启动还会在终端打印本机与局域网地址。服务端看到回环来源，且 `Host` 为 `127.0.0.1`、`localhost` 或 `[::1]` 并匹配实际监听端口时，普通直连页面默认建立管理员会话，不用输入令牌。更改端口后，地址栏也要使用新端口。

管理员 token 仍可用于显式认证。首次启动若没有可用身份，Studio 会生成 token 并写入本实例的 `config.json`，不在终端显示。未带有效会话或凭据直接调用受保护 API 不会自动登录。局域网（LAN）和反向代理访问需要认证。

**Windows 后台运行与托盘入口**　后台模式仅保留图标，不发送气泡或悬浮提示。纯后台启动（`Bridge Studio.exe --start`）会自动在通知区域添加 Bridge Studio 托盘图标；`启动面板.cmd` / `bin\comfyctl-web.cmd` 默认带 `--tray`，手动运行 `py/main.py web --tray` 也可启用（不传则不加）。单击或双击托盘图标会用默认浏览器打开当前实例的面板地址；右键菜单可「打开程序所在目录」或「退出后台服务」。通知区域图标被折叠时，可在 Windows 任务栏设置中把它设为显示；托盘仅在 Windows 生效，启动失败不影响 Web 服务本身。

**共享电脑或使用反向代理时，先关闭自动登录。** 在本实例的 `config.json` 中设置以下字段，保留已有其他字段。首次使用可在启动前创建配置；已运行的实例需要完全退出并重启 Studio，单独刷新网页不会生效。

```json
{
  "local_auto_login": false
}
```

如果同机代理去掉转发标记，又把 `Host` 改写为回环主机和实际监听端口，服务端无法区分它和本机直连。已有配置中的显式 `false` 会继续生效。更多说明见[隐私与安全](../SECURITY.md)。

### 需要局域网访问时

便携版桌面窗口（`Bridge Studio.exe`）固定使用回环监听，适合个人本机；`启动面板.cmd` 与 `py/main.py web` 会遵循 `config.json` 的 `web_host`（默认 `127.0.0.1`）。确认需要手机/局域网访问后，在本实例 `config.json` 设置 `"web_host": "0.0.0.0"`、保留或收紧 `web_allowed_cidrs`，用 `启动面板.cmd` 启动；需要 Windows 防火墙放行时以管理员运行 `tools\harden_firewall.ps1 -Apply`（只创建受限规则并提示人工核对旧规则）。局域网与反向代理访问仍必须携带认证，HTTP 本身不加密，不要暴露到公网。

## Windows 便携版

完整解压后打开 `Bridge Studio.exe`。需要 .NET Framework 4.8；桌面窗口需要 Microsoft Edge WebView2 Evergreen Runtime。也可以运行 `启动面板.cmd` 使用系统浏览器。不要拆分 EXE、`runtime` 或 `desktop` 目录。

版本检查：

```powershell
.\runtime\python.exe -I -B -X utf8 py/main.py --version
```

应显示 `agent-bridge 0.21.5`。

## 导入 ComfyUI 工作流

首次设置向导与工作流工具台都可以扫描或手动指定 ComfyUI 目录；扫描会自动查找常见位置以及 `Downloads`、`Desktop`、`Documents` 等用户目录下嵌套的 ComfyUI（有深度与时间上限），也可以在向导里输入目录后点「扫描此目录」。

工作流来源支持列表勾选、本机 `.json` 路径、粘贴文本，以及直接选择或拖入一个或多个 `.json` 文件。工作流 id 可以留空，由文件名自动生成合法 id。工具台把「预览（不写入）」与「导入并写入」分开，重复的工作流会显示 `duplicate` 提示。

公开包内置五张工作流，均位于 `workflows/_builtin/`：`moss`（MOSS-Image）、`anima`（Anima）与 `krea2`（Krea-2 Turbo）三张仅用 ComfyUI 核心节点的最小文生图工作流；`mimi_moss_k2`（MIMI · MOSS+K2 日用整理版，支持双采/MOSS 单采/K2 单采，不含个人 LoRA 配置；依赖 ComfyUI-KJNodes https://github.com/kijai/ComfyUI-KJNodes 与 ComfyUI-Easy-Use https://github.com/yolain/ComfyUI-Easy-Use ，缺包时预检会列出缺失节点）；以及 `mimi_moss_k2_native`（同一工作流的全 ComfyUI 原生节点版，零自定义节点依赖，用核心 `StringConcatenate` 拼接质量前缀）。模型文件按对应官方模板命名时可直接预检/生成；本机文件名不同时，在创作台对应模型下拉中选择实际文件即可。`workflows/custom/` 下的同名工作流会覆盖内置版本。

工作流扫描的默认地址包括框架基础工作流目录、ComfyUI 的默认用户工作流目录（`user/default/workflows`、其它 profile 与旧版 `workflows/`）以及未配置 `comfy_dir` 时常见/检测到的 ComfyUI 位置，并递归扫描嵌套子文件夹；扫描受文件数、字节、目录数、深度和时间预算限制，超过时界面会提示列表可能不完整。需要把含第三方节点的工作流改成核心节点适配版时，参考[给 AI 的工作流适配与优化指南](workflow-adaptation.md)。

UI 格式工作流需要 ComfyUI 在线以读取 `object_info` 做转换；缺少自定义节点、子图等复杂结构会以 `missing_classes` / `unsupported` 报告，不会静默猜测。导入后在创作台核对提示词槽位、字段映射和默认值，再运行预检。

## 保留数据卸载

程序根目录的 **卸载 Bridge Studio.exe** 是独立 x64 .NET Framework 4.8 工具，不依赖 Python、WebView、网络或提权。双击后先显示实际包根、待处理文件数量、大小、清单摘要和保留项，确认后才移动程序文件；用户配置、`.state`、库、素材、工作流、外置目录、非随包插件和被修改文件保留。

要卸载前，先阅读[备份与停机](maintenance.md)，必要时在包外另存本页。以下 PowerShell 命令在便携包根执行，预览和确认分开。只在方向、目标和文件列表都正确时继续；`COUNT=0` 时没有票据，停止操作。票据五分钟内有效，不要分享。

只读预览：

```powershell
& '.\卸载 Bridge Studio.exe' --dry-run | Out-Host
```

预览输出包含绑定包身份和一次性确认票据。正式操作必须使用同一次预览票据：

```powershell
$ticket = Read-Host '输入本次预览 TICKET= 后的值'
& '.\卸载 Bridge Studio.exe' --apply $ticket | Out-Host
```

需要恢复程序时，先在原目录单独预览，再按新输出确认，不能使用卸载票据：

```powershell
& '.\卸载 Bridge Studio.exe' --restore --dry-run | Out-Host
```

确认恢复目标无误且本次预览输出了票据后，才执行：

```powershell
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

源码声明 Python 3.10+；基础依赖（`requests` 与 `Pillow`）见 `requirements.txt` / `pyproject.toml`；完整回归需要 Node.js 和 Windows x64 桌面构建环境。

首次使用建议保持离线，先用一张自备测试图完成扫描、取消和确认入库，再配置外部服务。查看[用户手册](user.md)了解图库、工作流和任务操作。
