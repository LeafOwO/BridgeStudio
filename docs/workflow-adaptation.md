# 给 AI 的工作流适配与优化指南

本页面向需要维护、改造或新增 Bridge Studio 工作流的本地 AI 助手。目标是把现有 ComfyUI 工作流（UI 画布 JSON 或 API JSON）改成**能在 Bridge Studio 里稳定预检、提交和复现**的工作流，并优先保证**第三方节点兼容性**。当前项目只为 ComfyUI 核心节点和少量常见节点提供了完整字段适配，不能假设用户安装了任何第三方节点包。

## 先说结论：什么算适配好的基础工作流

- 只使用 ComfyUI 自带核心节点：`UNETLoader`、`CLIPLoader`、`VAELoader`、`CLIPTextEncode`、`EmptyLatentImage`、`EmptyFlux2LatentImage`、`KSampler`、`VAEDecode`、`SaveImage`、`ModelSamplingAuraFlow`、`SkipLayerGuidanceDiTSimple`、`ConditioningZeroOut` 等。
- 版本提示：内置 `moss` / `anima` / `krea2` 使用的 `EmptyFlux2LatentImage`、`SkipLayerGuidanceDiTSimple`、`ConditioningZeroOut` 以及 `CLIPLoader` 的 `moss_image` / `krea2` 类型依赖较新的 ComfyUI 核心。本次实测验证环境为 ComfyUI 0.42.0；较旧版本预检可能报 `missing_node_type` / `bad_option`，这表示目标 ComfyUI 版本不支持该核心节点或选项，不代表图连接写错——请先升级目标 ComfyUI，或改用该版本核心支持的等价节点。
- 不依赖 Lora 管理器、rgthree、easy-use、翻译/LLM 优化节点、开关旁路器、专属布局节点或作者的私人插件。
- 提示词、模型、尺寸、采样参数、种子和保存前缀都映射成 `fields`，能在创作台直接改，默认值与 ComfyUI 官方模板/蓝图一致。
- 图是完整 API 格式：所有连线都指向存在的节点；没有 Note、MarkdownNote、UI-only 节点、被 mute 的节点或失效连线。
- 不写个人绝对路径、私人用户名、只在本机存在的 LoRA 文件名或私人模型名；模型名使用 ComfyUI 官方模板里的文件名，字段带 `lookup` 让界面按用户实际 ComfyUI 列出可选项。

## 工作流在 Bridge Studio 里由什么组成

- **描述文件** `workflows/<id>.json`：`id`、`name`、`description`、`api_file`、`prompt_slot`、`fields`、`defaults`、`checkpoint_hint` 等；可选 `api_variants` + `variant_field` + `default_variant` 表示多模式图，`api_file` 为默认图。
- **图形文件** `<id>.api.json`：ComfyUI **API 格式**，顶层是 `{"节点id": {"class_type": "...", "inputs": {...}}}`；多模式时另有 `api_variants` 指向的图形文件（命名如 `<id>.moss.api.json`，`load_all` 会自动跳过 `.api.` 文件不当作工作流描述）。
- **字段扩展属性（0.21.5+）**：`section` 面板分组、`choices: [{value,label}]` 带标签下拉、`hidden` 不显示、`advanced` 收进高级折叠、`variants: [...]` 只在对应模式生效、`targets: {模式: {node,input}}` 同一字段在不同模式写入不同节点、`virtual: true` 仅本地选路不写图（如 `run_mode`）。
- **目录优先级**：`workflows/_builtin/`（随包发布，升级会覆盖） < `workflows/`（用户层） < `workflows/custom/`（自定义覆盖层，优先级最高）。想改内置工作流时复制到 `custom/` 并保持同名 `id`，不要直接改 `_builtin` 里的文件。
- 内置工作流位于 `workflows/_builtin/`，当前随包提供 `moss`、`anima`、`krea2` 三个核心节点最小文生图工作流，以及 `mimi_moss_k2`（MIMI · MOSS+K2 日用整理版，去除个人 LoRA 信息，依赖 ComfyUI-KJNodes / ComfyUI-Easy-Use 并留下载地址）与 `mimi_moss_k2_native`（同功能全 ComfyUI 原生节点版，零自定义节点依赖）；设置向导和本机扫描会把它们作为「框架基础工作流」一并列出。

