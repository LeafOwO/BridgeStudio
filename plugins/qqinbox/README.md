# 群聊采集器 · AstrBot 插件版（群聊采集箱）

> 这是「群聊采集器」的 AstrBot 插件版：由同机 AstrBot 适配器推送新事件，只收新消息。需要读取本机 QCE/OneBot 历史窗口、定时拉取与图库浏览的**独立版**见 [`qqcollect`](../qqcollect/README.md)。

默认不开启。仅在需要时安装同机 [AstrBot 适配器](../../companions/astrbot_plugin_studio_inbox/README.md)，限定群清单并配对。检查两端端口与密钥是否一致，勿复用登录令牌。只接收新事件，不扫描聊天历史或群文件。

- **元数据与入库**：图片经 `intake.asset.inspect` 复核，支持 ComfyUI、A1111 与 NovelAI V4/V5（含 PNG Comment/iTXt 与 stealth_pnginfo/stealth_pngcomp 隐藏元数据）；解析出的提示词、负向词、模型、采样参数与 LoRA 可直接复核入库。
- **黑名单与特别关心**：在面板填写黑名单 QQ（逗号分隔）后，这些 QQ 发来的文字与图片在接收时直接拒绝，且已有待审行按当前黑名单隐藏；特别关心 QQ 会在列表显示 ★ 并可勾选「只看特别关心」单独查看。设置保存在 `.state/qqinbox/filters.json`，无需重启采集。
- **发送者 QQ**：适配器在带签名的 `text` / `image_b64` / `unavailable` 事件中附带数字 `sender`（QQ 号），接收端校验格式；黑名单与特别关心都按此 QQ 判断。适配器与采集箱需一起升级到 0.21.6 配套版本。

待审项保存在内存。复核文本、图片身份和目标库后才交给入库插件；可只保存文字或小预览。普通例图不等同于带生成信息的原图。停服或重载之前处理尚需保留的候选，重启后不要假定它们仍在。
