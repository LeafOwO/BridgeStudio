# 版本变更

## 未发布（main 后续修补）

- 创作中心 AI 提示词辅助内置 prompt-craft v11.0（MIT）：随包提供 `SKILL.md` 与参考卡，AI 对话、改稿、润色、翻译、先提问、反推、区域和分镜默认加载，可按需请求参考卡，支持「提示词技能」开关；AI 排障不加载。3D 视锥经参考卡 `bridge-previz.md` 联动本框架构图预演（27 投影 ID 一致）；previz 无头导出的布局 JSON 增加 `verification`（PNG 摘要/骨架摘要/条目签名），字段对齐技能视锥证明。源码白名单与第三方许可同步。
- 环境与节点维护：从 API/UI 工作流定位未注册节点，匹配本地来源并在重启后复检；安装后核实实际包版本，配方与快照的依赖按批次同步。节点更新前快照失败时停止更新，拒绝用不完整清单移动节点，恢复结果标明安全快照、缺失项和分项重试入口。

- 吸收 Kano 审计清单 K-01..K-23（详见 `docs/kano-absorption.md`）：多 ComfyUI 实例与共享模型目录、环境体检/依赖/加速组件/快照回滚/配方、自定义节点管理与 Git 镜像加速、统一模型库与下载队列、宿主任务中心与顶栏多卡监控、插件声明式设置/权限门面/日志诊断台/事件与服务/本地插件包安装回滚/UI 槽位与拖入规则、更新说明与手动指引、工作流整理元数据与依赖清单、图库参数差异与批量文件操作、命令面板（Ctrl+K）、本机管理员文件编辑与系统终端、ComfyUI 原生界面入口。新增 `env_manager`、`node_manager`、`model_hub`、`console`、`webui` 五个插件，插件总数 35。保留既有 30 个内置插件向后兼容；本机 ComfyUI 可从桌面顶栏在单独的 WebView2 配置文件中打开，支持返回工作台保留画布、就绪重试与日志批次切换；网页和远程实例保留浏览器入口。
- ComfyUI Image Meta Inspector 升级至 3.7：支持粘贴/拖入图片接管与复制原图并存、MOSS/Flux3/Ideogram4 等自定义提示词节点的离线还原、结构化布局 JSON 保留、`widgets_values_named` 工作流与更多 LoRA 加载器及栈字段解析。未知 JSON 与深层 JSON 提示词保持原样且不再触发递归错误，caption 行表拆分改为线性扫描，ZML 单 LoRA 不再重复记录；粘贴/拖入仅接受常见位图类型并拒绝 SVG；伴随组件 README 的许可说明更正为仓库 CC BY-NC 4.0。
- 新导入工作流支持多采样器分组和高级采样器的 noise_seed。图库双图对比增加跟随鼠标、锁定分割位置、单图切换与并排独立缩放。
- LoRA 中心在安装前重新校验暂存文件内容，避免同大小且时间戳未变化的改写被漏检。安装时会额外读取一次文件。
- 创作中心 AI 新增本地标签和角色检索、按模型设置思考强度、交互式问卷与选段改稿。结构化建议可查看原文并重试格式化，选段建议沿用待审流程。
- 出图参数新增按 LoRA 联动的触发词、逐词选择与追加预览。可按工作流记住本机草稿，并在模型组件窗口临时调整主模型、CLIP 和 VAE。
- 创作中心「区域」可按页开启空间描述，实时预览并随 MOSS 布局导出。反推页改用保留透明度的打标输入，复用 WD14 会话，支持 NCHW、分数转换、设备选择与透明图背景词过滤。
- 保留本机 12-25 元数据兼容口径：intake / 图库 / Image Meta Inspector 三端统一支持 ZML 中文模型输入端「模型」与单卡键 `lora_名称`/`模型_强度`，并补齐图库与 intake 对 `promptComposerTextMultiple` 的 `text_N`（含 `active=false` 过滤）拼接。UI3.3-RC 发布标签与双包仍对应原候选提交。

## 0.21.8 B+ UI3.3 发布候选版（2026-12-25）

- 出图参数集中展示正文、质量前缀及多段提示词。导入器识别多个采样器、字符串拼接、SDXL 的双输入和置零分支，保留共享连线。
- 画师与图鉴可按需合并 Hugging Face 上的 Anima 社区标签，增加全库分类搜索、翻页、画师前缀和校验过的离线导入。原有词库与衣橱预设仍可使用。
- 同名工作流覆盖必须有唯一目标，避免误改其他登记。出图参数和工作流工具台统一识别正文与附加段落。
- 修复提示词预设覆盖默认反向词、临时 LoRA 阻止应用预设、还原生成参数丢失附加段落的问题。修复 Windows 中途取消词库合并时报错并残留临时文件的问题。
- 创作台支持拖入画布和 API 工作流、按内容复用重复导入、快捷跳转和本次出图的多组 LoRA。共享编码器的模型分支不再互相覆盖 CLIP 权重。
- 图库增加分级目录、快捷键、全屏、双图对比、元数据筛选和去元数据分享副本。修复 JSON 布局解析和部分 LoRA 加载器兼容问题。
- 侧栏增加真实展开和收起过渡，动效可选跟随系统、始终开启或关闭。插件主题就绪后才显示内容，避免切页闪黑。
- 桌面端支持关闭到托盘和 CPU 软件渲染。状态页区分 CPU 内存与 GPU 显存，提供日志查看和经确认的 AI 排障入口。
- 文件摘要采用分块读取，兼容项目声明的 Python 3.10 接口。本候选版保留宿主版本号，未创建新标签。

## 0.21.8 B+ 本地开发版

