# Bridge Studio

**面向 ComfyUI 的本地创作工作台**　·　0.21.8 B+ · UI3.3 发布候选版　·　Python 3.10+　·　MIT

在同一页写提示词、摆镜头、拆分镜，再把选好的页面送到 ComfyUI。你可以从一张旧图开始，也可以先离线把整部作品的画面和对白排好。

[快速开始](#快速开始)　·　[创作中心](plugins/creative_studio/README.md)　·　[下载已发布版本](https://github.com/LeafOwO/BridgeStudio/releases)　·　[插件开发](docs/plugin-dev.md)　·　[更新记录](CHANGELOG.md)

![创作中心的夜班列车示例。左侧为系列与设定，中间编辑分段提示词，右侧为 AI 助手。](docs/images/studio.png)

> **第一次使用**　想体验图中的创作中心，请使用包含 `plugins/creative_studio` 的源码。Releases 中较早的安装包可能还没有这个入口。没有 ComfyUI 也可以先试写词、构图和排版。

## UI3.3 使用要点

- **工作流与 LoRA**　把 ComfyUI 画布或 API 格式的 JSON 拖入出图参数页。画布转换需要正在运行的 ComfyUI。出图参数的「提示词正文」集中显示主提示词、质量前缀和其他可识别的文本段。按节点编号核对落点。旧的自定义工作流需要用新名称重新导入，或在字段编辑器中重新推断并检查映射。模型权重与 CLIP 权重可以分别调整，多个模型共用文本编码器时，自动插入的 LoRA 只调整模型。修改本次出图参数不会改写原始工作流。
- **图库**　按文件夹浏览，可将两张图片拖线对比。选择静态图片并开启「分享无数据原图」，可生成去元数据 PNG 副本。分享列表位于数据目录下的 `.state/gallery/Share`。输出保留像素尺寸，重新编码可能改变色彩或部分像素，不清除画面水印，也不保证消除所有隐写信息。
- **画师与图鉴**　在「素材 → 画师与图鉴 → Anima 在线标签库」点击「下载并合并」，按需从 Hugging Face 获取约 30 MiB 的社区英文标签库。完成后在「全库搜索」查找画师、角色、作品和通用标签，也能继续使用本地译文与独立的衣橱预设。详见[来源与离线导入](plugins/tag_library/README.md)。
- **桌面与网页**　Windows 解压后双击 `Bridge Studio.exe`，点 X 收入托盘。桌面软件渲染可用 `--cpu`。单独启动网页后台用 `--start`，托盘点击会打开浏览器。在设置的维护页或托盘中可退出服务。CPU 渲染偏好与 ComfyUI 推理设备相互独立。

## 一组画面怎样完成

### 01　从一份能反复修改的文稿开始

把「夜班列车」拆成候车、进站、启程三页。把所有镜头都要遵守的色调写进系列画风，把人物和背景分成不同段落。锁定人物外貌后，可以让助手逐段润色环境，保留喜欢的版本。

- **同一份资料库**　搜索提示词、画风和预设，查看来源后插入文稿。角色可以保留多套服装，参考图由你选择。
- **逐条确认**　AI 修订会展示原文与建议。已经锁定或在等待回复时改过的内容受到保护。
- **随时回看**　自动保存版本。回到早先的稿件继续写时，旧分支仍可查看。

### 02　把镜头带回正在写的这一页

在创作中心点「构图」就能调整透视、机位、人偶和光源。点「提取镜头」把镜头描述写回正文，点「转区域」把物体投影变成可编辑框。每一页单独保存自己的场景。

![构图预演嵌入创作中心，保留三页作品的页签、相机工具和区域转换入口。](docs/images/composition.png)

区域支持矩形、椭圆、多边形、文字和角色。导出 MOSS 布局时按目标格式生成居中坐标，椭圆和多边形采用外接框并保留形状描述。请核对工作流分辨率与布局格式。

### 03　整页排版，或逐格出图

选择分格模板，给每格安排景别、动作和台词。锁住已经满意的格子，再调整其他镜头。可以导出 PNG 参考稿，也可以把每一格转成独立页面。

![夜班列车的四格分镜，示例包含站姿、跑步、坐姿和挥手。](docs/images/storyboard.png)

用底部「工作流」选择工作流和 LoRA，回填当前草稿或确认选页提交。任务中心负责队列、预览、取消与重跑，创作中心按页保存提交时的文稿、参数和任务编号。

## 工具在哪里

侧栏按用途收纳，搜索可直接定位工具。各插件仍可在设置中独立管理，原有深链接保留。

| 入口 | 常用操作 |
| --- | --- |
| 创作 | 在创作中心写词、构图、排区域、拆分镜、看图反推，或打开出图参数 |
| 工作流 | 浏览工作流、导入 UI 或 API JSON、分析字段、管理参数配方 |
| 素材 | 从本地图库找图，在画风档案、提示词提取、图鉴和收藏间查找素材 |
| 模型 | 设置默认 LoRA 与预设，管理 LoRA 模型库，按需打开 Civitai |
| 采集 | 选择群聊采集器或 AstrBot 收件箱，复核来源后入库 |
| 运行 | 查看任务、核对回执、重跑未完成项、检查服务状态 |

## 快速开始

**Windows 便携版**　从 [Releases](https://github.com/LeafOwO/BridgeStudio/releases) 选择所需版本，解压到新目录，运行包内启动入口。升级前关闭旧实例并按[维护指南](docs/maintenance.md)备份数据。

**从当前源码运行**　在源码根目录打开 PowerShell，准备 Python 3.10 或以上版本。Windows 推荐使用 Python 3.12。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe py/main.py web
```

浏览器打开 `http://127.0.0.1:8196/#panel=creative_studio`。首次配置可以选择离线进入。需要出图时再配置 ComfyUI、模型和工作流。

| 想做的事 | 还需要什么 |
| --- | --- |
| 写词、管理系列、预演构图、排分镜、导出 | 本机 Web 面板即可 |
| AI 改稿、翻译、看图 | 在创作中心设置兼容 Chat Completions 的服务。看图需要视觉模型 |
| 本地标签反推 | 自备 WD14 兼容模型、标签表、NumPy 与 ONNX Runtime |
| 生成图片或视频 | 可用的 ComfyUI、工作流对应节点和模型 |

## 数据和权限

创作中心默认限本机管理员使用。工程保存在数据目录下的 `.state/creative_studio/`。模型密钥与偏好独立于工程导出。长期偏好默认关闭，启用前可查看和清空。使用远程模型会把确认过的内容送到选定服务，请先核对目标、附件和后备模型。

外部 AI 助手可以通过本地标准输入输出网关列页、读取授权页面、提交待审建议。写操作按请求确认。详见 [AI 网关](docs/agent-gateway.md) 和 [安全说明](SECURITY.md)。

## 开发和验证

使用 Node.js 与已安装依赖的 Python 运行标准离线回归。真实 ComfyUI 出图、模型推理和桌面便携包需要在相应环境中单独验证。

```powershell
python -I -B -X utf8 tests/run_release.py
python -I -B -X utf8 tools/source_release.py --check
python -I -B -X utf8 tools/build_manual.py
```

[文档索引](docs/README.md)　·　[工作流适配](docs/workflow-adaptation.md)　·　[构图预演](docs/previz.md)　·　[故障排除](docs/troubleshooting.md)　·　[构建验收](docs/release.md)

## 许可与致谢

Bridge Studio 使用 [MIT 许可](LICENSE)。创作流程设计参考了 [Penna](https://github.com/storyAura/Penna)。界面使用 Lucide 图标。第三方组件与素材的许可见 [THIRD_PARTY.md](THIRD_PARTY.md)。
