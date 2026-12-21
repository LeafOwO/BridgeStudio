"""Update-check service: version comparison, single-flight state and Web routes."""
from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'py'), str(ROOT / 'web')]

from agentbridge.services import update  # noqa: E402


def reset_update():
    with update._lock:
        thread = update._thread
    if thread is not None and thread.is_alive():
        thread.join(3)
    with update._lock:
        update._thread = None
        update._state.update({
            "status": "idle",
            "latest_version": None,
            "release_url": update.LATEST_RELEASE_URL,
            "checked_at": None,
        })


class UpdateServiceTests(unittest.TestCase):
    def setUp(self):
        reset_update()
        self.addCleanup(reset_update)

    def test_version_compare(self):
        self.assertEqual(update.parse_version("v0.19.0"), ((0, 19, 0), ""))
        self.assertIsNone(update.parse_version("not-a-version"))
        self.assertTrue(update.is_newer("0.19.0", "0.18.0"))
        self.assertTrue(update.is_newer("0.18.1", "0.18.0"))
        self.assertFalse(update.is_newer("0.18.0", "0.18.0"))
        self.assertFalse(update.is_newer("0.17.9", "0.18.0"))
        self.assertTrue(update.is_newer("0.19.0", "0.19.0-rc.1"))
        self.assertFalse(update.is_newer("0.18.0-rc.1", "0.18.0"))
        self.assertFalse(update.is_newer("bad", "0.18.0"))

    def test_prerelease_order_and_input_bounds(self):
        for lower, higher in (("rc.2", "rc.10"), ("beta.20", "beta.a"), ("rc", "rc.1")):
            self.assertTrue(update.is_newer("1-" + higher, "1.0-" + lower))
            self.assertFalse(update.is_newer("1-" + lower, "1.0-" + higher))
        for value in ("1.0-rc..2", "1-a.", "9" * 5000, 12, None):
            self.assertIsNone(update.parse_version(value))

    def test_reject_non_string_release_tag(self):
        with patch.object(update.urllib.request, "urlopen") as fetch:
            response = fetch.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"tag_name":99}'
            with self.assertRaisesRegex(ValueError, 'invalid tag'):
                update._fetch_latest_release()

    def test_success_and_unreachable_states(self):
        release_url = update.PROJECT_URL + "/releases/tag/v99.0.0"
        with patch.object(update, "_fetch_latest_release", return_value=("99.0.0", release_url)):
            data = update.check_now(timeout=2.0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["current_version"], update.__version__)
        self.assertEqual(data["latest_version"], "99.0.0")
        self.assertTrue(data["reachable"])
        self.assertTrue(data["has_update"])
        self.assertEqual(data["project_url"], update.PROJECT_URL)
        self.assertEqual(data["release_url"], release_url)
        self.assertIsNotNone(data["checked_at"])
        self.assertEqual(data["message"], "")

        with patch.object(update, "_fetch_latest_release", side_effect=OSError("offline")):
            data = update.check_now(timeout=2.0)
        self.assertEqual(data["status"], "unreachable")
        self.assertFalse(data["reachable"])
        self.assertIsNone(data["latest_version"])
        self.assertFalse(data["has_update"])
        self.assertIn("无法链接至", data["message"])

    def test_same_version_is_not_an_update(self):
        with patch.object(update, "_fetch_latest_release",
                          return_value=(update.__version__, update.LATEST_RELEASE_URL)):
            data = update.check_now(timeout=2.0)
        self.assertEqual(data["status"], "ok")
        self.assertFalse(data["has_update"])

    def test_concurrent_checks_single_flight(self):
        calls = []
        calls_lock = threading.Lock()
        release = threading.Event()
        started = threading.Event()

        def fake_fetch():
            with calls_lock:
                calls.append(threading.current_thread().name)
            started.set()
            release.wait(2)
            return ("99.0.0", update.LATEST_RELEASE_URL)

        with patch.object(update, "_fetch_latest_release", side_effect=fake_fetch):
            first = update.start_check()
            self.assertEqual(first["status"], "checking")
            self.assertTrue(started.wait(1))

            barrier = threading.Barrier(6)

            def worker():
                barrier.wait(1)
                return update.check_now(timeout=2.0)

            with ThreadPoolExecutor(max_workers=6) as pool:
                futures = [pool.submit(worker) for _ in range(6)]
                time.sleep(0.1)
                release.set()
                results = [future.result(timeout=3) for future in futures]
        self.assertEqual(len(calls), 1)
        for result in results:
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["latest_version"], "99.0.0")


class UpdateWebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import server
        cls.server = server

    def setUp(self):
        reset_update()
        self.addCleanup(reset_update)

    def test_routes_registered_and_status_shape(self):
        self.assertIn(("GET", "/api/update/status"), self.server.API)
        self.assertIn(("POST", "/api/update/check"), self.server.API)
        self.assertIn("/api/update/status", self.server.ADMIN_ONLY_GET)
        status, headers, body = self.server.api_update_status({})
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        data = payload["data"]
        self.assertEqual(data["current_version"], update.__version__)
        self.assertEqual(data["project_url"], update.PROJECT_URL)
        self.assertIn("status", data)

    def test_startup_triggers_check_once(self):
        class FakeServer:
            server_address = ('127.0.0.1', 1)

            def serve_forever(self):
                raise KeyboardInterrupt

        with patch.object(self.server.config, 'load',
                          return_value={'_root': str(ROOT), 'local_auto_login': True}), \
             patch.object(self.server.plugins, 'discover', return_value=[]), \
             patch.object(self.server.plugins, 'all_routes', return_value=[]), \
             patch.object(self.server, 'ensure_auth', return_value={'fixture': 'admin'}), \
             patch.object(self.server, 'BoundedThreadingHTTPServer', return_value=FakeServer()), \
             patch.object(self.server, 'lan_ip', return_value='127.0.0.1'), \
             patch.object(self.server.update, 'start_check') as start:
            self.assertEqual(self.server.main(), 0)
            start.assert_called_once_with()

    def test_api_check_uses_single_coalesced_service(self):
        with patch.object(self.server.update, 'check_now', return_value={'status': 'ok'}) as check:
            status, headers, body = self.server.api_update_check({}, {})
            check.assert_called_once_with()
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)['data'], {'status': 'ok'})


if __name__ == '__main__':
    unittest.main()