- 新增创作中心，整合系列文稿、AI 修订、角色、反推、区域与分镜，提供待审建议网关。
- 侧栏按用途分组。构图预演保留独立插件和深链接，默认在创作中心内按页编辑，可提取镜头和转区域。
- 增加同列表素材检索、工作流与 LoRA 草稿选择。工程与提交记录独立保存，模型、密钥和长期偏好由本机管理。
- 首页与离线手册同步。本开发版保留宿主版本号，未发布新标签。

## 0.21.8（实验版）

- **队列任务记忆与未完成一键重跑（`queue` 1.4.0，最低宿主 0.21.8）**：默认开启（`config.json` 的 `queue_memory_enabled: false` 可关闭）。框架提交（含重抽）成功后同步记录完整 API prompt，ComfyUI 前端提交由后台轮询 `/queue` 补录；缓存位于框架目录 `queue_cache/tasks.json`，最多 100 条，超出顶掉最早记录，框架启动时清空。依据 ComfyUI 历史记录标记 `done` / `error` / `cancelled`，队列消失且无历史记录的任务标记 `lost`；任务中心新增任务记忆卡片、参数详情与单条/全部「重跑未完成」，重跑按原参数重新提交并跳过仍活跃或已终结任务；取消/清空等待队列同步标记 `cancelled`。新增 `py/agentbridge/services/queue_memory.py` 与 `tests/test_queue_memory.py`，Web 路由 `/api/queue/memory`、`/api/queue/memory/detail`、`/api/queue/memory/rerun`（均限管理员）。
- **合入 0.21.7 静态审计修复**：合并 `fix/audit-20261221` / PR #1 的 High 15 项、Medium 45 项与可落地 Low/Info 修复（认证与本机边界、远程图片、工作流路径、群文件 SSRF、intake 权限/解压预算、toolflow 子图上限、LoRA 预览、previz CDP/SVG、提权脚本、桌面卸载与窗口逻辑等）。
- 文档、离线手册与 `tools/source_release.py` 白名单同步（498 个源码文件，29 个插件）。离线标准回归基线为 Python 780 项、JavaScript 204 项、脚本语法 52 项，0 跳过；未执行真实 ComfyUI 全链路、真实浏览器人工验收与 Windows 桌面实机回归。

## 0.21.7（实验版）

- 群聊采集器独立版 1.2.0 将群文件任务拆为独立模块。目录扫描使用每群独立批次和一次数据库事务，处理显式分页起点，旧任务与不完整扫描不会批量误标失效。界面显示扫描页数、完整目录数。
- 下载核对强 ETag、范围、大小与可用的 SHA-256。按引用隔离断点，重名文件另存，保存与索引写回之间中断时核对成品并补登记。上游错误不回显响应正文。
- 首次打开群文件库时自动添加摘要字段、扫描批次和待登记表。建议先备份并在新目录验证，回退时还原同一停写时点的备份。
- 修正更新检查的预发布顺序及非文本标签处理。源码包可单独核验，增强隐私检查并在 CI 中加入解包重建比对。
- 离线标准回归基线为 Python 768 项、JavaScript 203 项、脚本语法 52 项。未接入真实 ComfyUI 或群聊账号。

## 0.21.6（实验版）

- **群聊采集器 · 独立版（`qqcollect` 1.1.0，试验版）**：
  - 按真实用户反馈修复：新增「批量入库」（`POST /api/qqcollect/ingest/batch`，1–40 张/次，逐张复核、共享目标库/slug/标签、个别失败不拦截其余；完成自动刷新图库）；采集任务从运行变为完成后自动重载当前图库/列表；README 更正 QCE 上游链接为 `shuakami/qq-chat-exporter` 并补充 NapCat 插件安装说明、`startTime/endTime` 毫秒单位、登录账号须在群、桌面 QQ/NapCat 互斥与换号配置。
  - QCE / OneBot 报错诊断：读取 HTTP 错误响应并展示 `result`/短消息（脱敏）；`result=-2` 直接失败并提示确认登录账号在目标群，`result=2004007` 提示窗口/毫秒问题；OneBot 取 rkey 失败在日志显示 retcode 原因。
  - 新增配置 `blacklist`（黑名单 QQ）与 `starred`（特别关心 QQ）；采集时跳过黑名单发送者的图片与文本候选，查询层隐藏已有黑名单数据（图库/收藏/书签/配方/统计/待删/候选）；图库新增「特别关心」页，卡片与详情显示发送者 QQ 与特别关心标记；兼容旧数据库自动补 `sender_qq` 列。
  - 新增「群文件」页（迁移自本机 qq-group-files）：通过 NapCat 扩展接口递归扫描群文件（深度 5、`file_count=1000`，每群上限 2000 目录/20000 文件）、搜索/筛选（群/上传者/扩展名/大小/时间）/排序/分页；后台下载所选（≤20 个/次，单文件 2 GiB、单批 8 GiB 上限，`.part` 断点续传、下载链接过期重取、`file_id` 失效重列目录、同名另存，保存到状态目录 `group_files/`，支持取消任务）；重新扫描未再出现的文件标记为已失效；群文件同样受黑名单隐藏与按上传者特别关心筛选。
  - 元数据/收集支持 NovelAI V4/V5：PNG `Comment` JSON、iTXt/压缩块与 `stealth_pnginfo` / `stealth_pngcomp` 最低位隐藏元数据；前缀筛查识别 stealth 签名，并对 IDAT 之后的文本块做尾部探测补偿；解析提示词、负向词、角色提示词、模型、步数/CFG/采样器/调度器/种子、尺寸与 LoRA 权重，可快捷入库、批量入库与一键跑图。黑名单同时作用于直接接口（详情/媒体/入库/候选/跑图/删除/恢复）与标注深链。