## 节点兼容目录与多模式工作流（0.21.5+）

- **节点兼容目录** `py/agentbridge/node_catalog.py` 随框架发布：登记第三方/前端/工具节点的来源包、`frontend`（不进入 API 图）、`hidden`（不当自动字段）、`output`（输出根）、`open_inputs` / `dynamic_inputs`（预检允许的动态输入）、`passthrough`（分析穿透）与 `zeroed`（条件置零）。目前已登记 MIMI 工作流涉及的 rgthree（Fast Groups Bypasser/Muter、Any Switch、Power Lora Loader、Image Comparer）、Easy-Use（anythingIndexSwitch、blocker、cleanGpuUsed）、ImpactInt、LoraManager、JoinStringMulti、ResolutionSelector、VRAMCleanup、SESQUI 等；新增第三方节点类型时优先在目录补充一条，而不是在各模块散落类名判断。
- **前端分组节点**：`Fast Groups Bypasser/Muter (rgthree)` 只控制画布上其他节点的 bypass/mute，转换时跳过；`resolve_link` 对 bypass 节点做同类型输入透传。导入前请在 ComfyUI 中把分组开关切到目标状态，转换结果反映当前状态。
- **输出可达性剪枝**：转换先从 `SaveImage`/`PreviewImage` 等输出节点反向收集可达节点，再生成 API 图；画布上孤立或被前端分组静音的辅助节点不会混入，也不会因其断链阻断导入。
- **分析器字段推断**：穿透 `ConditioningZeroOut`/`ConditioningCombine`/`VRAMCleanup`/`easy blocker` 等节点；经过 `ConditioningZeroOut` 的负向词标记 `zeroed` 并隐藏（不生成 `negative` 字段）；识别 `ResolutionSelector`（`aspect_ratio`/`megapixels`/`multiple`）、多采样阶段（`moss_`/`k2_` 前缀）、UNet/CLIP/VAE 加载器、保存前缀、门开关与活跃 LoRA 栈字段；被旁路/静音或内部编号节点写入 `prompts.hidden` 供面板统计。
- **多模式图**：`mimi_moss_k2` 与 `mimi_moss_k2_native` 都有 `dual`（双采）/`moss`（MOSS 单采）/`k2`（K2 单采）三张图，由虚拟字段 `run_mode` 选择；字段用 `variants` + `targets` 在不同模式指向对应采样器（如 `moss_steps` 双采指向节点 16、单采指向节点 555）。运行时 `registry.load_graph(spec, params)` 按所选变体加载图，`apply_values` 跳过非当前模式的默认值并拒绝显式传入的非当前模式字段。批量与工具台运行同样按变体加载。
- **内置 MIMI 的两份规范版**：`mimi_moss_k2` 保留 ComfyUI-KJNodes 的 `JoinStringMulti` 与 ComfyUI-Easy-Use 的 `easy cleanGpuUsed` / `easy blocker` 保存门，描述与 `custom_nodes` 中附带下载地址（https://github.com/kijai/ComfyUI-KJNodes 、https://github.com/yolain/ComfyUI-Easy-Use ）；`mimi_moss_k2_native` 去掉全部自定义节点（`StringConcatenate` 替换提示词拼接、直接保存、无显存清理门），只使用 `nodes` / `comfy_extras` 核心节点。两份都不含任何个人 LoRA 名称、权重或触发词。
- **验证要点**：对每个模式分别用 `comfyctl wf validate mimi_moss_k2 --params-file params.json` 与 `mimi_moss_k2_native`（`params.json` 带 `"run_mode": "dual|moss|k2"`）预检；检查 `comfyctl wf show <id>` 的字段与默认值；用工具台导入原始 UI 工作流时确认缺失类为 0、可调字段表与隐藏计数符合预期。

## 第一步：识别输入格式与节点依赖

1. 看 JSON 顶层：有 `nodes`/`links`/`definitions` 的是 **UI 画布格式**；键是节点 id、值是 `class_type` 的是 **API 格式**。
2. 统计所有 `class_type`（UI 格式先展开 `definitions.subgraphs`，并去掉 `mode=4` 的 bypass 节点与纯便签节点）。
3. 判断每个类是否核心节点：
   - 核心节点定义在 ComfyUI 的 `nodes.py` / `comfy_extras/` 中，UI JSON 里通常有 `properties.cnr_id == "comfy-core"`。
   - `/object_info/<Class>` 只能说明**本机已安装**，不能说明它是核心节点：本机可能正好装了第三方包。
   - 不要用猜测或“看起来像核心节点”来判断；不确定时查节点源文件或官方模板。
