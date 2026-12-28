# 插件管理维护表

设置页「插件管理」用于查看、关闭、启用、重试、卸载当前实例的插件。本表供维护者排查与扩展功能使用；插件开发字段见[插件开发说明](plugin-dev.md)。

## 1. 功能总览

| 动作 | 生效范围 | 权限 | 可逆性 |
|---|---|---|---|
| 查看 | 只读展示完整简介、版本、作者、分组、最低框架版本、执行方式、命令/路由/能力/钩子数、面板、worker 状态、清洗后的错误信息 | 已登录用户（只读账号可查看） | — |
| 插件库 | 打开 manifest 中可选 `homepage` 链接（仅 http/https，经安全外链打开） | 已登录用户 | — |
| 关闭 | 写入 `config.json` 的 `disabled_plugins`，立即定向退役并移出该插件；下次启动也不加载 | 本机管理员（管理员角色且来源为回环地址） | 点「启用」 |
| 启用 / 重试 | 从 `disabled_plugins` 移除并定向加载目标目录；错误插件或新目录未加载项显示「重试」；旧版回退项显示「重试加载」 | 本机管理员 | 点「关闭」 |
| 重试关闭 | 上次停止失败（`close_failed`）时再次尝试停止并退役该插件 | 本机管理员 | 停止成功后转为关闭状态 |
| 卸载 | 先退役目标，再把插件目录移动到数据目录的 `.state/plugins-removed/<id>-UTC时间戳/`；`disabled_plugins` 保留该 id（tombstone），升级或重装后仍保持关闭 | 本机管理员；请求必须带 `"confirm": true` | 把归档目录移回 `plugins/<id>/` 后在管理页点「启用」 |
| 重载 | 退役旧上下文并从同目录重新激活，清理旧路由/面板/能力/事件订阅 | 本机管理员 | 再次重载或还原代码 |
| 本地安装插件包 | 严格校验 zip（仅普通文件、无链接/重复/越界/超限/加密、清单合法、不覆盖预装插件），安装到 `plugins/<id>/` 并记录版本；加载失败自动撤销或回滚 | 本机管理员；`confirm: true`；升级需 `upgrade: true` | 回滚到上一版备份或手工移除 |
| 回滚插件包 | 按 `.state/plugin_registry.json` 的上一版本备份恢复 | 本机管理员；`confirm: true` | 再次安装新版 |
| 插件日志/诊断 | 查看每插件环形日志（自动脱敏）、加载错误分类、本地包注册表 | 本机管理员 | 清空日志或重载插件 |

## 2. 代码位置

| 位置 | 作用 |
|---|---|
| `py/agentbridge/config.py` | `DEFAULTS["disabled_plugins"]`；写入时始终赋新列表 |
| `py/agentbridge/plugins.py` | 文本与链接清洗、路径与有界 manifest 校验、定向加载/退役、启停/卸载、归档移动、`snapshot()` / `catalog()`、`is_local_admin_context()` |
| `py/agentbridge/worker.py` | 进程插件关闭加固（并发互斥、失败重试、pending worker 跟踪、atexit 注册时机） |
| `web/server.py` | `GET /api/plugins` 目录投影、三条管理 POST、错误体/权限/413 文案 |
| `web/static/plugin-manage.js` | 设置页插件管理卡片、详情弹窗、动作与请求序列控制 |
| `web/static/panel.js` | 面板列表稳健刷新（`refresh()` / `ready()` 导出、旧入口清理、空列表处理） |
| `web/static/settings.js`、`web/static/desk.js` | 按 manifest `group` 分组；面板未加载入口提示；旧字段编辑器入口检查 |
| `plugins/*/manifest.json` | 15 个核心底座模块声明 `"group": "core"`；其余默认扩展工作台 |
| 测试 | `tests/test_plugin_management.py`、`tests/plugin-manage-ui.test.cjs` 与既有回归套件 |

## 3. Manifest 可选字段

| 字段 | 类型 | 规则 |
|---|---|---|
| `description` | string | 插件简介；管理页列表截取前 80 字符作摘要，详情显示最多 300 字符；非字符串按空处理 |
| `homepage` | string | 可选插件库或项目页，仅允许 http 或 https、无用户名密码、无空白和控制字符、长度不超过 300；非法值按空忽略 |
| `group` | string | 精确等于 `core` 归核心底座模块；其余或缺省归扩展工作台 |
| `author` | string | 可选作者名，最多 80 字符；非字符串按空处理 |
| `permissions` | object | 可选权限声明：`fs`（`read`/`write` 列表）、`http`（精确来源白名单）、`git`/`python`/`shell`/`storage`/`system`/`metrics`/`gallery` 布尔；未知字段拒绝加载 |
| `settings` | array | 可选声明式设置 schema（字段见 `docs/plugin-dev.md`）；非法 schema 在加载时报错并进入诊断 |
| `ui` | object | 可选 UI 贡献点：`titlebar` / `status` 数组，每项 `{id,label,url,title?,order?}`，`url` 限本插件 `/plugin/<id>/` |

