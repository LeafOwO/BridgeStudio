# Bridge Studio 0.15.0

Bridge Studio 是本地素材管理与创作工作台，支持图片参数解析、图库、提示词与画风、LoRA、ComfyUI 工作流、Agent 标准流和 Windows 桌面入口。

## 解压后先看这里

- **给使用者**：双击根目录的 [00-使用与维护手册.html](00-使用与维护手册.html)。可离线阅读、按 Ctrl + F 搜索或打印，不会启动服务。在代码托管网站上请直接读[操作步骤](docs/user.md)和[功能速查](docs/features.md)。
- **给本地 AI**：先读 [01-给AI的操作与维护指南.txt](01-给AI的操作与维护指南.txt) 或 [FOR_AI.md](FOR_AI.md)。只需提供手册与具体任务，不要把安装目录或个人资料整包交给助手。
- **给维护人员**：[停机与备份](docs/maintenance.md) · [按症状排障](docs/troubleshooting.md) · [构建、验证和插件维护](docs/release.md)。

## 快速开始

Windows x64 用户先核对 `SHA256SUMS`，把 `BridgeStudio-v0.15.0-win64.zip` 解压到新的本地 NTFS 目录，再打开 `Bridge Studio.exe`。程序根目录同时包含 **卸载 Bridge Studio.exe**，用于预览并卸载本包随附的程序文件（含框架、插件、运行时、桌面组件、工具、测试和文档）；它不会删除用户数据。

1. 首次使用先查看[安装与快速开始](docs/quickstart.md)。
2. 用查看器临时检查自备图片，确认参数后再入库。
3. 连接自己的 ComfyUI 前先检查工作流字段和最终提交内容。

| 目标 | 需要 |
|---|---|
| 离线解析、建库、检索、组合 | Studio 和自备素材 |
| 生成与排队 | 独立 ComfyUI、工作流、模型和节点 |
| 扩展与自动化 | [AI 使用约定](FOR_AI.md)、[插件开发](docs/plugin-dev.md) |
| 卸载程序文件、保留数据 | 包根目录的 **卸载 Bridge Studio.exe** |

本版含 26 个顶层插件；统一图库 2.0.0，Civitai 中心 1.0.0。相同种子不保证跨模型、节点版本或硬件逐像素一致。

[文档索引](docs/README.md) · [用户手册](docs/user.md) · [升级与卸载](docs/upgrade.md) · [构建测试](docs/release.md) · [安全说明](SECURITY.md)

项目自身采用 [MIT](LICENSE)。便携运行时、依赖和桌面组件遵循[第三方许可](THIRD_PARTY.md)。