4. 列出所有第三方节点依赖。**如果核心链路中出现第三方节点，优先替换掉**；确实不能替换的，不要伪装成通用基础工作流，应单独拆成高级工作流，并在 `description` 中明确写出依赖的节点包。

## 第三方节点兼容性处理（本工程最大难点）

本工程没有为大量第三方节点做统一适配。第三方节点即使能在某台机器上预检，也不代表普通用户装好了同名包；节点名字或版本变化也会让工作流直接失效。推荐按下面三类处理：

| 情况 | 典型节点/来源 | 处理方式 | 注意 |
|---|---|---|---|
| 可替换为字面量或核心节点 | SeedNode、rgthree `Seed (rgthree)`、`PrimitiveStringMultiline`、`PrimitiveBoolean`、`Text Multiline`、`Int`、`PrimitiveInt`、`PrimitiveFloat` | 删除节点，把值写进下游节点的输入，或映射成 `seed`/`text`/`int`/`float` 字段 | 原来被连线占用的输入要先解除连线；不要让字段去覆盖一个仍被连线绑定的输入 |
| 可折叠为字段 | `ResolutionSelector`、`ComfyMathExpression`、`JoinStringMulti`、`StringConcatenate`、质量前缀拼接 | 直接改成 `width`/`height`（16 的倍数）或把前缀并入正向提示词字段；需要单独控制时拆成独立 `text` 字段 | 折叠后检查默认值是否与原始表达式结果一致 |
| 可选中单一分支 | `Fast Groups Bypasser`、`Switch any`、`ComfySwitchNode`、`BooleanBasic`、`rgthree Context`、`Context Big` | 直接按启用的分支重连；bypass/静音节点删除；Context 的内容直接接到下游输入 | 不要保留“开关节点”作为可选功能；分支必须只剩实际生效的那条 |
| LoRA 栈 | `Lora Loader (LoraManager)`、各类 `*Lora*` 第三方加载器 | 基础工作流**不放 LoRA**；如需可选 LoRA，使用核心 `LoraLoader`/`LoraLoaderModelOnly` 链，或在 `fields` 中声明 `type: "loras"` 并确认落点可安全覆盖 | `loras` 字段会写入数组或触发原生加载链重建；多个 LoRA 节点、复杂权重或第三方前端节点不要硬套 |
| 只负责 UI/展示 | `PreviewImage`、`Image Comparer`、`PreviewAny`、`Note`、`MarkdownNote`、`BilingualPromptInspector`、翻译节点 | 直接删除；保留核心 `SaveImage` | `PreviewImage` 不算核心输出；预览会由任务输出与 `/api/job/file` 或 `SaveImage` 兜底处理 |
| LLM / 翻译 / 随机提示词节点 | `llama_cpp_*`、`TextGenerate`、`AnimaV5RandomPrompt`、`BilingualPromptInspector` | 删除；正向提示词改为创作台输入 | 不要在基础工作流里调用模型或外部服务；提示词增强交给用户/AI 在提交前完成 |
| 性能/显存/加速补丁 | `VRAMCleanup`、`cleanGpuUsed`、`easy cleanGpuUsed`、`Spectrum`、`TeaCache`、SageAttention/加速器节点、`XB_*` | 基础工作流删除；这些是硬件/环境相关优化 | 需要极限优化时另建高级工作流并标明硬件前提 |
| 专用业务节点 | MOSS 布局/编辑器节点、Anima Wardrobe/人物规则节点、ControlNet/姿势/参考图特殊节点、视频合成包（VHS 等） | 不要塞进基础文生图；核心能力支持的参考图/视频字段才保留 | 只能作为明确依赖第三方或有输入素材要求的高级工作流；预检失败时不要反复重试，先列缺失节点 |

统一规则：

- **不得把“本机已安装”当成“可以随包发布”**。内置/默认工作流必须只依赖核心节点。
- **不得静默替换语义**。替换第三方节点后，在改动说明里写清楚丢失或改变了什么能力（例如自动提示词增强、布局控制、随机种子共享）。
- 如果用户明确要求保留某个第三方节点，把它隔离到 `workflows/custom/` 的独立工作流里，先检查目标 ComfyUI 是否安装了该节点包、类名与输入是否一致，再预检；不要把这种依赖扩散到 `_builtin`。