- **群聊采集器 · AstrBot 插件版（`qqinbox` 1.1.0）**：AstrBot 适配器 1.1.0 在签名事件附带数字 `sender`（发送者 QQ），接收端校验格式；支持黑名单 QQ（接收时拒绝并隐藏已有待审行）与特别关心 QQ（★ 标记、只看特别关心筛选），过滤设置持久化 `.state/qqinbox/filters.json`；同样支持 NovelAI V4/V5 元数据复核入库。
- **画风档案库（`intake` 1.9.0）**：元数据解析新增 NovelAI V4/V5（`Comment`/iTXt/`stealth_pnginfo`/`stealth_pngcomp`，含角色提示词与 LoRA 权重）；PNG 安全检查白名单保留 NAI 文本块；来源标签显示 NovelAI；扫描入库/生成配方等路径无需额外改动即可使用。
- 测试与文档：新增/更新批量入库、采集完成自动刷新逻辑、黑名单/特别关心、QCE 错误诊断、群文件扫描/下载/file_id 刷新、NovelAI tEXt/iTXt/stealth/角色提示词/LoRA、AstrBot sender 与过滤持久化回归；完整离线回归 731 Python / 203 JS / 52 语法，0 跳过；README/FOR_AI/docs/插件说明与离线手册同步。

## 0.21.5（实验版）

- **新增「群聊采集器 · 独立版」插件（`qqcollect` 1.0.0，试验版）**：不依赖 AstrBot，直接读取本机 QCE 只读消息接口与 OneBot 图片 rkey；按群维护增量游标（首次从本月 1 日起，之后重叠 2 分钟续收），支持手动（增量/最近 N 天/本月全量/重查）与定时轮询；跳过表情包与长边 ≤768 小图，128 KiB 前缀筛查后下载，经 `intake.asset.inspect` 复核只保留带 ComfyUI / A1111 生成元数据的原图；任务窗口拉取失败或取消时不推进游标。新增面板 `/plugin/qqcollect/`：图库搜索/筛选/排序/分页/灯箱/配方面板与复制/相似配方/收藏书签/批量/待删恢复/NSFW 遮罩；收集并查看/复制/下载图片内嵌工作流与文本消息工作流 JSON、零散提示词候选（`collect_prompts` 默认关，可通过 `intake` 文本识别或关键词触发）；与 `intake`（快捷入库，含 LoRA 栈/采样/尺寸透传与原图保留选项）、`annotations`（新增来源类型 `qqcollect`，收藏单向镜像）、`run`（一键跑图仅映射默认变体活跃字段与种子）和 `extractor`（保存提示词候选）可选联动。QCE / OneBot 与 QQ 图片请求使用直连、禁代理、禁重定向的客户端；状态数据在 `.state/qqcollect/`，token 只存文件路径。只收录 ComfyUI / A1111，不移植 SwarmUI / NovelAI 解析；不接实时事件、不下载群文件、不迁移旧分享版数据；未在本机实跑真实 QCE/OneBot（离线模拟测试）。插件总数 29（13 核心 + 16 扩展），README/FOR_AI/docs/注释与离线手册同步。
- **群聊采集箱（`qqinbox`）定位为「群聊采集器 · AstrBot 插件版」**：数据流不变；文档与面板名称区分 AstrBot 插件版和独立版。
- 新增两个内置工作流（`workflows/_builtin/`，均不含任何个人 LoRA 配置、权重或触发词）：`mimi_moss_k2`（MIMI · MOSS+K2 日用整理版）提供三张模式图（双采 MOSS→K2、MOSS 单采、K2 单采），可调字段覆盖主提示词/质量前缀、ResolutionSelector 画幅、MOSS/K2 模型与采样、SLG、保存开关与前缀、显存清理，依赖公开节点 ComfyUI-KJNodes（https://github.com/kijai/ComfyUI-KJNodes ）与 ComfyUI-Easy-Use（https://github.com/yolain/ComfyUI-Easy-Use ）并在 `description`/`custom_nodes` 留下下载地址；`mimi_moss_k2_native`（MIMI · MOSS+K2 全原生节点版）只使用 ComfyUI 核心节点（`StringConcatenate` 拼接质量前缀、移除保存开关门与显存清理），无自定义节点依赖。负向条件被 `ConditioningZeroOut` 置零、便签、内部编号、前端分组节点与个人 LoRA/B 配方页不进入内置图。
- 新增随框架发布的节点兼容目录 `py/agentbridge/node_catalog.py`：登记 rgthree（Fast Groups Bypasser/Muter、Any Switch、Power Lora Loader、Image Comparer）、Easy-Use（anythingIndexSwitch、blocker、cleanGpuUsed）、ImpactInt、LoraManager、JoinStringMulti、ResolutionSelector、VRAMCleanup 等节点的来源、前端/内部属性、动态输入与穿透关系；转换、分析、校验与字段推断共用。
- UI→API 转换：跳过前端分组节点（含 `Fast Groups Muter (rgthree)`）、从输出节点反向剪枝不可达孤立节点、不再为 bypass/mute 断开的可选输入刷警告；`tools/ui2api.py` 同步复用。
- 分析器：穿透条件置零/显存清理/条件合并节点；标记 `zeroed` 负向词并隐藏；支持 `ResolutionSelector` 尺寸字段、多采样阶段（`moss_`/`k2_` 前缀）、UNet/CLIP/VAE 加载器、保存前缀、门开关与活跃 LoRA 多栈字段；返回 `hidden` 不可调项清单。setup 自动字段同步处理置零负向词与 ResolutionSelector。
- 预检：按节点兼容目录接受动态输入（`any_N`、`string_N`、valueN、LoraManager 可选输入等），不再报未知输入警告。
- 注册表与字段协议：支持 `api_variants` + `variant_field` 多模式图选择；字段新增 `choices`、`section`、`hidden`、`advanced`、`variants`、`targets`、`virtual`；`describe` 返回变体、按变体解析目标与默认值；提交、预检、批量和工具台运行均按所选变体加载图并跳过非当前变体默认值。
- 创作台工作流页面：参数按分组显示；`choices` 渲染带标签下拉；`advanced` 收进「高级参数」折叠；模式切换时动态显隐字段与非当前模式 LoRA 堆栈；多 LoRA 堆栈支持下拉选择分组编辑与逐栈草稿；隐藏字段不提交。
- 工作流工具台：分析结果新增「可调字段」表与隐藏不可调项统计，提示词表隐藏 `zeroed` 条目，填充 fields 使用同一份可调字段清单。
- `toolflow` 插件升至 0.7.0，最低宿主版本提升到 0.21.5（依赖节点兼容目录）；版本号同步 0.21.5，发行白名单加入 `node_catalog.py`、八份 MIMI 内置文件与 `qqcollect` 插件文件/测试。以上 0.21.4 内容与本节新增的 `qqcollect` 一并作为 0.21.5（实验版）发布。

