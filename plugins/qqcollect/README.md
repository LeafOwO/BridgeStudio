# 群聊采集器 · 独立版（`qqcollect`）

**试验版**。Bridge Studio 内置插件，不依赖 AstrBot：直接读取本机 QCE（QQChatExporter）只读消息接口与 OneBot 的图片 rkey，按群增量收集带生成元数据的 QQ 群图片（ComfyUI / A1111 / NovelAI V4–V5），并归档图片内嵌的工作流、文本消息里的工作流 JSON 与零散提示词候选；支持按发送者 QQ 设置黑名单与特别关心，并可扫描/下载 QQ 群文件。

> 与「群聊采集箱（`qqinbox`）」的区别：`qqinbox` 是**群聊采集器 · AstrBot 插件版**，由同机 AstrBot 适配器推送新事件，只收新消息，待审项保存在内存（重启或重载即清空）；`qqcollect` 是**独立版**，自己通过 QCE 拉取历史时间窗口并维护每群游标，可手动或定时增量收集。两套数据互不相通：独立版**没有「待审」队列**，也不向 `qqinbox` / AstrBot 推送；扫描结果进入本地图库，复核后使用灯箱「快捷入库」或图库「批量入库」写入画风档案库（`intake`）。

## 前提

- 本机运行 [QQChatExporter（QCE）](https://github.com/shuakami/qq-chat-exporter) 本地 HTTP 服务（默认 `http://127.0.0.1:40653`），已登录 Windows QQ NT，并生成可读的 token 文件（默认用户主目录下 `.qq-chat-exporter/security.json`）。
  - 上游为 `shuakami/qq-chat-exporter`。若使用 NapCat，需 NapCat ≥ 4.14.0，并安装 NapCat 插件形式的 QCE（`napcat-plugin-qce`，如 v6.4.3）：将插件包解压到 `<NapCat>\plugins\napcat-plugin-qce\`，在 `<NapCat>\config\plugins.json` 写入 `{"napcat-plugin-qce": true}` 后重启 NapCat。
  - QCE `/api/messages/fetch` 的 `filter.startTime` / `filter.endTime` **必须是毫秒时间戳**。传入秒会让窗口筛选全空，QCE 一路往回倒查约 48 秒后返回 HTTP 500（`result=2004007: reach max retry time limit!`）；采集器内部使用毫秒，手工调试或外部脚本调用时需注意。
- 本机运行 OneBot 11 HTTP 服务（NapCat 等，默认 `http://127.0.0.1:3000`），用于取图片下载所需的 `rkey`；群文件扫描/下载复用该地址的 NapCat 扩展接口（`get_group_root_files`、`get_group_files_by_folder`、`get_group_file_url`）。没有 OneBot 时只能使用 QCE 返回的本地缓存路径取图，群文件功能不可用。
- 启用 Studio 内置的**画风档案库（`intake`）**插件：采集器复用它的 `asset.inspect` 做图片元数据识别与入库前复核；未启用时不会启动采集并会提示原因。
- QCE / OneBot 地址只允许本机回环（`127.0.0.1` / `localhost` / `::1`）。页面与路由仅限本机管理员。

## 使用

1. 打开面板「群聊采集器 · 独立版」（`/plugin/qqcollect/`）。
2. 点「设置」，填写 QCE 地址、OneBot 地址、token 文件路径，添加要采集的 QQ 群（数字群号、显示名、是否敏感群），按需开启：
   - **收集工作流**（默认开）：归档 PNG/JPEG/WebP 元数据里的 ComfyUI `workflow` / `prompt` 图（含 `comment` / `description` 字段及其包装 JSON），以及文本消息中的 ComfyUI 工作流 JSON。
   - **收集零散提示词**（默认关）：对 8–16384 字符的文本消息调用 `intake` 的文本识别，命中提示词/画风才保存候选；也可配置「提示词关键词」（如 `提示词:`、`prompt:`），以关键词冒号开头的内容强制收录。
   - **自动增量**（默认关）：按 5–1440 分钟间隔自动跑一次增量（首次等待一个间隔，不在插件加载时立即连网）。
   - **黑名单 QQ**：逗号分隔的 QQ 号；这些 QQ 发送的图片和文本候选在采集时跳过，且面板图库/收藏/书签/配方/统计/待删中不再展示（已有数据也会按当前黑名单隐藏）。
   - **特别关心 QQ**：逗号分隔的 QQ 号；图库出现「特别关心」页只展示这些 QQ 的图片，卡片与详情带标记，群文件可按上传者单独筛选。同一 QQ 号不能同时在黑名单与特别关心中。
   - **群文件**：切换「群文件」页后可扫描当前选择群（或全部已配置群）的 NapCat 群文件索引，按文件名/目录/上传者/群名搜索、按扩展名与大小筛选、按上传者特别关心筛选，勾选后下载到 `.state/qqcollect/group_files/`。
3. 顶栏选择范围（增量 / 最近 3 天 / 7 天 / 30 天 / 本月全量 / 重查已有元数据），点「开始采集」。首次增量没有游标时从本月 1 日 00:00 开始；后续从上次截止时间重叠 2 分钟继续。
4. 任务在后台运行，面板显示阶段、计数与日志，可随时「取消任务」。中途取消或某群有时间窗口拉取失败时**不推进该群游标**，下一轮会重拉（按 md5 / 内容 sha256 去重）。

## 收集与过滤规则

- 只处理 QCE 返回的普通图片（跳过 `picSubType` 1/7/11 表情包、路径含 `Emoji` 的图、长边 ≤768 的小图）。
- 下载前先用前 128 KiB 做前缀筛查（PNG 看首个 IDAT 前是否有文本块，或是否带 stealth_pnginfo/stealth_pngcomp 最低位签名；其他格式看生成参数关键词），拿不准才完整下载。
- 完整下载优先 QCE 本地缓存路径，否则用 OneBot rkey 从 QQ 图片源取图；单文件上限 8 MiB，仅接受 PNG / JPEG / WebP，按真实内容魔数决定格式。
- 通过 `intake.asset.inspect` 复核，只有带生成数据（ComfyUI / A1111 / NovelAI V4–V5，含 stealth 隐藏元数据）才保留原图；无元数据、损坏或超限的临时文件立即丢弃，不入库、不进待删箱。NovelAI 的 Comment JSON 与 hidden stealth 文本会解析提示词、负向词、模型、步数/CFG/采样器/调度器/种子/尺寸与角色提示词，可像其他来源一样快捷入库或批量入库。
- 保留的原图不改不缩放，存于状态目录 `images/<群号>/<md5>.<ext>`；缩略图为 480px JPEG（`thumbs/<md5>.jpg`）。
- 移入待删只移动到 `trash/<群号>/`，可在「待删」页恢复，不直接删除文件；不清理目录里来路不明的文件。

## 与其他插件联动

- **画风档案库（`intake`）**：`asset.inspect`、`asset.libraries`、`asset.contribute`。灯箱「快捷入库」先预览可编辑字段（正/负提示词、模型、LoRA 栈、采样、尺寸、slug、标签），选择目标库后由服务端把原图编码为 `image_b64` 交给统一资源库；是否保留原图由勾选决定（`keep_original`）。只对 ≤8 MiB 的 PNG/JPEG/WebP 生成图开放；超限/其他格式可查看与复制配方，但不能快捷入库。
- **批量入库**：图库切换到「批量」并勾选图片后，点「批量入库」选择目标库（可共享画风名与标签、是否保留原图），服务端逐张复核元数据并入库，返回每张成功/失败结果与编号（上限 40 张/次，`POST /api/qqcollect/ingest/batch`）。每张图片的提示词、底模、LoRA 栈、采样与尺寸使用各自的元数据；个别图片失败不影响其余图片。
- **群文件**只建立本地索引，按需下载到状态目录 `group_files/`，不会自动入库。完整扫描后才将缺失文件标为「已失效」。目录截断、格式异常或取消时保留旧记录。
- 下载支持链接过期重取和 `file_id` 刷新。仅当来源、强 ETag、断点摘要和范围都能核对时续传，缺少标识会重取。若目录提供 SHA-256，还会核对成品。上传者、时间或摘要变化会重置下载标记。遇到重名文件一律编号另存，如 `名称 (2).ext`。单文件上限 2 GiB，每批最多 20 个，合计上限 8 GiB。可随时「取消任务」。
- 1.2.0 开始，每群按独立批次提交。在接口明确提供连续的 `next_index` 时以 `start_index` 请求下一页，缺页或重复时保留未见记录。启动时核对已保存但未登记的文件，仅对身份和摘要均匹配的结果补登记。请将本地数据库和断点文件保存在私人目录，升级前停写并备份。
- **收藏与标记（`annotations`）**：收藏以采集器本地状态为准，同时单向镜像到 `annotations.update`（来源类型 `qqcollect`，标识为紧凑 JSON `["<群号>","<md5>"]`）；镜像失败不影响本地收藏。可在 `/plugin/annotations/?type=qqcollect` 查看、加颜色/标签/备注/翻译；在标注页取消星标不会回写采集器本地收藏。
- **出图（`run`）**：灯箱「一键跑图」选择已登记工作流后调用 `run.submit`。只填写该工作流默认变体下实际可写的正向/负向字段与种子字段（`keep` 沿用原图种子、`random` 随机、`none` 不覆盖）；不还原原图底模、LoRA 栈、采样参数或其他分支。需要 ComfyUI 运行且启用出图插件。
- **抽取器（`extractor`）**：提示词候选可「保存到抽取器」（`prompt.save`），列出库时调用 `prompt.libraries`；不可用时提示降级。
- **提示词候选快捷入库**：提示词候选可就地走 `asset.contribute` 文本资源入库（不带原图、`keep_original=false`），目标库由用户勾选。

## 明确不做 / 已知限制

- 不接 AstrBot 或 OneBot 实时事件、不回复 QQ 消息；不自动下载 QQ 群文件（需在「群文件」页手动勾选下载）或聊天记录附件；工作流只从图片内嵌元数据、文本消息 JSON、手动粘贴导入三种来源收集。
- 独立版没有「待审」队列，也不与 `qqinbox` 的待审列表或 AstrBot 数据互通；需要人工复核后再入库，或使用批量入库。
- 不会自动把收集到的工作流 JSON 转换成 Studio 可调工作流（需在工作流工具台/ComfyUI 另行导入）；不会自动重放原图工作流。
- 元数据识别覆盖 ComfyUI、A1111 与 NovelAI V4/V5（经 `intake` 的 Python 解析器，含 PNG Comment/iTXt 与 stealth_pnginfo/stealth_pngcomp 隐藏位）；来源分享版脚本里的 SwarmUI 等其它格式未移植，这类图会因 `matched=false` 计入 `no_metadata` 跳过。
- 群文件扫描依赖 NapCat 的 OneBot 扩展接口，不是 OneBot 11 标准能力；每群扫描上限为 2000 个目录 / 20000 个文件、下载保存到状态目录，不修改群文件、不跟随 HTTP 重定向；重新扫描后未再出现的文件标记为已失效（`gone`），下载时会返回索引错误或按链接重试失败。
- 不迁移旧分享版的 `data.json / marks.json / images/` 数据；状态从空库开始。
- 仓库不内置真实 QCE/OneBot 或 QQ 账号；离线测试使用模拟服务，真实群采集需要按本机服务配置实测。**真实 QCE/OneBot 联调需要加入目标群且可读消息历史的登录账号**，详见下节。
- 状态目录含群号、群名、图片与提示词，分享或打包前请勿带上 `.state/qqcollect/`。

## 排查与硬条件

- **登录账号必须在目标群**：账号不在群里时，QCE 消息查询返回 HTTP 500（`result=-2`，原生消息查询失败），OneBot 的群接口（如 `get_group_member_list`）也返回空；面板任务会直接失败并在日志/状态里显示带 `result=-2` 的错误与提示，不再只显示「HTTP 500」。采集前先用该账号确认能在目标群拉取消息。
- **同一个 QQ 号不能在桌面 QQ 与 NapCat 同时在线**：同时登录会把桌面 QQ 踢下线。
- **NapCat / OneBot 换号**：在 NapCat 的 `config/webui.json` 修改 `autoLoginAccount`，并在对应账号的 `config/onebot11_<qq>.json` 配置 3000 端口 HTTP；只用 QCE 的本地缓存取图时可暂时不配 OneBot，但缺 `rkey` 且无本地缓存时图片会下载失败。
- **QCE 时间参数单位**：`startTime` / `endTime` 用毫秒；看到 `result=2004007` 先检查窗口宽度与时间戳单位。
- **OneBot 失败原因**：rkey 获取失败会在采集日志里记录 `OneBot ... 失败（retcode=...）`，便于区分未登录、账号不在群或接口不可用。
- **采集后看不到新图**：任务从运行变为结束后，面板会自动重新加载当前图库/列表；若仍为空可点「刷新」或检查群筛选与状态栏计数。

## 数据与安全

- 状态目录默认 `.state/qqcollect/`：`config.json`（只存 token 文件路径，不存 token 内容，含黑名单与特别关心 QQ）、`gallery.sqlite3`（含群文件索引）、`images/`、`thumbs/`、`trash/`、`group_files/`（下载的群文件）。
- QCE / OneBot / QQ 图片请求全部使用直连 opener：不读取系统代理、不跟随 HTTP 重定向；QQ 下载固定 `multimedia.nt.qq.com.cn`，`originImageUrl` 必须是以 `/` 开头的相对路径且拒绝 `//`、`..`、反斜杠、控制字符和 scheme。
- 从 QCE 获取的 `md5HexStr` 必须匹配 32 位小写十六进制才进入数据库与路径；扩展名按真实图片格式决定。
- 所有路由位于 `/api/qqcollect/*`，要求本机管理员会话与回环来源，处理器带 `local_browser_only`；页面遵循框架 CSP，无内联脚本、无 `innerHTML`。
- 数据库使用框架的 SQLite 工具（WAL、busy_timeout、显式事务）；任务单线程编排、下载/前缀筛查使用有界线程池；插件退役只置停止事件，不阻塞框架。