## 改造现有工作流的推荐步骤

1. **保存基线**：先把原始工作流另存一份；不要直接改用户正在用的 ComfyUI 画布文件。
2. **清理执行图**：去掉 Note/MarkdownNote、被 bypass（`mode=4`）或被 mute 的节点、只做展示的节点和断开的连线；把只剩一个上游输入的 Reroute/Context 直接连过去。
3. **列出核心链路**：从采样器往回追 positive、negative、latent、model 四个输入，从采样器往前追 VAE 解码与保存节点；只保留这条链路需要的节点。
4. **替换第三方节点**：按上表逐类处理，记录替换前后的语义变化。不要把整张复杂画布原样搬进 API 图。
5. **重建 API 图**：使用清晰稳定的节点 id；同一输入不要同时被连线和一个 `fields` 字段控制；如果字段目标节点的输入当前是连线，先把连线改造成字面量或换到真正持有字面量的上游节点。
6. **对齐官方设置**：
   - 模型文件名、CLIP 类型、采样器、调度器、步数、CFG、SLG/模型采样参数、默认分辨率、默认反向提示词都以 ComfyUI 当前官方模板/蓝图为准；不要凭经验改参数或加入私人配方。
   - 基础工作流不拼额外 LoRA、不接放大/二采链、不接 LLM 优化链；这些另开高级工作流。
   - 本仓库三个内置工作流的官方基线见下文。
7. **写 fields 与 defaults**：
   - `prompt_slot` 必须指向 `fields` 中一个 `textarea` 字段（通常是 `positive`）。
   - 字段 `key` 只能字母/数字/下划线且不能以数字开头（正则 `^[A-Za-z_][A-Za-z0-9_]*$`）；每个字段的 `node` 和 `input` 必须真实存在，且该输入是字面量而不是被连线绑定。
   - 模型下拉使用 `type: "select"` + `lookup: [节点id, 输入名]`；界面会向 ComfyUI 查询实际可选项。
   - `width`/`height` 用 `type: "int"`、`step: 16`；`steps`/`cfg`/`sampler`/`scheduler`/`seed`/`batch` 的默认值与官方一致；`seed` 用 `type: "seed"`。
   - `defaults` 里不要残留未在 `fields` 中声明的键；不要在 `hint`/`description` 写本机绝对路径。
8. **验证**（按顺序）：
   - 本地解析：`json.loads` 检查两个文件，确认 `id` 与描述文件名一致、`api_file` 存在、无重复 `fields.key`。
   - 结构校验：遍历 `fields` 检查节点/输入存在；遍历 API 图确认所有连线指向存在的节点。
   - 真机预检：启动 ComfyUI 后用 `comfyctl wf show <id>` 看下拉选项是否拉取，再用 `--params-file` 提交参数文件预检（Windows cmd.exe 与 PowerShell 通用，避免单引号 JSON 在 cmd 失效）：
     ```powershell
     # PowerShell（或直接手写 params.json）
     Set-Content -Encoding utf8 params.json '{"positive":"smoke test"}'
     comfyctl wf validate <id> --params-file params.json
     ```
     模型名与用户本机不同时，在 `params.json` 里换成用户实际模型名再验证；必须解决全部 `bad_option`/`missing_*` 错误。PowerShell 也可用单引号内联 `--json-params '{"positive":"smoke test"}'`，但 `cmd.exe` 不支持这种写法，统一用 `--params-file` 最稳。
   - 小图实跑：在授权且资源允许时，用较小分辨率、较低步数提交一次确认能产出结果；记录未执行项，不要声称未实际运行的验证已通过。
   - 若改动随包内置工作流，同步 `tests/test_builtin_workflows.py` 的 id/核心节点集合/默认值断言，运行 `tools/source_release.py --check` 与离线回归；不要在包内留下个人路径或私人模型文件。

## 本仓库内置基础工作流的官方基线

以下参数取自 ComfyUI 当前官方模板/蓝图；修改基础工作流前先对照官方模板，不要随意偏移。

