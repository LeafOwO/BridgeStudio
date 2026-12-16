"""Offline checks for Bridge Studio. Run this file in a fresh process."""
import importlib.util
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / part) for part in ('py', 'web')]
TEMP = tempfile.TemporaryDirectory(dir=ROOT / 'tests')
unittest.addModuleCleanup(TEMP.cleanup)
HOME = Path(TEMP.name)
for key in list(os.environ):
    if key.startswith(('AGENT_BRIDGE_', 'INTAKE_', 'EXTRACTOR_', 'TAG_LIBRARY_', 'PREVIZ_')):
        del os.environ[key]
os.environ.update(AGENT_BRIDGE_HOME=str(HOME), AGENT_BRIDGE_ROOT=str(ROOT),
                  EXTRACTOR_HOME=str(HOME / 'extractor'), INTAKE_STATE=str(HOME), INTAKE_VAULT=str(HOME))
(HOME / 'config.json').write_text('{}')
from agentbridge import plugins, config
from agentbridge.output import CliError
from agentbridge.services import studio, gallery, queue
from agentbridge.comfy import ComfyClient
import server


def sample_png():
    def chunk(k, v):
        return struct.pack('>I', len(v)) + k + v + struct.pack('>I', zlib.crc32(k + v))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>2I5B', 1, 1, 8, 2, 0, 0, 0)) +
            chunk(b'tEXt', b'parameters\0sample-A\nNegative prompt: sample-B\nSteps: 7, Seed: 9, Size: 1x1') +
            chunk(b'IDAT', zlib.compress(b'\0\0\0\0')) + chunk(b'IEND', b''))


class StudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        plugins.discover()
        cls.output = HOME / 'output'
        (cls.output / 'album').mkdir(parents=True)
        (cls.output / 'album/test.png').write_bytes(sample_png())
        (cls.output / 'test.mp4').write_bytes(b'')
        mock = patch.object(config, 'output_dir', return_value=cls.output)
        mock.start()
        cls.addClassCleanup(mock.stop)

    def test_overview(self):
        data = studio.overview({})
        self.assertIn('studio', data['plugins'])
        self.assertIn('viewer', data['panels'])
        self.assertEqual(data['plugin_errors'], 0)
        for op in ('overview', 'history', 'schema', 'check', 'reference'):
            self.assertEqual(len(plugins.capability_providers('studio.' + op)), 1)

    def test_schema(self):
        spec = dict(id='example', fields=[dict(key='seed', type='seed', default='hidden')])
        with patch.object(studio.registry, 'get', return_value=spec):
            data = plugins.call_capability('studio.schema', {'workflow': 'example'})
            self.assertNotIn('hidden', str(data))
            self.assertIn('seed', str(data))

    def test_check(self):
        graph = {'1': {'class_type': 'Fake', 'inputs': {'value': 'hidden'}}}
        with patch.object(studio.run_api, 'prepare_submission', return_value={'graph': graph}) as prep, \
                patch.object(studio, 'ComfyClient') as client:
            client.return_value.object_info_for.return_value = {'Fake': {'input': {'required': {'value': [['X']]}}}}
            data = studio.check({'workflow': 'example'})
            self.assertTrue(prep.call_args.kwargs['dry_run'])
            self.assertFalse(data['submitted'])
            self.assertEqual(data['errors'][0]['code'], 'bad_option')
            self.assertNotIn('hidden', str(data))
            client.return_value.submit.assert_not_called()
            client.return_value.upload_image.assert_not_called()

    @patch('agentbridge.comfy._rq')
    def test_history(self, _session_factory):
        task = dict(prompt=['hidden'], outputs={'1': dict(text=['hidden'], images=[
            dict(filename='test.png', subfolder='album', type='output')])})
        with patch.object(ComfyClient, 'get', return_value={'a': task, 'b': task}) as get:
            data = studio.history({'limit': 1})
            get.assert_called_once_with('/history', max_items=1)
            self.assertEqual(data['items'], [{'prompt_id': 'b', 'status': 'success',
                                              'outputs': [{'kind': 'image', 'file': 'album/test.png'}]}])

    @patch('agentbridge.comfy._rq')
    def test_history_skips_temp_discovery_and_bad_relative(self, _session_factory):
        task = dict(prompt=['hidden'], outputs={
            '1': dict(images=[dict(filename='prev.png', subfolder='', type='temp')]),
            '2': dict(images=[dict(filename='test.png', subfolder='album', type='output')]),
            '3': dict(images=[dict(filename='missing.png', subfolder='no', type='output')]),
        })
        calls = []
        real_relative = Path.relative_to
        real_extract = ComfyClient.extract_outputs

        def record_extract(self, hist, **kwargs):
            calls.append(kwargs)
            return real_extract(self, hist, **kwargs)

        def fail_missing(self_path, *args, **kwargs):
            if self_path.name == 'missing.png':
                raise ValueError('boom')
            return real_relative(self_path, *args, **kwargs)

        with patch.object(ComfyClient, 'get', return_value={'a': task}), \
                patch.object(ComfyClient, 'extract_outputs', record_extract), \
                patch.object(Path, 'relative_to', fail_missing):
            data = studio.history({'limit': 1})
        self.assertEqual(calls, [{'discover_files': False, 'include_preview': False}])
        self.assertEqual(data['items'][0]['outputs'], [{'kind': 'image', 'file': 'album/test.png'}])

    def test_queue(self):
        data = queue._shape({'queue_pending': [[1, 'id', {'hidden': 1}], {}]})
        self.assertNotIn('hidden', str(data))
        self.assertEqual(data['pending'][0], {'prompt_id': 'id', 'nodes': 1})

    @patch.object(queue, 'ComfyClient')
    def test_legacy_cancel(self, mock):
        client = mock.return_value
        client.has_jobs_api.return_value = False
        client.queue.return_value = dict(queue_running=[[1, 'a']], queue_pending=[[2, 'b']])
        self.assertEqual(queue.cancel('b')['cancelled'], 'b')
        client.delete_queued.assert_called_once_with(['b'])
        with self.assertRaises(CliError) as exc:
            queue.cancel('a')
        self.assertEqual(exc.exception.code, 'unsupported')
        client.interrupt.assert_not_called()

    @patch.object(queue, 'ComfyClient')
    def test_jobs_cancel(self, mock):
        client = mock.return_value
        client.has_jobs_api.return_value = client.cancel_job.return_value = True
        self.assertEqual(queue.cancel('a')['api'], 'jobs')
        client.cancel_job.assert_called_once_with('a')
        client.interrupt.assert_not_called()

    def test_gallery(self):
        def images(**kw):
            with patch.object(server, 'ok', side_effect=lambda data: data):
                return server.api_images({k: [v] for k, v in kw.items()})['items']
        name = 'album/test.png'
        self.assertEqual(images(q='ALBUM', kind='image')[0]['relative'], name)
        self.assertEqual(images(kind='video')[0]['relative'], 'test.mp4')
        self.assertEqual(len(images(file=name)), 1)
        self.assertFalse(images(file='test.png'))
        gallery.set_favorite(name, True)
        self.assertTrue(images(fav='1')[0]['favorite'])
        gallery.set_favorite(name, False)
        self.assertFalse(images(fav='1'))

    @patch.object(studio, 'ComfyClient')
    def test_reference(self, mock):
        client = mock.return_value
        client.upload_image.return_value = {'ref': 'new.png'}
        self.assertEqual(studio.reference({'file': 'album/test.png'}), {'ref': 'new.png'})
        client.upload_image.assert_called_once_with(self.output / 'album/test.png', overwrite=False)
        with self.assertRaises(CliError):
            studio.reference({'file': 'test.mp4'})

    def test_companion(self):
        folder = ROOT / 'companions/ComfyUI-Image-Meta-Inspector'
        paths = types.SimpleNamespace(get_filename_list=lambda key: [], get_input_directory=lambda: str(self.output),
                                      get_annotated_filepath=lambda image: str(self.output / image))
        pkg = types.ModuleType('offline_inspector')
        pkg.__path__ = [str(folder)]
        with patch.dict(sys.modules, {'folder_paths': paths, pkg.__name__: pkg}):
            nodes = importlib.import_module(pkg.__name__ + '.nodes')
            self.assertEqual(len(nodes.ImageMetaInspector.RETURN_TYPES), 12)
            self.assertIn('ImageMetaInspector', nodes.NODE_CLASS_MAPPINGS)
            self.assertIn('const VERSION = "' + nodes.NODE_VERSION + '"',
                          (folder / 'web/image_meta_inspector.js').read_text('utf8'))
            report = nodes.build_report('album/test.png', full=False)
            self.assertEqual(report['positive'], 'sample-A')
            self.assertEqual(report['negative'], 'sample-B')
            self.assertIsInstance(json.loads(report['settings_json']), dict)
            self.assertNotIn('report_json', report)


if __name__ == '__main__':
    unittest.main()
