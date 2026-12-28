# 插件开发

插件目录位于 `plugins/<id>/`，目录名必须与 `manifest.json` 的 `id` 相同。API 2 插件从 `plugin.py` 的 `setup(ctx)` 注册命令、路由、面板、钩子和能力。

## 最小清单

```json
{
  "id": "textsize",
  "name": "文本长度",
  "version": "1.0.0",
  "api": 2,
  "min_framework_version": "0.15.0",
  "entry": "plugin.py",
  "description": "统计文本字符数"
}
```

- `id` 只能使用小写字母、数字、下划线和连字符，且必须等于目录名。
- `api` 大于宿主支持版本或 `min_framework_version` 高于当前版本时插件拒绝加载。
- 需要独立进程时声明 `"execution": "process"`，并在 `worker` 中配置 `startup_timeout`、`timeout`、`max_concurrency`、`max_failures`；进程插件只支持 JSON 能力与路由，示例见 `plugins/hello/wordstats/manifest.json`。

## 注册示例

```python
from agentbridge.output import CliError


def count(payload):
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise CliError("bad_param", "text 必须是非空字符串")
    return {"chars": len(text.strip())}


def setup(ctx):
    ctx.register_capability(
        "textsize.count",
        count,
        title="文本长度",
        kind="inventory",
        description="统计去掉首尾空白后的字符数",
    )
    ctx.register_route("GET", "/api/textsize/status", lambda query: {"online": True})
    ctx.register_static("/plugin/textsize", "static")
    ctx.register_panel({"id": "textsize", "title": "文本长度", "order": 50})
```

## 约束

- 数据路由必须以 `/api/<插件 id>/` 开头，只支持 GET 和 POST；静态目录只能挂在 `/plugin/<插件 id>/` 下，面板 URL 固定为 `/plugin/<面板 id>/`。
- 能力名形如 `domain.verb`，`kind` 只能为 `source`、`sink`、`inventory` 或 `action`，`scope` 只能为 `any` 或 `local`。写入能力声明 `admin_only=True`，本地能力声明 `scope='local'`，路径参数放入 `path_keys`。
- 路由沿用宿主令牌、viewer 只读、管理员和来源校验；敏感本机写操作使用 `local_browser_only` 或 `browser_session_only` 标记处理器。不要自行解析 cookie 或信任请求体里的角色字段。
- 能力调用必须显式指定提供方；不要直接读取另一个插件的数据库、日志或私有状态。路径输入要限制在明确根目录，返回值只投影必要字段。跨窗口消息要核对来源、活动页面和票据；迟到或过期回包必须丢弃。
- 插件是可执行程序，独立进程不是安全沙箱；只加载可信源码。

## 测试与登记

在源码根目录用离线测试运行器和 Node 语法检查：

```powershell
python -I -B -X utf8 tests/offline.py tests/test_source.py
node --test tests/lorahub.test.cjs
```

新插件的清单、源码、静态资源和测试必须登记到 `tools/source_release.py` 的公开白名单，再运行 `tools/source_release.py --check`。测试正常输入、权限拒绝、缺失依赖、重复注册、超时、恢复和回滚。

## 插件管理可选字段

`manifest.json` 除最小清单外还支持以下可选字段（设置页「插件管理」使用，详见[插件管理维护表](plugin-management.md)）：

- `description`：功能简介字符串；列表显示前 80 字符摘要，详情显示最多 300 字符；非字符串按空处理。
- `homepage`：插件库或项目页链接；仅允许 `http://` 或 `https://`、不含用户名密码、无空白和控制字符、长度不超过 300，否则忽略。
- `group`：分组字段；精确等于 `core` 时归入「核心底座模块」，缺省或其它值归入「扩展工作台」。
- `author`：可选作者名，最多 80 字符。

## 插件被设置页关闭后不再加载，不注册命令、路由、静态资源、面板、钩子、能力，也不启动独立进程；需要跨插件联动的代码应把对方插件视为可选，并在能力不存在时给出可读降级。卸载会把插件目录移入数据目录归档并保留关闭标记，不会删除用户数据或 `.state` 内容。

## 平台能力（0.21.8 后续）

- **声明式设置（K-08）**：`manifest.json` 可选 `settings` 数组；每项字段 `id/label/type/default/description/placeholder/options/min/max/step/integer/order/required/optional/warning/showWhen`，`type` 支持 `boolean/string/number/select/path/text/port`。设置保存在 `.state/plugin_settings/<id>.json`（不写 `config.json`）；插件内用 `ctx.settings.get(key)` / `get_all()` / `set(values)` / `on_change(fn)`。非法 schema 在加载时拒绝并进入诊断。
- **权限声明与门面（K-09）**：可选 `permissions` 字段；支持 `fs`（`read`/`write` 列表）、`http`（`https://host[:port]` 精确来源白名单）、`git`、`python`、`shell`、`storage`、`system`、`metrics`、`gallery`。新插件与第三方插件应显式声明，并通过 `ctx.facade.fs_read_bytes/fs_write/http_request/http_get_json/python_run/git/metrics/open_terminal/open_folder` 调用受控能力；未声明时高风险门面被拒绝并记入日志。原有内置插件仍视为可信以保持兼容。这是"声明 + 门面校验 + 用户披露"，不是操作系统级沙箱。
- **任务与下载（K-06/K-05）**：`ctx.run_task(title, fn, cancellable=True)` 返回任务快照，`fn(handle)` 可调用 `handle.update(detail="…", progress=0..100)`、`handle.check_cancel()`、`handle.bind_process(proc)`；`ctx.enqueue_download(url, target_dir, filename, expected_sha256=…)` 只允许写入模型目录白名单，支持断点、暂停/继续/取消与校验。
- **服务与事件（K-11）**：`ctx.provide_service(name, obj)`、`ctx.consume_service(name, provider_plugin=None)`、`ctx.list_services()`；`ctx.emit("pluginId:event", payload)`（事件名必须以本插件 id 为前缀）与 `ctx.on("otherPlugin:event", fn)`，插件退役/重载时自动清理订阅与提供。
- **UI 贡献点（K-23）**：manifest 可选 `ui: {"titlebar":[{id,label,url,title?,order?}], "status":[...]}` 或运行期 `ctx.register_ui_slot(kind, item)`（`url` 只能指向 `/plugin/<id>/...`）；`ctx.register_drop({id,label,accept,url})` 登记拖入规则，`accept` 支持扩展名（`.json`）与 MIME（`text/plain`、`image/*`），`url` 必须属于 `/api/<id>/`。
- **本地插件包（K-21）**：`POST /api/plugins/install-local`（仅本机管理员；`{archive_base64, confirm:true, upgrade?:true}`）与 `POST /api/plugins/rollback`（`{id, confirm:true}`）；zip 需根目录含 `manifest.json`，严格拒绝链接/特殊文件/重复名/越界/超限，预装内置插件不可覆盖；已通过校验但加载失败时自动撤销安装或回滚上一版。
- **路由权限装饰**：对敏感插件路由设置 `handler.local_browser_only = True`（要求本机回环来源与同源浏览器请求）仍是最低要求；写操作还需校验 `confirm: true` 并由 `ctx.run_task` 执行。
- **诊断**：`ctx.log(msg)` 写入每插件 300 条环形日志（自动脱敏凭据）；`GET /api/plugins/logs`、`POST /api/plugins/logs/clear`、`GET /api/plugins/diagnostics`、`POST /api/plugins/reload` 仅限本机管理员。
