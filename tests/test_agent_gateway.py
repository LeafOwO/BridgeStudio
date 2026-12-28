"""Offline Agent tests. Real host + selected plugins, synthetic home, no service."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def fixture(app):
    def install(name):
        dest = app / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)

    install('bin/agent.cmd')
    for name in ('__init__ config plugins cli output registry pathsafe comfy remote workflow_store permissions plugin_logs plugin_settings '
                 'sqlite_util win_dpapi media_meta filelock plugin_catalog comfy_media '
                 'services/__init__ services/gallery services/queue services/queue_memory services/meta services/studio '
                 'services/run_api services/workflow').split():
        install('py/agentbridge/' + name + '.py')
    for plugin, extra in {'agent_gateway': '', 'queue': 'web_api.py', 'gallery': 'web_api.py shelf.py folders.py sharing.py metadata.py reroll.py reroll_map.py extra.py',
                          'annotations': 'store.py translate.py', 'style': 'service.py',
                          'studio': '', 'meta': ''}.items():
        for name in ['manifest.json', 'plugin.py', *extra.split()]:
            install(f'plugins/{plugin}/{name}')
        (app / 'plugins' / plugin / 'static').mkdir()
    (app / 'output' / 'set').mkdir(parents=True)
    (app / 'output' / 'set' / 'test.png').write_bytes(b'\x89PNG\r\n\x1a\n' + bytes(16))
    presets = app / '.state' / 'presets'
    presets.mkdir(parents=True)
    (presets / 'style.json').write_text(json.dumps({'ink': {'params': {'positive': '深蓝', 'negative': 'noise'}}}), 'utf-8')
    # Unreviewed capabilities can be listed, not called. Even trusted providers
    # can accidentally print, put internal data in errors or return oversized results.
    for name in ('foreign', 'intake', 'extractor', 'run'):
        target = app / 'plugins' / name
        target.mkdir()
        (target / 'manifest.json').write_text(json.dumps(dict(id=name, api=2)), 'utf-8')
        (target / 'plugin.py').write_text('''
from agentbridge.output import CliError
import os

def setup(ctx):
    print('do not publish setup')
    def get(data):
        print('do not publish provider')
        if data.get('q') == 'boom':
            raise CliError('bad_param', 'internal-canary', 'internal-canary', {'value':'internal-canary'})
        if data.get('q') == 'exit':
            raise SystemExit('internal-canary')
        if data.get('q') == 'huge':
            return {'items': [{'name': 'x' * 30000}] * 6}
        if data.get('q') == 'env':
            return {'items':[{'name': str(os.getcwd() == os.environ['AGENT_BRIDGE_ROOT'] and
                os.environ['AGENT_BRIDGE_HOME'] == os.getcwd() and 'INTAKE_VAULT' not in os.environ and 'TAG_LIBRARY_HOME' not in os.environ)}]}
        return {'items':[{'name':ctx.plugin_id,'password':'internal-canary', 'token':'internal-canary',
            'note':'api_key=internal-canary','url':'https://example.invalid/internal-canary',
            'text':'Bearer internal-canary', 'extra':{'name':'internal-canary'}}]}
    if ctx.plugin_id == 'run':
        ctx.register_capability('run.submit', lambda p:{'prompt_id':'abc','params':p,'status':'queued'},
                                admin_only=True, scope='local')
    else:
        ctx.register_capability('prompt.list', get, kind='source')
    if ctx.plugin_id == 'foreign':
        ctx.register_capability('gallery.favorite', get, kind='inventory', description='internal-canary')
''', 'utf-8')


def request(provider, name, payload=None, ident=1, **extra):
    return dict(id=ident, op='call', provider=provider, name=name, payload=payload or {}, **extra)


class GatewayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix='agent-test-')
        cls.addClassCleanup(temp.cleanup)
        cls.app = Path(temp.name).resolve() / '测试 Studio !'
        fixture(cls.app)
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            'SYSTEMROOT', 'COMSPEC', 'WINDIR', 'PATH', 'PATHEXT', 'TMP', 'TEMP', 'TMPDIR'}}
        env.update({k: str(cls.app) for k in ('AGENT_BRIDGE_ROOT', 'AGENT_BRIDGE_HOME',
                                            'HOME', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA')})
        env['PATH'] = str(Path(sys.executable).parent) + os.pathsep + env.get('PATH', '')
        cls.env = env
        cls.addClassCleanup(os.chdir, Path.cwd())
        os.chdir(cls.app)  # Unconfigured gallery roots are relative to the working directory.
        changes = patch.dict(os.environ, env, clear=True)
        changes.start()
        cls.addClassCleanup(changes.stop)
        sys.path.insert(0, str(cls.app / 'py'))
        cls.addClassCleanup(sys.path.pop, 0)
        from agentbridge import plugins
        with patch('sys.stdout', io.StringIO()):
            contexts = plugins.discover()
        cls.plugins = plugins
        cls.ctx = next(p for p in contexts if p.plugin_id == 'agent_gateway')
        import agentbridge_plugin_agent_gateway as gateway
        cls.g = gateway
        cls.script = cls.app / 'plugins' / 'agent_gateway' / 'plugin.py'

    def command(self, *options, use_cmd=False):
        if use_cmd:
            return [self.env['COMSPEC'], '/d', '/v:off', '/c', str(self.app / 'bin' / 'agent.cmd'), *options]
        return [sys.executable, '-I', '-B', '-X', 'utf8', str(self.script), *options]

    def process(self, *args, data=b'', rc=0, use_cmd=False):
        env = dict(self.env, AGENT_BRIDGE_ROOT=str(self.app / 'wrong'),
                   AGENT_BRIDGE_HOME=str(self.app / 'wrong'), INTAKE_VAULT='wrong', TAG_LIBRARY_HOME='wrong')
        proc = subprocess.run(self.command(*args, use_cmd=use_cmd), cwd=self.app.parent, env=env,
                              input=data, capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, rc, (proc.stderr[:300], proc.stdout[:300]))
        self.assertEqual(proc.stderr, b'')
        self.assertNotIn(b'internal-canary', proc.stdout)
        self.assertNotIn(b'do not publish', proc.stdout)
        self.assertFalse((self.app / 'wrong').exists())
        return proc.stdout

    def reply(self, obj, code=None):
        raw, status = self.g.respond(obj)
        self.assertNotIn(b'internal-canary', raw)
        result = json.loads(raw)
        self.assertEqual(result['ok'], code is None, result if len(raw) < 500 else len(raw))
        self.assertEqual(status, int(code is not None))
        if code:
            self.assertEqual(result['error']['code'], code)
            self.assertIsNone(result['data'])
        else:
            self.assertIsNone(result['error'])
            return result['data'].get('result', result['data'])

    def test_discovery_reports_registered_pairs_and_blocked_operations(self):
        data = json.loads(self.process('--list'))['data']
        self.assertIn('agent_gateway', data['providers'])
        caps = {(row['provider'], row['name']): row for row in data['capabilities']}
        for pair in [('gallery', 'gallery.list'), ('gallery', 'gallery.favorite'), ('queue', 'queue.detail'),
                     ('queue', 'queue.cancel_pending'), ('style', 'style.text'), ('annotations', 'annotations.query'),
                     ('annotations', 'annotations.update'), ('annotations', 'annotations.translate')]:
            self.assertTrue(caps[pair]['exposed'], pair)
        self.assertEqual(caps['annotations', 'annotations.translate']['access'], 'outbound')
        self.assertFalse(caps['foreign', 'gallery.favorite']['exposed'])
        self.assertFalse(caps['queue', 'queue.cancel']['exposed'])
        self.assertNotIn(('toolflow', 'workflow.run'), caps)
        self.assertFalse(self.ctx._routes or self.ctx._capabilities)

    def test_binary_one_shot_array_and_environment(self):
        values = [request('intake', 'prompt.list', {'q':'env'}, '中文'),
                  request('extractor', 'prompt.list', ident=2), dict(id='help', op='help')]
        output = json.loads(self.process(data=json.dumps(values, ensure_ascii=False).encode()))
        self.assertEqual([i['id'] for i in output], ['中文', 2, 'help'])
        self.assertEqual(output[0]['data']['result']['items'][0]['name'], 'True')
        self.assertEqual(output[1]['data']['result']['items'][0]['name'], 'extractor')
        self.assertEqual(output[2]['data']['limits']['batch'], self.g.MAX_BATCH)

    def test_fixed_windows_launcher_or_equivalent_script(self):
        windows = os.name == 'nt'
        self.assertTrue(json.loads(self.process('--help', use_cmd=windows))['ok'])
        self.assertTrue(json.loads(self.process('--list', use_cmd=windows))['ok'])
        response = self.process('--config', 'other', rc=2, use_cmd=windows)
        self.assertEqual(json.loads(response)['error']['code'], 'usage_error')
        self.assertTrue(json.loads(self.process(data=b'{"id":"test","op":"help"}', use_cmd=windows))['ok'])
        self.assertNotIn('%*', (self.app / 'bin/agent.cmd').read_text('utf-8'))

    def test_live_jsonl_flush_before_eof_and_stop(self):
        import threading
        with subprocess.Popen(self.command('--jsonl', use_cmd=os.name == 'nt'), cwd=self.app.parent,
                              env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as child:
            try:
                for n in (1, 2):
                    child.stdin.write(json.dumps(dict(id=n, op='help')).encode() + b'\n')
                    child.stdin.flush()
                    response = []
                    reader = threading.Thread(target=lambda: response.append(child.stdout.readline()), daemon=True)
                    reader.start()
                    reader.join(8)
                    self.assertFalse(reader.is_alive(), 'no output before EOF')
                    self.assertEqual(json.loads(response[0])['id'], n)
                child.stdin.close()
                self.assertEqual(child.wait(timeout=8), 0)
                self.assertEqual(child.stdout.read(), b'')
                self.assertEqual(child.stderr.read(), b'')
            finally:
                if child.poll() is None:
                    child.kill()

    def test_malformed_and_long_line_resync(self):
        lines = [b'\xff', b'{', b'{"id":0,"id":2}', b'{"id":9,"payload":NaN}',
                 b' ' * (self.g.MAX_INPUT + 30), b'{"id":7,"op":"help"}']
        output = self.process('--jsonl', data=b'\r\n'.join(lines), rc=1)
        rows = [json.loads(r) for r in output.splitlines()]
        self.assertEqual(len(rows), len(lines))
        self.assertEqual([r['error']['code'] for r in rows[:-1]], ['invalid_json'] * 4 + ['input_too_large'])
        self.assertTrue(rows[-1]['ok'])
        self.assertEqual(self.process('--jsonl'), b'')
        self.assertEqual(self.process(), b'')

    def test_batch_bounds_duplicate_and_error_isolation(self):
        repeated = dict(id='same', op='help')
        data = [repeated, repeated, request('intake', 'prompt.list', {'q':'boom'}, 3),
                request('intake', 'prompt.list', {'q':'exit'}, 4), dict(id=5, op='list')]
        rows = json.loads(self.process(data=json.dumps(data).encode(), rc=1))
        self.assertEqual([row['ok'] for row in rows], [True, False, False, False, True])
        self.assertEqual(rows[1]['error']['code'], 'duplicate_id')
        for raw in (json.dumps([repeated] * (self.g.MAX_BATCH + 1)).encode(), b'x' * (self.g.MAX_INPUT + 1)):
            self.assertEqual(json.loads(self.g.frame(raw)[0])['error']['code'], 'input_too_large')
        with patch.object(self.g, 'MAX_LINES', 2):
            out = io.BytesIO()
            self.g.serve(['--jsonl'], io.BytesIO(b'{"id":1,"op":"help"}\n' * 3), out)
            self.assertEqual(len(out.getvalue().splitlines()), 2)

    def test_block_unknown_or_unavailable_pairs_and_context_override(self):
        with patch.object(self.plugins, 'call_capability') as send:
            for name, provider in [('queue.cancel','queue'), ('queue.clear','queue'), ('queue.interrupt','queue'),
                                   ('gallery.favorite','foreign'), ('system.config','meta'),
                                   ('prompt.import_path','extractor'), ('exec','agent_gateway'),
                                   ('tag_library.search','tag_library')]:
                self.reply(request(provider, name, confirm=True), 'capability_not_exposed')
            self.reply(request('toolflow', 'workflow.run', {'id':'a'}, confirm=True), 'capability_not_found')
            for overrides in ({'role':'admin'}, {'config':'x'}, {'cmd':'x'}, {'remote':'127.0.0.1'}, {'provider':''}):
                self.reply(dict(request('gallery', 'gallery.list'), **overrides), 'bad_param')
            self.reply(dict(id=1, name='prompt.list'), 'bad_param')
            send.assert_not_called()
        self.assertFalse(any(provider == 'tag_library' for provider, _name in self.g.POLICY))

    def test_individual_confirmation_all_nonreads(self):
        with patch.object(self.plugins, 'capability_providers') as providers, patch.object(self.plugins, 'call_capability') as send:
            for (provider, name), (mode, _, _) in self.g.POLICY.items():
                if mode == 'read':
                    continue
                providers.return_value = [{'plugin':provider}]
                for confirmation in (None, 1, 'true', False, [], {}):
                    self.reply(request(provider, name, confirm=confirmation), 'confirmation_required')
            send.assert_not_called()

    def test_gallery_style_annotations_real_offline(self):
        page = self.reply(request('gallery', 'gallery.list', dict(query='test', limit=8, offset=0, favorite=False)))
        file = page['items'][0]['relative']
        self.assertEqual(file, 'set/test.png')
        self.assertTrue(self.reply(request('gallery', 'gallery.favorite', dict(file=file, enabled=True), confirm=True))['favorite'])
        self.assertTrue(self.reply(request('gallery', 'gallery.list', {'favorite': True}))['items'][0]['favorite'])
        self.assertIn('深蓝', self.reply(request('style', 'style.text', {'name':'ink'}))['text'])
        key = dict(type='style', id='["ink"]')
        updated = self.reply(request('annotations', 'annotations.update', dict(key, note='合成', tags=['azul']), confirm=True))
        self.assertEqual(updated['note'], '合成')
        found = self.reply(request('annotations', 'annotations.query', {'keys':[key]}))
        self.assertEqual(found['items'][0]['tags'], ['azul'])
        with patch('socket.socket.connect', side_effect=AssertionError('network')) as connect:
            self.reply(request('annotations', 'annotations.translate', dict(key, text='ink'), confirm=True), 'bad_param')
            connect.assert_not_called()

    def test_translation_confirmation_with_no_outbound(self):
        p = dict(type='style', id='["ink"]', text='ink')
        with patch.object(self.plugins, 'call_capability') as send:
            send.return_value = dict(plugin='annotations', name='annotations.translate',
                                     result=dict(translation='蓝', key='internal-canary', base_url='internal-canary'))
            self.reply(request('annotations', 'annotations.translate', p), 'confirmation_required')
            send.assert_not_called()
            self.assertEqual(self.reply(request('annotations', 'annotations.translate', p, confirm=True)), {'translation':'蓝'})
            send.assert_called_once_with('annotations.translate', p, plugin='annotations')

    def test_queue_prompt_projection(self):
        from agentbridge.services import queue
        graph = {
            '1': {'class_type': 'Sampler', 'inputs': {'positive_prompt': 'sky', 'negative_prompt': 'fog',
                                                     'positive': ['2', 0], 'negative': ['3', 0]}},
            '2': {'class_type': 'PrimitiveString', 'inputs': {'value': 'hill'}},
            '3': {'class_type': 'Combine', 'inputs': {k: 'bad' for k in queue._CONDITION}},
            '4': {'class_type': 'CLIPTextEncode', 'inputs': {'text': ['5', 0]}},
            '5': {'class_type': 'JoinString', 'inputs': {**{f'string_{i}': str(i) for i in range(1, 33)},
                                                        'unassigned_prompt': 'unsorted'}},
        }
        detail = queue._project('job', 'pending', 'queue', graph)
        expected = json.loads(json.dumps(detail['summary']))
        self.assertEqual([len(expected[k]) for k in ('positive','negative','unassigned')], [2, 8, 33])
        # Keep the real PrimitiveString intact; test malformed input on a separate row.
        detail['summary']['positive'].append({'values': {
            'string_33': 'omit', 'value': {'text': 'omit'}, 'unknown': 'omit', 'text': 'https://example.invalid/'}})
        detail['summary']['parameters'] = [{'values': {'value': 'omit', 'steps': '4'}}]
        self.assertIn({'value': 'hill'}, [row['values'] for row in expected['positive']])
        expected['positive'].append({'values': {'text': '[redacted]'}})
        expected['parameters'] = [{'values': {'steps': '4'}}]
        with patch.object(queue, 'detail', return_value=detail):
            reply = self.reply(request('queue', 'queue.detail', {'prompt_id': 'job'}))
        self.assertEqual(reply['summary'], expected)
        self.assertFalse(reply['limited'])

    def test_only_cancel_single_pending_and_preserve_uncertain(self):
        from agentbridge.services import queue
        with patch.object(queue, 'cancel_pending', return_value=dict(cancelled=False, state='uncertain', phase='after')) as cancel, \
                patch.object(queue, 'cancel') as unsafe, patch.object(queue, 'detail', return_value={
                    'prompt_id':'job', 'status':'queued','summary':{'seeds':[{'values':{'seed':'18446744073709551615'}}]},
                    'graph':{'text':'internal-canary'}}) as detail:
            self.assertEqual(self.reply(request('queue','queue.detail',{'prompt_id':'job'}))['summary']['seeds'][0]['values']['seed'], '18446744073709551615')
            detail.assert_called_once()
            for payload in ({}, {'prompt_id':['job']}, {'prompt_id':'a b'}, {'prompt_id':'all','all':True},
                            {'prompt_id':'job','confirm':True}, {'prompt_id':'*'}):
                self.reply(request('queue','queue.cancel_pending', payload, confirm=True), 'bad_param')
            self.reply(request('queue','queue.cancel_pending', {'prompt_id':'job'}), 'confirmation_required')
            cancel.assert_not_called()
            result = self.reply(request('queue','queue.cancel_pending', {'prompt_id':'job'}, confirm=True))
            self.assertEqual(result['state'], 'uncertain')
            cancel.assert_called_once_with('job')
            unsafe.assert_not_called()

    def test_permissions_and_no_override(self):
        with self.plugins.request_context('viewer', '127.0.0.1'):
            self.reply(request('gallery','gallery.list'), 'forbidden')
            self.reply(request('run','run.submit', {'workflow':'wf'}, confirm=True), 'forbidden')
        with self.plugins.request_context('admin', 'example.invalid'):
            self.reply(request('gallery','gallery.list'), 'forbidden')
            self.reply(request('annotations','annotations.query'), 'forbidden')
        with patch.object(self.g, 'local_upstream', return_value=False):
            self.reply(request('queue','queue.status'), 'not_local')
        self.assertEqual(self.reply(request('run', 'run.submit', {'workflow':'wf','params':{'steps':4}}, confirm=True)),
                         {'prompt_id':'abc','status':'queued'})

    def test_destination_guard_rejects_redirect_and_cross_instance_port(self):
        from agentbridge import config
        for url in ('http://example.invalid', 'https://localhost:0', 'http://name@127.0.0.1',
                    'http://127.0.0.1:1234/other', 'http://127.0.0.1:1234?mode=other'):
            with patch.object(config, 'get', return_value=url):
                self.assertIsNone(self.g.local_upstream())
        with patch.object(config, 'get', return_value='http://localhost:1234'):
            destination = self.g.local_upstream()
            self.assertEqual(destination, ('localhost', 1234))
        with patch.object(self.g, '_destination', destination):
            self.g.network_guard('socket.getaddrinfo', ('localhost', 1234, 0, 0, 0))
            self.g.network_guard('socket.connect', (None, ('::1', 1234, 0, 0)))
            for event, args in [('socket.getaddrinfo', ('example.invalid', 1234, 0, 0, 0)),
                                ('socket.connect', (None, ('127.0.0.1', 1235))),
                                ('socket.connect', (None, ('203.0.113.1', 1234))),
                                ('socket.bind', (None, ('127.0.0.1', 0)))]:
                with self.assertRaises(PermissionError):
                    self.g.network_guard(event, args)
        self.assertIsNone(self.g._destination)

    def test_bounds_and_sensitive_projection(self):
        # 自然英文里的 secret/token 不应被误杀；真实凭据与键值赋值仍然拦截
        self.assertIsNone(self.g.SENSITIVE.search('secret garden and token of love'))
        self.assertTrue(self.g.SENSITIVE.search('Bearer internal-canary'))
        self.assertTrue(self.g.SENSITIVE.search("api_key='internal-canary'"))
        for ident in (True, None, '', 2**54, 'a'*65, 'Bearer internal-canary'):
            self.reply(dict(id=ident, op='help'), 'bad_param')
        for payload in ({'limit':True}, {'limit':101}, {'offset':-1}, {'q':'x'*32769}, {'q':'\0'},
                        {'q': {'password':'internal-canary'}}, {'q':[[[[[[[[[[[0]]]]]]]]]]]}, {'q':[0]*257}):
            self.reply(request('intake','prompt.list', payload), 'bad_param')
        self.reply(request('gallery','gallery.favorite', {'file':'../x','enabled':True}, confirm=True), 'bad_param')
        output = json.loads(self.process(data=json.dumps(request('intake','prompt.list')).encode()))
        self.assertEqual(output['data']['result']['items'][0]['note'], '[redacted]')
        row = json.loads(self.process(data=json.dumps(request('intake','prompt.list', {'q':'huge'})).encode(), rc=1))
        self.assertEqual(row['error']['code'], 'output_too_large')


if __name__ == '__main__':
    unittest.main()
