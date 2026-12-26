"""Render the offline reading copies from the release's Markdown subset."""
import argparse
import html
from pathlib import Path
import posixpath
import re

ROOT = Path(__file__).resolve().parents[1]
HUMAN = '00-使用与维护手册.html'
ASSISTANT = '01-给AI的操作与维护指南.txt'
# Stable fragment names let a support reply point to one specific chapter.
PAGES = [
    ('使用', 'start', '安装与首次登录', 'docs/quickstart.md'),
    ('使用', 'use', '从看图到生成', 'docs/user.md'),
    ('使用', 'features', '功能与插件速查', 'docs/features.md'),
    ('使用', 'creative-studio', '创作工坊 B+', 'plugins/creative_studio/README.md'),
    ('使用', 'previz-guide', '构图预演（试验版）', 'docs/previz.md'),
    ('维护', 'care', '停机、备份与迁移', 'docs/maintenance.md'),
    ('维护', 'fix', '按症状排障', 'docs/troubleshooting.md'),
    ('维护', 'restore', '更新、卸载与恢复', 'docs/upgrade.md'),
    ('维护', 'security', '隐私与登录安全', 'SECURITY.md'),
    ('AI 助手', 'ai', '交给 AI 的操作指南', 'FOR_AI.md'),
    ('AI 助手', 'workflow-adapt', '工作流适配与优化', 'docs/workflow-adaptation.md'),
    ('AI 助手', 'protocol', '标准流协议与错误', 'docs/agent-gateway.md'),
    ('扩展', 'view', '查看器', 'plugins/viewer/README.md'),
    ('扩展', 'intake', '入库与去重', 'plugins/intake/README.md'),
    ('扩展', 'style', '画风与覆盖', 'plugins/style/README.md'),
    ('扩展', 'workflow', '工作流工具台', 'plugins/toolflow/README.md'),
    ('扩展', 'lora', 'LoRA 中心', 'plugins/lora_hub/README.md'),
    ('扩展', 'tag-library', '画师与图鉴', 'plugins/tag_library/README.md'),
    ('扩展', 'previz', '构图预演插件', 'plugins/previz/README.md'),
    ('扩展', 'civitai', 'Civitai 中心', 'plugins/civitai_hub/README.md'),
    ('扩展', 'qqcollect', '群聊采集器（独立版，试验版）', 'plugins/qqcollect/README.md'),
    ('扩展', 'inbox', '群聊采集箱（AstrBot 版）', 'plugins/qqinbox/README.md'),
    ('扩展', 'inspector', 'ComfyUI 节点', 'companions/ComfyUI-Image-Meta-Inspector/README.md'),
    ('扩展', 'bot', 'AstrBot 适配器', 'companions/astrbot_plugin_studio_inbox/README.md'),
    ('开发', 'desktop', '桌面端与维护工具', 'companions/desktop/README.md'),
    ('开发', 'plugins', '插件开发', 'docs/plugin-dev.md'),
    ('开发', 'plugin-manage', '插件管理', 'docs/plugin-management.md'),
    ('开发', 'workers', '独立进程', 'docs/workers.md'),
    ('开发', 'ai-upgrade', '给 AI 的版本升级', 'docs/ai-upgrade.md'),
    ('开发', 'build', '构建与回归', 'docs/release.md'),
    ('开发', 'licenses', '许可与再分发', 'THIRD_PARTY.md'),
    ('开发', 'changes', '版本变更', 'CHANGELOG.md'),
]
ANCHORS = {name: '#' + key for _, key, _, name in PAGES}
ANCHORS.update({'README.md': '#home', 'docs/README.md': '#contents', HUMAN: '#home'})
ESC = html.escape


def read(path):
    return (ROOT / path).read_text(encoding='utf-8-sig')


def inline(line, source):
    def token(m):
        code, bold, label, dest = m.groups()
        if code is not None:
            return '<code>' + ESC(code) + '</code>'
        if bold is not None:
            return '<strong>' + inline(bold, source) + '</strong>'
        if not dest.startswith('https://'):
            path = posixpath.normpath(posixpath.join(posixpath.dirname(source), dest))
            if path.startswith(('../', '/')) or ':' in path or not (ROOT / path).is_file():
                raise ValueError('Bad manual link: ' + path)
            dest = ANCHORS.get(path, path)
            if path.endswith('.md') and not dest.startswith('#'):
                raise ValueError('Missing manual section: ' + path)
        return '<a href="' + ESC(dest) + '">' + ESC(label) + '</a>'
    output, pos = [], 0
    for m in re.finditer(r'`([^`]+)`|\*\*(.+?)\*\*|\[([^\]]+)\]\(([^)]+)\)', line):
        output.extend([ESC(line[pos:m.start()]), token(m)])
        pos = m.end()
    return ''.join(output) + ESC(line[pos:])


