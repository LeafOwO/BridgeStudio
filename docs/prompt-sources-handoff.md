# 提示词来源接入交接 · 第一期

基于 BridgeStudio 0.21.8 的 368d1719db86。先复用现有 prompt 插件完成单次预览，后续可接独立自研来源。本文供接手开发者查阅，不进便携包。用户操作见[创作中心说明](../plugins/creative_studio/README.md)。

## 已完成

- 创作中心 → 资料库 → 素材 → 随机搭配。来源可选已注册的本地池或独立安装的 Anima 衣橱 V6。打开面板只列本地池，点击抽取才访问所选来源。改种子或来源会使上次结果失效。确认后调用 addText 新增当前页段落，沿用工坊自动保存。未启用 prompt 插件时该入口无法使用。
- [服务](../py/agentbridge/services/prompt_sources.py) 中的 SOURCES 将来源 ID 映射到抽取函数和允许的附加参数。pool 复用 prompt.random_scene。wardrobe 经 ComfyClient 访问当前实例，只允许回环地址，关闭代理与重定向，单次响应上限 512 KiB。按上游 [V6 接口](https://github.com/lingdongbudong/Comfyui-Anima-Wardrobe-V6/blob/5b9ada45489056d6d0c971c9ec4228e38b9e17f2/__init__.py) 先查 health，再调用 roll。仅请求 sfw，关闭自动选角和场景，实际分级必须是整数 0。仍须人工审阅。
- [Web 路由](../plugins/prompt/plugin.py) 仅本机管理员同源访问，成功响应 no-store。不对 Agent 网关开放。POST /api/prompt/v1/sources 返回 pools 列表，POST /api/prompt/v1/preview 接收下方任一对象。CLI 与 Web 共用 preview，返回 source、seed、text、summary，衣橱另有 version 和 real_level。
- [界面](../plugins/creative_studio/static/library.js) 的 promptPreview 负责来源选择和迟到响应检查。保留原有 prompt random、prompt gen、batch gen 入口和基础工作流。后两者仍需另装旧引擎，不会自动改用本次适配器。
- 无数据库迁移，不复制第三方代码、预设、图片或节点，不自动下载安装。此 PR 未取得额外授权。对外发行前核对[上游条款](https://github.com/lingdongbudong/Comfyui-Anima-Wardrobe-V6/blob/5b9ada45489056d6d0c971c9ec4228e38b9e17f2/NOTICE.md)，确认专用客户端、展示和缓存许可范围。

```json
{"source":"pool","pool":"demo","seed":0}
```

```json
{"source":"wardrobe","seed":42}
```

种子省略时自动生成，范围为 0 至 2^53−1，和工作流采样种子独立。当前仅在预览和 API 返回中展示种子，追加段落只保存标题和正文。

## 复核与回退

在隔离源码副本中使用 CI 同款 Windows、Python 3.14、Node 24 和 requirements.txt。

```powershell
python -I -B -X utf8 tests/test_prompt_sources.py
node --test tests/creative.test.cjs
python -I -B -X utf8 tools/build_manual.py
python -I -B -X utf8 tools/source_release.py --check
python -I -B -X utf8 tests/run_release.py
```

本次标准配置全量通过 984 项 Python、250 项 JS 和 73 项语法检查。单独的 Python 3.12.10 环境下，新 Python 测试通过，全套运行在 test_inspector.py 深层嵌套 JSON 用例失败，未改该模块。源码 ZIP 校验通过。用解压副本、真实 Bridge HTTP 与模拟衣橱服务确认管理员成功、只读和跨源 403、CLI 与 Web 同结果。自动测试全部使用合成数据。未验证真实浏览器交互、用户实例、真实 V6 联网调用或出图。

回退时撤销本期提交，重启并刷新页面。已追加内容是普通文稿段落，可手动删除。不要清空资料库或用户配置。

## 下一期建议顺序

1. 在隔离实例验证真实 V6 安装与缺失两种状态。浏览器检查预览、取消、换页、防重复插入和原稿保留。确认服务不可用仍能抽本地池。将 sources 扩展为来源描述列表，让前端按可用性展示提示，避免为每个新来源硬编码界面。
2. 在 [batch.build_jobs](../py/agentbridge/services/batch.py) 之前增加显式来源的批量预览。先生成去重的 picks，数量不足时提示用户。按批次和序号保存最终正文、哈希、版本、抽词种子和生效配置，再由用户确认入队。build_jobs 只复制固定字段，注意快照的保存与恢复。重跑用已确认正文，禁止再次抽词。
3. 增加 contract 和 roll-options 的版本检查、只读目录、角色筛选、段落锁定。服装启用态是上游全局状态，禁止按任务切换。不要直接将文本写进连线输入。角色触发词允许内部逗号。
4. 独立实现自研来源，使用自有或明确获授权的素材。当前来源仅是内部注册表，插件级动态发现、跨页角色一致性、双向写回和 PNG 追溯均未实现。