## 0.21.3

- Windows 后台只显示托盘图标，启动、重试和资源管理器重启时均不弹气泡或悬浮提示。
- 同一代图库文件的并发回收和恢复按顺序执行，减少 Windows 下的占用冲突。

- 修复首次打开图库相关数据库时的并发锁冲突，支持相对路径只读连接。
- 配置更新改用进程间文件锁，隔离不同配置文件的默认列表，锁不可用时保留原文件。
- 改善 Windows 本地长路径下原图、预览、旧格式库和备份读写。升级回退不完整时列出未恢复文件。
- 首次设置可直接离线进入。队列读取失败时禁用清空按钮，设置区区分未配置和不存在的 LoRA 目录。
- 拆分访问校验、插件目录、媒体发现、工作流字段、画风渲染和预演投影计算。保持原有接口和数据格式。
- 新增离线回归工作流。发行文件列表已变化，请解压到新目录并按维护指南迁移数据。

## 0.21.2

- 图库详情弹层新增可自定义快捷键：默认小键盘 ←/→ 为上一张/下一张、小键盘 ↑/↓ 为放大/缩小、Delete 移入回收站（弹层内二次确认，回车确认、Esc 取消）；收藏 / 取消收藏、适应窗口、关闭查看器等动作默认不绑定，可在设置页录制或清除，也可一键恢复默认；绑定保存在当前浏览器（`localStorage`），支持组合键并检测冲突；鼠标/滚轮操作保持原样。旧版默认的 `ArrowLeft/ArrowRight/+/-/0` 不再保留为默认，无小键盘设备可在设置页把翻页/缩放录到方向键或 +/-/0；浏览器保留键（Tab/Enter/Space/Ctrl+W/Ctrl+R/Alt+方向键等）拒绝录制。
- 设置入口从底部导航移到界面右上角固定齿轮按钮，样式跟随现有顶栏控件，顶栏按钮带激活态；`panel.js` 支持无导航按钮的 settings 页切换、深链与面板返回；移动端导航列同步调整。
- 公开包内置三张基础文生图工作流（`workflows/_builtin/`）：`moss`（MOSS-Image）、`anima`（Anima）与 `krea2`（Krea-2 Turbo），均为 ComfyUI 核心节点最小链路、设置对齐 ComfyUI 官方模板/蓝图（模型名、步数、CFG、采样器、调度器、分辨率与默认反向词），带可调字段与默认值，并在设置页/首次向导作为「内置」工作流列出；`.gitignore` 与发行白名单同步。
- 工作流默认扫描地址新增框架基础工作流目录（`workflows/_builtin/`，作为「框架基础工作流」列出）与未配置 `comfy_dir` 时的默认/检测到的 ComfyUI 位置；扫描改用有界递归遍历，支持嵌套子文件夹并跳过符号链接/重解析点，受目录数、深度、文件数、字节数与时间预算约束，结果 45s 缓存；设置向导与工作流工具台区分框架内置条目（不重复导入、不提供错误的路径导入按钮）；新增 `docs/workflow-adaptation.md` 给 AI 的工作流适配与优化教程（重点：第三方节点兼容性）。
- Windows 后台运行新增系统托盘入口：`Bridge Studio.exe --start` 启动纯后台时自动添加托盘图标，`启动面板.cmd` / `bin\comfyctl-web.cmd` 默认带 `--tray`，`py/main.py web --tray` 可按需启用；单击/双击打开面板（默认浏览器），右键菜单可打开程序目录或退出后台服务；使用标准库 ctypes 调用 `Shell_NotifyIconW`，支持 Explorer 重启重建图标，失败不影响 Web 服务。
- 回归：新增 `tests/shelf-keys.test.cjs`、`tests/test_builtin_workflows.py`、`tests/test_tray.py` 并更新 `tests/media-shelf.test.cjs`、`tests/test_host.py`、`tests/test_setup_flow.py`、`tests/setup-wizard.test.cjs`；完整离线回归 Python 659 / JS 193 / 语法 49，0 跳过。
- 独立审计修复：补齐 `tools/launch.py` 缺失的 `os` 导入并为托盘启动脚本/`--tray` 传参加测试；删除确认框按 Enter 遵循焦点（焦点在取消按钮时取消）并加背景 `inert`/Tab 焦点陷阱；快捷键录制在失焦、隐藏、前进后退时自动取消，拒绝浏览器保留键并恢复录制按钮焦点；教程中的预检示例改为 Windows 通用的 `--params-file` 并补充字段名与 ComfyUI 版本说明；设置向导初始扫描一次性扫描全部检测到的 ComfyUI 并使检测单飞、缓存失效纳入嵌套目录/文件摘要、跳过链接/junction 根、深度截断标 `truncated`、框架 spec 仅按 registry 实际加载情况标已注册并限制 `api_file` 在框架目录内；标注事件同步更新详情收藏星标；设置向导按工作流 id 匹配默认框架项并区分“框架内置跳过”文案；托盘首次图标失败后保留消息循环并在 Explorer 就绪/定时重试，启动气泡只弹一次。

