<div align="center">

<h1>🌉 Bridge Studio <sub>0.21.8 · 实验版</sub></h1>

<p><strong>本地优先的 ComfyUI 素材管理与创作工作台</strong><br>
把图片参数、图库、提示词、画风、LoRA、工作流和队列收进一个可在本机运行的工作台。</p>

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Version 0.21.8 实验版](https://img.shields.io/badge/version-0.21.8%20%E5%AE%9E%E9%AA%8C%E7%89%88-2ea44f?style=flat-square)](CHANGELOG.md)
[![MIT License](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](LICENSE)
[![tests: 780 Python · 204 JS](https://img.shields.io/badge/tests-780%20Python%20%C2%B7%20204%20JS-6f42c1?style=flat-square)](tests/run_release.py)
[![29 plugins](https://img.shields.io/badge/plugins-29-8b5cf6?style=flat-square)](docs/features.md)
[![Windows portable | Web UI](https://img.shields.io/badge/Windows-portable%20%7C%20Web%20UI-0078D6?style=flat-square&logo=windows&logoColor=white)](docs/quickstart.md)

[快速开始](#quickstart) · [核心功能](#features) · [架构](#architecture) · [工作流导入](#workflow-import) · [插件生态](#plugins) · [安全模型](#security) · [文档导航](#docs)

</div>

> **一句话定位**：**Studio 负责组织和提交，ComfyUI 负责生成。**

<a id="why"></a>
## 💡 为什么是 Bridge Studio

Bridge Studio 是一个**本地优先（local-first）**的 ComfyUI 周边工作台：浏览器或桌面壳连接本机 `127.0.0.1:8196` 上的轻量 Python 服务（Web 面板基于标准库 `http.server`，不依赖 aiohttp、Flask 等框架），29 个插件通过 Plugin Bus 注册命令、Web 路由、面板、静态资源、能力与持久化存储。

它不替代 ComfyUI，也不打包模型、节点或账号。把 **ComfyUI 当成生成引擎**，把 Studio 当成生成前后的控制台：

| 环节 | Studio 负责 | ComfyUI 负责 |
|---|---|---|
| 生成前 | 解析图片参数、整理素材库、组合提示词/画风/LoRA、维护字段映射与预检 | 提供 `/object_info`、节点、模型与可执行工作流 |
| 生成中 | 提交任务、队列与任务中心、历史回执核对、参考图上传 | 执行采样、显存与队列调度 |
| 生成后 | 图库归档、标签/收藏、回收站、一键重抽、元数据补录 | 保存输出文件并返回任务结果 |

**核心卖点**

- 🧠 **一条完整创作链**：查看器解析 → 图片入库 → 提示词/画风/LoRA → 工作流导入 → 字段映射/预检 → 队列 → 图库归档 → 重抽。
- 🔌 **真正的插件化**：29 个顶层插件各自带 `manifest.json`，统一注册 CLI、Web 路由、面板、静态资源、能力与存储；删除 `hello` 示例插件不影响框架。
- 🛡️ **本地优先与严格边界**：默认只监听回环地址；会话、Host/Origin、路径包含、插件路由与 Agent 能力白名单均有显式校验。
- 🤖 **为 AI 助手而设计**：`bin/agent.cmd` 提供 JSON/JSONL 标准流，能力目录可查询，读写分离，非读取操作强制 `confirm`，输出字段受投影限制。
- 🪟 **Windows 桌面与 Web 双入口**：便携包内含 WebView2 桌面壳与离线手册，运行需要系统 .NET Framework 4.8 与 WebView2 Evergreen Runtime；也可用系统浏览器或手机访问（需认证）。
- 📚 **离线可用、可维护**：根目录内置中文离线手册与给 AI 的纯文本指南，文档、测试、发行白名单和卸载器均有独立校验流程。

<a id="release"></a>
## 0.21.8 队列任务记忆与未完成一键重跑（实验版）

- **合入 0.21.7 静态审计修复**：修复静态审计确认的 15 项 High、45 项 Medium 及可落地 Low/Info 问题，覆盖本机登录与 Host/Origin 边界、远程图片与工作流路径校验、群文件 SSRF 防护、intake 权限与解压预算、toolflow 子图上限、LoRA 预览、previz CDP/SVG、提权脚本与桌面卸载组件等。
- **队列任务记忆（`queue` 1.4.0，最低宿主 0.21.8）**：默认开启，在框架目录 `queue_cache/` 记录最近 100 条入队任务的完整参数（框架提交同步记录，ComfyUI 前端提交由后台轮询 `/queue` 补录；超出 100 条顶掉最早记录，重启框架时清空）；任务在 ComfyUI 历史中出现成功记录后标记完成，队列消失且无历史记录的任务标记为未完成丢失；任务中心新增任务记忆卡片、参数详情与「重跑未完成」一键重跑，重跑前会跳过仍活跃或已终结任务。可在 `config.json` 设 `queue_memory_enabled: false` 关闭。
- 文档、离线手册与公开源码白名单同步；源码包文件数增至 498。离线标准回归基线为 Python 780 项、JavaScript 204 项、脚本语法 52 项，0 跳过；未接入真实 ComfyUI 出图或真实浏览器人工验收。

## 0.21.7 群文件一致性与恢复（实验版）

- 群文件按群、按批次提交，未完成的分页保留旧记录。任务面板显示页数和完整目录数。
- 断点续传核对强 ETag、本地断点和响应范围。上游提供 SHA-256 时会核对成品。程序中断后自动核对已保存但未登记的文件。
- 源码包支持单独验包，持续集成增加解包重建比对。升级前请停掉旧实例，备份状态目录并使用新的解压目录。

## 0.21.6 群聊采集增强（实验版）

> 本版为**实验版**：按真实反馈修复群聊采集器，并新增黑名单/特别关心、NovelAI V4–V5 元数据与群文件扫描。

- **群聊采集器 · 独立版（`qqcollect` 1.1.0，试验版）**：新增批量快捷入库（≤40 张/次，逐张复核并返回失败原因）；采集/群文件任务结束后自动刷新面板；QCE/OneBot 错误带 `result`/retcode 与可行动提示；新增黑名单 QQ（采集跳过并隐藏已有图片/候选）与特别关心 QQ（图库独立页、卡片标记、群文件按上传者筛选）；新增「群文件」页，经 NapCat 扩展接口扫描列目录并支持断点续传、rkey 重取与 `file_id` 失效重列；支持 NovelAI V4/V5 元数据（Comment/iTXt/stealth 隐藏元数据）并支持快捷入库、批量入库与一键跑图。详见 [插件说明](plugins/qqcollect/README.md)。
- **群聊采集器 · AstrBot 插件版（`qqinbox` 1.1.0）**：AstrBot 适配器 1.1.0 事件附带发送者 QQ；采集箱支持黑名单（接收时拒绝且隐藏已有候选）与特别关心（★/只看特别关心），设置持久化；支持 NovelAI V4/V5 元数据复核入库。
- **画风档案库（`intake` 1.9.0）**：元数据解析支持 NovelAI V4/V5（Comment/iTXt/stealth_pnginfo/stealth_pngcomp、角色提示词、模型/采样/尺寸/LoRA 权重），扫描、入库与导出同步支持。
- **文档与安全**：更新 QCE 上游链接/安装说明与排查硬条件；状态目录新增群文件下载（`.state/qqcollect/group_files/`）与采集箱过滤配置（`.state/qqinbox/filters.json`），分享前请勿打包私人目录。

## 0.21.5 群聊采集器独立版（历史）

> 0.21.5 为上一实验版：新增群聊采集器独立版插件（`qqcollect`，试验版），并包含 0.21.4 的内置 MIMI 工作流、节点兼容目录与多模式字段扩展。

- **群聊采集器 · 独立版（`qqcollect` 1.0.0，试验版）**：新增独立插件（不依赖 AstrBot），读取本机 QCE 只读消息接口与 OneBot rkey，按群增量/定时收集带生成元数据的 QQ 群图；归档图片内嵌工作流、文本消息工作流 JSON 与零散提示词候选；面板支持搜索/筛选/灯箱/配方/统计/收藏书签/待删恢复/批量；与画风档案库（快捷入库）、收藏与标记（来源类型 `qqcollect` 单向镜像）、出图（一键跑图）和抽取器联动。需要启用画风档案库（intake）做元数据识别；只收录 ComfyUI / A1111 生成元数据，详见 [插件说明](plugins/qqcollect/README.md)。已有「群聊采集箱（`qqinbox`）」保留为群聊采集器 · AstrBot 插件版。
- **内置 MIMI 工作流（两份，均不含任何个人 LoRA 配置与触发词）**：`mimi_moss_k2`（MIMI · MOSS+K2 日用整理版）提供三张运行模式图（双采 MOSS→K2、MOSS 单采、K2 单采），支持主提示词、质量前缀、ResolutionSelector 画幅、MOSS/K2 两套模型与采样参数、SLG、保存开关与前缀与显存清理；使用公开自定义节点时在描述与 `custom_nodes` 中留下下载地址（ComfyUI-KJNodes https://github.com/kijai/ComfyUI-KJNodes 、ComfyUI-Easy-Use https://github.com/yolain/ComfyUI-Easy-Use ）。`mimi_moss_k2_native`（MIMI · MOSS+K2 全原生节点版）是仅使用 ComfyUI 核心节点（`StringConcatenate` 拼接质量前缀、无任何自定义节点与保存开关门）的同功能版本。个人 LoRA 节点、便签、`ImpactInt` 内部编号、前端分组节点均不进入内置图。
- **节点兼容目录**：新增 `py/agentbridge/node_catalog.py`（随框架发布），登记 rgthree `Fast Groups Bypasser/Muter`、`Any Switch`、Easy-Use `anythingIndexSwitch`/`blocker`/`cleanGpuUsed`、`ImpactInt`、LoraManager、KJNodes `JoinStringMulti`、`ResolutionSelector`、`VRAMCleanup` 等节点的来源、前端/内部属性、动态输入与穿透规则，供转换、分析、校验与字段推断共用。
- **工作流页面（创作台）**：参数按 `section` 分组；`choices` 渲染带标签下拉；`advanced` 收进折叠区；`variants` 随模式切换动态显隐；多 LoRA 堆栈可用下拉选择分组编辑并分别保存草稿；隐藏字段不渲染也不提交。
- **多模式图与字段扩展**：`registry` 支持 `api_variants` + `variant_field` 选图、字段按 `variants` 生效、`targets` 按变体切换节点、`virtual` 虚拟选路字段；`describe` 返回变体默认值与 LoRA 栈默认项；提交、预检、批量和工具台运行均按变体加载图。
- **识别并兼容类似工作流**：UI→API 转换跳过前端分组节点、剪枝不可从输出节点到达的孤立节点、忽略 bypass/mute 断开的可选链接警告；分析器穿透 `ConditioningZeroOut`/`VRAMCleanup`/条件合并等节点、把置零负向词标记为隐藏、从 `ResolutionSelector` 推断尺寸字段、识别多采样阶段与模型/保存/门开关字段；校验器接受节点目录登记的动态输入（不再把 `any_N`、`string_N` 等报为未知输入）。
- **工作流工具台**：分析结果新增「可调字段」表与「已隐藏不可调项」统计，提示词表隐藏被置零的负向词，预览和「用分析结果填充 fields」使用同一份可调字段清单。
- **版本与测试**：`toolflow` 升至 0.7.0（最低宿主 0.21.5）；新增/更新离线测试覆盖节点目录、MIMI 三模式图、变体字段、置零负向词、ResolutionSelector、动态输入与连通性剪枝。

## 0.21.3 稳定性更新

Windows 后台模式仅保留托盘图标，不发送气泡或悬浮提示。本版改进并发建库、跨进程配置更新、深目录素材保存与升级回退。未安装 ComfyUI 时可从首次设置页选择「离线进入」。升级请使用新目录，按[维护指南](docs/maintenance.md)备份和迁移。

## 0.21.2 新特性

> 0.21.1 的插件管理与 QA 修复继续保留；0.21.2 新增图库快捷键、右上角齿轮设置入口、三张内置基础工作流、工作流扫描扩展与 AI 适配教程，以及 Windows 纯后台托盘入口。

- **图库快捷键**：详情弹层默认小键盘 ←/→ 翻页、↑/↓ 放大/缩小、Delete 移入回收站（回车二次确认）；收藏、适应窗口、关闭等动作可在「设置 → 图库快捷键」录制，支持组合键与冲突提示，一键恢复默认，保存在当前浏览器。
- **设置入口**：从底部导航移到页面右上角固定齿轮按钮，带激活态，样式与现有顶栏控件一致；支持 `?tab=set` 深链与面板返回。
- **内置基础工作流**：公开包新增 `moss`（MOSS-Image）、`anima`（Anima）、`krea2`（Krea-2 Turbo）三张仅用 ComfyUI 核心节点的最小文生图工作流，设置对齐官方模板/蓝图，字段可在创作台直接调整；模型名不同时在对应下拉里改选即可。
- **默认扫描地址扩展**：工作流扫描新增框架基础工作流目录（`workflows/_builtin/`）与未配置 `comfy_dir` 时的 ComfyUI 默认/检测位置，支持嵌套子文件夹；使用有界递归遍历（跳过链接/重解析点，限制目录数、深度、文件数、字节与耗时）并缓存结果。
- **给 AI 的工作流适配教程**：新增 `docs/workflow-adaptation.md`，说明如何把含第三方节点的工作流改造为 Bridge Studio 适配的核心节点工作流，含节点替换表、官方默认设置基线、字段规范与验证清单。
- **后台运行托盘图标**：纯后台启动（`Bridge Studio.exe --start`）以及 `启动面板.cmd` / `comfyctl-web.cmd` / `py/main.py web --tray` 会在 Windows 通知区域显示 Bridge Studio 托盘图标，单击/双击重新打开面板，右键可打开程序目录或退出后台服务；仅在 Windows 生效，添加失败不影响 Web 服务。

## 🆕 0.21.1 新特性

> 0.21.0 的试验版插件「构图预演（`previz` 1.0.0）」、外部姿势参考库与预览输出兼容继续保留；0.21.1 在设置页新增「插件管理」，并集中修复实机 UI 回归问题。

- **设置页「插件管理」**：直接查看已加载、已关闭、加载失败、旧版回退与停止失败的插件；支持查看详情（简介、版本、作者、分组、能力/面板/worker 状态）、单独关闭/启用、重试加载/重试关闭、卸载归档（可恢复）与跳转插件库（manifest 有合法 `homepage` 时）；关闭的插件不再加载，也不会被其他插件联动，且不影响其他插件。
- **插件元数据与扩展性**：manifest 支持可选 `description` / `homepage` / `group` / `author`；13 个核心插件标记 `group: core`，其余默认扩展工作台；后续新增插件无需修改管理页代码。
- **稳定性与安全**：管理接口仅限本机管理员并限制请求体；配置写入统一为原子更新；卸载先退役再移动归档并支持失败回滚；`worker.py` 加固并发关闭、失败重试与 pending 跟踪。
- **面板与入口**：`panel.js` 新增 `refresh()` / `ready()` 导出，稳健处理失败、空列表、旧入口与深链；统一面板入口的未加载提示；设置页按 manifest 分组。
- **实机回归修复**：修复 QA-001~QA-011 及 previz/toolflow 相关静态问题（设置向导/配置优先级、默认工作流下拉、LoRA 预设校验与应用、抽取器重复收藏/设置、字段编辑器状态等）。

## 🆕 0.21.0 新特性（试验版）

> 0.20.0 的预览输出兼容与生成中实时预览继续保留；0.21.0 新增**试验版**插件「构图预演（`previz` 1.0.0）」，将 Frustum 3D 视锥预演全量并入框架，并支持外部姿势参考库本地登记。

- **构图预演（`previz` 1.0.0，试验版）**：27 种投影与 A/B 混合、3D 场景/26 关节人偶、32 套姿势库＋9 个快捷姿势、自由摆姿、2D 排版框、参考底图、主光源、MOSS Layout 编译（双入口：UI 原语义 `compileLayout` 与 CLI/API 诊断语义 `compile`）、PNG 四通道/SVG/AI 提示词、服务端工程库与 v4/v3 工程兼容、`previz-pack/1` 扩展库（自定义姿势/视角/场景与分类）。
- **无头渲染**：`comfyctl previz render` 单镜/批量/多通道/联系表，标准库 CDP 直连本机 Chrome/Chromium/Edge（不再依赖 Selenium），保留原始 spec 额外警告与输出文件命名契约。
- **外部姿势参考库（不随包分发）**：支持本地登记 ComfyUI `Goohai-ImageLibrary-Comfyui` / `ai-pose-gallery-zh` 姿势参考图库目录，按体系/分类/角度浏览、灯箱、复制参考信息与设为 3D 参考底图；插件不附带任何素材/索引，需用户自行下载并遵守原作者非商业条款。
- **试验版提示**：新插件界面交互、真实浏览器视觉细节与后续姿势/视角/模块扩展仍可能调整；升级前请保留旧版与数据快照。

## 🆕 0.20.0 新特性

- **预览与输出节点兼容**：预览面板支持 `PreviewImage` 等 `type=temp` 预览节点输出，支持无 UI 回传的保存节点（`SaveImageKJ`、WAS `Image Save` 等）按执行时间窗与文件名前缀有界发现；`ui.files` 路径去重后转为媒体项、不再误当文本；音频输出可播放，3D/未知输出不再显示破图。
- **生成中实时预览**：提交时按配置写入 `extra_data.preview_method`（默认 `latent2rgb`，可在 `config.json` 的 `preview_method` 设为 `none`/`default`/`auto`/`taesd`）；统一提交与进度 WS 的 `client_id`，协商 `supports_preview_metadata` 并解析 ComfyUI 二进制预览帧（event 1/4），面板运行中通过 `GET /api/progress/preview` 实时显示预览图，无帧/关闭时保持进度条。
- **安全边界与降级**：新增 `GET /api/job/file`（参数/链接/媒体白名单校验、16 MiB 上限、票据校验与 ComfyUI `/view` 代理回退）；WS 单帧/分片上限收紧至 8 MiB 并限制分片数量；新增 `too_large` 错误码与 413 映射；`queue` 插件 1.3.0（最低宿主 0.20.0）。

## 🆕 0.19.0 新特性

> 0.18.0 的模块拆分、BridgeSDK、Subgraph/rgthree Context 与图库快照等能力继续保留；0.19.0 新增独立「画师与图鉴」插件、抽取器联动、Anima 外部词库本地导入，以及设置页版本与更新检查。

- **画师与图鉴（`tag_library` 1.0.0）**：独立插件，三栏浏览 8 个分组 / 40 个大类 / 381 个分类 ID；五类取数（总榜缓存、画师名单、版权角色、作品/长尾/总览卡精确取数、FTS5+trigram 通用搜索）；校对状态与裁决详情；支持导入千绘 `tags.sqlite` / `danbooru-dictionary` / JSON（含插件快照）/ CSV / TSV / TXT，合并或替换（替换前自动备份，单事务回滚保护），后台任务可轮询/取消。
- **抽取器联动（`extractor` 2.5.0）**：图鉴选中浮层可发送到抽取器指定库（`prompt.save`），并显示已保存/已存在条目；抽取器工具栏「从图鉴加入」仅在有写权限且检测到该插件时显示，通过同源 iframe picker 与 `postMessage` 把归一化后的标签追加到编辑框，校验来源、ticket、origin 与 dialog 状态。
- **Anima 外部词库本地导入**：兼容 `anima-wardrobe-v4/pools@N` 等格式，保留浏览/筛选/多选/复制/发送/picker 与 canon 预设展开体验；词库数据与上游源码不随框架仓库或发行包分发，仅在界面与文档提供作者署名、上游链接、PolyForm Strict 许可说明与导入引导，由用户导入自己的本地副本。canon 展开为独立 clean-room 实现（按导入 JSON 原始键序，可能与上游节点输出顺序不同）。
- **设置页版本与更新检查**：每次启动后台尝试检查一次 GitHub 最新 Release，支持手动检查、显示当前/最新版本与快捷打开项目地址；不弹出更新或失败提示，连接不上 GitHub 时显示「无法链接至 GitHub」；并发检查单飞合并。
- **开发者升级指南**：新增 `docs/ai-upgrade.md`，说明给 AI 升级版本时的同步清单、白名单、离线手册与双包校验。

## 🆕 0.18.0 新特性

> 0.17.0 的 SQLite 并发底座与性能热点继续保留；0.18.0 完成审计路线图阶段 3/4：巨石模块拆分、前端 BridgeSDK 与多脚本化、ComfyUI Subgraph/rgthree Context/视频字段、术语与界面收敛。更早版本见 [CHANGELOG.md](CHANGELOG.md)。

- **后端巨石拆分**：`intake_core/libraries.py` 拆为 `lib_io` / `lib_md` / `lib_dedupe` / `lib_registry` / `lib_styles` / `lib_prompts`；`intake_core/api.py` 拆为 `api_ingest` / `api_catalog` / `api_export`；`extractor/terminal_core/store.py` 拆为 `store_core` / `store_volumes` / `store_search` / `store_settings` / `store_migrate` mixin；原路径保留薄门面与全部私有符号兼容。
- **共享媒体底座**：新增 `agentbridge.media_meta`（有界容器读取、EXIF 子 IFD、PNG/JPEG/WebP 尺寸、有限解压）；gallery 直接复用，intake 在宿主内可选复用并保留独立运行回退。
- **前端 BridgeSDK 与多脚本**：新增 `web/static/bridge-sdk.js` 统一 `esc` / `safeUrl` / `safeOpen` / `api`（超时与 401 停轮询）/ `createPoller` / `BridgeChannel`；intake、extractor 的前端拆为多份普通 `<script>`（不使用 ES Module，兼容 Node vm 测试）；`style` 改由 `BridgeChannel` 通知宿主，不再穿透宿主文档；`toolflow` / `workflow` 补齐请求序号。
- **ComfyUI 进阶图结构**：`uiconvert` 支持 Subgraph 递归展平、实例输入/输出重接、实例 widgets 常量注入、rgthree Context / Context Big 字段路由与级联；`tools/ui2api.py` 复用同一转换器；`LoadVideo` / `VHS_LoadVideo` / `VHS_VideoCombine` 等视频工作流在解析器与自动字段中推断视频源、帧率、帧数、缩放、格式/前缀/CRF 等字段。
- **图库快照复用**：`gallery` 为快照增加轻量文件树变更签名（目录 mtime + 媒体文件大小/mtime），首页优先复用 `latest_snapshot()`；新出图/回收会立即使其失效，显式 `snapshot` 仍可固定分页视图。
- **工作流配方与画风档案库**：`style` 定名为「工作流配方（参数快照）」，`intake` 定名为「画风档案库」，画风档案卡片新增“生成配方”一键写入 `style.json`；设置页插件列表按「核心底座模块（13）/ 扩展工作台（13）」分组。
- **工程与回归**：静态门禁扩展检查所有 HTML CSP、脚本引用已登记、禁止直接访问宿主 `parent.document/state` 与顶层 `return`；当前回归基线 **542 Python · 129 JS · 41 语法检查**，0 跳过。

<a id="features"></a>
## 🧩 核心功能

### 创作与生成

- **创作工作台（`studio`）**：选择工作流并按字段映射编辑当次参数，覆盖提示词、尺寸、步数、CFG、种子、采样器/调度器与 LoRA 栈；提交前预检，查看队列与历史，把输出图一键作为参考图回传 ComfyUI input。预检只检查计划，不会上传或提交任务。
- **工作流工具台（`toolflow`）**：导入、预览、分析 UI 与 API 工作流（含 Subgraph 递归展平、rgthree Context 路由与视频工作流字段），识别节点、资产、提示词槽位与 LoRA 栈；可视化编辑 `fields` / `defaults` / 节点输入，提供备份/恢复、重命名、复制、删除、校验与运行；可联动提示词/画风保存。写入与运行需要管理员会话，其中按本机路径导入与设置向导文件上传仅限本机回环；远程管理员可粘贴 JSON 文本。
- **首次设置与工作流管理（`setup` / `workflow`）**：`setup` 自动探测 ComfyUI、扫描工作流与 LoRA、批量导入并推断字段，推断不确定时写入 `notes` 而非静默猜测；`workflow` 保留工作流列表、参数表与 UI JSON 导入等基础入口。
- **提示词、工作流配方与预设（`prompt` / `style` / `preset`）**：`prompt` 负责提示词编译、校验与随机池，固定抽词种子便于复查；`style` 是「工作流配方（参数快照）」，把 LoRA 栈与提示词/参数一起切换，支持继承、局部覆盖、撤销，并可从画风档案一键生成配方；`preset` 保存/应用 LoRA 栈与提示词的命名快照，并支持导入导出。
- **LoRA 中心与 LoRA 栈（`lora_hub` / `lora`）**：`lora_hub` 在自选模型目录建立本地索引，支持来源匹配/检索、分块上传安装、管理器联动与画风配栈草稿；`lora` 页查看并增删改当前工作流默认 LoRA 栈。
- **批量、执行与模型（`batch` / `run` / `queue` / `models`）**：`batch` 从提示词池抽取 N 条互不重复的随机词一次排队；`run` 提供提交/等待/一步到位四种出图模式；`queue` 查看队列与单任务详情、任务记忆（默认开启，最多 100 条，重启框架清空；框架与 ComfyUI 前端入队都会记录完整参数，出图后标记完成，ComfyUI 意外关闭后可一键重跑未完成任务；在 `config.json` 设 `queue_memory_enabled: false` 可关闭）、移除指定等待、中断、清空等待；`models` 枚举底模、LoRA、采样器与调度器。
- **状态与素材（`status` / `image`）**：`status` 做环境体检，支持本机管理员启动 ComfyUI 与释放显存；`image` 上传本地图片到 ComfyUI `input` 目录，用于 img2img、inpaint 或参考图。

### 素材与知识库

- **统一图库 2.1（`gallery`）**：支持多个媒体目录（scope）、本地 SQLite 索引、元数据解析与人工补录、按提示词/标签/媒体类型筛选、收藏与标签、同盘回收站与恢复，以及一键重抽（草稿 → 预览 → 确认 → 回执，含过期与防重放设计）；列表优先复用带文件树签名校验的快照。源文件不修改，用户元数据保存在本地索引。
- **图库查看器（`viewer`）**：拖入图片查看原图与六分类元数据，一键复制字段、快捷入库（可选目标库）、推送节点、导入导出；换图后重新扫描，不沿用旧结果。
- **画风档案库（`intake`）**：解析图片元数据并做多库分类、自定义库增删改、默认库、跨库去重、预览与提示词补录；统一资源按内容 SHA-256 识别，分别管理集合引用、索引、缩略图与兼容 JSON/Markdown 导出，支持推到 ComfyUI 节点、从画风档案一键生成工作流配方及独立服务运行。
- **抽取器终端（`extractor`）**：提示词库多库浏览与抽取（可选一个或多个库），自动扫描 `intake` 已选库目录；支持导入、槽位渲染与统一提交。
- **收藏与标记（`annotations`）**：跨库收藏、颜色、标签、备注、文案翻译与定位；来源插件自己的收藏保持不变；翻译属于外发能力，需要明确确认。
- **Civitai 中心（`civitai_hub`）**：检索图片/模型、查看提示词与参数、模型候选、工作流预览与生成映射；归库、生成、每日账号操作均需明确确认；镜像站点可选，仅在本机管理员界面配置账号并按需选择代理，密钥用当前 Windows 用户 DPAPI 保护。
- **群聊采集器 · 独立版（`qqcollect`，试验版）**：试验版；本机 QCE/OneBot 只读增量采集带生成元数据的群图（ComfyUI / A1111 / NovelAI V4–V5）与提示词/工作流候选，支持批量入库、收藏镜像、一键跑图、按 QQ 黑名单/特别关心与 NapCat 群文件扫描下载；状态在 `.state/qqcollect/`，仅本机管理员可用。
- **群聊采集器 · AstrBot 插件版（`qqinbox`，群聊采集箱）**：默认关闭；配合同机 AstrBot 适配器，按允许群清单、专用端口与共享密钥 HMAC 签名接收 QQ 新事件；仅处理新事件不读历史，支持按发送者 QQ 黑名单/特别关心并持久化过滤设置，待审候选保存在内存，复核文本与图片后再选择库入库。

### 自动化与平台

- **Agent 网关（`agent_gateway`）**：`bin/agent.cmd` 提供 JSON/JSONL 标准流，不启动网络服务；能力白名单、输入校验、输出投影、体积上限、非读取操作 `confirm: true` 与 ComfyUI 本机回环限制。
- **Web UI 与 Windows 桌面（`web` / 桌面壳）**：响应式单页 Web UI，支持手机配对访问（需认证）；Windows 便携版通过 .NET Framework 4.8 + WebView2 提供桌面窗口，驱动同一个本地 Web 服务；也可用 `启动面板.cmd` 配合系统浏览器。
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
        Bus["Plugin Bus<br/>29 plugins · registry<br/>capability · workflow_store"]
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
    Bus -->|"预检 / 队列 / 提交"| Comfy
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

> 开始前先看根目录的 [00-使用与维护手册.html](00-使用与维护手册.html)（可离线阅读，不会启动服务）。

### 方式一：Windows 便携版（推荐）

1. 从可信发行渠道取得 `BridgeStudio-v0.21.8-win64.zip` 与独立 `SHA256SUMS`，在下载目录核对摘要：
   ```powershell
   Get-FileHash -Algorithm SHA256 .\BridgeStudio-v0.21.8-win64.zip
   ```
2. 将 ZIP 解压到**新的本地 NTFS 目录**；不要在压缩包内直接运行，不要覆盖正在使用的实例，也不要放在网络共享或链接目录。
3. 双击 `Bridge Studio.exe`（需要 .NET Framework 4.8 与 Microsoft Edge WebView2 Evergreen Runtime）或运行 `启动面板.cmd`（使用系统浏览器）。二者选其一，不要重复启动。
4. 核对版本：
   ```powershell
   .\runtime\python.exe -I -B -X utf8 py/main.py --version
   ```
   应输出 `agent-bridge 0.21.8`。

### 方式二：从源码运行

要求 Python 3.10+。Web 面板本身只依赖标准库；基础依赖为 `requests` 与 `Pillow`（见 `requirements.txt` / `pyproject.toml`）。可选安装 `segno` 以启用配对二维码。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt      # 或：pip install -e .
python py/main.py web --host 127.0.0.1
```

打开 `http://127.0.0.1:8196/`。需要自动打开浏览器可加 `--open`；完整回归测试还需要 Node.js，但启动面板不要求。

### 首次使用流程

1. **确认地址与端口**：Studio 默认 Web 端口 `8196`，ComfyUI 常用默认端口 `8188`，这是两个独立服务。桌面窗口不显示端口；可用 `Bridge Studio.exe --status`、实例 `config.json` 的 `web_port` 或 `启动面板.cmd` 终端输出核对。
2. **选择 ComfyUI 目录**：在首次设置向导中自动探测或手动指定 ComfyUI 目录，也可导入工作流 JSON 文件。
3. **导入工作流并确认字段映射**：用设置向导或工作流工具台检查节点、提示词槽位与 `fields` / `defaults` / `params`。
4. **预检**：在创作台点击预检，确认节点、必填输入、模型与参数无误；预检不会提交任务。
5. **生成与核对**：先提交一张小图，在任务中心按 `prompt_id` 核对状态与输出文件。
6. **归档与复用**：把结果加入图库、补录元数据、收藏/打标，必要时一键重抽。

### 端口、桌面与局域网

| 场景 | 行为 |
|---|---|
| Windows 桌面 `Bridge Studio.exe` | 固定只监听回环，适合个人本机使用 |
| `启动面板.cmd` / `py/main.py web` | 遵循 `config.json` 的 `web_host`（默认 `127.0.0.1`）与端口；默认 `8196` |
| 手机 / 局域网访问 | 在实例 `config.json` 设 `"web_host": "0.0.0.0"` 并保留/收紧 `web_allowed_cidrs`，用 `启动面板.cmd` 启动；需要时管理员运行 `tools\harden_firewall.ps1 -Apply`；LAN 访问仍需认证 |
| 公网 / 反向代理 | 必须显式 `local_auto_login=false`，配置认证与 HTTPS 终止；HTTP 本身不保密，不要直接暴露到公网 |

<a id="workflow-import"></a>
## 📥 工作流导入指南

ComfyUI 工作流分两种格式：**UI JSON** 保存画布布局与节点位置，**API JSON** 描述实际提交图。二者不能仅靠改后缀互换；UI 转 API 需要 ComfyUI 在线提供 `object_info`。

```text
工作流输入（路径 / 粘贴文本 / 文件上传 / 拖拽 JSON）
        │
        ▼
格式识别（UI / API）──► UI→API 转换（需 ComfyUI 在线 object_info）
        │                          │
        │                          ├─► missing_classes / unsupported / warnings
        ▼                          ▼
节点分析与资产检查 ──► fields / defaults / params 映射 ──► 预检 validate ──► 提交 / 队列
```

### 支持的入口

- **路径**：本机管理员可在设置向导或工具台按路径读取 `.json`；远程会话不能按本机路径导入，只能粘贴 JSON 文本。
- **文本**：在工作流工具台粘贴 UI 或 API JSON；设置向导提供单文件导入兜底。
- **文件上传 / 拖拽**：设置向导与工作流工具台支持选择或拖入工作流 JSON 文件。
- **自动 ID**：导入时可留空，由系统生成工作流 ID；也可显式指定自定义 ID。
- **默认扫描地址**：设置向导与工作流工具台会扫描框架基础工作流目录（`workflows/_builtin/`）、ComfyUI 的默认用户工作流目录及常见/检测到的 ComfyUI 位置，支持嵌套子文件夹；扫描带文件数、字节数、目录数、深度与时间预算及缓存，触达上限会明确提示不完整。
- **适配指南**：需要把含第三方节点的工作流改成适配 Bridge Studio 的核心节点工作流时，按[给 AI 的工作流适配与优化指南](docs/workflow-adaptation.md) 执行。

### 字段概念

| 概念 | 含义 |
|---|---|
| `fields` | 对外暴露的可编辑控件：绑定 `(node_id, input_name)`，含类型、范围、选项、步长与必填信息 |
| `defaults` | 工作流的基准值；未改动的参数从默认值开始 |
| `params` | 本次提交的覆盖值；与 `defaults` 合并后生成最终 API graph |
| `prompt_slot` | 正向/反向提示词槽位映射；0.16.0 可穿过 `Conditioning` 中间节点识别 |
| `id` | 工作流稳定标识；用于创作台、工具台、Agent 能力与预设引用 |

### 子图、Context 与视频工作流

- **UI 格式转换依赖在线 ComfyUI**：需要目标 ComfyUI 的 `object_info` 才能把画布节点映射为 API 图；离线时只能导入 API 格式或稍后重试。解析前会先递归展平 Subgraph，再按实际内部节点类收集 `object_info`。
- **Subgraph 递归展平**：支持 `definitions.subgraphs` 递归展开与多层嵌套（深度上限 16，循环引用会给出警告并跳过）；实例输入的外部链接重接到内部目标，未外接的 widget 值经合成 PrimitiveNode 注入；实例输出按定义重接给下游；实例 bypass/mute 状态会传播到内部节点。
- **rgthree Context 字段路由**：`Context (rgthree)` / `Context Big (rgthree)` 作为透明路由器，按输出槽名把上游链接/常量转发给下游；支持 `context` 输入的级联继承与字段覆盖。找不到对应上游输入时会给出警告并断开该链路。
- **视频工作流一等字段**：`LoadVideo` / `VHS_LoadVideo` / `VHS_LoadVideoPath` 等的视频源、帧率、缩放、帧数、跳过帧与抽帧间隔，以及 `VHS_VideoCombine` / `SaveVideo` 等的输出帧率、格式、文件名前缀、循环、CRF 等会推断为可编辑字段（工具台分析与首次设置均支持）。
- **缺失自定义节点会明确报告**：`missing_classes` / `unsupported` / `warnings` 会列出缺少或不支持的节点类型，不会静默丢弃或伪装成功；先在目标 ComfyUI 安装对应节点，再重新扫描/导入。
- **提示词与 LoRA 栈**：自动推断失败时会给出 `notes`，需要人工指定 `prompt_slot` 或编辑字段；LoRA 栈与模型字段以最终预检为准。
- **安全分享**：工作流可能包含绝对路径、文本和外部资源引用，分享前请单独审查。

<a id="plugins"></a>
## 🔌 插件生态（29 个顶层插件）

所有插件位于 `plugins/<id>/`，目录名与 `manifest.json` 的 `id` 一致，通过宿主 API 2 注册。下列版本与随包清单一致；实际加载结果以当前实例为准。

### 核心底座模块（13）

| 插件 ID | 版本 | 用途 |
|---|---|---|
| `studio` | 1.0.0 | 创作工作台：字段编辑、预检、队列、历史、参考图 |
| `toolflow` | 0.7.0 | 工作流工具台：Subgraph/rgthree Context/视频字段、节点兼容目录、可调字段分析、多模式图与多 LoRA 栈、导入编辑、运行与插件联动 |
| `workflow` | 1.1.0 | 工作流基础管理：列表、参数表、导入 UI JSON |
| `setup` | 1.1.0 | 首次设置：探测 ComfyUI、扫描并批量导入工作流、生成字段表 |
| `prompt` | 1.1.0 | 提示词编译、校验与随机池 |
| `style` | 1.2.0 | 工作流配方（参数快照）：提示词/参数 + LoRA 栈，继承/覆盖/撤销，可从画风档案生成 |
| `preset` | 1.1.0 | 预设：LoRA 栈与提示词的命名快照及导入导出 |
| `lora` | 1.1.0 | LoRA 栈：查看、增删改当前工作流默认栈 |
| `batch` | 1.1.0 | 批量出图：从池中抽 N 条不重复随机词并排队 |
| `run` | 1.1.0 | 出图：提交/等待/一步到位，四种出图模式 |
| `queue` | 1.4.0 | 队列：查看队列与单任务详情、输出兼容与实时预览、任务记忆与未完成一键重跑、移除等待、中断、清空等待 |
| `models` | 1.1.0 | 模型枚举：底模、LoRA、采样器、调度器 |
| `status` | 1.2.0 | 状态与电源：环境体检、启动 ComfyUI、释放显存 |

### 扩展工作台（16）

| 插件 ID | 版本 | 用途 |
|---|---|---|
| `image` | 1.1.0 | 图片素材：上传本地图片到 ComfyUI input 目录 |
| `gallery` | 2.1.0 | 统一图库：多目录、索引、元数据、标签、收藏、回收站、快照复用、一键重抽 |
| `viewer` | 1.5.0 | 图库查看器：拖图解析、六分类元数据、快捷入库/复制/推送 |
| `intake` | 1.9.0 | 画风档案库：元数据解析（ComfyUI/A1111/NovelAI V4–V5）、多库分类、去重、预览、统一资源与一键生成配方 |
| `extractor` | 2.5.0 | 抽取器终端：多库提示词浏览/抽取、槽位渲染、统一提交；支持从画师与图鉴加入标签 |
| `tag_library` | 1.0.0 | 画师与图鉴：本地标签库浏览、五类取数、校对状态、数据导入、Anima 外部词库本地导入与抽取器联动 |
| `annotations` | 1.1.0 | 收藏与标记：跨库收藏、颜色/标签/备注、按需翻译 |
| `lora_hub` | 1.0.0 | LoRA 中心：本地索引、来源匹配、安装、管理器联动、画风配栈 |
| `civitai_hub` | 1.0.0 | Civitai 中心：检索、提示词/模型、工作流预览、确认式联动 |
| `qqcollect` | 1.1.0 | 群聊采集器 · 独立版（试验版）：QCE/OneBot 增量采集（含 NovelAI V4–V5）、批量入库、黑名单/特别关心、群文件扫描下载与一键跑图 |
| `qqinbox` | 1.1.0 | 群聊采集器 · AstrBot 插件版（群聊采集箱）：AstrBot 本机 HMAC 接收、逐项复核与入库、黑名单/特别关心过滤 |
| `agent_gateway` | 1.0.0 | Agent 命令入口：JSON/JSONL 标准流，不启动网络服务 |
| `meta` | 1.1.0 | 框架信息：插件列表、加载错误、生效配置 |
| `web` | 1.1.0 | Web 界面：启动手机可访问的单页界面 |
| `previz` | 1.0.0 | 构图预演（试验版）：Frustum 3D 视锥预演、MOSS 编译、姿势/视角扩展、无头渲染与外部姿势参考库本地登记 |
| `hello` | 1.0.0 | Hello 示例插件：CLI/路由/静态资源/持久化四件套 |

> 外装伴随组件 [ComfyUI-Image-Meta-Inspector](companions/ComfyUI-Image-Meta-Inspector/README.md) 与 [AstrBot 适配器](companions/astrbot_plugin_studio_inbox/README.md) 不计入以上 29 个顶层插件，也不会因解压自动安装。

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
| [docs/features.md](docs/features.md) | 29 个顶层插件速查表 |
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
| [LICENSE](LICENSE) | MIT 许可证正文 |
| [00-使用与维护手册.html](00-使用与维护手册.html) | 离线中文阅读版手册（可搜索、打印） |
| [01-给AI的操作与维护指南.txt](01-给AI的操作与维护指南.txt) | 给本地 AI 的纯文本操作指南 |

<a id="development"></a>
## 🛠️ 开发与测试

### 源码结构

```text
py/agentbridge/      核心：入口、配置、插件加载、registry、workflow_store、能力与内置服务
web/                 标准库 HTTP 服务与静态单页界面（web/static）
plugins/             29 个顶层插件，各自含 manifest.json、plugin.py、静态资源与测试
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

- 当前发布回归基线：**780 Python tests · 204 JS tests · 52 JS syntax checks**，无跳过；`tests/run_release.py` 会在 `tests/` 下的临时隔离目录复制公开源码，清空 `AGENT_BRIDGE_*` 等环境变量后逐套件执行。
- 完整回归需要 Node.js、Python 依赖与 Windows x64 桌面构建环境（`windows-full` profile）；缺失桌面条件时使用 `standard` profile。便携运行时为固定 CPython 3.14.7 x64（详见 [docs/release.md](docs/release.md)）。
- 单插件开发与约束见 [docs/plugin-dev.md](docs/plugin-dev.md)；新插件必须登记到 `tools/source_release.py` 的公开白名单，并补充正常、拒绝、恢复与回滚测试。
- 修改行为或文档后，同步 `docs/` Markdown、根目录离线手册与发行白名单；不要在真实使用中的实例目录里运行构建或测试。

<a id="contributing"></a>
## 🤝 贡献、许可与致谢

- **贡献**：欢迎提交 Bug 报告、文档修正与聚焦的 Pull Request。改动前先说明目标与影响面；为行为变更补充正常、拒绝、恢复/回滚测试；不要提交真实配置、`.state`、图片、token 或内部日志；安全敏感问题请按 [SECURITY.md](SECURITY.md) 的私密渠道报告。
- **许可证**：项目自身代码采用 [MIT License](LICENSE)。便携运行时、Python 依赖、WebView2 SDK、ComfyUI 节点与 AstrBot 适配器等按各自许可分发，完整清单见 [THIRD_PARTY.md](THIRD_PARTY.md)。
- **致谢**：感谢 ComfyUI、AstrBot 与所有开源依赖的维护者；感谢 29 个顶层插件与 3 个可选伴随组件（Windows 桌面壳、`Image-Meta-Inspector`、AstrBot 采集适配器）的持续打磨。伴随组件不会因解压自动安装，也不计入 29 个顶层插件。

---

<div align="center">
<sub>Bridge Studio 0.21.8 · Studio 负责组织和提交，ComfyUI 负责生成。</sub>
</div>
