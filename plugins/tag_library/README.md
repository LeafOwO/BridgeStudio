# 画师与图鉴

`tag_library` 是 Bridge Studio 的独立插件：在本地浏览/检索标签库、按五类策略取数、查看校对状态，并把选中的标签发送到抽取器或通过 iframe picker 加入抽取器编辑框。插件不随包分发任何外部词库数据；所有标签与译文都来自用户自行导入的本地文件或本地数据库。

## 功能

- 三栏浏览：词库索引（8 个分组：作品与角色 + 外观/服装配饰/姿势动态/环境场景/构图风格/道具物品/R18）、核心分类、主区卡片网格与选中浮层。
- 五类取数：总榜缓存、画师名单、版权角色（`character_copyrights` 与搜索别名/`_3rd`/括号消歧）、作品/长尾/总览卡精确取数、通用名称搜索（FTS5 + trigram，短词回退 LIKE；prefix/token/suffix）。
- 卡片：分类徽标、已校对徽标、画师画风徽标、显示名（有效译文优先，乱码回退 `name.replace(/_/g, ' ')`）、post_count、双击复制、Ctrl/Cmd+多选；池内过滤与子分类快筛。
- 校对状态：按标签批量读取最新裁决（`/review-states`），`decision-intact` 才显示已校对；点击查看 `/decision` 详情（9 种状态、空字段显示未记录/未填写）。
- 动态分类与长尾：无预置子分类的大类按热度取前 80；作品卡整卡返回；长尾卡按归一化拼写聚合。
- 排名缓存：游戏/番剧总榜按 UTC 日期缓存与尝试刷新；`/ranking/refresh` 仅管理员可调用。

## 数据导入

所有导入均写入 `TAG_LIBRARY_HOME`（默认框架 `.state/tag_library/`）下的 `tags.sqlite`，源文件只读、不修改：

| 格式 | 说明 |
|---|---|
| `qianhui-tags-sqlite` | 千绘 `tags.sqlite` / 兼容库：读取 `tags`、`tag_translations` 全列（含 `classification_revision`、`classification_decision_id`、`artist_style`、`card_group`、`character_work`）、裁决表与 6 张静态表。 |
| `danbooru-dictionary` | 读取 `danbooru_tags` 与 `danbooru_tag_localizations`（按 `zh-CN`/`zh`/`zh-TW`、`manual`、`kind`、`confidence` 取首条译文）。 |
| JSON | 千绘数组/单对象、字段别名 JSON，或插件快照 `{schema_version:1, tags, translations, decisions?, static?}`。 |
| CSV / TSV / TXT | 带表头 CSV/TSV、无表头纯数字首列 CSV（默认 `ID,Name,PostCount,Category,Translated,TranslatedCategory`）、每行一个标签的 TXT。 |

- 合并（默认）：标签按 id upsert；译文 `ON CONFLICT(tag_name) DO NOTHING` 保留已有全列；裁决 `INSERT OR IGNORE`；源静态表按主键 upsert 并清理已知废弃项（`character_copyrights` 4 个旧键与 ZWJ 异常分类项），不改种子版本。
- 替换：需要 `confirm_replace: true`；先备份到 `backups/tags-<UTC>-<rand>.sqlite`，单事务清空并导入；同时保留/补齐静态种子并重建 FTS。
- 占位译文判定：`source != 'identity' && normalize(name) == normalize(translated)` 丢弃；`identity` 保留；空译文丢弃；分类缺失归一化为 `general`。
- 后台任务：导入应用与重建索引走单活动任务（阶段 `backup`/`reading`/`writing`/`indexing`/`done`）；可用 `/jobs?id=` 轮询、`/jobs/cancel` 取消；任务结果不包含源绝对路径。仅管理员可读写；`/import-path` 与 `/reindex` 仅本机管理员浏览器会话可用，路径限制为家目录、`.state/tag_library/imports` 与配置 `tag_library_import_roots`。

## Anima 外部词库（本地导入，不随包）

本插件保留对 `anima-wardrobe-v4/pools@N`（以及旧副本 `anima-moss/pools@1` 等）格式的兼容：用户可把本地合法副本通过「数据导入 → Anima 词库」或 CLI 导入到自己的 `tags.sqlite`，之后获得完整的浏览/筛选/多选/复制/发送到抽取器/picker 回填/canon 预设展开体验。**真实词库数据与上游源码不随本插件或框架仓库/发行包分发**；插件只提供上游链接与导入引导。

- 作者：灵冻不冻（lingdongbudong）
- 上游仓库：https://github.com/lingdongbudong/Comfyui-Anima-Wardrobe-V6
- 许可证：PolyForm Strict License 1.0.0
- NOTICE：https://github.com/lingdongbudong/Comfyui-Anima-Wardrobe-V6/blob/main/NOTICE.md

上游 V6 自 2026-11-24 起采用 PolyForm Strict 1.0.0：禁止商业使用、二次包装/再分发、移除或篡改署名来源链接；允许个人非商业使用与修改自用。词库含 18+ 内容。商业、衍生或转载请联系原作者取得许可；本插件与上游无隶属或背书关系。旧本地副本许可可能不同（仓库声明此前版本为 GPL-3.0，而本地 V4 副本自带 MIT LICENSE、本地 MOSS 副本根目录无 LICENSE），请按各自副本的 LICENSE/README 核对，本插件不默认任何旧副本许可。