## 0.21.1

- 设置页新增「插件管理」：展示已加载/已关闭/加载失败插件、简短简介、版本与分组（manifest 可选 `description` / `homepage` / `group` / `author`）；支持本机管理员查看详情、关闭/启用/重试、卸载归档（可恢复）与跳转插件库；关闭后插件不加载、不注册能力/路由/面板/钩子/worker，不影响其他插件。
- 后端：新增 `GET /api/plugins` 的 `catalog` 与三条管理 POST（本机管理员 + 严格请求体 + 64 KiB 上限）；定向单插件加载/退役；插件目录与 manifest 有界校验、卸载阶段化安全移动与回滚；配置写入改为 `config.update` 原子修改；`worker.py` 关闭并发/失败重试加固；13 个核心插件 manifest 标记 `group: core`。
- 前端：新增 `web/static/plugin-manage.js`、设置页卡片与详情 dialog；`panel.js` 导出 `refresh()` / `ready()` 并稳健处理失败/空列表/旧入口；面板入口统一提示未加载；`settings.js` 按 manifest 分组。
- 回归：新增 `tests/test_plugin_management.py`、`tests/plugin-manage-ui.test.cjs` 并登记发行白名单；文档新增 `docs/plugin-management.md`。
- 修复实机 UI 回归 QA-001~QA-011 与相关静态问题：设置向导/配置优先级、默认工作流下拉、LoRA 预设校验与应用、抽取器重复收藏/设置、字段编辑器状态、面板入口与 previz/toolflow 边界等。

## 0.21.0

- 新增**试验版**插件 `previz`（构图预演 1.0.0，最低宿主 0.21.0）：全量并入 Frustum 3D 视锥预演工具包——27 种投影与 A/B 矢量混合、21 个视角/快捷投影预设、3D 场景与 26 关节人偶、32 套姿势库＋9 个快捷姿势、自由摆姿、2D 排版框、参考底图、主光源（补齐形状/强度/硬度/色温控件）、MOSS Layout 编译（保留 UI `compileLayout` 与 CLI/API 诊断 `compile` 双入口）、PNG 四通道/SVG/AI 提示词导出、v4 工程库并兼容导入 v3、`previz-pack/1` 用户扩展库（自定义姿势/视角/场景与分类）与 241 个原 UI 控件/全部键盘鼠标交互。
- 新增无头渲染 `comfyctl previz render`：单镜/批量/多通道/layout JSON/联系表；以标准库 CDP 直连本机 Chrome/Chromium/Edge 替代 Selenium/ChromeDriver，保留原始 spec 额外警告（`BYSTANDER_CAMERA_WARN` / `FLOATING_PROP_WARN`）与原脚本输出文件命名/JSON 字段契约；`--html` 移除并明确报错，参数作用域严格校验，输出 JSON 信封（`--human` 摘要，进度/警告走 stderr）。
- 新增外部姿势参考库本地登记（不随包分发）：`comfyctl previz refs list|register|remove`、`/api/previz/v1/refs/*` 与「参考姿势」模态；支持 `Goohai-ImageLibrary-Comfyui` 的 `models/GHIL/pose` 或 `ai-pose-gallery-zh` 目录（`data/pose-zh.json`+`thumbs/`+`img/`），按体系/分类/角度浏览/搜索/灯箱/复制参考信息/设为 3D 参考底图；插件与发行包不含任何真实素材或索引，需用户自行下载；保留原作者 ギア（@giaaibusi）与中文版 Anhao 署名及非商业/不再分发许可提示。
- 路由/权限：`/api/previz/v1/*` 所有 POST 仅管理员（含 `validate` 与参考库 `register/remove`，后者另加 `local_browser_only` 限本机管理员浏览器）；viewer 只读（可浏览/载入已存工程/内置示例/参考底图/参考库浏览/客户端导出）；只读能力 `previz.catalog`、`previz.scene.validate` 不开放 Agent 网关。状态与路径安全：项目/扩展库/参考库状态文件与锁经 `pathsafe.resolve_within` + 未解引用 `lstat`/重解析点检查 + 锁与原子写。
- 测试/文档：新增 `tests/test_previz.py`（目录/校验/存储/真实 HTTP 权限/参考库合成 fixture/无头编排/CLI/gateway）、`tests/previz.test.cjs`（241 原 id、CSP/安全门禁、27 投影与 golden 精确对比、引擎/编译/工程往返/API）与 `tests/previz-golden.json`（从原始 HTML 采集，合成数据）；新增 `docs/previz.md` 与 `plugins/previz/README.md`（试验版标记）；同步 28 插件（13 核心 + 15 扩展）、离线手册与发行白名单。回归：Python 623 / JS 159 / 语法 47，0 跳过（profile standard）。

## 0.20.0

