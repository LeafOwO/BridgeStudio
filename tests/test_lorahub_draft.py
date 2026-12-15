"""Synthetic dry runs only. No plugin discovery or upstream."""
import os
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
from agentbridge.services import run_api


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


if __name__ == '__main__':
    unittest.main()
