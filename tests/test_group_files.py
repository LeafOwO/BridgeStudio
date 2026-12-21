"""群文件一致性回归，使用本地临时目录，无真实账号与网络。"""
from __future__ import annotations

import hashlib
import io
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'py'), str(ROOT / 'plugins/qqcollect')]
from qqcollect_core import groupfiles as gf
from qqcollect_core.store import Store


def reply(data, status=200, **headers):
    stream = io.BytesIO(data)
    stream.status = status
    stream.headers = headers
    return stream


class GroupFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name)
        self.db = Mock()
        self.db.publications.return_value = []
        self.requests = []
        self.record = dict(id=1, group_code='1', group_name='sample', name='file.bin', size=4)
        self.target = self.dest / 'sample' / 'file.bin'
        self.target.parent.mkdir()
        self.url = patch.object(gf, '_resolve_url', return_value='https://example.invalid/data')
        self.url.start()
        self.addCleanup(self.url.stop)

    def download(self, *responses, **kw):
        def receive(request, timeout):
            self.requests.append(request)
            return next(streams)
        streams = iter(responses)
        with patch.object(gf.qce, 'open_direct', side_effect=receive):
            return Path(gf.download_file({}, self.db, self.record, self.dest, **kw))

    def test_partial_scan_does_not_expire_old_rows(self):
        for data in ({}, {'files': 'bad'}, {'files': [None]}, {'files': [{}]},
                     {'files': [], 'folders': [], 'is_end': False},
                     {'files': [], 'folders': [], 'total_count': 2},
                     {'files': [{'name': 'bad', 'size': 'NaN'}], 'folders': []},
                     {'folders': [{'id': 'sub'}], 'files': []}, {'files': [], 'folders': [{}]}):
            with self.subTest(data=data), patch.object(gf, '_list_folder', return_value=data):
                self.db.reset_mock()
                result = gf.scan_group({}, self.db, '1', 'sample', depth=1)
                self.assertFalse(self.db.finish_group_scan.call_args.kwargs['complete'])
                self.assertTrue(result['partial'])

    def test_complete_scan_can_expire_rows(self):
        with patch.object(gf, '_list_folder', return_value={'files': [], 'folders': []}):
            result = gf.scan_group({}, self.db, '1', 'sample')
        self.assertTrue(self.db.finish_group_scan.call_args.kwargs['complete'])
        self.assertFalse(result['partial'])

    def test_same_name_same_size_is_not_identity(self):
        self.target.write_bytes(b'old!')
        path = self.download(reply(b'new!'))
        self.assertEqual(path.name, 'file (2).bin')
        self.assertEqual(self.target.read_bytes(), b'old!')
        self.assertEqual(path.read_bytes(), b'new!')

    def test_fresh_download_never_reuses_an_unowned_part(self):
        other = self.target.with_name('file.bin.part')
        other.write_bytes(b'xx')
        self.assertEqual(self.download(reply(b'good')).read_bytes(), b'good')
        self.assertEqual(other.read_bytes(), b'xx')

    def test_invalid_range_does_not_complete_file(self):
        with self.assertRaises(gf.GroupFileError):
            self.download(reply(b'ab', ETag='"one"'), reply(b'ab', 206, **{'Content-Range': 'bytes 0-1/4'}),
                          reply(b'ab', 206, **{'Content-Range': 'bytes 0-1/4'}))
        self.assertEqual(self.requests[-1].get_header('Range'), 'bytes=2-')
        self.db.set_group_file_downloaded.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_resumes_on_matching_range(self):
        end = reply(b'cd', 206, ETag='"stable"', **{'Content-Range': 'bytes 2-3/4'})
        self.assertEqual(self.download(reply(b'ab', ETag='"stable"'), end).read_bytes(), b'abcd')

    def test_unknown_size_rejects_truncated_response(self):
        self.record['size'] = 0
        with self.assertRaises(gf.GroupFileError):
            self.download(*(reply(b'ab', **{'Content-Length': '4'}) for _ in range(3)))
        self.assertFalse(self.target.exists())

    def test_cancel_before_publish(self):
        stop = threading.Event()
        response = reply(b'good')
        def read(_):
            stop.set()
            return b''
        response.read = read
        self.record['size'] = 0
        with self.assertRaises(gf.DownloadCancelled):
            self.download(response, cancel=stop)
        self.assertFalse(self.target.exists())

    def test_index_replacement_and_late_write(self):
        db = Store(self.dest)
        raw = dict(name='example', size='4.0', uploader=1, file_id='a', upload_time=123)
        item = gf._file_record('1', 'sample', '', '', raw)
        self.assertEqual(item['size'], 4)
        db.upsert_group_file(item)
        original = db.group_file(1)
        self.assertTrue(db.set_group_file_downloaded(original, 'stub', 1))
        db.upsert_group_file(dict(item, file_id='b'))
        self.assertEqual(db.group_file(1)['downloaded_path'], 'stub')
        db.upsert_group_file(dict(item, uploader_qq='2', upload_time=456000))
        self.assertFalse(db.update_group_file_ref(original, 'old', 0))
        self.assertFalse(db.set_group_file_downloaded(original, 'old', 3))
        self.assertEqual(db.group_file(1)['downloaded_path'], '')
        self.assertEqual(db.group_file(1)['downloaded_at'], 0)

    def test_refresh_must_match_uploader_time_and_unique_entry(self):
        raw = dict(name='file.bin', size=4, uploader=1, file_id='a', upload_time=123)
        self.record.update(uploader_qq='1', upload_time=123000)
        for entries in ([dict(raw, uploader=2)], [dict(raw, upload_time=456)], [raw, raw]):
            with patch.object(gf, '_list_folder', return_value={'files': entries, 'folders': []}):
                self.assertFalse(gf._refresh_ref({}, self.db, self.record))
        self.db.update_group_file_ref.assert_not_called()

    def test_changed_reference_starts_a_new_part(self):
        def rotate(cfg, store, record):
            record['file_id'] = 'b' if record.get('file_id') else 'a'
            return 'https://example.invalid/file'
        with patch.object(gf, '_resolve_url', side_effect=rotate):
            with self.assertRaises(gf.GroupFileError):
                self.download(reply(b'AA', ETag='"one"'), reply(b'BB', 206, **{'Content-Range': 'bytes 2-3/4'}))
        self.assertFalse(self.requests[-1].has_header('Range'))
        self.assertFalse(self.target.exists())

    def test_upstream_messages_do_not_enter_errors(self):
        secret = "fixture-private"
        message, _ = gf.qce._http_error_message(500, b'{"message":"fixture-private","result":123}')
        self.assertNotIn(secret, message)
        self.assertIn("result=123", message)
        with patch.object(gf.qce, 'direct_json', return_value={'status': 'failed', 'retcode': secret,
                                                             'message': secret}):
            with self.assertRaises(gf.qce.CollectError) as exc:
                gf.qce.onebot_call({'onebot_url': 'https://example.invalid'}, 'get_group_root_files', {})
            self.assertNotIn(secret, str(exc.exception))
        with patch.object(gf.qce, 'onebot_call', side_effect=gf.qce.CollectError(secret)):
            with self.assertRaises(gf.GroupFileError) as exc:
                gf._list_folder({}, '1', '')
            self.assertNotIn(secret, str(exc.exception))

    def test_url_can_be_wrapped_in_data(self):
        url = 'https://example.invalid/data'
        for data in (url, {'url': url}, {'file_url': url}):
            with patch.object(gf.qce, 'onebot_call', return_value={'data': data}):
                self.assertEqual(gf._file_url({}, self.record), url)

    def test_range_ignored_starts_from_zero(self):
        self.assertEqual(self.download(reply(b'ab', ETag='"one"'), reply(b'good')).read_bytes(), b'good')
        self.assertEqual(self.requests[-1].get_header('Range'), 'bytes=2-')

    def test_part_size_limit_rejects_download(self):
        with self.assertRaises(gf.GroupFileError):
            self.download(reply(b'data'), max_bytes=3)
        self.db.set_group_file_downloaded.assert_not_called()

    def test_windows_reserved_names_and_numeric_bounds(self):
        self.assertEqual(gf.safe_segment('AUX.data.txt'), '_AUX.data.txt')
        self.assertEqual(gf.safe_segment('demo . '), 'demo')
        self.assertEqual(gf._as_int('1e999'), 0)
        self.assertEqual(gf._as_int('9007199254740993'), 9007199254740993)


