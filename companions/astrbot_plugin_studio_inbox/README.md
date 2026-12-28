# AstrBot 采集适配器 1.1.0

仅用于同机 AstrBot（`>=4.30.4,<5`）的 `aiocqhttp` 平台。通过 AstrBot 的本地插件安装方式加载本目录，不要用 Studio 的插件升级器。组件由 `main.py`、`bridge.py`、`_conf_schema.json`、`metadata.yaml` 和本说明组成；本组件为 Bridge Studio 项目原创并随仓库分发，遵循仓库根目录的 [CC BY-NC 4.0 许可](../../LICENSE)：独立分发时请保留署名 **LeafOwO**、来源仓库链接 `https://github.com/LeafOwO/BridgeStudio`、许可链接与修改说明；禁止商业使用。

1. 在 Studio 采集箱设置允许群、专用端口和新配对密钥。适配器的 `allowed_groups`、`port`、`secret` 要与之匹配。默认群列表为空，不接收任何群。密钥不是 Studio 管理员令牌。
2. `cache_root` 可留空，此时只接受内存和内嵌图片；如需本地缓存，选择专用、无链接的绝对目录，不要指定用户主目录。
3. 两端按需开启。仅处理允许群的新事件，不回复消息，不导入聊天历史。先用合成文字检查待审箱，再决定是否入库。停用时检查两端并按需轮换配对密钥。
4. 1.1.0 起事件附带发送者数字 QQ 字段 `sender`（供 Studio 采集箱黑名单/特别关心过滤）；需与 Bridge Studio 0.21.6 配套采集箱一起使用，旧版采集箱会拒绝新增字段。文本与图片事件仍分别只带 `text` / `image_b64` / `unavailable` 之一。
