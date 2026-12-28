<div align="center">

<h1>🌉 Bridge Studio <sub>0.21.8 B+ · UI3.3-RC</sub></h1>

<p><strong>面向 ComfyUI 的本地创作工作台</strong><br>
在同一页写提示词、摆镜头、拆分镜，再把选好的页面送到 ComfyUI；图库、提示词、画风、LoRA 与队列也都收进这一个本机工作台。</p>

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Version 0.21.8 B+ UI3.3-RC](https://img.shields.io/badge/version-0.21.8%20UI3.3--RC-2ea44f?style=flat-square)](CHANGELOG.md)
[![License: CC BY-NC 4.0](https://img.shields.io/badge/license-CC%20BY--NC%204.0-orange?style=flat-square&logo=creativecommons&logoColor=white)](LICENSE)
[![tests: 955 Python · 236 JS](https://img.shields.io/badge/tests-955%20Python%20%C2%B7%20236%20JS-6f42c1?style=flat-square)](tests/run_release.py)
[![35 plugins](https://img.shields.io/badge/plugins-35-8b5cf6?style=flat-square)](docs/features.md)
[![Windows portable | Web UI](https://img.shields.io/badge/Windows-portable%20%7C%20Web%20UI-0078D6?style=flat-square&logo=windows&logoColor=white)](docs/quickstart.md)
[![Prerelease UI3.3-RC](https://img.shields.io/badge/download-UI3.3--RC%20Prerelease-0969DA?style=flat-square&logo=github)](https://github.com/LeafOwO/BridgeStudio/releases/tag/v0.21.8-ui3.3-rc)

[快速开始](#quickstart) · [核心功能](#features) · [架构](#architecture) · [工作流导入](#workflow-import) · [插件生态](#plugins) · [安全模型](#security) · [文档导航](#docs)

</div>

![创作中心的夜班列车示例。左侧为系列与设定，中间编辑分段提示词，右侧为 AI 助手。](docs/images/studio.png)

> **一句话定位**：**Studio 负责创作编排与组织提交，ComfyUI 负责生成。** 没有 ComfyUI 也能先离线写词、摆构图、排分镜；需要出图时再连接本机 `127.0.0.1:8188` 的 ComfyUI。

> **下载包含创作中心的当前版本**：请从 [Releases](https://github.com/LeafOwO/BridgeStudio/releases) 选择本次的 **`v0.21.8-ui3.3-rc`（发布候选版）**（[直达下载页](https://github.com/LeafOwO/BridgeStudio/releases/tag/v0.21.8-ui3.3-rc)），其中的 `BridgeStudio-v0.21.8-Bplus-UI3.3-RC-win64.zip` 已包含 `plugins/creative_studio` 与新版 UI。Releases 中更早的安装包（如 `v0.21.7`）没有这个入口（注：`v0.21.8-ui3.3-rc` 的双包附件打包于许可变更前，包内仍附原 MIT 文本；仓库 `main` 自本次许可变更提交起的代码适用下方 CC BY-NC 4.0）。

> **⚠️ 许可证与来源标注要求（CC BY-NC 4.0）**：本项目自身原创代码自许可证变更提交起采用 **[CC BY-NC 4.0](LICENSE)**（© 2026 LeafOwO）。**严禁商业使用**（不得用于商业产品、收费服务或以营利为主要目的的场景）。**拉取、复制、修改或再分发本仓库代码及其衍生作品，必须显著标注来源与署名**：写明作者 **LeafOwO**、来源仓库 `https://github.com/LeafOwO/BridgeStudio`、许可证 **CC BY-NC 4.0**（附许可证链接）以及是否修改，并保留版权与许可声明。第三方组件继续按其各自许可证授权（见 [THIRD_PARTY.md](THIRD_PARTY.md)）。此前已按 MIT 公开的历史提交与旧 Release 附件仍以当时发布的 MIT 条款为准。

<a id="why"></a>
## 💡 为什么是 Bridge Studio

Bridge Studio 是一个**本地优先（local-first）**的工作台：浏览器或 WebView2 桌面壳连接本机 `127.0.0.1:8196` 上的轻量 Python 服务（Web 面板基于标准库 `http.server`，不依赖 aiohttp、Flask 等框架），35 个插件通过 Plugin Bus 注册命令、Web 路由、面板、静态资源、能力与持久化存储。它把「生成前的文稿与画面设计」和「生成后的素材与复用」串在一起，不打包模型或账号。

| 环节 | Studio 负责 | ComfyUI 负责 |
|---|---|---|
| 生成前 | 写词、构图预演、区域与分镜、解析旧图参数、整理素材库、组合提示词/画风/LoRA、字段映射与预检 | 提供 `/object_info`、节点、模型与可执行工作流 |
| 生成中 | 提交任务、队列与任务中心、未完成重跑、进度与实时预览、参考图上传 | 执行采样、显存与队列调度 |
| 生成后 | 图库目录归档与筛选、双图对比、元数据补录、分享副本、一键重抽 | 保存输出文件并返回任务结果 |

**核心卖点**

- ✍️ **从文稿到画面的创作中心**：系列/角色/设定库、分段提示词与锁定保护、逐条确认的 AI 修订、版本分支、Frustum 3D 构图预演与多格分镜排版，可整页或逐格出图。
- 🧠 **一条完整创作链**：查看器解析 → 图片入库 → 提示词/画风/LoRA → 工作流导入 → 字段映射/预检 → 队列 → 图库归档 → 对比/重抽。
- 🔌 **真正的插件化**：35 个顶层插件（15 核心 + 20 扩展）各自带 `manifest.json`，统一注册接口；删除示例插件不影响框架运行。
- 🛡️ **本地优先与严格边界**：默认只监听回环地址；会话、Host/Origin、路径包含、插件路由与 Agent 能力白名单均有显式校验。
- 🤖 **为 AI 助手而设计**：`bin/agent.cmd` 提供 JSON/JSONL 标准流（写操作需 `confirm`），创作中心也支持外部 AI 助手提交待审修订建议。
- 🪟 **Windows 桌面与 Web 双入口**：便携包含 WebView2 桌面壳与离线手册（需 .NET Framework 4.8 与 WebView2），点 X 收入托盘、维护页可退出；也可用系统浏览器访问。
- 📚 **离线可用、可维护**：根目录内置中文离线手册与给 AI 的纯文本指南，文档、测试、发行白名单和卸载器均有独立校验流程。

## ✨ UI3.3 本版要点

- **工作流与 LoRA**：把 ComfyUI 画布或 API 格式 JSON 拖入出图参数页（画布转换需运行中的 ComfyUI）。「提示词正文」集中显示主提示词、质量前缀和其他可识别文本段，按节点编号核对落点；模型权重与 CLIP 权重分别调整，共享文本编码器时自动插入的 LoRA 只调整模型，多个模型不串改 CLIP；同名工作流覆盖必须有唯一目标。修改本次出图参数不改写原始工作流。
- **图库**：按分级目录浏览，两张图拖线对比、全屏看图、快捷键与元数据筛选；选择静态图片开启「分享无数据原图」可生成去元数据 PNG 副本（保存在数据目录 `.state/gallery/Share`；重编码可能改变色彩，不清除水印，也不保证消除所有隐写信息）。
- **画师与图鉴**：「素材 → 画师与图鉴 → Anima 在线标签库 → 下载并合并」可按需导入社区英文标签（约 30 MiB，**可能含成人标签**，支持代理与离线文件），支持全库搜索；本地译文与衣橱预设独立。
- **桌面、日志与队列记忆**：点 X 收入托盘，退出走托盘菜单/维护页/顶栏「退出」；状态页区分 CPU 内存与 GPU 显存，提供 ComfyUI 日志查看与经确认的 AI 排障入口；保留 0.21.8 队列任务记忆与未完成一键重跑（最多 100 条，`config.json` 中 `queue_memory_enabled: false` 可关）。完整变更见 [CHANGELOG.md](CHANGELOG.md)。

## 一组画面怎样完成

### 01　从一份能反复修改的文稿开始

把「夜班列车」拆成候车、进站、启程三页。把所有镜头都要遵守的色调写进系列画风，把人物和背景分成不同段落。锁定人物外貌后，可以让助手逐段润色环境，保留喜欢的版本。

- **同一份资料库**：搜索提示词、画风和预设，查看来源后插入文稿；角色可保留多套服装，参考图由你选择。
- **逐条确认**：AI 修订展示原文与建议，已锁定或在等待回复时改过的内容受到保护。
- **随时回看**：自动保存版本，回到早先稿件继续写时旧分支仍可查看。

### 02　把镜头带回正在写的这一页

在创作中心点「构图」调整透视、机位、人偶和光源，点「提取镜头」把镜头描述写回正文，点「转区域」把物体投影变成可编辑框，每一页单独保存自己的场景。

![构图预演嵌入创作中心，保留三页作品的页签、相机工具和区域转换入口。](docs/images/composition.png)

区域支持矩形、椭圆、多边形、文字和角色。导出 MOSS 布局时按目标格式生成居中坐标，椭圆和多边形采用外接框并保留形状描述；请核对工作流分辨率与布局格式。

### 03　整页排版，或逐格出图

选择分格模板，给每格安排景别、动作和台词，锁住满意的格子再调整其他镜头；可导出 PNG 参考稿，也可把每格转成独立页面。

![夜班列车的四格分镜，示例包含站姿、跑步、坐姿和挥手。](docs/images/storyboard.png)

用底部「工作流」选择工作流和 LoRA，回填当前草稿或确认选页提交；任务中心负责队列、预览、取消与重跑，创作中心按页保存提交时的文稿、参数和任务编号。

<a id="features"></a>
## 🧩 核心功能

### 创作与生成

- **创作中心（`creative_studio`）**：多页分段写词、角色与设定库、锁定段落保护与逐条确认 AI 修订、版本分支、看图反推，内嵌构图预演与分镜排版，按页提交或导出；工程保存在 `.state/creative_studio/`。详见 [创作中心说明](plugins/creative_studio/README.md)。
- **创作工作台 / 出图参数（`studio`）**：选择工作流并按字段映射编辑当次参数，覆盖多段提示词正文与质量前缀、尺寸、步数、CFG、种子、采样器/调度器与本次出图的多组 LoRA 草稿；提交前预检，查看队列与历史，把输出图一键作为参考图回传 ComfyUI input。预检只检查计划，不会上传或提交任务。
- **工作流工具台（`toolflow`）**：导入、预览、分析 UI 与 API 工作流（含 Subgraph 递归展平、rgthree Context 路由与视频工作流字段），识别节点、资产、提示词槽位与 LoRA 栈；可视化编辑 `fields` / `defaults` / 节点输入，提供备份/恢复、重命名、复制、删除、校验与运行；可联动提示词/画风保存。写入与运行需要管理员会话，其中按本机路径导入与设置向导文件上传仅限本机回环；远程管理员可粘贴 JSON 文本。
- **首次设置与工作流管理（`setup` / `workflow`）**：`setup` 自动探测 ComfyUI、扫描工作流与 LoRA、批量导入并推断字段，推断不确定时写入 `notes` 而非静默猜测；`workflow` 保留工作流列表、参数表与 UI JSON 导入等基础入口。
- **提示词、工作流配方与预设（`prompt` / `style` / `preset`）**：`prompt` 负责提示词编译、校验与随机池，固定抽词种子便于复查；`style` 是「工作流配方（参数快照）」，把 LoRA 栈与提示词/参数一起切换，支持继承、局部覆盖、撤销，并可从画风档案一键生成配方；`preset` 保存/应用 LoRA 栈与提示词的命名快照，并支持导入导出。
- **LoRA 中心与 LoRA 栈（`lora_hub` / `lora`）**：`lora_hub` 在自选模型目录建立本地索引，支持来源匹配/检索、分块上传安装、管理器联动与画风配栈草稿；`lora` 页查看并增删改当前工作流默认 LoRA 栈。
- **批量、执行与模型（`batch` / `run` / `queue` / `models`）**：`batch` 从提示词池抽取 N 条互不重复的随机词一次排队；`run` 提供提交/等待/一步到位四种出图模式；`queue` 查看队列与单任务详情、任务记忆（默认开启，最多 100 条，重启框架清空；框架与 ComfyUI 前端入队都会记录完整参数，出图后标记完成，ComfyUI 意外关闭后可一键重跑未完成任务；在 `config.json` 设 `queue_memory_enabled: false` 可关闭）、移除指定等待、中断、清空等待；`models` 枚举底模、LoRA、采样器与调度器。
- **状态与素材（`status` / `image`）**：`status` 做环境体检，支持本机管理员启动 ComfyUI 与释放显存；`image` 上传本地图片到 ComfyUI `input` 目录，用于 img2img、inpaint 或参考图。

### 素材与知识库

- **统一图库（`gallery`）**：分级目录浏览、双图拖线对比、全屏看图与快捷键、元数据筛选、去元数据「分享无数据原图」副本；支持多个媒体目录（scope）、本地 SQLite 索引、元数据解析与人工补录、按提示词/标签/媒体类型筛选、收藏与标签、同盘回收站与恢复，以及一键重抽（草稿 → 预览 → 确认 → 回执，含过期与防重放设计）；列表优先复用带文件树签名校验的快照。源文件不修改，用户元数据保存在本地索引。
- **图库查看器（`viewer`）**：拖入图片查看原图与六分类元数据，一键复制字段、快捷入库（可选目标库）、推送节点、导入导出；换图后重新扫描，不沿用旧结果。
- **画风档案库（`intake`）**：解析图片元数据并做多库分类、自定义库增删改、默认库、跨库去重、预览与提示词补录；统一资源按内容 SHA-256 识别，分别管理集合引用、索引、缩略图与兼容 JSON/Markdown 导出，支持推到 ComfyUI 节点、从画风档案一键生成工作流配方及独立服务运行。
- **画师与图鉴（`tag_library`）**：标签库三栏分类检索、画师前缀与校对状态、本地词库导入，并可按需从 Hugging Face 合并约 30 MiB 的 Anima 社区英文标签（固定修订校验，**可能含成人标签**；本地译文与衣橱预设独立不受影响）。
- **抽取器终端（`extractor`）**：提示词库多库浏览与抽取（可选一个或多个库），自动扫描 `intake` 已选库目录；支持导入、槽位渲染与统一提交。
- **收藏与标记（`annotations`）**：跨库收藏、颜色、标签、备注、文案翻译与定位；来源插件自己的收藏保持不变；翻译属于外发能力，需要明确确认。
- **Civitai 中心（`civitai_hub`）**：检索图片/模型、查看提示词与参数、模型候选、工作流预览与生成映射；归库、生成、每日账号操作均需明确确认；镜像站点可选，仅在本机管理员界面配置账号并按需选择代理，密钥用当前 Windows 用户 DPAPI 保护。
- **群聊采集器 · 独立版（`qqcollect`，试验版）**：试验版；本机 QCE/OneBot 只读增量采集带生成元数据的群图（ComfyUI / A1111 / NovelAI V4–V5）与提示词/工作流候选，支持批量入库、收藏镜像、一键跑图、按 QQ 黑名单/特别关心与 NapCat 群文件扫描下载；状态在 `.state/qqcollect/`，仅本机管理员可用。
- **群聊采集器 · AstrBot 插件版（`qqinbox`，群聊采集箱）**：默认关闭；配合同机 AstrBot 适配器，按允许群清单、专用端口与共享密钥 HMAC 签名接收 QQ 新事件；仅处理新事件不读历史，支持按发送者 QQ 黑名单/特别关心并持久化过滤设置，待审候选保存在内存，复核文本与图片后再选择库入库。

### 自动化与平台

- **Agent 网关（`agent_gateway`）**：`bin/agent.cmd` 提供 JSON/JSONL 标准流，不启动网络服务；能力白名单、输入校验、输出投影、体积上限、非读取操作 `confirm: true` 与 ComfyUI 本机回环限制。
- **Web UI 与 Windows 桌面（`web` / 桌面壳）**：分组侧栏响应式 Web UI，支持手机配对访问（需认证）；Windows 便携版通过 .NET Framework 4.8 + WebView2 提供桌面窗口（`--cpu` 可切桌面软件渲染），点 X 收入托盘，用顶栏「退出」、维护页或托盘菜单真正退出；也可用 `启动面板.cmd` 配合系统浏览器或 `--start` 运行网页后台。
- **框架信息与示例（`meta` / `hello`）**：`meta` 查询插件列表、加载错误与生效配置（不公开完整配置）；`hello` 是 CLI 命令、Web 路由、静态资源、持久化存储四件套示例，另有独立进程示例 `wordstats`，删除目录不影响框架。
- **离线手册**：根目录 [00-使用与维护手册.html](00-使用与维护手册.html) 可离线搜索/打印且不启动服务；[01-给AI的操作与维护指南.txt](01-给AI的操作与维护指南.txt) 供本地助手按步骤核对边界。

<a id="architecture"></a>
## 🏗️ 架构与安全边界

```mermaid
flowchart LR
    subgraph Clients["客户端"]
        Browser["浏览器 / 手机 Web UI"]
        Desktop["Windows 桌面壳<br/>Bridge Studio.exe · WebView2"]
        Agent["本地 Agent CLI<br/>bin/agent.cmd"]
    end

    subgraph Instance["Bridge Studio 本机实例"]
        Web["Web 服务<br/>127.0.0.1:8196 · Python stdlib"]
        Bus["Plugin Bus<br/>35 plugins · registry<br/>capability · workflow_store"]
        Local["本地数据<br/>.state · 图库索引 · 提示词/画风库<br/>工作流 · 配置"]
    end

    Comfy["ComfyUI<br/>127.0.0.1:8188"]
    Sites["外部站点<br/>Civitai / Hugging Face 等"]
    Assets["本地素材目录 / 外置资源库"]
    QQ["AstrBot 同机适配器<br/>QQ 群事件"]

    Browser -->|"HTTP + 会话"| Web
    Desktop -->|"本机回环"| Web
    Agent -->|"JSON / JSONL 标准流<br/>stdin / stdout"| Bus
    Web --> Bus
    Bus --> Local
    Bus -->|"写词/构图定稿 · 预检 / 队列 / 提交"| Comfy
    Bus -->|"仅明确请求"| Sites
    Bus --> Assets
    QQ -->|"本机 HMAC 接口"| Bus
```

边界要点：

- **入口**：桌面壳、Web UI 与 Agent 网关都只操作本机实例；Agent 网关只走 stdin/stdout，不监听端口。
- **生成**：Studio 通过 ComfyUI HTTP 接口读取 `/object_info`、校验并提交任务；ComfyUI 的安装、模型、节点与显存由使用者自行管理。
- **外部请求**：Civitai、Hugging Face 等站点访问只在用户触发检索/匹配/下载/翻译等操作时发生；ComfyUI 联机操作会把工作流与所选素材发送到使用者指定的服务。
- **数据**：配置、`.state`、图库索引、原图/缩略图、任务历史与账号密文都按私人数据对待；不要随仓库、截图或公开日志泄露。

<a id="quickstart"></a>
## 🚀 快速开始

> 开始前可先打开根目录的 [00-使用与维护手册.html](00-使用与维护手册.html)（可离线阅读、不启动服务）。升级/换包前请先按 [维护指南](docs/maintenance.md) 与 [升级说明](docs/upgrade.md) 备份并停止旧实例。

### 方式一：Windows 便携版（推荐）

1. 从 [GitHub Releases](https://github.com/LeafOwO/BridgeStudio/releases/tag/v0.21.8-ui3.3-rc) 下载 `BridgeStudio-v0.21.8-Bplus-UI3.3-RC-win64.zip` 与附件 `SHA256SUMS`，核对 SHA-256：
   ```powershell
   Get-FileHash -Algorithm SHA256 .\BridgeStudio-v0.21.8-Bplus-UI3.3-RC-win64.zip
   ```
2. 将 ZIP **完整解压到新的空目录**（本地 NTFS 目录）。不要在压缩包内直接运行，不要覆盖正在使用的旧实例，也不要放在网络共享或链接目录。
3. 双击包内 `Bridge Studio.exe`（需 .NET Framework 4.8 与 Microsoft Edge WebView2 Evergreen Runtime）打开桌面窗口，或运行 `启动面板.cmd` 使用系统浏览器；二者选其一，不要重复启动。桌面窗口点 X 收入托盘，退出请用托盘菜单、设置维护页或顶栏「退出」。
4. 核对版本：
   ```powershell
   .\runtime\python.exe -I -B -X utf8 py/main.py --version
   ```
   本候选版输出 `agent-bridge 0.21.8`（本候选版保留 `0.21.8` 宿主版本号）。

### 方式二：从当前源码运行

要求 Python `3.10+`（建议 `3.12`），完整回归另需 Node.js。在源码根目录打开 PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe py/main.py web
```

浏览器打开 `http://127.0.0.1:8196/#panel=creative_studio`（首次配置可选择离线进入；加 `--open` 可自动打开浏览器）：

| 想做的事 | 还需要什么 |
|---|---|
| 写词、管理系列、预演构图、排分镜、导出 | 本机 Web 面板即可（无需 ComfyUI） |
| AI 改稿、翻译、看图 | 在创作中心设置兼容 Chat Completions 的服务；看图需要视觉模型 |
| 本地标签反推 | 自备 WD14 兼容模型、标签表、NumPy 与 ONNX Runtime |
| 生成图片或视频 | 可用的 ComfyUI、工作流对应节点与模型 |

### 首次使用与端口说明

1. **确认两个服务端口**：Studio 默认 Web 端口 `8196`，ComfyUI 常用端口 `8188`，彼此独立；配置见实例 `config.json`。
2. **配置 ComfyUI 目录并导入工作流**：拖入画布或 API JSON 或在工作流工具台导入，核对字段映射（`fields` / `defaults` / `params`）与提示词正文落点；旧工作流导入后如字段对不上，用新名称重新导入或在字段编辑器中重新推断检查。
3. **预检后先小图试跑**：预检只检查计划不提交任务；确认无误后在任务中心按 `prompt_id` 核对状态与输出，再把结果归入图库或回传参考图。

| 场景 | 行为 |
|---|---|
| Windows 桌面 `Bridge Studio.exe` | 固定只监听回环 `127.0.0.1`；点 X 收托盘，显式退出才停服务 |
| `启动面板.cmd` / `py/main.py web` / `--start` | 遵循 `config.json` 的 `web_host`（默认 `127.0.0.1`）与端口（默认 `8196`） |
| 手机 / 局域网访问 | 在 `config.json` 设 `"web_host": "0.0.0.0"` 并收紧 `web_allowed_cidrs`，需要时管理员运行 `tools\harden_firewall.ps1 -Apply`；LAN 访问仍需认证 |
| 公网 / 反向代理 | 必须显式 `local_auto_login=false` 并配置认证与 HTTPS 终止；不要直接暴露到公网 |

<a id="workflow-import"></a>
## 📥 工作流导入与适配

- **导入入口**：创作台拖入、路径导入、首次设置批量导入与工作流工具台导入均支持 UI 画布 JSON 与 API JSON；同一内容重复导入按内容复用，明确勾选覆盖且有唯一同名目标才会更新已有登记。
- **字段与多段提示词**：识别多采样器、字符串拼接、SDXL 双输入、置零分支与共享连线；导入器把主提示词、质量前缀及附加段集中展示，可按节点号核对或手调映射。转换画布需要运行中的 ComfyUI 提供 `/object_info`。
- **第三方节点工作流**：含第三方自定义节点或 Subgraph 的图需要对应节点已安装、参数类型可识别；复杂工作流的节点替换、字段规范与验证清单见 [工作流适配指南](docs/workflow-adaptation.md)。

<a id="plugins"></a>
## 🔌 插件生态（35 个顶层插件）

随包提供 **15 个核心底座模块**（`group: core`）与 **20 个扩展工作台**；每个插件各自带 `manifest.json`，统一通过 Plugin Bus 注册命令、Web 路由、面板、静态资源与能力，可在「设置 → 插件管理」单独启停（详见 [插件管理文档](docs/plugin-management.md) 与 [35 插件速查](docs/features.md)）。

### 核心底座模块（15）

| 插件目录 | 名称 | 版本 | 职责简介 |
|---|---|---|---|
| [`batch`](plugins/batch/manifest.json) | 批量出图 | 1.1.0 | 从池里抽 N 条互不重复的随机词，一次排进 ComfyUI 队列，保证每张图的提示词都不同 |
| [`lora`](plugins/lora/manifest.json) | LoRA 栈 | 1.1.0 | 列出可用 LoRA、看当前栈、增删改 |
| [`models`](plugins/models/manifest.json) | 模型枚举 | 1.1.0 | 列出底模 / LoRA / 采样器 / 调度器 |
| [`preset`](plugins/preset/manifest.json) | 预设 | 1.1.0 | LoRA 栈与提示词的命名快照：保存/应用/导入导出 |
| [`prompt`](plugins/prompt/manifest.json) | 提示词 | 1.1.0 | 编译、校验、随机池 |
| [`queue`](plugins/queue/manifest.json) | 队列 | 1.4.0 | 查看队列与单任务详情、输出兼容与实时预览、移除指定等待任务、中断、清空等待、任务记忆与未完成一键重跑 |
| [`run`](plugins/run/manifest.json) | 出图 | 1.1.0 | 提交 / 等待 / 一步到位，四种出图模式 |
| [`setup`](plugins/setup/manifest.json) | 首次设置 | 1.1.0 | 自动探测 ComfyUI、批量导入工作流并生成字段表 |
| [`status`](plugins/status/manifest.json) | 状态与电源 | 1.2.0 | 环境体检、本机管理员后台启动 ComfyUI、释放显存 |
| [`studio`](plugins/studio/manifest.json) | 创作工作台 | 1.0.0 | 工作流字段、预检、队列、历史与参考图 |
| [`style`](plugins/style/README.md) | 工作流配方 | 1.2.0 | 工作流配方（参数快照）：LoRA 栈 + 提示词/参数一键切换，支持继承、局部覆盖、撤销与从画风档案生成 |
| [`toolflow`](plugins/toolflow/README.md) | 工作流工具台 | 0.7.0 | 工作流导入/分析/字段编辑/运行/插件能力联动 |
| [`workflow`](plugins/workflow/manifest.json) | 工作流 | 1.1.0 | 列工作流、看参数表、导入 UI 格式 json、整理元数据与依赖清单 |
| [`env_manager`](plugins/env_manager/manifest.json) | 环境管理 | 1.0.0 | 环境体检、依赖安装、加速组件候选、环境快照回滚与可复现配方 |
| [`node_manager`](plugins/node_manager/manifest.json) | 节点管理 | 1.0.0 | 自定义节点扫描/安装/启停/更新/回滚、启动日志诊断与依赖冲突扫描 |

### 扩展工作台（20）

| 插件目录 | 名称 | 版本 | 职责简介 |
|---|---|---|---|
| [`creative_studio`](plugins/creative_studio/README.md) | 创作中心 | 1.0.0 | 多页写词、角色、AI 修订、区域与漫画分镜、本地反推和出图记录 |
| [`agent_gateway`](plugins/agent_gateway/manifest.json) | Agent 命令入口 | 1.0.0 | bin/agent.cmd · 一次 JSON / 标准流 JSONL，不启动网络服务 |
| [`annotations`](plugins/annotations/manifest.json) | 收藏与标记 | 1.1.0 | 跨库标记、收藏、定位与按需翻译；原生收藏仍由来源管理。 |
| [`civitai_hub`](plugins/civitai_hub/README.md) | Civitai 中心 | 1.0.0 | Civitai 图片提示词、模型候选、工作流预览和明确确认联动 |
| [`extractor`](plugins/extractor/manifest.json) | 抽取器终端 | 2.5.0 | 提示词库多库浏览/抽取（可选一个或多个库），自动扫描 intake 已选库目录；导入/槽位渲染/统一提交 |
| [`gallery`](plugins/gallery/manifest.json) | 图库 | 2.1.0 | 多目录图片与视频、生成参数、提示词补录、检索、收藏和回收恢复 |
| [`hello`](plugins/hello/README.md) | Hello 示例插件 | 1.0.0 | 演示插件四件套：CLI 命令 / Web 路由 / 静态资源 / 持久化存储。删掉这个目录不影响框架。 |
| [`image`](plugins/image/manifest.json) | 图片素材 | 1.1.0 | 上传本地图片到 ComfyUI 的 input 目录（img2img / inpaint / 参考图） |
| [`intake`](plugins/intake/README.md) | 画风档案库 | 1.9.0 | 画风档案库（intake）：图片元数据解析、多库入库（自定义增删改/默认库/跨库去重）+ 画风/提示词浏览复制 + 推送到 ComfyUI 节点；含面板/生图/独立运行 |
| [`lora_hub`](plugins/lora_hub/README.md) | LoRA 中心 | 1.0.0 | 离线索引与安装、来源匹配、管理器联动和画风配栈 |
| [`meta`](plugins/meta/manifest.json) | 框架信息 | 1.1.0 | 插件列表、加载错误、生效配置 |
| [`previz`](plugins/previz/README.md) | 构图预演（试验版） | 1.0.0 | 三维构图预演工作台：Frustum 3D 视锥预演、MOSS 空间编译、姿态/视角扩展与无头渲染（试验版） |
| [`qqcollect`](plugins/qqcollect/README.md) | 群聊采集器 · 独立版 | 1.2.0 | 独立版群聊采集器（试验版）：读取本机 QCE/OneBot 收集带生成元数据的群图、提示词与工作流，支持快捷入库、收藏与一键跑图 |
| [`qqinbox`](plugins/qqinbox/README.md) | 群聊采集箱（AstrBot 版） | 1.1.0 | 按需接收 AstrBot 指定群新素材，逐项复核、添加例图、选择资源库。 |
| [`tag_library`](plugins/tag_library/README.md) | 画师与图鉴 | 1.0.0 | 画师与图鉴：标签库浏览、五类取数、校对状态、本地导入与 Anima 社区标签按需下载，支持抽取器联动 |
| [`viewer`](plugins/viewer/README.md) | 图库查看器 | 1.5.0 | 内置网页图库查看器：拖图解析元数据/快捷入库（可选目标库）/原图/元数据六分类/一键复制/推送节点/导入导出 |
| [`web`](plugins/web/manifest.json) | Web 界面 | 1.1.0 | 启动手机可访问的单页界面 |
| [`model_hub`](plugins/model_hub/manifest.json) | 模型库 | 1.0.0 | 统一模型库、只读共享目录、哈希去重、回收站、Civitai/HuggingFace 与下载队列 |
| [`console`](plugins/console/manifest.json) | 文件与终端 | 1.0.0 | 本机管理员文件浏览、纯文本编辑（乐观锁/备份）与系统终端入口 |
| [`webui`](plugins/webui/manifest.json) | ComfyUI 原生界面 | 1.0.0 | 等待就绪、日志查看与新窗口打开原生 WebUI |

> 另有 3 个可选伴随组件（Windows 桌面壳 [companions/desktop](companions/desktop/README.md)、ComfyUI 节点 [Image-Meta-Inspector](companions/ComfyUI-Image-Meta-Inspector/README.md)、AstrBot 采集适配器 [astrbot_plugin_studio_inbox](companions/astrbot_plugin_studio_inbox/README.md)），不计入上述 35 个顶层插件；解压主包不会自动把它们安装到外部软件。

<a id="security"></a>
## 🔐 安全与隐私

Bridge Studio 按「本机可信个人电脑」设计默认体验，但把网络、路径、权限与卸载操作都做成显式边界。完整说明与部署限制见 [SECURITY.md](SECURITY.md)。

### 默认网络与会话

- **只监听回环**：默认绑定 `127.0.0.1`；桌面窗口固定回环，`启动面板.cmd` / `py/main.py web` 遵循 `config.json` 的 `web_host`。
- **本机自动登录有严格前提**：`local_auto_login` 默认开启，仅在请求来自回环、`Host` 唯一且为 `127.0.0.1`、`localhost` 或 `[::1]` 并匹配实际监听端口时签发管理员会话。出现 `Forwarded`、`Via`、`X-Real-IP`、`X-Forwarded-*` 等代理标记或跨站来源时不自动登录。
- **LAN / 反向代理必须认证**：共享电脑或反代部署应在首次启动前把实例 `config.json` 的 `local_auto_login` 设为布尔 `false` 并重启；显式 token（`Authorization` 或 `?t=`）不会回退到自动登录。
- **会话与配对**：浏览器会话使用 `HttpOnly`、`SameSite` Cookie；管理员可生成短效（120 秒）一次性二维码配对码，只可兑换一次会话，不暴露长期 token；`viewer` 角色不会因本机访问升级。
- **Host 与来源校验**：请求校验 `Host` 白名单；POST 校验 `Origin` / `Referer` 同源；匿名请求不能直接访问受保护 API。

### 路径、插件与组件

- **路径包含与链接复核**：图库/输出/插件静态等路径限制在配置根目录内；工作流导入路径仅允许本机管理员显式选择并做包含性校验，解析符号链接、目录联接与重解析点并复核最终路径；`path_keys` 能力在非回环调用时直接拒绝。
- **路由级权限**：敏感本机路由标记 `local_browser_only`（要求本机管理员且同源）；需要浏览器会话的路由使用 `browser_session_only`；插件路由继承宿主令牌、viewer 只读与来源校验。
- **Agent 网关**：只开放策略表白名单中的 `(provider, capability)`；非读取操作（write / submit / outbound / cancel 等）要求顶层布尔值 `confirm: true`；ComfyUI 类能力仅接受本机回环目标，网络审计钩子拒绝外部地址与不匹配端口；输出只保留声明字段并限制体积。
- **伴随组件**：ComfyUI 节点 `Image-Meta-Inspector` 的面板路由默认仅接受回环同源请求，Studio 地址也仅允许回环；`intake` 独立服务默认回环 + 同源 JSON，显式 `--allow-remote` 模式没有内置账号认证，只应在受控网络使用。
- **插件不是沙箱**：插件是可执行代码，独立进程也不构成安全隔离；只加载可信来源与核对过摘要的插件。

### 账号与数据

- Civitai 账号仅在本机管理员界面配置；密钥使用当前 Windows 用户 DPAPI 保护，可选代理；不要把账号密钥写入工作流、截图或日志。
- 翻译、外部站点检索、模型查询、图片预览与 ComfyUI 联机可能把正文、提示词、参数或素材发送到外部服务；纯离线使用不要触发这些操作。
- 群聊采集器 · AstrBot 插件版（`qqinbox`）默认关闭，只处理允许群的新事件；待审候选保存在内存，重启前应处理需要保留的内容；黑名单/特别关心过滤配置保存在 `.state/qqinbox/filters.json`。独立版（`qqcollect`）只读本机 QCE/OneBot 并使用本机管理员路由，采集状态、图片、群文件下载与过滤/特别关心配置保存在 `.state/qqcollect/`，其中含群号/群名/提示词，分享前请勿打包。

### 保留数据的卸载器

- 根目录 `卸载 Bridge Studio.exe` 只处理可信包清单中 SHA-256 未变的程序文件；无代码签名，不声称抵御本机恶意管理员。
- 只接受本机 NTFS 子目录；不递归删除、不跟随链接、不跨卷；占用进程、清单变化、修改文件或无法核实的进程会停止操作。
- 预览显示范围与保留项，执行需要绑定当前用户、包根与计划摘要的一次性短效票据（约 5 分钟）；程序文件原子移入同卷 `.bridge-undo-*` 备份槽。
- **不删除用户数据**：配置、`.state`、用户库、素材、工作流、外置目录、非随包插件与个人文件全部保留；恢复只补缺，目标冲突拒绝。

<a id="agent"></a>
## 🤖 AI 自动化：本机标准流网关

Bridge Studio 自带 `agent_gateway` 插件，给本地 AI 助手提供稳定的 JSON / JSONL 标准输入输出协议。它不启动网络服务，也不等同于网页登录；在应用根目录执行：

```powershell
.\bin\agent.cmd --help
.\bin\agent.cmd --list

# 查询已加载插件清单（只读）
'{"id":"plugins-1","op":"call","provider":"meta","name":"system.plugins","payload":{}}' | .\bin\agent.cmd

# 分页查询最近输出作品（只读）
'{"id":"gallery-1","op":"call","provider":"gallery","name":"gallery.list","payload":{"limit":8}}' | .\bin\agent.cmd
```

- **协议形态**：UTF-8 单个对象、数组（最多 32 项）或 `--jsonl` 每行一条。单输入上限 256 KiB，单响应（含批处理整包）上限 128 KiB，JSONL 每次进程最多 4096 行；大结果分页读取。
- **能力发现**：`--list` 或 `op: "list"` 返回 `providers`、`capabilities`、`inputs`、`access`、作用域、`admin_only` 与 `confirm_required`；`!` 表示必填输入。只有策略表白名单中的 `(provider, capability)` 会暴露，输出也会按字段投影过滤。
- **读取模式（read）**：查询插件、工作流结构、字段、图库/提示词库、模型与队列状态等；按需请求最小页大小，不要把完整响应贴到公开日志。
- **写入与提交模式（write / submit）**：`write` 如 `toolflow.workflow.prompt.set` / `gallery.favorite`，`submit` 如 `toolflow.workflow.run` / `run.submit`；另有外发 `outbound` 与取消 `cancel` 策略项。非读取操作需在**顶层**提供布尔值 `"confirm": true`，且这是执行前提而非用户授权的替代。
- **本机网络限制**：需要连接 ComfyUI 的能力仅接受当前实例的本机回环上游；外部地址或不匹配端口会返回 `not_local`。网关是本地可信进程接口，不应暴露给远程调用者。
- **错误处理**：读取 `error.code` 与 `error.hint`；`confirmation_required` 表示缺少确认，`capability_not_exposed` / `capability_not_found` 表示策略未开放或未注册，`not_local` 表示目标不符合本机限制。结果不明时不要自动重试写入。完整帧格式、批量语义与错误码见 [docs/agent-gateway.md](docs/agent-gateway.md)。

<a id="docs"></a>
## 📚 文档导航

| 文档 | 内容 |
|---|---|
| [docs/README.md](docs/README.md) | 文档索引与组件入口 |
| [docs/quickstart.md](docs/quickstart.md) | 安装、登录设置、便携包与源码启动、卸载流程 |
| [docs/user.md](docs/user.md) | 用户手册：从一张图到一次可核对的生成 |
| [docs/features.md](docs/features.md) | 35 个顶层插件速查表（15 核心 + 20 扩展） |
| [docs/kano-absorption.md](docs/kano-absorption.md) | Kano 吸收功能一览（K-01..K-23）与安全边界 |
| [plugins/creative_studio/README.md](plugins/creative_studio/README.md) | 创作中心详细说明（写词、构图、区域、分镜、AI 修订） |
| [docs/workflow-adaptation.md](docs/workflow-adaptation.md) | 第三方节点工作流适配与字段规范 |
| [docs/plugin-management.md](docs/plugin-management.md) | 设置页插件启停、重试与卸载归档 |
| [docs/maintenance.md](docs/maintenance.md) | 停机、备份、迁移与配置/状态位置 |
| [docs/troubleshooting.md](docs/troubleshooting.md) | 按症状排障与可复现反馈模板 |
| [docs/upgrade.md](docs/upgrade.md) | 升级、回退、恢复与保留数据卸载 |
| [docs/agent-gateway.md](docs/agent-gateway.md) | Agent 标准流协议 v1、批量语义与错误码 |
| [docs/plugin-dev.md](docs/plugin-dev.md) | 插件开发：清单、API 2 注册、约束与测试 |
| [docs/workers.md](docs/workers.md) | 独立进程插件与 worker 配置 |
| [docs/release.md](docs/release.md) | 构建、离线回归、双包验收与发行 |
| [docs/ai-upgrade.md](docs/ai-upgrade.md) | 给 AI 的版本升级指南：同步版本、白名单、手册与双包校验 |
| [FOR_AI.md](FOR_AI.md) | 给本地 AI 助手的任务边界与操作约定 |
| [SECURITY.md](SECURITY.md) | 隐私与安全模型、登录、卸载器与数据边界 |
| [THIRD_PARTY.md](THIRD_PARTY.md) | 第三方组件、许可证与再分发条件 |
| [CHANGELOG.md](CHANGELOG.md) | 版本变更记录 |
| [LICENSE](LICENSE) | CC BY-NC 4.0 许可证正文（禁止商用、须署名并标注来源） |
| [00-使用与维护手册.html](00-使用与维护手册.html) | 离线中文阅读版手册（可搜索、打印） |
| [01-给AI的操作与维护指南.txt](01-给AI的操作与维护指南.txt) | 给本地 AI 的纯文本操作指南 |

<a id="development"></a>
## 🛠️ 开发与测试

### 源码结构

```text
py/agentbridge/      核心：入口、配置、插件加载、registry、workflow_store、能力与内置服务
web/                 标准库 HTTP 服务与静态单页界面（web/static）
plugins/             35 个顶层插件，各自含 manifest.json、plugin.py、静态资源与测试
companions/          Windows 桌面壳、ComfyUI Image-Meta-Inspector 节点、AstrBot 适配器
tools/               source_release、build_manual、portable、upgrade、plugin_package、ui2api 等
tests/               Python unittest 套件、Node.js UI 测试（*.test.cjs）、发布回归与维护夹具
docs/                用户、维护、协议、插件开发、发行与故障排查文档
```

### 常用命令

```powershell
# 离线回归：在隔离临时副本中运行 Python 与 Node.js 测试
python -I -B -X utf8 tests/run_release.py

# 便携运行时（Windows x64，内置 CPython 3.14）
.\runtime\python.exe -I -B -X utf8 tests\run_release.py

# 源码白名单与审计检查（发行前必跑）
python -I -B -X utf8 tools/source_release.py --check

# 检查根目录离线手册是否与 Markdown 同步；需要审阅变更时生成到新目录
python -I -B -X utf8 tools/build_manual.py
python -I -B -X utf8 tools/build_manual.py --out "$env:TEMP\bridge-manual-review"
```

- 当前发布回归基线：**955 Python tests · 236 JS tests · 73 JS syntax checks**（`feat/kano-absorption-20261228` 实测基线；`main` 基线为 819 Python · 217 JS · 63 JS syntax checks），无跳过；`tests/run_release.py` 会在独立临时目录复制公开源码，清空 `AGENT_BRIDGE_*` 等环境变量后逐套件执行。
- 完整回归需要 Node.js 与已安装 `requirements.txt` 的 Python；Windows 桌面 `windows-full` 还需匹配的桌面构建与测试环境，未配置桌面构建条件时 `run_release.py` 报告 `standard` profile（本 RC 与本提交实测均为 `standard` profile 全量通过、0 跳过；`windows-full` 桌面实机回归未在本次重跑）。便携运行时为固定 CPython 3.14.7 x64（详见 [docs/release.md](docs/release.md)）。
- 单插件开发与约束见 [docs/plugin-dev.md](docs/plugin-dev.md)；新插件必须登记到 `tools/source_release.py` 的公开白名单，并补充正常、拒绝、恢复与回滚测试。
- 修改行为或文档后，按需同步 `docs/` Markdown、根目录离线手册（`tools/build_manual.py`）与 `tools/source_release.py` 白名单；不要在真实使用中的实例目录里运行构建或测试。

<a id="contributing"></a>
## 🤝 贡献、许可与致谢

- **贡献**：欢迎提交 Bug 报告、文档修正与聚焦的 Pull Request。改动前说明目标与影响面，为行为变更补充正常、拒绝、恢复/回滚测试；不要提交真实配置、`.state`、用户图片、token 或内部日志；安全敏感问题请按 [SECURITY.md](SECURITY.md) 的私密渠道报告。
- **许可证与署名（CC BY-NC 4.0）**：项目自身原创代码采用 **[CC BY-NC 4.0](LICENSE)**（© 2026 LeafOwO），**禁止商业使用**；拉取或再分发代码时必须署名 **LeafOwO** 并标注来源项目地址（`https://github.com/LeafOwO/BridgeStudio`）、许可证链接与修改情况，推荐在衍生项目 README 顶部放置以下声明：

  ```text
  本项目基于 Bridge Studio 修改/引用（或部分代码来源于 Bridge Studio）：
  原始项目：https://github.com/LeafOwO/BridgeStudio
  原作者：LeafOwO
  许可证：CC BY-NC 4.0（禁止商业使用）https://creativecommons.org/licenses/by-nc/4.0/
  修改说明：已修改（或：未修改）
  ```

  便携运行时、Python 依赖、WebView2 SDK、Lucide 图标与 AstrBot 适配器等第三方组件仍按各自许可证分发（包括其原有的 MIT / Apache-2.0 / BSD / ISC 等许可），完整清单见 [THIRD_PARTY.md](THIRD_PARTY.md) 与各目录许可文件。历史已按 MIT 公开的提交与旧 Release 附件仍以原 MIT 许可为准。
- **致谢**：感谢 ComfyUI、AstrBot 与所有开源依赖的维护者；创作流程设计参考了 [Penna](https://github.com/storyAura/Penna)；界面使用 [Lucide 图标](plugins/creative_studio/LUCIDE-LICENSE.txt)。构图预演内含 Frustum 3D 能力，可选外部姿势参考库仅做本地登记不随包分发（其素材版权以原作者条款为准）。

---

<div align="center">
<sub>🌉 Bridge Studio 0.21.8 B+ · UI3.3-RC　·　Studio 负责创作编排与提交，ComfyUI 负责生成。</sub>
</div>
