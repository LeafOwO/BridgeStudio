# Bridge Studio 构图预演（previz）联动卡

> 本卡由 Bridge Studio 编写，不是上游 prompt-craft 原文。本框架内置的「构图预演」与技能的 Frustum 3D 视锥同源：27 个投影 ID 与 `references/perspectives-27.md` 一一对应，场景 spec、MOSS 布局与 `moss_draft_skeleton` 为同一契约。

## 何时使用

- 用户提到 3D 视锥、透视投影、机位/焦段/仰俯/滚转、构图预演、MOSS Layout、空间层级、前景遮挡或 `moss_draft_skeleton`。
- 技能 `SKILL.md` 要求「Tier A 已视觉验收 3d.png」或 `--frustum <layout.json>` 证明时，本框架用构图预演导出，不运行 `scripts/frustum_preview.py`（未随包分发），也不要声称运行过脚本。

## 入口

- 界面：「创作中心 → 构图」直接嵌入预演，可切页保存并「提取镜头 / 转区域」；独立页 `/plugin/previz/`。
- CLI（本机服务根目录）：
  - `comfyctl previz catalog --kind projections` 查看 27 投影 ID、名称、默认 FOV 与 `cue`。
  - `comfyctl previz catalog --kind catalog` 查看内置姿势/视角/场景与 `sample_spec`。
  - `comfyctl previz validate scene_3d.json --kind scene` 先校验场景。
  - `comfyctl previz render --spec scene_3d.json --out 3d.png --out-json layout.json --width 1024 --height 1536 --mode standard` 导出预演 PNG 与布局 JSON。
- 无头渲染需本机 Chrome/Chromium/Edge；不可用时提示用户在构图预演页面手动导出，不要伪造渲染结果。

## 场景 spec 兼容口径

- 相机/场景字段同 `frustum_preview.py`：`width`、`height`、`projA`（取 `perspectives-27.md` 的 ID，可加 `projB`/`blendEnabled`/`blendWeight`）、`fov`、`yaw`、`pitch`、`roll`、`camMode`、`freeCamPos`、`lookAt`、`light`、`objects`。
- 对象支持 `human`、`box`、`plane`、`frame`；可写 `x/y/z`、`sx/sy/sz`、`rotX/rotY/rotZ`、`scale`、`snapGround`、`stackOn`。
- 人偶姿势用本框架姿势 ID：`lib_*`（如 `lib_stand`、`lib_casual`、`lib_sit`、`lib_sidefloor`、`lib_walk`、`lib_sprint`、`lib_leap`、`lib_lean`、`lib_lookback`）或短 ID `stand/walk/run/sit/wave/ledge/lean/jump/hero_land`。上游 `frustum_preview.py` 的 `pose_preset` 名（如 `standing_relaxed`、`seated_floor`）会被本框架校验拒绝，请换成上面的语义近似姿势或省略。
- 完整示例可用 `comfyctl previz catalog --kind catalog` 读取 `sample_spec`，或看 `plugins/previz/data/sample_spec.json`。

## 导出物与提示词写法

- `layout.json` 含 `camera`（`projection`、`equiv_focal_mm`、`pitch_deg`、`roll_deg`、`horizon_y_ratio`、`distortion_cue`、`pitch_constraints`）、`objects`、`spatial_relations`、`topology_warnings`、`moss_draft_skeleton`（16px 对齐 abs xyxy）、`rendered_png`、`rendered_png_bytes`、`verification`（`png_sha256` 为 PNG 的 SHA-256 前 16 位，`skeleton_hash`、`items_signature`）。`generator` 是本框架的 `bridge-studio-previz/1.0.0`，不是 `frustum_preview.py`。
- 写提示词时用投影 ID 在 `perspectives-27.md` 中同行的「可见几何形变描述词」，可配合 `camera.distortion_cue` 与 `camera.projection` 校准；不要只写焦段数字或 `N-head`。
- `moss_draft_skeleton` 可直接作为 MOSS Spatial 草稿，也可经创作中心「区域」导入（`moss_draft_skeleton` 或居中 yxyx）；需要 16px 画幅档位时以 `moss-layout.md` 为准。
- 审图与止损遵守 `critique-and-rules.md`；`topology_warnings` 里有 `BYSTANDER_CAMERA_WARN`、`FLOATING_PROP_WARN` 等诊断时，先在预演里调机位或支撑，再写词。
