"""Bounded, one-shot chat completions. The optional key lives only in memory."""
import hashlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

from agentbridge.output import CliError
from agentbridge.win_dpapi import dpapi as _shared_dpapi
from .store import identity, require, string

TIMEOUT = 15
MAX_RESPONSE = 65536


def endpoint(raw):
    value = string(raw, 512).strip().rstrip('/')
    require(re.fullmatch(r'[\x21-\x7e]+', value) and not any(c in value for c in r'\?#@%'),
            '请填写不含凭据、查询串或片段的 API 基址。')
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:
        raise CliError('bad_param', 'API 基址无效。') from None
    require(host and port != 0 and not url.netloc.endswith(':') and
            re.fullmatch(r'[a-z0-9.:-]+', host) and re.fullmatch(r'[a-zA-Z0-9/._~-]*', url.path)
            and '..' not in url.path.split('/') and not url.path.endswith('/chat/completions'),
            '请填写 API 基址，例如 https://example.com/v1，不要加 /chat/completions。')
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = host == 'localhost'
    require(url.scheme == 'https' or (local and url.scheme == 'http'), '除本机回环外只允许 HTTPS。')
    return value


def field(value, limit):
    value = string(value, limit).strip()
    require(value and value.isprintable(), '请填写模型和目标语言。')
    return value


