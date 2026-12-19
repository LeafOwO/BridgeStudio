# 群聊采集器 · 独立版（`qqcollect`）

**试验版**。Bridge Studio 内置插件，不依赖 AstrBot：直接读取本机 QCE（QQChatExporter）只读消息接口与 OneBot 的图片 rkey，按群增量收集带生成元数据的 QQ 群图片，并归档图片内嵌的工作流、文本消息里的工作流 JSON 与零散提示词候选。

> 与「群聊采集箱（`qqinbox`）」的区别：`qqinbox` 是**群聊采集器 · AstrBot 插件版**，由同机 AstrBot 适配器推送新事件，只收新消息；`qqcollect` 是**独立版**，自己通过 QCE 拉取历史时间窗口并维护每群游标，可手动或定时增量收集。两套数据互不相通。

## 前提

- 本机运行 [QQChatExporter（QCE）](https://github.com/Young-Lord/QQChatExporter) 本地 HTTP 服务（默认 `http://127.0.0.1:40653`），已登录 Windows QQ NT，并生成可读的 token 文件（默认用户主目录下 `.qq-chat-exporter/security.json`）。
- 本机运行 OneBot 11 HTTP 服务（NapCat 等，默认 `http://127.0.0.1:3000`），用于取图片下载所需的 `rkey`。没有 OneBot 时只能使用 QCE 返回的本地缓存路径取图。
- 启用 Studio 内置的**画风档案库（`intake`）**插件：采集器复用它的 `asset.inspect` 做图片元数据识别与入库前复核；未启用时不会启动采集并会提示原因。
- QCE / OneBot 地址只允许本机回环（`127.0.0.1` / `localhost` / `::1`）。页面与路由仅限本机管理员。

## 使用

1. 打开面板「群聊采集器 · 独立版」（`/plugin/qqcollect/`）。
2. 点「设置」，填写 QCE 地址、OneBot 地址、token 文件路径，添加要采集的 QQ 群（数字群号、显示名、是否敏感群），按需开启：
   - **收集工作流**（默认开）：归档 PNG/JPEG/WebP 元数据里的 ComfyUI `workflow` / `prompt` 图（含 `comment` / `description` 字段及其包装 JSON），以及文本消息中的 ComfyUI 工作流 JSON。
   - **收集零散提示词**（默认关）：对 8–16384 字符的文本消息调用 `intake` 的文本识别，命中提示词/画风才保存候选；也可配置「提示词关键词」（如 `提示词:`、`prompt:`），以关键词冒号开头的内容强制收录。
   - **自动增量**（默认关）：按 5–1440 分钟间隔自动跑一次增量（首次等待一个间隔，不在插件加载时立即连网）。
3. 顶栏选择范围（增量 / 最近 3 天 / 7 天 / 30 天 / 本月全量 / 重查已有元数据），点「开始采集」。首次增量没有游标时从本月 1 日 00:00 开始；后续从上次截止时间重叠 2 分钟继续。
4. 任务在后台运行，面板显示阶段、计数与日志，可随时「取消任务」。中途取消或某群有时间窗口拉取失败时**不推进该群游标**，下一轮会重拉（按 md5 / 内容 sha256 去重）。

## 收集与过滤规则

- 只处理 QCE 返回的普通图片（跳过 `picSubType` 1/7/11 表情包、路径含 `Emoji` 的图、长边 ≤768 的小图）。
- 下载前先用前 128 KiB 做前缀筛查（PNG 看首个 IDAT 前是否有文本块；其他格式看生成参数关键词），拿不准才完整下载。
- 完整下载优先 QCE 本地缓存路径，否则用 OneBot rkey 从 QQ 图片源取图；单文件上限 8 MiB，仅接受 PNG / JPEG / WebP，按真实内容魔数决定格式。
- 通过 `intake.asset.inspect` 复核，只有带生成数据（ComfyUI / A1111）才保留原图；无元数据、损坏或超限的临时文件立即丢弃，不入库、不进待删箱。
- 保留的原图不改不缩放，存于状态目录 `images/<群号>/<md5>.<ext>`；缩略图为 480px JPEG（`thumbs/<md5>.jpg`）。
- 移入待删只移动到 `trash/<群号>/`，可在「待删」页恢复，不直接删除文件；不清理目录里来路不明的文件。

## 与其他插件联动

- **画风档案库（`intake`）**：`asset.inspect`、`asset.libraries`、`asset.contribute`。灯箱「快捷入库」先预览可编辑字段（正/负提示词、模型、LoRA 栈、采样、尺寸、slug、标签），选择目标库后由服务端把原图编码为 `image_b64` 交给统一资源库；是否保留原图由勾选决定（`keep_original`）。只对 ≤8 MiB 的 PNG/JPEG/WebP 生成图开放；超限/其他格式可查看与复制配方，但不能快捷入库。
- **收藏与标记（`annotations`）**：收藏以采集器本地状态为准，同时单向镜像到 `annotations.update`（来源类型 `qqcollect`，标识为紧凑 JSON `["<群号>","<md5>"]`）；镜像失败不影响本地收藏。可在 `/plugin/annotations/?type=qqcollect` 查看、加颜色/标签/备注/翻译；在标注页取消星标不会回写采集器本地收藏。
- **出图（`run`）**：灯箱「一键跑图」选择已登记工作流后调用 `run.submit`。只填写该工作流默认变体下实际可写的正向/负向字段与种子字段（`keep` 沿用原图种子、`random` 随机、`none` 不覆盖）；不还原原图底模、LoRA 栈、采样参数或其他分支。需要 ComfyUI 运行且启用出图插件。
- **抽取器（`extractor`）**：提示词候选可「保存到抽取器」（`prompt.save`），列出库时调用 `prompt.libraries`；不可用时提示降级。
- **提示词候选快捷入库**：提示词候选可就地走 `asset.contribute` 文本资源入库（不带原图、`keep_original=false`），目标库由用户勾选。

## 明确不做 / 已知限制

- 不接 AstrBot 或 OneBot 实时事件、不回复 QQ 消息；不自动下载 QQ 群文件或聊天记录附件；工作流只从图片内嵌元数据、文本消息 JSON、手动粘贴导入三种来源收集。
- 不会自动把收集到的工作流 JSON 转换成 Studio 可调工作流（需在工作流工具台/ComfyUI 另行导入）；不会自动重放原图工作流。
- 元数据识别只覆盖 ComfyUI / A1111（经 `intake` 的 Python 解析器）；来源分享版脚本里的 SwarmUI / NovelAI 解析未移植，这类图会因 `matched=false` 计入 `no_metadata` 跳过。
- 不迁移旧分享版的 `data.json / marks.json / images/` 数据；状态从空库开始。
- QCE / OneBot 实机联调需要本机真实服务；没有真实服务时只能运行离线模拟测试。**本版开发环境未运行 QCE/OneBot，真实群采集标记为未执行**，首次使用请按上面步骤实测。
- 状态目录含群号、群名、图片与提示词，分享或打包前请勿带上 `.state/qqcollect/`。

## 数据与安全

- 状态目录默认 `.state/qqcollect/`：`config.json`（只存 token 文件路径，不存 token 内容）、`gallery.sqlite3`、`images/`、`thumbs/`、`trash/`。
- QCE / OneBot / QQ 图片请求全部使用直连 opener：不读取系统代理、不跟随 HTTP 重定向；QQ 下载固定 `multimedia.nt.qq.com.cn`，`originImageUrl` 必须是以 `/` 开头的相对路径且拒绝 `//`、`..`、反斜杠、控制字符和 scheme。
- 从 QCE 获取的 `md5HexStr` 必须匹配 32 位小写十六进制才进入数据库与路径；扩展名按真实图片格式决定。
- 所有路由位于 `/api/qqcollect/*`，要求本机管理员会话与回环来源，处理器带 `local_browser_only`；页面遵循框架 CSP，无内联脚本、无 `innerHTML`。
- 数据库使用框架的 SQLite 工具（WAL、busy_timeout、显式事务）；任务单线程编排、下载/前缀筛查使用有界线程池；插件退役只置停止事件，不阻塞框架。