- 预览面板兼容 `PreviewImage` 等 `type=temp` 预览节点输出（经 `/api/job/file` 票据代理读取，支持图片/视频/音频），并支持无 UI 返回的保存节点（如 `SaveImageKJ`、WAS `Image Save`）按执行时间窗与文件名前缀有界兜底发现；`ui.files` 路径去重转媒体项、不再误当文本；音频输出可播放；任务中心历史不触发兜底扫描。
- 生成中实时预览：提交时写入 `extra_data.preview_method`（配置 `preview_method`，默认 `latent2rgb`，`none`/`default` 可关闭或跟随服务端），统一提交与进度 WS 的 `client_id`（默认进程唯一），WS 首消息协商 `supports_preview_metadata` 并解析 ComfyUI 二进制预览帧（event 1/4），新增 `GET /api/progress/preview`；前端运行中显示实时预览图，无帧时保持进度条。
- 新增 `GET /api/job/file`（参数/链接/媒体白名单校验、16 MiB 上限、票据校验与 ComfyUI `/view` 代理回退），`web/server.py` 新增对应兼容路由，`intake` 生图页适配新输出 URL；WS 单帧/分片上限收紧至 8 MiB 并限制分片数量；新增 `too_large` 错误码与 413 映射。
- `queue` 插件升级至 1.3.0（最低宿主 0.20.0）。
- 回归：Python 601 / JS 151 / 语法 44，0 跳过（含新增 `tests/intake-gen.test.cjs`）；方案（v1–v4）与完成后均经子代只读审计/复验通过。

## 0.19.0

- 新增独立插件 `tag_library`（画师与图鉴 1.0.0）：完整移植千绘「画师与图鉴」的浏览、五类取数策略、动态/长尾/总览/整卡、排名缓存、校对状态与 14 条路由规则、裁决详情、千绘 `tags.sqlite` / `danbooru-dictionary` / JSON / CSV / TSV / TXT 导入与合并/替换（替换前备份、单事务回滚）、后台任务与取消；提供 `/api/tag_library/v1/` 路由、只读能力 `tag_library.search/stats/structure`（不加入 Agent 网关）与 `comfyctl tag_library status/search/import` 命令；静态页面使用严格 CSP 与 textContent/DOM API。
- 新增 Anima 外部词库本地导入能力：兼容 `anima-wardrobe-v4/pools@N` 等格式，保留完整浏览/筛选/多选/复制/发送/picker 与 clean-room canon 展开体验；真实词库数据与上游源码不随仓库/发行包分发，只提供作者署名、上游链接、PolyForm Strict 1.0.0 说明与导入引导。
- 抽取器插件升级至 2.5.0：工具栏「从图鉴加入」入口（仅插件模式 + 写权限 + 检测到 tag_library 面板时显示），同源 iframe picker、ticket/origin/source/active/dialog 校验与 `ExtractorCore.normalizeTagList`/`appendTagText` 共享归一化规则；图鉴「发送到抽取器」调用 `prompt.save` 并显示结果。
- 设置页新增「版本与更新」：每次启动在后台尝试检查一次 GitHub 最新 Release，支持手动检查、显示当前版本号与最新版本号，以及一键打开项目主页按钮。检查结果只在设置卡片内展示，不弹出更新或失败提示；无法连接 GitHub 时在最新版本位置显示「无法链接至 GitHub」。后端检查请求单飞合并（Condition 锁 + 单工作线程），启动与手动检查并发时不会重复发请求。
- 开发包新增独立文档 `docs/ai-upgrade.md`（给 AI 的版本升级操作指南），并登记到源码发行白名单、文档索引与离线手册。
- 文档、测试徽章与发行白名单同步 27 个顶层插件（13 核心 + 14 扩展）、`extractor` 2.5.0 与 `tag_library` 1.0.0；`TAG_LIBRARY_` 加入各测试环境清理。
- 修复 0.18.0 前端回归：`workflow.js` 的顶层 `loraSearchSeq` 与 `presets-lora.js` 顶层 `let` 重名，导致后者整脚本 SyntaxError、`app.js` 初始化中断（「配置工作流」等按钮失效）；改名 `loraAddSearchSeq`，并新增跨脚本顶层声明冲突静态门禁。
- 修复 `tag_library` 搜索对纯 FEFF / 含 NUL 查询触发 FTS5 异常返回 500：查询统一按共享 trim 集合归一化并移除 NUL。
- 回归：Python 584 / JS 146 / 语法 44，0 跳过（含新增 test_tag_library.py、tag-library.test.cjs 与静态门禁；使用便携 Python 3.14.7 运行时验证）。

## 0.18.0

