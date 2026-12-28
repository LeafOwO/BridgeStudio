"""Offline queue tests: real adapters and ComfyClient codecs, scripted in-memory transport."""
from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
import tempfile
import time
import types
import unittest
import urllib.parse
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'py'))
from agentbridge import comfy, config, plugins
from agentbridge.output import CliError
from agentbridge.services import queue, queue_memory

PID = 'a-b-c-1234567890'
OTHER = PID + '0'
BASE = 'https://fake.invalid'


def node(cls, **values):
    return {'class_type': cls, 'inputs': values}


def snapshot(pending=(), running=()):
    return {'queue_pending': [[i, pid, {}] for i, pid in enumerate(pending)],
            'queue_running': [[i, pid, {}] for i, pid in enumerate(running)]}


def history(graph=None, **kwargs):
    return {PID: {'prompt': [0, PID, graph, {'extra_pnginfo': 'OMIT'}], **kwargs}}


class Transport:
    """No requests dependency, sockets, disk state, plugin discovery or web server."""
    ConnectionError = ConnectionError
    Timeout = TimeoutError

    def __init__(self):
        self.calls = []
        self.replies = []

    def Session(self):
        return self

    def _reply(self, method, url, body):
        self.calls.append((method, url.removeprefix(BASE), body))
        if not url.startswith(BASE + '/') or not self.replies:
            raise AssertionError('unexpected upstream call')
        reply = self.replies.pop(0)
        if callable(reply):
            reply = reply()
        if isinstance(reply, Exception):
            raise reply
        return types.SimpleNamespace(status_code=200, content=reply is not None, json=lambda: reply)

    def get(self, url, *, params, timeout, **kwargs):
        return self._reply('GET', url, params)

    def post(self, url, *, json, timeout, **kwargs):
        return self._reply('POST', url, json)

    @property
    def writes(self):
        return [call for call in self.calls if call[0] == 'POST']


