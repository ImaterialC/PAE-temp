from __future__ import annotations

import errno
import json
import logging
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .config import DownloadMode, runtime_state_path
from .files.file_container import compile_filter, parse_exclude_terms


MAX_USER_PRESETS = 100
MAX_PRESET_NAME_LENGTH = 60
MAX_FILTER_LENGTH = 512
MAX_PATH_LENGTH = 1024
DEFAULT_LOCK_TIMEOUT_SECONDS = 5.0
_LOGGER = logging.getLogger(__name__)
_PRESET_LOCK = threading.RLock()
_FILTER_KEYS = ("manifest_filter", "assetbundle_filter", "file_filter", "except_filter")
_CDN_PATH_FILTERS = frozenset({"*", "a/", "v/", "b/", "s/", "v/|b/|s/", "m/"})
_PRESET_KINDS = frozenset({"download", "delta", "cdb"})
_CDB_EXPORT_CATEGORIES = ("homescreen", "guildhouse", "skill", "monster")
_CDB_EXPORT_FORMATS = frozenset({"csv", "tsv", "json", "all"})
_CDB_PATH_KEYS = (
    "cdb_cert_path",
    "cdb_tally_path",
    "cdb_output_sqlite_path",
    "cdb_export_dir",
)
_BOOLEAN_KEYS = (
    "literal",
    "skip_unindexed_content_bundles",
    "enable_convert",
    "convert_images",
    "convert_text",
    "convert_storydata",
    "convert_spine",
    "convert_audio",
    "convert_video",
)


class PresetStoreError(ValueError):
    """Raised when user_presets.json is corrupt or cannot be safely mutated."""