- 后端巨石拆分（保持原路径与私有符号兼容的薄门面）：`intake_core/libraries.py` 拆为 `lib_io` / `lib_md` / `lib_dedupe` / `lib_registry` / `lib_styles` / `lib_prompts`；`intake_core/api.py` 拆为 `api_ingest` / `api_catalog` / `api_export`（测试对 `api.*` 的 monkeypatch 通过门面动态转发继续生效）；`extractor/terminal_core/store.py` 拆为 `store_core` / `store_volumes` / `store_search` / `store_settings` / `store_migrate` mixin；新增共享媒体底座 `agentbridge.media_meta`（有界容器读取、EXIF 子 IFD、图片尺寸、有限解压），gallery 直接复用、intake 宿主内可选复用并保留独立回退。
- 前端公共 SDK 与多脚本拆分：新增 `web/static/bridge-sdk.js`（`esc` / `safeUrl` / `safeOpen` / `api` 超时与 401 处理 / `createPoller` / `stopAllPollers` / `BridgeChannel`）；intake 与 extractor 的 `app.js` 拆为多份普通 `<script>`（不使用 ES Module），保留 Node vm 测试入口；`style` 页面改用 `BridgeChannel` 通知宿主，不再穿透 `window.parent.document/state`；主界面与插件统一 401 停止轮询；`toolflow` 与 `workflow` 补齐请求序号；查看器临时 object URL 释放。
- ComfyUI 进阶图结构：`toolflow_core/uiconvert.py` 支持 **Subgraph 递归展平**（外部链接重接、实例 widgets 常量经 PrimitiveNode 注入、多层嵌套与循环/深度保护）、**rgthree Context / Context Big 字段路由与上下文级联**，并在解析前展平子图以正确收集 `object_info` 类；`tools/ui2api.py` 改为复用同一转换器；`analyzer` 与 `setup.auto_fields` 为 `LoadVideo` / `VHS_LoadVideo` / `VHS_VideoCombine` 等视频工作流推断一等可编辑字段（视频源、帧率、帧数、缩放、输出格式/前缀/CRF 等）。
- 图库与性能：`gallery` 快照新增轻量文件树变更签名（目录 mtime + 媒体文件大小/mtime），首页优先复用 `latest_snapshot()` 且新出图/回收会立即失效；显式 `snapshot` 仍可固定分页视图；SQLite 迁移新增 `tree_signature` 列。
- 术语与界面收敛：`style` 定名为「工作流配方（参数快照）」，`intake` 定名为「画风档案库」；新增从画风档案一键生成工作流配方（`POST /api/style/from_archive`，写入 `style.json`、绑定默认/指定工作流并保留 LoRA 双权重与正负提示词）；设置页插件列表按「核心底座模块（13）」与「扩展工作台（13）」分组，导航分组改称「扩展工作台」；文档与 README 同步分组与术语。
- 插件版本：intake 1.8.0、extractor 2.4.0、toolflow 0.6.0、style 1.2.0、gallery 2.1.0；intake/gallery 最低宿主版本 0.18.0。
- 子代审计修正：rgthree Context 支持真实 `base_ctx`/`context`/`ctx` 级联并忽略 muted 上游、Context 列表 widgets 读取；Subgraph 常量映射只按显式 widget 元数据定位、外层 mute 强制覆盖内部 bypass 与合成节点、展平后重建 `outputs[].links`；工作流配方接口校验 LoRA/采样参数并限定本机管理员浏览器；QQInbox 401 停止轮询，其余外开链接统一 `BridgeSDK.safeOpen`；intake 门面 patch 同步到子模块并保留旧导入符号；补齐树签名迁移/Context/Subgraph/配方拒绝用例。
- 回归：Python 542 / JS 129 / 语法 41，0 跳过；新增 `tests/bridge-sdk.test.cjs`、`tests/test_style_recipe.py` 与 Subgraph/Context/视频字段/静态门禁用例。新增 `tests/bridge-sdk.test.cjs`、`tests/test_style_recipe.py` 与 Subgraph/Context/视频字段/静态门禁用例。

## 0.17.0

- SQLite 与并发底座：新增 `agentbridge.sqlite_util`（非只读 WAL、`busy_timeout=10000`、显式 `immediate_tx`、进程内 `(path, ino)` 单次 schema 初始化；只读连接不启用 WAL、连接即开即关）并迁移 civitai_hub / annotations / gallery；新增 `agentbridge.filelock` 与 `agentbridge.win_dpapi`（合并 Civitai 与收藏翻译的重复 DPAPI 实现）；依赖新宿主的插件最低版本提升到 0.17.0。
- Blue Buzz：账本连接超时从 0 调为 5s，建表移出 `BEGIN IMMEDIATE` 写事务；新增仅由管理员手动触发的 `/api/civitai_hub/buzz/reconcile` 对账接口（只读 `_proof()` 核对陈旧 pending/unknown，绝不做后台自动重发）。
- 性能热点：extractor JSONL 搜索单次顺序扫描（不再每条从第 0 行重开）、批量导入合并写卷/JSONL 与 fsync、设置与迁移读改写入锁；gallery 只读 schema 初始化缓存、缩略图 WebP 编码移出 SQLite 连接/事务、缩略图减少重复 resolve；intake 画风列表按 `(mtime_ns, size)` 缓存 md 解析与图片 SHA-1、懒缩略图（`/api/intake/thumb` 按需编码）、`style-check` 直接定位单文件、提示词先分页再算图片 URL；lora_hub 扫描按文件戳复用未变模型哈希、列表批量查询去 N+1、缩略图内存 LRU 缓存、安装阶段时间戳未变时跳过重复全量 SHA-256；style 列表/匹配单次读盘解析并先写 undo 再改工作流（失败回滚旧 undo）。
- 并发与边界：`config.load` 加锁并返回深拷贝、唯一写探针、新增 `config.update` 原子合并；`registry.load_all` 加锁；`setup.save_setup` 串行执行且只合并本函数负责字段；WebSocket 半帧超时保留读缓冲防流错位、握手失败关闭 socket；`uiconvert` 容忍缺 `type` 节点并清理 dead `empty_bypass` 统计。
- 界面与工程：intake 宿主嵌入态隐藏“生图/图库”Tab（standalone 保持完整）；设置页折叠旧字段编辑器并深链工作流工具台；查看器卸载释放临时 object URL；新增 `tests/test_static_gates.py` 静态门禁与 `tests/test_core_utils.py` 公共底座回归。
- 回归：Python 522 / JS 123 / 语法 30，0 跳过。报告阶段 3/4 中巨石模块拆分、前端 BridgeSDK 多文件化与 ComfyUI Subgraph/rgthree Context 支持未在本轮实施（需更大范围回归与真实工作流夹具）。

## 0.16.1

