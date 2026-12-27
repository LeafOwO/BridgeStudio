import base64
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'py'), str(ROOT)]
from agentbridge.output import CliError
from plugins.creative_studio import jobs, workspace as ws, assistant as ai, vision
from plugins.agent_gateway import plugin as gateway


class Creative(unittest.TestCase):
    def test_screenshot_whitelist(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('source_release',ROOT/'tools/source_release.py')
        release = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(release)
        with self.assertRaises(ValueError):
            release.audit({'docs/images/studio.png': b'not an approved screenshot'})

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = ws.Store(Path(tmp.name))
        self.state = self.store.state()
        self.s = self.state['doc']['series'][0]
        self.pg = self.s['pages'][0]
        self.sec = self.pg['sections'][0]
        self.suggestion = dict(id=self.pg['id'], section=self.sec['id'], original='', text='rain')
        self.service = jobs.Jobs(self.store)
        self.plan = dict(confirm=True, id='once', rev=1, workflow='moss', page=self.pg['id'],
                         params={}, prompt='test')
        mock = patch.object(jobs.registry, 'get', return_value={'fields':[{'key':'positive'}],'prompt_slot':'positive'})
        mock.start()
        self.addCleanup(mock.stop)

    def test_persist_conflict(self):
        self.sec['text'] = '雨'
        self.store.save(self.state)
        with self.assertRaises(CliError):
            self.store.save(self.state)
        self.assertEqual(ws.Store(self.store.base).page(self.suggestion)['positive'],'雨')

    def test_incomplete_import_rejected_before_replacing_head(self):
        for obj,key in ((self.s,'chats'),(self.pg,'panels'),(self.pg,'boxes'),(self.state['doc'],'characters'),
                        (self.state['doc'],'skills'),(self.pg,'title')):
            value=obj.pop(key)
            with self.assertRaises(CliError):
                self.store.save(self.state)
            obj[key]=value
        self.assertEqual(self.store.state()['rev'],1)

    def test_oversized_revision_is_not_saved(self):
        self.pg['pending']=[dict(section=self.sec['id'],title='x',original='',text='a'*32001)]
        with self.assertRaises(CliError):
            self.store.save(self.state)
        self.assertEqual(self.store.state()['rev'],1)

    def test_branch(self):
        self.s['style'] = 'A'
        self.store.save(self.state)
        self.store.save(dict(rev=2,restore=1))
        self.s['style'] = 'B'
        self.store.save(self.state)
        self.assertEqual([r['parent'] for r in self.store.history({})['items']], [1,1,0])

    def test_lock(self):
        self.sec['locked'] = True
        self.state.update(self.store.save(self.state))
        with self.assertRaises(CliError):
            self.store.suggest(self.suggestion)
        self.sec.update(locked=False, text='bad')
        with self.assertRaises(CliError):
            self.store.save(self.state)

    def test_inbox(self):
        row = self.store.suggest(self.suggestion)
        self.assertEqual(self.store.page(self.suggestion)['positive'],'')
        self.assertEqual(self.store.state()['suggestions'][0]['text'],'rain')
        self.assertEqual(self.store.dismiss(row)['suggestions'],[])

    def test_stale(self):
        self.sec['text'] = 'new'
        self.store.save(self.state)
        with self.assertRaises(CliError):
            self.store.suggest(self.suggestion)

    def test_gateway(self):
        req = dict(provider='creative_studio',name='creative.suggest',payload=self.suggestion)
        with patch.object(gateway.plugins,'capability_providers',return_value=[{'plugin':'creative_studio'}]):
            with self.assertRaisesRegex(gateway.Failure, 'confirmation_required'):
                gateway.dispatch(req)
            with patch.object(gateway.plugins,'call_capability',return_value=dict(plugin='creative_studio',
                        name='creative.suggest',result=dict(id='safe',memory='private',settings='secret'))):
                self.assertEqual(gateway.dispatch(dict(req,confirm=True))['result'], {'id':'safe'})
        for name in ('creative.settings','creative.submit','creative.memory','creative.configure'):
            self.assertNotIn(('creative_studio',name),gateway.POLICY)

    def test_job_once(self):
        with patch.object(jobs.plugins,'call_capability',return_value=dict(result=dict(prompt_id='pid'))) as fn:
            self.assertEqual(self.service.submit(self.plan)['prompt_id'],'pid')
            self.assertEqual(self.service.submit(self.plan)['prompt_id'],'pid')
            fn.assert_called_once()

    def test_unknown(self):
        with patch.object(jobs.plugins,'call_capability',side_effect=TimeoutError):
            self.assertEqual(self.service.submit(self.plan)['status'],'uncertain')
        with self.assertRaises(CliError):
            self.service.submit(dict(id='retry',retry='once',confirm=True))

    def test_retry(self):
        with patch.object(jobs.plugins,'call_capability',side_effect=CliError('bad_param','bad')):
            self.assertEqual(self.service.submit(self.plan)['status'],'failed')
        with patch.object(jobs.plugins,'call_capability',return_value=dict(result=dict(prompt_id='ok'))):
            self.assertEqual(self.service.submit(dict(id='retry',retry='once',confirm=True))['text'],'test')
            with self.assertRaises(CliError):
                self.service.submit(dict(id='twice',retry='once',confirm=True))

    def test_memory(self):
        a=ai.Assistant(self.store)
        self.assertFalse(a.settings()['enabled'])
        a.configure({'memory':'private','enabled':True})
        self.assertNotIn('private',json.dumps(self.store.state()))
        a.configure({'memory':'','enabled':False})
        self.assertEqual(a.settings()['memory'],'')

    def test_endpoint(self):
        for url in ('http://example.com','https://@host/v1','http://169.254.169.254/','https://test.invalid/?key=1'):
            with self.assertRaises(CliError):
                ai.endpoint(url)
        self.assertEqual(ai.endpoint('http://127.0.0.1:1234/v1/'),'http://127.0.0.1:1234/v1')

    def test_memory_requires_matching_consent(self):
        a=ai.Assistant(self.store)
        m=a.configure(dict(url='http://localhost:8178/v1',model='abc'))
        old=a.configure(dict(memory='before', enabled=True))
        a.configure(dict(memory='new private note', enabled=True))
        req=dict(models=[m['models'][0]['id']],confirm=True,prompt='sample')
        with self.assertRaises(CliError):
            a.start(dict(req,include_memory=True,memory_version=old['memory_version']))
        with patch.object(ai.threading,'Thread') as worker:
            a.start(req)
            self.assertNotIn('new private note',str(worker.call_args.kwargs['args'][2]))

    def test_sensitive_key(self):
        a=ai.Assistant(self.store)
        if os.name=='nt':
            result=a.configure(dict(url='http://localhost:8178/v1',model='a',key='mock-key-only'))
            self.assertNotIn('mock-key-only',str(result))
            with self.store.db() as con:
                self.assertEqual(ai.protect(self.store.get(con,'models')[0]['sealed'], True),'mock-key-only')
        else:
            with self.assertRaises(CliError):
                ai.protect('mock-key-only')

    def test_fallback(self):
        a=ai.Assistant(self.store)
        task=dict(time=time.monotonic(),cancel=threading.Event(),text='')
        with patch.object(ai,'stream',side_effect=[ValueError(), iter(['a','b'])]):
            a._worker(task,[dict(model='bad'),dict(model='good')],[])
        self.assertEqual((task['status'],task['model'],task['text']),('done','good','ab'))

    def test_partial_no_fallback(self):
        def partial():
            yield 'a'
            raise TimeoutError
        task=dict(time=time.monotonic(),cancel=threading.Event(),text='')
        with patch.object(ai,'stream',return_value=partial()) as f:
            ai.Assistant(self.store)._worker(task,[dict(model='a'),dict(model='b')],[])
            f.assert_called_once()
        self.assertEqual(task['status'],'error')

    def test_image(self):
        from PIL import Image, PngImagePlugin
        buff = io.BytesIO()
        info = PngImagePlugin.PngInfo()
        info.add_text('parameters','rain')
        Image.new('RGB',(32,32)).save(buff,'PNG',pnginfo=info)
        data = 'data:image/png;base64,'+base64.b64encode(buff.getvalue()).decode()
        self.assertEqual(vision.inspect(self.store.base,{'image':data})['metadata']['parameters'],'rain')

    def test_layout_switch_persists_and_prefix_stays_blocked(self):
        self.pg['autoSpatial'] = True
        self.store.save(self.state)
        latest = self.store.state()
        self.assertTrue(latest['doc']['series'][0]['pages'][0]['autoSpatial'])
        with self.assertRaisesRegex(CliError, '质量前缀'):
            self.service.submit(dict(self.plan, rev=latest['rev'], layout='{"items":[]}',
                                     params={'quality_prefix':'prefix'}))

    def test_tagger_scores(self):
        probabilities = [.1, .5, .9]
        self.assertEqual(vision._scores(probabilities, 'auto'), probabilities)
        scores = vision._scores([-1000, -2, 0, 2, 1000], 'auto')
        self.assertAlmostEqual(scores[1], .11920292)
        self.assertAlmostEqual(scores[3], .88079708)
        self.assertEqual(scores[::2], [0, .5, 1])
        self.assertEqual(vision._scores([0], True), [.5])
        self.assertEqual(vision._scores([0], False), [0])
        with self.assertRaises(CliError):
            vision._scores([float('nan')], 'auto')

    def test_tagger_input(self):
        from PIL import Image
        node = SimpleNamespace(type='tensor(float)', shape=[1, 3, 32, 32])
        self.assertEqual(vision._input_layout(node), (32, True))
        node.shape = ['batch', 32, 32, 3]
        self.assertEqual(vision._input_layout(node), (32, False))
        for node.shape in ([1, 32, 3], [1, 3, 32, 33], [2, 32, 32, 3], [1, 3, None, None]):
            with self.assertRaises(CliError):
                vision._input_layout(node)
        profile = self.store.base/'profile.json'
        image = Image.new('RGBA', (32, 32))
        image.putpixel((0, 0), (255, 0, 0, 255))
        tile, transparent = vision._prepare(image, 32, vision._profile(profile))
        self.assertTrue(transparent)
        self.assertEqual(tile.getpixel((0, 0)), (255, 0, 0))
        self.assertEqual(tile.getpixel((31, 31)), (255, 255, 255))
        profile.write_text('{"upscale":false,"background":[1,2,3]}')
        tile, _ = vision._prepare(image, 64, vision._profile(profile))
        self.assertEqual(tile.getpixel((0, 0)), (1, 2, 3))
        self.assertEqual(tile.getpixel((16, 16)), (255, 0, 0))
        profile.write_text('{"channels":"BGRA"}')
        with self.assertRaises(CliError):
            vision._profile(profile)

    @patch.object(vision, '_session', None)
    def test_tagger_cache_and_provider_fallback(self):
        path = self.store.base/'model.onnx'
        path.write_bytes(b'fixture')
        ort = Mock()
        ort.get_available_providers.return_value = ['CUDAExecutionProvider', 'CPUExecutionProvider']
        ort.InferenceSession.side_effect = [object(), object(), RuntimeError('no GPU'), object()]
        runners = [vision._runner(ort, path, 'cpu') for _ in range(5)]
        self.assertEqual(ort.InferenceSession.call_count, 1)
        stamp = path.stat().st_mtime_ns + 2_000_000_000
        os.utime(path, ns=(stamp, stamp))
        self.assertIsNot(vision._runner(ort, path, 'cpu'), runners[0])
        self.assertEqual(ort.InferenceSession.call_count, 2)
        fallback = vision._runner(ort, path, 'auto')
        self.assertEqual(ort.InferenceSession.call_count, 4)
        self.assertEqual(ort.InferenceSession.call_args.kwargs['providers'], ['CPUExecutionProvider'])
        self.assertIs(vision._runner(ort, path, 'auto'), fallback)
        with patch.object(vision, '_expiry', threading.current_thread()):
            vision._expire()
        self.assertIsNone(vision._session)


if __name__=='__main__':
    unittest.main()
