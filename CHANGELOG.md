# 版本变更

## 0.16.1

- 安全加固：ComfyUI 伴随节点校验真实 TCP 对端 IP、拒绝反代头、写接口要求同源 Origin、框架地址只接受回环 IP 字面量与热重载互斥；intake 独立服务新增会话 Token（`?t=`/Cookie/`X-Intake-Token`）、并发上限和安全响应头；`viewer_exe`/`register_legacy` 不再允许通过 HTTP 修改；导出仅限回环并移除 state 内部配置；PNG 压缩块有界解压。
- Web 纵深：9 个插件页与登录页补齐 CSP，HTTP 头按路由分层下发（主页面保留内联脚本 sha256）；画风页/收藏页内联脚本与样式外置；`.js`/`.css`/`.html`/`.json` MIME 固定不受 Windows 注册表影响；`local_browser_only` 增加反代头与 `Sec-Fetch-Site` 校验，带 Cookie 的 POST 必须带同源 `Origin`/`Referer`。
- 必现 Bug 修复：设置页工作流字段下拉不再因把 `{default, workflows}` 当数组而崩溃；自动字段 `batch` 改为 `1..16`（不再跟宽高共用 `64..2048`）；`workflow_store._atomic_replace` 拆分 EXDEV 与 Windows 占用重试并消除只读句柄 `fsync`/自递归 `SameFileError`。
- 数据与导入：`auto_id` 保留合法中文并做 NFC 归一化，自动 id 重名追加 `_2`/`_3`（显式 id 不覆盖）；`preview()` 保留转换警告；补齐 rgthree Power Lora Loader 与 LoraManager `text` 重映射（保留 `:clipStrength`）；提示词库先备份后写入；图库 A1111 详情（`vae`/`clip_skip`/`hires_steps`/`loras`）与 intake EXIF 子 IFD 补齐；64 位 seed 在面板保留字符串；intake 预览/查看器链接限定同源并加 `noopener,noreferrer`；Agent 网关敏感正则只拦键值赋值不再误杀 `secret garden`。
- 稳定性：`batch` 补 `cancelled` 终态、视频输出、未提交 pending 不再死等与 `gen_picks` 上限；ComfyUI 客户端动态路径 URL 编码、探测禁重定向、图片宽限期从首次见到 `history` 起算；intake 缩略图回退导入加锁；extractor 路径导入补大小上限。
- 回归：Python 513 / JS 123 / 语法 30，0 跳过。SQLite 并发底座与性能热点重构仍按原报告排期在 0.17.0 处理。

## 0.16.0

- 工作流导入体验重做：首次设置向导与工作流工具台支持选择/拖入 `.json` 工作流文件，设置向导新增文本上传通道；工作流 id 可留空按文件名自动生成；工具台把「预览（不写入）」与「导入并写入」明确分开并结构化展示重复/错误/缺失节点。
- ComfyUI 目录发现扩展到 `Downloads`、`Desktop`、`Documents` 及 OneDrive 变体的有界浅层扫描（深度、目录数与时间上限），向导新增手动目录扫描按钮和截断提示。
- 提示词槽位识别支持穿过 Conditioning/Reroute 等中间节点向上游查找文本编码器；扫描列表按来源路径识别自定义 id 的已注册工作流；修复首屏/设置页过期「内置四张」文案。
- 新增 `GET /api/me` 显式返回当前会话角色；工作流工具台只读判断不再依赖中文报错文案；首设上传仅允许本机管理员。
- 工具台导入后端按节点类缓存 `object_info`、预览与导入复用同一次解析转换，移除对完整 `/object_info` 的重复拉取与不稳定中文告警判断；`api_workflows` 不再静默吞掉 `object_info` 错误。
- 重写 GitHub 主页 README，补充功能总览、架构图、工作流导入指南、26 插件矩阵、安全模型与文档导航。

## 0.15.0

- 安全加固：压缩后继续保留令牌/会话边界，修复首设接口、图库导出、队列任务详情和 LoRA 预览的只读/越权泄露面；移除任意脚本回退执行、收紧独立入库服务、伴随 ComfyUI 节点路由（仅本机同源、回环 Studio 地址、响应上限）、升级包校验与回滚、统一入口安全路径。
- 资源与稳定性：主 Web 服务启用 HTTP/1.1、静态 ETag/流式发送，限制内存缓存/会话/失败记录增长；修正 WebSocket `wss://`、帧缓冲与元数据嗅探复杂度，压缩工作流删除暂存、截断批次历史并复用 Civitai 预览。
- 正确性：工作流描述非对象容错、参数有限数与类型校验、工作流删除/改名/恢复事务回滚与错误上报、样式/预设/入库注册表并发锁、批处理池路径校验、工具台编辑器与调用白名单、前端超时/401/轮询竞态与 CSP/iframe 沙箱。
- 文档：更新桌面端口核对方式、局域网启动说明、插件开发清单、依赖与第三方声明、卸载范围表述与 Agent 网关批量响应上限说明。

## 0.14.0

- 源码和 Windows 便携包在根目录内置中文离线手册和给本地 AI 的纯文本指南。补充日常操作、插件速查、备份迁移、排障、网关调用和开发维护说明。

- 新增根级 **卸载 Bridge Studio.exe**：预览、一次性确认、同卷程序备份、恢复和中断重试。
- 卸载仅作用于可信包清单中哈希未变的程序文件；保留配置、`.state`、用户库、工作流、素材、外置目录、非随包插件和修改项。
- 增加 NTFS 句柄、卷/文件 ID、最终路径、硬链接、重解析点、占用进程和包身份校验。
- 统一图库 2.0.0 与 Civitai 中心 1.0.0 继续同包。
- 使用独立维护夹具和 standard/windows-full 回归验证卸载、恢复、重放、锁定和异常拒绝。
