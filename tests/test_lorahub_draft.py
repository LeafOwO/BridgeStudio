"""Synthetic dry runs only. No plugin discovery or upstream."""
import os
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'py'))
TEMP = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(TEMP.cleanup)
os.environ.update(AGENT_BRIDGE_HOME=TEMP.name, AGENT_BRIDGE_ROOT=TEMP.name, HOME=TEMP.name, TAG_LIBRARY_HOME=TEMP.name)
from agentbridge import registry, config
from agentbridge.output import CliError
from agentbridge.services import run_api, lora, studio_edits as edits


class Draft(unittest.TestCase):
    def setUp(self):
        self.field = dict(key='weights', type='loras', node='2', input='loras')
        self.spec = dict(id='demo', fields=[self.field, dict(key='seed', node='3', input='seed', type='seed')])
        self.items = [dict(name='ink/sample.safetensors', strength=0.123456789, clipStrength=0, active=True),
                      dict(name='off.safetensors', strength=0, clipStrength=-0.2, active=False)]
        self.node = dict(class_type='Lora Loader (LoraManager)', inputs=dict(loras={'__value__': self.items}))
        self.graph = {'2': self.node, '3': dict(class_type='Fake', inputs=dict(model=['2', 0]))}
        for mock in (patch.object(registry, 'api_path', return_value='demo.json'),
                     patch.object(registry, 'get', return_value=self.spec),
                     patch.object(registry, 'load_graph', return_value=self.graph),
                     patch.object(config, 'lora_dir', return_value=None),
                     patch.object(run_api.plugins, 'run_hooks', return_value=None)):
            mock.start()
            self.addCleanup(mock.stop)

    def describe(self):
        return registry.describe(self.spec)['fields'][0]

    def prepared(self):
        params = {'weights': self.items, 'seed': '18446744073709551615'}
        result = run_api.prepare_submission('demo', params, dry_run=True)
        self.assertFalse(result['submitted'])
        self.assertEqual(result['graph']['3']['inputs']['seed'], 2**64-1)
        return result['graph']

    def test_manager(self):
        field = self.describe()
        self.assertEqual(field['default'], ['ink/sample.safetensors:0.123457'])
        self.assertEqual(field['default_items'], self.items)
        self.assertNotIn('default_items', registry.public_fields(self.spec)[0])
        result = self.prepared()['2']['inputs']['loras']['__value__']
        self.assertEqual(registry.dump_lora_specs(result), self.items)
        self.assertNotIn('defaults', self.spec)
        self.assertIs(self.node['inputs']['loras']['__value__'], self.items)

    def test_native(self):
        self.field['input'] = 'lora_name'
        self.node.update(class_type='LoraLoader', inputs=dict(model=['1', 0], clip=['1', 1],
                         lora_name='original.safetensors', strength_model=0, strength_clip=-0.5))
        self.assertEqual(self.describe()['default_items'], [dict(name='original.safetensors', strength=0,
                                                               clipStrength=-0.5, active=True)])
        graph = self.prepared()
        self.assertNotIn('ab_lora_1_2', graph)
        inputs = graph['ab_lora_1_1']['inputs']
        self.assertEqual((inputs['strength_model'], inputs['strength_clip']), (0.123456789, 0))
        self.assertEqual(inputs['lora_name'], self.items[0]['name'])
        self.assertEqual(self.node['inputs']['lora_name'], 'original.safetensors')

    def test_defaults_and_invalid_weights(self):
        self.spec['defaults'] = {'weights': '<lora:a:0:-0.1>'}
        self.assertEqual(self.describe()['default_items'][0]['clipStrength'], -0.1)
        for number in (float('inf'), float('nan'), True):
            self.items[1]['clipStrength'] = number
            with self.assertRaises(CliError):
                self.prepared()

    def test_missing_mapped_input_blocks_draft_even_with_defaults(self):
        self.spec['defaults'] = {'weights': self.items}
        for key, cls in [('loras', 'Lora Loader (LoraManager)'), ('lora_name', 'LoraLoader')]:
            with self.subTest(key=key):
                self.field['input'] = key
                self.node.update(class_type=cls, inputs={'model': ['1', 0], 'clip': ['1', 1]})
                self.assertTrue(self.describe()['lora_draft_error'])
                self.assertNotIn(key, self.node['inputs'])
                self.node['inputs'][key] = [] if key == 'loras' else 'base.safetensors'
                self.assertNotIn('lora_draft_error', self.describe())

    def test_native_comma_name_is_one_entry_in_both_projections(self):
        name = 'ink/blue,green.safetensors'
        self.field['input'] = 'lora_name'
        self.node.update(class_type='LoraLoader', inputs=dict(model=['1', 0], clip=['1', 1],
                         lora_name=name, strength_model=0, strength_clip=-0.5))
        field = self.describe()
        self.assertEqual(field['default'], [name + ':0'])
        self.assertEqual(field['default_count'], 1)
        self.assertEqual(field['default_items'], [dict(name=name, strength=0, clipStrength=-0.5, active=True)])
        self.spec['defaults'] = {'weights': 'a:0.25,b:0'}
        override = self.describe()
        self.assertEqual(override['default_count'], 2)
        self.assertEqual(override['default'], ['a:0.25', 'b:0'])

    def test_link_is_not_stack(self):
        self.node['inputs']['loras'] = ['1', 0]
        self.assertTrue(self.describe()['lora_draft_error'])

    def test_trigger_submission_is_idempotent(self):
        self.spec['prompt_slot'] = 'art'
        self.spec['fields'].append(dict(key='art', type='textarea', node='3', input='text'))
        params = {'art': 'Blue water, (ink:1.2),', '__studio_words': ['blue_water', 'Ink', 'sky', 'SKY']}
        for _ in range(3):
            prepared = run_api.prepare_submission('demo', params, dry_run=True)
            self.assertEqual(prepared['graph']['3']['inputs']['text'], 'Blue water, (ink:1.2), Ink, sky')
            self.assertNotIn('__studio_words', prepared['params'])
        self.assertEqual(params['art'], 'Blue water, (ink:1.2),')
        self.assertNotIn('text', self.graph['3']['inputs'])
        for text in ('{"items":[]}', ' [1,2] '):
            self.assertEqual(edits.merge_words(self.spec, dict(params, art=text)), {'art': text})
        for bad in ('x', ['x,y'], [None], ['x']*1025, ['x'*257]):
            with self.assertRaises(CliError):
                edits.merge_words(self.spec, dict(params, __studio_words=bad))

    def test_sidecars_and_manager_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'cat.safetensors'
            path.write_bytes(b'fixture')
            path.with_suffix('.metadata.json').write_text('{"tags":["cat"]}')
            path.with_suffix('.civitai.info').write_text(json.dumps({'trainedWords': ['red_hair, Red Hair， blue\nsky']}))
            self.assertEqual(lora._read_meta(path)['trigger_words'], ['red_hair', 'blue', 'sky'])
            with patch.object(lora, '_lora_root', return_value=path.parent), \
                    patch.object(lora, 'manager_available', return_value=True), \
                    patch.object(config, 'load', return_value={}), \
                    patch.object(lora, 'manager_loras') as manager:
                row = dict(rel=path.name, trigger_words=[])
                manager.return_value = {'items':[row]}
                self.assertEqual(lora.scan_loras(True)[0]['trigger_words'], ['red_hair','blue','sky'])
                row['trigger_words'] = ['manager']
                self.assertEqual(lora.scan_loras(True)[0]['trigger_words'], ['manager'])
        self.assertEqual(lora.trigger_words({'civitai':{'trainedWords':['X', 'x', 'y']}}), ['X','y'])

    def test_lookup_never_guesses_between_duplicate_stems(self):
        inventory = [dict(rel=k+'/cat.safetensors', trigger_words=[k]) for k in ('a','b')]
        source = dict(provider='civitai', matched_by='sha256', words=['bird'])
        hub = dict(result=dict(total=1, items=[dict(locations=['sub/bird.safetensors'], sources=[source])]))
        with patch.object(lora, 'scan_loras', return_value=inventory), \
                patch.object(edits.plugins, 'call_capability', return_value=hub):
            items = edits.lookup_triggers(dict(names=['cat', 'B\\cat.safetensors', 'sub/bird', 'other']))['items']
            self.assertTrue(items[0]['ambiguous'])
            self.assertEqual([i['words'] for i in items], [[], ['b'], ['bird'], []])

    def test_components_use_real_loader_slots_and_validate_options(self):
        self.graph.update({'4':dict(class_type='DualCLIPLoader', inputs=dict(clip_name1='a',clip_name2='b')),
                           '5':dict(class_type='VAELoader', inputs=dict(vae_name=['1',0])),
                           '6':dict(class_type='UNETLoader',inputs=dict(unet_name='model'))})
        self.spec['fields'].append(dict(key='unet', type='select', node='6', input='unet_name'))
        info = dict(DualCLIPLoader=dict(input=dict(required={'clip_name2':[['b','new']]})))
        with patch.object(edits.ComfyClient, 'object_info_for', return_value=info):
            fields = edits.components(dict(workflow='demo'))['items']
            self.assertEqual([f['input'] for f in fields], ['clip_name1','clip_name2','unet_name'])
            self.assertEqual(fields[-1]['key'], 'unet')
            key = fields[1]['key']
            result = run_api.prepare_submission('demo', {key:'new'}, dry_run=True)
            self.assertEqual(result['graph']['4']['inputs'], {'clip_name1':'a','clip_name2':'new'})
            self.assertEqual(self.graph['4']['inputs']['clip_name2'], 'b')
            for params in ({key:'unknown'}, {key+'1':'new'}):
                with self.assertRaises(CliError):
                    run_api.prepare_submission('demo', params, dry_run=True)
            with self.assertRaises(CliError):
                run_api.prepare_submission('demo', {key:'new'}, dry_run=True, remote='192.0.2.5')

    def test_draft_versions_fingerprint_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            def call(**kw):
                return edits.draft(Path(tmp), dict(workflow='demo', **kw))
            first = call()
            trigger = dict(enabled=True, words=['ink','river'], disabled=['ink'])
            group = dict(stack=[dict(self.items[0], trigger=trigger), self.items[1]], dirty=True)
            data = dict(positive='rain', negative='', fields=[['seed','18446744073709551615']],
                        loraActiveKey='weights', loraDrafts={'weights':group}, autoTriggers=True, components={})
            save = dict(action='save', rev=0, fingerprint=first['fingerprint'], data=data)
            for bad in (dict(data, secret='x'), dict(data, fields=[['secret','x']]),
                        dict(data, positive='测'*190000), dict(data, components={'fake':'x'})):
                with self.assertRaises(CliError):
                    call(**dict(save, data=bad))
            self.assertEqual(call(**save)['rev'], 1)
            self.assertEqual(call()['data'], data)
            with self.assertRaises(CliError):
                call(**save)
            self.graph['3']['inputs']['new'] = 'changed'
            newer = call()
            self.assertTrue(newer['stale'])
            with self.assertRaises(CliError):
                call(**dict(save, rev=1))
            call(action='clear', rev=1, fingerprint=newer['fingerprint'])
            self.assertIsNone(call()['data'])
            self.assertEqual(call()['rev'], 2)


if __name__ == '__main__':
    unittest.main()
