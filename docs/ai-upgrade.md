# 给 AI 的版本升级操作指南

本文给接手 Bridge Studio 的 AI 助手使用。目标是把版本号从 `A.B.C` 升到新版本，同时不破坏版本一致性、公开白名单、离线手册、测试基线与两个发行包。**没有新版本号、没有用户明确要求发布时，不要自行改版本号、提交、打标签或推送。**

## 先确定升级范围

1. 先确认修改已落在干净源码树，working tree 与最近一次发布的关系清楚；不要在正在使用的 Studio、素材库或 ComfyUI 目录里构建或测试。
2. 读取 `py/agentbridge/__init__.py` 的 `__version__`，把它作为唯一基准。新版本号由用户指定或按语义化版本决定；不要只改某一处。
3. 新增文件、文档、脚本、静态资源或测试时，先登记到 `tools/source_release.py` 的 `GROUPS`（插件另在 `PLUGINS`），否则不会进入源码包和便携包。
4. 只有插件确实使用新宿主模块或新能力时，才提高该插件 `manifest.json` 的 `min_framework_version`；不要给所有插件机械改号。

## 必须同步的版本位置

以下文件里的宿主版本都要改为同一个新版本号；漏一处，`tools/source_release.py --check` 或解包验收就会失败。

| 位置 | 要改什么 |
|---|---|
| `py/agentbridge/__init__.py` | `__version__ = "A.B.C"`（唯一基准） |
| `pyproject.toml` | `version = "A.B.C"` |
| `companions/desktop/Service.cs` | `const string Version = "A.B.C";` |
| `companions/desktop/Desktop.cs` | `[assembly: AssemblyVersion("A.B.C.0")]` |
| `README.md` | 标题版本、Version 徽章、新版本特性段落、安装示例里的 ZIP 名与 `agent-bridge A.B.C` 输出、页脚版本、测试计数徽章 |
| `CHANGELOG.md` | 顶部新增 `## A.B.C` 小节；`docs/README.md`/`README.md`/`CHANGELOG.md` 都必须含新版本字符串（发行检查硬性要求） |
| `docs/README.md` | 标题 `# Bridge Studio A.B.C 文档`；新增文档要加链接 |
| `FOR_AI.md` | 标题 `# 给本地 AI 的使用与维护指南 · Bridge Studio A.B.C` |
| `docs/quickstart.md` | 示例 ZIP 名与 `agent-bridge A.B.C` 输出 |
| `docs/maintenance.md` | 正常版本行 `agent-bridge A.B.C` |
| `docs/release.md` | 构建示例里的两个新 ZIP 文件名 |
| `00-使用与维护手册.html`、`01-给AI的操作与维护指南.txt` | 由 `tools/build_manual.py` 重新生成，禁止只改一处 |

插件版本、最低宿主版本与配套节点版本是独立对象：只有当插件依赖新宿主能力时才改，且要同步测试。`plugins/gallery`、`plugins/intake` 的 `min_framework_version` 当前为 `0.18.0`，不要无理由跟随宿主号变化。

## 修改前检查

1. 若新增了文档，在 `tools/source_release.py` 的 `GROUPS['docs']` 登记，并在 `docs/README.md` 加相对链接。
2. 若希望新文档进入离线手册，在 `tools/build_manual.py` 的 `PAGES` 增加条目并选择未占用的 key；手册只支持现有 Markdown 子集（标题、列表、表格、代码围栏、行内代码/粗体/相对链接）。
3. 若新增 Python 服务模块（例如 `py/agentbridge/services/update.py`），登记到 `GROUPS['py/agentbridge/services']`；新增前端脚本登记到 `GROUPS['web/static']` 并在 HTML 用普通 `<script src>` 引入；新增测试登记到 `GROUPS['tests']`。
4. 检查仓库 `.gitattributes` 使用 `* -text`。多数文件为 LF；不要无意整文件转换 EOL，编辑后核对 diff 只包含真实改动。

## 本地校验顺序

在源码根使用自己准备好的 Python 解释器（`$py` 示例）。先只做校验，不要直接生成或覆盖 ZIP：

