# Agent 标准流协议 v1

## 创作中心

`creative_studio` 提供三个本机能力。经授权用 `creative.catalog` 分页列出系列与页面，用 `creative.page` 按 id 读稿。用 `creative.suggest` 传入 id、section、original 和 text 提交待审建议，需要顶层 `confirm: true`。锁定段和已过期原文不可改。网关不会直接采纳、调用模型、读取长期偏好或提交此页出图。请求示例见[插件说明](../plugins/creative_studio/README.md)。

在应用根目录执行。Windows 包优先使用自带运行时；源码环境可直接用 `python -I -B -X utf8 plugins/agent_gateway/plugin.py --help`，去掉 `--help` 后从标准输入读请求。

```powershell
.\bin\agent.cmd --list
'{"id":"plugins-1","op":"call","provider":"meta","name":"system.plugins","payload":{}}' | .\bin\agent.cmd
```

这条请求只查询插件清单。UTF-8 输入支持单个对象、数组（最多 32 项），或 `--jsonl` 模式每行一条。一个输入帧上限 256 KiB，每条响应（含数组批处理的整包）上限 128 KiB，JSONL 每次进程最多处理 4096 行；大量结果分小页获取。`op` 为 `help`、`list` 或 `call`。给每项不同的短 `id`，不要复用上一条的确认。

- `list` 提供 `access`、`inputs`、作用域、管理权限和确认要求，`!` 表示必填。仅允许策略表内的提供方与能力组合，输出也会过滤。
- `call` 需要 `provider`、`name` 和符合声明的 `payload`。非读取操作需要逐项布尔值 `confirm: true`；这是执行前提，不替代人的授权，也不会提升权限。`outbound` 可能把正文交给第三方。
- `capability_not_exposed` 表示策略未开放，`capability_not_found` 表示提供方不可用，`confirmation_required` 表示缺少确认，`not_local` 表示目标不符合本机限制。不要用自动重试改变这些结果。

网关是本地进程接口而非远程认证服务。标准流调用者应受信任，不能靠过滤器隔离恶意插件。

## 解析响应与失败

- 请求 `id` 推荐用短英文、数字和连字符，单个字符串不超过 64 个字符。数组里每个 ID 唯一，一批请求不提供事务回滚；其中一项失败不能推断其余项都没有执行。JSONL 一行只发一个对象，逐行读取响应，不把数组作为一行发过去。
- 成功时 `ok` 为真，`error` 为空。`op=list` 的 `data` 中有 `providers` 和 `capabilities`；`op=call` 的 `data` 中有 `provider`、`name` 和 `result`。业务预检是否有效要继续检查 `result`，不要只凭顶层成功断定已入队。
- 失败时读取 `error.code` 和 `error.hint`。`invalid_json` 检查 UTF-8、重复键与结构；`duplicate_id` 为同批 ID 重复；`bad_param` 回查 `inputs`；`output_too_large` 用更小的只读分页。写入类调用出现结果不明时先对账。
- 需要联系 ComfyUI 的能力仅接受本机回环目标；外发翻译另有确认要求。`read` 描述操作类型，不保证完全离线。不要把原始响应直接写入公开日志。
- 画师与图鉴插件（`tag_library`）虽注册 `tag_library.search` / `tag_library.stats` / `tag_library.structure` 只读能力，但未加入网关 POLICY 与子字段白名单；网关调用会返回 `capability_not_exposed`，请通过 Web 面板或 `comfyctl tag_library` 使用。
