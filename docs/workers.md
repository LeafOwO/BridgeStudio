# 独立进程插件

适合可能卡住、崩溃或依赖互相冲突的工作。`manifest.json` 使用 API 2 和 `"execution":"process"`。可直接查看[词频示例](../plugins/hello/wordstats/manifest.json)。

`worker` 可配置启动和单次调用超时（`startup_timeout`、`timeout`，秒）、并发槽数 `max_concurrency`、连续失败阈值 `max_failures`。把请求限制在可序列化的小对象中；避免传递文件句柄、数据库连接或宿主回调。达到容量或连续失败阈值时先排查异常，不要无限重试。进程重启可能丢失内存状态；涉及外部副作用的调用应有独立的去重或对账机制。

查看插件状态与加载错误。修复后，本机管理员可通过宿主的重置操作恢复目标进程；对应接口为 `POST /api/meta/restart-worker`，正文只需目标 `plugin` 标识，仍受会话和请求来源限制。进程隔离不保证安全沙箱、硬性 CPU 或内存上限，也不保证清理任意子进程树。
