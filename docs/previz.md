# 构图预演 · 从 3D 场景到 MOSS 布局（试验版）

从「创作中心 → 构图」进入可直接把镜头和区域带回当前页。单独调整机位、管理工程或批量导出时打开「构图预演（试验版）」。首次练习可保留默认人偶，调整一项机位并导出一张预览图。

## 从预演直接生图

1. 在「工作流工具台 → 专属控制台」选好工作流和分支，点「构图预演」。摆好镜头后点「发送到工作流」。从「导出预览图」或「MOSS 编译」发起时，面板会预选对应的输出。
2. 按需勾选透视参考图、深度图、线稿、法线图、编号框截图、BBox 布局和镜头提示词。多个候选用下拉框选节点，每个图片输入接收一张图。带预处理器的输入接收透视参考图。标有「请核对类型」的输入由你确认用途。
3. 使用 BBox 时，核对全局描述和每个区域的类型、描述及画面文字。内置 MOSS 文生图支持把框转成正向词，布局节点按各自格式填入。勾选「同步分辨率」可同时写入出图宽高，或写入比例和百万像素，由工作流按倍数对齐。默认沿用节点尺寸。
4. 点「发送并生图」，完成后点顶栏的「查看结果」。在工具台的构图标签里继续调机位，可点「一键生图」复用上次选择。只想改草稿时点「仅填入」，可以回到专属控制台点「撤回构图」。

## 摆好并导出一个镜头

1. **搭建 3D 场景**：打开「构图预演（试验版）」。选择画幅/投影（27 种）、相机（FOV/Yaw/Pitch/Roll 或自由机位）、主光源；添加人偶/方块/平面（或点击场景预设）；选择姿势库或打开「自由摆姿」调关节；需要时添加 2D 排版框、参考底图或手绘透视草图。
2. **检查画面**：旋转/推拉观察构图，使用右上指南针与 G/R/S 三轴手柄摆物体；需要参考图库时点「参考姿势」登记你自行下载的 `ai-pose-gallery-zh` 或 ComfyUI `models/GHIL/pose` 目录，浏览并「设为 3D 参考底图」。
3. **导出预演**：点「导出预览图」下载 PNG（标准/Depth/Lineart/Normal、透明背景可选）、SVG 透视线或复制 AI 镜头构图提示词；点「MOSS 编译」复制/下载 MOSS Layout JSON 与编号 BBox 截图。
4. **写提示词**：按下方说明把 MOSS JSON 的机位、遮挡、接触、光影与警告转成自然语言；`topology_warnings` 非空时先调整场景重跑。

## 复用场景文件和批量渲染

场景 JSON 支持 `width`/`height`、`projA`/`projB`、`blendEnabled`/`blendWeight`、`fov`、`yaw`/`pitch`/`roll`、`camMode`/`camDist`/`orbitTarget`/`freeCamPos`、`light`（`clockDeg/elevDeg/shape/intensity/hardness/color_temp`）、`show`、`objects`（`human/box/plane/frame`，支持 `pose`、`joints`、`height_cm`、`scale`、`rotY`、`snapGround`、`stackOn`）、`layout2dBoxes`、`lookAt`。

在应用根用随包场景渲染标准图、深度图并导出布局 JSON。开始前确认输出文件名可用。

```powershell
.\bin\comfyctl.cmd previz render --spec plugins/previz/data/sample_spec.json --out preview.png --out-json layout.json --modes standard,depth
```

多镜头渲染前先准备三个场景文件，将下方文件名替换成实际场景名。

```powershell
.\bin\comfyctl.cmd previz render --batch shot1.json shot2.json shot3.json --out-dir out --write-json --contact-sheet sheet.png --cols 3
```

- 需要本机 Chrome/Chromium/Edge；可用 `--browser` 或环境变量 `PREVIZ_BROWSER` 指定。
- 与旧脚本差异：`--html` 不再支持（会明确报错）；`--spec` 与 `--batch` 互斥；`--out` 仅单镜、`--out-dir` 仅批量；标准输出是 JSON 信封（加 `--human` 看摘要），进度/警告写 stderr。
- 外部参考库：`.\bin\comfyctl.cmd previz refs register <绝对路径>` / `refs list` / `refs remove <id>`；插件不附带素材，需自行下载。

## 如何把 MOSS 布局写进提示词

