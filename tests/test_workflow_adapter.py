"""Offline workflow editor, adapter and execution boundary tests."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'py'), str(ROOT / 'plugins' / 'toolflow')]
TEMP = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(TEMP.cleanup)
for key in list(os.environ):
    if key.startswith('AGENT_BRIDGE_'):
        del os.environ[key]
os.environ.update(AGENT_BRIDGE_HOME=TEMP.name, AGENT_BRIDGE_ROOT=TEMP.name)

from agentbridge import registry
from agentbridge.output import CliError
from agentbridge.services import lora, run_api
from toolflow_core import adapter, api, assets, controls, importer, mimi

INFO = {
    'Example': {'input': {'required': {
        'text': ['STRING', {'multiline': True}], 'flag': ['BOOLEAN', {}],
        'size': ['INT', {'min': 1, 'max': 12}], 'model': [['private.asset', 'other'], {}],
    }}},
    controls.MANAGER: {'input': {'required': {'text': ['STRING', {}], 'loras': ['LORAS', {}]}}},
}
ROW = dict(name='sample.v2', strength=0.75, clipStrength=-0.25, active=True)


def example():
    return {
        'private-node': dict(class_type='Example', inputs=dict(text='private-text', flag=True, size=4,
                                                               model='private.asset')),
        '2': dict(class_type=controls.MANAGER, inputs={
            'text': ['private-node', 0], 'loras': [ROW.copy()],
            '__lm_autocomplete_meta_text': {'note': 'editor-only'},
        }),
    }


class WorkflowAdapter(unittest.TestCase):
    def setUp(self):
        self.ident = self._testMethodName
        self.client = Mock()
        self.client.alive.return_value = True
        self.client.get.return_value = ['folder/sample.v2.safetensors']
        self.client.object_info_for.return_value = INFO
        self.client.submit.return_value = 'mock-task'
        for obj, name, value in [(adapter, 'ComfyClient', self.client), (importer, '_object_info', INFO),
                                 (assets, 'inventory', {'lora': []}), (run_api.plugins, 'run_hooks', None)]:
            mock = patch.object(obj, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        self.request = dict(id=self.ident)

    def call(self, op, **kw):
        return adapter.dispatch({**self.request, 'op': op, **kw})

    def open(self):
        data = self.call('open')
        self.request.update(version=data['version'], revision=data['revision'])
        return data

    def load(self, source=None):
        result = importer.import_workflow(text=json.dumps(source or example()), wf_id=self.ident,
                                          apply=True, allow_duplicate=True)
        self.assertTrue(result['applied'])
        return self.open()

    def test_local_route(self):
        handler = next(h for method, url, h in api.routes(Mock()) if method == 'POST' and url.endswith('/adapt'))
        self.assertTrue(handler.local_browser_only and handler.no_store)
        with patch.object(api.plugins, 'is_local_admin_context', return_value=False):
            self.assertEqual(handler({}, {'op': 'list'})[0], 403)
        with patch.object(api.plugins, 'is_local_admin_context', return_value=True):
            self.assertIn('items', handler({}, {'op': 'list'}))

    def test_uploaded_reference_rechecks_dynamic_image_list_without_resetting_draft(self):
        graph = example()
        graph['ref'] = dict(class_type='LoadImage', inputs=dict(image='old.png'))
        with patch.dict(INFO, LoadImage={'input': {'required': {'image': [['old.png'], {'image_upload': True}]}}}):
            data = self.load(graph)
            field = next(f for f in data['fields'] if f['type'] == 'image')
            self.assertEqual(field['options'], ['old.png'])
            self.assertTrue(field.get('dynamic_image'))
            self.client.object_info_for.reset_mock()
            INFO['LoadImage']['input']['required']['image'][0].append('new.png')
            steps = next(f for f in data['fields'] if f['type'] == 'int')
            prepared = self.call('preview', edits={field['key']: 'new.png', steps['key']: '9'})
            self.assertEqual(json.loads(prepared['graph'])['private-node']['inputs']['size'], 9)
            self.assertEqual(json.loads(prepared['graph'])['ref']['inputs']['image'], 'new.png')
            self.client.object_info_for.assert_any_call(['LoadImage'], refresh=True)
            reopened = self.open()
            self.assertEqual(next(f for f in reopened['fields'] if f['type'] == 'image')['options'],
                             ['old.png', 'new.png'])
            self.client.object_info_for.reset_mock()
            self.call('preview', edits={field['key']: 'new.png'})
            self.assertFalse(any(call.kwargs.get('refresh') for call in self.client.object_info_for.call_args_list))
            with self.assertRaises(CliError):
                self.call('preview', edits={field['key']: 'missing.png'})
            original = self.call('preview')
            self.assertEqual(json.loads(original['graph'])['ref']['inputs']['image'], 'old.png')
            self.client.submit.assert_not_called()

    def test_image_routes_share_sources_keep_mask_keys_and_skip_unknown_links(self):
        from agentbridge.services.workflow_fields import auto_fields

        def n(cls, **inputs):
            return dict(class_type=cls, inputs=inputs)

        graph = {'start': n('LoadImage', image='base.png'), 'ref': n('LoadImage', image='a.png'),
                 'mask': n('LoadImage', image='mask.png'), 'off': n('LoadImage', image='off.png'),
                 'control': n('LoadImage', image='control.png'), 'opaque': n('LoadImage', image='x.png'),
                 'switch': n('ComfySwitchNode', switch=True, on_true=['start', 0], on_false=['off', 0]),
                 'scale': n('ImageScale', image=['switch', 0]),
                 'encode': n('VAEEncodeForInpaint', pixels=['scale', 0], mask=['mask', 1]),
                 'clip': n('TextEncodeQwenImageEditPlus', image1=['ref', 0], image2=['start', 0]),
                 'pose': n('ControlNetApply', image=['control', 0], conditioning=['clip', 0]),
                 'sample': n('KSampler', latent_image=['encode', 0], positive=['pose', 0], denoise=1,
                             model=['opaque', 0]), 'end': n('SaveImage', images=['sample', 0])}
        spec = auto_fields(graph)
        fields = {f['node']: f for f in spec['fields'] if f['type'] == 'image'}
        self.assertEqual(set(fields), {'start', 'ref', 'mask', 'control', 'opaque'})
        self.assertIn('底图 / 参考图', fields['start']['label'])
        self.assertIn('控制图', fields['control']['label'])
        self.assertIn('参考图', fields['ref']['label'])
        self.assertIn('图片', fields['opaque']['label'])
        self.assertEqual((fields['mask']['key'], fields['mask']['image_role']), ('image_2', 'mask'))
        self.assertEqual(registry.apply_values(graph, spec, {'denoise': '.35'})['sample']['inputs']['denoise'], .35)
        graph['sample']['inputs']['denoise'] = ['opaque', 0]
        self.assertNotIn('denoise', registry.field_map(auto_fields(graph)))

    def test_scene_inputs_follow_the_active_output_and_control_model(self):
        def n(cls, **inputs):
            return dict(class_type=cls, inputs=inputs)

        graph = {'a': n('LoadImage', image='a.png'), 'b': n('LoadImage', image='b.png'),
                 'off': n('LoadImage', image='unused.png'), 'scale': n('ImageScale', image=['b', 0]),
                 'net': n('ControlNetLoader', control_net_name='depth.safetensors'),
                 'line': n('LineArtPreprocessor', image=['a', 0]),
                 'apply': n('ControlNetApplyAdvanced', image=['scale', 0], control_net=['net', 0],
                            positive=['pos', 0], negative=['neg', 0]),
                 'apply2': n('ControlNetApply', image=['line', 0], conditioning=['apply', 0]),
                 'pos': n('CLIPTextEncode', text='positive'), 'neg': n('CLIPTextEncode', text='negative'),
                 'l': n('EmptyLatentImage', width=512, height=768),
                 'sampler': n('KSampler', latent_image=['l', 0], positive=['apply2', 0], negative=['apply', 1]),
                 'save': n('SaveImage', images=['sampler', 0])}
        data = self.load(graph)
        tools = data['input_tools'][0]
        images = {s['node']: s for s in tools['images']}
        self.assertEqual(set(images), {'a', 'b'})
        self.assertEqual(images['a']['controls'][0]['preprocessor'], 'LineArtPreprocessor')
        control = images['b']['controls'][0]
        self.assertEqual(control['name'], 'depth.safetensors')
        self.assertIn(control['key'], {f['key'] for f in data['fields']})
        self.assertEqual([slot['node'] for slot in tools['prompts']], ['pos'])
        self.assertEqual([size['node'] for size in tools['sizes']], ['l'])

    def test_unmapped_images_and_denoise_in_legacy_graph(self):
        graph = {'a': dict(class_type='LoadImage', inputs=dict(image='a.png')),
                 'b': dict(class_type='LoadImage', inputs=dict(image='b.png')),
                 'l': dict(class_type='VAEEncode', inputs=dict(pixels=['a', 0])),
                 'r': dict(class_type='ReferenceLatent', inputs=dict(latent=['l', 0])),
                 's': dict(class_type='KSampler', inputs=dict(denoise=1, latent_image=['l', 0]))}
        info = {n['class_type']: {'input': {}} for n in graph.values()}
        info['LoadImage']['input']['required'] = {'image': [['a.png', 'b.png'], {}]}
        with patch.dict(INFO, info):
            self.load(graph)
            legacy = dict(key='base', node='a', input='image', label='Old image', type='text')
            registry.update_spec_file(self.ident, lambda spec: spec.update(fields=[legacy], defaults={}))
            data = self.open()
            self.assertEqual(next(f['type'] for f in data['fields'] if f['key'] == 'base'), 'image')
            slots = data['input_tools'][0]['images']
            self.assertEqual([t['node'] for t in slots], ['a', 'b'])
            self.assertIn('底图 / 参考图', slots[0]['label'])
            denoise = next(f for f in data['fields'] if f.get('input') == 'denoise')
            INFO['LoadImage']['input']['required']['image'][0].extend(['new.png', 'new2.png'])
            edits = {slots[0]['key']: 'new2.png', slots[1]['key']: 'new.png', denoise['key']: '0.25'}
            before = json.loads(self.call('preview')['graph'])
            result = json.loads(self.call('preview', edits=edits)['graph'])
            self.assertEqual(result['a']['inputs']['image'], 'new2.png')
            self.assertEqual(result['b']['inputs']['image'], 'new.png')
            self.assertEqual(result['s']['inputs'], dict(denoise=.25, latent_image=['l', 0]))
            self.assertEqual(json.loads(self.call('preview')['graph']), before)
            self.client.submit.assert_not_called()

    def test_layout_import_and_preview_keep_wrapper_links_and_metadata(self):
        box = dict(x=100, y=50, width=200, height=150, metadata=dict(type='obj', desc='box', extra=5))
        graph = {'grid': dict(class_type='PrimitiveInt', inputs=dict(value=1000)),
                 'a': dict(class_type='CreateBoundingBoxes', inputs=dict(width=['grid', 0], height=500,
                           last_incoming=[], editor_state={'__value__': [box], 'extra': 1})),
                 'b': dict(class_type='MOSSImageLayoutPrompt', inputs=dict(element=['a', 2], prompt='example',
                           width=1000, height=500, character_boxes='1')),
                 'c': dict(class_type='MossImagePromptBuilderKJ', inputs=dict(elements_data='', width=768, height=512)),
                 'd': dict(class_type='MOSS_Layout_Editor', inputs=dict(layout_state='')),
                 'e': dict(class_type='MOSS_Layout_Editor', inputs=dict(layout_state=['b', 0]))}
        with patch.dict(INFO, {n['class_type']: {'input': {}} for n in graph.values()}):
            data = self.load(graph)
            layouts = {s['kind']: s for s in data['input_tools'][0]['layouts']}
            self.assertEqual(len(data['input_tools'][0]['layouts']), 3)
            self.assertEqual(layouts['moss']['node'], 'd')
            self.assertEqual(layouts['kj']['node'], 'c')
            core = layouts['core']
            self.assertFalse(core['edit_size'])
            self.assertEqual(next(f['default'] for f in data['fields'] if f['key'] == core['width']), 1000)
            self.assertNotIn('example', json.dumps(self.call('brief')))
            for invalid in ('[', '{}', '["e", 1]', '[1,2]'):
                with self.assertRaises(CliError):
                    self.call('preview', edits={core['key']: invalid})
            moved = dict(box, x=400)
            edits = {core['key']: json.dumps([moved]), core['characters']: ''}
            actual = json.loads(self.call('preview', edits=edits)['graph'])
            self.assertEqual(actual['a']['inputs']['editor_state'], {'__value__': [moved], 'extra': 1})
            self.assertEqual(actual['a']['inputs']['last_incoming'], {'__value__': []})
            self.assertEqual(actual['a']['inputs']['width'], ['grid', 0])
            self.assertEqual(actual['b']['inputs'], dict(graph['b']['inputs'], character_boxes=''))
            self.assertEqual(actual['e'], graph['e'])
            self.assertEqual(json.loads(self.call('preview')['graph'])['a']['inputs']['editor_state']['__value__'], [box])

    def test_layout_validation_only_applies_to_edited_layouts(self):
        graph = {'1': dict(class_type='MOSS_Layout_Editor', inputs=dict(layout_state='')),
                 '2': dict(class_type='MossImagePromptBuilderKJ', inputs=dict(elements_data='[]', width=640, height=480))}
        with patch.dict(INFO, {n['class_type']: {'input': {}} for n in graph.values()}):
            data = self.load(graph)
            moss, kj = [s['key'] for s in data['input_tools'][0]['layouts']]
            for edits in ({moss: '{'}, {kj: 'bad'}, {kj: '{}'}, {kj: '[1]'}):
                with self.assertRaises(CliError):
                    self.call('preview', edits=edits)
            self.assertEqual(json.loads(self.call('preview', edits={kj: '[]'})['graph'])['1'], graph['1'])
            raw = dict(width=640, height=480, summary=dict(caption='test', canvas='single'), extra=1,
                       strict_validation=False, items=[dict(label='object', bbox=[4, 2, 8, 9], caption='box', id='box')])
            result = json.loads(self.call('preview', edits={moss: json.dumps(raw)})['graph'])
            layout = json.loads(result['1']['inputs']['layout_state'])
            self.assertEqual(layout, dict(raw, version=1, summary='test', summary_extra={'canvas': 'single'}))

    def test_native_box_ui_widget_and_empty_api_array(self):
        info = {'input': {'required': {'width': ['INT'], 'height': ['INT'], 'editor_state': ['BOUNDING_BOXES', {}]},
                          'optional': {'last_incoming': ['BOUNDING_BOXES', {}]}}}
        ui = dict(nodes=[dict(id=1, type='CreateBoundingBoxes', widgets_values=[640, 480, [], []])], links=[])
        with patch.dict(INFO, CreateBoundingBoxes=info):
            self.load(ui)
            inputs = json.loads(self.call('preview')['graph'])['1']['inputs']
            self.assertEqual(inputs, dict(width=640, height=480, editor_state={'__value__': []}, last_incoming={'__value__': []}))
            api_graph = {'1': dict(class_type='CreateBoundingBoxes', inputs=dict(width=640, height=480, editor_state=[]))}
            self.assertEqual(importer.preview(text=json.dumps(api_graph))['status'], 'ok')
            api_graph['1']['inputs']['editor_state'] = [1, 2, 3]
            with self.assertRaises(CliError):
                importer.preview(text=json.dumps(api_graph))

    def test_reference_upload_keeps_explicit_image_restrictions(self):
        field = dict(key='ref', label='Image', type='image', options=['allowed.png'])
        plan = dict(fields=[field], slots={})
        with self.assertRaisesRegex(CliError, '不在可选范围内'):
            adapter._execute({}, plan, {'styles': {}}, {'edits': {'ref': 'new.png'}}, None, self.client)
        self.client.object_info_for.assert_not_called()

    def test_image_drop_single_batch_guards_final_graph_before_submit(self):
        graph = example()
        graph['private-node']['inputs']['batch_size'] = 5
        with patch.dict(INFO['Example']['input']['required'], batch_size=['INT', {'min': 1, 'max': 10}]):
            data = self.load(graph)
            field = next(f for f in data['fields'] if f.get('input') == 'batch_size')
            with self.assertRaisesRegex(CliError, '批量'):
                self.call('submit', single_image=True, request_id=self.ident)
            self.client.submit.assert_not_called()
            edits = {field['key']: 1}
            for _ in range(2):
                self.call('submit', single_image=True, edits=edits, request_id=self.ident)
            self.client.submit.assert_called_once()
            submitted = self.client.submit.call_args.args[0]
            self.assertEqual(submitted['private-node']['inputs']['batch_size'], 1)
            preview = self.call('preview')
            self.assertEqual(json.loads(preview['graph'])['private-node']['inputs']['batch_size'], 5)

    def test_native_image_style_uses_runtime_slots_and_retains_saved_binding(self):
        graph = example()
        graph['2'] = dict(class_type='LoraLoader', inputs=dict(model=['private-node', 0], clip=['private-node', 1],
                          lora_name='old', strength_model=0.5, strength_clip=1))
        graph['3'] = dict(class_type='Result', inputs=dict(model=['2', 0], clip=['2', 1]))
        info = dict(Result={'input': {'required': {}}}, LoraLoader={'input': {'required': {
            'lora_name': [['old', 'sample.v2'], {}], 'strength_model': ['FLOAT', {}], 'strength_clip': ['FLOAT', {}]}}})
        with patch.dict(INFO, info), patch.object(lora, '_lora_index', return_value={}):
            fields = self.load(graph)['fields']
            key = next(f['key'] for f in fields if f['type'] == 'loras')
            self.assertFalse(any(f.get('input') == 'lora_name' and not f.get('hidden') for f in fields))
            existing = json.loads(self.call('preview')['graph'])
            self.assertEqual(existing['2']['inputs']['lora_name'], 'old')
            self.call('save_style', name='Image', target=key, rows=[ROW])
            self.open()
            prepared = json.loads(self.call('preview')['graph'])
            source = prepared['3']['inputs']['model'][0]
            self.assertNotIn('2', prepared)
            self.assertEqual(prepared[source]['inputs']['lora_name'], ROW['name'])
            self.assertEqual(prepared[source]['inputs']['strength_clip'], ROW['clipStrength'])
            clean = json.loads(self.call('preview', edits={key: []})['graph'])
            self.assertEqual(clean['3']['inputs']['model'], ['private-node', 0])
            self.assertEqual(clean['3']['inputs']['clip'], ['private-node', 1])
            self.call('submit', single_image=True, request_id=self.ident)
            self.client.submit.assert_called_once_with(prepared, require_receipt=True)

    def test_plain_sampler_can_use_image_style_without_persisting_new_nodes(self):
        graph = {'source': example()['private-node'],
                 'sampler': dict(class_type='KSampler', inputs=dict(model=['source', 0]))}
        info = dict(KSampler={'input': {'required': {'model': ['MODEL', {}]}}},
                    LoraLoaderModelOnly={'input': {'required': {'model': ['MODEL', {}],
                                         'lora_name': [['sample.v2'], {}], 'strength_model': ['FLOAT', {}]}}})
        with patch.dict(INFO, info), patch.object(lora, '_lora_index', return_value={}):
            fields = self.load(graph)['fields']
            key = next(f['key'] for f in fields if f['type'] == 'loras')
            prepared = json.loads(self.call('preview', edits={key: [ROW]})['graph'])
            source = prepared['sampler']['inputs']['model'][0]
            self.assertEqual(prepared[source]['class_type'], 'LoraLoaderModelOnly')
            self.assertEqual(prepared[source]['inputs']['model'], ['source', 0])
            self.assertEqual(json.loads(self.call('preview')['graph'])['sampler']['inputs']['model'], ['source', 0])

    def test_import_and_preview(self):
        data = self.load()
        self.assertIn(self.ident, [i['id'] for i in self.call('list')['items']])
        fields = {f['type']: f for f in data['fields']}
        brief = json.dumps(self.call('brief'))
        for secret in ('private-node', 'private-text', 'private.asset', 'sample.v2', 'editor-only'):
            self.assertNotIn(secret, brief)
        self.assertEqual(fields['loras']['default'][0]['clipStrength'], '-0.25')
        edits = {fields['int']['key']: '9', fields['loras']['key']: [dict(ROW, strength=0.125)]}
        graph = json.loads(self.call('preview', edits=edits)['graph'])
        self.assertEqual(graph['private-node']['inputs']['size'], 9)
        inputs = graph['2']['inputs']
        self.assertNotIn('__lm_autocomplete_meta_text', inputs)
        self.assertEqual(inputs['text'], ['private-node', 0])
        self.assertEqual(inputs['loras']['__value__'][0]['strength'], '0.125')
        self.client.submit.assert_not_called()
        for _ in range(2):
            self.assertEqual(self.call('submit', edits=edits, request_id=self.ident)['prompt_id'], 'mock-task')
        self.client.submit.assert_called_once_with(graph, require_receipt=True)
        self.client.object_info_for.side_effect = AssertionError('回执查询不应再次预检')
        self.assertEqual(self.call('receipt', request_id=self.ident)['prompt_id'], 'mock-task')
        self.client.object_info_for.side_effect = None
        with self.assertRaises(CliError):
            self.call('submit', edits={}, request_id=self.ident)
        for bad in ({'unknown': 0}, {fields['int']['key']: 19}, {fields['bool']['key']: 1},
                    {fields['select']['key']: 'absent'}, {fields['loras']['key']: [dict(ROW, active=1)]}):
            with self.assertRaises(CliError):
                self.call('preview', edits=bad)

    def test_lost_receipt_never_requeues_the_same_request(self):
        self.load()
        self.client.submit.side_effect = CliError('comfy_timeout', 'timeout')
        for op in ('submit', 'receipt', 'submit'):
            with self.assertRaises(CliError) as error:
                self.call(op, request_id=self.ident)
            self.assertEqual(error.exception.code, 'receipt_unknown')
        self.client.submit.assert_called_once()
        self.client.submit.side_effect = None
        self.client.submit.return_value = '  '
        with self.assertRaises(CliError) as error:
            self.call('submit', request_id='bad-receipt')
        self.assertEqual(error.exception.code, 'receipt_unknown')
        client = run_api.ComfyClient()
        with patch.object(client, 'post', return_value=['unexpected']) as post, self.assertRaises(CliError) as error:
            run_api.submit_prepared({'graph': example()}, validate=False, expected_target=None,
                                    client=client, require_receipt=True)
        self.assertEqual(error.exception.code, 'receipt_unknown')
        post.assert_called_once()

    def test_ui_source_and_provider(self):
        ui = dict(nodes=[dict(id=1, type='Example', inputs=[], outputs=[], mode=0,
                              widgets_values=['private-text', True, 4, 'other'])], links=[])
        provider = Mock()
        provider.matches.side_effect = lambda data: bool(data.get('nodes'))
        provider.describe.return_value = dict(kind='sample', fields=[controls.control('size', 'Size', 'Main', 4)],
                                              slots={}, topology=[], notes=[])
        provider.build.side_effect = lambda plan, values, library: ({'1': dict(class_type='Example', inputs=dict(
            text='test', flag=True, model='other', size=values['size']))}, {})
        with patch.object(adapter, 'PROVIDERS', (provider,)):
            self.assertEqual(self.load(ui)['kind'], 'sample')
            with patch.object(run_api.plugins, 'run_hooks', return_value={'params': {'size': 7}}):
                graph = json.loads(self.call('preview')['graph'])
            self.assertEqual(graph['1']['inputs']['size'], 7)
            source = adapter._source(registry.get(self.ident))
            source.write_text(json.dumps(dict(ui, links=[[1]])), encoding='utf8')
            with self.assertRaisesRegex(CliError, '源画布'):
                self.call('open', refresh=True)
            source.unlink()
            with self.assertRaisesRegex(CliError, '缺少源画布'):
                self.call('open', refresh=True)

    def test_moss_manager_serialization(self):
        rows = [ROW, dict(ROW, clipStrength=0), dict(ROW, active=False)]
        node = dict(id=439, type=controls.MANAGER)
        ui = dict(nodes=[node], definitions=dict(subgraphs=[]))
        hidden = dict(textWidgetName='text')
        for names, values in (([], ['body', rows]), ([], [hidden, 'body', rows]),
                              (['loras', '__lm_autocomplete_meta_text', 'text'], [rows, hidden, 'body'])):
            node.update(widgets_values=values, properties={'__lm_widget_ids': names})
            slots, _ = mimi._library(ui)
            self.assertEqual((slots['439']['text'], slots['439']['rows']), ('body', rows))

    def test_connected_and_legacy_managers(self):
        graph = example()
        graph['2']['inputs']['loras'] = ['private-node', 1]
        self.assertNotIn('loras', [f['type'] for f in self.load(graph)['fields']])
        actual = json.loads(self.call('preview')['graph'])
        self.assertEqual(actual['2']['inputs']['loras'], ['private-node', 1])
        spec = dict(fields=[dict(key='stack', type='loras', node='2', input='loras')])
        with self.assertRaisesRegex(CliError, '已连线'):
            registry.apply_values(actual, spec, {'stack': []})
        path = registry.api_path(registry.get(self.ident))
        legacy = example()
        legacy['2']['inputs']['loras'] = []
        path.write_text(json.dumps(legacy), encoding='utf8')
        with self.assertRaises(CliError):
            self.call('preview')
        data = self.open()
        self.assertEqual(next(f for f in data['fields'] if f['type'] == 'loras')['default'], [])
        self.assertEqual(json.loads(self.call('preview')['graph'])['2']['inputs']['loras'], {'__value__': []})

    def test_missing_names_and_disabled_rows(self):
        self.assertEqual(lora.lora_stem('dir/sample.v2.safetensors'), 'sample.v2')
        inv = dict(lora=[dict(rel='sample.safetensors', name='sample', stem='sample')])
        self.assertEqual(assets.match('lora', 'sample.v2', inv)['status'], 'missing')
        data = self.load()
        key = next(f['key'] for f in data['fields'] if f['type'] == 'loras')
        self.client.get.return_value = ['sample.safetensors']
        with self.assertRaisesRegex(CliError, '缺少 1 条'):
            self.call('submit', request_id=self.ident)
        self.client.submit.assert_not_called()
        self.call('preview', edits={key: [dict(ROW, active=False)]})

    def test_lora_catalog_matches_paths_without_exposing_local_paths(self):
        local = dict(name='sample.v2', rel='folder/sample.v2.safetensors', path='private-path',
                     file_path='private-full-path', trigger_words=['sample-word'])
        with patch.object(lora, 'scan_loras', return_value=[local]):
            catalog = self.call('loras')
        self.assertTrue(catalog['verified'])
        self.assertEqual(len(catalog['items']), 1)
        self.assertNotIn('private', str(catalog))
        self.assertEqual(catalog['items'][0]['trigger_words'], ['sample-word'])
        rows = [ROW, dict(ROW, name='folder/sample.v2.safetensors'), dict(ROW, name='other/sample.v2')]
        self.assertEqual(adapter._resolve_rows(rows, adapter._inventory(self.client))['remapped'], {2: 'folder/sample.v2'})

    def test_moved_manager_files_resolve_for_preview_and_submission_only(self):
        graph = example()
        rows = [dict(ROW, name=r'old\SAMPLE.v2', locked=True), dict(ROW, active=False, name='not-installed'),
                dict(ROW, name='FOLDER/sample.v2.safetensors')]
        graph['2']['inputs'].update(loras=rows, text='prefix ' + registry._loras_text(rows) + ' suffix')
        self.load(graph)
        saved = self.call('save_style', name='Moved', rows=rows)
        style, = saved['styles']
        self.assertEqual((style['active'], style['count'], style['missing'], style['ambiguous']), (2, 3, 0, 0))
        self.open()
        original = self.call('style', style=style['id'])
        self.assertEqual(original['rows'], controls.normalize_rows(rows))
        self.assertEqual(original['missing'], [])
        preview = json.loads(self.call('preview')['graph'])
        inputs = preview['2']['inputs']
        resolved = inputs['loras']['__value__']
        self.assertEqual([r['name'] for r in resolved], ['folder/sample.v2', 'not-installed', 'folder/sample.v2.safetensors'])
        self.assertTrue(resolved[0]['locked'])
        self.assertEqual(inputs['text'], 'prefix ' + registry._loras_text(resolved) + ' suffix')
        self.call('submit', request_id=self.ident)
        self.client.submit.assert_called_once_with(preview, require_receipt=True)
        self.assertEqual(self.call('style', style=style['id']), original)
        self.assertEqual(registry.load_graph(registry.get(self.ident))['2']['inputs']['loras']['__value__'], rows)

    def test_ambiguous_names_require_a_path_and_never_guess(self):
        self.client.get.return_value = ['one/sample.v2.pt', 'two/Sample.v2.safetensors']
        data = self.load()
        key = next(f['key'] for f in data['fields'] if f['type'] == 'loras')
        rows = [ROW, dict(ROW, name='old/sample.v2'), dict(ROW, name='absent'), dict(ROW, active=False)]
        style, = self.call('save_style', name='Mix', rows=rows)['styles']
        self.assertEqual((style['ambiguous'], style['missing'], style['active'], style['count']), (2, 1, 3, 4))
        self.open()
        for name in ['sample.v2', 'old/sample.v2']:
            with self.assertRaisesRegex(CliError, '同名'):
                self.call('submit', edits={key:[dict(ROW, name=name)]}, request_id=self.ident)
        self.client.submit.assert_not_called()
        row = dict(ROW, name='TWO/sample.v2')
        graph = json.loads(self.call('preview', edits={key:[row]})['graph'])
        self.assertEqual(graph['2']['inputs']['loras']['__value__'][0]['name'], 'two/Sample.v2')
        self.assertEqual(graph['2']['inputs']['text'], ['private-node', 0])
        inv = dict(lora=[dict(rel=rel, name=lora.lora_stem(rel), stem=lora.lora_stem(rel))
                         for rel in self.client.get.return_value])
        self.assertEqual(assets.match('lora', row['name'], inv)['local_name'], r'two\Sample.v2.safetensors')
        self.assertEqual(assets.match('lora', 'old/sample.v2', inv)['status'], 'ambiguous')

    def test_lora_paths_prefer_real_folders_then_legacy_roots_and_correct_extensions(self):
        index = assets.LoraIndex(['one/Dual.safetensors', 'two/Dual.safetensors', 'alt/Mix.pt', 'alt/Mix.bin'])
        names = [r'models\loras\one\Dual.safetensors', 'LoRAs/two/Dual', 'one/Dual.pt', 'alt/mix.bin',
                 'Dual', 'old/Dual.safetensors', 'alt/Mix', '../one/Dual.safetensors']
        result = adapter._resolve_rows([dict(ROW, name=name) for name in names], index)
        self.assertEqual(result['remapped'], {0: 'one/Dual.safetensors', 1: 'two/Dual',
                                              2: 'one/Dual.safetensors', 3: 'alt/Mix.bin'})
        self.assertEqual(result['ambiguous'], [4, 5, 6])
        self.assertEqual(result['missing'], [7])
        index = assets.LoraIndex(['loras/one/Dual.pt', 'one/Dual.pt'])
        self.assertEqual(index.matches('loras/one/Dual.pt'), ['loras/one/Dual.pt'])

    def test_manager_text_survives_remap_disable_and_explicit_stack_changes(self):
        graph = example()
        text = 'prefix\n<LoRA:old:0.750:-0.25>, middle\n<lora:other:1> suffix'
        rows = [dict(ROW, name='old'), dict(ROW, name='other'), dict(ROW, name='old', active=False)]
        inputs = graph['2']['inputs']
        inputs.update(loras={'__value__': rows}, text=text)
        items = [dict(row, status='remapped', local_name='folder/new') for row in rows]
        items[1]['status'] = 'missing'
        analysis = dict(lora=dict(stacks=[dict(node='2', items=items)]))
        importer._apply_remaps(graph, analysis)
        self.assertEqual(inputs['text'], text.replace('old', 'folder/new'))
        self.assertEqual(rows[2]['name'], 'old')
        importer.filter_missing_lora_graph(graph, analysis)
        self.assertEqual(inputs['text'], text.replace('old', 'folder/new').replace('<lora:other:1>', ''))
        spec = dict(fields=[dict(key='stack', type='loras', node='2', input='loras')])
        replaced = registry.apply_values(graph, spec, {'stack': [ROW]})['2']['inputs']
        self.assertEqual(replaced['text'], 'prefix\n<lora:sample.v2:0.75:-0.25>, middle\n suffix')
        cleared = registry.apply_values(graph, spec, {'stack': []})['2']['inputs']
        self.assertEqual(cleared['text'], 'prefix\n, middle\n suffix')
        inputs['text'] = 'body only\n'
        importer._apply_remaps(graph, analysis)
        self.assertEqual(inputs['text'], 'body only\n')

    def test_unverified_catalog_cannot_claim_missing_or_submit_active_rows(self):
        self.client.get.return_value = []
        data = self.load()
        key = next(f['key'] for f in data['fields'] if f['type'] == 'loras')
        style, = self.call('save_style', name='Mix', rows=[ROW, dict(ROW, active=False)])['styles']
        self.assertEqual((style['unverified'], style['missing']), (1, 0))
        self.open()
        with patch.object(lora, 'scan_loras', return_value=[dict(name='sample.v2', rel='folder/sample.v2')]):
            self.assertFalse(self.call('loras')['verified'])
            self.client.get.return_value = ['../invalid']
            self.assertFalse(self.call('loras')['verified'])
            with self.assertRaisesRegex(CliError, '未核实'):
                self.call('submit', request_id=self.ident)
            self.client.submit.assert_not_called()
            self.call('preview', edits={key:[dict(ROW, active=False)]})
            self.client.get.return_value = [r'Folder\Sample.v2.pt']
            catalog = self.call('loras')
            self.assertTrue(catalog['verified'])
            self.assertEqual([i['rel'] for i in catalog['items']], ['Folder/Sample.v2.pt'])
            self.assertEqual(self.call('open', refresh=True)['styles'][0]['unverified'], 0)
            self.client.get.side_effect = CliError('comfy_down', 'offline')
            self.assertFalse(self.call('loras')['verified'])
            with self.assertRaisesRegex(CliError, '未核实'):
                self.call('preview')
        with patch.object(lora, 'scan_loras', side_effect=OSError('private-dir')):
            with self.assertRaisesRegex(CliError, '未核实'):
                self.call('loras')
            self.client.get.side_effect = None
            catalog = self.call('loras')
            self.assertTrue(catalog['verified'])
            self.assertIn('详情', catalog['warning'])
            self.assertNotIn('private-dir', str(catalog))

    def test_layout_revision_and_recovery(self):
        data = self.load()
        flag = next(i for i, f in enumerate(data['fields']) if f['type'] == 'bool')
        choice = next(i for i, f in enumerate(data['fields']) if f['type'] == 'select')
        layout = dict(version=1, fields=[dict(id=choice, label='Model', group='Settings', level='more',
                                             when={'id': flag, 'is': 1})])
        self.assertEqual(self.call('check', layout=layout)['layout'], layout)
        invalid = [dict(id=True), dict(id=-1), dict(id=999), dict(id=0, level='code'),
                   dict(id=0, default='injected'), dict(id=0, label=' '), dict(id=choice, when={'id': flag, 'is': 2})]
        for fields in [[row] for row in invalid] + [[dict(id=0)] * 2,
                layout['fields'] + [dict(id=flag, when={'id': choice, 'is': 1})]]:
            with self.assertRaises(CliError):
                self.call('save_layout', layout=dict(version=1, fields=fields))
        with self.assertRaises(CliError):
            self.call('check', layout=dict(version=True, fields=[]))
        with patch.object(adapter, 'atomic_write_json', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                self.call('save_layout', layout=layout)
        self.assertEqual(self.open()['revision'], 0)
        self.call('save_layout', layout=layout)
        with self.assertRaisesRegex(CliError, '另一窗口'):
            self.call('rollback')
        self.assertEqual(self.open()['layout'], layout)
        self.call('rollback')
        self.assertEqual(self.open()['layout']['fields'], [])

    def test_preset_and_origin(self):
        self.load()
        key = self.call('save_style', name='Style', rows=[ROW])['style']
        self.assertEqual(self.open()['styles'][0]['id'], key)
        self.assertEqual(self.call('style', style=key)['rows'][0]['clipStrength'], '-0.25')
        self.call('save_style', name='Rename', style=key, rows=[])
        self.assertEqual(self.open()['styles'][0]['name'], 'Rename')
        self.call('delete', style=key)
        self.assertEqual(self.open()['styles'], [])
        plan = dict(slots={'MA00': dict(name='Original', bank='MA', rows=[ROW], node=481)},
                    fields=[controls.control('MA', 'Style', 'Main', 'MA00', kind='slot')])
        state = dict(styles={})
        copied = adapter._save(plan, state, dict(op='save_style', name='Copy', rows=[ROW], copy_from='MA00'))
        values = dict(bus='只用 A', MA=copied['style'], **{f'on{n}': True for n in mimi.LAYERS})
        self.assertEqual(mimi.chain(values, 'm', adapter._library(plan, state)),
                         ['439', '469', '423', 'MA', '445', '440'])
        adapter._save(plan, state, dict(op='delete', style='MA00'))
        self.assertEqual(adapter._fields(plan, state)[0]['default'], '')
        adapter._save(plan, state, dict(op='restore', style='MA00'))
        self.assertEqual(adapter._fields(plan, state)[0]['default'], 'MA00')

    def test_bound_manager_roundtrip(self):
        fields = self.load()['fields']
        key = next(f['key'] for f in fields if f['type'] == 'loras')
        rows = [ROW, dict(ROW, active=False, strength=0, clipStrength=0.5), ROW]
        result = self.call('save_style', name='Variation', target=key, rows=rows)
        data = self.open()
        self.assertEqual(data['bindings'], {key: result['style']})
        expected = controls.normalize_rows(rows)
        self.assertEqual(next(f['default'] for f in data['fields'] if f['key'] == key), expected)
        self.assertEqual(self.call('stacks', styles=[result['style']])['rows'][0], expected)
        graph = json.loads(self.call('preview')['graph'])
        self.assertEqual(graph['2']['inputs']['loras']['__value__'], expected)
        with self.assertRaises(CliError):
            self.call('save_style', target='unknown', name='Variation', rows=rows)
        self.call('delete', style=result['style'])
        self.assertEqual(self.open()['bindings'], {})
        self.assertEqual(len(json.loads(self.call('preview')['graph'])['2']['inputs']['loras']['__value__']), 1)

    def test_slot_default_and_temporary_stack(self):
        plan = dict(fields=[controls.control('MA', 'Style', 'Main', 'MA00', kind='slot', bank='MA')],
                    slots={k: dict(name=k, bank='MA', rows=[], node=n) for n, k in enumerate(('MA00', 'MA01'))})
        state = dict(styles={})
        adapter._save(plan, state, dict(op='save_style', target='MA', style='MA01', name='Filled', rows=[ROW]))
        self.assertEqual(adapter._fields(plan, state)[0]['default'], 'MA01')
        with self.assertRaises(CliError):
            adapter._draft_library(plan, state, {'MA01': [ROW]})
        temporary = adapter._draft_library(plan, state, {'draft_MA': [ROW, dict(ROW, active=False)]})
        self.assertEqual(len(temporary['draft_MA']['rows']), 2)
        self.assertNotIn('draft_MA', adapter._library(plan, state))
        adapter._save(plan, state, dict(op='restore', style='MA01'))
        self.assertEqual(adapter._fields(plan, state)[0]['default'], 'MA00')

    def test_variants_and_seed_precision(self):
        fields = [dict(key='noise', type='seed', variant_defaults={'alt': 2**63 + 1}),
                  dict(key='steps', type='int', variants=['base'])]
        values = dict(noise=4, steps=1)
        self.assertEqual(controls.variant_params(fields, values, {'steps': 1}, 'alt'), {'noise': 2**63 + 1})
        self.assertEqual(controls.variant_params(fields, values, {'noise': 4}, 'alt'), {'noise': 4})

    def test_previz_copy_format(self):
        examples = json.loads((ROOT / 'tests/previz-golden.json').read_text('utf8'))
        for scene in examples['scenarios']:
            data = scene['layout']
            state = json.loads(mimi._layout_state(json.dumps(data), 'example'))
            self.assertEqual(len(state['items']), len(data['objects']) + len(data.get('layout_boxes', [])))
            self.assertEqual(state['height'], data['canvas']['height'])

    def test_optional_layout_and_rewired_sampler(self):
        layout = dict(width=512, height=512, summary={'caption': ''},
                      items=[dict(label='object', bbox=[0, 0, 32, 32], name='sample', depth_m=1)])
        state = json.loads(mimi._layout_state(json.dumps({'moss_draft_skeleton': layout}), 'sample'))
        self.assertEqual(state['items'], [dict(label='object', bbox=[0, 0, 32, 32], caption='sample')])
        layout['items'][0]['bbox'][-1] = 800
        with self.assertRaisesRegex(CliError, 'bbox'):
            mimi._layout_state(json.dumps(layout), 'sample')
        with self.assertRaisesRegex(CliError, '#22'):
            mimi._check_wiring(dict(links=[[1, 19, 0, 22, 0], [2, 19, 0, 22, 1]]),
                               {22: {'type': 'EmptyLatentImage'}}, 16, 555, 0, 0, {})


if __name__ == '__main__':
    unittest.main()
