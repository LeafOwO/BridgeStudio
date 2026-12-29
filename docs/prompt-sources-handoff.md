# 提示词工作台 3.0 · 第四期交接

[PR #12](https://github.com/LeafOwO/BridgeStudio/pull/12) 在同一分支 `codex/prompt-sources-preview` 延续第一期 4f6f179。接手前检查 PR 是否已合并、分支最新 SHA 和本地修改。未合并时，在另一终端新建独立副本即可继续。

```powershell
git clone --branch codex/prompt-sources-preview https://github.com/LeafOwO/BridgeStudio.git BridgeStudio-prompt
Set-Location BridgeStudio-prompt
git status -sb
git log -2 --oneline
```

如已合并，请从最新 main 建新分支。不要覆盖另一终端的提交。交接文件留在 Git 仓库，离线包的操作说明在[功能速查](features.md)和根目录 HTML 手册。

## 第四期 · Phase 3D 图卡、多角色和字段微调

从第三期 `53f96c6773af0f86ff366cad4f0f50ac807cd60e` 继续。以本分支最新提交为准。后文第三期及更早内容保留为版本记录。无需迁移 extractor、收藏、历史或现有配置。

- 在「素材 → 提示词工作台 → 智能搭配 → Anima 衣橱 V6」按需打开目录。名称、ID、别名和分组支持空格分词联合检索。图卡默认纯文字，启用「显示本机缩略图」后才观察当前页可见卡片。刷新、检索、翻页、关闭都会丢弃旧图响应。缺图、图片异常或浏览器不支持可见性观察时仍能选文字卡片。服装仅展示启用状态。
- [衣橱界面](../plugins/extractor/static/app-wardrobe.js) 通过同源本机管理员 POST `/api/prompt/v1/thumbnails` 提交 `{"kind":"scenes","ids":["sc_example"]}`，一次 1 至 6 个 ID。服务端重新读取目录，单独校验分级和缩略图标志，使用固定路径和受限文件名。单图最多 1 MiB、最长边 2048、最多 2097152 像素，只接受单帧 JPEG、PNG、WebP，重新编码为不超过 240×180 的 JPEG。无磁盘缓存，无上游图片随包。角色图可能由本机用户自定义，无法从目录判断画面，需人工核对。
- 原单角色 `character` 仍可用。多选用 `characters` 数组，最多 4 个唯一 tag，和单角色参数互斥。可跨页选择并确认，取消不改变原选择。CLI 可重复传 `--character`。多角色仅传目录 tag，以竖线连接成 selected_roles，禁用自动补位，逐项核对完整 role_full，触发词内部逗号保留。批量确认复用预览结果。
- 勾选「单抽后显示字段锁定与权重」后先单抽。服务端读取 contract、roll-options，仅开放两者均明确标记 max_level 为整数 0 的分组中的 select 字段，排除角色、人数和场景 ID。普通单抽不依赖这两个端点。[微调模块](../py/agentbridge/services/prompt_tuning.py) 只在内存保留最近 64 份、每份 15 分钟的可锁值，绑定活动实例、回环地址和版本。重启会清空。未抽到的字段可以调权，不能锁定。
- 单抽 `POST /api/prompt/v1/preview` 的请求示例为 `{"source":"wardrobe","tune":true,"seed":42}`。从 tuning.fields 取有值的字段 key，下一次请求中带 `"locks":{"id":"上次 tuning.id","fields":["字段键"]}`。对其他字段可传 `"weights":{"另一个字段键":1.5}`。两类各限 16 项。权重为 0 至 3 的有限数值。「换种子重抽未锁字段」会替换组合种子。批量 draw-preview 复用 locks 和 weights，不接受 tune 或自填正文。修改设置需重新预览。
- V6 的 lock_fields 会跳过抽选，无法直接回填旧值。本期将锁定值设为选项权重 3，再核对返回 state 是否完全一致。如果场景覆盖、字段被裁切或实际分级异常，本次预览失败。重抽范围是未锁定字段，不支持直接编辑上游字段正文或全局服装。历史中记录生效的锁定值和请求权重，不保存快照凭据。

### 验证与下一步

- Windows、Python 3.14、Node 24 标准离线套件通过 1005 项 Python、252 项 JavaScript、74 项语法检查，无跳过。包括 [来源测试](../tests/test_prompt_sources.py) 18 项、[批量测试](../tests/test_mix.py) 22 项、[目录 JS 测试](../tests/wardrobe.test.cjs) 2 项。手册与源码 ZIP 审核通过。Windows 如限制测试临时目录内创建硬链接，需要在支持硬链接的测试环境运行标准套件。
- 使用临时配置、独立 Chrome、Bridge HTTP 服务和合成衣橱接口复测单选、追加草稿、跨页多选、按可见卡片取图、锁定后重抽、调权、三项批量预览及 390px 窄屏。无真实用户工作区、V6 服务或 GPU 验证，未实际提交出图。
- 后续在独立授权环境验证 V6 多版本、用户自定义图、场景与锁定冲突、画风 LoRA 和插件停用时的降级。确认上游专用客户端和图片展示授权后再考虑发行。自研来源继续沿用 SOURCES 接口，仅使用自有或明确授权素材。后续可做按段重抽、批次恢复和独立来源发现。
- 回滚第四期可撤销对应提交后重启并刷新页面，保留已有文稿和历史。不要删除工作区或强推共享分支。

---

## 第三期 · 目录和指定搭配

本期接在第二期 `7c7941d` 之后，以下使用当前分支 HEAD。文章后半的第一期仅供查阅。

- 在「素材 → 提示词工作台 → 智能搭配」选择衣橱 V6，可按需加载角色、场景和服装。角色按作品分组，场景按主题与季节分组，每页 24 条。确认选择会清空旧预览。服装只能查看名称和全局启用状态，禁止通过任务切换全局服装。
- 本机管理员端点 POST /api/prompt/v1/directory，body 仅允许 kind 为 characters、scenes 或 outfits。每次打开或刷新读取对应目录，限制 4 MiB 和 12000 行，返回 id、label、group 和适用的 active / no_role。没有图片、写接口或持久化目录缓存。
- 单抽和批量预览都支持可选字段 character（角色 tag）与 scene（场景 ID）。CLI 示例为 `comfyctl prompt preview --source wardrobe --character TAG --scene ID --seed 42`，替换为本机目录的实际值。二者可单独省略。创作中心的单条快捷入口保持第一期行为，指定搭配在工作台完成。
- 后端只信任服务端读取的目录，同批共用目录解析结果，跨批重新读取。只接受明确标为整数 0 的场景或服装。衣橱部分版本可能按场景升档，需要检查返回 level、report.real_level、state.n_canon 和 report.role_full。预览后不重新调用衣橱，历史可查看角色与场景标签。
- 已用隔离 Chrome、实际 Bridge Web 服务与合成 V6 接口测试目录翻页、搜索、指定角色与场景、只读服装、单抽追加草稿、三项批量预览和窄屏布局。重点回归在 tests/test_prompt_sources.py 和 tests/test_mix.py。第二期有一次独立的 test_lorahub.py 扫描超时，没有修改其断言或时间限制。
- 下一步先在真实 V6 上核对角色触发词、场景 ID、画风 LoRA 与禁用插件时的表现。随后可做按需缩略图、局部锁定和自研来源。勿将上游预设、缩略图或真实用户工作区打包进仓库。

## 第二期 · 批量预览与工作台整合

- 「素材 → 提示词工作台 → 智能搭配」。沿用 extractor ID、数据根、原有设置、历史、标签库调用与 CLI，不做迁移。三栏弹窗在窄屏自动堆叠。创作中心保持快速追加入口。
- [插件入口](../plugins/extractor/plugin.py) 和 [工作台界面](../plugins/extractor/static/app.js) 保留旧统一索引组合。新增本地池与可选衣橱两种来源，单抽无需工作流，支持追加到已有草稿，保存仍需用户操作。工作流默认画风不强制依赖 intake。需要混搭时从统一索引选择画风。
- [mix.py](../plugins/extractor/mix.py) 新增本机管理员专用 POST /api/extractor/v1/mix/draw-preview 和 draw-submit。未注册为新网关能力。仅供同源本机浏览器，不接受前端提供的上游 URL 或生成正文。请求示例见下。旧的 mix/preview、mix/submit 仍用于统一索引，凭据不可串用。

```json
{"workflow":"anima","source":"wardrobe","count":3,"seed":"42","no_style":true,"unique":true}
```

本地池用 source=pool 并加 pool 字段。预览返回 jobs 与一次性 preview_id。提交仅传 preview_id 和 confirm=true，需用户确认。抽取种子与采样种子独立。选去重时跳过合并画风前正文相同的条目，尝试次数和时间有限，未抽满时整批拒绝。预览阶段不会排队。

- 抽取正文和来源保存在进程内，最多保留 16 批生成预览，每批抽词 JSON 上限 1 MiB，15 分钟过期。提交复用原抽取结果，复算画风与工作流，检查摘要与活动实例，再走原有整批预检和逐项排队。历史仍记录已尝试的任务与预检失败项。中途失败应先核对队列，没有自动重试或持久化待提交任务。
- 兼容范围仅包含 V6 SFW 抽取，禁用自动选角和场景。插件不捆绑外部代码与数据。专用适配器发行及缓存授权仍待核实。

## 测试与未测范围

- Windows、Python 3.14、Node 24 标准套件通过 991 项 Python、250 项 JavaScript 和 73 项语法检查。新增的 7 项批量测试在 [test_mix.py](../tests/test_mix.py)，运行 `python -I -B -X utf8 tests/test_mix.py`。全量命令见下方第一期复核。
- 隔离 Chrome + 真实 Bridge HTTP + 合成衣橱响应，验证了种子 42、单抽追加草稿、内置 anima 工作流 3 项预览、修改参数后禁止提交。桌面 1440×920，手机宽度 390 未见横向溢出。未连接用户实例或真实 V6 服务，没有实际入队或 GPU 验证。
- 回滚第二期可以撤销本次提交，保留第一期服务和创作中心入口。新历史字段对旧记录是可选的。无需删除用户文件。

## 第二期后续清单（目录已在第三期完成）

1. 在独立环境做真实 V6、缺失节点、空画风库和多浏览器验证。扩展来源发现，统一创作中心与工作台的来源选择器。处理 prompt 插件被禁用时的提示。
2. 下一功能优先只读角色、作品与场景目录，懒加载缩略图。先核对 contract、roll-options 和多角色值分隔规则。切勿为逐任务搭配修改上游全局服装开关。
3. 再做局部重抽、字段锁定、自研来源与批次持久化恢复。重跑要沿用已确认正文和参数，避免重复排队。角色、服装、场景图鉴及独立引擎均未在本期实现。

---



# 附录 · 第一期历史记录（后续进展见上文）

基于 BridgeStudio 0.21.8 的 368d1719db86。先复用现有 prompt 插件完成单次预览，后续可接独立自研来源。本文供接手开发者查阅，不进便携包。用户操作见[创作中心说明](../plugins/creative_studio/README.md)。

## 已完成

- 创作中心 → 资料库 → 素材 → 随机搭配。来源可选已注册的本地池或独立安装的 Anima 衣橱 V6。打开面板只列本地池，点击抽取才访问所选来源。改种子或来源会使上次结果失效。确认后调用 addText 新增当前页段落，沿用工坊自动保存。未启用 prompt 插件时该入口无法使用。
- [服务](../py/agentbridge/services/prompt_sources.py) 中的 SOURCES 将来源 ID 映射到抽取函数和允许的附加参数。pool 复用 prompt.random_scene。wardrobe 经 ComfyClient 访问当前实例，只允许回环地址，关闭代理与重定向，单次响应上限 512 KiB。按上游 [V6 接口](https://github.com/lingdongbudong/Comfyui-Anima-Wardrobe-V6/blob/5b9ada45489056d6d0c971c9ec4228e38b9e17f2/__init__.py) 先查 health，再调用 roll。仅请求 sfw，关闭自动选角和场景，实际分级必须是整数 0。仍须人工审阅。
- [Web 路由](../plugins/prompt/plugin.py) 仅本机管理员同源访问，成功响应 no-store。不对 Agent 网关开放。POST /api/prompt/v1/sources 返回 pools 列表，POST /api/prompt/v1/preview 接收下方任一对象。CLI 与 Web 共用 preview，返回 source、seed、text、summary，衣橱另有 version 和 real_level。
- [界面](../plugins/creative_studio/static/library.js) 的 promptPreview 负责来源选择和迟到响应检查。保留原有 prompt random、prompt gen、batch gen 入口和基础工作流。后两者仍需另装旧引擎，不会自动改用本次适配器。
- 无数据库迁移，不复制第三方代码、预设、图片或节点，不自动下载安装。此 PR 未取得额外授权。对外发行前核对[上游条款](https://github.com/lingdongbudong/Comfyui-Anima-Wardrobe-V6/blob/5b9ada45489056d6d0c971c9ec4228e38b9e17f2/NOTICE.md)，确认专用客户端、展示和缓存许可范围。

```json
{"source":"pool","pool":"demo","seed":0}
```

```json
{"source":"wardrobe","seed":42}
```

种子省略时自动生成，范围为 0 至 2^53−1，和工作流采样种子独立。当前仅在预览和 API 返回中展示种子，追加段落只保存标题和正文。

## 复核与回退

在隔离源码副本中使用 CI 同款 Windows、Python 3.14、Node 24 和 requirements.txt。

```powershell
python -I -B -X utf8 tests/test_prompt_sources.py
node --test tests/creative.test.cjs
python -I -B -X utf8 tools/build_manual.py
python -I -B -X utf8 tools/source_release.py --check
python -I -B -X utf8 tests/run_release.py
```

本次标准配置全量通过 984 项 Python、250 项 JS 和 73 项语法检查。单独的 Python 3.12.10 环境下，新 Python 测试通过，全套运行在 test_inspector.py 深层嵌套 JSON 用例失败，未改该模块。源码 ZIP 校验通过。用解压副本、真实 Bridge HTTP 与模拟衣橱服务确认管理员成功、只读和跨源 403、CLI 与 Web 同结果。自动测试全部使用合成数据。未验证真实浏览器交互、用户实例、真实 V6 联网调用或出图。

回退时撤销本期提交，重启并刷新页面。已追加内容是普通文稿段落，可手动删除。不要清空资料库或用户配置。

## 第一期结束时的建议

1. 在隔离实例验证真实 V6 安装与缺失两种状态。浏览器检查预览、取消、换页、防重复插入和原稿保留。确认服务不可用仍能抽本地池。将 sources 扩展为来源描述列表，让前端按可用性展示提示，避免为每个新来源硬编码界面。
2. 在 [batch.build_jobs](../py/agentbridge/services/batch.py) 之前增加显式来源的批量预览。先生成去重的 picks，数量不足时提示用户。按批次和序号保存最终正文、哈希、版本、抽词种子和生效配置，再由用户确认入队。build_jobs 只复制固定字段，注意快照的保存与恢复。重跑用已确认正文，禁止再次抽词。
3. 增加 contract 和 roll-options 的版本检查、只读目录、角色筛选、段落锁定。服装启用态是上游全局状态，禁止按任务切换。不要直接将文本写进连线输入。角色触发词允许内部逗号。
4. 独立实现自研来源，使用自有或明确获授权的素材。当前来源仅是内部注册表，插件级动态发现、跨页角色一致性、双向写回和 PNG 追溯均未实现。
