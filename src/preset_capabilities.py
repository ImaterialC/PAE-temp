"""Pure headless preset capability resolver and non-leakage sanitizers.

Resolves built-in presets, user-saved recipes, and manual CDN path selections
into an immutable ``CapabilityProfile`` without importing Tkinter or inferring
capabilities from display label strings or regex heuristics.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, Mapping

if TYPE_CHECKING:
    from .config import RuntimeSettings


CDB_MANIFEST_FILTER = r"^(?:masterdata_assetmanifest)$"
CDB_ASSETBUNDLE_FILTER = r"^masterdata_master_.*\.cdb(?:\.sig)?$"
CDB_CDN_PATH_FILTER = "a/"

ALL_CONVERSION_FIELDS: tuple[str, ...] = (
    "convert_images",
    "convert_storydata",
    "convert_text",
    "convert_spine",
    "convert_audio",
    "convert_video",
)
UNITY_CONVERSION_FIELDS: tuple[str, ...] = (
    "convert_images",
    "convert_storydata",
    "convert_text",
    "convert_spine",
)
SOUND_CONVERSION_FIELDS: tuple[str, ...] = ("convert_audio",)
MOVIE_CONVERSION_FIELDS: tuple[str, ...] = ("convert_video",)

_SOUND_CDN_ROOTS = frozenset({"v/", "b/", "s/", "v/|b/|s/"})


class PresetCapabilityKind(Enum):
    """Canonical capability families for Download presets and manual modes."""

    DELTA = "delta"
    CDB = "cdb"
    ASSET_BUNDLE = "asset_bundle"
    SOUND = "sound"
    MOVIE = "movie"
    CUSTOM = "custom"


@dataclass(frozen=True)
class CapabilityProfile:
    """UI and execution contract derived from a preset or CDN root."""

    kind: PresetCapabilityKind
    is_special: bool
    panel_mode: Literal["delta", "cdb", "standard"]
    lock_target_filters: bool
    show_file_filter: bool
    show_exclude_filter: bool
    show_bundle_content_filter: bool
    allowed_conversion_fields: tuple[str, ...]
    show_download_metadata_button: bool
    show_preview_targets_button: bool
    show_assetbundle_filter: bool = True


_PROFILE_BY_KIND: dict[PresetCapabilityKind, CapabilityProfile] = {
    PresetCapabilityKind.DELTA: CapabilityProfile(
        kind=PresetCapabilityKind.DELTA,
        is_special=True,
        panel_mode="delta",
        lock_target_filters=False,
        show_file_filter=False,
        show_exclude_filter=False,
        show_bundle_content_filter=False,
        allowed_conversion_fields=(),
        show_download_metadata_button=False,
        show_preview_targets_button=False,
        show_assetbundle_filter=False,
    ),
    PresetCapabilityKind.CDB: CapabilityProfile(
        kind=PresetCapabilityKind.CDB,
        is_special=True,
        panel_mode="cdb",
        lock_target_filters=True,
        show_file_filter=False,
        show_exclude_filter=False,
        show_bundle_content_filter=False,
        allowed_conversion_fields=(),
        show_download_metadata_button=False,
        show_preview_targets_button=True,
        show_assetbundle_filter=False,
    ),
    PresetCapabilityKind.ASSET_BUNDLE: CapabilityProfile(
        kind=PresetCapabilityKind.ASSET_BUNDLE,
        is_special=False,
        panel_mode="standard",
        lock_target_filters=False,
        show_file_filter=True,
        show_exclude_filter=True,
        show_bundle_content_filter=True,
        allowed_conversion_fields=UNITY_CONVERSION_FIELDS,
        show_download_metadata_button=True,
        show_preview_targets_button=True,
        show_assetbundle_filter=True,
    ),
    PresetCapabilityKind.SOUND: CapabilityProfile(
        kind=PresetCapabilityKind.SOUND,
        is_special=False,
        panel_mode="standard",
        lock_target_filters=False,
        show_file_filter=True,
        show_exclude_filter=True,
        show_bundle_content_filter=False,
        allowed_conversion_fields=SOUND_CONVERSION_FIELDS,
        show_download_metadata_button=True,
        show_preview_targets_button=True,
        show_assetbundle_filter=False,
    ),
    PresetCapabilityKind.MOVIE: CapabilityProfile(
        kind=PresetCapabilityKind.MOVIE,
        is_special=False,
        panel_mode="standard",
        lock_target_filters=False,
        show_file_filter=True,
        show_exclude_filter=True,
        show_bundle_content_filter=False,
        allowed_conversion_fields=MOVIE_CONVERSION_FIELDS,
        show_download_metadata_button=True,
        show_preview_targets_button=True,
        show_assetbundle_filter=False,
    ),
    PresetCapabilityKind.CUSTOM: CapabilityProfile(
        kind=PresetCapabilityKind.CUSTOM,
        is_special=False,
        panel_mode="standard",
        lock_target_filters=False,
        show_file_filter=True,
        show_exclude_filter=True,
        show_bundle_content_filter=True,
        allowed_conversion_fields=ALL_CONVERSION_FIELDS,
        show_download_metadata_button=True,
        show_preview_targets_button=True,
        show_assetbundle_filter=True,
    ),
}


def capability_profile_for_kind(kind: PresetCapabilityKind) -> CapabilityProfile:
    """Return the immutable ``CapabilityProfile`` for a known capability kind."""
    return _PROFILE_BY_KIND[kind]


def resolve_preset_capability(preset_entry: Mapping[str, Any] | None) -> CapabilityProfile:
    """Resolve a preset entry into a ``CapabilityProfile`` from typed metadata only.

    Unifies legacy ``preset_type`` and ``preset_kind`` + ``target_family`` +
    ``cdn_path_filter`` (or ``cdn``). Never infers capability from display
    labels or regex heuristics.
    """
    if not preset_entry:
        return _PROFILE_BY_KIND[PresetCapabilityKind.CUSTOM]

    preset_type = str(preset_entry.get("preset_type", "") or "").strip().casefold()
    preset_kind = str(preset_entry.get("preset_kind", "") or "").strip().casefold()
    target_family = str(preset_entry.get("target_family", "") or "").strip().casefold()
    raw_cdn = preset_entry.get("cdn_path_filter")
    if raw_cdn is None or str(raw_cdn).strip() == "":
        raw_cdn = preset_entry.get("cdn")
    cdn_path = str(raw_cdn or "*").strip().casefold()

    if preset_type == "delta" or preset_kind == "delta":
        return _PROFILE_BY_KIND[PresetCapabilityKind.DELTA]

    if target_family == "cdb" or preset_kind == "cdb":
        return _PROFILE_BY_KIND[PresetCapabilityKind.CDB]

    if target_family == "sound" or cdn_path in _SOUND_CDN_ROOTS:
        return _PROFILE_BY_KIND[PresetCapabilityKind.SOUND]

    if target_family == "movie" or cdn_path == "m/":
        return _PROFILE_BY_KIND[PresetCapabilityKind.MOVIE]

    if target_family == "asset_bundle" or cdn_path == "a/":
        return _PROFILE_BY_KIND[PresetCapabilityKind.ASSET_BUNDLE]

    return _PROFILE_BY_KIND[PresetCapabilityKind.CUSTOM]


def sanitize_filters_for_capability(
    profile: CapabilityProfile,
    *,
    manifest_filter: str,
    assetbundle_filter: str,
    file_filter: str,
    literal: bool,
    cdn_path_filter: str,
    except_filter: str = "",
) -> tuple[str, str, str, bool, str, str]:
    """Return non-leaking filter values constrained by ``profile``."""
    if profile.kind == PresetCapabilityKind.DELTA:
        return ("", "", "", False, "*", "")
    if profile.kind == PresetCapabilityKind.CDB:
        return (
            CDB_MANIFEST_FILTER,
            CDB_ASSETBUNDLE_FILTER,
            "",
            False,
            CDB_CDN_PATH_FILTER,
            "",
        )
    return (
        str(manifest_filter or "").strip(),
        str(assetbundle_filter or "").strip() if profile.show_assetbundle_filter else "",
        str(file_filter or "").strip() if profile.show_file_filter else "",
        bool(literal),
        str(cdn_path_filter or "*").strip().casefold() or "*",
        str(except_filter or "").strip() if profile.show_exclude_filter else "",
    )


def sanitize_settings_for_capability(
    settings: RuntimeSettings,
    profile: CapabilityProfile,
    *,
    force_all_bundle_content: bool = False,
) -> RuntimeSettings:
    """Clone ``settings`` with disallowed bundle-content/conversion flags cleared."""
    updates: dict[str, Any] = {}
    if force_all_bundle_content or not profile.show_bundle_content_filter:
        updates["asset_content_profile"] = "all"
        updates["skip_unindexed_content_bundles"] = False

    allowed = set(profile.allowed_conversion_fields)
    if not allowed:
        updates["enable_convert"] = False
    for field_name in ALL_CONVERSION_FIELDS:
        if field_name not in allowed:
            updates[field_name] = False

    return replace(settings, **updates)


__all__ = [
    "ALL_CONVERSION_FIELDS",
    "CDB_ASSETBUNDLE_FILTER",
    "CDB_CDN_PATH_FILTER",
    "CDB_MANIFEST_FILTER",
    "CapabilityProfile",
    "MOVIE_CONVERSION_FIELDS",
    "PresetCapabilityKind",
    "SOUND_CONVERSION_FIELDS",
    "UNITY_CONVERSION_FIELDS",
    "capability_profile_for_kind",
    "resolve_preset_capability",
    "sanitize_filters_for_capability",
    "sanitize_settings_for_capability",
]