```powershell
$pythonHome = Read-Host '准备好的 Python 运行时目录'
$py = Join-Path $pythonHome 'python.exe'
& $py -I -B -X utf8 tools/build_manual.py
& $py -I -B -X utf8 tools/source_release.py --check
& $py -I -B -X utf8 tests/run_release.py
```

- `build_manual.py` 无参数会比较根目录两份阅读版；正文变化时先用 `--out <尚不存在的新目录>` 生成候选，审阅后把 `00-使用与维护手册.html` 与 `01-给AI的操作与维护指南.txt` 复制回源码根，再无参数运行确认。
- `source_release.py --check` 检查白名单、语法、隐私模式、版本一致性、文档相对链接与插件清单；不代替完整回归，也不验证真实出图。
- `tests/run_release.py` 必须显示 `no skips`；把最后一行真实的 Python / JS / syntax 计数同步回 `README.md` 徽章、README 开发段与 `CHANGELOG.md`，**不要编造或沿用旧计数**。需要 Node.js。
- `tests/run_release.py` 会清空 `AGENT_BRIDGE_*` 等环境变量并在临时隔离副本运行；不要在正式实例上跑构建测试。
- 若改了桌面或卸载器相关文件，按[发行文档](release.md)设置 `BRIDGE_DESKTOP_SDK`、`BRIDGE_DESKTOP_RUNTIME`、`BRIDGE_DESKTOP_TEST_ROOT` 跑 `windows-full`；未具备条件时明确写未执行，不能把 `standard` 冒充完整验收。

## 构建两个发行包

输出目标必须是**尚不存在**的 ZIP 路径，放到新的 `github-publish\release-vA.B.C\` 目录，绝不覆盖旧发布目录。便携构建需要锁定的 Python 运行时与已核验 WebView2 SDK（路径见 `github-publish\HANDOFF.md` 与 `tools/runtime-win64.json`，不要从日用实例复制依赖）。

```powershell
$publishRoot = Read-Host '发布目录（位于源码仓库外的新目录）'
$out = Join-Path $publishRoot 'release-vA.B.C'
$sourceZip = Join-Path $out 'BridgeStudio-vA.B.C-source.zip'
$portableZip = Join-Path $out 'BridgeStudio-vA.B.C-win64.zip'
& $py -I -B -X utf8 tools/source_release.py --out $sourceZip
& $py -I -B -X utf8 tools/portable.py --python-home $runtime --packages $packages --webview-sdk $sdk --out $portableZip
& $py -I -B -X utf8 tools/verify_release.py $sourceZip $portableZip
Get-FileHash -Algorithm SHA256 -Path $sourceZip,$portableZip
```

随后在两个新的空目录解包验收：

- 源码包根为 `agent-bridge/`，便携包根为 `BridgeStudio/`；各自 `MANIFEST.json` 的 `profile` 分别为 `source` 与 `portable-win`。
- 按 `docs/release.md` 在两个解包目录运行对应解释器的 `py/main.py --version` 与 `tests/run_release.py`；便携版将 `python` 换成 `runtime\python.exe`。
- `SHA256SUMS` 使用 `hash *filename` 格式；把真实输出记录到 `HANDOFF.md` 与新的 `release-notes-vA.B.C.md`。未执行的验收项要明确列出。
- 更新检查功能读取 `https://api.github.com/repos/LeafOwO/BridgeStudio/releases/latest`；发布新版本时记得推送对应 `vA.B.C` 标签并创建 GitHub Release（含双包与 `SHA256SUMS`），否则设置页的「最新版本」不会更新。

## 发布与收尾

1. 只有用户明确要求提交或发布时才执行 `git add/commit/push`、打标签和 `gh release create`；提交前检查 `git status` 不包含用户配置、`.state`、图片、日志或临时目录。
2. 保留旧 `release-v*` 目录作为回退点；不要删除或覆盖。更新 `HANDOFF.md` 中的当前提交、标签、文件名与 SHA-256。
3. 最后复核：`git status`、`source_release.py --check`、`build_manual.py` 无参数检查、完整回归、两包独立解包验收结果，以及设置页版本检查在联网/断网两种情况下的表现（断网时最新版本位置显示「无法链接至 GitHub」，且不弹窗）。