- **机位与透视**：读取 `camera.projection`、`equiv_focal_mm`、`height_m`、`pitch_deg`、`roll_deg`、`horizon_y_ratio`、`center_pole`、`has_circular_mask`、`distortion_cue`、`pitch_constraints`。若含 `forbid_ceiling_fixtures`（大俯拍），避免描述天花板灯具；若含 `require_upper_sky_or_roofline`（大仰拍），让上半幅由天空/屋顶线主导、前景贴地物压成底边侧影；`has_circular_mask:true` 时明确写出哑光黑边遮罩形状（圆框/椭圆框/尖顶纺锤/双圆加中间黑竖条）。
- **人物与肢体**：`objects[].bbox_yxyx` 与 `head_bbox_yxyx` 用绝对像素 yxyx；`moss_draft_skeleton.items` 为 16px 对齐的 `bbox=[x1,y1,x2,y2]` 与居中 `compiled_yxyx_centralized`。`limb_anchors.landmarks` 的 `visible` 可正面描述，`clipped_*` 不要强写全身完整，`occluded_by:<label>` 顺势写被该物体遮挡。
- **空间关系**：`spatial_relations` 的 `rests_on` 要写坐实/贴合支撑面；`in_front_of`/`behind`/`beside` 与 `overlaps_2d` 用于交代前后层次；若提示词说手扶/手持道具，必须确认该道具与人物 `overlaps_2d:true`（否则先调近 3D 位置再渲染）。
- **主光与投影**：按 `light.clock`、`light_role`、`shape`/`intensity`/`hardness`/`color_temp` 与 `cast_shadow.toward_clock`、`length_ratio`、`edge` 写光影方向/影长/软硬；`overcast_diffused` 写漫射柔影。
- **2D 排版与诊断**：`layout_boxes` 给 `label/kind/layer/bbox_yxyx`；`moss_draft_skeleton.items` 中文字占位项含 `text`（来自排版框 label）。`compile` 返回 `topology_warnings`（含高度倒挂、头身比异常、横向桌沿、人物过小、头部遮挡；无头命令行还会追加旁观者安全机位与悬空道具警告），要求清空后再定稿。

## 修正常见的构图偏差

- 广角/鱼眼/仰拍时，天空附近**不要**写 `poles`、`zenith`、`fisheye arc` 等抽象几何词，否则模型可能画出青白同心辅助线；改写云层/建筑/铁丝网等具体实体的弯曲形态。
- 室内强直线场景（厨房、教室、图书馆、走廊）要对抗直线先验：把弯曲落到具体家具与结构上（外凸直角书架、弧形抽油烟机、横平竖弯的花架、2D 正立面工作台、沙漏状内凹钢架与天窗格栅）。
- 非对称双臂必须显式绑定：`right arm (viewer's left)` 与 `left arm (viewer's right)` 分别写屈肘与落点，避免糊在一起或长出第三只手。
- 贴地大仰拍（`pitch >= 20°`）时前景不要摆/写敞开摊地的大物件，否则模型会为了拍全而自动抬高机位；把前景道具压成底边侧影以保住低地平线。
- 有黑边遮罩的投影（正交球面、托比、艾托夫、哈默、正弦、摩尔魏特、双半球 180°）要在提示词里明确写出黑色遮罩形状。

## 27 种投影速查

- 直线/广角：`rect_1pt`、`rect_2pt`、`rect_3pt`、`pannini`、`pannini_arch`
- 鱼眼/球面：`stereographic`、`equidistant`、`equisolid`、`ortho_sphere`、`thoby`、`six_point`、`tiny_planet`
- 柱面/全景：`cyl_h`、`cyl_v`、`equirect`、`mercator`、`lambert_cyl`、`miller`
- 伪柱面/艺术：`aitoff`、`hammer`、`sinusoidal`、`mollweide`、`dual_fisheye`
- 平行/畸变：`axon_iso`、`oblique`、`barrel`、`pincushion`

`axon_iso`/`oblique` 推荐窄 FOV（约 26°～80°）以逼近正交/斜投影；`dual_fisheye` 用高 FOV（约 315°）并配合 `lookAt`/`freeCamPos` 让前后景落入左右圆。

## 外部姿势参考库注意事项

- 插件不附带任何姿势图库素材或索引。你需要自行从上游 `https://github.com/anhao/ai-pose-gallery-zh` 下载，或使用本机 ComfyUI 的姿势图库节点（例如 Goohai 加载图库的 `models/GHIL/pose` 目录）。
- 在「参考姿势」对话框输入**绝对路径**登记（仅本机管理员；CLI 用 `.\bin\comfyctl.cmd previz refs register <路径>`）；登记只记录路径，不复制文件；移除登记不删源。
- 原图/缩略图/原始数据的版权归原作者 ギア（@giaaibusi，`https://ai-pose-gallery.pages.dev/`），中文版由 Anhao 维护；**非商业使用，再分发/转载/再售以原作者条款为准**。本插件与上游无隶属或背书关系。
- 当前版本参考库仅做浏览、复制参考信息与设为 3D 参考底图（仅当前会话），不写入工程 JSON，也不把 2D 参考图自动转成 3D 关节角度。

[工程格式、CLI 参数和接口权限](../plugins/previz/README.md) · [创作中心的区域与分镜](../plugins/creative_studio/README.md)