- 安全加固：ComfyUI 伴随节点校验真实 TCP 对端 IP、拒绝反代头、写接口要求同源 Origin、框架地址只接受回环 IP 字面量与热重载互斥；intake 独立服务新增会话 Token（`?t=`/Cookie/`X-Intake-Token`）、并发上限和安全响应头；`viewer_exe`/`register_legacy` 不再允许通过 HTTP 修改；导出仅限回环并移除 state 内部配置；PNG 压缩块有界解压。
- Web 纵深：9 个插件页与登录页补齐 CSP，HTTP 头按路由分层下发（主页面保留内联脚本 sha256）；画风页/收藏页内联脚本与样式外置；`.js`/`.css`/`.html`/`.json` MIME 固定不受 Windows 注册表影响；`local_browser_only` 增加反代头与 `Sec-Fetch-Site` 校验，带 Cookie 的 POST 必须带同源 `Origin`/`Referer`。
- 必现 Bug 修复：设置页工作流字段下拉不再因把 `{default, workflows}` 当数组而崩溃；自动字段 `batch` 改为 `1..16`（不再跟宽高共用 `64..2048`）；`workflow_store._atomic_replace` 拆分 EXDEV 与 Windows 占用重试并消除只读句柄 `fsync`/自递归 `SameFileError`。
- 数据与导入：`auto_id` 保留合法中文并做 NFC 归一化，自动 id 重名追加 `_2`/`_3`（显式 id 不覆盖）；`preview()` 保留转换警告；补齐 rgthree Power Lora Loader 与 LoraManager `text` 重映射（保留 `:clipStrength`）；提示词库先备份后写入；图库 A1111 详情（`vae`/`clip_skip`/`hires_steps`/`loras`）与 intake EXIF 子 IFD 补齐；64 位 seed 在面板保留字符串；intake 预览/查看器链接限定同源并加 `noopener,noreferrer`；Agent 网关敏感正则只拦键值赋值不再误杀 `secret garden`。
- 稳定性：`batch` 补 `cancelled` 终态、视频输出、未提交 pending 不再死等与 `gen_picks` 上限；ComfyUI 客户端动态路径 URL 编码、探测禁重定向、图片宽限期从首次见到 `history` 起算；intake 缩略图回退导入加锁；extractor 路径导入补大小上限。
- 回归：Python 513 / JS 123 / 语法 30，0 跳过。SQLite 并发底座与性能热点重构仍按原报告排期在 0.17.0 处理。

## 0.16.0

- 工作流导入体验重做：首次设置向导与工作流工具台支持选择/拖入 `.json` 工作流文件，设置向导新增文本上传通道；工作流 id 可留空按文件名自动生成；工具台把「预览（不写入）」与「导入并写入」明确分开并结构化展示重复/错误/缺失节点。
- ComfyUI 目录发现扩展到 `Downloads`、`Desktop`、`Documents` 及 OneDrive 变体的有界浅层扫描（深度、目录数与时间上限），向导新增手动目录扫描按钮和截断提示。
- 提示词槽位识别支持穿过 Conditioning/Reroute 等中间节点向上游查找文本编码器；扫描列表按来源路径识别自定义 id 的已注册工作流；修复首屏/设置页过期「内置四张」文案。
- 新增 `GET /api/me` 显式返回当前会话角色；工作流工具台只读判断不再依赖中文报错文案；首设上传仅允许本机管理员。
- 工具台导入后端按节点类缓存 `object_info`、预览与导入复用同一次解析转换，移除对完整 `/object_info` 的重复拉取与不稳定中文告警判断；`api_workflows` 不再静默吞掉 `object_info` 错误。
- 重写 GitHub 主页 README，补充功能总览、架构图、工作流导入指南、26 插件矩阵、安全模型与文档导航。

## 0.15.0

- 安全加固：压缩后继续保留令牌/会话边界，修复首设接口、图库导出、队列任务详情和 LoRA 预览的只读/越权泄露面；移除任意脚本回退执行、收紧独立入库服务、伴随 ComfyUI 节点路由（仅本机同源、回环 Studio 地址、响应上限）、升级包校验与回滚、统一入口安全路径。
- 资源与稳定性：主 Web 服务启用 HTTP/1.1、静态 ETag/流式发送，限制内存缓存/会话/失败记录增长；修正 WebSocket `wss://`、帧缓冲与元数据嗅探复杂度，压缩工作流删除暂存、截断批次历史并复用 Civitai 预览。
- 正确性：工作流描述非对象容错、参数有限数与类型校验、工作流删除/改名/恢复事务回滚与错误上报、样式/预设/入库注册表并发锁、批处理池路径校验、工具台编辑器与调用白名单、前端超时/401/轮询竞态与 CSP/iframe 沙箱。
- 文档：更新桌面端口核对方式、局域网启动说明、插件开发清单、依赖与第三方声明、卸载范围表述与 Agent 网关批量响应上限说明。

## 0.14.0

- 源码和 Windows 便携包在根目录内置中文离线手册和给本地 AI 的纯文本指南。补充日常操作、插件速查、备份迁移、排障、网关调用和开发维护说明。

- 新增根级 **卸载 Bridge Studio.exe**：预览、一次性确认、同卷程序备份、恢复和中断重试。
- 卸载仅作用于可信包清单中哈希未变的程序文件；保留配置、`.state`、用户库、工作流、素材、外置目录、非随包插件和修改项。
- 增加 NTFS 句柄、卷/文件 ID、最终路径、硬链接、重解析点、占用进程和包身份校验。
- 统一图库 2.0.0 与 Civitai 中心 1.0.0 继续同包。
- 使用独立维护夹具和 standard/windows-full 回归验证卸载、恢复、重放、锁定和异常拒绝。