def chapter(key, path):
    lines = iter(read(path).strip().splitlines())
    first = next(lines)
    if not first.startswith('# '):
        raise ValueError('Missing document title: ' + path)
    blocks, sub, listing = [], [], ''
    for line in lines:
        kind = 'ul' if line.startswith('- ') else 'ol' if re.match(r'^\d+\. ', line) else ''
        if listing != kind:
            if listing:
                blocks.append('</' + listing + '>')
            listing = kind
            if listing:
                blocks.append('<' + listing + '>')
        if not line:
            continue
        if line.startswith('```'):
            code = []
            for item in lines:
                if item == '```':
                    break
                code.append(item)
            else:
                raise ValueError('Unclosed code fence in ' + path)
            blocks.append('<div class="lang">' + ESC(line[3:]) + '</div><pre><code>' + ESC('\n'.join(code)) + '</code></pre>')
        elif line.startswith('## '):
            anchor = key + '-' + str(len(sub) + 1)
            title = inline(line[3:], path)
            sub.append(f'<a href="#{anchor}">{title}</a>')
            blocks.append(f'<h3 id="{anchor}">{title}</h3>')
        elif kind:
            blocks.append('<li>' + inline(line.split(' ', 1)[1], path) + '</li>')
        elif line.startswith('|'):
            rows = [line]
            for row in lines:
                if not row.strip():
                    break
                if not row.startswith('|'):
                    raise ValueError('Expected empty line after table in ' + path)
                rows.append(row)
            blocks.append('<table>')
            for i, row in enumerate(rows):
                if i == 1:
                    continue
                tag = 'th' if not i else 'td'
                blocks.append('<tr>' + ''.join(f'<{tag}>' + inline(cell.strip(), path) + f'</{tag}>' for cell in row.strip('|').split('|')) + '</tr>')
            blocks.append('</table>')
        elif line.startswith('> '):
            blocks.append('<blockquote>' + inline(line[2:], path) + '</blockquote>')
        else:
            blocks.append('<p>' + inline(line, path) + '</p>')
    if listing:
        blocks.append('</' + listing + '>')
    toc = '<div class="toc">' + ''.join(sub) + '</div>' if sub else ''
    return (f'<section id="{key}"><a class="back" href="#home">回到首页 ↑</a><h2>' + inline(first[2:], path) +
            '</h2>' + toc + '\n'.join(blocks) + '</section>')


STYLE = '''
*{box-sizing:border-box}html{scroll-padding:20px;color-scheme:light dark;--bg:#f3f6f6;--paper:white;--ink:#193145;--muted:#476375;--link:#075d64;--edge:#cedcdd;--wash:#e7f4f1}
@media(prefers-color-scheme:dark){html{--bg:#0f1b26;--paper:#172836;--ink:#e4eff3;--muted:#b1c9cf;--link:#80ddd7;--edge:#375260;--wash:#1e3a42}}
body{margin:0 auto;max-width:1230px;display:grid;grid-template-columns:240px minmax(0,1fr);font:16px/1.82 system-ui,'Microsoft YaHei',sans-serif;background:var(--bg);color:var(--ink)}
a{color:var(--link);text-underline-offset:.2em}a:focus-visible{outline:3px solid #d78325}nav{padding:20px 12px 50px;max-height:100vh;position:sticky;top:0;overflow:auto}nav a,nav b{display:block;text-decoration:none;padding:4px 12px;border-radius:6px;font-size:14px}nav b{padding-top:16px;color:var(--muted)}nav a:hover,.toc a:hover{background:var(--wash);text-decoration:underline}
main{padding:20px;min-width:0;overflow-wrap:anywhere}header,section{padding:clamp(19px,4vw,46px);margin:0 0 18px;border:1px solid var(--edge);border-radius:16px;background:var(--paper)}header{background:#12394b;color:white;border:none}header p{color:#d6eaec}header small{color:#9ce1d4;letter-spacing:.12em}h1,h2,h3{line-height:1.42;text-wrap:balance}h1{font-size:clamp(27px,4vw,40px);margin:14px 0}h2{font-size:25px;margin:0 0 18px}h3{font-size:19px;margin:28px 0 8px;color:var(--link)}:target:not(body){outline:2px solid #36a897;outline-offset:4px}p,ul,ol{margin:10px 0 13px}li{padding:3px 0}ul,ol{padding-left:1.45em}li::marker{color:var(--link);font-weight:bold}
.cards{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-top:22px}.cards a{display:block;background:#f1fcf9;border-radius:9px;padding:15px;color:#154953;text-decoration:none}.cards a:hover{text-decoration:underline;background:#ceeee7}.cards span{display:block;font-size:14px;color:#345664}.back{float:right;font-size:13px;margin:3px 0 8px 12px}.toc{display:flex;gap:5px 16px;flex-wrap:wrap;font-size:14px;padding-bottom:14px;margin:0 0 16px;border-bottom:1px solid var(--edge)}
code{font:0.91em/1.65 Consolas,monospace;background:var(--wash);padding:.08em .22em;border-radius:4px}pre{background:#122739;color:#ebf5fa;overflow:auto;padding:15px;border-radius:0 0 8px 8px;margin:0 0 15px}pre code{background:none;padding:0}.lang{color:#b6dedb;background:#214255;padding:3px 15px;font-size:12px;border-radius:8px 8px 0 0}blockquote{margin:15px 0;background:var(--wash);border-left:4px solid #29958b;padding:12px 18px}table{width:100%;border-collapse:collapse;font-size:15px}th,td{text-align:left;vertical-align:top;border:1px solid var(--edge);padding:8px 11px}th{background:var(--wash)}
@media(max-width:850px){body{display:flex;flex-direction:column}nav{position:static;max-height:none;order:2;columns:2}main{padding:10px}.cards{grid-template-columns:1fr}header a[href="#contents"]{display:inline-block}}
@media print{body{display:block;background:white;color:black}nav,.cards,.back,.toc{display:none}section,header{border:none;break-before:page;background:white!important;color:black!important;padding:0}pre{white-space:pre-wrap;overflow-wrap:anywhere}p,a,code,header p,header small,h3,pre,.lang{color:black!important;background:white!important}}
'''