| id | 模型（官方文件名） | 采样设置 | 结构备注 |
|---|---|---|---|
| `moss` | `diffusion_models/moss_image_sft_int8_convrot.safetensors`；`text_encoders/qwen3.5_9b_w4a8_gptq.safetensors`（`moss_image`）；`vae/flux2-vae_small.safetensors` | `steps=25`、`cfg=2.5`、`er_sde`、`simple`、`denoise=1`；SLG `single_layers="22"`、`start=0`、`end=0.5`；1024×1024、batch 1 | `EmptyFlux2LatentImage` + `SkipLayerGuidanceDiTSimple`；正常推荐分辨率倍数为 16；官方更慢档为 50 步 / CFG 3 / euler |
| `anima` | `diffusion_models/anima-base-v1.0.safetensors`；`text_encoders/qwen_3_06b_base.safetensors`（`stable_diffusion`）；`vae/qwen_image_vae.safetensors` | `steps=30`、`cfg=4`、`er_sde`、`simple`、`denoise=1`；1024×1024、batch 1 | `EmptyLatentImage` + 双 `CLIPTextEncode`；负向默认质量词来自官方蓝图 |
| `krea2` | `diffusion_models/krea2_turbo_fp8_scaled.safetensors`；`text_encoders/qwen3vl_4b_fp8_scaled.safetensors`（`krea2`）；`vae/qwen_image_vae.safetensors` | `steps=8`、`cfg=1`、`euler`、`simple`、`denoise=1`；1024×1024、batch 1 | `EmptyLatentImage`；负向经 `ConditioningZeroOut` 复用正向条件（Turbo 不需要负向提示词）；蓝图里的可选 LoRA/提示词增强不进入基础版 |

模型文件名不同（例如本机使用 int8 版本或子目录放置）时：不要改内置默认值去迁就一台机器；在创作台对应模型下拉中选实际文件即可，或在 `workflows/custom/` 复制一份单独改默认值并注释清楚。

## fields / defaults 常见错误清单

- **字段指向被连线占用的输入**：例如 seed 原本从 SeedNode 连线进来，却把 `seed` 字段指向 KSampler 的 `seed`；应先把连线改为字面量，再让字段写它。
- **把非 `CLIPTextEncode.text` 字段当作 prompt_slot**：模型收到的是组合后的字符串，预检能过但画面不跟随提示词；检查采样器 positive 实际连到的文本编码器。
- **`prompt_slot` 不在 `fields` 中**：保存/提交会失败。
- **`defaults` 键不在 `fields` 中**：详情接口不会显示，加载校验可能报错；清理残留键。
- **使用私人模型/私人 LoRA 名**：发行审计会拦个人路径；模型名也应使用官方名，字体/文件名不要带本机盘符。
- **把 UI-only 节点留在 API 图**：会被当作真实节点提交而报 `missing_node_type`。
- **把 `mode=4` bypass 当成删除**：有些工作流的加速链靠 bypass 关闭；转换 API 时应真正做到不提交这些节点，同时保证主链路完整。
- **忽略 `object_info` 的链接输入**：例如 `ResolutionSelector` 输出连到 `EmptyLatentImage.width/height`；如果去掉第三方节点，需把 `width/height` 改成字面量字段，否则会留下悬空引用。

## 给 AI 的执行模板（可直接照抄改写）

1. 读取原始 JSON，打印顶层键、`class_type` 频次、每个节点的 mode 与连线关系。
2. 对每个非核心 `class_type` 输出一行：`类名 → 处理（替换/折叠/删除/保留并隔离）→ 语义影响`。
3. 产出/修改 `workflows/custom/<id>.json` 与 `<id>.api.json`（或在仓库内改 `workflows/_builtin/` 对应两个文件）。
4. 检查：`fields` 每个节点/输入存在且是字面量；`prompt_slot` 在字段表；`defaults` 是字段表子集；没有私人路径/模型；所有类属于核心节点（或已声明为隔离的高级工作流）。
5. 预检：把参数写入 `params.json` 后运行 `comfyctl wf validate <id> --params-file params.json`（Windows cmd/PowerShell 通用）；报告实际输出、未执行的步骤（例如未实跑生成）和残留的第三方依赖。
6. 若内置工作流有变更，更新 `tests/test_builtin_workflows.py`、`docs/quickstart.md`/`docs/user.md` 与 `CHANGELOG.md`，重建离线手册并运行相关回归。