class Jobs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = ROOT / 'plugins' / 'queue'
        spec = importlib.util.spec_from_file_location('_queue_test_plugin', root / 'plugin.py',
                                                     submodule_search_locations=[str(root)])
        module = importlib.util.module_from_spec(spec)
        modules = patch.dict(sys.modules, {spec.name: module})
        modules.start()
        cls.addClassCleanup(modules.stop)
        spec.loader.exec_module(module)
        with patch.object(config, 'state_dir', return_value=Path('unused')):
            cls.ctx = plugins.PluginContext('queue', root, {'name': 'queue'})
            module.setup(cls.ctx)
        cls.web = types.SimpleNamespace(first=lambda q, k: q.get(k, [''])[0], timeout=3,
                                       upstream=lambda fn: fn(), ok=lambda data: (200, {}, data),
                                       err=lambda code, msg, status=400: (status, {}, code),
                                       job_state=lambda pid: {'status': 'queued'},
                                       file_payload=lambda target, root=None: ('filepayload', str(target)))

    def setUp(self):
        self.up = Transport()
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tests', prefix='out-')
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)
        for p in (patch.object(config, 'load', return_value={'comfy_url': BASE, 'allow_remote_comfy': True}),
                  patch.object(comfy, '_rq', return_value=self.up),
                  patch.object(config, 'output_dir', return_value=self.out),
                  patch.object(queue_memory, 'cache_dir', return_value=self.out / 'queue-cache'),
                  patch.object(plugins, 'discover', return_value=[self.ctx])):
            p.start()
            self.addCleanup(p.stop)
        with comfy._SILENT_CACHE_LOCK:
            comfy._SILENT_CACHE.clear()
        api = self.ctx.web_handlers['api_job_file'].__globals__
        api['_reset_output_grants']()

    def _web(self):
        def first(q, k):
            value = q.get(k)
            if isinstance(value, (list, tuple)):
                return value[0] if value else ''
            return value if isinstance(value, str) else ''

        return types.SimpleNamespace(
            first=first, timeout=3, upstream=lambda fn: fn(),
            ok=lambda data: (200, {}, data),
            err=lambda code, msg, status=400: (status, {}, {'code': code, 'message': msg}),
            job_state=lambda pid: {'status': 'queued'},
            file_payload=lambda target, root=None: ('filepayload', str(target)),
            media_ext={'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp',
                       '.mp4', '.webm', '.mkv', '.mov'},
        )

    def _touch(self, rel, mtime=1_700_000_000, data=b"x"):
        path = self.out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, (mtime, mtime))
        return path

    def _make_hist(self, graph, outputs=None, start=1_700_000_000, end=1_700_000_002, pid=PID):
        messages = [["execution_start", {"timestamp": int(start * 1000)}],
                    ["execution_success", {"timestamp": int(end * 1000)}]]
        return {"prompt": [0, pid, graph, {}], "outputs": outputs or {},
                "status": {"status_str": "success", "messages": messages}}

    def read(self, role='admin', query=None):
        with plugins.request_context(role):
            return self.ctx.web_handlers['api_job'](self.web, query if query is not None else
                                                    {'id': [PID], 'detail': ['1']})

    def route(self, body, query=None, role='admin'):
        method, path, handler = self.ctx._routes[0]
        self.assertEqual((method, path), ('POST', '/api/queue/cancel_pending'))
        with plugins.request_context(role):
            return plugins.call_route(handler, query or {}, body)

    def test_detail_admin_only_no_store_and_legacy_status_unchanged(self):
        for role in ('viewer', None):
            self.assertEqual(self.read(role)[0], 403)
        for query in ({'id': [PID, OTHER], 'detail': ['1']}, {'detail': ['1']},
                      {'id': [PID], 'detail': ['1', '1']}):
            self.assertEqual(self.read(query=query)[0], 400)
        self.assertFalse(self.up.calls)
        self.up.replies = [{}, history({}, status={'status_str': 'success'})]
        self.assertEqual(self.read('viewer', {'id': [PID]})[2], {'status': 'queued'})
        status, headers, result = self.read()
        self.assertEqual((status, result['status']), (200, 'done'))
        self.assertIn('no-store', headers['Cache-Control'])
        self.assertEqual(len(result['missing']), 6)

    def test_admin_capabilities_and_route_reject_viewer(self):
        with plugins.request_context('viewer'):
            for key, kind in [('queue.detail', 'inventory'), ('queue.cancel_pending', 'action')]:
                cap, = plugins.capability_providers(key)
                self.assertEqual((cap['kind'], cap['admin_only']), (kind, True))
                with self.assertRaises(CliError) as e:
                    plugins.call_capability(key, {'prompt_id': PID})
                self.assertEqual(e.exception.code, 'forbidden')
        with self.assertRaises(CliError) as e:
            self.route({'prompt_id': PID}, role='viewer')
        self.assertEqual(e.exception.code, 'forbidden')
        self.assertFalse(self.up.calls)

    def test_only_single_literal_id_before_any_upstream_io(self):
        for pid in (None, 1, True, '', ' '+PID, '../x', 'a?x', PID+'\n', [PID], 'a'*201, {}) :
            for operation in (queue.detail, queue.cancel_pending):
                with self.assertRaises(CliError) as e:
                    operation(pid)
                self.assertEqual(e.exception.code, 'bad_param')
        for body in ({}, {'id': PID}, {'prompt_id': PID, 'delete': [OTHER]}, {'prompt_id': [PID]}, [PID]):
            with self.assertRaises(CliError):
                self.route(body)
        with self.assertRaises(CliError):
            self.route({'prompt_id': PID}, {'prompt_id': [OTHER]})
        self.assertFalse(self.up.calls)

    def test_history_links_multiple_nodes_lora_and_exact_precision(self):
        graph = {
            '1': node('CLIPTextEncode', text='  A\nB '), '2': node('CLIPTextEncode', text='noise'),
            '3': node('CLIPTextEncodeSDXL', text_g='sky', text_l='clouds'),
            '4': node('ConditioningCombine', conditioning_1=['1', 0], conditioning_2=['3', 0]),
            '5': node('KSampler', positive=['4', 0], negative=['2', 0], seed=2**64-1,
                      sampler_name='euler', steps=24, cfg=4.5, scheduler='normal'),
            '6': node('KSamplerAdvanced', positive=['1', 0], noise_seed=['7', 0], denoise=0),
            '7': node('PrimitiveInt', value=2**53+1), '8': node('CheckpointLoaderSimple', ckpt_name='a.safetensors'),
            '9': node('UNETLoader', unet_name='b.safetensors'),
            '10': node('LoraLoader', lora_name='foo.safetensors', strength_model=0, strength_clip=0.7),
            '11': node('Lora Loader (LoraManager)', loras=[{'name': 'bar', 'strength': -0.5, 'unknown': 'OMIT'}]),
            '12': node('EmptyLatentImage', width=768, height=1024),
            '13': node('CLIPTextEncode', text='unassigned'),
        }
        self.up.replies = [history(graph, status={'status_str': 'error', 'messages': [['execution_interrupted', {'txt': 'OMIT'}]]},
                                   outputs={'images': ['OMIT']})]
        with plugins.request_context('admin'):
            data = plugins.call_capability('queue.detail', {'prompt_id': PID})['result']
        self.assertEqual((data['source'], data['status'], data['missing']), ('history', 'cancelled', []))
        summary = data['summary']
        self.assertEqual([r['values'] for r in summary['positive']], [{'text': '  A\nB '}, {'text_g': 'sky'}, {'text_l': 'clouds'}])
        self.assertEqual(summary['negative'][0]['values'], {'text': 'noise'})
        self.assertEqual(summary['unassigned'][0]['node_id'], '13')
        self.assertEqual([r['values'] for r in summary['seeds']], [{'seed': '18446744073709551615'}, {'noise_seed': '9007199254740993'}])
        self.assertEqual(summary['loras'][0]['values']['strength_model'], '0')
        self.assertEqual(summary['parameters'][0]['values']['steps'], '24')
        self.assertEqual(len(summary['models']), 2)
        self.assertEqual(len(summary['loras']), 2)
        self.assertNotIn('OMIT', json.dumps(data))
        self.assertEqual(self.up.calls, [('GET', '/history/'+PID, None)])

    def test_queue_uses_exact_id_not_index_or_session(self):
        for running in (False, True):
            q = snapshot([OTHER]);q['queue_pending'][0][2] = {'7': node('Fake', seed=12345)}
            q['queue_running' if running else 'queue_pending'].append([9, PID, {'3': node('Fake', seed=0)}, 'OMIT'])
            self.up.replies = [{}, q]
            data = self.read()[2]
            self.assertEqual(data['status'], 'running' if running else 'queued')
            self.assertEqual(data['summary']['seeds'], [
                {'node_id': '3', 'class_type': 'Fake', 'values': {'seed': '0'}}])
            self.assertNotIn('OMIT', json.dumps(data))
            self.assertIn('negative', data['missing'])

    def test_media_unknown_payloads_cycles_and_size_caps(self):
        graph = {'1': node('KSampler', positive=['2', 0], negative=['3', 0], cfg=float('nan'),
                           seed={'graph': 'OMIT'}, images=['OMIT'], api_key='OMIT', arbitrary='OMIT'*100000),
                 '2': node('CLIPTextEncode', text='data:image/png;base64,OMIT'),
                 '3': node('ConditioningCombine', conditioning_1=['3', 0], conditioning_2=['4', 0]),
                 '4': node('CLIPTextEncode', text=['missing', 0]),
                 '5': node('UNETLoader', unet_name=str(ROOT / 'OMIT' / 'test.bin')),
                 '6': node('CLIPTextEncode', text='A'*5000),
                 '7': node('CLIPTextEncode', text='OMIT '*9000)}
        self.up.replies = [history(graph), history({str(i): node('RandomNoise', noise_seed=i) for i in range(3000)})]
        data = queue.detail(PID)
        self.assertTrue(data['limited'])
        self.assertNotIn('OMIT', json.dumps(data, allow_nan=False))
        self.assertEqual(data['summary']['negative'], [])
        self.assertFalse(data['summary']['unassigned'])
        data = queue.detail(PID)
        self.assertTrue(data['limited'])
        self.assertEqual(len(data['summary']['seeds']), 256)

    def test_projection_hides_absolute_paths_on_either_platform(self):
        windows = PureWindowsPath((ROOT.drive or 'X:') + '/', 'OMIT', 'test.bin')
        posix = PurePosixPath('/', 'OMIT', 'test.bin')
        self.assertTrue(windows.is_absolute() and posix.is_absolute())
        for value in (str(windows), windows.as_posix(), str(posix)):
            self.up.replies = [history({'1': node('UNETLoader', unet_name=value)})]
            result = queue.detail(PID)
            self.assertEqual(result['summary']['models'][0]['values']['unet_name'], '<hidden>')
            self.assertNotIn('OMIT', json.dumps(result))

    def test_detail_transition_missing_and_sanitized_error(self):
        self.up.replies = [{}, snapshot(), history(None), {}, snapshot(), {},
                           {PID: {'prompt': [0, OTHER, {}]}}, TimeoutError('OMIT'), {}, {'queue_pending': []}]
        self.assertEqual(queue.detail(PID)['source'], 'history')
        self.assertEqual(queue.detail(PID)['status'], 'unknown')
        for _ in range(3):
            with self.assertRaises(CliError) as e:
                queue.detail(PID)
            self.assertEqual(e.exception.code, 'job_detail_failed')
            self.assertNotIn('OMIT', str(e.exception))
        self.assertFalse(self.up.writes)

    def test_post_single_delete_with_reordered_neighbors(self):
        self.up.replies = [snapshot([OTHER, PID, 'third'], ['active']), None,
                           snapshot(['third', OTHER], ['active']), {}]
        result = self.route({'prompt_id': PID})
        self.assertEqual(result, {'prompt_id': PID, 'state': 'removed', 'phase': 'after', 'cancelled': True})
        self.assertEqual(self.up.calls, [('GET', '/queue', None), ('POST', '/queue', {'delete': [PID]}),
                                        ('GET', '/queue', None), ('GET', '/history/'+PID, None)])

    def test_no_delete_when_target_is_not_uniquely_pending(self):
        for replies, expected in [([snapshot([OTHER], [PID])], 'running'), ([snapshot(), history()], 'finished'),
                                  ([snapshot([OTHER]), {}], 'not_found'), ([snapshot([PID, PID])], 'uncertain'),
                                  ([snapshot([PID], [PID])], 'uncertain'), ([{'queue_pending': [[1, PID]]}], 'uncertain'),
                                  ([{'queue_pending': [None], 'queue_running': []}], 'uncertain'),
                                  ([TimeoutError('OMIT')], 'uncertain'), ([snapshot(), TimeoutError('OMIT')], 'uncertain')]:
            with self.subTest(state=expected):
                self.up.replies = replies
                data = queue.cancel_pending(PID)
                self.assertEqual((data['state'], data['phase'], data['cancelled']), (expected, 'before', False))
                self.assertNotIn('OMIT', json.dumps(data))
                self.assertFalse(self.up.replies)
        self.assertFalse(self.up.writes)

    def test_after_delete_race_timeout_without_replay(self):
        for replies, expected in [([None, snapshot([], [PID])], 'running'), ([None, snapshot(), history()], 'finished'),
                                  ([None, snapshot([PID])], 'pending'), ([None, {}], 'uncertain'),
                                  ([None, TimeoutError()], 'uncertain'), ([None, snapshot(), TimeoutError()], 'uncertain'),
                                  ([TimeoutError(), snapshot(), {}], 'uncertain'),
                                  ([TimeoutError(), snapshot([], [PID])], 'running')]:
            with self.subTest(state=expected), plugins.request_context('admin'):
                self.up.calls.clear()
                self.up.replies = [snapshot([PID, OTHER]), *replies]
                data = plugins.call_capability('queue.cancel_pending', {'prompt_id': PID})['result']
                self.assertEqual((data['state'], data['cancelled']), (expected, False))
                self.assertEqual(self.up.writes, [('POST', '/queue', {'delete': [PID]})])
                self.assertFalse(self.up.replies)

    def test_duplicate_inflight_and_release(self):
        nested = []
        def during_delete():
            nested.append(queue.cancel_pending(PID))
        self.up.replies = [snapshot([PID]), during_delete, snapshot(), {}, snapshot(), {}]
        self.assertTrue(queue.cancel_pending(PID)['cancelled'])
        self.assertEqual(nested[0]['phase'], 'in_flight')
        self.assertEqual(queue.cancel_pending(PID)['state'], 'not_found')
        self.assertEqual(len(self.up.writes), 1)


    def test_extract_temp_preview_and_string_rules(self):
        hist = self._make_hist({}, outputs={
            "1": {"text": ["trigger words"], "hashes": ["deadbeef"]},
            "2": {"images": [{"filename": "prev_00001_.png", "subfolder": "", "type": "temp"},
                             {"filename": "../bad.png", "subfolder": "", "type": "temp"},
                             {"filename": "x.png", "subfolder": "../up", "type": "temp"}]},
        })
        client = comfy.ComfyClient()
        out = client.extract_outputs(hist)
        texts = [o for o in out if o["kind"] == "text"]
        self.assertEqual([t["content"] for t in texts], ["trigger words"])
        temps = [o for o in out if o.get("type") == "temp"]
        self.assertEqual(len(temps), 1)
        self.assertEqual(temps[0]["filename"], "prev_00001_.png")
        self.assertTrue(temps[0]["preview"])
        self.assertNotIn("path", temps[0])
        self.assertIn("type=temp", temps[0]["url"])
        self.assertFalse([o for o in out if o.get("media_type") == "hashes"])
        no_preview = client.extract_outputs(hist, include_preview=False, discover_files=False)
        self.assertFalse([o for o in no_preview if o.get("type") == "temp"])

    def test_extract_files_dedupe_and_windows_subfolder(self):
        png1 = self._touch("a/b/pic.png", 1)
        png2 = self._touch("a/b/pic2.png", 1)
        rootfile = self._touch("rootfile.png", 1)
        outside_tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tests', prefix='outside-')
        self.addCleanup(outside_tmp.cleanup)
        outside = Path(outside_tmp.name) / "out.png"
        outside.write_bytes(b"x")
        outputs = {
            "1": {"images": [{"filename": "pic.png", "subfolder": "a\\b", "type": "output"}],
                  "files": [str(png1), str(outside), "relative/missing.png"], "hashes": ["abc"]},
            "2": {"images": [], "files": [str(rootfile)]},
            "3": {"images": [{"filename": "pic2.png", "subfolder": "a\\b", "type": "output"}],
                  "files": [str(png2)]},
        }
        out = comfy.ComfyClient().extract_outputs(self._make_hist({}, outputs), discover_files=False)
        media = [o for o in out if o.get("type") == "output"]
        self.assertEqual(sorted((o["subfolder"], o["filename"]) for o in media),
                         [("", "rootfile.png"), ("a/b", "pic.png"), ("a/b", "pic2.png")])
        self.assertEqual([o for o in media if o["media_type"] == "files"][0]["filename"], "rootfile.png")
        self.assertFalse([o for o in out if o.get("kind") == "text"])

    def test_discover_silent_save_image_kj_and_cache(self):
        base = 1_700_000_000
        self._touch("ComfyUI_00001_.png", base + 1)
        self._touch("ComfyUI_00002_.png", base - 10)
        self._touch("ComfyUI2_00003_.png", base + 1)
        self._touch("sub/ComfyUI_00004_.png", base + 1)
        graph = {"9": node("SaveImageKJ", images=["1", 0], filename_prefix="ComfyUI", output_folder="output"),
                 "1": node("EmptyImage", width=64, height=64)}
        hist = self._make_hist(graph, {}, start=base, end=base + 2)
        client = comfy.ComfyClient()
        first = client.extract_outputs(hist)
        found = [o for o in first if o.get("discovered")]
        self.assertEqual([o["filename"] for o in found], ["ComfyUI_00001_.png"])
        self.assertEqual((found[0]["node"], found[0]["kind"], found[0]["subfolder"]), ("9", "image", ""))
        self.assertTrue(Path(found[0]["path"]).is_file())
        first[0]["filename"] = "mutated.png"
        again = [o for o in client.extract_outputs(hist) if o.get("discovered")]
        self.assertEqual(again[0]["filename"], "ComfyUI_00001_.png")
        no_messages = {"prompt": [0, PID, graph, {}], "outputs": {}}
        self.assertEqual([o for o in client.extract_outputs(no_messages) if o.get("discovered")], [])
        self.assertEqual(client.extract_outputs({"prompt": ["hidden"], "outputs": {}}), [])
        self.assertEqual([o for o in client.extract_outputs(hist, discover_files=False) if o.get("discovered")], [])

    def test_discover_prefix_subfolder_and_output_folder_rules(self):
        base = 1_700_000_000
        self._touch("date/ComfyUI_00001_.png", base + 1)
        self._touch("abs/ComfyUI_00002_.png", base + 1)
        other_tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tests', prefix='absout-')
        self.addCleanup(other_tmp.cleanup)
        other = Path(other_tmp.name)
        (other / "ComfyUI_00003_.png").write_bytes(b"x")
        os.utime(other / "ComfyUI_00003_.png", (base + 1, base + 1))
        graph = {
            "9": node("SaveImageKJ", images=["1", 0], filename_prefix="date/ComfyUI", output_folder=str(self.out)),
            "8": node("SaveImageKJ", images=["1", 0], filename_prefix="ComfyUI", output_folder=str(self.out / "abs")),
            "7": node("SaveImageKJ", images=["1", 0], filename_prefix="ComfyUI", output_folder=str(other)),
            "6": node("SaveImageKJ", images=["1", 0], filename_prefix="ComfyUI", output_folder=["1", 0]),
        }
        hist = self._make_hist(graph, {}, start=base, end=base + 2, pid=PID + "prefix")
        found = [o for o in comfy.ComfyClient().extract_outputs(hist) if o.get("discovered")]
        self.assertEqual(sorted((o["node"], o["subfolder"], o["filename"]) for o in found),
                         [("8", "abs", "ComfyUI_00002_.png"), ("9", "date", "ComfyUI_00001_.png")])

    def test_discover_was_output_path_variants(self):
        base = 1_700_000_000
        self._touch("2026-12-16/0001_DateOnly.png", base + 101)
        self._touch("lit/ComfyUI_00002_.png", base + 201)
        self._touch("ComfyUI_00003_.png", base + 301)
        self._touch("RootOnly_00001_.png", base + 401)
        self._touch("ComfyUI_00006_.png", base + 501)
        client = comfy.ComfyClient()

        def run(g_raph, suffix, t):
            hist = self._make_hist(g_raph, {}, start=t, end=t + 2, pid=PID + suffix)
            return [o for o in client.extract_outputs(hist) if o.get("discovered")]

        graph_date = {"1": node("WAS_Image_Save", images=["0", 0], output_path="[time(%Y-%m-%d)]",
                                filename_prefix="DateOnly", filename_number_start="true")}
        found = run(graph_date, "date", base + 100)
        self.assertEqual([(o["subfolder"], o["filename"]) for o in found],
                         [("2026-12-16", "0001_DateOnly.png")])
        found = run({"2": node("WAS_Image_Save", images=["0", 0], output_path="lit",
                               filename_prefix="ComfyUI")}, "lit", base + 200)
        self.assertEqual([(o["subfolder"], o["filename"]) for o in found],
                         [("lit", "ComfyUI_00002_.png")])
        self.assertEqual(run({"3": node("WAS_Image_Save", images=["0", 0], output_path="../escape",
                                        filename_prefix="ComfyUI")}, "escape", base + 300), [])
        self.assertEqual(run({"4": node("WAS_Image_Save", images=["0", 0], output_path=["9", 0],
                                        filename_prefix="ComfyUI")}, "link", base + 300), [])
        found = run({"5": node("WAS_Image_Save", images=["0", 0], output_path="none",
                               filename_prefix="RootOnly")}, "none", base + 400)
        self.assertEqual([o["filename"] for o in found], ["RootOnly_00001_.png"])
        dotted = str(self.out / "x" / "..")
        self.assertEqual(run({"6": node("WAS_Image_Save", images=["0", 0], output_path=dotted,
                                        filename_prefix="ComfyUI")}, "dotdot", base + 500), [])

    def test_check_components_semantics_and_reparse(self):
        client = comfy.ComfyClient()
        missing_root = self.out / "nope" / "x"
        self.assertEqual(comfy.check_components(missing_root, "a/b.png"), (True, False))
        self.assertEqual(comfy.check_components(self.out, "missing.png"), (True, False))
        self.assertEqual(comfy.check_components(self.out, "no/parent.png"), (True, False))
        self._touch("a/b.png", 1)
        self.assertEqual(comfy.check_components(self.out, "a/b.png"), (True, True))
        self.assertEqual(comfy.check_components(self.out, "../x.png"), (False, False))
        self.assertEqual(comfy.check_components(self.out, "a/../b.png"), (False, False))
        self.assertEqual(comfy.check_components(self.out, "a:b/x.png"), (False, False))
        self.assertTrue(comfy.is_link_or_reparse(types.SimpleNamespace(
            st_mode=stat.S_IFREG | 0o644, st_file_attributes=0x400)))
        self.assertTrue(comfy.is_link_or_reparse(types.SimpleNamespace(
            st_mode=stat.S_IFLNK | 0o777, st_file_attributes=0)))
        self.assertFalse(comfy.is_link_or_reparse(types.SimpleNamespace(
            st_mode=stat.S_IFREG | 0o644)))
        target = self._touch("a/linkdir/f.png", 1)
        real_lstat = os.lstat

        def fake_lstat(path):
            if str(path).replace("\\", "/").endswith("/a/linkdir"):
                return types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_file_attributes=0x400)
            return real_lstat(path)

        with patch.object(comfy.os, "lstat", side_effect=fake_lstat):
            self.assertEqual(comfy.check_components(self.out, "a/linkdir/f.png"), (False, False))
        self.assertTrue(target.is_file())
        try:
            os.symlink(self.out / "a", self.out / "alias", target_is_directory=True)
        except (OSError, NotImplementedError, AttributeError):
            pass
        else:
            self.assertEqual(comfy.check_components(self.out, "alias/b.png"), (False, False))
        self.assertIsNotNone(client)

    def test_submit_preview_method_and_bridge_client_id(self):
        graph = {"1": node("Fake")}
        self.up.replies = [{"prompt_id": PID}]
        client = comfy.ComfyClient()
        client.submit(graph)
        payload = self.up.writes[-1][2]
        self.assertEqual(payload["extra_data"]["preview_method"], "latent2rgb")
        self.assertEqual(payload["client_id"], comfy.bridge_client_id())
        for value, expected in [("none", "none"), ("default", None), ("", None), ("bogus", "latent2rgb")]:
            self.up.replies = [{"prompt_id": PID}]
            with patch.object(config, "load", return_value={"comfy_url": BASE, "preview_method": value,
                                                            "allow_remote_comfy": True}):
                self.client = comfy.ComfyClient()
                self.client.submit(graph)
            payload = self.up.writes[-1][2]
            if expected is None:
                self.assertNotIn("extra_data", payload)
            else:
                self.assertEqual(payload["extra_data"]["preview_method"], expected)
        self.up.replies = [{"prompt_id": PID}]
        comfy.ComfyClient().submit(graph, {"preview_method": "taesd", "k": 1})
        self.assertEqual(self.up.writes[-1][2]["extra_data"], {"preview_method": "taesd", "k": 1})
        ids = {}
        for cid in ("agent-bridge", "", "custom-id"):
            with patch.object(config, "load", return_value={"comfy_url": BASE, "client_id": cid}):
                ids[cid] = (comfy.bridge_client_id(), comfy.bridge_client_id())
        self.assertTrue(ids["agent-bridge"][0].startswith("agent-bridge-"))
        self.assertEqual(ids["agent-bridge"][0], ids["agent-bridge"][1])
        self.assertTrue(ids[""][0].startswith("agent-bridge-"))
        self.assertEqual(ids["custom-id"], ("custom-id", "custom-id"))

    def test_view_bytes_mime_limits_and_errors(self):
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 10
        jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 10
        flac = b"fLaC" + b"\x00" * 10
        mp4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 8
        ogg = b"OggS" + b"\x00" * 10

        class Response:
            def __init__(self, status=200, chunks=(b"",), headers=None):
                self.status_code = status
                self._chunks = list(chunks)
                self.headers = headers or {}
                self.closed = False
                self.fail = None

            def iter_content(self, _size):
                for chunk in self._chunks:
                    yield chunk
                if self.fail is not None:
                    raise self.fail

            def close(self):
                self.closed = True

        class StreamTransport:
            ConnectionError = ConnectionError
            Timeout = type("Timeout", (Exception,), {})
            RequestException = type("RequestException", (Exception,), {})

            def __init__(self, response=None, exc=None):
                self.response = response
                self.exc = exc
                self.calls = []

            def Session(self):
                return self

            def get(self, url, *, params=None, timeout=None, allow_redirects=True, stream=False, **kwargs):
                self.calls.append((url, params, timeout, allow_redirects, stream))
                if self.exc:
                    raise self.exc
                return self.response

        def call(filename, data_chunks, headers=None, status=200, **kwargs):
            transport = StreamTransport(Response(status, data_chunks, headers))
            with patch.object(comfy, "_rq", return_value=transport):
                client = comfy.ComfyClient()
                result = client.view_bytes(filename, kwargs.get("subfolder", ""), kwargs.get("type_", "temp"),
                                           max_bytes=kwargs.get("max_bytes", 1024))
            return result, transport

        (data, mime), transport = call("a.png", [png])
        self.assertEqual((data, mime), (png, "image/png"))
        url, params, timeout, redirect, stream = transport.calls[0]
        self.assertTrue(url.endswith("/view"))
        self.assertEqual(params, {"filename": "a.png", "subfolder": "", "type": "temp"})
        self.assertTrue(stream and redirect is False)
        self.assertTrue(transport.response.closed)
        results = []
        (_, mime), _t = call("a.flac", [flac], {"Content-Type": "audio/x-flac"})
        results.append(mime)
        (_, mime), _t = call("a.mp4", [mp4], {"Content-Type": "video/mp4"})
        results.append(mime)
        (_, mime), _t = call("a.ogg", [ogg], {"Content-Type": "audio/ogg"})
        results.append(mime)
        self.assertEqual(results, ["audio/flac", "video/mp4", "audio/ogg"])
        for filename, chunks, headers in [
            ("a.png", [jpeg], None),
            ("a.png", [png], {"Content-Type": "text/html"}),
            ("a.png", [b"not-an-image"], None),
        ]:
            with self.assertRaises(CliError) as err:
                call(filename, chunks, headers)
            self.assertEqual(err.exception.code, "not_found")
        with self.assertRaises(CliError) as err:
            call("a.png", [png], {"Content-Length": "999"}, max_bytes=16)
        self.assertEqual(err.exception.code, "too_large")
        with self.assertRaises(CliError) as err:
            call("a.png", [b"x" * 20], max_bytes=16)
        self.assertEqual(err.exception.code, "too_large")
        with self.assertRaises(CliError) as err:
            call("a.png", [b""], status=404)
        self.assertEqual((err.exception.code, (err.exception.data or {}).get("status")),
                         ("comfy_http_error", 404))
        for fail_factory, expected_code in [
            (lambda: StreamTransport.Timeout("read timeout"), "comfy_timeout"),
            (lambda: StreamTransport.ConnectionError("read fail"), "comfy_down"),
            (lambda: StreamTransport.RequestException("chunked read fail"), "comfy_down"),
        ]:
            transport = StreamTransport(Response(200, [png]))
            transport.response.fail = fail_factory()
            with patch.object(comfy, "_rq", return_value=transport):
                with self.assertRaises(CliError) as err:
                    comfy.ComfyClient().view_bytes("a.png", "", "temp")
            self.assertEqual(err.exception.code, expected_code)
            self.assertTrue(transport.response.closed)
        transport = StreamTransport(exc=StreamTransport.Timeout("t"))
        with patch.object(comfy, "_rq", return_value=transport):
            with self.assertRaises(CliError) as err:
                comfy.ComfyClient().view_bytes("a.png", "", "temp")
        self.assertEqual(err.exception.code, "comfy_timeout")
        with self.assertRaises(CliError) as err:
            call("a.png", [png], type_="input")
        self.assertEqual(err.exception.code, "bad_param")

    def test_api_job_urls_grants_and_viewer_sanitization(self):
        self._touch("pic.png", 1, b"\x89PNG\r\n\x1a\n")
        self._touch("snd.flac", 1, b"fLaC")
        outputs = {
            "1": {"images": [{"filename": "pic.png", "subfolder": "", "type": "output"},
                             {"filename": "missing.png", "subfolder": "", "type": "output"}]},
            "2": {"audio": [{"filename": "snd.flac", "subfolder": "", "type": "output"}]},
            "3": {"images": [{"filename": "a&b #c+d=%.png", "subfolder": "", "type": "temp"}]},
            "4": {"3d": [{"filename": "m.glb", "subfolder": "", "type": "output"}]},
            "5": {"text": ["hello"]},
        }
        web = self._web()
        for role in ("admin", "viewer"):
            self.up.replies = [{PID: self._make_hist({}, outputs)}]
            with plugins.request_context(role):
                status, _, data = self.ctx.web_handlers["api_job"](web, {"id": [PID]})
            self.assertEqual(status, 200)
            rows = {r["filename"]: r for r in data["outputs"] if r.get("filename")}
            self.assertEqual(rows["pic.png"]["url"], "/api/image?path=pic.png")
            miss_q = urllib.parse.parse_qs(urllib.parse.urlparse(rows["missing.png"]["url"]).query,
                                           keep_blank_values=True)
            self.assertEqual(miss_q, {"type": ["output"], "filename": ["missing.png"], "subfolder": [""]})
            audio_q = urllib.parse.parse_qs(urllib.parse.urlparse(rows["snd.flac"]["url"]).query,
                                            keep_blank_values=True)
            self.assertEqual(audio_q["type"], ["output"])
            temp_q = urllib.parse.parse_qs(urllib.parse.urlparse(rows["a&b #c+d=%.png"]["url"]).query,
                                           keep_blank_values=True)
            self.assertEqual(temp_q, {"type": ["temp"], "filename": ["a&b #c+d=%.png"], "subfolder": [""]})
            self.assertNotIn("url", rows["m.glb"])
            text_row = next(r for r in data["outputs"] if r.get("kind") == "text")
            self.assertNotIn("subfolder", text_row)
            if role == "admin":
                self.assertIn("path", rows["pic.png"])
            else:
                self.assertNotIn("path", rows["pic.png"])
                self.assertFalse(any("path" in r or "content" in r for r in data["outputs"]))
        api = self.ctx.web_handlers["api_job_file"].__globals__
        self.assertTrue(api["_has_grant"]("temp", "", "a&b #c+d=%.png"))
        self.assertTrue(api["_has_grant"]("output", "", "missing.png"))
        self.assertFalse(api["_has_grant"]("output", "", "pic.png"))

    def test_api_job_file_validation_grants_proxy_and_errors(self):
        web = self._web()
        handler = self.ctx.web_handlers["api_job_file"]
        api = handler.__globals__
        local = self._touch("local.png", 1, b"\x89PNG\r\n\x1a\n")
        calls = []
        state = {"mode": "ok"}

        class FakeClient:
            def __init__(self, timeout=None):
                self.timeout = timeout

            def view_bytes(self, filename, subfolder="", type_="output", **kwargs):
                calls.append((filename, subfolder, type_))
                if state["mode"] == "ok":
                    return b"PROXYBYTES", "image/png"
                raise state["mode"]

        def invoke(query, role="admin", web_override=None):
            with plugins.request_context(role):
                return handler(web_override or web, query)

        for query in ({}, {"type": ["temp"], "filename": ["a.png"], "extra": ["1"]},
                      {"type": ["temp", "temp"], "filename": ["a.png"]},
                      {"type": ["input"], "filename": ["a.png"]},
                      {"type": ["temp"], "filename": ["../a.png"]},
                      {"type": ["temp"], "filename": ["a.txt"]},
                      {"type": ["temp"], "filename": ["a.png"], "subfolder": ["a/../b"]},
                      {"type": ["temp"], "filename": ["a.png"], "subfolder": ["/abs/x"]},
                      {"type": ["temp"], "filename": ["a.png"], "subfolder": ["a:b"]}):
            self.assertEqual(invoke(query)[0], 400, query)
        self.assertEqual(invoke({"type": ["temp"], "filename": ["a.png"]})[0], 404)
        self.assertEqual(invoke({"type": ["temp"], "filename": ["a.png"], "t": ["tok"]})[0], 404)
        self.assertFalse(calls)

        with patch.dict(api, {"ComfyClient": FakeClient}):
            api["_grant_output"]("temp", "", "a.png")
            status, headers, payload = invoke({"type": ["temp"], "filename": ["a.png"], "t": ["tok"]})
            self.assertEqual((status, payload, headers["Content-Type"]), (200, b"PROXYBYTES", "image/png"))
            self.assertEqual(calls[-1], ("a.png", "", "temp"))
            self.assertIn("max-age=30", headers["Cache-Control"])

            api["_grant_output"]("output", "", "local.png")
            status, headers, payload = invoke({"type": ["output"], "filename": ["local.png"]})
            self.assertEqual(status, 200)
            self.assertEqual(payload, ("filepayload", str(local)))
            self.assertIn("max-age=60", headers["Cache-Control"])

            api["_grant_output"]("output", "", "missing.png")
            status, _, payload = invoke({"type": ["output"], "filename": ["missing.png"]})
            self.assertEqual((status, payload), (200, b"PROXYBYTES"))
            self.assertEqual(calls[-1], ("missing.png", "", "output"))

            api["_grant_output"]("output", "ghost", "f.png")
            status, _, payload = invoke({"type": ["output"], "filename": ["f.png"], "subfolder": ["ghost"]})
            self.assertEqual((status, payload), (200, b"PROXYBYTES"))
            self.assertEqual(calls[-1], ("f.png", "ghost", "output"))

            api["_grant_output"]("output", "", "rootmiss.png")
            with patch.object(config, "output_dir", return_value=self.out / "absent-root"):
                status, _, payload = invoke({"type": ["output"], "filename": ["rootmiss.png"]})
            self.assertEqual((status, payload), (200, b"PROXYBYTES"))
            self.assertEqual(calls[-1], ("rootmiss.png", "", "output"))

            with patch.dict(api, {"check_components": lambda *a: (False, False)}):
                status, _, body = invoke({"type": ["output"], "filename": ["local.png"]})
            self.assertEqual((status, body["code"]), (403, "path_denied"))

        error_cases = [
            (CliError("comfy_http_error", "x", data={"status": 404}), "not_found", 404),
            (CliError("too_large", "x"), "too_large", 413),
            (CliError("comfy_timeout", "x"), "comfy_timeout", 504),
            (CliError("comfy_down", "x"), "comfy_down", 503),
            (CliError("comfy_http_error", "x", data={"status": 500}), "comfy_http_error", 502),
        ]
        with patch.dict(api, {"ComfyClient": FakeClient}):
            for index, (exc, code, expected_status) in enumerate(error_cases):
                name = f"err{index}.png"
                state["mode"] = exc
                api["_grant_output"]("temp", "", name)
                status, _, body = invoke({"type": ["temp"], "filename": [name]})
                self.assertEqual((status, body["code"]), (expected_status, code))
                self.assertNotIn(BASE, json.dumps(body))
                self.assertNotIn(str(self.out), json.dumps(body))

    def test_progress_endpoints_and_preview_limits(self):
        from agentbridge.services import progress
        progress.stop()
        with progress._lock:
            progress._state.clear()
            progress._previews.clear()
            progress._active_pid = None
            progress._client_id = None
        self.addCleanup(progress.stop)
        web = self._web()
        with patch.object(progress, "start", return_value=True):
            with plugins.request_context("viewer"):
                status, _, data = self.ctx.web_handlers["api_progress"](web, {"id": [PID]})
        self.assertEqual(status, 200)
        self.assertIn("preview", data)
        self.assertIsNone(data["preview"])
        with plugins.request_context("viewer"):
            self.assertEqual(self.ctx.web_handlers["api_progress_preview"](web, {"id": ["../x"]})[0], 400)
            self.assertEqual(self.ctx.web_handlers["api_progress_preview"](web, {"id": [PID]})[0], 404)
        jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 8
        progress._store_preview(PID, "image/jpeg", jpeg, "node-1")
        snap = progress.snapshot(PID)
        self.assertEqual(snap["preview"]["node"], "node-1")
        self.assertIsInstance(snap["preview"]["rev"], int)
        with plugins.request_context("viewer"):
            status, headers, payload = self.ctx.web_handlers["api_progress_preview"](
                web, {"id": [PID], "t": ["tok"]})
        self.assertEqual((status, headers["Content-Type"], payload), (200, "image/jpeg", jpeg))
        self.assertIn("no-store", headers["Cache-Control"])
        with patch.object(progress, "MAX_PREVIEW_BYTES", 4):
            progress._store_preview(PID, "image/jpeg", jpeg, "too-big")
        self.assertEqual(progress.preview(PID)[0], jpeg)
        with patch.object(progress, "PREVIEW_LIMIT", 2):
            for name in ("p1", "p2", "p3"):
                progress._store_preview(name, "image/jpeg", jpeg, None)
            self.assertEqual(len(progress._previews), 2)
            self.assertNotIn("p1", progress._previews)
        with progress._lock:
            progress._previews.clear()
        progress._store_preview(PID, "image/jpeg", jpeg, None)
        with patch.object(progress, "PREVIEW_TTL", -1):
            self.assertIsNone(progress.preview(PID))
        with progress._lock:
            progress._previews.clear()
        api = self.ctx.web_handlers["api_job_file"].__globals__
        api["_reset_output_grants"]()
        api["_grant_output"]("temp", "a\\b", "X.PNG")
        self.assertTrue(api["_has_grant"]("temp", "a/b", "x.png"))
        with patch.dict(api, {"_GRANT_LIMIT": 1}):
            api["_reset_output_grants"]()
            api["_grant_output"]("temp", "", "a.png")
            api["_grant_output"]("temp", "", "b.png")
            self.assertEqual(len(api["_output_grants"]), 1)
        with patch.dict(api, {"_GRANT_TTL": -1}):
            api["_reset_output_grants"]()
            api["_grant_output"]("temp", "", "a.png")
            self.assertFalse(api["_has_grant"]("temp", "", "a.png"))


if __name__ == '__main__':
    unittest.main()