目录接口 `GET /api/plugins` 的 `catalog` 每项还包含 `permissions`（声明/可信/权限摘要）、`permission_warning`、`settings_count`、`ui_slots`、`drops`；错误项包含 `category` 与 `repair` 建议。

## 4. HTTP 接口

| 方法与路径 | 权限 | 请求体 | 成功响应 data | 主要错误 |
|---|---|---|---|---|
| `GET /api/plugins` | 已登录用户（保留旧字段 `plugins/local_admin/panels/errors`，新增 `catalog`） | 无 | 目录、摘要、面板与错误列表 | 401（未登录）；只读账号看到脱敏错误且无 trace |
| `POST /api/plugins/disable` | 本机管理员 | `{"id": "<plugin-id>"}` | `{"id","enabled":false,"loaded":false}` | 400 参数错误；403 非本机管理员或只读账号；404 插件不存在；500 停止失败 |
| `POST /api/plugins/enable` | 本机管理员 | `{"id": "<plugin-id>"}` | `{"id","enabled":true,"loaded":bool,"fallback":bool}` | 同上；`loaded:false` 表示加载失败；`fallback:true` 表示重试失败仍用旧版；`close_failed` 时返回 500 |
| `POST /api/plugins/uninstall` | 本机管理员 | `{"id": "<plugin-id>","confirm":true}`（`confirm` 必须为布尔 true） | `{"id","removed":true,"archive":"<目录名>","warnings":[]}`，`warnings` 为字符串列表，可能含 `leftover_staging` | 400 缺 confirm 或多余字段；403；404；500 移动失败或目录不安全 |
| `POST /api/plugins/reload` | 本机管理员 | `{"id": "<plugin-id>"}` | `{"id","loaded":bool,"version":"…","error"?}` | 已关闭或不存在的插件返回错误 |
| `POST /api/plugins/install-local` | 本机管理员 | `{"archive_base64":"…","confirm":true,"upgrade"?:bool}` | `{"id","version","installed":true,"upgraded":bool,"loaded":true,"warnings":[]}` | 非法 zip/清单/越界/覆盖预装/加载失败 |
| `POST /api/plugins/rollback` | 本机管理员 | `{"id":"<plugin-id>","confirm":true}` | `{"id","version","rolled_back":true,"load":…}` | 没有历史版本或路径不安全 |
| `GET /api/plugins/logs` | 本机管理员（回环） | 查询 `plugin` / `level` / `category` / `limit` | `{"items":[…],"stats":{…}}` | 403 非本机管理员 |
| `POST /api/plugins/logs/clear` | 本机管理员（回环） | `{"plugin"?: "<id>"}` | `{"cleared":n}` | 403 |
| `GET /api/plugins/diagnostics` | 本机管理员（回环） | 无 | 错误分类、日志统计、本地包注册表、UI 槽位/拖入计数 | 403 |
| `GET /api/plugin-settings` | 已登录用户 | 可选 `id` 查询 | 单个或全部声明 settings 插件的 schema 与有效值 | 400/404 |
| `POST /api/plugin-settings` | 本机管理员（回环） | `{"id","values":{…}}` 或 `{"id","reset":true,"keys"?:[…]}` | 更新后的 schema 与有效值 | 类型/范围/必填校验失败 |
| `GET /api/ui-slots`、`GET /api/plugin_drops` | 已登录用户 | 无 | 当前已加载插件贡献的槽位与拖入规则 | — |

写接口统一要求：管理员角色 + 回环来源（非空 remote）；保留既有 Host、Origin、Referer 与 Cookie 校验；请求体上限 64 KiB，超出返回 413 且文案按 KB/MB 自适应（`/api/plugins/install-local` 的 `archive_base64` 例外，上限 12 MiB 对应最大 8 MiB 压缩包）。

## 5. 配置与状态文件