def _allowed_https_ip(host, port):
    """解析并固定公网/本机回环 IP，拒绝私网、链路本地与保留地址。"""
    try:
        ip = ipaddress.ip_address(str(host).split('%', 1)[0])
        if getattr(ip, 'ipv4_mapped', None) is not None:
            ip = ip.ipv4_mapped
        if not (ip.is_global or ip.is_loopback):
            raise CliError('bad_param', 'API 基址必须指向公网地址。')
        return str(ip)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise CliError('bad_param', 'API 基址域名无法解析。') from None
    ips = []
    for info in infos:
        addr = str(info[4][0]).split('%', 1)[0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if getattr(ip, 'ipv4_mapped', None) is not None:
            ip = ip.ipv4_mapped
        if not (ip.is_global or ip.is_loopback):
            raise CliError('bad_param', 'API 基址解析到内网或保留地址。')
        ips.append(str(ip))
    if not ips:
        raise CliError('bad_param', 'API 基址域名无法解析。')
    return ips[0]


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._pinned_ip = ip

    def connect(self):
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise


def complete(settings, key, text, limiter):
    url = urlsplit(endpoint(settings['base_url']))
    body = json.dumps({'model': settings['model'], 'stream': False, 'messages': [
        {'role': 'system', 'content': '只翻译用户提供的文字，保留权重和分隔符，只输出译文。目标语言：' + settings['target']},
        {'role': 'user', 'content': text}]}, ensure_ascii=False).encode('utf-8')
    require(len(body) <= 32768, '选中文字过长，请分段翻译。')
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json', 'Connection': 'close'}
    if key:
        headers['Authorization'] = 'Bearer ' + key
    # HTTPConnection does not follow redirects or consult environment proxies. Bound DNS,
    # slow headers and chunked streams together, not just individual socket reads.
    done = threading.Event()
    deadline = time.monotonic() + TIMEOUT
    output = []
    sockets = []
    holder = {}

    def run():
        conn = None
        try:
            if url.scheme == 'https':
                port = url.port or 443
                ip = _allowed_https_ip(url.hostname, port)
                conn = _PinnedHTTPSConnection(url.hostname, port, ip, TIMEOUT)
            else:
                conn = http.client.HTTPConnection(url.hostname, url.port, timeout=TIMEOUT)
            holder['conn'] = conn
            conn.connect()
            sockets.append(conn.sock)
            if time.monotonic() >= deadline:
                return
            conn.request('POST', url.path + '/chat/completions', body=body, headers=headers)
            with conn.getresponse() as response:
                if response.status != 200 or response.getheader('Content-Encoding', 'identity') != 'identity':
                    return
                if response.length is not None and response.length > MAX_RESPONSE:
                    return
                raw = response.read(MAX_RESPONSE + 1)
                if len(raw) > MAX_RESPONSE or response.length:
                    return
                result = json.loads(raw.decode('utf-8'))['choices'][0]['message']['content']
                if (isinstance(result, str) and 0 < len(result) <= 8000 and result.strip()
                        and '\0' not in result and not (key and key in result)):
                    result.encode('utf-8')
                    output.append(result.strip())
        except Exception:
            # Never surface upstream text, headers or exception strings.
            pass
        finally:
            if conn is not None:
                conn.close()
            limiter.release()
            done.set()

    if not limiter.acquire(blocking=False):
        raise CliError('busy', '已有翻译进行中，请稍后操作。')
    try:
        threading.Thread(target=run, daemon=True, name='annotation-translation').start()
    except Exception:
        limiter.release()
        raise
    if not done.wait(max(0, deadline - time.monotonic())):
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        raise CliError('timeout', '翻译超时，本次未重试。')
    if not output:
        raise CliError('translation_failed', '翻译失败，请检查基址、模型和密钥或缩短选文。')
    return output[0]


def _dpapi(value, base, decrypt=False):
    """Windows current-user DPAPI; entropy binds the ciphertext to this exact base URL."""
    return _shared_dpapi(value, "annotations:" + base, decrypt=decrypt)


class Translator:
    def __init__(self, store, limiter):
        self.store = store
        self.limiter = limiter
        self.lock = threading.Lock()
        self._bound = ('', '', '')

    def _secret(self, current):
        if self._bound[:2] == (current.get('revision', ''), current['base_url']):
            return self._bound[2]
        if current.get('protected'):
            try:
                return _dpapi(current['protected'], current['base_url'], True).decode('ascii')
            except Exception:
                return ''
        return ''

    def settings(self, data=None):
        import secrets
        with self.lock:
            current = self.store.settings()
            key = self._secret(current)
            fallback = False
            if data is not None:
                require(isinstance(data, dict) and set(data) <= {
                    'base_url', 'model', 'target', 'key', 'clear_key', 'remember'})
                base = endpoint(data.get('base_url'))
                new_key = string(data.get('key', ''), 1024).strip()
                require(not new_key or re.fullmatch(r'[!-~]+', new_key), '密钥格式无效。')
                require(type(data.get('clear_key', False)) is bool
                        and not (new_key and data.get('clear_key'))
                        and type(data.get('remember', False)) is bool)
                if data.get('clear_key') or base != current['base_url']:
                    key = ''
                elif current.get('needs_key') and not key and not new_key:
                    raise CliError('bad_param', '当前密钥不可用，请重新输入或显式清除。')
                key = new_key or key
                config = dict(base_url=base, model=field(data.get('model'), 128),
                              target=field(data.get('target'), 48), revision=secrets.token_hex(16),
                              protected=None, needs_key=bool(key))
                if key and data.get('remember'):
                    try:
                        config['protected'] = _dpapi(key.encode('ascii'), base)
                    except Exception:
                        fallback = True
                current = self.store.settings(config)
                self._bound = (current['revision'], base, key)
            return dict(base_url=current['base_url'], model=current['model'], target=current['target'],
                        has_key=bool(key), configured=bool(current['base_url']),
                        remembered=bool(current.get('protected') and key), fallback=fallback,
                        unavailable=bool((current.get('protected') or current.get('needs_key')) and not key),
                        revision=current.get('revision', ''))

    def translate(self, data):
        kind, key = identity(data)
        require(set(data) <= {'type', 'id', 'text', 'revision'} and 'text' in data,
                '只接受来源标识和选中文字。')
        text = string(data['text'], 6000)
        require(text.strip() and len(text.encode('utf-8')) <= 24000,
                '请选中 1–6000 字的待译文本。')
        with self.lock:
            settings = self.store.settings()
            require(settings['base_url'], '尚未配置翻译，请在本机「收藏与标记」中设置接口。')
            require(data.get('revision', settings.get('revision')) == settings.get('revision'),
                    '设置已更改，请重新打开翻译窗口。')
            secret = self._secret(settings)
            require(not (settings.get('needs_key') or settings.get('protected')) or secret,
                    '本进程没有可用密钥，请在本机重新输入、勾选记住，或为免密接口清除密钥。')
        result = complete(settings, secret, text, self.limiter)
        digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
        return self.store.update(dict(type=kind, id=key),
                                 translated=(result, digest, settings['target']))
