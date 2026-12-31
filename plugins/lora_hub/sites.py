"""Public catalog adapters. Only a user-initiated lookup sends a search term or digest."""
from __future__ import annotations

import ipaddress
import json
import re
import time
from urllib.parse import urlsplit

from agentbridge import plugins
from agentbridge.output import CliError
from agentbridge.services import lora

_CIV = 'https://civitai.com'
_HF = 'https://huggingface.co'
_REPO = re.compile(r'[\w.-]+/[\w.-]+', re.ASCII)
_MAX_BYTES = 8 * 1024 * 1024


def _text(s, limit=160):
    if not isinstance(s, str) or re.search(r'(?i)(?:\b[a-z]:[\\/]|[\\\x00-\x1f\ud800-\udfff]|https?://|^\s*/|file:|bearer\s)', s):
        return ''
    return s.strip()[:limit]


def _strings(values, limit=100):
    return [s for value in values[:48] if (s := _text(value, limit))] if isinstance(values, list) else []


def _number(value):
    return value if type(value) is int and 0 < value < 2 ** 53 else None


def _repo(value):
    return (isinstance(value, str) and len(value) <= 192 and bool(_REPO.fullmatch(value))
            and all(not part.startswith(('.', '-')) and '..' not in part for part in value.split('/')))


def _get(url, params=None):
    import requests
    deadline = time.monotonic() + 18
    try:
        with requests.Session() as client:
            client.trust_env = False
            with client.get(url, params=params, timeout=(4, 8), allow_redirects=False, stream=True,
                            headers={'Accept': 'application/json', 'Accept-Encoding': 'identity'}) as response:
                if response.status_code == 404:
                    raise CliError('missing', '站点没有找到对应的公开记录。')
                if response.status_code != 200 or response.headers.get('Content-Encoding', 'identity') != 'identity':
                    raise CliError('upstream', '站点拒绝访问或返回了不支持的响应，请打开原站查看。')
                if int(response.headers.get('Content-Length', 0)) > _MAX_BYTES:
                    raise CliError('upstream', '站点结果过大。')
                raw = bytearray()
                for chunk in response.iter_content(32768):
                    if len(raw) + len(chunk) > _MAX_BYTES or time.monotonic() > deadline:
                        raise CliError('upstream', '站点响应超时或结果过大。')
                    raw.extend(chunk)
                return json.loads(raw)
    except (requests.RequestException, ValueError, RecursionError, OSError):
        raise CliError('upstream', '未能读取站点公开数据；可稍后重试或手工关联原页。') from None


def _civitai(mid, title, tags, version):
    vid = _number(version.get('id'))
    base = _text(version.get('baseModel'))
    if base.casefold() in ('other', 'unknown'):
        base = ''
    return dict(provider='civitai', model_id=mid, version_id=vid,
                url=f'{_CIV}/models/{mid}' + (f'?modelVersionId={vid}' if vid else ''),
                title=_text(title) or f'Civitai #{mid}', base_model=base,
                words=_strings(lora.trigger_words(version), 256), tags=_strings(tags))


def search(provider, q):
    if not isinstance(q, str) or not q.strip() or len(q) > 128 or not _text(q):
        raise CliError('bad_param', '请输入不含本机路径的站点关键词。')
    items = []
    if provider == 'civitai':
        data = _get(_CIV + '/api/v1/models', dict(query=q.strip(), types='LORA', limit=16, nsfw='false'))
        rows = data.get('items') if isinstance(data, dict) else None
        if isinstance(rows, list):
            for row in rows[:16]:
                if not isinstance(row, dict) or not (mid := _number(row.get('id'))):
                    continue
                versions = row.get('modelVersions')
                first = versions[0] if isinstance(versions, list) and versions and isinstance(versions[0], dict) else {}
                items.append(_civitai(mid, row.get('name'), row.get('tags'), first))
    elif provider == 'huggingface':
        rows = _get(_HF + '/api/models', dict(search=q.strip(), filter='lora', limit=24))
        if isinstance(rows, list):
            for row in rows[:24]:
                if not isinstance(row, dict) or not _repo(repo := row.get('id')):
                    continue
                items.append(dict(provider=provider, title=repo, url=f'{_HF}/{repo}', tags=_strings(row.get('tags')),
                                  model_id=repo, words=[], base_model=''))
    else:
        raise CliError('bad_param', '请选择支持的站点。')
    if not isinstance(rows, list):
        raise CliError('upstream', '站点返回的列表格式不兼容。')
    return {'items': items}


