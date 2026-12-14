"""共享领域核心：零第三方依赖，Python >= 3.9。

公开面：
- TerminalStore / TerminalCoreError
- normalize_text / prepare_body / entry_id / ID_SCHEME_VERSION
- render_entry / validate_prompt
- importers / jsonio / FileLock
"""

from __future__ import annotations

from .errors import TerminalCoreError
from .jsonio import FileLock, atomic_write_json, atomic_write_text
from .normalize import (
    ID_SCHEME_VERSION,
    entry_id,
    has_blank_line,
    normalize_text,
    prepare_body,
    text_digest,
)
from .render import MAX_TEXT, render_entry, validate_prompt
from .scan import scan_prompt_sources
from .store import (
    DEFAULT_PAGE,
    MAX_PAGE,
    MAX_PATH_CHARS,
    MAX_PATH_DEPTH,
    SCHEMA_VERSION,
    TerminalStore,
    schema_version_of,
    validate_fs_path,
)

__all__ = [
    "TerminalStore",
    "TerminalCoreError",
    "FileLock",
    "atomic_write_json",
    "atomic_write_text",
    "ID_SCHEME_VERSION",
    "SCHEMA_VERSION",
    "normalize_text",
    "prepare_body",
    "text_digest",
    "entry_id",
    "has_blank_line",
    "render_entry",
    "validate_prompt",
    "validate_fs_path",
    "scan_prompt_sources",
    "schema_version_of",
    "MAX_TEXT",
    "MAX_PAGE",
    "DEFAULT_PAGE",
    "MAX_PATH_CHARS",
    "MAX_PATH_DEPTH",
]