| 项目 | 规则 |
|---|---|
| `config.json` 的 `disabled_plugins` | 数组；只由插件管理通过 `config.update()` 写入新列表；不通过 `/api/config` 修改；记录已关闭插件和卸载 tombstone |
| 归档目录 | 数据根下 `.state/plugins-removed/<id>-UTC时间戳/`；归档完成后原目录不存在；目标名冲突追加 `-2` 至 `-100` |
| 手工恢复 | 停止服务，把归档目录移回 `<项目根>/plugins/<id>/`，从 `disabled_plugins` 移除该 id 或启动后在管理页点「启用」 |
| 升级与重装 | 升级包只覆盖发行清单内文件，会重新带回随包插件；tombstone 使已卸载插件保持关闭，需要时在管理页启用 |
| Git 工作区运行 | 在源码树直接卸载插件会让 git 显示目录删除；不要提交该删除，恢复使用归档目录或 git 检出 |
| 配置并发 | 所有配置写入使用 `config.update()` 单次原子修改；禁止在 mutate 内调用 registry 或 workflow_store；`/api/config` 先校验默认工作流再更新 |

## 6. 生命周期与联动

| 状态 | 代码加载 | 能力/路由/面板/钩子 | 管理页按钮 |
|---|---|---|---|
| 已加载 | 加载并可执行 | 全部注册 | 查看、关闭、卸载、插件库（有主页时） |
| 已关闭 | 不加载、不执行 | 全部移除 | 查看、启用、卸载、插件库 |
| 加载失败 | 未加载 | 无 | 查看、重试、关闭、卸载、插件库 |
| 旧版运行中（重载失败） | 旧上下文继续服务 | 旧能力保留 | 查看、重试加载、关闭、卸载、插件库 |
| 停止失败 | 旧上下文保留，错误标记 close_failed | 旧能力可能降级 | 查看、重试关闭、卸载、插件库 |

关闭或卸载后其他插件不受影响：无关插件的上下文、初始化计数和独立进程 PID 保持不变。可能受影响的可选联动：图库标记在标注插件缺失时降级为空；LoRA 中心、Civitai 中心、群聊采集箱与群聊采集器（独立版）依赖入库插件时会给出可读的启用提示；旧兼容路由在所属插件缺失时返回 503。关闭标注插件后主页面引用的静态资源会 404，但现有脚本已做可选检查，不会抛出未捕获异常。

## 7. 测试与回归命令

在源码根使用本机可运行的 Python 解释器（示例为 `python`）：

```bash
python -I -B -X utf8 tests/offline.py tests/test_plugin_management.py
node --test tests/plugin-manage-ui.test.cjs
python -I -B -X utf8 tests/run_release.py
python -I -B -X utf8 tools/source_release.py --check
```

测试必须保持 0 跳过；新增测试文件需同时登记到 `tools/source_release.py` 的 `GROUPS` 白名单。`tests/test_plugin_management.py` 支持环境变量 `PM_TEST_SHUFFLE` 进行随机顺序验证；`tests/run_release.py` 会过滤 `PM_TEST_` 前缀环境变量。

## 8. 排障

| 症状 | 原因与处理 |
|---|---|
| 关闭后提示「停止插件失败」 | 进程插件子进程未能关闭；会话或文件句柄仍占用。保留现场，点「重试关闭」；必要时重启服务后再卸载 |
| 卸载提示无法移出目录 | 目标被后台线程或外部程序占用；停止占用后重试，或先关闭插件再重启服务；失败时配置、运行时与目录保持一致 |
| 归档出现 `leftover_staging` 警告 | 跨卷移动已完成，归档完整，活动插件目录下残留隐藏的 `.<id>.removed-*` 临时目录；确认无进程占用后手工清理 |
| 启用后显示「加载失败」 | manifest 无法读取、id 与目录名不一致、入口或初始化错误；查看错误后修复文件并点「重试」 |
| 旧版运行中（重载失败） | 刷新失败时保留旧上下文；修复插件后点「重试加载」，成功才发布新代码，失败保留旧版 |
| 只读账号看不到操作按钮 | 设计如此：查看与插件库可读，关闭/启用/卸载仅本机管理员 |
| 反代或局域网访问被拒绝 | 管理操作要求来源为本机回环且管理员；反向代理把远程请求转到回环会被视作本机来源，这是既有架构边界，请只在本机可信环境使用 |
| 已卸载插件升级后重新出现 | 升级包重新写回随包插件目录；由于保留 tombstone，插件仍处于关闭状态，不会自动启用 |

## 9. 新插件扩展清单

1. 在 `plugins/<id>/manifest.json` 中填写 `id`、`name`、`version`、`api`、`entry`、简短 `description`，可选 `homepage`、`group`、`author`。
2. 按[插件开发说明](plugin-dev.md)实现 `plugin.py` 的 `setup(ctx)` 与注册项。
3. 把清单、源码与测试登记到 `tools/source_release.py` 的 `PLUGINS` 与 `GROUPS` 白名单。
4. 运行 `tests/run_release.py` 与 `tools/source_release.py --check`；在设置页确认能看到该插件、简介和分组。
5. 如需验证管理功能，在测试中覆盖关闭后能力移除、重新启用恢复以及服务端联动降级。