导入方式：从上游项目 `presets/anima_v4_pools.json` 下载，或选择本地节点副本中的同格式 JSON（≤4MB），通过「数据导入 → Anima 词库（外部词库，本地导入）」预演后确认导入（覆盖前有前端二段提示），或执行 CLI `comfyctl tag_library import <path>`（自动识别 Anima JSON，无需 `--confirm-replace`）。导入后替换当前 Anima 单行数据包，不影响标签/译文/裁决/排名缓存；API 不返回 `source_path`，`source_file` 仅保留 basename，`source_sha256` 为插件对导入 JSON 字节计算的 SHA-256，`source_meta_sha256` 仅在上游值匹配十六进制时保留。

**canon 预设展开说明**：`preset` 字段的 `value` 由本插件独立 clean-room 实现，按导入 JSON 中 `canon[preset]` 对象的原始键序遍历，跳过 `n_canon` 与空值，按逗号拆分、去首尾空白、小写、按首次出现去重保序并以 `, ` 连接。该顺序是插件自己的展示/复制格式，可能与上游节点生成文本的顺序不同、不保证逐字一致；需要上游节点原始输出请使用上游节点。空 `value` 选项（占位）保留展示卡片但不可选/复制/发送；缺失 canon 预设时回退 raw 并标记 `preset_missing` 与导入警告。

## 与抽取器联动

- 图鉴 → 抽取器：选中浮层「发送到抽取器」打开选择库对话框，POST `/send-to-extractor` 调用抽取器能力 `prompt.save`，显示「已保存条目 <id>」或「已存在，定位到 <id>」；选区保留。
- 抽取器 → 图鉴：抽取器工具栏「从图鉴加入」仅在插件模式且有写权限、检测到本插件面板时显示；打开同源 iframe `/plugin/tag_library/?picker=extractor&ticket=...`（不使用 `srcdoc`），图鉴点击「加入抽取器」后经 `window.parent.postMessage` 回填 `#composeText`（已有内容前置 `, `），成功提示「已加入 N 个标签到编辑框」。消息校验 origin、source iframe、ticket、活动状态与 dialog 打开；非法消息丢弃；共享归一化规则：逐项 trim、去空、精确去重保序、1..200 项、每项 ≤256 字符、拼接 ≤200000 字符（按 Unicode code point 计数）。

## 路由、能力与 CLI

- Web 路由前缀 `/api/tag_library/v1/`：GET `status`、`structure`、`subcategories`、`tags`、`review-states`、`decision`、`anima`、`extractor/libraries`、`jobs`（仅管理员）；POST `ranking/refresh`、`send-to-extractor`、`import`、`import-path`（本机管理员）、`reindex`（本机管理员）、`jobs/cancel`（均管理员且可写）。所有 JSON 响应使用统一 `{ok, data, error}` 信封，错误含 `code`/`message`/`hint`，按 `bad_param/unsupported_db/bad_file/confirmation_required=400`、`forbidden/read_only/path_denied=403`、`not_found=404`、`busy=409`、`limit_exceeded=413`、`extractor_unavailable=503`、`extractor_failed=502`、`write_failed/internal_error=500` 映射。
- 能力总线：注册 `tag_library.search`、`tag_library.stats`、`tag_library.structure`（均为只读 `source`）；**不注册 `import_text`**，不加入 Agent 网关 POLICY/CHILDREN，`bin/agent.cmd` 不能调用本插件能力（返回 `capability_not_exposed`）。
- CLI：`comfyctl tag_library status`、`search <query> [--category] [--card] [--limit] [--offset] [--match-mode]`、`import <path> [--format auto] [--mode merge|replace] [--confirm-replace] [--apply]`；默认 dry-run，自动识别 Anima JSON（同步执行），标签替换需 `--confirm-replace`；输出 JSON 或 `--human`。

## 安全与边界

- 仅本机可信环境使用；`/import-path` 与 `/reindex` 需要本机管理员浏览器会话并校验 `local_browser_only`。路径导入拒绝 NUL、相对路径、越界目录、非常规文件、源为数据库自身/锁文件；`.db` 只读打开并有 2GB 上限，文本 8MB，Anima 4MB。
- 读取请求不加全局锁（WAL 快照）；写路径使用统一 `write_guard`（进程内非重入锁 + 跨进程 `import.lock`）与 `_job_lock` 的 `active_job_id`/`sync_writer` 状态机：同一时刻只允许一个标签导入/重建任务或同步写入（Anima 导入、排名刷新），冲突返回 409 `busy`。标签替换前自动备份；失败/取消回滚并保留旧库；任务元数据保留 20 个/10 分钟，不含绝对路径。
- 页面使用严格 CSP，所有 DOM 通过 `textContent`/DOM API 渲染，不使用 `innerHTML`、内联脚本、`window.open` 或访问 `parent.document`/`parent.state`。
- 仓库与发行包内仅含千绘的分类结构（taxonomy）与静态种子（seed）数据，不含任何 Anima 真实词库数据或上游源码；测试全部使用自造合成 fixture。
