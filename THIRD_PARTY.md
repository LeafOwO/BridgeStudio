# 第三方组件与再分发

创作中心的流程设计参考 [Penna](https://github.com/storyAura/Penna)，在现有 Python 与 Web 插件架构中实现。未分发其模型、字库、角色数据或应用程序。

创作中心的 `static/icons.js` 是 `lucide-static` 0.468.0 中选用的图标路径数据，保留 [Lucide 与 Feather 许可](plugins/creative_studio/LUCIDE-LICENSE.txt)。

## 内置提示词技能 prompt-craft

创作中心的 AI 提示词辅助内置 [prompt-craft](https://github.com/Luxvanyu/prompt-craft) v11.0（MIT License，版权 © 2026 Luxvanyu）。随包原样分发 `SKILL.md`、`LICENSE` 与 `references/` 下的上游参考卡，位于 `plugins/creative_studio/skills/prompt-craft/`；未分发其脚本、测试、网页预览及后续更新。同目录的 `references/bridge-previz.md` 为本项目自行编写的构图预演联动说明，按仓库 CC BY-NC 4.0 许可，不属于上游 prompt-craft。该技能仅作为提示词创作与改稿的默认方法论发送给用户已确认的模型，不自行联网或执行脚本。该组件继续适用其 MIT 许可，不因与本项目打包而改为 CC BY-NC 4.0。

随仓库分发的伴随组件 `companions/ComfyUI-Image-Meta-Inspector`（ComfyUI 节点）与 `companions/astrbot_plugin_studio_inbox`（AstrBot 适配器）由本项目原创实现，遵循仓库根目录的 CC BY-NC 4.0 许可；独立转发或分发时须保留署名 LeafOwO、来源仓库链接、许可链接与修改说明。两份组件早期 README 中的 “MIT” 字样为 0.14.0 时期的历史表述，现已更正，并不构成独立 MIT 授权。

[CC BY-NC 4.0](LICENSE)（Creative Commons Attribution-NonCommercial 4.0 International）适用于项目自身的原创代码（版权 © 2026 LeafOwO）。**禁止任何商业性使用**（不得以获取商业利益或金钱报酬为主要目的使用、提供收费服务或用于商业产品）。**拉取、复制、修改或再分发本项目代码或其衍生作品时，必须按许可证第 3(a) 节标注来源与署名**：给出作者署名 **LeafOwO**、原始项目链接 `https://github.com/LeafOwO/BridgeStudio`、许可证名称与链接（CC BY-NC 4.0，`https://creativecommons.org/licenses/by-nc/4.0/`）、版权与许可声明，并明确说明是否进行了修改。依赖与第三方组件不因与本项目打包而改为 CC BY-NC 4.0，继续适用各自原许可证（见下表与各目录 LICENSE 文件）；第三方组件自身的 MIT、Apache-2.0、BSD 等条款仅约束对应第三方组件。此前已按 MIT 公开的历史提交与旧发行包仍以发布时的 MIT 条款为准。源码分发提供依赖声明、锁定摘要和构建脚本，不包含解释器或 SDK 二进制。

## 可选标签数据

「画师与图鉴」提供 [Anima 社区标签来源](https://huggingface.co/datasets/freedumb2000/anima-tagger-artifacts) 的按需下载入口。源码和便携版均不附带该数据库、模型或衣橱预设。数据来源、固定修订、校验值和独立衣橱预设的说明见[标签库文档](plugins/tag_library/README.md)。

## Windows 包使用条件

**使用或再分发前，请阅读并同意包内 `runtime/LICENSE.txt` 中关于 Microsoft Distributable Code 的条件；若不同意，不要使用或转发该便携运行库。** 微软运行库仅随本应用面向受支持的微软平台提供。不得移除或改变版权、商标或专利声明，不得暗示微软背书，不得将其纳入恶意、欺骗性或非法程序。再分发者须要求下游分发者与最终使用者接受保护程度不低于原文的条件。此段仅适用于相关微软代码，不改变本项目自身的 CC BY-NC 4.0 许可。

| 组件 | 便携版中必须一起保留的材料 |
|---|---|
| CPython 3.14.7 x64 及其原生依赖 | `runtime/LICENSE.txt`：PSF License v2、历史许可、微软运行库说明和随附库声明；标准库文件内的专有声明也保留。运行时是按文件选择的子集，导入路径由 `python314._pth` 限定。 |
| Microsoft.Web.WebView2 SDK 1.0.4370.26 | `desktop/LICENSE.txt` 与 `desktop/NOTICE.txt`；保留 Microsoft 版权、三条款及第三方声明，不使用贡献者名义背书。仅附 Core、WinForms 与 x64 Loader，不附 Evergreen 浏览器运行时。 |
| Pillow 12.3.0 | MIT-CMU；保留完整 `licenses/LICENSE`，其中包括图像编解码器、字体、色彩等原生组件的独立许可与声明。 |
| Requests 2.34.2 | Apache-2.0；保留 `licenses/LICENSE` **及** `licenses/NOTICE`。 |
| urllib3 2.8.0 · charset-normalizer 3.5.1 | 各自 MIT，分别保留 `licenses/LICENSE.txt` 和 `licenses/LICENSE`。 |
| idna 3.20 | BSD-3-Clause，保留 `licenses/LICENSE.md`。 |
| certifi 2026.10.19 | MPL-2.0；保留 `licenses/LICENSE` 和 `certifi/cacert.pem`。公开 CA 集不是个人私钥。 |

Python 包的许可路径相对 `runtime/packages` 下各包的 `.dist-info` 目录，同目录含 `METADATA`。certifi 的 Python 源文件和 CA 集随包以可读形式提供，另见[对应版本及源码分发](https://pypi.org/project/certifi/2026.10.19/)与 [MPL 2.0 正文](https://www.mozilla.org/MPL/2.0/)。修改受 MPL 约束的文件再分发时应按该许可提供对应源码及通知。对 Apache 许可文件的修改须醒目标明。升级任何依赖都应重查分发条件及新增的原生库。

[运行时锁](tools/runtime-win64.json)和[桌面构建器](companions/desktop/build.py)固定具体文件摘要，不替代来源认证。Node.js、构建工具、可选二维码库、ComfyUI、模型、AstrBot、第三方服务及作品不随包分发，分别适用各自的许可或使用条款。

源码的 `requirements.txt` 固定了上表六个 Python 运行依赖的版本。可选二维码组件不在这份锁定清单中；跨平台的二进制文件不保证相同。

## 创作中心与出图参数功能设计参考

多采样器参数切换与图库双图查看的交互参考了 [L.Y_Comfyui_Launcher 工作台](https://github.com/luoye240/L.Y_Comfyui_Launcher/tree/59df1ae1b09e34c6bc52914088dbd593b17c6bb4/lib/presentation/screens/comfyui_workbench) 的操作方式。

创作助手的本地图鉴检索、思考强度选择与问答卡参考了 [L.Y_Comfyui_Launcher 中的 Penna](https://github.com/luoye240/L.Y_Comfyui_Launcher/tree/59df1ae1b09e34c6bc52914088dbd593b17c6bb4/lib/penna) 的交互思路。Bridge Studio 独立实现，未复制上游提示词模板或标签数据。

LoRA 触发词联动、工作流草稿和模型组件选择参考了 [L.Y_Comfyui_Launcher 的工作台交互](https://github.com/luoye240/L.Y_Comfyui_Launcher/tree/59df1ae1b09e34c6bc52914088dbd593b17c6bb4/lib/presentation/screens/comfyui_workbench)，由 Bridge Studio 独立实现。

区域空间关系与本地打标参考了 luoye240 的 [L.Y_Comfyui_Launcher](https://github.com/luoye240/L.Y_Comfyui_Launcher/tree/59df1ae1b09e34c6bc52914088dbd593b17c6bb4/lib/penna/core/harness) 中的 Penna 功能，感谢 [Penna](https://github.com/storyAura/Penna) 和 L.Y 项目贡献者。Bridge Studio 使用原生 JavaScript 和 Python 独立实现，未引入上游应用代码、词库、提示词预设或模型权重。
