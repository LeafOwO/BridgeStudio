# Image Meta Inspector 3.7

ComfyUI 的可选节点，注册名 `ImageMetaInspector`。将本组件目录完整复制到自选 ComfyUI 的 `custom_nodes` 下，保持 Python 文件与 `web` 子目录同版。先保存工作并在空闲时重启该实例，刷新画布后搜索 `Image Meta Inspector`。已有同名安装先备份，避免同时加载两个副本。本组件为 Bridge Studio 项目原创并随仓库分发，遵循仓库根目录的 [CC BY-NC 4.0 许可](../../LICENSE)：独立转发时请保留署名 **LeafOwO**、来源仓库链接 `https://github.com/LeafOwO/BridgeStudio`、许可链接与修改说明；禁止商业使用。

选择图片后可解析元数据并在本地分类。可粘贴或拖入图片直接作为输入，也可复制当前原图；解析支持 MOSS Layout / Flux3 / Ideogram4 等自定义提示词节点的离线还原、结构化布局 JSON 保留、`widgets_values_named` 工作流和常见 LoRA 加载器与栈字段。接入 Studio 时，使用当前实例的回环地址与界面授权，先临时扫描，核对图片和目标集合，再明确确认写入。切换图片后重新扫描，不沿用旧的确认结果。连不上时先检查实例、端口、登录和 `intake` 插件状态；不要把访问令牌存进共享工作流。节点面板路由默认只接受本机回环同源请求，Studio 地址也限制为本机回环（如确需局域网可在受控环境设置 `IMAGE_META_INSPECTOR_ALLOW_REMOTE=1` 并自行加访问控制）。

更新 Studio 不会改动已安装的节点。维护时同时更新 Python 和前端，保留注册名、输出顺序以及旧工作流可读取的字段。
