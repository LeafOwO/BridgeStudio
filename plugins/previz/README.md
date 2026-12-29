# 构图预演（previz）· 试验版

> **试验版说明**：本插件为 Bridge Studio 0.21.0 新增的试验性功能。核心能力（Frustum 3D 视锥预演、无头渲染、工程/扩展库与外部姿势参考库）已通过本地回归与发布前只读审计，但界面交互、真实浏览器视觉细节和后续模块扩展仍可能调整；升级前请保留旧版与数据快照，不要把它当作关键生产流程的唯一依赖。

`previz` 是 Bridge Studio 的独立插件：把 Frustum 3D 视锥预演工具包（27 种投影、3D 场景、骨骼人偶姿态、MOSS Layout 编译、无头批量渲染与联系表）并入框架，并预留姿势/视角/场景/模块的数据化扩展空间。Frustum 3D 是第一个模块，不是插件上限。

## 启动与入口

- 安装/升级到 Bridge Studio 0.21.0 后，在左侧导航打开「构图预演（试验版）」（`/plugin/previz/`）。
- 首次默认场景为 `human_scale`，默认蓝图配色；支持 27 种透视投影与 A/B 矢量混合、轨道/自由相机、3D 工作平面、对象/人偶编辑、32 套 3D 姿势库与 9 个快捷姿势、自由摆姿、2D 排版框、参考底图、主光源、MOSS 编译、PNG（标准/Depth/Lineart/Normal）/SVG/AI 提示词导出与本地工程 JSON。
- 服务端工程库（`.state/previz/projects/`）、用户扩展库（`.state/previz/library.json`）与外部姿势参考库登记（`.state/previz/ref_galleries.json`）均为本地数据；删除项目只影响对应 JSON，不删除源素材。

## 功能一览

- **投影与相机**：27 种投影（直线/广角、鱼眼球面、柱面全景、伪柱面艺术、平行/畸变）；顶栏 7 个快捷投影；21 个内置视角/机位预设；FOV/推拉/Yaw/Pitch/Roll、Orbit/Free、防钻地。
- **场景与对象**：人偶（7.5 头身层级骨骼、26 关节 + 4 旧别名）、Box/Plane/Frame；5 个内置场景；多选、吸附叠放（`stackOn`）、贴地、复制/删除、三轴 G/R/S 手柄、指南针、2D 排版框（前/后层）。
- **姿势**：32 套内置库姿势 + 9 个快捷短姿势（支持 ID 大小写、中文名、`lib_` 前缀互配）；自由摆姿抽屉（双腿/双臂/头躯干 360° 球关节、镜像、画布关节拖动与单轴胶囊）；收藏当前姿势到用户扩展库。
- **MOSS 编译**：相机光学、焦距、机位高度、pitch/roll、地平线、`center_pole`、`has_circular_mask`、`distortion_cue`、`pitch_constraints`、主光与投影、对象 BBox/头框/深度/偏航、肢体锚点 `limb_anchors`、空间关系 `spatial_relations`、2D `layout_boxes`、`composition_summary`、16px 对齐的 `moss_draft_skeleton` 与 5 类诊断。
- **导出**：PNG 四通道（标准/Depth/Lineart/Normal，1x–4K 预设，透明背景、图层开关）；MOSS 编号框截图与 JSON；SVG 矢量透视线；AI 镜头提示词；v4 工程 JSON 导入/导出（兼容导入 v3）。无头 `--out-json` 写出的布局 JSON 额外含 `verification`（`png_sha256`、`skeleton_hash`、`items_signature`），字段口径对齐 prompt-craft 的 3D 视锥证明（生成器标识仍为 `bridge-studio-previz/1.0.0`）；创作中心内置的 `references/bridge-previz.md` 说明如何与本插件联动。
- **无头渲染**：标准库 CDP 直连本机 Chrome/Chromium/Edge（无 Selenium/ChromeDriver 依赖）；单镜与批量、多通道、layout JSON、联系表；保留 `BYSTANDER_CAMERA_WARN` / `FLOATING_PROP_WARN` 额外警告。

## CLI