class TransferConsistency(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.files = self.root / "group_files"
        self.db = Store(self.root)
        self.item = gf._file_record("1", "group", "", "", dict(
            name="data.bin", size=4, file_id="a", uploader=1, upload_time=123))

    def populate(self, **fields):
        self.db.upsert_group_file(dict(self.item, **fields))
        return self.db.group_file(1)

    def download(self, record, *replies):
        with patch.object(gf, "_resolve_url", return_value="https://example.invalid/f"), \
                patch.object(gf.qce, "open_direct", side_effect=replies) as opener:
            result = gf.download_file({}, self.db, record, self.files)
        return Path(result), opener

    def test_old_scan_may_not_expire_newer_batch(self):
        old = self.db.begin_group_scan("1")
        latest = self.db.begin_group_scan("1")
        self.assertEqual(self.db.finish_group_scan("1", latest, [self.item], complete=True), 1)
        self.assertIsNone(self.db.finish_group_scan("1", old, [], complete=True))
        self.assertEqual(self.db.group_file(1)["gone"], 0)

    def test_cancel_rolls_back_batch(self):
        self.populate()
        stop = threading.Event()
        stop.set()
        batch = self.db.begin_group_scan("1")
        self.assertIsNone(self.db.finish_group_scan("1", batch, [dict(self.item, name="b")],
                                                  complete=True, cancel=stop))
        self.assertFalse(self.db.group_file(1)["gone"])
        self.assertIsNone(self.db.group_file(2))

    def test_partial_scan_preserves_unseen_and_complete_expires(self):
        self.populate()
        with patch.object(gf, "_list_folder", return_value=dict(files=[], folders=[], has_more=True)):
            self.assertTrue(gf.scan_group({}, self.db, "1", "group")["partial"])
        self.assertFalse(self.db.group_file(1)["gone"])
        with patch.object(gf, "_list_folder", return_value=dict(files=[], folders=[])):
            self.assertFalse(gf.scan_group({}, self.db, "1", "group")["partial"])
        self.assertTrue(self.db.group_file(1)["gone"])

    def test_explicit_pages(self):
        rows = [dict(files=[dict(name="a", size=1)], folders=[], next_index=1, has_more=True, total_count=2),
                dict(files=[dict(name="b", size=1)], folders=[], is_end=True, total_count=2)]
        with patch.object(gf, "_api", side_effect=rows) as api:
            info = gf.scan_group({}, self.db, "1", "group")
        self.assertEqual(api.call_args.args[2]["start_index"], 1)
        self.assertEqual((info["files"], info["new"], info["pages"], info["partial"]), (2, 2, 2, False))

    def test_empty_continuation_does_not_expire(self):
        self.populate()
        rows = [dict(files=[dict(name="other", size=3)], folders=[], next_index=1, has_more=True),
                dict(files=[], folders=[])]
        with patch.object(gf, "_list_folder", side_effect=rows):
            self.assertTrue(gf.scan_group({}, self.db, "1", "group")["partial"])
        self.assertFalse(self.db.group_file(1)["gone"])

    def test_missing_size_keeps_previous_identity(self):
        self.populate()
        page = dict(files=[dict(name="data.bin", file_id="a")], folders=[])
        with patch.object(gf, "_list_folder", return_value=page):
            self.assertTrue(gf.scan_group({}, self.db, "1", "group")["partial"])
        self.assertFalse(self.db.group_file(1)["gone"])
        self.assertIsNone(self.db.group_file(2))

    def test_repeated_pages_never_expire(self):
        self.populate()
        page = dict(files=[dict(name="other", size=1)], folders=[], has_more=True, next_index=1)
        with patch.object(gf, "_list_folder", return_value=page) as api:
            result = gf.scan_group({}, self.db, "1", "group")
        self.assertEqual(api.call_count, 2)
        self.assertTrue(result["partial"])
        self.assertFalse(self.db.group_file(1)["gone"])

    def test_migrate_existing_table(self):
        db = sqlite3.connect(self.db.db_path)
        try:
            Store._schema(db)
            db.execute("ALTER TABLE group_files DROP COLUMN sha256")
            db.execute("DROP TABLE file_publications")
            db.execute("INSERT INTO group_files(group_code,name,downloaded_path) VALUES('1','legacy','saved')")
            db.commit()
        finally:
            db.close()
        row = self.db.group_file(1)
        self.assertEqual((row["downloaded_path"], row["sha256"]), ("saved", ""))
        self.assertEqual(self.db.publications(), [])

    def test_declared_hash_and_mismatch(self):
        record = self.populate(sha256=hashlib.sha256(b"good").hexdigest())
        with self.assertRaises(gf.GroupFileError):
            self.download(record, reply(b"nope"))
        self.assertFalse(self.db.group_file(1)["downloaded_at"])
        path, _ = self.download(record, reply(b"good"))
        self.assertEqual(path.read_bytes(), b"good")
        self.assertEqual(self.db.publications(), [])
        self.populate(sha256=hashlib.sha256(b"else").hexdigest())
        self.assertEqual(self.db.group_file(1)["downloaded_path"], "")

    def test_if_range_uses_strong_etag(self):
        end = reply(b"cd", 206, ETag='"one"', **{"Content-Range": "bytes 2-3/4"})
        path, opener = self.download(self.populate(), reply(b"ab", ETag='"one"'), end)
        req = opener.call_args.args[0]
        self.assertEqual(req.get_header("If-range"), '"one"')
        self.assertEqual(req.get_header("Range"), "bytes=2-")
        self.assertEqual(path.read_bytes(), b"abcd")

    def test_weak_etag_forces_restart(self):
        path, opener = self.download(self.populate(), reply(b"ab", ETag='W/"one"'), reply(b"good"))
        self.assertFalse(opener.call_args.args[0].has_header("Range"))
        self.assertEqual(path.read_bytes(), b"good")

    def test_changed_etag_never_publishes(self):
        end = reply(b"cd", 206, ETag='"two"', **{"Content-Range": "bytes 2-3/4"})
        with self.assertRaises(gf.GroupFileError):
            self.download(self.populate(), reply(b"ab", ETag='"one"'), end)
        self.assertFalse(self.db.group_file(1)["downloaded_at"])

    def test_modified_part_restarts(self):
        record = self.populate()
        _, part = gf._paths(self.files, record)
        part.write_bytes(b"xx")
        gf.transfers.checkpoint(part, "https://example.invalid/f", '"one"', hashlib.sha256(b"ab").hexdigest(), 2)
        path, opener = self.download(record, reply(b"good"))
        self.assertFalse(opener.call_args.args[0].has_header("Range"))
        self.assertEqual(path.read_bytes(), b"good")

    def interrupt(self):
        with patch.object(self.db, "set_group_file_downloaded", side_effect=OSError("busy")):
            with self.assertRaises(OSError):
                self.download(self.populate(), reply(b"good"))
        self.assertEqual(len(self.db.publications()), 1)
        self.db = Store(self.root)
        return self.files / "group" / "data.bin"

    def test_retry_after_publish_is_idempotent(self):
        path = self.interrupt()
        actual, opener = self.download(self.db.group_file(1))
        opener.assert_not_called()
        self.assertEqual(path, actual)
        self.assertEqual(self.db.group_file(1)["downloaded_path"], str(path))
        self.assertEqual(self.db.publications(), [])

    def test_restart_recovers_without_network(self):
        path = self.interrupt()
        self.assertEqual(gf.transfers.recover(self.db, self.files), {1: path})
        self.assertEqual(gf.transfers.recover(self.db, self.files), {})

    def test_conflicting_content_preserved(self):
        path = self.interrupt()
        path.write_bytes(b"edit")
        self.assertFalse(gf.transfers.recover(self.db, self.files))
        self.assertEqual(path.read_bytes(), b"edit")
        self.assertEqual(self.db.group_file(1)["downloaded_path"], "")

    def test_replaced_index_never_recovered(self):
        path = self.interrupt()
        self.populate(file_id="b")
        self.assertFalse(gf.transfers.recover(self.db, self.files))
        self.assertEqual(path.read_bytes(), b"good")
        self.assertEqual(self.db.group_file(1)["downloaded_path"], "")


if __name__ == '__main__':
    unittest.main()
