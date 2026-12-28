# Kano 吸收功能一览（2026-12-28）

按《Kano 功能审计与 Bridge Studio 吸收清单》实现的 23 项（K-01..K-23）。所有功能独立重写，不包含 Kano 代码或文案。新增 5 个顶层插件后共 35 个插件（15 个 `group: core` 核心底座 + 20 个扩展工作台；manifest 未写 `group` 的按既有规则默认归入扩展工作台）。

## 实现状态

| 编号 | 功能 | 实现落点 | 状态 |
|---|---|---|---|
| K-01 | 多 ComfyUI 实例/配置档切换 | `py/agentbridge/config.py`、`instances.py`；顶栏实例下拉与设置页实例管理；`.state/instances/<id>/` 隔离 | 完成 |
| K-02 | Python 环境体检、依赖与加速组件 | `env_manager` 插件、`py/agentbridge/env_ops.py` | 安装后在同一解释器复检支持的版本规格；自定义清单需在声明来源内 |
| K-03 | 自定义节点管理与缺失节点修复 | `node_manager` 插件、`py/agentbridge/node_ops.py` | 工作流定位、在线查类、本地目录匹配、手动确认安装、依赖重试和重启后复检 |
| K-04 | Git 镜像加速（insteadOf/回退） | `py/agentbridge/gitmirror.py`、设置页 Git 镜像卡片、`/api/gitmirror` | 完成 |
| K-05 | 统一模型库 + 下载队列 | `model_hub` 插件、`py/agentbridge/models_ops.py`、`downloads.py` | 文件级管理与下载恢复；不含分片组完整性检查 |
| K-06 | 统一任务中心 + 顶栏硬件监控 + 插件 tasks API | `py/agentbridge/tasks.py`、`ctx.run_task`、任务中心后台任务/下载分区、顶栏多卡监控 | 完成 |
| K-07 | 环境快照与回滚（更新前自动快照） | `py/agentbridge/env_snapshot.py`、`env_manager` 快照路由 | 节点更新前快照失败则中止；支持分项重试，不自动重装缺失节点 |
| K-08 | 插件声明式设置（settings schema） | `plugin_settings.py`、manifest `settings`、`/api/plugin-settings`、设置页自动表单 | 完成 |
| K-09 | 插件权限声明与宿主门面 | `permissions.py`、manifest `permissions`、`ctx.facade.*`、权限披露 | 完成（声明+门面+披露，不是 OS 沙箱） |
| K-10 | 插件中心与开发诊断台 | `plugin_logs.py`、日志环形缓冲、`/api/plugins/logs`、单插件重载、诊断台界面 | 完成（含插件路由异常写入每插件运行期日志） |
| K-11 | 跨插件服务/事件契约 | `ctx.provide_service/consume_service`、`ctx.emit/on`、卸载自动退订 | 完成 |
| K-12 | 首次设置体检向导（复用 K-02） | `env_manager` 的 `/health`、设置页/首次设置体检卡片 | 完成（只读卡片） |
| K-13 | 更新体验增强（说明/下载指引/国内源提示） | `services/update.py` 解析 release 正文与资产、设置页更新说明与手动步骤 | 完成（不做自动替换） |
| K-14 | 内嵌原生 ComfyUI WebUI 页签 | 桌面主窗口的独立 WebView2 页签，按当前实例验证就绪、有限重试、保留画布、启动日志与浏览器入口 | 本机回环实例可内嵌；远程实例和网页版使用浏览器 |
| K-15 | 工作流库整理增强 | `plugins/workflow/meta.py`（收藏/标签/备注/封面/顺序/依赖清单/回收备份）与前端控件（含收藏/标签筛选） | 完成（轻量元数据，不改工作流 JSON） |
| K-16 | 图库交互补齐 | `plugins/gallery/extra.py`（参数差异表、闪切、批量移动/复制/重命名）；自定义目录沿用已有「添加目录」 | 完成 |
| K-17 | 远程 SSH ComfyUI 连接 | `remote.py`：非回环实例显式开关、系统 `ssh` 隧道、错误区分；`ComfyClient` 与插件探测统一过门禁 | 完成（裁剪版，无远端文件/终端） |
| K-18 | 可复现环境配方导出/导入 | `recipe.py`、`env_manager` 配方路由 | 依赖分批同步与复检；模型只列清单不自动下载 |
| K-19 | 命令面板（Ctrl+K） | `web/static/command-palette.js`、`command-palette.css` | 完成（移动端隐藏） |
| K-20 | 内置终端与文件树编辑器（本机管理员） | `console` 插件：限定根目录浏览/文本编辑/乐观锁/轮转备份/系统终端 | 完成（终端为系统终端，不内嵌 PTY） |
| K-21 | 插件包本地安装与版本回滚 | `plugin_packages.py`、`/api/plugins/install-local`、`/api/plugins/rollback` | 完成（本地 zip，无远端市场） |
| K-22 | 共享模型目录（只读） | `instances.shared_model_dirs`、`model_hub` 只读扫描与哈希去重 | 完成 |
| K-23 | 插件 UI 贡献点 | manifest `ui` + `ctx.register_ui_slot/register_drop`、`/api/ui-slots`、`/api/plugin_drops` | 完成（顶栏/状态槽与拖入规则） |

## 安全边界

- 会写用户目录的功能（环境包安装、节点管理、模型整理、快照恢复、文件编辑、本地插件包）默认只读；写操作要求本机管理员（管理员角色 + 回环来源 + 同源浏览器会话）、显式 `confirm`、通过任务中心执行或遵循确认流程，可取消且保留备份/备份目录。
- 模型下载仅允许写入当前实例 `models` 范围（或显式 `download_dirs`），使用 `.part` 临时文件与 SHA-256 校验后再原子改名；取消清理临时文件；含凭据的 URL 查询参数只脱敏落盘，重启后不拿脱敏地址重试；不记录请求头与凭据。
- 新插件默认按最严格权限处理；未声明 `permissions` 的新/外装插件会加载告警且门面拒绝高风险调用。原有 30 个内置插件视为可信以保持兼容（这是披露与门面校验，不是操作系统沙箱）。
- 本地插件包严格校验 zip 条目（含目录条目）：拒绝路径遍历、绝对路径、反斜杠、符号链接/特殊文件、重复名、加密条目、超限与非法清单；预装/内置插件 id 永久保留，不可通过本地包覆盖或替换；插件注册表/备份/暂存在全局状态目录跨实例共享。
- Git 镜像只接受无凭据 http(s) 地址；本地仓库 origin 保持上游；镜像失败按设置回退。
- 快照/配方只保存版本元数据，不复制模型/输出；配方导出拒绝本机绝对路径与凭据字段。

## 测试

新增离线自动化测试：

- Python：`tests/test_instances.py`、`test_gitmirror.py`、`test_tasks_downloads.py`、`test_plugin_platform.py`、`test_workflow_gallery_extra.py`、`test_console_webui.py`、`test_update_notes.py`、`test_env_ops.py`、`test_node_ops.py`、`test_model_hub.py`
- JavaScript：`tests/kano-ui.test.cjs`

完整回归：`python -I -B -X utf8 tests/run_release.py`；源码白名单校验：`python tools/source_release.py --check`。
