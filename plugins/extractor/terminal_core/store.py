"""TerminalStore：零依赖领域存储（薄门面）。

数据根布局：

    manual/                         默认手动库（旧 manual-C*.txt 可平迁）
      library.json                  库身份（UUID 不随卷变）
      manual-C{start}-{end}.txt     手动卷（空行分隔）
      entries.jsonl                 含空行 / 超限条目
      slots.json
    libraries/imported/<uuid>/
      library.json
      entries.jsonl
      slots.json
    libraries/index.json            库目录（可重建）
    favorites.json
    settings.json
    submissions.jsonl               只有元数据，没有正文
    imports/registry.json
    backups/<id>/ROLLBACK.json
    .lock                           跨进程锁

所有写入：随机 tmp + flush + fsync + os.replace；索引按文件指纹失效。
"""

from __future__ import annotations

from .store_core import (
    DEFAULT_PAGE,
    DEFAULT_SETTINGS,
    HISTORY_KEYS,
    HISTORY_MAX_BYTES,
    HISTORY_MAX_LINES,
    KEEP_BACKUPS,
    MAX_PAGE,
    MAX_PATH_CHARS,
    MAX_PATH_DEPTH,
    MAX_TEXT,
    ID_SCHEME_VERSION,
    TerminalCoreError,
    render_entry,
    validate_prompt,
    SCHEMA_VERSION,
    SETTING_KEYS,
    _VOLUME,
    _now,
    _page_limit,
    _safe_rel,
    schema_version_of,
    validate_fs_path,
    StoreCoreMixin,
)
from .store_core import (
    E_BAD_IMPORT, E_BAD_PARAM, E_BAD_PATH, E_CONFLICT, E_DATA_CORRUPT, E_EMPTY,
        E_ENTRY_NOT_FOUND, E_LIBRARY_NOT_FOUND, E_LIMIT, E_NOT_FOUND, E_SCHEMA, E_TOO_LONG,
        E_WRITE_FAILED, MAX_IMPORT_BYTES, MAX_IMPORT_ENTRIES, detect_kind, extract_entries,
        flatten_import_payload, normalize_slots, FileLock, append_line, atomic_write_json,
        atomic_write_text, ensure_dir, read_json, write_probe, entry_id, has_blank_line,
        new_import_id, new_library_id, normalize_text, prepare_body, text_digest,
)
from .store_volumes import StoreVolumesMixin
from .store_search import StoreSearchMixin
from .store_settings import StoreSettingsMixin
from .store_migrate import StoreMigrateMixin


class TerminalStore(StoreCoreMixin, StoreVolumesMixin, StoreSearchMixin, StoreSettingsMixin, StoreMigrateMixin):
    """领域存储门面；实现按域拆在 store_core / store_volumes / store_search / store_settings / store_migrate。"""


__all__ = [
    "TerminalStore",
    "TerminalCoreError",
    "SCHEMA_VERSION",
    "ID_SCHEME_VERSION",
    "MAX_TEXT",
    "MAX_PATH_CHARS",
    "MAX_PATH_DEPTH",
    "render_entry",
    "validate_prompt",
    "validate_fs_path",
    "schema_version_of",
]
