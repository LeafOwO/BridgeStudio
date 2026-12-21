"""Check publication gates using synthetic data only."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import source_release


class PublicationTests(unittest.TestCase):
    def test_private_data_blocked_and_not_printed(self):
        for fixture in ('https://' + 'fixture:sample@example.invalid', 'Z' + ':/demo/file',
                        '/us' + 'ers/sample/file', '\\Us' + 'ers\\sample\\file',
                        'npm_' + 'a' * 36, 'glpat-' + 'b' * 24, 'AIza' + 'c' * 35):
            with self.subTest(length=len(fixture)), self.assertRaises(SystemExit) as caught:
                source_release.audit({'demo.txt': fixture.encode()})
            self.assertIn('demo.txt:1 [', str(caught.exception))
            self.assertNotIn(fixture, str(caught.exception))

    def test_public_examples_allowed(self):
        source_release.audit({'demo.txt': b'http://127.0.0.1:1234/ https://example.invalid/'})


if __name__ == '__main__':
    unittest.main()
