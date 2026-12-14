"""Offline, in-memory checks for the ticket callback and anonymous preview pipeline."""
import io
import json
from contextlib import contextmanager
from pathlib import Path
import ssl
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from PIL import Image, PngImagePlugin

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from civitai_hub import client, media


URL = 'https://image.civitai.com/cdn/asset-id/width=450,quality=90/sample.png'


def png():
    buf = io.BytesIO()
    info = PngImagePlugin.PngInfo()
    info.add_text('parameters', 'private-prompt')
    exif = Image.Exif()
    exif[270] = 'private-exif'
    Image.new('RGB', (400, 200), 'teal').save(buf, 'PNG', pnginfo=info, exif=exif,
                                               icc_profile=b'private-profile')
    return buf.getvalue()


class MediaTests(unittest.TestCase):
    def setUp(self):
        guard = patch.object(client.http.client, 'HTTPSConnection', side_effect=AssertionError('unexpected network'))
        guard.start()
        self.addCleanup(guard.stop)
        self.calls = []

    @contextmanager
    def fake(self, host, path, headers, deadline):
        self.calls.append((host, path, headers, deadline))
        if isinstance(self.response, Exception):
            raise self.response
        yield self.response

    def test_filtered_callback_and_projection(self):
        @contextmanager
        def search(host, path, headers, deadline):
            self.assertEqual(parse_qs(urlsplit(path).query)['nsfw'], ['false'])
            if host == 'civitai.com':
                yield 503, {}, []
                return
            rows = [dict(id='12', nsfw=False, nsfwLevel='None', url=URL),
                    dict(id=12, url=URL), dict(id=13, nsfw=True, url=URL),
                    dict(id=14, nsfwLevel='Mature', url=URL), dict(id=15, type='video', url=URL),
                    dict(id=16, nsfwLevel=4, url=URL), dict(id=17, url=URL + '?token=private'),
                    dict(id=18, url=URL, meta={'prompt': 'excluded'}), dict(id=19, nsfw='false', url=URL)]
            for row in rows:
                row.setdefault('meta', {'prompt': 'flower'})
            yield 200, {'Content-Type': 'application/json'}, [json.dumps({'items': rows}).encode()]

        callback = Mock(return_value=URL)
        result = client.images({'keyword': 'flower'}, allow_mirror=True, transport=search, on_media=callback)
        callback.assert_called_once_with('civitai.red', 12, URL)
        self.assertEqual([item['id'] for item in result['items']], [12, 17])
        self.assertNotIn('image.civitai.com', json.dumps(result))
        with self.assertRaises(client.ClientError):
            client.images({'nsfw': True}, transport=search)

    def test_rejects_untrusted_urls_before_transport(self):
        with patch.object(client, '_https') as transport:
            for url in (None, URL.replace('https:', 'http:'), URL.replace('.com/', '.com.test/'),
                        URL.replace('.com/', '.com:443/'), URL.replace('image.', 'user@image.'),
                        URL.replace('/cdn/', '/%2e%2e/'), URL.replace('/cdn/', '/../'),
                        URL.replace('/cdn/', '/x\\y/'), URL + '?x', URL + '#part', URL + '\n',
                        URL + '.svg', URL.replace('image.civitai.com', 'civitai.red')):
                with self.subTest(url=url), self.assertRaises(client.ClientError) as cm:
                    media.preview(url)
                self.assertEqual(cm.exception.code, 'bad_param')
            transport.assert_not_called()

    def test_clean_webp(self):
        raw = png()
        self.response = 200, {'Content-Type': 'image/png', 'Content-Length': str(len(raw))}, [raw[:10], raw[10:]]
        with patch.object(client, '_https', self.fake):
            out = media.preview(URL)
        (host, path, headers, deadline), = self.calls
        self.assertEqual((host, path), ('image.civitai.com', urlsplit(URL).path))
        self.assertEqual(set(headers), {'Accept', 'Accept-Encoding'})
        self.assertGreater(deadline, 0)
        self.assertIsInstance(out, bytes)
        self.assertNotIn(b'private-', out)
        with Image.open(io.BytesIO(out)) as image:
            image.load()
            self.assertEqual((image.format, image.size, image.n_frames), ('WEBP', (160, 80), 1))
            self.assertFalse({'exif', 'icc_profile', 'xmp', 'parameters', 'comment'} & set(image.info))

    def assert_failure(self, response, code):
        self.response = response
        count = len(self.calls)
        with patch.object(client, '_https', self.fake), self.assertRaises(client.ClientError) as cm:
            media.preview(URL)
        self.assertEqual((cm.exception.code, len(self.calls) - count), (code, 1))
        self.assertNotIn(URL, str(cm.exception))

    def test_rejects_redirect_and_bad_responses(self):
        self.assert_failure((302, {'Location': URL}, []), 'redirect')
        self.assert_failure((503, {}, []), 'server')
        self.assert_failure(ssl.SSLCertVerificationError(), 'tls')
        self.assert_failure(TimeoutError(), 'network')
        self.assert_failure((200, {'Content-Type': 'image/png', 'Content-Encoding': 'gzip'}, [png()]), 'format')
        self.assert_failure((200, {'Content-Type': 'image/jpeg'}, [png()]), 'format')
        self.assert_failure((200, {'Content-Type': 'image/png'}, [b'broken']), 'format')

    def test_fixed_public_object_only_once(self):
        origin = 'https://blobs-b2.civitai.com'
        path = '/file/blobs-managed-public/' + 'a' * 26
        for loc in (origin + path + '?q=1', origin + path + '/extra', origin + path[:-1],
                    origin + path.replace('public', 'other'), 'https://other.invalid' + path):
            self.assert_failure((301, {'Location': loc}, []), 'redirect')
        calls = []

        @contextmanager
        def fetch(host, url, headers, deadline):
            calls.append((host, url, deadline))
            self.assertNotIn('Authorization', headers)
            if host == 'image.civitai.com' or again:
                yield 301, {'Location': origin + path}, []
            else:
                yield 200, {'Content-Type': 'image/png'}, [png()]

        with patch.object(client, '_https', fetch):
            again = False
            self.assertEqual(media.preview(URL)[8:12], b'WEBP')
            self.assertEqual(calls[1], ('blobs-b2.civitai.com', path, calls[0][2]))
            again = True
            with self.assertRaises(client.ClientError) as error:
                media.preview(URL)
            self.assertEqual(error.exception.code, 'redirect')
            self.assertEqual(len(calls), 4)

    def test_stream_and_pixel_limits(self):
        headers = {'Content-Type': 'image/png'}
        with patch.object(media, '_MAX_BYTES', 4):
            self.assert_failure((200, {**headers, 'Content-Length': '5'}, []), 'too_large')
            self.assert_failure((200, headers, [b'123', b'45']), 'too_large')
        with patch.object(media, '_MAX_PIXELS', 79999):
            self.assert_failure((200, headers, [png()]), 'too_large')
        with patch.object(client.time, 'monotonic', side_effect=[100, 113]):
            self.assert_failure((200, headers, [b'123']), 'network')

    def test_rejects_animation(self):
        buf = io.BytesIO()
        Image.new('RGB', (12, 12), 'red').save(buf, 'PNG', save_all=True,
                                                append_images=[Image.new('RGB', (12, 12), 'blue')])
        self.assert_failure((200, {'Content-Type': 'image/png'}, [buf.getvalue()]), 'format')


if __name__ == '__main__':
    unittest.main()