def render():
    version = re.search(r'__version__ = "([^"]+)"', read('py/agentbridge/__init__.py'))[1]
    menu = ['<a href="#home"><strong>Bridge Studio</strong> · 首页</a>']
    chapters, last = [], None
    for group, key, label, name in PAGES:
        if group != last:
            menu.append('<b>' + ESC(group) + '</b>')
        last = group
        menu.append(f'<a href="#{key}">{ESC(label)}</a>')
        chapters.append(chapter(key, name))
    page = f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Bridge Studio {version} · 使用与维护手册</title><style>{STYLE}</style></head>
<body id="home"><nav id="contents" aria-label="章节目录">{''.join(menu)}</nav><main>
<header><small>BRIDGE STUDIO　/　{version}　·　离线文档</small><h1>使用与维护手册</h1>
<p>本地整理素材、保存配方、检查工作流，再按需连接 ComfyUI。阅读本页无需启动程序或登录。按 Ctrl + F 搜索症状或命令。</p>
<div class="cards">
<a href="#start"><strong>第一次使用</strong><span>选包、解压、启动与登录设置</span></a>
<a href="#use"><strong>日常创作</strong><span>从一张图到入库、预检与重抽</span></a>
<a href="#care"><strong>维护与迁移</strong><span>停机、备份、升级和回退</span></a>
<a href="#fix"><strong>遇到问题</strong><span>白屏、空库、缺参数或没有回执</span></a>
<a href="#ai"><strong>交给 AI</strong><span>只读查询、授权范围和结果核对</span></a>
<a href="#build"><strong>开发与发行</strong><span>插件维护、双包构建和隔离验收</span></a>
</div><p><a href="#contents" style="color:white">全部章节</a>　<a href="#restore" style="color:white">卸载与恢复</a>　<a href="#features" style="color:white">插件速查</a></p></header>
{''.join(chapters)}</main></body></html>\n'''
    text = read('FOR_AI.md').strip() + '\n\n' + read('docs/agent-gateway.md').strip()
    text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'\1（\2）', text)
    text = re.sub(r'^#+ ', '', text, flags=re.M)
    text = re.sub(r'^```\w*\n?', '', text, flags=re.M).replace('**', '').replace('`', '')
    return {HUMAN: page.encode('utf8'), ASSISTANT: (text.rstrip() + '\n').replace('\n', '\r\n').encode('utf-8-sig')}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, help='Write to a new review directory; default: verify committed copies')
    args = parser.parse_args()
    copies = render()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=False)
    for name, data in copies.items():
        if args.out:
            with (args.out / name).open('xb') as handle:
                handle.write(data)
        elif (ROOT / name).read_bytes() != data:
            raise SystemExit('Stale reading copy: ' + name)
        print(name, len(data), 'bytes')