```text
comfyctl previz status
comfyctl previz catalog [--kind catalog|projections|poses|views|scenes|modules]
comfyctl previz validate <path> [--kind scene|project|pack]
comfyctl previz render (--spec <json> --out <png> | --batch <json...> --out-dir <dir>)
    [--out-json <json>] [--write-json] [--contact-sheet <png>] [--cols N]
    [--width N] [--height N] [--mode standard|depth|lineart|normal]
    [--modes standard,depth,...] [--no-bbox] [--no-grid] [--browser <path>]
comfyctl previz refs list
comfyctl previz refs register <dir> [--title <name>]
comfyctl previz refs remove <id>
```

- `render`：`--spec` 与 `--batch` 互斥；`--out` 仅单镜；`--out-dir` 仅批量；`--out-json` 仅单镜；`--write-json/--contact-sheet/--cols` 仅批量。宽高优先级 `--width > spec.width > 1280`、`--height > spec.height > 896`，上限 4096 且乘积 ≤ 16,777,216。`--browser` 或 `PREVIZ_BROWSER` 可指定浏览器；未找到时返回 `browser_unavailable`。
- **与旧 `frustum_preview.py` 的差异**：`--html` 已移除（传入返回 `bad_param`；引擎内置）；参数作用域改为严格报错；输出为框架 JSON 信封（`--human` 中文摘要），进度/警告写 stderr；输出 PNG/JSON 文件命名与字段保持原契约。
- `refs register` 仅登记本机已下载/已安装的 `ai-pose-gallery-zh` 目录，不复制、不下载素材。

## 外部姿势参考库（不随包分发，可自行下载）

插件**不分发**任何外部姿势库素材或索引；只提供本地目录登记与浏览适配器，支持 ComfyUI 姿势参考图库（如 `Goohai-ImageLibrary-Comfyui` 的 `models/GHIL/pose` 目录）或 `ai-pose-gallery-zh` 仓库根目录（两者均为 `data/pose-zh.json` + `thumbs/` + `img/` 布局）。

- 自行获取：从上游 `https://github.com/anhao/ai-pose-gallery-zh` 下载（或使用已安装的 ComfyUI 姿势图库节点，例如 Goohai 加载图库的 `pose` 素材目录），再在「参考姿势」模态登记**绝对路径**（仅本机管理员可登记/移除；CLI 用 `comfyctl previz refs register <dir>`）。
- 功能：按体系/分类/角度筛选与搜索、姿势分组卡片、多角度缩略图、原图灯箱、复制参考信息、**设为 3D 参考底图**（仅当前会话，不写入工程 JSON）。
- 许可与署名：数据与图片版权归原作者 **ギア（@giaaibusi）**，原始站点 `https://ai-pose-gallery.pages.dev/`；中文版由 **Anhao** 维护；Goohai 节点适配与 `wangweihong/ai-pose-gallery-zh` 相关说明见上游 `NOTICE`。**图片、缩略图和原始数据不适用 MIT 许可，不得用于商业用途，再分发/转载/再售以原作者条款为准。** 本插件与上游无隶属或背书关系，仅做本地登记；移除登记不会删除源文件。
- 移植/许可：Frustum 3D 视锥预演基于用户提供的 `frustum_3d_kit_v2` 移植（源包无 LICENSE/作者元数据；原 HTML 注释含 `Inspired by ai-pose-gallery-zh`）；未复制 Tailwind/Lucide/Google Fonts/Selenium 代码或字体。

## 数据与扩展

- **工程**：v4 `{schema_version:4,name,scene}` 完整保存/恢复 UI 状态、颜色、光照、取景与笔触；`validate` 兼容 v3 旧工程（缺省名「导入工程」；恢复 colors/show/light）；v4 保留对象 `id`、`poseLabel`、`hipDropOverride`、`stackOn` 与关节别名。
- **扩展库**：`.state/previz/library.json` 保存自定义姿势/视角/场景与分类；扩展包格式 `previz-pack/1`：

```json
{"format":"previz-pack/1","name":"我的包",
 "categories":{"poses":[{"id":"dance","name":"舞蹈"}],"views":[]},
 "poses":[],"views":[],"scenes":[]}
```

