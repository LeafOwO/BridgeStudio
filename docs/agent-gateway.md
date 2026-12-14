# Agent 标准流协议 v1

在应用根目录执行。Windows 包优先使用自带运行时；源码环境可直接用 `python -I -B -X utf8 plugins/agent_gateway/plugin.py --help`，去掉 `--help` 后从标准输入读请求。

```powershell
.\bin\agent.cmd --list
'{"id":"plugins-1","op":"call","provider":"meta","name":"system.plugins","payload":{}}' | .\bin\agent.cmd
```

这条请求只查询插件清单。UTF-8 输入支持单个对象、数组（最多 32 项），或 `--jsonl` 模式每行一条。单次输入上限 256 KiB，输出上限 128 KiB；大量结果分小页获取。`op` 为 `help`、`list` 或 `call`。给每项不同的短 `id`，不要复用上一条的确认。

- `list` 提供 `access`、`inputs`、作用域、管理权限和确认要求，`!` 表示必填。仅允许策略表内的提供方与能力组合，输出也会过滤。
- `call` 需要 `provider`、`name` 和符合声明的 `payload`。非读取操作需要逐项布尔值 `confirm: true`；这是执行前提，不替代人的授权，也不会提升权限。`outbound` 可能把正文交给第三方。
- `capability_not_exposed` 表示策略未开放，`capability_not_found` 表示提供方不可用，`confirmation_required` 表示缺少确认，`not_local` 表示目标不符合本机限制。不要用自动重试改变这些结果。

网关是本地进程接口而非远程认证服务。标准流调用者应受信任，不能靠过滤器隔离恶意插件。