@contextmanager
def _preset_transaction_lock(
    path: Path,
    *,
    timeout: float = DEFAULT_LOCK_TIMEOUT_SECONDS,
) -> Iterator[None]:
    """Serialize preset read/modify/write transactions across threads and processes.

    Keep the lock file persistent: unlinking it after release can let another
    process lock a different inode at the same path. Raises ``TimeoutError`` if
    the file lock cannot be acquired within ``timeout`` seconds.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f"{path.name}.lock")
    wait_seconds = max(0.0, float(timeout))
    with _PRESET_LOCK:
        with lock_path.open("a+b") as lock_file:
            deadline = time.monotonic() + wait_seconds
            if os.name == "nt":
                import msvcrt

                # Lock a byte range beyond EOF without writing an initialization
                # byte; concurrent initialization can otherwise race on Windows.
                lock_file.seek(0)
                while True:
                    try:
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as exc:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError(
                                f"Timed out after {wait_seconds:.2f}s waiting for preset lock {lock_path.name}."
                            ) from exc
                        time.sleep(min(0.05, max(0.005, remaining)))
                try:
                    yield
                finally:
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                while True:
                    try:
                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError as exc:
                        if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
                            raise
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError(
                                f"Timed out after {wait_seconds:.2f}s waiting for preset lock {lock_path.name}."
                            ) from exc
                        time.sleep(min(0.05, max(0.005, remaining)))
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _preset_path(path: Path | str | None = None) -> Path:
    return Path(path) if path is not None else runtime_state_path("user_presets.json")


def _validate_filters(preset: dict[str, Any]) -> None:
    for key in _FILTER_KEYS:
        value = str(preset.get(key, "") or "")
        if len(value) > MAX_FILTER_LENGTH:
            raise ValueError(f"{key} exceeds the {MAX_FILTER_LENGTH}-character preset limit.")
        if key != "except_filter":
            compile_filter(value, literal=bool(preset.get("literal", False)))
    parse_exclude_terms(str(preset.get("except_filter", "") or ""))
    for key in _CDB_PATH_KEYS:
        value = str(preset.get(key, "") or "")
        if len(value) > MAX_PATH_LENGTH:
            raise ValueError(f"{key} exceeds the {MAX_PATH_LENGTH}-character path limit.")


def _normalize_cdb_categories(raw_value: Any) -> list[str]:
    if raw_value is None:
        return list(_CDB_EXPORT_CATEGORIES)
    if isinstance(raw_value, str):
        items = [part.strip().casefold() for part in raw_value.split(",")]
    elif isinstance(raw_value, (list, tuple)):
        items = [str(part or "").strip().casefold() for part in raw_value]
    else:
        return list(_CDB_EXPORT_CATEGORIES)
    selected = {item for item in items if item in _CDB_EXPORT_CATEGORIES}
    if not selected:
        return list(_CDB_EXPORT_CATEGORIES)
    return [cat for cat in _CDB_EXPORT_CATEGORIES if cat in selected]


def _normalize_preset(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name", "") or "").strip()
    preset_id = str(raw.get("id", "") or "").strip()
    if not name or len(name) > MAX_PRESET_NAME_LENGTH or not preset_id:
        return None
    preset_kind = str(raw.get("preset_kind", "download") or "download").strip().casefold()
    if preset_kind not in _PRESET_KINDS:
        preset_kind = "download"
    target_family = str(raw.get("target_family", "") or "").strip().casefold()
    if preset_kind == "cdb":
        target_family = "cdb"
    cdb_export_format = str(raw.get("cdb_export_format", "csv") or "csv").strip().casefold()
    if cdb_export_format not in _CDB_EXPORT_FORMATS:
        cdb_export_format = "csv"
    result: dict[str, Any] = {
        "id": preset_id,
        "name": name,
        "label": name,
        "desc": str(raw.get("desc", "") or "User-saved download filter and conversion recipe."),
        "cdn": str(raw.get("cdn", "") or "custom"),
        "preset_type": "custom",
        "preset_kind": preset_kind,
        "target_family": target_family,
        "delta_scope": str(raw.get("delta_scope", "all") or "all"),
        "delta_include_media": bool(raw.get("delta_include_media", False)),
        # Older saved recipes predate CDN Path persistence and must retain the
        # historical all-roots behavior rather than silently narrowing scope.
        "cdn_path_filter": str(raw.get("cdn_path_filter", "*") or "*").strip().casefold(),
        "manifest_filter": str(raw.get("manifest_filter", "") or ""),
        "assetbundle_filter": str(raw.get("assetbundle_filter", "") or ""),
        "file_filter": str(raw.get("file_filter", "") or ""),
        "except_filter": str(raw.get("except_filter", "") or ""),
        "literal": bool(raw.get("literal", False)),
        "asset_content_profile": str(raw.get("asset_content_profile", "all") or "all"),
        "skip_unindexed_content_bundles": bool(raw.get("skip_unindexed_content_bundles", False)),
        "download_mode": str(raw.get("download_mode", DownloadMode.SKIP.value) or DownloadMode.SKIP.value),
        "enable_convert": bool(raw.get("enable_convert", False)),
        "convert_images": bool(raw.get("convert_images", True)),
        "convert_text": bool(raw.get("convert_text", True)),
        "convert_storydata": bool(raw.get("convert_storydata", True)),
        "convert_spine": bool(raw.get("convert_spine", False)),
        "convert_audio": bool(raw.get("convert_audio", False)),
        "convert_video": bool(raw.get("convert_video", False)),
        "cdb_decode_sqlite": bool(raw.get("cdb_decode_sqlite", False)),
        "cdb_export_nonstory": bool(raw.get("cdb_export_nonstory", False)),
        "cdb_export_categories": _normalize_cdb_categories(raw.get("cdb_export_categories")),
        "cdb_export_format": cdb_export_format,
        "cdb_skip_signature": bool(raw.get("cdb_skip_signature", False)),
        "cdb_overwrite": bool(raw.get("cdb_overwrite", False)),
        "cdb_cert_path": str(raw.get("cdb_cert_path", "") or "").strip(),
        "cdb_tally_path": str(raw.get("cdb_tally_path", "") or "").strip(),
        "cdb_output_sqlite_path": str(raw.get("cdb_output_sqlite_path", "") or "").strip(),
        "cdb_export_dir": str(raw.get("cdb_export_dir", "") or "").strip(),
        "created_at": str(raw.get("created_at", "") or ""),
    }
    if result["download_mode"] not in {mode.value for mode in DownloadMode}:
        result["download_mode"] = DownloadMode.SKIP.value
    if result["cdn_path_filter"] not in _CDN_PATH_FILTERS:
        return None
    if result["delta_scope"] not in {"all", "event", "unit"}:
        result["delta_scope"] = "all"
    try:
        _validate_filters(result)
    except (ValueError, re.error):
        return None
    return result


def _read_presets_with_status(target: Path) -> tuple[list[Any] | None, str | None]:
    """Read and minimally validate user_presets.json without mutating malformed files."""
    if not target.exists():
        return [], None
    try:
        raw_text = target.read_text(encoding="utf-8")
        raw = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"Malformed user presets file {target.name}: {exc}"
    if not isinstance(raw, list):
        return None, f"Malformed user presets file {target.name}: root JSON value must be a list."
    return raw, None


def _normalize_preset_list(raw: list[Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    for item in raw[:MAX_USER_PRESETS]:
        preset = _normalize_preset(item)
        if preset is None:
            continue
        name_key = preset["name"].casefold()
        if preset["id"] in seen_ids or name_key in seen_names:
            continue
        seen_ids.add(preset["id"])
        seen_names.add(name_key)
        results.append(preset)
    return results


def _backup_corrupt_presets_file(path: Path) -> Path | None:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = path.with_name(f"{path.name}.corrupt.{timestamp}.bak")
    counter = 1
    while backup.exists():
        backup = path.with_name(f"{path.name}.corrupt.{timestamp}.{counter}.bak")
        counter += 1
    try:
        backup.write_bytes(path.read_bytes())
        return backup
    except OSError:
        return None


def load_user_presets(path: Path | str | None = None) -> list[dict[str, Any]]:
    """Load bounded user-created download recipes; degrade read-only on corrupt files."""
    target = _preset_path(path)
    with _PRESET_LOCK:
        raw, warning = _read_presets_with_status(target)
        if warning is not None or raw is None:
            if warning:
                _LOGGER.warning("%s", warning)
            return []
        return _normalize_preset_list(raw)


def save_user_preset(
    name: str,
    recipe: dict[str, Any],
    path: Path | str | None = None,
) -> dict[str, Any]:
    """Persist the current filter/handling/conversion choices as a reusable recipe."""
    cleaned_name = str(name or "").strip()
    if not cleaned_name or len(cleaned_name) > MAX_PRESET_NAME_LENGTH:
        raise ValueError(f"Preset name must contain 1-{MAX_PRESET_NAME_LENGTH} characters.")
    raw = dict(recipe)
    raw.update(
        {
            "id": uuid.uuid4().hex,
            "name": cleaned_name,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    )
    preset = _normalize_preset(raw)
    if preset is None:
        raise ValueError("The preset contains invalid filters or settings.")
    target = _preset_path(path)
    with _preset_transaction_lock(target):
        raw_list, warning = _read_presets_with_status(target)
        if warning is not None or raw_list is None:
            backup = _backup_corrupt_presets_file(target)
            backup_note = f" Backup preserved at {backup}." if backup is not None else ""
            raise PresetStoreError(
                f"Refusing to overwrite corrupt {target.name}: {warning or 'unreadable'}.{backup_note}"
            )
        existing = _normalize_preset_list(raw_list)
        if any(item["name"].casefold() == cleaned_name.casefold() for item in existing):
            raise ValueError(f"A saved preset named '{cleaned_name}' already exists.")
        if len(existing) >= MAX_USER_PRESETS:
            raise ValueError(f"You can save up to {MAX_USER_PRESETS} user presets.")
        existing.append(preset)
        _write_presets(target, existing)
    return preset


def delete_user_preset(
    preset_id: str,
    path: Path | str | None = None,
) -> bool:
    """Delete one named recipe by stable ID without touching built-in presets."""
    target = _preset_path(path)
    with _preset_transaction_lock(target):
        raw_list, warning = _read_presets_with_status(target)
        if warning is not None or raw_list is None:
            backup = _backup_corrupt_presets_file(target)
            backup_note = f" Backup preserved at {backup}." if backup is not None else ""
            raise PresetStoreError(
                f"Refusing to mutate corrupt {target.name}: {warning or 'unreadable'}.{backup_note}"
            )
        existing = _normalize_preset_list(raw_list)
        remaining = [item for item in existing if item["id"] != str(preset_id)]
        if len(remaining) == len(existing):
            return False
        _write_presets(target, remaining)
    return True


def _write_presets(path: Path, presets: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
    try:
        temporary.write_text(
            json.dumps(presets, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


__all__ = [
    "DEFAULT_LOCK_TIMEOUT_SECONDS",
    "MAX_USER_PRESETS",
    "PresetStoreError",
    "delete_user_preset",
    "load_user_presets",
    "save_user_preset",
]