- UI「扩展库」支持预演（`dry_run:true` 默认）、导入、导出用户扩展包与删除自定义条目；场景预设区自动出现新的自定义/内容包场景。内置/legacy ID 不可覆盖或删除；同 ID 自定义覆盖需在接口显式 `update:true`。
- **脚本扩展**：`window.Previz` 提供 `registerModule({id,title,mount})`、`registerProjection(def)`、`applyCatalog(catalog)`、`applyView(view)`；`window.FRUSTUM_API` 保留原 `listProjections/listPoses/getState/resetState/loadScene/compile/renderDataURL/runShot` 并新增 `compileLayout/setCatalog/exportSVG/buildAiCameraPrompt/serializeProject/loadProject`。`engine.js` 是纯引擎（Node 可直接 `require`）。
- 内容包不承载代码；新投影/渲染模式需改 `engine.js` 并登记 `data/*.json`。

## 路由、权限与能力

路由前缀 `/api/previz/v1/`，所有 POST 仅管理员（宿主对非 GET 强制 admin），viewer 只读：

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `status` | 已登录 | 计数、无头浏览器可用性、库/参考库摘要 |
| GET | `catalog` | 已登录 | 内置+用户库合并目录（projections/poses/views/scenes/render_modes/sample_spec） |
| POST | `validate` | admin | 校验归一化 `scene/project/pack`（不落盘） |
| GET | `projects` / `projects/get` | 已登录 | 项目列表/读取 v4 项目 |
| POST | `projects/save` / `projects/delete` | admin | 保存/删除工程 |
| GET | `library/export` | 已登录 | 导出用户扩展包 |
| POST | `library/save` / `library/delete` / `library/import` | admin | 自定义条目/扩展包管理 |
| GET | `refs/galleries` / `refs/groups` / `refs/image` | 已登录 | 外部参考库摘要/分组/安全取图 |
| POST | `refs/register` / `refs/remove` | admin + 本机浏览器 | 登记/移除本地参考库（`local_browser_only`） |

- 能力总线（只读，不加入 Agent 网关 POLICY）：`previz.catalog`、`previz.scene.validate`；参考库路径访问不注册为能力。
- 权限：viewer 可浏览、载入已存工程、载入内置示例、导入参考底图、调整内存场景与客户端导出；需要 POST 的本地导入、保存/删除工程、收藏/删除自定义项、扩展包导入与参考库登记/移除对 viewer 禁用。

## 安全与边界

- 数据/状态位于 `.state/previz/`；项目/库/参考库状态文件与锁均做路径包含性、未解引用符号链接/重解析点校验与原子写。
- `refs/register` 是本插件唯一接收本地路径的 HTTP 路由，仅本机管理员浏览器可用；只保存 canonical 根到内部状态，不回传路径；取图只按索引 item id + 根内解析 + 图片扩展名/大小白名单，不提供任意文件读取。
- 无外部 CDN/字体；页面严格 CSP、零 `innerHTML`；无头 harness 只监听 127.0.0.1 随机端口并带随机 token，浏览器子进程与临时 profile/日志用后清理。
- 旧大型 v3 工程超过新限额（项目/库/包 2 MiB、128 对象、200 笔触/50,000 点等）会被拒绝并提示，请拆分精简。

## 已知限制（试验版）

- 无头渲染需本机有 Chrome/Chromium/Edge；无浏览器时 CLI 返回明确错误，Web 面板仍可用。
- UI 的 MOSS 模态使用 `compileLayout`（原 UI 无诊断语义）；CLI/`FRUSTUM_API.compile` 使用 `compile`（含诊断与 skeleton），消费方需按入口区分。
- 未知 `pose` 在 schema/CLI 校验中被拒绝（原 HTML 静默回退站式）；legacy 短姿势 ID 大小写不敏感；非 16 倍数宽高仅 warning。
- 参考底图与外部参考库登记不随工程导出；参考库源目录移动/换机后需重新登记；真实浏览器像素级视觉与旧版 ComfyUI 未做自动化验收。
