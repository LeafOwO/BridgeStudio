"""Offline transport contract; no Studio runtime or credentials required."""
import json
from contextlib import contextmanager
from pathlib import Path
import ssl
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from civitai_hub import client


class Fake:
    def __init__(self, *responses):
        self.calls = []
        self.responses = iter(responses)

    @contextmanager
    def __call__(self, host, path, headers, deadline):
        self.calls.append((host, path, headers))
        value = next(self.responses)
        if isinstance(value, Exception):
            raise value
        if isinstance(value, tuple):
            yield value
        else:
            yield (value if type(value) is int else 200,
                   {'Content-Type': 'application/json'}, [json.dumps(value).encode()])


class ClientTests(unittest.TestCase):
    def setUp(self):
        guard = patch.object(client.http.client, 'HTTPSConnection', side_effect=AssertionError('not offline'))
        guard.start()
        self.addCleanup(guard.stop)

    def test_images_fields(self):
        fake = Fake({'items': [{'id': 6, 'modelId': 7, 'modelVersionId': 8, 'url': 'https://invalid/',
                                'meta': {'prompt': 'flower <lora:ink:0:-0.5>', 'negativePrompt': 'blur',
                                         'seed': 18446744073709551615, 'private': 'unwanted',
                                         'resources': [{'type': 'lora', 'name': 'ink', 'weight': 1}]}}, {'id': 9}],
                     'metadata': {'nextCursor': 'ab12', 'nextPage': 'https://invalid/'}})
        result = client.images({'username': 'artist', 'model_id': 7, 'version_id': 8, 'sort': 'Newest',
                                'has_prompt': True, 'keyword': 'FLOWER', 'page': 1}, transport=fake)
        self.assertIn('modelVersionId=8', fake.calls[0][1])
        self.assertNotIn('FLOWER', fake.calls[0][1])
        self.assertEqual(result['next_cursor'], 'ab12')
        item, = result['items']
        self.assertEqual(item['source']['image_id'], 6)
        self.assertEqual(item['source']['version_id'], 8)
        self.assertEqual(item['fields']['sampler'], {'seed_text': '18446744073709551615'})
        self.assertEqual(item['fields']['groups'][0]['loras'], [dict(name='ink', model_weight=0, clip_weight=-0.5, active=True)])
        self.assertNotRegex(str(result), 'https:|private|unwanted')

    def test_models_and_me(self):
        fake = Fake({'items': [{'id': 1, 'modelVersions': [{'id': 2, 'files': ['secret']}, {'id': 3}]}]},
                    {'id': 8, 'username': 'artist', 'email': 'secret'})
        result = client.models({'query': 'ink', 'types': ['LORA']}, transport=fake)
        self.assertEqual([v['version_id'] for v in result['items'][0]['versions']], [2, 3])
        self.assertNotIn('secret', str(result))
        self.assertEqual(client.me(key='dummy', transport=fake), {'site': 'civitai.com', 'id': 8, 'username': 'artist'})
        self.assertEqual(fake.calls[1][1], '/api/v1/me')
        with self.assertRaises(client.ClientError):
            client.me(key='dummy', transport=Fake(503))

    def test_anonymous_fallback(self):
        for failure in (503, TimeoutError(), ConnectionResetError()):
            with self.subTest(failure=failure):
                fake = Fake(failure, {'items': [{'id': 1}]})
                result = client.images(key='dummy', allow_mirror=True, transport=fake)
                first, second = fake.calls
                self.assertEqual((first[0], second[0]), ('civitai.com', 'civitai.red'))
                self.assertEqual(first[1], second[1])
                self.assertEqual(first[2]['Authorization'], 'Bearer dummy')
                self.assertNotIn('Authorization', second[2])
                self.assertEqual(result['items'][0]['source']['site'], 'civitai.red')

    def test_no_retry(self):
        for response, code in [(401, 'unauthorized'), (403, 'forbidden'), (429, 'rate_limited'),
                               (302, 'redirect'), (ssl.SSLCertVerificationError(), 'tls'), ({}, 'format'),
                               ((200, {'Content-Type': 'application/json'}, [b'{']), 'format')]:
            with self.subTest(code=code):
                fake = Fake(response)
                with self.assertRaises(client.ClientError) as caught:
                    client.images(allow_mirror=True, transport=fake)
                self.assertEqual((caught.exception.code, len(fake.calls)), (code, 1))

    def test_opt_in_and_bound(self):
        for allow in (False, True):
            fake = Fake(503, 503)
            with self.assertRaises(client.ClientError):
                client.images(allow_mirror=allow, transport=fake)
            self.assertEqual(len(fake.calls), 2 if allow else 1)
        with self.assertRaises(client.ClientError):
            client.images({'url': 'https://invalid/'}, transport=Fake())

    @patch.object(client, '_MAX_BYTES', 5)
    def test_size_limits(self):
        for headers in ({'Content-Length': '6'}, {}):
            fake = Fake((200, {'Content-Type': 'application/json', **headers}, [b'123', b'456']))
            with self.assertRaises(client.ClientError) as caught:
                client.images(allow_mirror=True, transport=fake)
            self.assertEqual((caught.exception.code, len(fake.calls)), ('too_large', 1))


if __name__ == '__main__':
    unittest.main()
