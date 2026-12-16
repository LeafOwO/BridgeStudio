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

插件被设置页关闭后不再加载，不注册命令、路由、静态资源、面板、钩子、能力，也不启动独立进程；需要跨插件联动的代码应把对方插件视为可选，并在能力不存在时给出可读降级。卸载会把插件目录移入数据目录归档并保留关闭标记，不会删除用户数据或 `.state` 内容。