def _manual(url):
    if not isinstance(url, str) or len(url) > 512 or re.search(r'[\s\\\x00-\x1f\x7f]', url):
        raise CliError('bad_param', '请填写公开 HTTPS 模型页。')
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ''
        if (parsed.scheme != 'https' or parsed.netloc.lower() != host or not re.fullmatch(r'[a-z0-9.-]+\.[a-z]{2,}', host)
                or host.endswith(('.local', '.localhost', '.internal')) or parsed.fragment
                or (parsed.query and not (host in ('civitai.com', 'www.civitai.com') and re.fullmatch('modelVersionId=[0-9]+', parsed.query)))):
            raise ValueError
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return dict(provider='manual', title=host, url=parsed.geturl(), matched_by='manual', tags=[], words=[], base_model='')
    except ValueError:
        pass
    raise CliError('bad_param', '仅接受不含登录信息、令牌、片段或未知查询参数的公开 HTTPS 链接。')


def _cover(version):
    images = version.get('images')
    if not isinstance(images, list) or not images:
        return {'image': '', 'warning': '该版本没有公开预览。'}
    fields = ('url', 'type', 'nsfw', 'nsfwLevel')
    candidates = [{k: row[k] for k in fields if k in row} for row in images[:32] if isinstance(row, dict)]
    try:
        data = plugins.call_capability('civitai.cover', {'images': candidates}, plugin='civitai_hub')['result']
    except CliError as exc:
        message = '启用 Civitai 中心后可读取封面。' if exc.code == 'capability_not_found' else 'Civitai 封面获取失败。'
        return {'image': '', 'warning': message}
    return {'image': data['image'], 'warning': '' if data['image'] else '该版本没有可用静态预览。'}


def file_hashes(version):
    files = version.get('files')
    if not isinstance(files, list):
        return set()
    hashes = (f['hashes'].get('SHA256') for f in files if isinstance(f, dict) and isinstance(f.get('hashes'), dict))
    return {h.lower() for h in hashes if isinstance(h, str) and re.fullmatch('[a-fA-F0-9]{64}', h)}


def match(provider, sha, url='', *, cover=False):
    if not isinstance(sha, str) or not re.fullmatch('[a-f0-9]{64}', sha):
        raise CliError('bad_param', '需要完整的 SHA-256。')
    if provider == 'manual':
        return {**_manual(url), 'time': int(time.time())}
    if provider == 'civitai':
        version = _get(_CIV + '/api/v1/model-versions/by-hash/' + sha)
        if isinstance(version, dict) and (mid := _number(version.get('modelId'))) and _number(version.get('id')):
            if sha in file_hashes(version):
                model = version.get('model')
                model = model if isinstance(model, dict) else {}
                record = _civitai(mid, model.get('name') or version.get('name'), model.get('tags'), version)
                source = {**record, 'matched_by': 'sha256', 'time': int(time.time())}
                if cover:
                    return {'source': source, **_cover(version)}
                return source
    elif provider == 'huggingface':
        page = _manual(url)
        repo = urlsplit(page['url']).path.strip('/')
        if page['title'] != 'huggingface.co' or not _repo(repo):
            raise CliError('bad_param', '请粘贴 Hugging Face 仓库首页（作者/仓库）。')
        data = _get(_HF + '/api/models/' + repo, {'blobs': 'true'})
        files = data.get('siblings') if isinstance(data, dict) and data.get('id') == repo else None
        if isinstance(files, list) and any(isinstance(f, dict) and isinstance(f.get('lfs'), dict)
                                           and str(f['lfs'].get('sha256')).lower() == sha for f in files):
            return dict(provider=provider, title=repo, url=f'{_HF}/{repo}', matched_by='sha256', model_id=repo,
                        version_id=_text(data.get('sha')), time=int(time.time()), tags=_strings(data.get('tags')),
                        words=[], base_model='')
    else:
        raise CliError('bad_param', '不支持的来源。')
    raise CliError('missing', '没有找到 SHA-256 完全一致的文件，未建立自动关联。')
