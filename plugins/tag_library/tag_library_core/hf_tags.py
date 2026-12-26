"""On-demand, pinned Anima tag snapshot. Only public tag names, category and counts are used."""
from __future__ import annotations

import contextlib
import hashlib
import sqlite3
import tempfile
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from agentbridge import sqlite_util

from . import db, importers
from .errors import TagLibraryError

REVISION = "3819f8341e6675df3b0034bcdab37b0de9f6c56e"
URL = f"https://huggingface.co/datasets/freedumb2000/anima-tagger-artifacts/resolve/{REVISION}/tags.sqlite"
SIZE = 31_338_496
SHA256 = "4ec8f9a7e70956b00d892a8105bf421a519d9b86e8fb17ce333010b69dedebd4"
TOTAL = 273_009
CHUNK = 128 * 1024
META = "anima_hf_revision"


def _checked_url(url):
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (parts.scheme != "https" or parts.username is not None or parts.password is not None
            or parts.port not in (None, 443) or not (host == "huggingface.co" or
            host.endswith(".huggingface.co") or host.endswith(".hf.co"))):
        raise TagLibraryError("bad_file", "词库下载地址异常，已中止")
    return url


def _stream(port):
    import requests
    url = URL
    with requests.Session() as session:
        # Don't send saved credentials to a public dataset or its signed CDN links.
        session.trust_env = False
        if port:
            session.proxies = {"https": f"http://127.0.0.1:{port}"}
        else:
            session.proxies = requests.utils.get_environ_proxies(url)
        for _ in range(6):
            with session.get(_checked_url(url), stream=True, timeout=(12, 25), allow_redirects=False,
                             headers={"Accept-Encoding": "identity"}) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["Location"])
                    continue
                if response.status_code != 200:
                    raise TagLibraryError("bad_file", f"Hugging Face 下载失败（HTTP {response.status_code}）", 502)
                yield from response.iter_content(CHUNK)
                return
    raise TagLibraryError("bad_file", "词库下载跳转次数过多", 502)


def _verified_copy(path, chunks, progress, check):
    digest = hashlib.sha256()
    size = 0
    limit = time.monotonic() + 240
    with path.open("xb") as target:
        for block in chunks:
            check()
            if time.monotonic() > limit:
                raise TagLibraryError("bad_file", "词库下载超时，请重试", 504)
            size += len(block)
            if size > SIZE:
                raise TagLibraryError("bad_file", "文件超过预期大小")
            digest.update(block)
            target.write(block)
            progress("downloading", size, SIZE)
    if size != SIZE or digest.hexdigest() != SHA256:
        raise TagLibraryError("bad_file", "词库文件校验失败，请重新获取指定版本")


def _merge(conn, path, progress, check):
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as src:
        src.execute("PRAGMA trusted_schema=OFF")
        added = processed = 0
        # An unfinished SELECT retains the file on Windows even after Connection.close().
        with contextlib.closing(src.cursor()) as rows, sqlite_util.immediate_tx(conn):
            rows.execute("SELECT name, category, post_count FROM tags ORDER BY id")
            next_id = importers.next_synthetic_id(conn)
            while batch := rows.fetchmany(2500):
                check()
                before = conn.total_changes
                conn.executemany(
                    "INSERT INTO tags(id,name,category,post_count) SELECT ?,?,?,? "
                    "WHERE NOT EXISTS (SELECT 1 FROM tags WHERE name=? COLLATE NOCASE)",
                    ((next_id + i, name, category, count, name)
                     for i, (name, category, count) in enumerate(batch)))
                added += conn.total_changes - before
                processed += len(batch)
                next_id += len(batch)
                progress("writing", processed, TOTAL)
            if processed != TOTAL:
                raise TagLibraryError("bad_file", "词库条数与选定版本不符")
            check()
            if added:
                progress("indexing", 0, 1)
                conn.execute("DELETE FROM tag_library_ranking_cache")
                db.rebuild_fts(conn)
                db.write_metadata(conn, "next_synthetic_tag_id", importers.next_synthetic_id(conn))
                db.touch_indexed(conn)
                db.bump_data_revision(conn)
            db.write_metadata(conn, META, REVISION)
            check()
        return {"target": "hf_tags", "new_tags": added, "processed": processed}


def start(svc, body):
    if set(body) - {"proxy_port", "path"}:
        raise TagLibraryError("bad_param", "不支持自定义下载地址或覆盖模式")
    port = body.get("proxy_port")
    if port is not None and (type(port) is not int or not 1 <= port <= 65535):
        raise TagLibraryError("bad_param", "请填写有效的本机 HTTP 代理端口")
    source = svc._validate_import_path(body["path"]) if "path" in body else None
    svc._prepare()

    def runner(job):
        def progress(*args):
            svc._job_progress(job, *args)

        def check():
            if job["cancel"].is_set():
                raise importers.CancelledError()

        with tempfile.TemporaryDirectory(dir=svc.home(), prefix="anima-") as temp:
            path = Path(temp) / "tags.sqlite"
            progress("downloading", 0, SIZE)
            try:
                if source:
                    with source.open("rb") as data:
                        _verified_copy(path, iter(lambda: data.read(CHUNK), b""), progress, check)
                else:
                    with contextlib.closing(_stream(port)) as chunks:
                        _verified_copy(path, chunks, progress, check)
            except (TagLibraryError, importers.CancelledError):
                raise
            except Exception:
                check()
                raise TagLibraryError("bad_file", "读取失败，请检查文件、网络或本机 HTTP 代理端口", 502) from None
            check()
            with contextlib.closing(db.connect(svc.db_path)) as conn:
                return _merge(conn, path, progress, check)

    return svc.start_job("hf_tags", runner, SIZE)
