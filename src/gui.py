#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
src/gui.py
==========
Kyouka Asset Explorer Beta desktop GUI for Princess Connect! Re:Dive assets.
Built on Python's built-in Tkinter/ttk so it works out-of-the-box without heavy
extra GUI dependencies, while remaining non-blocking via background worker threads.
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Callable, Mapping

from . import __version__, version_finder
from assets import KyoukaSplashScreen, SupportAuthorDialog, apply_window_icon
from .alias_catalog import AliasCatalog, ensure_user_aliases_template
from .cdb_anchor_map import export_cdb_nonstory_texts, format_cdb_export_summary
from .cli import PRESETS, _format_bytes
from .bundle_content_index import BundleContentProfile
from .coneshell_v3 import CdbError, inspect_cdb_v3
from .config import (
    APP_ROOT,
    Config,
    DownloadMode,
    HAS_UNITYPY,
    MAX_CONVERSION_WORKERS,
    MAX_DOWNLOAD_WORKERS,
    RuntimeSettings,
    available_cpu_count,
    SETTINGS_PATH,
    normalize_image_format,
    runtime_state_path,
)
from .dataminer import (
    DatamineCallbacks,
    DataminePreview,
    Dataminer,
    DatamineSummary,
)
from .delta_update import (
    ManifestTarget,
    build_manifest_targets,
    discover_cached_manifest_versions,
    export_changed_master_translation_entries,
    prepare_delta_plan,
    resolve_delta_targets,
    resolve_master_translation_records,
)
from .downloader import RobustDownloader
from .manifests.asset_manifest import AssetManifest
from .manifests.sound_manifest import SoundManifest
from .manifests.movie_manifest import MovieManifest
from .preset_capabilities import (
    CDB_ASSETBUNDLE_FILTER,
    CDB_CDN_PATH_FILTER,
    CDB_MANIFEST_FILTER,
    CapabilityProfile,
    PresetCapabilityKind,
    resolve_preset_capability,
    sanitize_filters_for_capability,
    sanitize_settings_for_capability,
)
from .preset_store import (
    PresetStoreError,
    delete_user_preset,
    load_user_presets,
    save_user_preset,
)
from .ui import (
    DownloadRightPanelWidgets,
    MetadataFooterWidgets,
    build_download_right_panel,
    build_metadata_footer,
)
from .db_updater import (
    DatabaseUpdateCancelledError,
    DatabaseUpdateError,
    DatabaseUpdater,
    MASTER_DB_PATH,
    bundled_database_candidates,
    master_db_source_details,
)
from .metadata_asset_links import MetadataAssetMatch, build_metadata_search_plan
from .metadata_unity_links import build_unity_inspection_target
from .preset_resolver import (
    PresetResolutionError,
    build_exact_target_filters,
    manifest_cdn_path_filter,
    resolve_preset_targets,
)
from .metadata_catalog import (
    CATEGORY_TABLES,
    MetadataAudit,
    MetadataSearchResult,
    MetadataCatalog,
)
from .files.file_container import compile_filter, parse_exclude_terms
from .translation_export import (
    extract_translation_entries,
    write_translation_entries_table,
)
from .master_db_translation import iter_category_translation_entries
from .glossary import (
    ASSET_GLOSSARY,
    decode_unit_id,
    explain_asset_name,
    explain_manifest_name,
    search_glossary,
)

# Kyouka-inspired palette: lavender, ice blue, deep navy, and soft gold.
CDN_PATH_CHOICES = (
    ("a/ — Unity AssetBundles", "a/"),
    ("v/ — Character Voice", "v/"),
    ("b/ — Background Music", "b/"),
    ("s/ — Sound Effects", "s/"),
    ("Audio: v/ + b/ + s/", "v/|b/|s/"),
    ("m/ — Video", "m/"),
    ("* — All CDN Paths", "*"),
)
CDN_PATH_LABEL_TO_VALUE = {label: value for label, value in CDN_PATH_CHOICES}
CDN_PATH_VALUE_TO_LABEL = {value: label for label, value in CDN_PATH_CHOICES}


def describe_filter_scope(manifest_filter: str) -> str:
    """Explain how File Filter behaves for the currently selected CDN manifest."""
    selected = (manifest_filter or "").casefold()
    if "movie" in selected:
        return (
            "VIDEO MODE — File Filter matches .usm target filenames BEFORE download. "
            "Leave it empty to download every video in movie2manifest. AssetBundle Filter is not used here. "
            "Raw .usm downloads do not need UsmToolkit; converting to .mp4 requires conversion to be enabled "
            "and UsmToolkit to be configured."
        )
    if "sound" in selected:
        return (
            "AUDIO MODE — File Filter matches .awb target filenames BEFORE download. "
            "Leave it empty to download every sound entry. AssetBundle Filter is not used "
            "by soundmanifest."
        )
    return (
        "ASSET MODE — AssetBundle Filter selects .unity3d files BEFORE download. "
        "File Filter selects Unity object names INSIDE each downloaded bundle, so it only "
        "limits extraction and does not reduce the number of .unity3d downloads."
    )


DELTA_PRESET = {
    "id": "builtin-delta-update",
    "preset_type": "delta",
    "label": "Delta Update — New / Changed Content",
    "name": "Delta Update",
    "manifest_filter": "__DELTA__",
    "assetbundle_filter": "",
    "file_filter": "",
    "except_filter": "",
    "literal": False,
    "cdn": "Δ",
    "desc": (
        "Compare the saved CDN manifest snapshot and Master DB records with the current "
        "TruthVersion. Finds additions and hash/size changes, then links changed Unit/Event "
        "records to possible CDN bundles using typed IDs. The first run creates a baseline "
        "when no previous manifest snapshot is available."
    ),
}


def _load_cached_manifest_snapshot(
    truth_version: int,
    output_dir: Path,
    *,
    on_log: Callable[[str, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> list[ManifestTarget] | None:
    """Load a complete older manifest snapshot only from already-cached manifest files."""
    version_dir = output_dir / "manifests" / str(int(truth_version))
    required = (
        version_dir / "manifest_assetmanifest",
        version_dir / "soundmanifest",
        version_dir / "movie2manifest",
    )
    if not all(path.is_file() for path in required):
        return None

    settings = RuntimeSettings(output_dir=str(output_dir), version=int(truth_version))
    downloader = RobustDownloader(settings, cancel_event=cancel_event, on_log=on_log)
    try:
        asset_root = AssetManifest(
            int(truth_version), downloader=downloader, base_dir=output_dir
        )
        asset_root.bind_downloader(downloader, DownloadMode.SKIP, base_dir=output_dir)
        asset_manifests = asset_root.files
        if not asset_manifests or any(not item.path.is_file() for item in asset_manifests):
            return None
        for item in asset_manifests:
            item.bind_downloader(downloader, DownloadMode.SKIP, base_dir=output_dir)

        sound_manifest = SoundManifest(
            int(truth_version), downloader=downloader, base_dir=output_dir
        )
        movie_manifest = MovieManifest(
            int(truth_version), downloader=downloader, base_dir=output_dir
        )
        sound_manifest.bind_downloader(downloader, DownloadMode.SKIP, base_dir=output_dir)
        movie_manifest.bind_downloader(downloader, DownloadMode.SKIP, base_dir=output_dir)
        if not sound_manifest.path.is_file() or not movie_manifest.path.is_file():
            return None
        manifests = [*asset_manifests, sound_manifest, movie_manifest]
        return build_manifest_targets(manifests)
    except Exception as exc:
        if on_log is not None:
            on_log(
                "warn",
                f"Could not use cached TruthVersion {truth_version} as a complete Delta baseline: "
                f"{type(exc).__name__}: {exc}",
            )
        return None
    finally:
        downloader.close()


COLORS = {
    "bg": "#F6F3FB",
    "surface": "#FFFFFF",
    "surface_alt": "#EEE9F7",
    "input_bg": "#FCFAFF",
    "border": "#D8CDE9",
    "text": "#29243A",
    "muted": "#766D89",
    "accent": "#9474C8",
    "accent_hover": "#805FB8",
    "accent_soft": "#E5DDF4",
    "blue": "#BFD7F2",
    "navy": "#39334F",
    "gold": "#D7B45D",
    "success": "#438866",
    "warn": "#A87824",
    "danger": "#B84F67",
    "danger_hover": "#A33F58",
    "skip": "#8B839A",
}


class HoverTooltip:
    """Small delayed tooltip helper used for dense tables and preset descriptions."""

    def __init__(
        self,
        widget: tk.Widget,
        text_provider: Callable[[Any], str],
        *,
        delay_ms: int = 90,
    ) -> None:
        self.widget = widget
        self.text_provider = text_provider
        setattr(widget, "_kyouka_tooltip_attached", True)
        self.delay_ms = max(40, int(delay_ms))
        self._after_id: str | None = None
        self._pending_text = ""
        self._window: tk.Toplevel | None = None
        self._visible_text = ""
        widget.bind("<Motion>", self._on_motion, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _on_motion(self, event: Any) -> None:
        try:
            content = str(self.text_provider(event) or "").strip()
        except Exception:
            content = ""
        if not content:
            self._hide()
            return
        if content == self._visible_text and self._window is not None:
            return
        if content == self._pending_text and self._after_id is not None:
            return
        self._hide()
        self._pending_text = content
        try:
            self._after_id = self.widget.after(
                self.delay_ms, lambda value=content: self._show(value)
            )
        except tk.TclError:
            self._after_id = None

    def _show(self, content: str) -> None:
        self._after_id = None
        if not content or content != self._pending_text:
            return
        try:
            if not self.widget.winfo_exists():
                return
            top = self.widget.winfo_toplevel()
            try:
                top_width = max(1, int(top.winfo_width()))
                top_height = max(1, int(top.winfo_height()))
            except (tk.TclError, AttributeError, TypeError, ValueError):
                top_width = int(self.widget.winfo_screenwidth())
                top_height = int(self.widget.winfo_screenheight())
            wraplength = max(180, min(440, top_width - 24))

            popup = tk.Toplevel(self.widget)
            popup.wm_overrideredirect(True)
            popup.attributes("-topmost", True)
            popup.configure(bg=COLORS["border"])
            label = tk.Label(
                popup,
                text=content,
                justify="left",
                anchor="w",
                wraplength=wraplength,
                bg=COLORS["surface"],
                fg=COLORS["text"],
                padx=10,
                pady=8,
                relief="solid",
                bd=1,
                font=("Segoe UI", 9),
            )
            label.pack()
            popup.update_idletasks()

            # Keep the popup inside its containing app/dialog window. Flip
            # left/up when the pointer is near an edge, then clamp as a fallback.
            window_left = int(top.winfo_rootx())
            window_top = int(top.winfo_rooty())
            window_right = window_left + top_width
            window_bottom = window_top + top_height
            popup_width = int(popup.winfo_width())
            popup_height = int(popup.winfo_height())
            pointer_x = int(self.widget.winfo_pointerx())
            pointer_y = int(self.widget.winfo_pointery())

            min_x = window_left + 8
            max_x = window_right - popup_width - 8
            min_y = window_top + 8
            max_y = window_bottom - popup_height - 8
            try:
                screen_left = int(top.winfo_vrootx())
                screen_top = int(top.winfo_vrooty())
                screen_right = screen_left + int(top.winfo_vrootwidth())
                screen_bottom = screen_top + int(top.winfo_vrootheight())
                min_x = max(min_x, screen_left + 8)
                max_x = min(max_x, screen_right - popup_width - 8)
                min_y = max(min_y, screen_top + 8)
                max_y = min(max_y, screen_bottom - popup_height - 8)
            except (tk.TclError, AttributeError, TypeError, ValueError):
                pass
            if max_x < min_x:
                max_x = min_x
            if max_y < min_y:
                max_y = min_y

            x = pointer_x + 14
            if x > max_x:
                x = pointer_x - popup_width - 14
            y = pointer_y + 18
            if y > max_y:
                y = pointer_y - popup_height - 18
            x = min(max(x, min_x), max_x)
            y = min(max(y, min_y), max_y)
            popup.geometry(f"+{x}+{y}")
            self._window = popup
            self._visible_text = content
        except tk.TclError:
            self._window = None
            self._visible_text = ""

    def _hide(self, _event: Any = None) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        self._pending_text = ""
        self._visible_text = ""
        if self._window is not None:
            try:
                self._window.destroy()
            except tk.TclError:
                pass
            self._window = None


def _preview_display_rows(
    preview: DataminePreview,
) -> list[tuple[str, str, str, str]]:
    """Expose every resolved preview target; never sample or truncate the target list."""
    rows: list[tuple[str, str, str, str]] = []
    groups = (
        ("AssetBundle (.unity3d)", preview.bundles),
        ("Master Data (CDB/.sig)", getattr(preview, "cdb_files", [])),
        ("Audio (.awb)", preview.sounds),
        ("Video (.usm)", preview.movies),
    )
    for kind, items in groups:
        for item in items:
            try:
                target_path = str(item.path)
            except (AttributeError, OSError, TypeError, ValueError) as exc:
                target_path = f"[path unavailable: {exc}]"
            try:
                size = max(0, int(getattr(item, "size", 0) or 0))
            except (TypeError, ValueError):
                size = 0
            rows.append(
                (
                    kind,
                    str(getattr(item, "name", "")),
                    target_path,
                    _format_bytes(size),
                )
            )
    return rows


def _open_folder_in_os(folder: Path) -> None:
    target = folder.resolve()
    target.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])


def _open_file_in_os(path: Path) -> None:
    target = path.resolve()
    if sys.platform == "win32":
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])


def _preset_tree_tag(preset: Mapping[str, Any]) -> str:
    """Return the Treeview visual tag distinguishing Special vs Common presets."""
    profile = resolve_preset_capability(preset)
    if profile.kind == PresetCapabilityKind.DELTA:
        return "special_delta"
    if profile.kind == PresetCapabilityKind.CDB:
        return "special_cdb"
    if str(preset.get("preset_type", "") or "").casefold() == "custom":
        return "saved_recipe"
    return "common_preset"


def _delta_baseline_summary(output_dir: Path) -> str:
    """Describe available Delta state or cached manifest baseline without mutating state."""
    state_path = output_dir / ".kyouka_delta_state.json"
    if state_path.is_file():
        return f"Baseline status: saved Delta state found ({state_path.name})."
    cached = discover_cached_manifest_versions(output_dir, 0)
    if cached:
        return (
            f"Baseline status: no Delta state yet; {len(cached)} cached manifest snapshot(s) "
            f"available (latest {cached[0]})."
        )
    return "Baseline status: no prior snapshot yet — first run establishes a baseline."


DELTA_REVIEW_PAGE_SIZE = 250


def _delta_review_page_indices(
    targets: list[Any],
    query: str = "",
    page: int = 0,
    page_size: int = DELTA_REVIEW_PAGE_SIZE,
) -> tuple[list[int], int, int, int]:
    """Return bounded visible row indices while retaining complete target selection."""
    size = max(1, min(int(page_size), 1000))
    needle = str(query or "").strip().casefold()
    matches: list[int] = []
    for index, target in enumerate(targets):
        if needle:
            searchable = " ".join(
                str(value)
                for value in (
                    getattr(target, "asset_name", "") or getattr(target, "name", ""),
                    getattr(target, "manifest_name", ""),
                    getattr(target, "kind", ""),
                    getattr(target, "cdn_path", "") or getattr(target, "raw_path", ""),
                    getattr(target, "reason", ""),
                    *getattr(target, "tags", ()),
                    *getattr(target, "evidence", ()),
                )
            ).casefold()
            if needle not in searchable:
                continue
        matches.append(index)

    match_count = len(matches)
    page_count = (match_count + size - 1) // size
    if not match_count:
        return [], 0, 0, 0
    current_page = max(0, min(int(page), page_count - 1))
    start = current_page * size
    return matches[start:start + size], current_page, page_count, match_count


class KyoukaAssetExplorerApp:
    """Main Tkinter desktop application for Kyouka Asset Explorer Beta."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"Kyouka Asset Explorer Beta · v{__version__}")
        apply_window_icon(self.root)
        self.root.geometry("1180x820")
        self.root.minsize(980, 680)
        self.root.configure(bg=COLORS["bg"])

        self.settings: RuntimeSettings = RuntimeSettings.load()
        self._user_presets = load_user_presets()
        self._preset_entries: list[dict[str, Any]] = []
        self._preset_status_by_index: dict[int, str] = {}
        self._refresh_preset_entries()
        self._dm: Dataminer | None = None
        self._dm_lock = threading.Lock()
        self._ui_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=5000)
        # Completion, failure, and version events are control signals; unlike
        # progress/log updates, they must never be evicted by queue backpressure.
        self._ui_control_queue: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        self._dropped_ui_events = 0
        self._cancel_event = threading.Event()
        self._worker_thread: threading.Thread | None = None
        self._busy: bool = False
        self._last_preview: DataminePreview | None = None
        self._last_preview_key: tuple[Any, ...] | None = None
        self._exact_target_requires_all_content = False
        self._metadata_download_queue: list[MetadataAssetMatch] = []
        self._loaded_manifests: list[Any] = []
        self._local_paths: list[Path] = []
        self._support_dialog: SupportAuthorDialog | None = None
        self._startup_ready = self.settings.version is not None
        self._startup_truth_version: int | None = self.settings.version
        self._startup_status = (
            f"Using pinned TruthVersion {self.settings.version}."
            if self.settings.version is not None
            else "Detecting the latest TruthVersion..."
        )

        self._build_menubar()
        self._setup_style()
        self._build_layout()
        self._install_control_tooltips()
        self._sync_settings_to_widgets()
        self._refresh_tool_badges()
        self._refresh_master_db_status()
        self._refresh_failed_table()
        self._populate_glossary_table("")

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(60, self._drain_queue)

        # Show cached version immediately & detect latest in background without freezing UI
        cached = self.settings.version or version_finder.get_cached_version(Config.host)
        if cached:
            self.version_var.set(str(cached))
            self._startup_truth_version = int(cached)
        else:
            self.version_var.set("Detecting...")
        if self.settings.version is None:
            self._startup_ready = False
            self._startup_status = (
                f"Checking the latest TruthVersion (cached {cached})..."
                if cached else "Checking the latest TruthVersion..."
            )
            self._start_version_detection(silent_if_cached=True)
        else:
            self._startup_ready = True

        if not HAS_UNITYPY:
            self._append_log(
                "warn",
                "UnityPy is not installed. Raw downloads remain available, but .unity3d extraction requires: python -m pip install -r requirements.txt",
            )
        else:
            self._append_log(
                "info",
                "Kyouka Asset Explorer is ready. Choose a download preset or browse CDN manifests.",
            )


    def _refresh_preset_entries(self) -> None:
        """Build one ordered list: Delta first, built-ins next, saved recipes last."""
        self._user_presets = load_user_presets()
        builtins = [
            {**preset, "preset_type": "builtin"}
            for preset in PRESETS
        ]
        saved = [
            {
                **preset,
                "cdn": "SAVED",
                "preset_type": "custom",
                "desc": (
                    f"{preset.get('desc', '')}\n"
                    "This is a saved user recipe. It restores filters, download mode, "
                    "content profile, and conversion choices."
                ),
            }
            for preset in self._user_presets
        ]
        self._preset_entries = [dict(DELTA_PRESET), *builtins, *saved]
        if not hasattr(self, "preset_tree"):
            return
        selected_id = self.preset_tree.selection()
        selected_entry = None
        if selected_id:
            try:
                selected_entry = self._preset_entries[int(selected_id[0])].get("id")
            except (IndexError, ValueError):
                selected_entry = None
        children = self.preset_tree.get_children()
        if children:
            self.preset_tree.delete(*children)
        for index, preset in enumerate(self._preset_entries):
            self.preset_tree.insert(
                "",
                "end",
                iid=str(index),
                values=(preset.get("cdn", "custom"), preset.get("label", preset.get("name", "Preset"))),
                tags=(_preset_tree_tag(preset),),
            )
        self._preset_status_by_index = {}
        if selected_entry:
            for index, preset in enumerate(self._preset_entries):
                if preset.get("id") == selected_entry:
                    self.preset_tree.selection_set(str(index))
                    break

    @staticmethod
    def _tooltip_widget_text(widget: tk.Widget) -> str:
        """Build a beginner-friendly fallback explanation for any interactive widget."""
        context: list[str] = []
        parent = widget.master
        while parent is not None:
            try:
                if isinstance(parent, (ttk.LabelFrame, tk.LabelFrame)):
                    label = str(parent.cget("text") or "").strip()
                    if label:
                        context.append(label)
                parent = parent.master
            except (tk.TclError, AttributeError):
                break
        section = " → ".join(reversed(context[-2:]))
        try:
            label = str(widget.cget("text") or "").strip()
        except (tk.TclError, AttributeError):
            label = ""
        try:
            kind = str(widget.winfo_class() or "Control")
        except tk.TclError:
            kind = "Control"

        common = {
            "Detect": "Check the CDN for the latest game TruthVersion. This is separate from the Kyouka application version.",
            "Output": "Open the folder where downloaded raw assets and converted output are stored.",
            "Detect Version": "Check the CDN for the latest game TruthVersion. This is separate from the Kyouka application version.",
            "Open Output Folder": "Open the folder where downloaded raw assets and converted output are stored.",
            "Preview Targets": "Check the exact files and estimated download size before starting. The preview does not download game assets.",
            "Start Download": "Download the exact targets selected by the Manifest, AssetBundle, File, and Exclude filters currently shown. This is the manual-filter action; it does not resolve or apply a selected Quick Target Preset. Preview first when you are unsure what the current filters match.",
            "Load Manifests": "Load the CDN manifest index for the active TruthVersion so you can browse available asset categories.",
            "Force Refresh": "Discard the in-memory manifest list and fetch the current manifest index again.",
            "Inspect Manifest": "Open the selected CDN manifest and inspect its individual downloadable entries.",
            "Download Selected Manifests": "Download the selected manifest targets. Review the selection first because a manifest can contain many files.",
            "Add Files...": "Add one or more existing .unity3d, .awb, or .usm files for offline conversion.",
            "Add Folder...": "Add a folder of supported raw assets for offline conversion. The files are not downloaded from the CDN.",
            "Clear List": "Remove the selected local conversion queue. This does not delete source files.",
            "Run Local Conversion": "Convert the supported raw files already on disk using the enabled conversion options.",
            "Decode": "Explain a Unit ID, Story ID, or asset filename using the project's known identifier conventions.",
            "Reload List": "Reload the persisted failed download/conversion tasks from the application state file.",
            "Retry All Failed": "Retry queued failures through their recorded stage. Existing validated raw files are reused for conversion retries.",
            "Clear Failed List": "Remove all saved failure records. This does not delete raw downloads or converted files.",
            "Build .skel": "Build a Spine skeleton file from the selected Unit's available CYSP dependencies.",
            "Download Dependencies": "Download the required Spine CYSP resources for the selected Unit before building its skeleton.",
            "Check / Download Latest": "Validate the local Master DB, compare its published version, and download only when it is missing or outdated.",
            "Save Settings to kyouka_config.json": "Validate and save the current output folder, worker limits, converter paths, and conversion choices.",
            "Reset to Defaults": "Restore the default application settings and save them. This does not delete downloaded assets.",
            "Search Metadata": "Search the validated local Master DB by ID or text. Leave the query blank to browse the first records in the selected category.",
            "Audit Tables": "Check required Master DB tables and lookup columns.",
            "All DB Tables": "Browse the tables and columns discovered in the local Master DB.",
            "Find Comment Fields": "Discover candidate comment/text columns, including fields outside the curated categories.",
            "Export Search Results (JSON)": "Save the currently displayed Master DB records and full source fields to JSON.",
            "Export Translation Entries": "Create translation-ready entries from the currently displayed database results, retaining source table, record key, field path, and context.",
            "Export All Japanese Text": "Export Japanese-bearing source cells discovered across the Master DB. This may be a large file.",
            "Export Category Corpus": "Stream all Japanese-bearing cells from the chosen metadata category, without limiting the export to the visible search results.",
            "Export Unity Text": "Export Japanese text fields indexed from local Unity bundles. This is separate from the Master DB translation corpus.",
            "Find Related CDN Assets": "Search current CDN manifests for candidates linked to the selected Master DB record. Matches are evidence to inspect, not guaranteed semantic ownership.",
            "Cross-reference Unity": "Compare the selected database record with the local Unity object inventory while preserving evidence strength and source provenance.",
            "Clear Log": "Clear the activity history shown in the Log tab. This does not change downloaded files or saved failure records.",
            "Save Log...": "Save the complete visible activity history to a text file for troubleshooting or sharing.",
            "Cancel": "Request safe cancellation. Active downloads/processes finish or stop at their next safe boundary and temporary partial files are cleaned up.",

            "Close": "Close this information window. No downloaded files or saved settings are changed.",
            "Project Repository": "Open the Kyouka Asset Explorer source repository, including releases, documentation, issues, and development history.",
            "Support the Author": "Open the project's support page. This is optional and does not affect application features.",
            "Robo Ninon Site ↗": "Open the external Robo Ninon Master DB source page to review the database release information.",
            "Download Metadata (0)": "Download the exact selected CDN resources discovered from the current Master DB search. The number in the label is the current selection count.",
            "Clear": "Remove the selected entries from the metadata download queue. This does not delete files already downloaded.",
            "Send to Download Tab (Edit Filters)": "Copy the selected manifest/target into the Download tab so you can review or adjust its filters before downloading.",
            "Download & Inspect Selected Bundle": "Download the selected exact AssetBundle if needed, then inspect its serialized Unity objects and metadata. This is a one-bundle investigation action.",
            "Export Evidence Report (JSON)": "Save the current DB/CDN/Unity relationship findings as JSON, including evidence labels and provenance. Candidate matches are not guaranteed semantic links.",
            "Download Selected CDN Files": "Download only the exact CDN entries selected in this results view. The application revalidates the manifest, path, hash, and size before starting.",
            "Add Selected to Download Queue": "Add the selected exact CDN entries to the Download tab's metadata queue. You can review the combined selection before downloading.",
            "Use as Download Target": "Transfer the selected exact CDN entry into the Download tab as a target so you can preview and process it there.",
            "Copy Local Bundle Path": "Copy the local filesystem path of the selected Unity bundle to the clipboard.",
            "Browse...": "Open a file/folder picker for the setting shown beside this button. The chosen path is saved only after you press Save Settings.",
            "Double-click preset": "For an ordinary Quick Target Preset, double-click verifies the current TruthVersion against live manifests and applies the resolved filters only. A saved download recipe restores its filters and processing choices. Neither action opens Preview or starts a download; press Preview Targets and Start Download yourself. Delta recipes use the separate Run Delta Update action.",
            "Run Delta Update": "Run the live Delta comparison, not a static filename preset. It checks the selected Master DB source and current CDN snapshot against saved baselines, applies the selected All/Event/Unit scope, optionally includes raw audio/video, exports changed Japanese DB rows, then presents the target breakdown for review and confirmation. This does not replace Start Download for manual filters.",
            "Save Preset…": "Save the current Manifest/AssetBundle/File filters, exclusions, RegEx choice, content profile, existing-file mode, and conversion options as a reusable download recipe.",
            "Delete Preset": "Delete the selected user-saved recipe. Built-in shortcuts and Delta Update cannot be deleted.",
            "Include A/V": "Include new or changed audio (.awb) and video (.usm) manifest targets in Delta Update. They are downloaded as raw files only; this translation-focused Delta workflow does not convert them. This option is independent of the Unit/Event scope.",
            "RegEx": "Checked by default: Manifest Filter, AssetBundle Filter, and File Filter use regular expressions. Uncheck RegEx to treat those three fields as literal text. Except is always a comma-separated, case-insensitive filename exclusion and is not regex.",
            "Strict cache-only: skip bundles not indexed yet (may miss new content)": "Only consider AssetBundles already present in the local content index when applying the selected content profile. This is faster and avoids downloading unknown bundles, but can miss new content or targets that have not been indexed.",
            "Enable conversion after download (disable to keep raw files only)": "After each raw download, run enabled local extraction/conversion steps for selected content types. Turning this off keeps verified originals without conversion; a conversion failure does not invalidate the raw download.",
            "Parallel Conversion / Parse Processes": "Choose how many separate Python processes may parse Unity bundles or convert files at once. More processes can improve multi-core throughput but consume more RAM. The effective count is capped by available CPUs and a hard application limit of 8.",
            "Parallel Download Threads": "Choose how many network download threads run concurrently. This is I/O concurrency, not CPU-core usage; the application ceiling is 12 threads.",
        }
        if label.startswith("Download Metadata ("):
            return (
                "Download the exact selected CDN resources discovered from the current Master DB search. "
                "The number in the label is the current selection count; the action revalidates each manifest target."
            )
        if label.startswith("Step 1:"):
            return "Download the selected Unit's Spine CYSP dependencies from the current CDN. This prepares source assets for the skeleton builder."
        if label.startswith("Step 2:"):
            return "Build a Spine .skel file from the downloaded or existing CYSP dependency set for the selected Unit."
        if label in common:
            return common[label]
        if isinstance(widget, (ttk.Checkbutton, ttk.Radiobutton, tk.Checkbutton, tk.Radiobutton)):
            action = f"Turn on or off: {label or 'this option'}."
        elif isinstance(widget, (ttk.Entry, tk.Entry, ttk.Spinbox, tk.Spinbox, ttk.Combobox)):
            action = f"Enter or choose {label or 'a value'}."
        elif isinstance(widget, (ttk.Button, tk.Button)):
            action = f"Run the '{label or 'selected'}' action."
        elif isinstance(widget, (ttk.Treeview,)):
            action = "Select one or more rows to inspect, prepare, or act on them using the buttons below."
        elif isinstance(widget, (ttk.Scale, tk.Scale)):
            action = f"Adjust {label or 'this setting'}."
        else:
            action = f"Use this {kind.lower()} control."
        if section:
            return f"{section}\n{action}"
        return action


    def _notebook_tooltip_text(self, notebook: ttk.Notebook, event: Any) -> str:
        """Explain workspace and nested tabs when the user hovers over a tab label."""
        try:
            index = notebook.index(f"@{event.x},{event.y}")
            tab_id = notebook.tabs()[index]
            tab_name = str(notebook.tab(tab_id, "text") or "").strip()
        except (tk.TclError, IndexError, ValueError):
            return ""
        descriptions = {
            "Download": "One continuous target-selection workspace. Double-click an ordinary preset to verify/apply its filters only; edit Manifest, AssetBundle, and File filters, set filename exclusions, post-download bundle content, and download options. Use the separate Preview tab, then Start Download.",
            "Manifests": "Browse the CDN manifest index for the active TruthVersion. Load or refresh manifest lists, inspect individual entries, and send exact targets to Download.",
            "Converter": "Convert existing .unity3d, .awb, and .usm files from disk without downloading them from the CDN.",
            "Glossary": "Decode common asset paths, Story IDs, Unit IDs, and project naming conventions. Use this when a filename or identifier is unfamiliar.",
            "Failed": "Review saved download and conversion failures. Retry routes each task through its failed stage and keeps unresolved work in the list.",
            "Spine": "Download the CYSP dependencies for a Unit and build its Spine .skel skeleton file.",
            "Settings": "Configure output folders, external conversion tools, network timeouts, download threads, CPU parsing/conversion processes, and conversion options.",
            "Metadata": "Search and browse the external local Master DB, inspect Unit/skill/Event records, find related CDN/Unity evidence, and export Japanese translation data. When the database is missing, DB-dependent controls stay disabled until you click the Master DB header indicator to install a validated source.",
            "Log": "View the session activity history, including download, parsing, conversion, retry, warning, and error messages. Download and parsing workflows open this tab automatically; logs remain available until cleared.",
            "Preview": "Review the exact resolved manifest targets, counts, exclusions, and estimated byte size before starting a download. Preview is a main workspace tab beside Download.",
        }
        if tab_name in descriptions:
            return descriptions[tab_name]
        lowered = tab_name.casefold()
        if "cdn filename" in lowered:
            return "Exact CDN manifest matches for the selected metadata IDs. Select entries to download, queue, or use as a specific Download target."
        if "unity" in lowered or "object" in lowered:
            return "Local Unity object search results. Inspect Path IDs, object types, names, script metadata, and Japanese text without assuming a semantic DB link."
        return f"Open the '{tab_name}' workspace/view. Hover its controls for action-specific instructions."

    def _install_control_tooltips(self, container: tk.Misc | None = None) -> None:
        """Attach a tooltip to every interactive control unless a precise one exists."""
        widget_types = (
            ttk.Button,
            ttk.Checkbutton,
            ttk.Radiobutton,
            ttk.Entry,
            ttk.Spinbox,
            ttk.Combobox,
            ttk.Treeview,
            ttk.Scrollbar,
            ttk.Scale,
            ttk.Notebook,
            ttk.Label,
            tk.Label,
            tk.Button,
            tk.Checkbutton,
            tk.Radiobutton,
            tk.Entry,
            tk.Spinbox,
            tk.Scale,
            tk.Listbox,
            tk.Text,
        )
        root_widget = container or self.root
        try:
            if not root_widget.winfo_exists():
                return
            stack = list(root_widget.winfo_children())
        except tk.TclError:
            return
        while stack:
            widget = stack.pop()
            try:
                stack.extend(widget.winfo_children())
            except tk.TclError:
                pass
            if not isinstance(widget, widget_types):
                continue
            if getattr(widget, "_kyouka_tooltip_attached", False):
                continue
            try:
                if isinstance(widget, ttk.Notebook):
                    HoverTooltip(
                        widget,
                        lambda event, target=widget: self._notebook_tooltip_text(target, event),
                        delay_ms=90,
                    )
                    continue
                if isinstance(widget, (ttk.Label, tk.Label)):
                    cursor = str(widget.cget("cursor") or "").casefold()
                    if cursor not in {"hand2", "hand"}:
                        continue
                description = self._tooltip_widget_text(widget)
                HoverTooltip(widget, lambda _event, value=description: value, delay_ms=90)
            except (tk.TclError, AttributeError):
                continue

    def _build_menubar(self) -> None:
        menubar = tk.Menu(self.root)
        options_menu = tk.Menu(menubar, tearoff=False)
        options_menu.add_command(
            label="Edit User Aliases (user_aliases.json)...",
            command=self._edit_user_aliases,
        )
        options_menu.add_command(
            label="Open Alias Folder...",
            command=self._open_alias_folder,
        )
        options_menu.add_separator()
        options_menu.add_command(
            label="Reload Aliases",
            command=self._reload_aliases,
        )
        menubar.add_cascade(label="Options", menu=options_menu)
        self.options_menu = options_menu
        self._options_menu_tooltip = HoverTooltip(
            options_menu, self._options_menu_tooltip_text, delay_ms=90
        )

        help_menu = tk.Menu(menubar, tearoff=False)
        help_menu.add_command(label="Quick Guide", command=self._show_help, accelerator="F1")
        help_menu.add_command(label="About Kyouka Asset Explorer", command=self._show_about)
        help_menu.add_separator()
        help_menu.add_command(label="Support the Author...", command=self._show_support)
        help_menu.add_command(label="Project Repository", command=self._open_project_repository)
        help_menu.add_command(label="Report an Issue", command=self._open_issue_tracker)
        menubar.add_cascade(label="Help", menu=help_menu)
        self.help_menu = help_menu
        self._help_menu_tooltip = HoverTooltip(
            help_menu, self._help_menu_tooltip_text, delay_ms=90
        )
        self.root.configure(menu=menubar)
        self.root.bind("<F1>", lambda _event: self._show_help())

    def _options_menu_tooltip_text(self, event: Any) -> str:
        """Explain each Options-menu command when the user hovers over its row."""
        try:
            index = self.options_menu.index(f"@{event.x},{event.y}")
            if self.options_menu.type(index) != "command":
                return ""
            label = str(self.options_menu.entrycget(index, "label") or "")
        except (tk.TclError, AttributeError, TypeError, ValueError):
            return ""
        descriptions = {
            "Edit User Aliases (user_aliases.json)...": (
                "Open user_aliases.json in your default editor. Creates a clean schema_version=1 "
                "template if missing, and never overwrites an existing malformed file."
            ),
            "Open Alias Folder...": "Open the directory containing user_aliases.json.",
            "Reload Aliases": (
                "Clear cached alias indexes and reload user_aliases.json and packaged aliases "
                "without restarting the application."
            ),
        }
        return descriptions.get(label, "")

    def _edit_user_aliases(self) -> None:
        """Ensure a valid template exists if missing (never overwriting corrupt JSON), then open it."""
        target, created, warning = ensure_user_aliases_template()
        if warning is not None:
            self._append_log("warn", f"User aliases file warning ({target.name}): {warning}")
            messagebox.showwarning(
                "User Aliases JSON Warning",
                (
                    f"{warning}\n\n"
                    "The existing file was preserved without modification. "
                    "It will now be opened so you can review and fix it directly."
                ),
                parent=self.root,
            )
        elif created:
            self._append_log("info", f"Created user_aliases.json template at {target}.")
        try:
            _open_file_in_os(target)
        except OSError as exc:
            messagebox.showerror(
                "Unable to Open Aliases File",
                f"Could not open {target}:\n{exc}",
                parent=self.root,
            )

    def _open_alias_folder(self) -> None:
        """Open the runtime state folder containing user_aliases.json."""
        target = runtime_state_path("user_aliases.json")
        try:
            _open_folder_in_os(target.parent)
        except OSError as exc:
            messagebox.showerror(
                "Unable to Open Alias Folder",
                f"Could not open {target.parent}:\n{exc}",
                parent=self.root,
            )

    def _reload_aliases(self) -> None:
        """Clear cached AliasCatalog instances, reload user_aliases.json, and refresh status."""
        MetadataCatalog.clear_japanese_text_cache()
        catalog = AliasCatalog()
        warnings = catalog.warnings
        if warnings:
            joined = "; ".join(warnings)
            self._append_log("warn", f"Aliases reloaded with warnings: {joined}")
            if hasattr(self, "_set_metadata_alias_banner"):
                self._set_metadata_alias_banner(f"Alias reload warning: {joined}")
            if hasattr(self, "stage_var"):
                self.stage_var.set("Aliases reloaded with warnings (see Log).")
            messagebox.showwarning(
                "Alias Reload Warnings",
                f"Aliases were reloaded, but warnings were reported:\n\n{joined}",
                parent=self.root,
            )
        else:
            self._append_log(
                "success",
                "Reloaded packaged and user aliases cleanly without restarting.",
            )
            if hasattr(self, "_set_metadata_alias_banner"):
                self._set_metadata_alias_banner("")
            if hasattr(self, "stage_var"):
                self.stage_var.set("Aliases reloaded cleanly.")

    def _help_menu_tooltip_text(self, event: Any) -> str:
        """Explain each Help-menu command when the user hovers over its row."""
        try:
            index = self.help_menu.index(f"@{event.x},{event.y}")
            if self.help_menu.type(index) != "command":
                return ""
            label = str(self.help_menu.entrycget(index, "label") or "")
        except (tk.TclError, AttributeError, TypeError, ValueError):
            return ""
        descriptions = {
            "Quick Guide": "Open the beginner guide covering Delta Update, Quick Target Presets, download filters, conversion, metadata, and the main workflows. You can also press F1.",
            "About Kyouka Asset Explorer": "Show the application version, project identity, credits, and project links.",
            "Support the Author...": "Open the optional support dialog. This does not unlock or change application features.",
            "Project Repository": "Open the public GitHub repository containing source code, releases, documentation, and development history.",
            "Report an Issue": "Open the GitHub issue tracker to report a reproducible bug or request a feature. Include steps, expected behavior, actual behavior, and relevant logs.",
        }
        return descriptions.get(label, "")

    @staticmethod
    def _open_external_url(url: str) -> None:
        try:
            webbrowser.open(url, new=2)
        except Exception:
            pass

    def _open_project_repository(self) -> None:
        self._open_external_url("https://github.com/ImaterialC/Kyouka-Asset-Explorer-Beta")

    def _open_issue_tracker(self) -> None:
        self._open_external_url("https://github.com/ImaterialC/Kyouka-Asset-Explorer-Beta/issues")

    def _show_support(self, parent: tk.Misc | None = None) -> None:
        """Open one support dialog and keep it above the window that requested it."""
        if self._support_dialog is not None:
            try:
                if self._support_dialog.window.winfo_exists():
                    self._support_dialog.window.lift()
                    self._support_dialog.window.focus_force()
                    return
            except tk.TclError:
                pass
            self._support_dialog = None
        self._support_dialog = SupportAuthorDialog(parent or self.root)

    def _show_help(self) -> None:
        """Show a clean, scrollable guide without a selectable text overlay."""
        win = tk.Toplevel(self.root)
        win.after_idle(lambda window=win: self._install_control_tooltips(window))
        win.title("Kyouka Asset Explorer Beta — Quick Guide")
        win.geometry("740x620")
        win.minsize(560, 440)
        win.configure(bg=COLORS["bg"])
        win.transient(self.root)

        outer = ttk.Frame(win, style="Card.TFrame", padding=18)
        outer.pack(fill="both", expand=True, padx=12, pady=12)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)

        header = ttk.Frame(outer, style="Card.TFrame")
        header.grid(row=0, column=0, sticky="ew")
        ttk.Label(header, text="Quick Guide", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="A practical overview of the main tools and their workflows.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(4, 0))

        content_frame = tk.Frame(outer, bg=COLORS["surface"], highlightthickness=0, bd=0)
        content_frame.grid(row=1, column=0, sticky="nsew", pady=(14, 12))
        content_frame.columnconfigure(0, weight=1)
        content_frame.rowconfigure(0, weight=1)

        canvas = tk.Canvas(
            content_frame,
            bg=COLORS["surface"],
            highlightthickness=0,
            bd=0,
            relief="flat",
        )
        scrollbar = ttk.Scrollbar(content_frame, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        inner = tk.Frame(canvas, bg=COLORS["surface"], padx=14, pady=12)
        inner_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        descriptions: list[tk.Label] = []

        sections = (
            (
                "I want Story / Dialogue data",
                "1. Open Download and choose Story / Dialog Visual Novel.\n"
                "2. Double-click the preset to verify it against the current TruthVersion.\n"
                "3. Preview Targets and check the listed bundles.\n"
                "4. Enable Storydata (.json) conversion in Download Options.\n"
                "5. Start Download.",
            ),
            (
                "I want Story / Bond CG",
                "1. Choose Story & Bond CG Illustrations.\n"
                "2. Verify the live matches.\n"
                "3. Preview and check the actual still filenames.\n"
                "4. Start Download after reviewing the targets.",
            ),
            (
                "I want Character 3★ / 6★ artwork",
                "1. Open Manifests and load the current manifests.\n"
                "2. Inspect Unit-related manifests and search for still artwork.\n"
                "3. Check the original CDN path and filename.\n"
                "4. Double-click a unique entry to send its exact CDN root to Download.\n"
                "5. Preview before downloading. Coverage of every Unit/rarity is not guaranteed by the general still preset.",
            ),
            (
                "I want new / changed content",
                "1. Select Delta Update and choose All, Event-linked, or Unit-linked.\n"
                "2. Click Run Delta Update to compare snapshots.\n"
                "3. Review the complete target list and uncheck anything you do not want.\n"
                "4. Click Download Selected and confirm the final estimate.\n"
                "Unselected or failed CDN targets remain pending. A first run may only establish the baseline.",
            ),
            (
                "I want to inspect or download a manifest",
                "1. Open Manifests and select a manifest.\n"
                "2. Click Inspect Manifest to see original CDN paths and local output paths.\n"
                "3. Double-click a unique entry to prepare its exact target.\n"
                "4. Preview the target, then Start Download. The handoff never starts a download by itself.",
            ),
            (
                "Other tools",
                "Local Converter processes files already on your computer. Metadata searches the selected Master DB. "
                "Failed lists retryable failures. Settings controls output paths, download behavior, converters, and worker counts.",
            ),
            (
                "Need more detail?",
                "Use the project README and technical guides for full documentation. Hover any control for a short tooltip. "
                "Press F1 to reopen this guide.",
            ),
        )

        for heading, description in sections:
            title_label = tk.Label(
                inner,
                text=heading,
                anchor="w",
                justify="left",
                font=("Segoe UI", 10, "bold"),
                fg=COLORS["text"],
                bg=COLORS["surface"],
                bd=0,
                highlightthickness=0,
                padx=0,
                pady=5,
            )
            title_label.pack(fill="x", anchor="w")
            body_label = tk.Label(
                inner,
                text=description,
                anchor="w",
                justify="left",
                font=("Segoe UI", 10),
                fg=COLORS["text"],
                bg=COLORS["surface"],
                bd=0,
                highlightthickness=0,
                padx=0,
                pady=0,
            )
            body_label.pack(fill="x", anchor="w", pady=(0, 8))
            descriptions.append(body_label)

        def _resize_content(event: tk.Event) -> None:
            canvas.itemconfigure(inner_id, width=event.width)
            wrap = max(300, event.width - 30)
            for label in descriptions:
                label.configure(wraplength=wrap)

        def _update_scroll_region(_event: tk.Event) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _on_mousewheel(event: tk.Event) -> None:
            delta = getattr(event, "delta", 0)
            if delta:
                canvas.yview_scroll(int(-delta / 120), "units")

        canvas.bind("<Configure>", _resize_content)
        inner.bind("<Configure>", _update_scroll_region)
        canvas.bind("<MouseWheel>", _on_mousewheel)
        canvas.bind("<Button-4>", lambda _event: canvas.yview_scroll(-1, "units"))
        canvas.bind("<Button-5>", lambda _event: canvas.yview_scroll(1, "units"))

        footer = ttk.Frame(outer, style="Card.TFrame")
        footer.grid(row=2, column=0, sticky="e")
        ttk.Button(footer, text="Close", command=win.destroy).pack(side="right")

        win.bind("<Escape>", lambda _event: win.destroy())
        win.update_idletasks()
        width, height = win.winfo_width(), win.winfo_height()
        x = max(0, self.root.winfo_rootx() + (self.root.winfo_width() - width) // 2)
        y = max(0, self.root.winfo_rooty() + (self.root.winfo_height() - height) // 2)
        win.geometry(f"+{x}+{y}")

    def _show_about(self) -> None:
        """Show application identity, credits, and the two primary actions."""
        win = tk.Toplevel(self.root)
        win.after_idle(lambda window=win: self._install_control_tooltips(window))
        win.title("About Kyouka Asset Explorer")
        win.geometry("560x390")
        win.minsize(500, 360)
        win.configure(bg=COLORS["bg"])
        win.resizable(False, False)
        win.transient(self.root)

        body = ttk.Frame(win, style="Card.TFrame", padding=(28, 24))
        body.pack(fill="both", expand=True, padx=12, pady=12)

        ttk.Label(
            body,
            text="Kyouka Asset Explorer Beta",
            style="Title.TLabel",
        ).pack(anchor="center", pady=(6, 4))
        ttk.Label(
            body,
            text=f"Version {__version__}",
            style="Section.TLabel",
        ).pack(anchor="center")
        ttk.Label(
            body,
            text="Princess Connect! Re:Dive Asset Explorer",
            style="Muted.TLabel",
        ).pack(anchor="center", pady=(6, 18))

        ttk.Separator(body, orient="horizontal").pack(fill="x", pady=(0, 16))
        ttk.Label(
            body,
            text=(
                "A community-built desktop utility for exploring, downloading, "
                "extracting, and converting game assets."
            ),
            style="Card.TLabel",
            wraplength=460,
            justify="center",
        ).pack(anchor="center", pady=(0, 12))
        ttk.Label(
            body,
            text="Created by ImaterialC",
            style="Section.TLabel",
        ).pack(anchor="center", pady=(0, 4))
        ttk.Label(
            body,
            text="Not affiliated with or endorsed by Cygames.",
            style="Muted.TLabel",
        ).pack(anchor="center", pady=(0, 18))

        actions = ttk.Frame(body, style="Card.TFrame")
        actions.pack(fill="x", pady=(0, 12))
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        ttk.Button(
            actions,
            text="Project Repository",
            command=self._open_project_repository,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))
        ttk.Button(
            actions,
            text="Support the Author",
            style="Primary.TButton",
            command=lambda: self._show_support(win),
        ).grid(row=0, column=1, sticky="ew", padx=(6, 0))

        ttk.Button(body, text="Close", command=win.destroy).pack(anchor="center")
        win.bind("<Escape>", lambda _event: win.destroy())

        win.update_idletasks()
        width, height = win.winfo_width(), win.winfo_height()
        x = max(0, self.root.winfo_rootx() + (self.root.winfo_width() - width) // 2)
        y = max(0, self.root.winfo_rooty() + (self.root.winfo_height() - height) // 2)
        win.geometry(f"+{x}+{y}")

    # ------------------------------------------------------------------
    # Styling
    # ------------------------------------------------------------------
    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        base_font = ("Segoe UI", 10) if sys.platform == "win32" else ("Helvetica", 10)
        bold_font = (base_font[0], 10, "bold")
        title_font = (base_font[0], 13, "bold")

        style.configure(".", background=COLORS["bg"], foreground=COLORS["text"], font=base_font)
        style.configure("TFrame", background=COLORS["bg"])
        style.configure("Card.TFrame", background=COLORS["surface"], relief="flat")
        style.configure("TLabel", background=COLORS["bg"], foreground=COLORS["text"])
        style.configure("Card.TLabel", background=COLORS["surface"], foreground=COLORS["text"])
        style.configure("Muted.TLabel", background=COLORS["surface"], foreground=COLORS["muted"])
        style.configure("MutedBg.TLabel", background=COLORS["bg"], foreground=COLORS["muted"])
        style.configure("Title.TLabel", background=COLORS["surface"], foreground=COLORS["text"], font=title_font)
        style.configure("Section.TLabel", background=COLORS["surface"], foreground=COLORS["text"], font=bold_font)

        style.configure("TLabelframe", background=COLORS["surface"], foreground=COLORS["text"], bordercolor=COLORS["border"])
        style.configure("TLabelframe.Label", background=COLORS["surface"], foreground=COLORS["text"], font=bold_font)

        style.configure(
            "TNotebook",
            background=COLORS["bg"],
            borderwidth=0,
            tabmargins=(6, 4, 6, 0),
        )
        style.configure("Main.TNotebook", background=COLORS["bg"], borderwidth=0, tabmargins=(6, 4, 6, 0))
        style.configure("Main.TNotebook.Tab", width=11, padding=(8, 4), font=base_font)
        style.map(
            "Main.TNotebook.Tab",
            background=[("selected", COLORS["surface"]), ("active", COLORS["surface_alt"])],
            foreground=[("selected", COLORS["accent"]), ("active", COLORS["text"])],
            font=[("selected", bold_font), ("!selected", base_font)],
        )
        style.configure("Section.TNotebook", background=COLORS["bg"], borderwidth=0, tabmargins=(4, 3, 4, 0))
        style.configure("Section.TNotebook.Tab", width=18, padding=(7, 4), font=base_font)
        style.map(
            "Section.TNotebook.Tab",
            background=[("selected", COLORS["surface"]), ("active", COLORS["surface_alt"])],
            foreground=[("selected", COLORS["accent"]), ("active", COLORS["text"])],
            font=[("selected", bold_font), ("!selected", base_font)],
        )
        style.configure(
            "TNotebook.Tab",
            background=COLORS["surface_alt"],
            foreground=COLORS["muted"],
            padding=(7, 3),
            font=base_font,
            borderwidth=0,
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", COLORS["surface"]), ("active", COLORS["surface_alt"])],
            foreground=[("selected", COLORS["accent"]), ("active", COLORS["text"])],
            padding=[("selected", (8, 4)), ("!selected", (7, 3))],
            font=[("selected", bold_font), ("!selected", base_font)],
        )

        style.configure(
            "TButton",
            background=COLORS["surface_alt"],
            foreground=COLORS["text"],
            padding=(9, 4),
            borderwidth=0,
            font=bold_font,
        )
        style.map(
            "TButton",
            background=[("active", COLORS["border"]), ("disabled", COLORS["border"])],
            foreground=[("disabled", COLORS["muted"])],
        )
        style.configure(
            "Compact.TButton",
            padding=(7, 2),
            borderwidth=0,
            font=("Segoe UI", 8, "bold"),
        )

        style.configure(
            "Primary.TButton",
            background=COLORS["accent"],
            foreground="#ffffff",
            padding=(10, 5),
            borderwidth=0,
            font=bold_font,
        )
        style.map(
            "Primary.TButton",
            background=[("active", COLORS["accent_hover"]), ("disabled", "#D8CDE9")],
            foreground=[("disabled", COLORS["muted"])],
        )

        style.configure(
            "Danger.TButton",
            background=COLORS["danger"],
            foreground="#ffffff",
            padding=(12, 7),
            borderwidth=0,
            font=bold_font,
        )
        style.map(
            "Danger.TButton",
            background=[("active", COLORS["danger_hover"]), ("disabled", "#EAD1D9")],
            foreground=[("disabled", "#94a3b8")],
        )

        style.configure(
            "TCheckbutton",
            background=COLORS["surface"],
            foreground=COLORS["text"],
        )
        style.map(
            "TCheckbutton",
            background=[("active", COLORS["surface"])],
            foreground=[("disabled", COLORS["muted"])],
        )

        style.configure(
            "TEntry",
            fieldbackground=COLORS["input_bg"],
            foreground=COLORS["text"],
            insertcolor=COLORS["text"],
            bordercolor=COLORS["border"],
            padding=5,
        )
        style.configure(
            "TCombobox",
            fieldbackground=COLORS["input_bg"],
            background=COLORS["surface_alt"],
            foreground=COLORS["text"],
            arrowcolor=COLORS["text"],
            bordercolor=COLORS["border"],
            padding=4,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", COLORS["input_bg"])],
            foreground=[("readonly", COLORS["text"])],
        )
        style.configure(
            "TSpinbox",
            fieldbackground=COLORS["input_bg"],
            foreground=COLORS["text"],
            arrowcolor=COLORS["text"],
            bordercolor=COLORS["border"],
            padding=4,
        )

        style.configure(
            "Treeview",
            background=COLORS["input_bg"],
            foreground=COLORS["text"],
            fieldbackground=COLORS["input_bg"],
            bordercolor=COLORS["border"],
            rowheight=26,
        )
        style.configure(
            "Treeview.Heading",
            background=COLORS["surface_alt"],
            foreground=COLORS["text"],
            font=bold_font,
            relief="flat",
        )
        style.map(
            "Treeview",
            background=[("selected", COLORS["accent"])],
            foreground=[("selected", "#ffffff")],
        )

        style.configure(
            "Horizontal.TProgressbar",
            troughcolor=COLORS["input_bg"],
            background=COLORS["accent"],
            bordercolor=COLORS["border"],
            thickness=12,
        )

    # ------------------------------------------------------------------
    # Top-level Layout
    # ------------------------------------------------------------------
    def _build_layout(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)
        self.root.rowconfigure(2, weight=0)
        self.version_var = tk.StringVar(value="-")
        self.master_db_status_var = tk.StringVar(value="Checking local Master DB state...")

        header = ttk.Frame(self.root, style="Card.TFrame", padding=(12, 5))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(1, weight=1)
        title_box = ttk.Frame(header, style="Card.TFrame")
        title_box.grid(row=0, column=0, sticky="w")
        ttk.Label(title_box, text="Kyouka Asset Explorer Beta", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            title_box,
            text="Explore, download, extract, and convert Princess Connect! Re:Dive assets",
            style="Muted.TLabel",
        ).pack(anchor="w")
        right_box = ttk.Frame(header, style="Card.TFrame")
        right_box.grid(row=0, column=2, sticky="e")
        badge_row = ttk.Frame(right_box, style="Card.TFrame")
        badge_row.pack(anchor="e")
        self.master_db_info_label = tk.Label(
            badge_row, text="Master DB: Checking… ⓘ", padx=8, pady=2,
            font=("Segoe UI", 8, "bold"), cursor="hand2",
            bg="#E8EAF7", fg=COLORS["accent"],
        )
        self.master_db_info_label.pack(side="left", padx=3)
        self.master_db_info_label.bind(
            "<Button-1>", lambda _event: self._start_master_db_update()
        )
        self._master_db_tooltip = HoverTooltip(
            self.master_db_info_label,
            lambda _event: self.master_db_status_var.get(),
            delay_ms=90,
        )
        self.badge_unity = tk.Label(
            badge_row, text="UnityPy", padx=8, pady=2, font=("Segoe UI", 8, "bold")
        )
        self.badge_unity.pack(side="left", padx=3)
        self.badge_vgm = tk.Label(
            badge_row, text="Audio codec", padx=8, pady=2, font=("Segoe UI", 8, "bold")
        )
        self.badge_vgm.pack(side="left", padx=3)
        self.badge_vgm.configure(cursor="hand2")
        self.badge_vgm.bind("<Button-1>", lambda _event: self._open_vgmstream_repository())
        self.badge_usm = tk.Label(
            badge_row, text="Video codec", padx=8, pady=2, font=("Segoe UI", 8, "bold")
        )
        self.badge_usm.pack(side="left", padx=3)
        self.badge_usm.configure(cursor="hand2")
        self.badge_usm.bind("<Button-1>", lambda _event: self._open_usmtoolkit_repository())
        HoverTooltip(
            self.badge_unity,
            lambda _event: (
                "UnityPy reads and inspects Unity AssetBundle (.unity3d) containers. It is required for "
                "Unity object parsing and extraction; raw downloads do not require it."
            ),
            delay_ms=90,
        )
        HoverTooltip(
            self.badge_vgm,
            lambda _event: (
                "Audio conversion backend: vgmstream / vgmstream-cli. It decodes supported game audio such as "
                ".awb files. Click this indicator to open the upstream project."
            ),
            delay_ms=90,
        )
        HoverTooltip(
            self.badge_usm,
            lambda _event: (
                "Video conversion backend: UsmToolkit. It processes supported .usm game video containers. "
                "Click this indicator to open the upstream project."
            ),
            delay_ms=90,
        ) 

        version_action_row = ttk.Frame(right_box, style="Card.TFrame")
        version_action_row.pack(anchor="e", pady=(3, 0))
        ttk.Label(
            version_action_row, text="TruthVersion:", style="Muted.TLabel"
        ).pack(side="left")
        self.version_info_label = ttk.Label(
            version_action_row, textvariable=self.version_var,
            style="Section.TLabel", cursor="hand2",
        )
        self.version_info_label.pack(side="left", padx=(5, 10))
        self.version_info_label.bind(
            "<Double-Button-1>",
            lambda _event: self._start_version_detection(silent_if_cached=False),
        )
        HoverTooltip(
            self.version_info_label,
            lambda _event: (
                "TruthVersion identifies the current game data/CDN release used to resolve manifests. "
                "It is separate from the Kyouka application version shown in the window title. "
                "The app checks the latest TruthVersion during launch; double-click this value to check again."
            ),
            delay_ms=90,
        )
        self.btn_open_output_folder = ttk.Button(
            version_action_row, text="Open Folder", style="Compact.TButton",
            command=self._open_output_folder,
        )
        self.btn_open_output_folder.pack(side="left")
        HoverTooltip(
            self.btn_open_output_folder,
            lambda _event: "Open the selected output folder containing downloaded raw assets and converted files.",
            delay_ms=90,
        )


        workspace = ttk.Frame(self.root)
        workspace.grid(row=1, column=0, sticky="nsew", padx=10, pady=(8, 6))
        workspace.columnconfigure(0, weight=1)
        workspace.rowconfigure(0, weight=1)
        self.notebook = ttk.Notebook(workspace, style="Main.TNotebook")
        self.notebook.grid(row=0, column=0, sticky="nsew")
        self._build_tab_download()
        self._build_tab_manifests()
        self._build_tab_local_converter()
        self._build_tab_glossary()
        self._build_tab_retry()
        self._build_tab_spine()
        self._build_tab_settings()
        self._build_tab_metadata()
        self._build_tab_log()

        footer = ttk.Frame(self.root, style="Card.TFrame", padding=(10, 4))
        footer.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 8))
        footer.columnconfigure(0, weight=1)
        status_row = ttk.Frame(footer, style="Card.TFrame")
        status_row.grid(row=0, column=0, sticky="ew")
        status_row.columnconfigure(0, weight=1)
        self.stage_var = tk.StringVar(value="Ready.")
        ttk.Label(status_row, textvariable=self.stage_var, style="Section.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        self.stats_var = tk.StringVar(value="DL: 0  |  SKIP: 0  |  FAIL: 0  |  CONV: 0")
        ttk.Label(status_row, textvariable=self.stats_var, style="Muted.TLabel").grid(
            row=0, column=1, sticky="e", padx=(10, 0)
        )
        progress_row = ttk.Frame(footer, style="Card.TFrame")
        progress_row.grid(row=1, column=0, sticky="ew", pady=(3, 0))
        progress_row.columnconfigure(0, weight=1)
        self.progress_bar = ttk.Progressbar(progress_row, mode="determinate", maximum=100)
        self.progress_bar.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.progress_pct_var = tk.StringVar(value="0.00%")
        ttk.Label(
            progress_row, textvariable=self.progress_pct_var,
            style="Card.TLabel", width=8, anchor="e",
        ).grid(row=0, column=1, padx=(0, 6))
        self.btn_cancel = ttk.Button(
            progress_row, text="Cancel", style="Danger.TButton",
            command=self._request_cancel, state="disabled",
        )
        self.btn_cancel.grid(row=0, column=2)


    def _build_tab_log(self) -> None:
        """Create a dedicated activity workspace without reducing other tabs."""
        self.log_tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(self.log_tab, text="Log")
        self.log_tab.columnconfigure(0, weight=1)
        self.log_tab.rowconfigure(1, weight=1)

        toolbar = ttk.Frame(self.log_tab, style="Card.TFrame", padding=(6, 4))
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(toolbar, text="Session activity", style="Section.TLabel").pack(side="left")
        tools = ttk.Frame(toolbar, style="Card.TFrame")
        tools.pack(side="right")
        self.btn_clear_log = ttk.Button(tools, text="⌫", width=3, command=self._clear_log)
        self.btn_clear_log.pack(side="left", padx=(0, 4))
        self.btn_save_log = ttk.Button(tools, text="⇩", width=3, command=self._save_log)
        self.btn_save_log.pack(side="left")
        HoverTooltip(
            self.btn_clear_log,
            lambda _event: (
                "Clear the visible activity history. This does not delete downloaded files "
                "or failure records. Clearing is disabled while a task is running so its live output cannot be lost."
            ),
            delay_ms=90,
        )
        HoverTooltip(
            self.btn_save_log,
            lambda _event: (
                "Save the session activity history to a UTF-8 text file. This remains available "
                "while downloads, parsing, or conversion are running."
            ),
            delay_ms=90,
        )

        log_frame = ttk.Frame(self.log_tab, style="Card.TFrame")
        log_frame.grid(row=1, column=0, sticky="nsew")
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        mono_font = ("Consolas", 9) if sys.platform == "win32" else ("Monospace", 9)
        self.log_text = tk.Text(
            log_frame,
            height=8,
            bg=COLORS["input_bg"],
            fg=COLORS["text"],
            insertbackground=COLORS["text"],
            relief="flat",
            wrap="word",
            font=mono_font,
            state="disabled",
        )
        log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_scroll.grid(row=0, column=1, sticky="ns")
        self.log_text.tag_configure("info", foreground=COLORS["text"])
        self.log_text.tag_configure("success", foreground=COLORS["success"])
        self.log_text.tag_configure("skip", foreground=COLORS["muted"])
        self.log_text.tag_configure("warn", foreground=COLORS["gold"])
        self.log_text.tag_configure("error", foreground=COLORS["danger"])

    # ------------------------------------------------------------------
    # Tab 1: Quick Download & Presets
    # ------------------------------------------------------------------
    def _build_tab_download(self) -> None:
        """Build a compact download workspace with persistent primary actions."""
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="Download")
        self.download_tab = tab
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(0, weight=1)
        targets_tab = ttk.Frame(tab, padding=6)
        targets_tab.grid(row=0, column=0, sticky="nsew")
        self.targets_tab = targets_tab
        preview_tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(preview_tab, text="Preview")
        self.preview_tab = preview_tab

        # --------------------------------------------------------------
        # 1. Targets & Filters
        # --------------------------------------------------------------
        targets_tab.columnconfigure(0, weight=5)
        targets_tab.columnconfigure(1, weight=6)
        targets_tab.rowconfigure(0, weight=1)

        left = ttk.LabelFrame(
            targets_tab, text="Quick Target Presets — instant shortcuts", padding=6
        )
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)

        self.preset_tree = ttk.Treeview(
            left,
            columns=("cdn", "label"),
            show="headings",
            selectmode="browse",
        )
        self.preset_tree.heading("cdn", text="CDN Path")
        self.preset_tree.heading("label", text="Target Category")
        self.preset_tree.column("cdn", width=66, minwidth=58, anchor="center", stretch=False)
        self.preset_tree.column("label", width=235, minwidth=155, anchor="w", stretch=True)
        p_scroll = ttk.Scrollbar(
            left, orient="vertical", command=self.preset_tree.yview
        )
        self.preset_tree.configure(yscrollcommand=p_scroll.set)
        self.preset_tree.grid(row=0, column=0, sticky="nsew")
        p_scroll.grid(row=0, column=1, sticky="ns")

        self.preset_tree.tag_configure(
            "special_delta", background="#F4ECDC", foreground=COLORS["navy"]
        )
        self.preset_tree.tag_configure(
            "special_cdb", background="#E6EFFA", foreground=COLORS["navy"]
        )
        self.preset_tree.tag_configure(
            "saved_recipe", background=COLORS["surface_alt"], foreground=COLORS["text"]
        )
        self.preset_tree.tag_configure(
            "common_preset", background=COLORS["input_bg"], foreground=COLORS["text"]
        )

        for idx, preset in enumerate(self._preset_entries):
            self.preset_tree.insert(
                "", "end", iid=str(idx),
                values=(preset.get("cdn", "CUSTOM"), preset.get("label", "Saved preset")),
                tags=(_preset_tree_tag(preset),),
            )
        self.preset_tree.bind("<<TreeviewSelect>>", self._on_preset_selected)
        self.preset_tree.bind("<Double-1>", self._on_preset_double_click)
        self._preset_tooltip = HoverTooltip(
            self.preset_tree, self._preset_tooltip_text, delay_ms=90
        )

        self.preset_desc_var = tk.StringVar(
            value=(
                "Delta Update is first: compare current CDN and Master DB changes. "
                "Other presets are one-click shortcuts; saved presets remember your own recipe."
            )
        )
        preset_actions = ttk.Frame(left)
        preset_actions.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(5, 0))
        for column in range(2):
            preset_actions.columnconfigure(column, weight=1)
        self.btn_save_preset = ttk.Button(
            preset_actions, text="Save Preset…", command=self._save_current_preset
        )
        self.btn_save_preset.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.btn_delete_preset = ttk.Button(
            preset_actions, text="Delete Preset", command=self._delete_selected_preset,
            state="disabled",
        )
        self.btn_delete_preset.grid(row=0, column=1, sticky="ew", padx=(4, 0))

        right_host = ttk.Frame(targets_tab)
        right_host.grid(row=0, column=1, sticky="nsew")
        right_host.columnconfigure(0, weight=1)
        right_host.rowconfigure(0, weight=1)
        right_canvas = tk.Canvas(
            right_host, background=COLORS["bg"], highlightthickness=0, borderwidth=0
        )
        right_canvas.grid(row=0, column=0, sticky="nsew")
        right_scroll = ttk.Scrollbar(
            right_host, orient="vertical", command=right_canvas.yview
        )
        right_canvas.configure(yscrollcommand=right_scroll.set)
        right = ttk.Frame(right_canvas)
        right_window = right_canvas.create_window((0, 0), window=right, anchor="nw")

        def _sync_right_filter_scroll(_event: Any = None) -> None:
            try:
                if not right_canvas.winfo_exists() or not right.winfo_exists():
                    return
                bbox = right_canvas.bbox("all")
                if bbox is not None:
                    right_canvas.configure(scrollregion=bbox)
                needs_scroll = right.winfo_reqheight() > right_canvas.winfo_height() + 2
                if needs_scroll and not right_scroll.winfo_ismapped():
                    right_scroll.grid(row=0, column=1, sticky="ns")
                elif not needs_scroll and right_scroll.winfo_ismapped():
                    right_scroll.grid_remove()
            except tk.TclError:
                return

        def _resize_right_filter_content(event: Any) -> None:
            try:
                if not right_canvas.winfo_exists():
                    return
                right_canvas.itemconfigure(right_window, width=max(1, event.width))
                right_canvas.after_idle(_sync_right_filter_scroll)
            except tk.TclError:
                return

        right.bind("<Configure>", _sync_right_filter_scroll)
        right_canvas.bind("<Configure>", _resize_right_filter_content)
        self.download_filter_canvas = right_canvas
        self.download_filter_scrollbar = right_scroll
        self._sync_right_filter_scroll_fn = _sync_right_filter_scroll
        right_canvas.after_idle(_sync_right_filter_scroll)

        bundle_content_options = {
            BundleContentProfile.label(profile): profile
            for profile in BundleContentProfile.choices()
        }
        panel = build_download_right_panel(
            right,
            colors=COLORS,
            cdn_path_choices=CDN_PATH_CHOICES,
            bundle_content_options=bundle_content_options,
            initial_filter_scope=describe_filter_scope("story"),
            initial_mode=DownloadMode.SKIP.value,
            on_manual_filter_edit=self._on_manual_filter_edit,
            on_validate_filters=self._validate_filters_live,
            on_content_profile_changed=self._on_asset_content_profile_changed,
            on_quick_mode_changed=self._on_quick_mode_changed,
            on_quick_conv_toggled=self._on_quick_conv_toggled,
            on_push_quick_settings=self._push_quick_settings,
            on_run_delta=self._start_delta_update,
            on_run_cdb_local=self._start_cdb_local_action,
            bind_tooltip=lambda widget, provider: HoverTooltip(widget, provider, delay_ms=90),
        )
        self._download_right_panel: DownloadRightPanelWidgets = panel

        self.delta_scope_var = panel.delta_scope_var
        self.delta_scope_combo = panel.delta_scope_combo
        self.delta_include_media_var = panel.delta_include_media_var
        self.delta_include_media_check = panel.delta_include_media_check
        self.btn_run_delta = panel.btn_run_delta

        self.cdb_mode_combo = panel.cdb_mode_combo
        self.cdb_decode_sqlite_var = panel.cdb_decode_sqlite_var
        self.cdb_output_sqlite_var = panel.cdb_output_sqlite_var
        self.cdb_export_nonstory_var = panel.cdb_export_nonstory_var
        self.cdb_category_vars = panel.cdb_category_vars
        self.cdb_export_format_var = panel.cdb_export_format_var
        self.cdb_export_dir_var = panel.cdb_export_dir_var
        self.cdb_skip_signature_var = panel.cdb_skip_signature_var
        self.cdb_overwrite_var = panel.cdb_overwrite_var
        self.cdb_cert_path_var = panel.cdb_cert_path_var
        self.cdb_tally_path_var = panel.cdb_tally_path_var
        self.cdb_local_input_var = panel.cdb_local_input_var
        self.btn_cdb_local_run = panel.btn_cdb_local_run

        self.manifest_filter_var = panel.manifest_filter_var
        self.bundle_filter_var = panel.bundle_filter_var
        self.file_filter_var = panel.file_filter_var
        self.except_filter_var = panel.except_filter_var
        self.literal_search_var = panel.literal_search_var
        self.filter_scope_var = panel.filter_scope_var
        self.regex_check = panel.regex_check
        self.filter_status_label = panel.filter_status_label
        self.cdn_path_display_var = panel.cdn_path_display_var
        self.cdn_path_combo = panel.cdn_path_combo
        self.manifest_filter_entry = panel.manifest_filter_entry
        self.bundle_filter_entry = panel.bundle_filter_entry
        self.file_filter_entry = panel.file_filter_entry
        self.except_filter_entry = panel.except_filter_entry
        self.asset_content_profile_var = panel.asset_content_profile_var
        self.asset_content_profile_options = panel.asset_content_profile_options
        self.asset_content_profile_combo = panel.asset_content_profile_combo
        self.skip_unindexed_content_var = panel.skip_unindexed_content_var
        self.skip_unindexed_content_check = panel.skip_unindexed_content_check
        self.quick_mode_var = panel.quick_mode_var
        self.quick_mode_combo = panel.quick_mode_combo
        self.quick_enable_conv_var = panel.quick_enable_conv_var
        self.quick_enable_conv_check = panel.quick_enable_conv_check
        self.quick_conv_img = panel.quick_conv_img
        self.quick_conv_story = panel.quick_conv_story
        self.quick_conv_text = panel.quick_conv_text
        self.quick_conv_spine = panel.quick_conv_spine
        self.quick_conv_audio = panel.quick_conv_audio
        self.quick_conv_video = panel.quick_conv_video
        self._quick_conv_checks = panel.quick_conv_checks

        self.manifest_filter_var.trace_add(
            "write", lambda *_: self._update_filter_scope_hint()
        )


        # --------------------------------------------------------------
        # 4. Preview
        # --------------------------------------------------------------
        preview_tab.columnconfigure(0, weight=1)
        preview_tab.rowconfigure(0, weight=1)
        preview_box = ttk.LabelFrame(
            preview_tab, text="Target Preview & Download Estimate", padding=10
        )
        preview_box.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        preview_box.columnconfigure(0, weight=1)
        preview_box.rowconfigure(1, weight=1)
        self.preview_summary_var = tk.StringVar(value="No preview generated.")
        ttk.Label(
            preview_box,
            textvariable=self.preview_summary_var,
            style="Section.TLabel",
            anchor="w",
        ).grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self.preview_tree = ttk.Treeview(
            preview_box,
            columns=("kind", "name", "path", "size"),
            show="headings",
            selectmode="browse",
        )
        for key, label, width, stretch in (
            ("kind", "Target Type", 175, False),
            ("name", "File Name", 260, True),
            ("path", "Resolved Local Path", 620, True),
            ("size", "Size", 100, False),
        ):
            self.preview_tree.heading(key, text=label)
            self.preview_tree.column(
                key,
                width=width,
                minwidth=80,
                anchor="e" if key == "size" else "w",
                stretch=stretch,
            )
        preview_y_scroll = ttk.Scrollbar(
            preview_box, orient="vertical", command=self.preview_tree.yview
        )
        preview_x_scroll = ttk.Scrollbar(
            preview_box, orient="horizontal", command=self.preview_tree.xview
        )
        self.preview_tree.configure(
            yscrollcommand=preview_y_scroll.set,
            xscrollcommand=preview_x_scroll.set,
        )
        self.preview_tree.grid(row=1, column=0, sticky="nsew")
        preview_y_scroll.grid(row=1, column=1, sticky="ns")
        preview_x_scroll.grid(row=2, column=0, sticky="ew")
        self._preview_tooltip = HoverTooltip(
            self.preview_tree,
            lambda _event: (
                "This table lists every target returned by the current preview. "
                "No sample-only or first-N truncation is applied."
            ),
            delay_ms=90,
        )

        # Persistent action bar: these controls never move into a subtab.
        action_bar = ttk.Frame(tab, style="Card.TFrame", padding=(10, 8))
        action_bar.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        action_bar.columnconfigure(0, weight=1)
        action_summary = ttk.Frame(action_bar, style="Card.TFrame")
        action_summary.grid(row=0, column=0, sticky="ew", padx=(0, 12))
        action_summary.columnconfigure(0, weight=1)
        self.action_target_summary_var = tk.StringVar(value="Targets: preparing filter summary...")
        self.action_preview_summary_var = tk.StringVar(
            value="Preview: not generated for the current filters."
        )
        ttk.Label(
            action_summary,
            textvariable=self.action_target_summary_var,
            style="Section.TLabel",
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(
            action_summary,
            textvariable=self.action_preview_summary_var,
            style="Muted.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(3, 0))
        action_buttons = ttk.Frame(action_bar, style="Card.TFrame")
        action_buttons.grid(row=0, column=1, sticky="e")
        self.btn_preview = ttk.Button(
            action_buttons,
            text="Preview Targets",
            command=self._start_preview,
        )
        self.btn_preview.grid(row=0, column=0, padx=(0, 8))
        self.btn_download = ttk.Button(
            action_buttons,
            text="Start Download",
            style="Primary.TButton",
            command=self._start_download,
        )
        self.btn_download.grid(row=0, column=1)
        self.btn_metadata_queue = ttk.Button(
            action_buttons,
            text="Download Metadata (0)",
            command=self._download_metadata_queue,
            state="disabled",
        )
        self.btn_metadata_queue.grid(row=0, column=2, padx=(8, 0))
        self.btn_clear_metadata_queue = ttk.Button(
            action_buttons,
            text="Clear",
            command=self._clear_metadata_queue,
            state="disabled",
        )
        self.btn_clear_metadata_queue.grid(row=0, column=3, padx=(4, 0))

        # Select the first preset so the initial capability panel matches Delta Update.
        self.preset_tree.selection_set("0")
        self._on_preset_selected()
        self._validate_filters_live()
        self._update_download_action_summary()

    # ------------------------------------------------------------------
    # Tab 2: Manifest Browser
    # ------------------------------------------------------------------
    def _build_tab_manifests(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Manifests")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)

        top = ttk.Frame(tab, style="Card.TFrame", padding=8)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        top.columnconfigure(3, weight=1)

        self.btn_load_manifests = ttk.Button(
            top,
            text="Load Manifests",
            style="Primary.TButton",
            command=lambda: self._start_load_manifests(force_refresh=False),
        )
        self.btn_load_manifests.grid(row=0, column=0, padx=(0, 6))
        self.btn_refresh_manifests = ttk.Button(
            top,
            text="Force Refresh",
            command=lambda: self._start_load_manifests(force_refresh=True),
        )
        self.btn_refresh_manifests.grid(row=0, column=1, padx=(0, 12))

        ttk.Label(top, text="Search:", style="Card.TLabel").grid(row=0, column=2, padx=(0, 6))
        self.manifest_search_var = tk.StringVar()
        self.manifest_search_var.trace_add("write", lambda *_: self._filter_manifest_tree())
        ttk.Entry(top, textvariable=self.manifest_search_var).grid(row=0, column=3, sticky="ew")

        self.manifest_count_var = tk.StringVar(value="Not loaded")
        ttk.Label(top, textvariable=self.manifest_count_var, style="Muted.TLabel").grid(
            row=0, column=4, padx=(10, 0)
        )

        # Manifest Table
        table_frame = ttk.Frame(tab)
        table_frame.grid(row=1, column=0, sticky="nsew")
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)

        self.manifest_tree = ttk.Treeview(
            table_frame,
            columns=("name", "size", "desc"),
            show="headings",
            selectmode="extended",
        )
        self.manifest_tree.heading("name", text="CDN Manifest")
        self.manifest_tree.heading("size", text="Manifest Size")
        self.manifest_tree.heading("desc", text="Category Description")
        self.manifest_tree.column("name", width=260, anchor="w")
        self.manifest_tree.column("size", width=120, anchor="e", stretch=False)
        self.manifest_tree.column("desc", width=520, anchor="w")

        m_scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.manifest_tree.yview)
        self.manifest_tree.configure(yscrollcommand=m_scroll.set)
        self.manifest_tree.grid(row=0, column=0, sticky="nsew")
        m_scroll.grid(row=0, column=1, sticky="ns")

        bottom = ttk.Frame(tab, style="Card.TFrame", padding=8)
        bottom.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.btn_inspect_manifest = ttk.Button(
            bottom, text="Inspect Manifest", command=self._inspect_selected_manifest
        )
        self.btn_inspect_manifest.pack(side="left", padx=(0, 8))
        ttk.Button(
            bottom,
            text="Send to Download Tab (Edit Filters)",
            command=self._send_manifest_to_download_tab,
        ).pack(side="left", padx=(0, 8))
        self.btn_dl_selected_manifest = ttk.Button(
            bottom,
            text="Download Selected Manifests",
            style="Primary.TButton",
            command=self._download_selected_manifests,
        )
        self.btn_dl_selected_manifest.pack(side="left")

    # ------------------------------------------------------------------
    # Tab 3: Local Offline Converter
    # ------------------------------------------------------------------
    def _build_tab_local_converter(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Converter")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)

        info = ttk.LabelFrame(
            tab,
            text="Convert existing raw files (.unity3d, .awb, .usm) locally without an internet connection",
            padding=10,
        )
        info.grid(row=0, column=0, sticky="ew")
        btn_bar = ttk.Frame(info, style="Card.TFrame")
        btn_bar.pack(fill="x")

        ttk.Button(btn_bar, text="Add Files...", command=self._add_local_files).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(btn_bar, text="Add Folder...", command=self._add_local_folder).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(btn_bar, text="Clear List", command=self._clear_local_files).pack(
            side="left"
        )

        # Selected files list
        list_frame = ttk.Frame(tab)
        list_frame.grid(row=1, column=0, sticky="nsew", pady=8)
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)

        self.local_listbox = tk.Listbox(
            list_frame,
            bg=COLORS["input_bg"],
            fg=COLORS["text"],
            selectbackground=COLORS["accent"],
            relief="flat",
        )
        l_scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.local_listbox.yview)
        self.local_listbox.configure(yscrollcommand=l_scroll.set)
        self.local_listbox.grid(row=0, column=0, sticky="nsew")
        l_scroll.grid(row=0, column=1, sticky="ns")

        # Options & Start
        opt = ttk.LabelFrame(tab, text="Local Conversion Options", padding=10)
        opt.grid(row=2, column=0, sticky="ew")
        opt.columnconfigure(1, weight=1)

        ttk.Label(opt, text="File Name Filter (optional):", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        self.local_filter_var = tk.StringVar()
        ttk.Entry(opt, textvariable=self.local_filter_var).grid(row=0, column=1, sticky="ew")

        self.local_overwrite_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            opt, text="Overwrite existing converted files", variable=self.local_overwrite_var
        ).grid(row=0, column=2, padx=(12, 0))

        chk_row = ttk.Frame(opt, style="Card.TFrame")
        chk_row.grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 8))
        self.local_img_var = tk.BooleanVar(value=True)
        self.local_story_var = tk.BooleanVar(value=True)
        self.local_text_var = tk.BooleanVar(value=True)
        self.local_spine_var = tk.BooleanVar(value=False)
        self.local_audio_var = tk.BooleanVar(value=True)
        self.local_video_var = tk.BooleanVar(value=False)
        for text, var in [
            ("Images (.png/.webp)", self.local_img_var),
            ("Storydata (.json)", self.local_story_var),
            ("TextAssets (.txt)", self.local_text_var),
            ("Spine (.cysp)", self.local_spine_var),
            ("Audio (.awb -> .wav)", self.local_audio_var),
            ("Video (.usm -> .mp4)", self.local_video_var),
        ]:
            ttk.Checkbutton(chk_row, text=text, variable=var).pack(side="left", padx=(0, 12))

        self.btn_run_local_convert = ttk.Button(
            opt,
            text="Start Offline Conversion",
            style="Primary.TButton",
            command=self._start_local_convert,
        )
        self.btn_run_local_convert.grid(row=2, column=0, sticky="w")

    # ------------------------------------------------------------------
    # Tab 4: Glossary & ID Decoder
    # ------------------------------------------------------------------
    def _build_tab_glossary(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Glossary")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)

        # Decoder Card
        dec = ttk.LabelFrame(
            tab,
            text="Instant Decoder: Asset Path / Codename / Story ID (7 digits) / Unit ID (6 digits)",
            padding=10,
        )
        dec.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        dec.columnconfigure(0, weight=1)

        in_row = ttk.Frame(dec, style="Card.TFrame")
        in_row.grid(row=0, column=0, sticky="ew")
        in_row.columnconfigure(0, weight=1)

        self.decode_input_var = tk.StringVar(value="a/storydata_storydata_5001001.unity3d")
        ent = ttk.Entry(in_row, textvariable=self.decode_input_var)
        ent.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ent.bind("<Return>", lambda _e: self._run_decoder())
        ttk.Button(in_row, text="Decode", style="Primary.TButton", command=self._run_decoder).grid(
            row=0, column=1
        )

        self.decode_output = tk.Text(
            dec,
            height=4,
            bg=COLORS["input_bg"],
            fg=COLORS["success"],
            relief="flat",
            wrap="word",
            state="disabled",
            font=("Consolas", 9) if sys.platform == "win32" else ("Monospace", 9),
        )
        self.decode_output.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        self._run_decoder()

        # Glossary Table Card
        gloss = ttk.LabelFrame(tab, text="CDN Folder & Cygames Developer Codename Glossary", padding=10)
        gloss.grid(row=1, column=0, sticky="nsew")
        gloss.columnconfigure(0, weight=1)
        gloss.rowconfigure(1, weight=1)

        search_row = ttk.Frame(gloss, style="Card.TFrame")
        search_row.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        search_row.columnconfigure(1, weight=1)
        ttk.Label(search_row, text="Search Terms:", style="Card.TLabel").grid(row=0, column=0, padx=(0, 8))
        self.gloss_search_var = tk.StringVar()
        self.gloss_search_var.trace_add(
            "write", lambda *_: self._populate_glossary_table(self.gloss_search_var.get())
        )
        ttk.Entry(search_row, textvariable=self.gloss_search_var).grid(row=0, column=1, sticky="ew")

        t_frame = ttk.Frame(gloss)
        t_frame.grid(row=1, column=0, sticky="nsew")
        t_frame.columnconfigure(0, weight=1)
        t_frame.rowconfigure(0, weight=1)

        self.gloss_tree = ttk.Treeview(
            t_frame,
            columns=("scope", "code", "meaning", "notes"),
            show="headings",
        )
        self.gloss_tree.heading("scope", text="Scope")
        self.gloss_tree.heading("code", text="Code / Prefix")
        self.gloss_tree.heading("meaning", text="Meaning")
        self.gloss_tree.heading("notes", text="Notes")
        self.gloss_tree.column("scope", width=100, anchor="center", stretch=False)
        self.gloss_tree.column("code", width=130, anchor="w", stretch=False)
        self.gloss_tree.column("meaning", width=250, anchor="w")
        self.gloss_tree.column("notes", width=440, anchor="w")

        g_scroll = ttk.Scrollbar(t_frame, orient="vertical", command=self.gloss_tree.yview)
        self.gloss_tree.configure(yscrollcommand=g_scroll.set)
        self.gloss_tree.grid(row=0, column=0, sticky="nsew")
        g_scroll.grid(row=0, column=1, sticky="ns")

    # ------------------------------------------------------------------
    # Tab 5: Retry Failed Downloads
    # ------------------------------------------------------------------
    def _build_tab_retry(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Failed")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)

        top = ttk.Frame(tab, style="Card.TFrame", padding=8)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 8))

        self.btn_retry_all = ttk.Button(
            top,
            text="Retry All Failed Files",
            style="Primary.TButton",
            command=self._start_retry_failed,
        )
        self.btn_retry_all.pack(side="left", padx=(0, 8))
        ttk.Button(top, text="Reload List", command=self._refresh_failed_table).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(top, text="Clear Failed List", command=self._clear_failed_list).pack(
            side="left"
        )
        self.failed_count_var = tk.StringVar(value="0 failed files")
        ttk.Label(top, textvariable=self.failed_count_var, style="Muted.TLabel").pack(side="right")

        t_frame = ttk.Frame(tab)
        t_frame.grid(row=1, column=0, sticky="nsew")
        t_frame.columnconfigure(0, weight=1)
        t_frame.rowconfigure(0, weight=1)

        self.failed_tree = ttk.Treeview(
            t_frame,
            columns=("name", "source", "kind", "stage", "size", "error"),
            show="headings",
        )
        self.failed_tree.heading("name", text="File Name")
        self.failed_tree.heading("source", text="Source")
        self.failed_tree.heading("kind", text="Type")
        self.failed_tree.heading("stage", text="Failed Stage")
        self.failed_tree.heading("size", text="Size")
        self.failed_tree.heading("error", text="Last Error")
        self.failed_tree.column("name", width=220, anchor="w")
        self.failed_tree.column("source", width=75, anchor="center", stretch=False)
        self.failed_tree.column("kind", width=105, anchor="center", stretch=False)
        self.failed_tree.column("stage", width=105, anchor="center", stretch=False)
        self.failed_tree.column("size", width=85, anchor="e", stretch=False)
        self.failed_tree.column("error", width=390, anchor="w")

        f_scroll = ttk.Scrollbar(t_frame, orient="vertical", command=self.failed_tree.yview)
        self.failed_tree.configure(yscrollcommand=f_scroll.set)
        self.failed_tree.grid(row=0, column=0, sticky="nsew")
        f_scroll.grid(row=0, column=1, sticky="ns")

    # ------------------------------------------------------------------
    # Tab 6: Spine .skel Builder
    # ------------------------------------------------------------------
    def _build_tab_spine(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Spine")
        tab.columnconfigure(0, weight=1)

        card = ttk.LabelFrame(
            tab,
            text="Build Spine2D (.cysp → .skel) animation files for chibi characters",
            padding=14,
        )
        card.grid(row=0, column=0, sticky="ew")
        card.columnconfigure(1, weight=1)

        ttk.Label(card, text="6-Digit Unit ID:", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 8), pady=4
        )
        self.spine_unit_var = tk.StringVar(value="100111")
        self.spine_unit_var.trace_add("write", lambda *_: self._update_spine_hint())
        ttk.Entry(card, textvariable=self.spine_unit_var, width=20).grid(
            row=0, column=1, sticky="w", pady=4
        )

        self.spine_hint_var = tk.StringVar()
        ttk.Label(card, textvariable=self.spine_hint_var, style="Muted.TLabel").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(2, 12)
        )
        self._update_spine_hint()

        steps = ttk.Frame(card, style="Card.TFrame")
        steps.grid(row=2, column=0, columnspan=2, sticky="w")

        self.btn_spine_deps = ttk.Button(
            steps,
            text="Step 1: Download Required Spine Assets (000000 + common + unit)",
            command=self._start_download_spine_deps,
        )
        self.btn_spine_deps.pack(side="left", padx=(0, 10))
        self.btn_spine_build = ttk.Button(
            steps,
            text="Step 2: Build .skel File",
            style="Primary.TButton",
            command=self._start_build_skel,
        )
        self.btn_spine_build.pack(side="left")

        ttk.Label(
            card,
            text=(
                "The complete deobfuscated master.db is checked and updated from Robo Ninon when the builder first needs it. "
                "It is stored beside the application, separate from the asset output folder, and validated before activation. "
                "The current .skel builder reads unit_data and unit_enemy_data. "
                "Output: a/spine/sdnormal/spine_<unit_id>/<unit_id>.skel."
            ),
            style="Muted.TLabel",
            wraplength=820,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(12, 0))

    # ------------------------------------------------------------------
    # Tab 7: Settings (kyouka_config.json)
    # ------------------------------------------------------------------
    def _build_tab_settings(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Settings")
        tab.columnconfigure(0, weight=1)
        tab.columnconfigure(1, weight=1)

        # Left: Paths & Stability
        left = ttk.LabelFrame(tab, text="Output Folder, External Tools & Stability", padding=10)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left.columnconfigure(1, weight=1)

        self.set_output_dir = tk.StringVar()
        self.set_vgm_path = tk.StringVar()
        self.set_usm_path = tk.StringVar()
        self.set_workers = tk.IntVar(value=self.settings.max_workers)
        self.set_convert_workers = tk.IntVar(value=self.settings.max_convert_workers)
        self.set_conn_timeout = tk.IntVar(value=15)
        self.set_read_timeout = tk.IntVar(value=45)
        self.set_retries = tk.IntVar(value=4)
        self.set_conv_timeout = tk.IntVar(value=180)
        self.set_version = tk.StringVar(value="auto")
        self.set_master_db_source = tk.StringVar(value="Robo Ninon")
        self.set_master_db_custom_url = tk.StringVar(value="")

        ttk.Label(left, text="Output Folder:", style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(left, textvariable=self.set_output_dir).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(left, text="Browse...", command=self._browse_output_dir).grid(row=0, column=2)

        ttk.Label(left, text="vgmstream-cli:", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(left, textvariable=self.set_vgm_path).grid(row=1, column=1, sticky="ew", padx=6)
        ttk.Button(left, text="Browse...", command=lambda: self._browse_exe(self.set_vgm_path, "vgmstream-cli")).grid(row=1, column=2)

        ttk.Label(left, text="UsmToolkit:", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(left, textvariable=self.set_usm_path).grid(row=2, column=1, sticky="ew", padx=6)
        ttk.Button(left, text="Browse...", command=lambda: self._browse_exe(self.set_usm_path, "UsmToolkit")).grid(row=2, column=2)

        effective_process_limit = min(MAX_CONVERSION_WORKERS, available_cpu_count())
        spin_rows = [
            ("Parallel Download Threads (1-12):", self.set_workers, 1, MAX_DOWNLOAD_WORKERS),
            (f"Parallel Conversion / Parse Processes (1-{effective_process_limit}; hard cap 8):", self.set_convert_workers, 1, effective_process_limit),
            ("Connect Timeout (seconds):", self.set_conn_timeout, 3, 120),
            ("Read Timeout (seconds):", self.set_read_timeout, 5, 300),
            ("Maximum Auto-Retries:", self.set_retries, 0, 10),
            ("Converter Timeout (seconds):", self.set_conv_timeout, 15, 900),
        ]
        for idx, (label, var, lo, hi) in enumerate(spin_rows, start=3):
            ttk.Label(left, text=label, style="Card.TLabel").grid(row=idx, column=0, sticky="w", pady=4)
            ttk.Spinbox(left, from_=lo, to=hi, textvariable=var, width=10).grid(
                row=idx, column=1, sticky="w", padx=6
            )

        ttk.Label(left, text="TruthVersion ('auto' / number):", style="Card.TLabel").grid(
            row=9, column=0, sticky="w", pady=4
        )
        ttk.Entry(left, textvariable=self.set_version, width=16).grid(row=9, column=1, sticky="w", padx=6)

        db_source_box = ttk.LabelFrame(left, text="Master DB Source", padding=(8, 5))
        db_source_box.grid(row=10, column=0, columnspan=3, sticky="ew", pady=(9, 0))
        db_source_box.columnconfigure(1, weight=1)
        ttk.Label(db_source_box, text="Provider:", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 8), pady=3
        )
        self.master_db_source_combo = ttk.Combobox(
            db_source_box, textvariable=self.set_master_db_source,
            values=("Robo Ninon", "Custom URL"), state="readonly", width=18,
        )
        self.master_db_source_combo.grid(row=0, column=1, sticky="w", pady=3)
        self.master_db_source_combo.bind(
            "<<ComboboxSelected>>", self._on_master_db_source_changed
        )
        HoverTooltip(
            self.master_db_source_combo,
            lambda _event: (
                "Choose which third-party provider supplies master.db. Robo Ninon is the built-in provider. "
                "Custom URL accepts a direct HTTPS download endpoint; it should expose useful HEAD metadata "
                "(a versioned filename, ETag, or Content-Length) and return a valid SQLite Master DB."
            ),
            delay_ms=90,
        )
        ttk.Label(db_source_box, text="Custom HTTPS URL:", style="Card.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, 8), pady=3
        )
        self.master_db_custom_url_entry = ttk.Entry(
            db_source_box, textvariable=self.set_master_db_custom_url
        )
        self.master_db_custom_url_entry.grid(
            row=1, column=1, columnspan=2, sticky="ew", pady=3
        )
        HoverTooltip(
            self.master_db_custom_url_entry,
            lambda _event: (
                "Enter a direct HTTPS URL that returns the database file itself, not a web page or repository landing page. "
                "The updater checks HEAD headers before downloading, then validates SQLite integrity and required schema."
            ),
            delay_ms=90,
        )
        self._on_master_db_source_changed()

        # Right: Default Conversion & Save
        right = ttk.LabelFrame(tab, text="Default Conversion & Format", padding=10)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(1, weight=1)

        self.set_mode = tk.StringVar(value=DownloadMode.SKIP.value)
        self.set_img_fmt = tk.StringVar(value=".png")
        self.set_enable_conv = tk.BooleanVar(value=False)
        self.set_conv_img = tk.BooleanVar(value=True)
        self.set_conv_story = tk.BooleanVar(value=True)
        self.set_conv_text = tk.BooleanVar(value=True)
        self.set_conv_spine = tk.BooleanVar(value=False)
        self.set_conv_audio = tk.BooleanVar(value=False)
        self.set_conv_video = tk.BooleanVar(value=False)

        ttk.Label(right, text="Existing File Mode:", style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Combobox(
            right,
            textvariable=self.set_mode,
            state="readonly",
            values=[m.value for m in DownloadMode],
            width=16,
        ).grid(row=0, column=1, sticky="w", padx=6)

        ttk.Label(right, text="Image Format:", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Combobox(
            right,
            textvariable=self.set_img_fmt,
            state="readonly",
            values=[".png", ".webp", ".jpg"],
            width=16,
        ).grid(row=1, column=1, sticky="w", padx=6)

        toggles = [
            ("Enable automatic conversion after download", self.set_enable_conv),
            ("Convert Unity Images (.unity3d -> png/webp)", self.set_conv_img),
            ("Convert Storydata Dialog (.unity3d -> .json)", self.set_conv_story),
            ("Extract TextAssets (.txt)", self.set_conv_text),
            ("Extract Spine .cysp", self.set_conv_spine),
            ("Convert Audio (.awb -> .wav, requires vgmstream)", self.set_conv_audio),
            ("Convert Video (.usm -> .mp4, requires UsmToolkit)", self.set_conv_video),
        ]
        for idx, (label, var) in enumerate(toggles, start=2):
            ttk.Checkbutton(right, text=label, variable=var).grid(
                row=idx, column=0, columnspan=2, sticky="w", pady=3
            )

        btn_save_row = ttk.Frame(tab, style="Card.TFrame", padding=8)
        btn_save_row.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(
            btn_save_row,
            text="Save Settings to kyouka_config.json",
            style="Primary.TButton",
            command=self._save_settings_from_tab,
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            btn_save_row,
            text="Reset to Defaults",
            command=self._reset_settings_to_default,
        ).pack(side="left")

    # ------------------------------------------------------------------
    # State Sync & Validation Helpers
    # ------------------------------------------------------------------
    def _sync_settings_to_widgets(self) -> None:
        s = self.settings
        # Settings tab
        self.set_output_dir.set(str(s.resolve_output_dir()))
        self.set_vgm_path.set(s.vgmstream_path)
        self.set_usm_path.set(s.usmtoolkit_path)
        self.set_master_db_source.set(
            "Custom URL" if s.master_db_source == "custom" else "Robo Ninon"
        )
        self.set_master_db_custom_url.set(s.master_db_custom_url)
        self._on_master_db_source_changed()
        self.set_workers.set(s.max_workers)
        self.set_convert_workers.set(s.max_convert_workers)
        self.set_conn_timeout.set(s.connect_timeout)
        self.set_read_timeout.set(s.read_timeout)
        self.set_retries.set(s.max_retries)
        self.set_conv_timeout.set(s.converter_timeout)
        self.set_version.set(str(s.version) if s.version else "auto")
        self.set_mode.set(s.download_mode)
        self.set_img_fmt.set(s.image_format)
        self.set_enable_conv.set(s.enable_convert)
        self.set_conv_img.set(s.convert_images)
        self.set_conv_story.set(s.convert_storydata)
        self.set_conv_text.set(s.convert_text)
        self.set_conv_spine.set(s.convert_spine)
        self.set_conv_audio.set(s.convert_audio)
        self.set_conv_video.set(s.convert_video)
        self.asset_content_profile_var.set(
            BundleContentProfile.label(s.asset_content_profile)
        )
        self.skip_unindexed_content_var.set(s.skip_unindexed_content_bundles)

        # Quick download tab
        mode_idx = {
            DownloadMode.SKIP.value: 0,
            DownloadMode.SKIP_ANY.value: 1,
            DownloadMode.REDOWNLOAD.value: 2,
        }.get(s.download_mode, 0)
        self.quick_mode_combo.current(mode_idx)
        self.quick_enable_conv_var.set(s.enable_convert)
        self.quick_conv_img.set(s.convert_images)
        self.quick_conv_story.set(s.convert_storydata)
        self.quick_conv_text.set(s.convert_text)
        self.quick_conv_spine.set(s.convert_spine)
        self.quick_conv_audio.set(s.convert_audio)
        self.quick_conv_video.set(s.convert_video)
        self._update_quick_conv_state()
        self._update_download_action_summary()

    def _update_quick_conv_state(self) -> None:
        state = "normal" if self.quick_enable_conv_var.get() else "disabled"
        for cb in self._quick_conv_checks:
            cb.configure(state=state)

    def _current_preview_key(
        self,
        manifest_filter: str,
        bundle_filter: str,
        file_filter: str,
        literal: bool,
        except_filter: str,
        cdn_path_filter: str = "*",
    ) -> tuple[Any, ...]:
        return (
            manifest_filter,
            bundle_filter,
            file_filter,
            literal,
            except_filter,
            str(cdn_path_filter or "*").strip().casefold(),
            self.settings.asset_content_profile,
            self.settings.skip_unindexed_content_bundles,
            self._exact_target_requires_all_content,
            str(self.settings.resolve_output_dir()),
            self.settings.version,
        )

    def _on_asset_content_profile_changed(self, _event: Any = None) -> None:
        selected_label = self.asset_content_profile_var.get()
        profile = self.asset_content_profile_options.get(
            selected_label, BundleContentProfile.ALL.value
        )
        strict_cache_only = bool(self.skip_unindexed_content_var.get())
        changed = (
            profile != self.settings.asset_content_profile
            or strict_cache_only != self.settings.skip_unindexed_content_bundles
        )
        if not changed:
            return
        self.settings.asset_content_profile = profile
        self.settings.skip_unindexed_content_bundles = strict_cache_only
        try:
            self.settings.save()
        except OSError as exc:
            messagebox.showerror(
                "Unable to Save Content Filter",
                f"The content filter changed in this session but could not be saved: {exc}",
            )
            self._append_log("error", f"Unable to save bundle content filter: {exc}")
        self._last_preview = None
        self._last_preview_key = None
        self._append_log(
            "info",
            f"AssetBundle content filter: {BundleContentProfile.label(profile)}; "
            f"cache-only={'on' if strict_cache_only else 'off'}.",
        )
        self._update_download_action_summary()

    def _on_quick_mode_changed(self, _event: Any = None) -> None:
        selected = self.quick_mode_combo.get().split(" ", 1)[0].strip()
        self.settings.download_mode = selected
        self.set_mode.set(selected)
        self.settings.save()

    def _on_quick_conv_toggled(self) -> None:
        self._update_quick_conv_state()
        self._push_quick_settings()

    def _push_quick_settings(self) -> None:
        self.settings.enable_convert = self.quick_enable_conv_var.get()
        self.settings.convert_images = self.quick_conv_img.get()
        self.settings.convert_storydata = self.quick_conv_story.get()
        self.settings.convert_text = self.quick_conv_text.get()
        self.settings.convert_spine = self.quick_conv_spine.get()
        self.settings.convert_audio = self.quick_conv_audio.get()
        self.settings.convert_video = self.quick_conv_video.get()
        self.set_enable_conv.set(self.settings.enable_convert)
        self.set_conv_img.set(self.settings.convert_images)
        self.set_conv_story.set(self.settings.convert_storydata)
        self.set_conv_text.set(self.settings.convert_text)
        self.set_conv_spine.set(self.settings.convert_spine)
        self.set_conv_audio.set(self.settings.convert_audio)
        self.set_conv_video.set(self.settings.convert_video)
        self.settings.save()

    def _build_tab_metadata(self) -> None:
        """Build a focused, schema-aware browser for metadata stored in master.db."""
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Metadata")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)

        intro = ttk.LabelFrame(tab, text="Master Database — Metadata Explorer", padding=10)
        intro.grid(row=0, column=0, sticky="ew")
        intro.columnconfigure(1, weight=1)
        intro.columnconfigure(3, weight=1)
        self.metadata_db_notice_var = tk.StringVar(value="")
        self.metadata_db_notice_label = ttk.Label(
            intro,
            textvariable=self.metadata_db_notice_var,
            style="MutedBg.TLabel",
            wraplength=980,
            justify="left",
        )
        self.metadata_db_notice_label.grid(
            row=0, column=0, columnspan=5, sticky="ew", pady=(0, 6)
        )

        ttk.Label(intro, text="Category:", style="Card.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, 6)
        )
        self.metadata_category_var = tk.StringVar(value="All metadata categories")
        self.metadata_category_combo = ttk.Combobox(
            intro,
            textvariable=self.metadata_category_var,
            state="readonly",
            values=list(CATEGORY_TABLES),
            width=29,
        )
        self.metadata_category_combo.grid(row=1, column=1, sticky="ew", padx=(0, 8))
        self._metadata_category_tooltip = HoverTooltip(
            self.metadata_category_combo,
            lambda _event: (
                "All Japanese text scans the actual text values in every database table, "
                "including fields not named comment or description. Story ID prefixes: "
                "0 system/other, 1 character, 2 main, 3 guild, 4 special, 5 event, "
                "6 dear/intimacy, 7 Luna Tower, 9 anniversary/raid. Prefix 5 searches "
                "both event_story_detail and seven_story_data. Unit Skills follows "
                "unit_skill_data → skill_data → skill_action."
            ),
            delay_ms=90,
        )
        self.metadata_category_combo.bind(
            "<<ComboboxSelected>>",
            lambda _event: self._on_metadata_category_changed(),
            add="+",
        )

        # This picker is populated from the active Master DB's unit_data table.
        # It is never backed by a hard-coded list of character IDs.
        self.metadata_unit_var = tk.StringVar(value="")
        self._metadata_units: list[dict[str, Any]] = []
        self._metadata_units_by_label: dict[str, int] = {}
        self._metadata_units_cache_signature: tuple[Any, ...] | None = None
        self._metadata_units_loading = False
        self._metadata_units_request_generation = 0
        self.metadata_unit_label = ttk.Label(
            intro, text="Unit:", style="Card.TLabel"
        )
        self.metadata_unit_label.grid(
            row=1, column=2, sticky="w", padx=(8, 6)
        )
        self.metadata_unit_combo = ttk.Combobox(
            intro,
            textvariable=self.metadata_unit_var,
            state="disabled",
            values=(),
            width=39,
        )
        self.metadata_unit_combo.grid(
            row=1, column=3, columnspan=2, sticky="ew", padx=(0, 0)
        )
        self._metadata_unit_tooltip = HoverTooltip(
            self.metadata_unit_combo,
            lambda _event: (
                "Choose a playable Unit from the current Master DB. The list is rebuilt "
                "from unit_data after the database changes; each choice displays its "
                "English/Japanese name and exact Unit ID."
            ),
            delay_ms=90,
        )
        self.metadata_unit_label.grid_remove()
        self.metadata_unit_combo.grid_remove()

        self.metadata_query_label = ttk.Label(
            intro, text="ID / Japanese / English text:", style="Card.TLabel"
        )
        self.metadata_query_label.grid(
            row=2, column=0, sticky="w", padx=(0, 6), pady=(6, 0)
        )
        self.metadata_query_var = tk.StringVar()
        self.metadata_query_entry = ttk.Entry(
            intro, textvariable=self.metadata_query_var
        )
        self.metadata_query_entry.grid(
            row=2, column=1, sticky="ew", padx=(0, 8), pady=(6, 0)
        )
        self.metadata_query_entry.bind(
            "<Return>", lambda _event: self._start_metadata_search()
        )

        actions = ttk.Frame(intro, style="Card.TFrame")
        actions.grid(row=2, column=2, columnspan=3, sticky="e", padx=(8, 0))
        self.btn_metadata_search = ttk.Button(
            actions,
            text="Search Metadata",
            style="Primary.TButton",
            command=self._start_metadata_search,
        )
        self.btn_metadata_search.pack(side="left")
        self._metadata_search_tooltip = HoverTooltip(
            self.btn_metadata_search,
            lambda _event: (
                "Search the validated local master.db by ID, Japanese/English name, or text keyword. "
                "Leave the query empty to browse the first 250 records in the selected category. "
                "Choose Specific Unit (ID) to browse records linked to a Unit selected from the current unit_data table."
            ),
            delay_ms=90,
        )

        secondary_actions = ttk.Frame(intro, style="Card.TFrame")
        secondary_actions.grid(row=3, column=0, columnspan=5, sticky="w", pady=(6, 0))
        self.btn_metadata_audit = ttk.Button(
            secondary_actions,
            text="Audit Tables",
            command=self._start_metadata_audit,
        )
        self.btn_metadata_audit.pack(side="left", padx=(0, 6))
        self.btn_metadata_inventory = ttk.Button(
            secondary_actions,
            text="All DB Tables",
            command=self._start_metadata_inventory,
        )
        self.btn_metadata_inventory.pack(side="left", padx=(0, 6))
        self.btn_metadata_comment_fields = ttk.Button(
            secondary_actions,
            text="Find Comment Fields",
            command=self._start_metadata_comment_inventory,
        )
        self.btn_metadata_comment_fields.pack(side="left")
        self._metadata_action_tooltips = (
            HoverTooltip(
                self.btn_metadata_audit,
                lambda _event: "Check whether expected metadata tables and lookup columns exist.",
                delay_ms=90,
            ),
            HoverTooltip(
                self.btn_metadata_inventory,
                lambda _event: "Browse every SQLite table and its columns.",
                delay_ms=90,
            ),
            HoverTooltip(
                self.btn_metadata_comment_fields,
                lambda _event: "Discover candidate comment/text fields across all database tables.",
                delay_ms=90,
            ),
        )

        skill_level_bar = ttk.Frame(intro, style="Card.TFrame")
        skill_level_bar.grid(row=4, column=0, columnspan=5, sticky="w", pady=(6, 0))
        self.metadata_skill_level_bar = skill_level_bar
        ttk.Label(skill_level_bar, text="Skill Level:", style="Card.TLabel").pack(side="left")
        self.metadata_skill_level_var = tk.StringVar(value="1")
        self.metadata_skill_level_spinbox = ttk.Spinbox(
            skill_level_bar,
            from_=1,
            to=999,
            increment=1,
            width=7,
            textvariable=self.metadata_skill_level_var,
        )
        self.metadata_skill_level_spinbox.pack(side="left", padx=(6, 12))
        self._skill_level_tooltip = HoverTooltip(
            self.metadata_skill_level_spinbox,
            lambda _event: (
                "Unit Skills only. Known formula patterns are calculated; unsupported "
                "action types retain their original raw parameters."
            ),
            delay_ms=90,
        )
        skill_level_bar.grid_remove()

        body = ttk.Frame(tab)
        body.grid(row=1, column=0, sticky="nsew", pady=(8, 0))
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(0, weight=1)

        results_box = ttk.LabelFrame(body, text="Matching Database Records", padding=8)
        results_box.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        results_box.columnconfigure(0, weight=1)
        results_box.rowconfigure(2, weight=1)

        self.metadata_count_var = tk.StringVar(
            value="No metadata search has been run yet."
        )
        self.metadata_count_label = ttk.Label(
            results_box,
            textvariable=self.metadata_count_var,
            style="Muted.TLabel",
            anchor="e",
        )
        self.metadata_count_label.grid(
            row=0, column=0, sticky="e", pady=(0, 4)
        )
        self._metadata_count_tooltip = HoverTooltip(
            self.metadata_count_label,
            lambda _event: (
                "Search status and result count for the current Master DB query. "
                "A new search replaces the currently displayed records."
            ),
            delay_ms=90,
        )

        self.metadata_alias_banner_var = tk.StringVar(value="")
        self.metadata_alias_banner_label = ttk.Label(
            results_box,
            textvariable=self.metadata_alias_banner_var,
            style="MutedBg.TLabel",
            anchor="w",
            wraplength=760,
            justify="left",
        )
        self.metadata_alias_banner_label.grid(
            row=1, column=0, columnspan=2, sticky="ew", pady=(0, 6)
        )
        self.metadata_alias_banner_label.grid_remove()

        self.metadata_tree = ttk.Treeview(
            results_box,
            columns=("table", "key", "title", "preview"),
            show="headings",
            selectmode="browse",
        )
        for name, label, width in (
            ("table", "Source Table", 150),
            ("key", "Record ID", 105),
            ("title", "Title / Name", 190),
            ("preview", "Text Preview", 310),
        ):
            self.metadata_tree.heading(name, text=label)
            self.metadata_tree.column(
                name, width=width, minwidth=70, anchor="w",
                stretch=(name in ("title", "preview")),
            )
        meta_scroll = ttk.Scrollbar(
            results_box, orient="vertical", command=self.metadata_tree.yview
        )
        self.metadata_tree.configure(yscrollcommand=meta_scroll.set)
        self.metadata_tree.grid(row=2, column=0, sticky="nsew")
        meta_scroll.grid(row=2, column=1, sticky="ns")

        self._metadata_footer: MetadataFooterWidgets = build_metadata_footer(
            results_box,
            on_export_results=self._export_metadata_results,
            on_export_translation=self._export_translation_entries,
            on_export_all_japanese=self._export_all_japanese_text,
            on_export_category_corpus=self._export_metadata_category_corpus,
            on_export_unity_text=self._export_indexed_unity_text,
            on_find_related_cdn=self._start_metadata_asset_search,
            on_cross_reference_unity=self._start_metadata_unity_cross_reference,
            on_menu_hint=lambda hint: self.stage_var.set(hint) if hasattr(self, "stage_var") else None,
            bind_tooltip=lambda widget, provider: HoverTooltip(widget, provider, delay_ms=90),
        )
        self._metadata_footer.container.grid(
            row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0)
        )
        self.btn_export_menu = self._metadata_footer.btn_export_menu
        self.metadata_export_menu = self._metadata_footer.export_menu
        self.btn_find_related_cdn = self._metadata_footer.btn_find_related_cdn
        self.btn_cross_reference_unity = self._metadata_footer.btn_cross_reference_unity

        self.metadata_tree.bind(
            "<<TreeviewSelect>>", self._show_selected_metadata_record
        )
        self.metadata_tree.bind(
            "<Double-1>", self._on_metadata_record_double_click
        )
        self._metadata_results: list[MetadataSearchResult] = []

        detail_box = ttk.LabelFrame(body, text="Complete Record", padding=8)
        detail_box.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        detail_box.columnconfigure(0, weight=1)
        detail_box.rowconfigure(0, weight=1)
        self.metadata_detail_text = tk.Text(
            detail_box,
            wrap="word",
            bg=COLORS["input_bg"],
            fg=COLORS["text"],
            insertbackground=COLORS["text"],
            relief="flat",
            font=("Consolas", 9) if sys.platform == "win32" else ("Monospace", 9),
            state="disabled",
        )
        detail_scroll = ttk.Scrollbar(
            detail_box, orient="vertical", command=self.metadata_detail_text.yview
        )
        self.metadata_detail_text.configure(yscrollcommand=detail_scroll.set)
        self.metadata_detail_text.grid(row=0, column=0, sticky="nsew")
        detail_scroll.grid(row=0, column=1, sticky="ns")

        self._metadata_db_controls = [
            self.metadata_category_combo,
            self.metadata_query_entry,
            self.btn_metadata_search,
            self.btn_metadata_audit,
            self.btn_metadata_inventory,
            self.btn_metadata_comment_fields,
            self.metadata_skill_level_spinbox,
            self.btn_find_related_cdn,
            self.btn_cross_reference_unity,
        ]
        self._set_metadata_detail(
            "Select a matching database record to inspect its complete fields."
        )

    def _set_master_db_status(self, short_status: str, details: str) -> None:
        """Display compact provider status in the header; full detail remains in its tooltip."""
        self.master_db_status_var.set(details)
        label = getattr(self, "master_db_info_label", None)
        if label is not None:
            lowered = short_status.casefold()
            if "ready" in lowered or "current" in lowered:
                bg, fg = "#E3F2E9", COLORS["success"]
            elif "checking" in lowered:
                bg, fg = "#E8EAF7", COLORS["accent"]
            else:
                bg, fg = "#F7ECD3", COLORS["warn"]
            label.configure(text=f"Master DB: {short_status} ⓘ", bg=bg, fg=fg)

    def _set_metadata_alias_banner(self, text: str) -> None:
        """Display or hide the dedicated alias-resolution banner outside metadata_tree."""
        clean = str(text or "").strip()
        if hasattr(self, "metadata_alias_banner_var"):
            self.metadata_alias_banner_var.set(clean)
        banner = getattr(self, "metadata_alias_banner_label", None)
        if banner is not None:
            try:
                if clean:
                    banner.grid()
                else:
                    banner.grid_remove()
            except (tk.TclError, AttributeError):
                pass

    def _set_metadata_availability(self, available: bool) -> None:
        """Disable DB-dependent Metadata controls when the external database is missing."""
        self._master_db_available = bool(available)
        notice = getattr(self, "metadata_db_notice_label", None)
        if available:
            if notice is not None:
                notice.grid_remove()
        else:
            notice_var = getattr(self, "metadata_db_notice_var", None)
            if notice_var is not None:
                notice_var.set(
                    "Master DB is not installed. Metadata search, database exports, and DB-to-Unity linking are disabled. "
                    "Click the Master DB indicator in the header to check the selected source and install a validated copy. "
                    "CDN downloads, manifests, and local Unity tools remain available."
                )
            if notice is not None:
                notice.grid()
        for widget in getattr(self, "_metadata_db_controls", []):
            try:
                widget.configure(state="normal" if available else "disabled")
            except (tk.TclError, AttributeError):
                continue
        if hasattr(self, "_metadata_footer"):
            self._metadata_footer.set_db_export_enabled(available)
        if hasattr(self, "metadata_category_combo"):
            self.metadata_category_combo.configure(
                state="readonly" if available else "disabled"
            )
        if hasattr(self, "metadata_query_entry"):
            self.metadata_query_entry.configure(
                state="normal" if available else "disabled"
            )
        if hasattr(self, "metadata_unit_combo"):
            unit_values = tuple(getattr(self, "_metadata_units_by_label", {}).keys())
            self.metadata_unit_combo.configure(
                state="readonly" if available and unit_values else "disabled",
                values=unit_values if available else (),
            )
            if not available and hasattr(self, "metadata_unit_var"):
                self.metadata_unit_var.set("")
        if not available:
            self._set_metadata_alias_banner("")
            if hasattr(self, "metadata_count_var"):
                self.metadata_count_var.set(
                    "Master DB missing · install a database source to browse metadata."
                )
            if hasattr(self, "metadata_detail_text"):
                self._set_metadata_detail(
                    "The external Master DB is not installed.\n\n"
                    "Choose a provider in Settings, then click the Master DB indicator in the top header. "
                    "The updater validates the SQLite database before making it active."
                )

    def _require_master_db(self) -> bool:
        """Guard direct callbacks as well as disabling Metadata controls visibly."""
        if MASTER_DB_PATH.is_file():
            return True
        self._set_metadata_availability(False)
        messagebox.showinfo(
            "Master DB Required",
            "The external master.db is not installed. Choose its source in Settings, then click the Master DB indicator in the header.",
            parent=self.root,
        )
        return False

    def _refresh_master_db_status(self) -> None:
        """Report local DB presence and the selected third-party provider."""
        try:
            source_name, source_url = master_db_source_details(self.settings)
            source_error = ""
        except DatabaseUpdateError as exc:
            source_name, source_url, source_error = "Invalid source", "", str(exc)

        try:
            if not MASTER_DB_PATH.is_file():
                snapshots = bundled_database_candidates()
                if snapshots:
                    self._set_master_db_status(
                        f"Snapshot found · {source_name}",
                        "No active master.db exists. A legacy snapshot "
                        f"{snapshots[0].name} was found but has not been adopted or validated. "
                        f"Click this indicator to validate it and check {source_name}.",
                    )
                elif source_error:
                    self._set_master_db_status(
                        "Missing · invalid source",
                        f"No active master.db is installed. {source_error} Choose a valid provider in Settings, "
                        "then click this indicator to install a validated database.",
                    )
                else:
                    self._set_master_db_status(
                        f"Missing · {source_name}",
                        "No local master.db is installed. The repository does not bundle this third-party database. "
                        f"Click this indicator to check {source_name} and download a validated copy. "
                        "Choose another provider in Settings.",
                    )
                self._set_metadata_availability(False)
                return

            metadata = DatabaseUpdater(MASTER_DB_PATH).get_local_metadata()
            version = str(metadata.get("version") or "version not recorded")
            size_mb = MASTER_DB_PATH.stat().st_size / (1024 * 1024)
            local_source = str(metadata.get("source") or "source not recorded")
            local_url = str(metadata.get("source_url") or "")
            source_changed = bool(
                local_url and source_url and local_url.rstrip("/") != source_url.rstrip("/")
            )
            if source_error:
                short = "Present · invalid source"
                detail = (
                    f"Local master.db is present · version {version} · {size_mb:.1f} MiB. "
                    f"{source_error}"
                )
            elif source_changed:
                short = f"Present · switch to {source_name}"
                detail = (
                    f"Local master.db is present · version {version} · {size_mb:.1f} MiB · "
                    f"last source: {local_source}. The selected provider is {source_name}; "
                    "click this indicator to compare/download from it."
                )
            else:
                short = f"Present · {version}"
                detail = (
                    f"Local master.db is present · recorded version {version} · {size_mb:.1f} MiB · "
                    f"selected provider: {source_name}. Click this indicator to validate and check for updates."
                )
            self._set_master_db_status(short, detail)
            self._set_metadata_availability(True)
        except OSError as exc:
            self._set_master_db_status("Check failed", f"Unable to inspect local master.db: {exc}")
            self._set_metadata_availability(False)

    def _start_master_db_update(self) -> None:
        """Validate local Master DB and check/download from the provider selected in Settings."""
        if self._busy:
            messagebox.showinfo(
                "Task In Progress",
                "Wait for the current task to finish before checking the Master DB.",
            )
            return
        try:
            updater = DatabaseUpdater.for_settings(self.settings)
        except DatabaseUpdateError as exc:
            self._set_master_db_status("Source invalid", str(exc))
            messagebox.showerror("Invalid Master DB Source", str(exc), parent=self.root)
            return
        self._set_master_db_status(
            "Checking…",
            f"Checking {updater.source_name} and validating local master.db...",
        )

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> tuple[dict[str, Any], Any, int]:
            if cancel.is_set():
                raise RuntimeError("Master DB check cancelled.")
            cb.on_stage(f"Checking {updater.source_name} Master DB endpoint and current version...")
            # Cached MDB readers hold file handles. Close them before the updater can
            # replace master.db atomically; Windows does not permit replacing an open DB.
            Dataminer.reset_database_cache()
            path = updater.ensure_latest(
                on_log=cb.on_log,
                legacy_candidates=(
                    self.settings.resolve_output_dir() / "master.db",
                    Path.cwd() / "master.db",
                    *bundled_database_candidates(),
                ),
                cancel_event=cancel,
            )
            validation = updater.validate_database_file(path)
            if not validation.valid:
                raise RuntimeError(f"Master DB validation failed: {validation.message}")
            return updater.get_local_metadata(), validation, path.stat().st_size

        def _done(result: tuple[dict[str, Any], Any, int]) -> None:
            metadata, validation, size_bytes = result
            version = str(metadata.get("version") or "unknown")
            source = str(metadata.get("source") or updater.source_name)
            self._set_master_db_status(
                f"Ready · {version}",
                f"Validated and ready · source: {source} · version {version} · "
                f"{validation.table_count:,} tables · {size_bytes / (1024 * 1024):.1f} MiB",
            )
            self._set_metadata_availability(True)
            Dataminer.reset_database_cache()
            with self._dm_lock:
                self._dm = None
            if hasattr(self, "_metadata_units_cache_signature"):
                self._metadata_units_cache_signature = None
                self._metadata_units_request_generation += 1
                if self.metadata_category_var.get() == "Specific Unit (ID)":
                    self._refresh_metadata_unit_choices(force=True)
                else:
                    self._metadata_units = []
                    self._metadata_units_by_label = {}
            self.stage_var.set(f"Master DB validated and ready (version {version}).")
            self._append_log(
                "success",
                f"Master DB validated from {source}: version {version}, {validation.table_count:,} tables.",
            )

        def _error(exc: Exception) -> None:
            Dataminer.reset_database_cache()
            with self._dm_lock:
                self._dm = None
            self._refresh_master_db_status()
            if isinstance(exc, DatabaseUpdateCancelledError) or self._cancel_event.is_set():
                self.stage_var.set("Master DB check/download cancelled.")
                self._append_log("warn", "Master DB check/download cancelled by user.")
                return
            messagebox.showerror("Master DB Check / Download Failed", str(exc))

        self._run_in_background(_task, on_done=_done, on_error=_error, show_log=True)


    def _start_metadata_search(self) -> None:
        if not self._require_master_db():
            return
        query = self.metadata_query_var.get().strip()
        category = self.metadata_category_var.get()
        selected_unit_id: int | None = None
        selected_unit_label = ""
        if category == "Specific Unit (ID)":
            selected_unit_label = self.metadata_unit_var.get().strip()
            selected_unit_id = self._metadata_units_by_label.get(selected_unit_label)
            if selected_unit_id is None:
                messagebox.showinfo(
                    "Choose a Unit",
                    "Choose a Unit name / ID from the list loaded from the active Master DB.",
                )
                if not self._metadata_units_loading:
                    self._refresh_metadata_unit_choices()
                return
        elif not query:
            confirmed = messagebox.askyesno(
                "Browse Metadata Category",
                (
                    f"No ID or text filter was entered.\n\n"
                    f"Show the first 250 record(s) in '{category}'?\n\n"
                    "Large categories are intentionally capped. Enter an ID or text "
                    "keyword to narrow the results."
                ),
            )
            if not confirmed:
                return

        skill_level = 1
        if category == "Unit skills":
            try:
                skill_level = int(self.metadata_skill_level_var.get() or "1")
            except ValueError:
                messagebox.showerror(
                    "Invalid Skill Level",
                    "Skill Level must be a whole number from 1 to 999.",
                )
                return
            if not 1 <= skill_level <= 999:
                messagebox.showerror(
                    "Invalid Skill Level",
                    "Skill Level must be a whole number from 1 to 999.",
                )
                return

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> list[MetadataSearchResult]:
            if cancel.is_set():
                raise RuntimeError("Metadata search cancelled.")
            cb.on_stage("Opening the validated master.db and searching metadata...")
            dm = self._get_dataminer(cb, cancel)
            return dm.get_metadata_catalog().search(
                query,
                category=category,
                limit=250,
                skill_level=skill_level,
                unit_id=selected_unit_id,
                browse=(not bool(query) and category != "Specific Unit (ID)"),
            )

        def _done(results: list[MetadataSearchResult]) -> None:
            self._metadata_results = results
            existing_selection = self.metadata_tree.selection()
            if existing_selection:
                self.metadata_tree.selection_remove(*existing_selection)
            existing_rows = self.metadata_tree.get_children()
            if existing_rows:
                self.metadata_tree.delete(*existing_rows)
            for idx, result in enumerate(results):
                self.metadata_tree.insert(
                    "",
                    "end",
                    iid=str(idx),
                    values=(
                        result.table_name,
                        result.key,
                        result.title,
                        result.preview,
                    ),
                )
            note = f"{len(results)} result(s) · category: {category}"
            if not query:
                note += " · browse mode (first 250 results)"
            if selected_unit_id is not None:
                note += f" · Unit ID {selected_unit_id}"
            if query.isdigit() and len(query) == 7:
                note += f" · {MetadataCatalog.story_id_type(query)}"
            if len(results) >= 250:
                note += " · result limit reached; narrow your search"
            self.metadata_count_var.set(note)
            alias_res = getattr(results, "alias_resolution", None)
            self._set_metadata_alias_banner(
                alias_res.summary_note
                if alias_res is not None and alias_res.summary_note
                else ""
            )
            if results:
                first = self.metadata_tree.get_children()[0]
                self.metadata_tree.selection_set(first)
                self.metadata_tree.focus(first)
                self._show_selected_metadata_record()
            else:
                self._set_metadata_detail(
                    "No matching row was found in the selected metadata category.\n\n"
                    "Use Audit Expected Tables to check table availability, or All DB Tables "
                    "to inspect the complete SQLite schema."
                )

        self._run_in_background(_task, on_done=_done)

    def _on_metadata_category_changed(self) -> None:
        """Keep category-specific controls compact and load Unit IDs from the active DB."""
        category = self.metadata_category_var.get()
        if hasattr(self, "metadata_skill_level_bar"):
            if category == "Unit skills":
                self.metadata_skill_level_bar.grid()
            else:
                self.metadata_skill_level_bar.grid_remove()

        if not hasattr(self, "metadata_unit_combo"):
            return
        if category == "Specific Unit (ID)":
            self.metadata_unit_label.grid()
            self.metadata_unit_combo.grid()
            self.metadata_query_label.configure(
                text="Optional Japanese / English filter:"
            )
            self._refresh_metadata_unit_choices()
        else:
            self.metadata_unit_label.grid_remove()
            self.metadata_unit_combo.grid_remove()
            self.metadata_query_label.configure(
                text="ID / Japanese / English text:"
            )

    @staticmethod
    def _metadata_db_signature() -> tuple[Any, ...]:
        """Identify the active Master DB snapshot so Unit choices can be refreshed."""
        try:
            stat = MASTER_DB_PATH.stat()
            return (
                str(MASTER_DB_PATH.resolve()),
                int(stat.st_size),
                int(stat.st_mtime_ns),
            )
        except OSError:
            return (str(MASTER_DB_PATH), 0, 0)

    def _refresh_metadata_unit_choices(self, *, force: bool = False) -> None:
        """Reload the Unit selector from unit_data when the active DB snapshot changes."""
        if not hasattr(self, "metadata_unit_combo"):
            return
        signature = self._metadata_db_signature()
        if (
            not force
            and self._metadata_units_cache_signature == signature
            and self._metadata_units
        ):
            return
        if self._metadata_units_loading:
            return
        if self._busy:
            self.metadata_unit_combo.configure(state="disabled")
            self.metadata_unit_var.set("Unit list will refresh after the current task")
            return

        self._metadata_units_loading = True
        self._metadata_units_request_generation += 1
        generation = self._metadata_units_request_generation
        previous_unit_id = self._metadata_units_by_label.get(
            self.metadata_unit_var.get().strip()
        )
        self.metadata_unit_combo.configure(state="disabled", values=("Loading Units...",))
        self.metadata_unit_var.set("Loading Units...")

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> list[dict[str, Any]]:
            if cancel.is_set():
                raise RuntimeError("Unit list refresh cancelled.")
            cb.on_stage("Loading Unit names and IDs from the active Master DB...")
            dm = self._get_dataminer(cb, cancel)
            return dm.get_metadata_catalog().list_units()

        def _done(units: list[dict[str, Any]]) -> None:
            if generation != self._metadata_units_request_generation:
                return
            self._metadata_units_loading = False
            self._metadata_units = list(units)
            self._metadata_units_cache_signature = signature
            labels = ["Select a Unit..."]
            self._metadata_units_by_label = {}
            for item in self._metadata_units:
                label = str(item.get("label", "") or "")
                unit_id = item.get("unit_id")
                if not label or unit_id is None or label in self._metadata_units_by_label:
                    continue
                labels.append(label)
                self._metadata_units_by_label[label] = int(unit_id)
            self.metadata_unit_combo.configure(values=labels)
            self.metadata_unit_combo.configure(
                state="readonly" if self._metadata_units_by_label else "disabled"
            )
            selected_label = next(
                (
                    label for label, unit_id in self._metadata_units_by_label.items()
                    if unit_id == previous_unit_id
                ),
                labels[0],
            )
            self.metadata_unit_var.set(selected_label)
            self._append_log(
                "info",
                f"Loaded {len(self._metadata_units_by_label)} Unit ID(s) from the active Master DB.",
            )

        def _error(exc: Exception) -> None:
            if generation != self._metadata_units_request_generation:
                return
            self._metadata_units_loading = False
            self._metadata_units = []
            self._metadata_units_by_label = {}
            self.metadata_unit_combo.configure(
                values=("Unit list unavailable — check Master DB",),
                state="disabled",
            )
            self.metadata_unit_var.set("Unit list unavailable — check Master DB")
            self._append_log("warn", f"Unable to load Unit choices from master.db: {exc}")

        self._run_in_background(_task, on_done=_done, on_error=_error)

    def _export_metadata_results(self) -> None:
        if not self._require_master_db():
            return
        """Export the currently displayed master.db search results without CDN access."""
        if not self._metadata_results:
            messagebox.showinfo("No Metadata Results", "Run a metadata search first.")
            return
        target = filedialog.asksaveasfilename(
            title="Export Master DB Search Results",
            defaultextension=".json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            initialfile="metadata_search_results.json",
        )
        if not target:
            return
        payload = [
            {
                "source_table": result.table_name,
                "record_key": result.key,
                "title": result.title,
                "preview": result.preview,
                "values": result.values,
                "derived": result.derived,
            }
            for result in self._metadata_results
        ]

        def _json_default(value: Any) -> Any:
            if isinstance(value, bytes):
                return {"__bytes_hex__": value.hex()}
            return str(value)

        try:
            Path(target).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default),
                encoding="utf-8",
            )
        except OSError as exc:
            messagebox.showerror("Export Failed", f"Could not write metadata JSON:\n{exc}")
            return
        self._append_log("success", f"Exported {len(payload)} metadata record(s) to {target}")
        self.stage_var.set(f"Exported {len(payload)} metadata record(s).")

    def _export_translation_entries(self) -> None:
        if not self._require_master_db():
            return
        """Export Japanese strings from the currently displayed metadata results."""
        if not self._metadata_results:
            messagebox.showinfo("No Metadata Results", "Run a metadata search first.")
            return
        entries = extract_translation_entries(self._metadata_results)
        if not entries:
            messagebox.showinfo(
                "No Japanese Text Found",
                "The current search results do not contain Japanese text fields to export.",
            )
            return
        target = filedialog.asksaveasfilename(
            title="Export Translation Entries",
            defaultextension=".json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            initialfile="translation_entries.json",
        )
        if not target:
            return
        try:
            Path(target).write_text(
                json.dumps(entries, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
        except OSError as exc:
            messagebox.showerror(
                "Translation Export Failed",
                f"Could not write translation entries:\n{exc}",
            )
            return
        self._append_log(
            "success",
            f"Exported {len(entries)} Japanese translation entries to {target}",
        )
        self.stage_var.set(f"Exported {len(entries)} translation entries.")

    def _export_all_japanese_text(self) -> None:
        if not self._require_master_db():
            return
        """Export every Japanese-bearing text cell in the active master.db."""
        target = filedialog.asksaveasfilename(
            title="Export All Japanese Text from Master DB",
            defaultextension=".json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            initialfile="all_japanese_text.json",
        )
        if not target:
            return

        output_path = Path(target)
        temporary_path = output_path.with_name(output_path.name + ".tmp")

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> int:
            dm = self._get_dataminer(cb, cancel)
            catalog = dm.get_metadata_catalog()
            count = 0
            cb.on_stage("Scanning master.db for Japanese-bearing text columns...")
            try:
                with temporary_path.open("w", encoding="utf-8") as stream:
                    stream.write("[\n")
                    for entry in catalog.iter_japanese_text_entries():
                        if cancel.is_set():
                            raise RuntimeError("Japanese text export cancelled.")
                        if count:
                            stream.write(",\n")
                        json.dump(entry, stream, ensure_ascii=False, default=str)
                        count += 1
                        if count % 5000 == 0:
                            cb.on_stage(
                                f"Writing Japanese translation entries: {count:,}..."
                            )
                    stream.write("\n]\n")
                if cancel.is_set():
                    raise RuntimeError("Japanese text export cancelled.")
                os.replace(temporary_path, output_path)
                return count
            except Exception:
                temporary_path.unlink(missing_ok=True)
                raise

        def _done(count: int) -> None:
            if count == 0:
                self.stage_var.set("No Japanese text values were found in master.db.")
                messagebox.showinfo(
                    "No Japanese Text Found",
                    "No Japanese-bearing text cells were found in the active master.db.",
                )
                return
            self._append_log(
                "success",
                f"Exported {count:,} Japanese translation entries to {output_path}",
            )
            self.stage_var.set(f"Exported {count:,} Japanese translation entries.")
            messagebox.showinfo(
                "Japanese Text Export Complete",
                f"Exported {count:,} Japanese text entries to:\n{output_path}",
            )

        def _error(exc: Exception) -> None:
            temporary_path.unlink(missing_ok=True)
            if self._cancel_event.is_set():
                self.stage_var.set("Japanese text export cancelled.")
                return
            messagebox.showerror("Japanese Text Export Failed", str(exc))

        self._run_in_background(_task, on_done=_done, on_error=_error)

    def _export_metadata_category_corpus(self) -> None:
        if not self._require_master_db():
            return
        """Export the complete selected Master DB corpus as CSV, TSV, or JSON."""
        category = self.metadata_category_var.get().strip()
        if category == "Specific Unit (ID)":
            messagebox.showinfo(
                "Unit Selection Required",
                "Specific Unit (ID) is a relationship-based view. Select a Unit, run the search, "
                "then use Export Translation Entries for the displayed Unit records.",
            )
            return

        slug = "".join(
            character.casefold() if character.isalnum() else "_"
            for character in category
        ).strip("_")
        target = filedialog.asksaveasfilename(
            title=f"Export {category} Translation Corpus",
            filetypes=[
                ("CSV spreadsheet (Excel, UTF-8)", "*.csv"),
                ("Tab-separated spreadsheet (TSV)", "*.tsv"),
                ("JSON data", "*.json"),
            ],
            initialfile=f"{slug or 'master_db'}_translation_entries",
        )
        if not target:
            return

        output_path = Path(target)
        output_format = output_path.suffix.casefold()
        if output_format not in {".csv", ".tsv", ".json"}:
            messagebox.showerror(
                "Unsupported Export Format",
                "Choose a .csv, .tsv, or .json filename.",
            )
            return
        temporary_path = output_path.with_name(output_path.name + ".tmp")

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> int:
            dm = self._get_dataminer(cb, cancel)
            catalog = dm.get_metadata_catalog()
            count = 0
            cb.on_stage(f"Discovering Japanese text in Master DB category: {category}...")

            def _checked_entries():
                nonlocal count
                for entry in iter_category_translation_entries(
                    catalog, category, batch_size=500
                ):
                    if cancel.is_set():
                        raise RuntimeError("Category translation export cancelled.")
                    yield entry
                    count += 1
                    if count % 1000 == 0:
                        cb.on_stage(
                            f"Writing {category} translation entries: {count:,}..."
                        )

            try:
                if output_format in {".csv", ".tsv"}:
                    with temporary_path.open(
                        "w", encoding="utf-8-sig", newline=""
                    ) as stream:
                        count = write_translation_entries_table(
                            _checked_entries(),
                            stream,
                            delimiter="\t" if output_format == ".tsv" else ",",
                        )
                else:
                    with temporary_path.open("w", encoding="utf-8") as stream:
                        stream.write("[\n")
                        first = True
                        for entry in _checked_entries():
                            if not first:
                                stream.write(",\n")
                            json.dump(entry, stream, ensure_ascii=False, default=str)
                            first = False
                        stream.write("\n]\n")
                if cancel.is_set():
                    raise RuntimeError("Category translation export cancelled.")
                os.replace(temporary_path, output_path)
                return count
            except Exception:
                temporary_path.unlink(missing_ok=True)
                raise

        def _done(count: int) -> None:
            if count == 0:
                self.stage_var.set(f"No Japanese text was found in '{category}'.")
                messagebox.showinfo(
                    "No Japanese Text Found",
                    f"No Japanese-bearing cells were found in the '{category}' category.",
                )
                return
            self._append_log(
                "success",
                f"Exported {count:,} '{category}' translation entries to {output_path}",
            )
            self.stage_var.set(
                f"Exported {count:,} Japanese entries from '{category}'."
            )
            messagebox.showinfo(
                "Category Translation Export Complete",
                f"Exported {count:,} Japanese text entries to:\n{output_path}",
            )

        def _error(exc: Exception) -> None:
            temporary_path.unlink(missing_ok=True)
            if self._cancel_event.is_set():
                self.stage_var.set("Category translation export cancelled.")
                return
            messagebox.showerror("Category Translation Export Failed", str(exc))

        self._run_in_background(_task, on_done=_done, on_error=_error)

    def _export_indexed_unity_text(self) -> None:
        """Export Japanese strings extracted from locally indexed Unity objects."""
        inventory_path = (
            self.settings.resolve_output_dir() / ".kyouka_asset_inventory.sqlite3"
        )
        if not inventory_path.is_file():
            messagebox.showinfo(
                "Unity Text Inventory Not Found",
                "No local Unity object inventory exists yet. Download or inspect a Unity AssetBundle "
                "through the content-aware workflow or Master DB CDN search first.",
            )
            return

        target = filedialog.asksaveasfilename(
            title="Export Japanese Text from Indexed Unity Objects",
            defaultextension=".json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            initialfile="indexed_unity_japanese_text.json",
        )
        if not target:
            return

        output_path = Path(target)
        temporary_path = output_path.with_name(output_path.name + ".tmp")

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> int:
            dm = self._get_dataminer(cb, cancel)
            inventory = dm.get_asset_inventory(self.settings)
            count = 0
            cb.on_stage("Exporting Japanese text from the local Unity object inventory...")
            try:
                with temporary_path.open("w", encoding="utf-8") as stream:
                    stream.write("[\n")
                    for entry in inventory.iter_japanese_text_entries(batch_size=500):
                        if cancel.is_set():
                            raise RuntimeError("Unity text export cancelled.")
                        if count:
                            stream.write(",\n")
                        json.dump(entry, stream, ensure_ascii=False, default=str)
                        count += 1
                        if count % 1000 == 0:
                            cb.on_stage(
                                f"Writing indexed Unity translation entries: {count:,}..."
                            )
                    stream.write("\n]\n")
                if cancel.is_set():
                    raise RuntimeError("Unity text export cancelled.")
                os.replace(temporary_path, output_path)
                return count
            except Exception:
                temporary_path.unlink(missing_ok=True)
                raise

        def _done(count: int) -> None:
            if count == 0:
                self.stage_var.set("No Japanese text was found in the indexed Unity objects.")
                messagebox.showinfo(
                    "No Unity Japanese Text Found",
                    "The local inventory has no extracted Japanese strings. Some custom "
                    "MonoBehaviour TypeTrees may be unavailable without an external type-tree source.",
                )
                return
            self._append_log(
                "success",
                f"Exported {count:,} indexed Unity Japanese text entries to {output_path}",
            )
            self.stage_var.set(f"Exported {count:,} indexed Unity text entries.")
            messagebox.showinfo(
                "Unity Japanese Text Export Complete",
                f"Exported {count:,} Unity text entries to:\n{output_path}",
            )

        def _error(exc: Exception) -> None:
            temporary_path.unlink(missing_ok=True)
            if self._cancel_event.is_set():
                self.stage_var.set("Unity text export cancelled.")
                return
            messagebox.showerror("Unity Text Export Failed", str(exc))

        self._run_in_background(_task, on_done=_done, on_error=_error)

    def _on_metadata_record_double_click(self, event: Any = None) -> str | None:
        """Double-click a metadata row to inspect its DB-backed CDN relationships."""
        if not self._require_master_db():
            return "break"
        if getattr(self, "_busy", False):
            return "break"
        if event is not None:
            row = self.metadata_tree.identify_row(event.y)
            if not row:
                return None
            self.metadata_tree.selection_set(row)
            self._show_selected_metadata_record()
        self._start_metadata_asset_search()
        return "break"

    def _start_metadata_unity_cross_reference(self) -> None:
        if not self._require_master_db():
            return
        """Compare the selected master.db row with indexed Unity text and CDN candidates."""
        selected = self.metadata_tree.selection()
        if not selected:
            messagebox.showinfo(
                "Select a Metadata Record",
                "Select one Master DB result first, then cross-check its text against indexed Unity objects.",
            )
            return
        try:
            result = self._metadata_results[int(selected[0])]
        except (IndexError, ValueError) as exc:
            messagebox.showwarning("Cannot Cross-check Metadata", str(exc))
            return

        entity_label = (
            str(result.title or "").strip()
            or str(result.table_name or "Metadata row")
        )
        self._set_metadata_detail(
            f"{entity_label}\n\n"
            "The cross-check compares complete Japanese strings from this DB result with serialized "
            "Unity text in the active TruthVersion inventory. CDN filename matches remain candidates. "
            "Combined evidence is stronger, but is not proof of semantic ownership."
        )

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> dict[str, Any]:
            dm = self._get_dataminer(cb, cancel)
            return dm.cross_reference_metadata_with_indexed_unity_text(
                result,
                settings=self.settings,
                callbacks=cb,
                cancel_event=cancel,
            )

        self._run_in_background(
            _task,
            on_done=lambda report: self._show_metadata_unity_cross_reference(report, result),
            show_log=True,
        )

    def _show_metadata_unity_cross_reference(
        self,
        report: dict[str, Any],
        metadata_result: MetadataSearchResult | None = None,
    ) -> None:
        """Display the evidence layers and exact source/object provenance."""
        if report.get("cancelled"):
            self.stage_var.set("Metadata ↔ Unity cross-reference cancelled.")
            return

        entity_label = str(report.get("entity_label", "Selected metadata record"))
        win = tk.Toplevel(self.root)
        win.after_idle(lambda window=win: self._install_control_tooltips(window))
        win.title(f"DB ↔ Unity Evidence — {entity_label}")
        win.geometry("1280x760")
        win.minsize(960, 560)
        win.configure(bg=COLORS["bg"])
        win.columnconfigure(0, weight=1)
        win.rowconfigure(1, weight=3)
        win.rowconfigure(2, weight=2)

        reference_count = int(report.get("metadata_text_reference_count", 0) or 0)
        exact_count = int(report.get("exact_text_match_count", 0) or 0)
        object_identifier_count = int(report.get("object_identifier_match_count", 0) or 0)
        candidate_count = int(report.get("cdn_candidate_count", 0) or 0)
        link_count = int(report.get("link_count", 0) or 0)
        version = report.get("truth_version", "")
        inventory_available = bool(report.get("inventory_available"))
        summary_parts = [
            f"TruthVersion {version}",
            f"{reference_count} DB Japanese field(s)",
            f"{exact_count} exact Unity field match(es)",
            f"{object_identifier_count} Unity object ID token hit(s)",
            f"{candidate_count} CDN candidate(s)",
            f"{link_count} evidence row(s)",
        ]
        if not inventory_available:
            summary_parts.append("Unity text inventory not built")
        if report.get("metadata_text_references_truncated"):
            summary_parts.append("DB text reference cap reached")
        if report.get("cdn_error"):
            summary_parts.append("CDN lookup failed; local text checks retained")
        if report.get("cdn_lookup_skipped"):
            summary_parts.append("No DB identifier; text-only local comparison")
        if report.get("inventory_error"):
            summary_parts.append("Unity inventory could not be searched")
        inspection = report.get("inspection_summary")
        if isinstance(inspection, dict):
            summary_parts.append(
                "Inspection: "
                f"{inspection.get('downloaded', 0)} downloaded / "
                f"{inspection.get('skipped', 0)} skipped / "
                f"{inspection.get('failed_downloads', 0)} failed; "
                f"{inspection.get('indexed_objects', 0)} Unity object(s) indexed"
            )
        ttk.Label(
            win,
            text=" · ".join(summary_parts),
            style="Section.TLabel",
            wraplength=1220,
        ).grid(row=0, column=0, sticky="ew", padx=12, pady=12)

        links = list(report.get("links", []) or [])
        tree = ttk.Treeview(
            win,
            columns=("evidence", "asset", "manifest", "text_count", "object_ids", "matched_by", "path"),
            show="headings",
            selectmode="browse",
        )
        for key, label, width in (
            ("evidence", "Evidence", 200),
            ("asset", "CDN / Unity Bundle", 200),
            ("manifest", "Manifest", 160),
            ("text_count", "Exact Text Fields", 85),
            ("object_ids", "Object ID Hits", 85),
            ("matched_by", "CDN Matched By", 150),
            ("path", "Manifest-relative Path", 280),
        ):
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=75, anchor="w")
        tree.grid(row=1, column=0, sticky="nsew", padx=(12, 0), pady=(0, 6))
        y_scroll = ttk.Scrollbar(win, orient="vertical", command=tree.yview)
        y_scroll.grid(row=1, column=1, sticky="ns", padx=(0, 12), pady=(0, 6))
        tree.configure(yscrollcommand=y_scroll.set)

        for index, link in enumerate(links):
            queries = [
                f"{role}={query}"
                for query, role in zip(
                    link.get("matched_queries", []) or [],
                    link.get("match_roles", []) or [],
                )
            ]
            tree.insert(
                "",
                "end",
                iid=str(index),
                values=(
                    link.get("evidence_label", link.get("evidence_level", "")),
                    link.get("asset_name", ""),
                    link.get("manifest_name", ""),
                    link.get("matched_text_count", 0),
                    link.get("matched_identifier_count", 0),
                    ", ".join(queries),
                    link.get("path", ""),
                ),
            )

        detail = tk.Text(
            win,
            wrap="word",
            bg=COLORS["input_bg"],
            fg=COLORS["text"],
            insertbackground=COLORS["text"],
            relief="flat",
            font=("Consolas", 9) if sys.platform == "win32" else ("Monospace", 9),
            state="disabled",
        )
        detail.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 8))
        detail_scroll = ttk.Scrollbar(win, orient="vertical", command=detail.yview)
        detail_scroll.grid(row=2, column=1, sticky="ns", padx=(0, 12), pady=(0, 8))
        detail.configure(yscrollcommand=detail_scroll.set)

        def _set_detail(value: str) -> None:
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            detail.insert("1.0", value)
            detail.configure(state="disabled")

        def _show_link_detail(_event: Any = None) -> None:
            selected_rows = tree.selection()
            if not selected_rows:
                return
            link = links[int(selected_rows[0])]
            lines = [
                str(link.get("evidence_label", "")),
                "",
                str(link.get("evidence_note", "")),
                "",
                "CDN / bundle provenance:",
                f"  Manifest: {link.get('manifest_name', '')}",
                f"  CDN path: {link.get('path', '')}",
                f"  CDN pool token: {link.get('pool_token', link.get('hash', ''))}",
                f"  Manifest content MD5: {link.get('manifest_content_md5', '')}",
                f"  Expected size: {link.get('expected_size') or link.get('cdn_size') or ''}",
                f"  Actual local size: {link.get('actual_size') or ''}",
                f"  Local MD5: {link.get('local_md5', '')}",
                f"  Local SHA-256: {link.get('local_sha256', '')}",
                f"  TruthVersion: {link.get('truth_version') or version}",
                f"  Local path: {link.get('local_path', '')}",
            ]
            if link.get("matched_queries"):
                lines.extend(["", "DB-derived CDN candidate evidence:"])
                for query, role, evidence in zip(
                    link.get("matched_queries", []) or [],
                    link.get("match_roles", []) or [],
                    link.get("match_evidence", []) or [],
                ):
                    lines.append(f"  {role}={query} — {evidence}")
            if link.get("metadata_fields"):
                lines.extend(["", "Exact master.db source fields:"])
                for item in link["metadata_fields"][:20]:
                    lines.extend([
                        f"  {item.get('source_table')} · {item.get('record_key')}",
                        f"  {item.get('field_path')}: {item.get('source_text')}",
                    ])
                if len(link["metadata_fields"]) > 20:
                    lines.append(
                        f"  … {len(link['metadata_fields']) - 20} more source field(s) omitted from this view"
                    )
            if link.get("unity_identifier_matches"):
                lines.extend(["", "Typed Unity identifier token matches:"])
                for item in link["unity_identifier_matches"][:30]:
                    lines.extend([
                        (
                            f"  {item.get('match_role')}={item.get('matched_query')} · "
                            f"{item.get('object_type')} · path_id={item.get('path_id')}"
                        ),
                        f"  Matched field: {item.get('matched_field')}",
                        f"  Matched value: {item.get('matched_value')}",
                        f"  Object name: {item.get('object_name')}",
                        f"  Container: {item.get('container')}",
                        f"  Script: {item.get('script_namespace') or ''}.{item.get('script_name') or '(not available)'}",
                        f"  DB link note: {item.get('match_evidence')}",
                    ])
                    if item.get("content_parser"):
                        lines.append(
                            f"  Story payload parser: {item.get('content_parser')} · "
                            f"status={item.get('content_parse_status') or 'unknown'}"
                        )
                    if item.get("content_parse_error"):
                        lines.append(f"  Story parse note: {item.get('content_parse_error')}")
                    story_fields = item.get("japanese_text_fields", ()) or ()
                    if story_fields:
                        lines.append("  Parsed Story Japanese source fields:")
                        for field in story_fields[:20]:
                            lines.append(
                                f"    {field.get('field_path')}: {field.get('source_text')}"
                            )
                        if len(story_fields) > 20:
                            lines.append(
                                f"    … {len(story_fields) - 20} more Story field(s) omitted from this view"
                            )
                if len(link["unity_identifier_matches"]) > 30:
                    lines.append(
                        f"  … {len(link['unity_identifier_matches']) - 30} more object identifier match(es) omitted from this view"
                    )
            if link.get("unity_text_matches"):
                lines.extend(["", "Serialized Unity text matches:"])
                for item in link["unity_text_matches"][:20]:
                    lines.extend([
                        (
                            f"  {item.get('object_type')} · path_id={item.get('path_id')} · "
                            f"{item.get('object_name')}"
                        ),
                        f"  Script: {item.get('script_name') or '(not available)'}",
                        f"  Unity field: {item.get('field_path')}",
                        f"  Exact Japanese text: {item.get('source_text')}",
                        f"  Container: {item.get('container')}",
                    ])
                    if item.get("content_parser"):
                        lines.append(
                            f"  Payload parser: {item.get('content_parser')} · "
                            f"status={item.get('content_parse_status') or 'unknown'}"
                        )
                    if item.get("content_parse_error"):
                        lines.append(f"  Parse note: {item.get('content_parse_error')}")
                if len(link["unity_text_matches"]) > 20:
                    lines.append(
                        f"  … {len(link['unity_text_matches']) - 20} more Unity field match(es) omitted from this view"
                    )
            _set_detail("\n".join(lines))

        tree.bind("<<TreeviewSelect>>", _show_link_detail)

        footer = ttk.Frame(win, style="Card.TFrame", padding=8)
        footer.grid(row=3, column=0, columnspan=2, sticky="ew", padx=12, pady=(0, 12))
        footer.columnconfigure(0, weight=1)
        status_messages = [
            str(report.get("evidence_policy", "")),
            "Japanese text matches use exact equality. Object IDs are complete tokens in object_name/container only; their typed DB role is not semantic proof.",
        ]
        if report.get("cdn_error"):
            status_messages.append("CDN manifest lookup error: " + str(report["cdn_error"]))
        if report.get("cdn_lookup_skipped"):
            status_messages.append("No supported DB identifier was found; CDN filename lookup was skipped.")
        if report.get("inventory_error"):
            status_messages.append("Unity inventory error: " + str(report["inventory_error"]))
        inspection = report.get("inspection_summary")
        if isinstance(inspection, dict):
            status_messages.append(
                "Selected bundle inspection: "
                f"{inspection.get('downloaded', 0)} downloaded, "
                f"{inspection.get('skipped', 0)} skipped, "
                f"{inspection.get('failed_downloads', 0)} failed; "
                f"{inspection.get('indexed_bundles', 0)} bundle(s) and "
                f"{inspection.get('indexed_objects', 0)} object(s) indexed."
            )
            if inspection.get("inventory_failures"):
                status_messages.append(
                    f"{inspection['inventory_failures']} inventory indexing warning(s)."
                )
        status_var = tk.StringVar(value=" ".join(item for item in status_messages if item))
        ttk.Label(
            footer,
            textvariable=status_var,
            style="Muted.TLabel",
            wraplength=720,
            justify="left",
        ).grid(row=0, column=0, sticky="w")

        def _export_report() -> None:
            target = filedialog.asksaveasfilename(
                parent=win,
                title="Export DB to Unity Cross-reference Report",
                defaultextension=".json",
                filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
                initialfile="metadata_unity_cross_reference.json",
            )
            if not target:
                return
            output = Path(target)
            temporary = output.with_name(output.name + ".tmp")
            try:
                with temporary.open("w", encoding="utf-8") as stream:
                    json.dump(report, stream, ensure_ascii=False, indent=2, default=str)
                    stream.write("\n")
                os.replace(temporary, output)
            except Exception as exc:
                temporary.unlink(missing_ok=True)
                messagebox.showerror(
                    "Cross-reference Export Failed",
                    str(exc),
                    parent=win,
                )
                return
            messagebox.showinfo(
                "Cross-reference Exported",
                f"Saved {link_count} evidence row(s) to:\n{output}",
                parent=win,
            )

        inspect_button = ttk.Button(
            footer,
            text="Download & Inspect Selected Bundle",
            style="Primary.TButton",
            command=lambda: _inspect_selected_bundle(),
            state="disabled",
        )
        inspect_button.grid(row=0, column=1, sticky="e", padx=(8, 0))
        HoverTooltip(
            inspect_button,
            lambda _event: (
                "Download only the selected identifier-only Unity AssetBundle, inspect its serialized objects "
                "with UnityPy, and refresh the DB ↔ Unity evidence report. Requires UnityPy; audio/video and "
                "bundles already matched by exact Japanese text are not eligible."
            ),
            delay_ms=90,
        )
        ttk.Button(
            footer,
            text="Export Evidence Report (JSON)",
            command=_export_report,
        ).grid(row=0, column=2, sticky="e", padx=(8, 0))

        def _selected_evidence_link() -> dict[str, Any] | None:
            selected_rows = tree.selection()
            if not selected_rows:
                return None
            index = int(selected_rows[0])
            return links[index] if 0 <= index < len(links) else None

        def _update_inspect_button() -> None:
            link = _selected_evidence_link()
            eligible = (
                HAS_UNITYPY
                and metadata_result is not None
                and link is not None
                and str(link.get("evidence_level", "")) == "identifier_candidate"
                and str(link.get("kind", "")) == "asset_bundle"
                and bool(link.get("manifest_name"))
                and bool(link.get("asset_name"))
                and bool(link.get("path"))
            )
            inspect_button.configure(state="normal" if eligible else "disabled")
            if not HAS_UNITYPY:
                status_var.set(
                    "UnityPy is unavailable; this application cannot inspect selected Unity bundles."
                )

        def _inspect_selected_bundle() -> None:
            link = _selected_evidence_link()
            if link is None:
                messagebox.showinfo(
                    "Select a Bundle Candidate",
                    "Select one identifier-only Unity AssetBundle candidate first.",
                    parent=win,
                )
                return
            if not HAS_UNITYPY:
                messagebox.showwarning(
                    "UnityPy Unavailable",
                    "UnityPy is required to inspect serialized AssetBundle contents.",
                    parent=win,
                )
                return
            if metadata_result is None:
                messagebox.showwarning(
                    "Metadata Context Unavailable",
                    "The original Master DB result is no longer available to refresh the cross-reference.",
                    parent=win,
                )
                return
            try:
                target = build_unity_inspection_target(link)
            except ValueError as exc:
                messagebox.showwarning(
                    "Bundle Cannot Be Inspected",
                    str(exc),
                    parent=win,
                )
                return

            size_text = _format_bytes(target.size) if target.size else "unknown size"
            confirmed = messagebox.askyesno(
                "Download & Inspect Selected Bundle",
                (
                    f"Download and inspect only this Unity AssetBundle?\n\n"
                    f"File: {target.asset_name}\n"
                    f"Manifest: {target.manifest_name}\n"
                    f"Path: {target.path}\n"
                    f"TruthVersion: {version}\n"
                    f"Estimated size: {size_text}\n\n"
                    "The application will revalidate the current manifest path/hash, download this one "
                    "target if needed, parse it with UnityPy, update the local inventory, and refresh "
                    "the evidence report. No other candidate will be downloaded."
                ),
                parent=win,
            )
            if not confirmed:
                return
            if self._busy:
                messagebox.showinfo(
                    "Task in Progress",
                    "Finish or cancel the current task before inspecting another AssetBundle.",
                    parent=win,
                )
                return

            run_settings = replace(self.settings)
            inspect_button.configure(state="disabled")
            status_var.set(
                f"Inspecting {target.asset_name}; downloading only this selected AssetBundle..."
            )

            def _task(
                cb: DatamineCallbacks, cancel: threading.Event
            ) -> tuple[DatamineSummary, dict[str, Any] | None]:
                dm = self._get_dataminer(cb, cancel)
                summary = dm.download_cdn_assets(
                    [target],
                    settings=run_settings,
                    callbacks=cb,
                    cancel_event=cancel,
                )
                if summary.cancelled or cancel.is_set():
                    return summary, None
                if cb.on_stage is not None:
                    cb.on_stage("Refreshing exact Japanese text evidence after bundle inspection...")
                refreshed = dm.cross_reference_metadata_with_indexed_unity_text(
                    metadata_result,
                    settings=run_settings,
                    callbacks=cb,
                    cancel_event=cancel,
                )
                if refreshed.get("cancelled"):
                    return summary, None
                refreshed["inspection_summary"] = {
                    "downloaded": summary.downloaded,
                    "skipped": summary.skipped,
                    "failed_downloads": summary.failed_downloads,
                    "indexed_bundles": summary.asset_inventory_indexed_bundles,
                    "indexed_objects": summary.asset_inventory_indexed_objects,
                    "inventory_failures": summary.asset_inventory_failures,
                    "errors": list(summary.errors),
                }
                return summary, refreshed

            def _report_window_open() -> bool:
                try:
                    return bool(win.winfo_exists())
                except tk.TclError:
                    return False

            def _done(
                outcome: tuple[DatamineSummary, dict[str, Any] | None]
            ) -> None:
                summary, refreshed = outcome
                self._on_pipeline_finished(summary)
                if refreshed is None:
                    if _report_window_open():
                        status_var.set(
                            "Bundle inspection cancelled; the current evidence report is unchanged."
                        )
                        _update_inspect_button()
                    else:
                        self.stage_var.set("Selected bundle inspection was cancelled.")
                    return
                if _report_window_open():
                    win.destroy()
                    self._show_metadata_unity_cross_reference(refreshed, metadata_result)
                else:
                    self.stage_var.set(
                        "Selected AssetBundle inspection completed. Select the same Master DB record "
                        "and rerun Cross-check DB ↔ Unity Text to view the refreshed evidence."
                    )

            def _error(exc: Exception) -> None:
                if _report_window_open():
                    status_var.set(f"Bundle inspection failed: {type(exc).__name__}: {exc}")
                    _update_inspect_button()
                    messagebox.showerror(
                        "Selected Bundle Inspection Failed",
                        str(exc),
                        parent=win,
                    )
                else:
                    self.stage_var.set(f"Selected bundle inspection failed: {type(exc).__name__}: {exc}")

            self._run_in_background(
                _task,
                on_done=_done,
                on_error=_error,
                show_log=True,
            )

        def _on_link_selection_changed(_event: Any = None) -> None:
            _show_link_detail()
            _update_inspect_button()

        tree.bind("<<TreeviewSelect>>", _on_link_selection_changed)
        if links:
            _update_inspect_button()

        if links:
            first = tree.get_children()[0]
            tree.selection_set(first)
            tree.focus(first)
            _show_link_detail()
            _update_inspect_button()
        else:
            note_parts = [
                "No cross-reference row was found.",
                f"DB Japanese source fields collected: {reference_count}.",
                f"CDN filename candidates: {candidate_count}.",
            ]
            if report.get("cdn_error"):
                note_parts.append("CDN manifest lookup failed: " + str(report["cdn_error"]))
            if report.get("inventory_error"):
                note_parts.append("Unity inventory search failed: " + str(report["inventory_error"]))
            if not inventory_available:
                note_parts.append(
                    "Build the local Unity text inventory with a content-aware bundle inspection first."
                )
            elif not reference_count:
                note_parts.append(
                    "The selected master.db row did not contain Japanese scalar text fields to compare."
                )
            else:
                note_parts.append(
                    "No exact source-text string was found in the active TruthVersion inventory."
                )
            _set_detail("\n".join(note_parts))

    def _start_metadata_asset_search(self) -> None:
        if not self._require_master_db():
            return
        selected = self.metadata_tree.selection()
        if not selected:
            messagebox.showinfo(
                "Select a Metadata Record",
                "Select one Master DB result first, then search for related CDN files.",
            )
            return
        try:
            result = self._metadata_results[int(selected[0])]
            plan = build_metadata_search_plan(result)
        except (IndexError, ValueError) as exc:
            messagebox.showwarning("Cannot Resolve CDN Search", str(exc))
            return

        self._set_metadata_detail(
            f"{plan.entity_label}\n\n{plan.explanation}\n\n"
            "Searching CDN manifests reads filenames only; it does not download game assets. "
            "The local Unity inventory is searched separately when it exists. Its matches are "
            "name/path candidates, not verified database relationships."
        )

        def _task(
            cb: DatamineCallbacks, cancel: threading.Event
        ) -> tuple[list[MetadataAssetMatch], list[dict[str, object]] | None]:
            dm = self._get_dataminer(cb, cancel)
            queries = plan.search_queries
            typed_queries = plan.typed_queries
            matches = dm.find_cdn_asset_queries(
                typed_queries,
                limit=500,
                settings=self.settings,
                callbacks=cb,
                cancel_event=cancel,
            )

            indexed_objects: list[dict[str, object]] | None
            try:
                indexed_objects = dm.find_indexed_unity_objects(
                    queries,
                    limit=300,
                    settings=self.settings,
                )
            except Exception as exc:
                indexed_objects = None
                if cb.on_log is not None:
                    cb.on_log(
                        "warn",
                        "[ASSET INVENTORY] Local object search failed: "
                        f"{type(exc).__name__}: {exc}",
                    )
            return matches, indexed_objects

        def _done(
            result_pair: tuple[
                list[MetadataAssetMatch], list[dict[str, object]] | None
            ]
        ) -> None:
            matches, indexed_objects = result_pair
            self._show_metadata_asset_matches(matches, plan, indexed_objects)

        self._run_in_background(_task, on_done=_done)

    def _show_metadata_asset_matches(
        self,
        matches: list[MetadataAssetMatch],
        plan: Any,
        indexed_objects: list[dict[str, object]] | None = None,
    ) -> None:
        if not matches and not indexed_objects:
            inventory_path = self.settings.resolve_output_dir() / ".kyouka_asset_inventory.sqlite3"
            if indexed_objects is None and inventory_path.is_file():
                inventory_note = (
                    "The local Unity inventory exists, but it could not be searched. "
                    "Check the Log tab for the inventory error."
                )
            elif indexed_objects is None:
                inventory_note = (
                    "No local Unity object inventory has been generated yet. "
                    "Run a content-aware preview/download (any profile other than All) "
                    "to inspect local bundles and build it."
                )
            else:
                inventory_note = (
                    "The local inventory was searched, but no object or container name "
                    "contained the selected identifiers."
                )
            self._set_metadata_detail(
                f"{plan.entity_label}\n\n{plan.explanation}\n\n"
                "No CDN filename match was found in the readable manifests for the current "
                "TruthVersion. The Japanese text is already in master.db and can be exported "
                "with Export Translation Entries or Export All Japanese Text. CDN lookup is "
                "only for supporting voices, images, and bundles; a missing filename match "
                "does not make the database text unavailable.\n\n"
                f"{inventory_note}"
            )
            messagebox.showinfo(
                "No Related Resource Matches",
                "No CDN filename matches or indexed Unity object candidates were found. "
                "The database text can still be exported as translation entries.",
            )
            return

        object_count = len(indexed_objects or [])
        if indexed_objects is None:
            object_tab_label = "Indexed Unity objects (not built)"
        else:
            object_tab_label = f"Indexed Unity objects ({object_count})"

        win = tk.Toplevel(self.root)
        win.after_idle(lambda window=win: self._install_control_tooltips(window))
        win.title(f"Resource References — {plan.entity_label}")
        win.geometry("1220x680")
        win.minsize(900, 520)
        win.configure(bg=COLORS["bg"])
        win.columnconfigure(0, weight=1)
        win.rowconfigure(0, weight=1)

        tabs = ttk.Notebook(win)
        tabs.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)
        cdn_tab = ttk.Frame(tabs, style="Card.TFrame")
        object_tab = ttk.Frame(tabs, style="Card.TFrame")
        tabs.add(cdn_tab, text=f"CDN filename matches ({len(matches)})")
        tabs.add(object_tab, text=object_tab_label)

        # CDN manifest filename matches remain exact, downloadable manifest targets.
        cdn_tab.columnconfigure(0, weight=1)
        cdn_tab.rowconfigure(1, weight=1)
        ttk.Label(
            cdn_tab,
            text=(
                f"{len(matches)} CDN filename match(es) for the selected identifiers. "
                "These entries are verified against the active TruthVersion manifests."
                if matches
                else "No matching filename was found in the active CDN manifests."
            ),
            style="Section.TLabel",
            wraplength=1050,
        ).grid(row=0, column=0, columnspan=2, sticky="ew", padx=12, pady=12)

        tree = ttk.Treeview(
            cdn_tab,
            columns=("manifest", "asset", "matched_by", "path", "kind", "size"),
            show="headings",
            selectmode="extended",
        )
        for key, label, width in (
            ("manifest", "CDN Manifest", 160),
            ("asset", "Target File", 260),
            ("matched_by", "Matched By", 190),
            ("path", "Manifest-relative Path", 330),
            ("kind", "Type", 85),
            ("size", "Size", 90),
        ):
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=70, anchor="w")
        scroll = ttk.Scrollbar(cdn_tab, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.grid(row=1, column=0, sticky="nsew", padx=(12, 0), pady=(0, 8))
        scroll.grid(row=1, column=1, sticky="ns", padx=(0, 12), pady=(0, 8))
        for index, match in enumerate(matches):
            tree.insert(
                "",
                "end",
                iid=str(index),
                values=(
                    match.manifest_name,
                    match.asset_name,
                    ", ".join(
                        f"{role}={query}"
                        for query, role in zip(match.matched_queries, match.match_roles)
                    ),
                    match.path,
                    match.kind,
                    _format_bytes(match.size),
                ),
            )

        footer = ttk.Frame(cdn_tab, style="Card.TFrame", padding=8)
        footer.grid(row=2, column=0, columnspan=2, sticky="ew", padx=12, pady=(0, 12))
        status_var = tk.StringVar(
            value=(
                "Double-click a match to queue that exact manifest path/hash for Download. "
                "Use the filename handoff only when a regex filter is needed."
                if matches
                else "There are no CDN targets to queue or download."
            )
        )
        ttk.Label(footer, textvariable=status_var, style="Muted.TLabel", wraplength=1120).pack(side="left")

        def _on_candidate_select(_event: Any = None) -> None:
            selected_ids = tree.selection()
            if not selected_ids:
                return
            match = matches[int(selected_ids[0])]
            matched_by = ", ".join(
                f"{role}={query}"
                for query, role in zip(match.matched_queries, match.match_roles)
            ) or "unclassified identifier"
            evidence = " ".join(dict.fromkeys(match.match_evidence))
            status_var.set(
                f"Matched by {matched_by}. {evidence} "
                "A filename match is a candidate, not proof of semantic ownership."
            )

        tree.bind("<<TreeviewSelect>>", _on_candidate_select)

        def _use_target_index(index: int) -> None:
            if not 0 <= index < len(matches):
                return
            match = matches[index]
            same_name_matches = [
                item for item in matches
                if item.kind == match.kind
                and item.manifest_name == match.manifest_name
                and item.asset_name == match.asset_name
            ]
            if len(same_name_matches) > 1:
                messagebox.showwarning(
                    "Filename Is Not Unique",
                    "This manifest contains multiple entries with the same displayed filename "
                    "but different paths or hashes. A filename-only Download filter would "
                    "select more than one item. Use Download Selected CDN Files instead; "
                    "that action verifies the selected manifest path and hash.",
                    parent=win,
                )
                return
            if self._apply_exact_download_target(
                match.manifest_name, match.asset_name, source="Master DB Metadata"
            ):
                win.destroy()

        def _use_selected_target() -> None:
            selected_ids = tree.selection()
            if not selected_ids:
                messagebox.showinfo(
                    "Select a CDN Match",
                    "Select one metadata-related CDN match first.",
                    parent=win,
                )
                return
            _use_target_index(int(selected_ids[0]))

        def _on_candidate_double_click(event: Any) -> str | None:
            row = tree.identify_row(event.y)
            if not row:
                return None
            self._queue_metadata_targets([matches[int(row)]])
            win.destroy()
            return "break"

        tree.bind("<Double-1>", _on_candidate_double_click)

        def _queue_selected() -> None:
            selected_ids = tree.selection()
            if not selected_ids:
                messagebox.showinfo(
                    "Select CDN Files",
                    "Select one or more related CDN files first.",
                    parent=win,
                )
                return
            chosen = [matches[int(item)] for item in selected_ids]
            added = self._queue_metadata_targets(chosen)
            status_var.set(
                f"Queued {added} new exact target(s). The queue is available in the Download tab."
            )
            win.destroy()

        def _download_selected() -> None:
            selected_ids = tree.selection()
            if not selected_ids:
                messagebox.showinfo(
                    "Select CDN Files",
                    "Select at least one CDN file from the list.",
                    parent=win,
                )
                return
            chosen = [matches[int(item)] for item in selected_ids]
            estimate = sum(match.size for match in chosen)
            if not messagebox.askyesno(
                "Confirm Targeted CDN Download",
                f"Download {len(chosen)} selected file(s)?\nEstimated total: {_format_bytes(estimate)}",
                parent=win,
            ):
                return
            run_settings = replace(self.settings)

            def _task(cb: DatamineCallbacks, cancel: threading.Event) -> DatamineSummary:
                dm = self._get_dataminer(cb, cancel)
                return dm.download_cdn_assets(
                    chosen, settings=run_settings, callbacks=cb, cancel_event=cancel,
                )

            def _done(summary: DatamineSummary) -> None:
                status_var.set(
                    f"Finished · downloaded {summary.downloaded}, skipped {summary.skipped}, "
                    f"failed {summary.failed_downloads}, converted {summary.converted}"
                )
                self._on_pipeline_finished(summary)

            self._run_in_background(_task, on_done=_done, show_log=True)

        if matches:
            ttk.Button(
                footer,
                text="Download Selected CDN Files",
                style="Primary.TButton",
                command=_download_selected,
            ).pack(side="right")
            ttk.Button(
                footer,
                text="Add Selected to Download Queue",
                style="Primary.TButton",
                command=_queue_selected,
            ).pack(side="right", padx=(0, 8))
            ttk.Button(
                footer,
                text="Use as Download Target",
                command=_use_selected_target,
            ).pack(side="right", padx=(0, 8))

        # Local Unity hits are a separate, explicitly heuristic/candidate view.
        object_tab.columnconfigure(0, weight=1)
        object_tab.rowconfigure(1, weight=1)
        if indexed_objects is None:
            note = (
                "The local object inventory has not been generated. Run a content-aware "
                "preview/download using a profile other than All to inspect local bundles. "
                "This inventory is optional and is stored in the selected output folder."
            )
            ttk.Label(
                object_tab,
                text=note,
                style="Muted.TLabel",
                wraplength=1050,
                justify="left",
            ).grid(row=0, column=0, sticky="ew", padx=14, pady=16)
        elif not indexed_objects:
            ttk.Label(
                object_tab,
                text=(
                    "The local inventory exists, but no indexed object name, container path, "
                    "or bundle filename contained the selected identifiers."
                ),
                style="Muted.TLabel",
                wraplength=1050,
                justify="left",
            ).grid(row=0, column=0, sticky="ew", padx=14, pady=16)
        else:
            ttk.Label(
                object_tab,
                text=(
                    f"{len(indexed_objects)} local object candidate(s). These are literal "
                    "identifier/name/path matches only; they are not proof of a semantic "
                    "Master DB relationship. Inspect the bundle before treating a match as verified."
                ),
                style="Section.TLabel",
                wraplength=1050,
            ).grid(row=0, column=0, sticky="ew", padx=12, pady=12)

            object_tree = ttk.Treeview(
                object_tab,
                columns=(
                    "matched", "object", "type", "script", "japanese_fields",
                    "path_id", "truth_version", "bundle", "manifest", "cdn_path",
                    "container", "local_path",
                ),
                show="headings",
                selectmode="browse",
            )
            object_columns = (
                ("matched", "Matched IDs", 125),
                ("object", "Unity Object Name", 190),
                ("type", "Unity Type", 115),
                ("script", "Script Class", 180),
                ("japanese_fields", "Japanese Fields", 95),
                ("path_id", "Path ID", 85),
                ("truth_version", "TruthVersion", 100),
                ("bundle", "Original Bundle Filename", 230),
                ("manifest", "Manifest", 190),
                ("cdn_path", "CDN-relative Path", 270),
                ("container", "Unity Container", 330),
                ("local_path", "Local Bundle Path", 330),
            )
            for key, label, width in object_columns:
                object_tree.heading(key, text=label)
                object_tree.column(key, width=width, minwidth=70, anchor="w")
            y_scroll = ttk.Scrollbar(object_tab, orient="vertical", command=object_tree.yview)
            x_scroll = ttk.Scrollbar(object_tab, orient="horizontal", command=object_tree.xview)
            object_tree.configure(
                yscrollcommand=y_scroll.set,
                xscrollcommand=x_scroll.set,
            )
            object_tree.grid(row=1, column=0, sticky="nsew", padx=(12, 0), pady=(0, 0))
            y_scroll.grid(row=1, column=1, sticky="ns", padx=(0, 12), pady=(0, 0))
            x_scroll.grid(row=2, column=0, sticky="ew", padx=(12, 0), pady=(0, 8))
            object_status = tk.StringVar(
                value="Select a candidate and copy its local bundle path for inspection."
            )
            object_footer = ttk.Frame(object_tab, style="Card.TFrame", padding=8)
            object_footer.grid(row=3, column=0, columnspan=2, sticky="ew", padx=12, pady=(0, 12))
            ttk.Label(
                object_footer, textvariable=object_status, style="Muted.TLabel"
            ).pack(side="left")

            def _copy_selected_local_path() -> None:
                selected_ids = object_tree.selection()
                if not selected_ids:
                    messagebox.showinfo(
                        "Select a Unity Object",
                        "Select an indexed object first.",
                        parent=win,
                    )
                    return
                row = indexed_objects[int(selected_ids[0])]
                local_path = str(row.get("local_path", "") or "")
                if not local_path:
                    object_status.set("No local path was recorded for this inventory row.")
                    return
                self.root.clipboard_clear()
                self.root.clipboard_append(local_path)
                object_status.set("Copied local bundle path.")

            ttk.Button(
                object_footer,
                text="Copy Local Bundle Path",
                command=_copy_selected_local_path,
            ).pack(side="right")
            for index, row in enumerate(indexed_objects):
                matched_queries = row.get("matched_queries", ())
                object_tree.insert(
                    "",
                    "end",
                    iid=str(index),
                    values=(
                        ", ".join(str(item) for item in matched_queries)
                        if isinstance(matched_queries, (list, tuple))
                        else str(matched_queries),
                        row.get("object_name") or "(name unavailable)",
                        row.get("object_type", ""),
                        ".".join(
                            item for item in (
                                str(row.get("script_namespace", "") or ""),
                                str(row.get("script_name", "") or ""),
                            ) if item
                        ),
                        row.get("japanese_text_count", 0),
                        row.get("path_id", ""),
                        row.get("truth_version", ""),
                        row.get("original_name", ""),
                        row.get("manifest_name", ""),
                        row.get("raw_path", ""),
                        row.get("container", ""),
                        row.get("local_path", ""),
                    ),
                )

    @staticmethod
    def _metadata_match_identity(match: MetadataAssetMatch) -> tuple[str, str, str, str, str]:
        return (
            match.manifest_name.casefold(),
            match.path.replace("\\", "/").casefold(),
            match.hash.casefold(),
            match.asset_name.casefold(),
            match.kind.casefold(),
        )

    def _refresh_metadata_queue_controls(self) -> None:
        queue_items = getattr(self, "_metadata_download_queue", [])
        count = len(queue_items)
        if hasattr(self, "btn_metadata_queue"):
            self.btn_metadata_queue.configure(
                text=f"Download Metadata ({count})",
                state="normal" if count else "disabled",
            )
        if hasattr(self, "btn_clear_metadata_queue"):
            self.btn_clear_metadata_queue.configure(
                state="normal" if count else "disabled"
            )

    def _queue_metadata_targets(self, matches: list[MetadataAssetMatch]) -> int:
        """Add exact manifest/path/hash identities to the Download workspace queue."""
        if getattr(self, "_busy", False):
            return 0
        queue_items = getattr(self, "_metadata_download_queue", None)
        if queue_items is None:
            queue_items = []
            self._metadata_download_queue = queue_items
        existing = {self._metadata_match_identity(item) for item in queue_items}
        added = 0
        for match in matches:
            identity = self._metadata_match_identity(match)
            if identity in existing:
                continue
            queue_items.append(match)
            existing.add(identity)
            added += 1
        self._refresh_metadata_queue_controls()
        if hasattr(self, "notebook") and hasattr(self, "download_tab"):
            self.notebook.select(self.download_tab)
        if added:
            total = len(queue_items)
            self.stage_var.set(
                f"Added {added} exact Metadata target(s) to Download Queue ({total} queued)."
            )
            self._append_log(
                "info",
                f"Added {added} exact Metadata CDN target(s) to the Download queue; "
                "manifest path and hash are retained.",
            )
        else:
            self.stage_var.set("The selected Metadata target(s) are already in the Download Queue.")
        return added

    def _clear_metadata_queue(self) -> None:
        if getattr(self, "_busy", False):
            return
        self._metadata_download_queue.clear()
        self._refresh_metadata_queue_controls()
        self.stage_var.set("Metadata Download Queue cleared.")
        self._append_log("info", "Cleared the exact Metadata Download queue.")

    def _download_metadata_queue(self) -> None:
        if self._busy:
            messagebox.showinfo(
                "Task In Progress",
                "Wait for the current task to finish before starting the Metadata queue.",
            )
            return
        queued = list(getattr(self, "_metadata_download_queue", []))
        if not queued:
            return
        estimate = sum(max(0, int(match.size)) for match in queued)
        if not messagebox.askyesno(
            "Download Exact Metadata Targets",
            f"Download {len(queued):,} exact CDN target(s)?\n"
            f"Estimated total: {_format_bytes(estimate)}\n\n"
            "Each target will be revalidated against its manifest path and hash.",
        ):
            return
        run_settings = replace(self.settings)

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> DatamineSummary:
            dm = self._get_dataminer(cb, cancel)
            return dm.download_cdn_assets(
                queued,
                settings=run_settings,
                callbacks=cb,
                cancel_event=cancel,
            )

        def _done(summary: DatamineSummary) -> None:
            if not summary.cancelled and summary.failed_downloads == 0:
                completed_ids = {self._metadata_match_identity(item) for item in queued}
                self._metadata_download_queue = [
                    item for item in self._metadata_download_queue
                    if self._metadata_match_identity(item) not in completed_ids
                ]
                self._append_log(
                    "success",
                    f"Completed the Metadata queue ({len(queued)} target(s)); "
                    "downloaded/skipped files are no longer queued.",
                )
            else:
                self._append_log(
                    "warn",
                    "Metadata queue retained because the run was cancelled or some downloads failed.",
                )
            self._refresh_metadata_queue_controls()
            self._on_pipeline_finished(summary)

        self._run_in_background(_task, on_done=_done, show_log=True)

    def _show_selected_metadata_record(self, _event: Any = None) -> None:
        selected = self.metadata_tree.selection()
        if not selected:
            return
        try:
            result = self._metadata_results[int(selected[0])]
        except (IndexError, ValueError):
            return

        lines = [
            f"Source table: {result.table_name}",
            f"Record key: {result.key or '(no common ID column detected)'}",
            "",
        ]
        if result.derived:
            if "Resolved skill actions" in result.derived:
                heading = "Skill interpretation and level calculations"
            elif "Story category" in result.derived:
                heading = "Story ID interpretation (derived from DB relationships)"
            elif "Related unit data for CDN search" in result.derived:
                heading = "Related character asset identifiers"
            else:
                heading = "Related database annotations"
            lines.extend([heading, ""])
            for name, value in result.derived.items():
                if isinstance(value, (dict, list, tuple)):
                    display = json.dumps(value, ensure_ascii=False, indent=2, default=str)
                else:
                    display = str(value)
                lines.append(f"{name}\n{display}\n")
            lines.append("Original database records\n")
        for name, value in result.values.items():
            if isinstance(value, bytes):
                display = f"<binary value: {len(value)} bytes>"
            elif value is None:
                display = "NULL"
            elif isinstance(value, (dict, list, tuple)):
                display = json.dumps(value, ensure_ascii=False, indent=2, default=str)
            else:
                display = str(value)
            lines.append(f"{name}\n{display}\n")
        self._set_metadata_detail("\n".join(lines))

    def _set_metadata_detail(self, content: str) -> None:
        self.metadata_detail_text.configure(state="normal")
        self.metadata_detail_text.delete("1.0", "end")
        self.metadata_detail_text.insert("1.0", content)
        self.metadata_detail_text.configure(state="disabled")

    def _start_metadata_audit(self) -> None:
        if not self._require_master_db():
            return
        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> MetadataAudit:
            if cancel.is_set():
                raise RuntimeError("Metadata audit cancelled.")
            cb.on_stage("Auditing expected master.db metadata tables and columns...")
            dm = self._get_dataminer(cb, cancel)
            return dm.get_metadata_catalog().audit()

        self._run_in_background(_task, on_done=self._show_metadata_audit)

    def _show_metadata_audit(self, audit: MetadataAudit) -> None:
        win = tk.Toplevel(self.root)
        win.after_idle(lambda window=win: self._install_control_tooltips(window))
        win.title("Master DB — Expected Metadata Coverage")
        win.geometry("940x560")
        win.minsize(760, 420)
        win.configure(bg=COLORS["bg"])
        win.columnconfigure(0, weight=1)
        win.rowconfigure(1, weight=1)

        missing = len(audit.missing_required)
        warnings = len(audit.warnings)
        status = (
            f"{'CORE METADATA COMPLETE' if audit.is_complete else 'CORE METADATA INCOMPLETE'}"
            f" · {audit.total_tables:,} total database tables"
            f" · {missing} required issue(s)"
            f" · {warnings} optional/release-specific warning(s)"
        )
        ttk.Label(
            win,
            text=status,
            style="Section.TLabel" if audit.is_complete else "MutedBg.TLabel",
            wraplength=900,
        ).grid(row=0, column=0, sticky="ew", padx=12, pady=12)

        tree = ttk.Treeview(
            win,
            columns=("group", "table", "required", "rows", "status", "missing"),
            show="headings",
        )
        columns = (
            ("group", "Metadata Category", 250),
            ("table", "Actual Table", 160),
            ("required", "Required", 75),
            ("rows", "Rows", 90),
            ("status", "Status", 100),
            ("missing", "Missing Columns", 220),
        )
        for key, label, width in columns:
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=70, anchor="w")
        scroll = ttk.Scrollbar(win, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.grid(row=1, column=0, sticky="nsew", padx=(12, 0), pady=(0, 12))
        scroll.grid(row=1, column=1, sticky="ns", padx=(0, 12), pady=(0, 12))

        for entry in audit.entries:
            tree.insert(
                "",
                "end",
                values=(
                    entry.label,
                    entry.table_name or "—",
                    "Yes" if entry.required else "Optional",
                    f"{entry.row_count:,}" if entry.row_count is not None else "—",
                    entry.status,
                    ", ".join(entry.missing_columns),
                ),
                tags=(entry.status.lower(),),
            )
        tree.tag_configure("ok", foreground=COLORS["success"])
        tree.tag_configure("missing", foreground=COLORS["danger"])
        tree.tag_configure("incomplete", foreground=COLORS["danger"])

        ttk.Button(win, text="Close", command=win.destroy).grid(
            row=2, column=0, sticky="e", padx=12, pady=(0, 12)
        )

    def _start_metadata_inventory(self) -> None:
        if not self._require_master_db():
            return
        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> list[dict[str, Any]]:
            if cancel.is_set():
                raise RuntimeError("Database inventory cancelled.")
            cb.on_stage("Reading the complete SQLite table inventory...")
            dm = self._get_dataminer(cb, cancel)
            return dm.get_metadata_catalog().table_inventory(limit=2000)

        self._run_in_background(_task, on_done=self._show_metadata_inventory)

    def _show_metadata_inventory(self, tables: list[dict[str, Any]]) -> None:
        win = tk.Toplevel(self.root)
        win.after_idle(lambda window=win: self._install_control_tooltips(window))
        win.title(f"Master DB — All Tables ({len(tables):,})")
        win.geometry("820x580")
        win.minsize(680, 440)
        win.configure(bg=COLORS["bg"])
        win.columnconfigure(0, weight=1)
        win.rowconfigure(1, weight=1)

        filter_var = tk.StringVar()
        top = ttk.Frame(win, style="Card.TFrame", padding=8)
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=12)
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="Filter table name:", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        ttk.Entry(top, textvariable=filter_var).grid(
            row=0, column=1, sticky="ew"
        )

        tree = ttk.Treeview(
            win,
            columns=("table", "count", "columns"),
            show="headings",
        )
        tree.heading("table", text="Table Name")
        tree.heading("count", text="Columns")
        tree.heading("columns", text="Column Names")
        tree.column("table", width=230, anchor="w")
        tree.column("count", width=80, anchor="center", stretch=False)
        tree.column("columns", width=460, anchor="w")
        scroll = ttk.Scrollbar(win, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.grid(row=1, column=0, sticky="nsew", padx=(12, 0), pady=(0, 12))
        scroll.grid(row=1, column=1, sticky="ns", padx=(0, 12), pady=(0, 12))

        def _refill(*_args: Any) -> None:
            needle = filter_var.get().casefold().strip()
            for item in tree.get_children():
                tree.delete(item)
            for info in tables:
                if needle and needle not in info["table_name"].casefold():
                    continue
                tree.insert(
                    "",
                    "end",
                    values=(
                        info["table_name"],
                        info["column_count"],
                        ", ".join(info["columns"]),
                    ),
                )

        filter_var.trace_add("write", _refill)
        _refill()
        ttk.Button(win, text="Close", command=win.destroy).grid(
            row=2, column=0, sticky="e", padx=12, pady=(0, 12)
        )

    def _start_metadata_comment_inventory(self) -> None:
        if not self._require_master_db():
            return
        def _task(
            cb: DatamineCallbacks, cancel: threading.Event
        ) -> list[dict[str, Any]]:
            if cancel.is_set():
                raise RuntimeError("Comment field discovery cancelled.")
            cb.on_stage(
                "Discovering comment/text-like columns across all master.db tables..."
            )
            dm = self._get_dataminer(cb, cancel)
            return dm.get_metadata_catalog().comment_field_inventory(limit=5000)

        self._run_in_background(
            _task, on_done=self._show_metadata_comment_inventory
        )

    def _show_metadata_comment_inventory(
        self, fields: list[dict[str, Any]]
    ) -> None:
        win = tk.Toplevel(self.root)
        win.after_idle(lambda window=win: self._install_control_tooltips(window))
        win.title(f"Master DB — Discovered Comment/Text Fields ({len(fields):,})")
        win.geometry("900x580")
        win.minsize(720, 440)
        win.configure(bg=COLORS["bg"])
        win.columnconfigure(0, weight=1)
        win.rowconfigure(2, weight=1)

        ttk.Label(
            win,
            text=(
                "Automatic schema-name discovery. These are candidate fields, not a guarantee "
                "that every field contains player-facing dialogue. Review the table, column, "
                "and non-empty row count before adding a new curated category."
            ),
            style="Muted.TLabel",
            wraplength=860,
            justify="left",
        ).grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 8))

        filter_var = tk.StringVar()
        top = ttk.Frame(win, style="Card.TFrame", padding=8)
        top.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 8))
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="Filter table / column:", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        ttk.Entry(top, textvariable=filter_var).grid(
            row=0, column=1, sticky="ew"
        )

        tree = ttk.Treeview(
            win,
            columns=("table", "column", "type", "rows"),
            show="headings",
        )
        for key, label, width in (
            ("table", "Table", 270),
            ("column", "Candidate Field", 220),
            ("type", "SQLite Type", 120),
            ("rows", "Non-empty Rows", 120),
        ):
            tree.heading(key, text=label)
            tree.column(
                key,
                width=width,
                minwidth=70,
                anchor="w" if key != "rows" else "e",
            )
        scroll = ttk.Scrollbar(win, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.grid(row=2, column=0, sticky="nsew", padx=(12, 0), pady=(0, 12))
        scroll.grid(row=2, column=1, sticky="ns", padx=(0, 12), pady=(0, 12))

        def _refill(*_args: Any) -> None:
            needle = filter_var.get().casefold().strip()
            for item in tree.get_children():
                tree.delete(item)
            for field in fields:
                searchable = (
                    f"{field['table_name']} {field['column_name']} "
                    f"{field['declared_type']}"
                ).casefold()
                if needle and needle not in searchable:
                    continue
                tree.insert(
                    "",
                    "end",
                    values=(
                        field["table_name"],
                        field["column_name"],
                        field["declared_type"] or "(unspecified)",
                        f"{field['non_empty_rows']:,}",
                    ),
                )

        filter_var.trace_add("write", _refill)
        _refill()
        ttk.Button(win, text="Close", command=win.destroy).grid(
            row=3, column=0, sticky="e", padx=12, pady=(0, 12)
        )

    def _on_master_db_source_changed(self, _event: Any = None) -> None:
        """Enable the custom HTTPS URL entry only when Custom URL is selected."""
        if hasattr(self, "master_db_custom_url_entry"):
            self.master_db_custom_url_entry.configure(
                state="normal" if self.set_master_db_source.get() == "Custom URL" else "disabled"
            )

    def _save_settings_from_tab(self) -> None:
        """Validate, persist, and apply every field from the Settings tab."""
        try:
            output_raw = self.set_output_dir.get().strip() or str(APP_ROOT)
            output_path = Path(output_raw).expanduser()
            if not output_path.is_absolute():
                output_path = APP_ROOT / output_path
            output_path = output_path.resolve()
            output_path.mkdir(parents=True, exist_ok=True)

            version_raw = self.set_version.get().strip()
            if version_raw.lower() in ("", "auto"):
                version = None
            elif version_raw.isdigit():
                version = int(version_raw)
            else:
                raise ValueError("TruthVersion must be a number or 'auto'.")

            mode = DownloadMode(self.set_mode.get()).value
            image_format = normalize_image_format(self.set_img_fmt.get().strip() or ".png")

            selected_source = (
                "custom" if self.set_master_db_source.get() == "Custom URL" else "robo_ninon"
            )
            candidate_settings = replace(
                self.settings,
                master_db_source=selected_source,
                master_db_custom_url=self.set_master_db_custom_url.get().strip(),
            )
            DatabaseUpdater.for_settings(candidate_settings)

            updated = replace(
                candidate_settings,
                output_dir=str(output_path),
                vgmstream_path=self.set_vgm_path.get().strip(),
                usmtoolkit_path=self.set_usm_path.get().strip(),
                max_workers=max(1, min(MAX_DOWNLOAD_WORKERS, int(self.set_workers.get()))),
                max_convert_workers=max(
                    1,
                    min(MAX_CONVERSION_WORKERS, available_cpu_count(), int(self.set_convert_workers.get())),
                ),
                connect_timeout=max(3, int(self.set_conn_timeout.get())),
                read_timeout=max(5, int(self.set_read_timeout.get())),
                max_retries=max(0, min(10, int(self.set_retries.get()))),
                converter_timeout=max(10, int(self.set_conv_timeout.get())),
                version=version,
                download_mode=mode,
                image_format=image_format,
                enable_convert=bool(self.set_enable_conv.get()),
                convert_images=bool(self.set_conv_img.get()),
                convert_storydata=bool(self.set_conv_story.get()),
                convert_text=bool(self.set_conv_text.get()),
                convert_spine=bool(self.set_conv_spine.get()),
                convert_audio=bool(self.set_conv_audio.get()),
                convert_video=bool(self.set_conv_video.get()),
            )
            updated.save()
        except (OSError, TypeError, ValueError, DatabaseUpdateError) as exc:
            messagebox.showerror("Unable to Save Settings", str(exc))
            self._append_log("error", f"Settings were not saved: {exc}")
            return

        self.settings = updated
        Config.image_format = updated.image_format
        self.version_var.set(str(updated.version) if updated.version is not None else "auto")

        # Drop cached objects bound to the previous version/output directory.
        with self._dm_lock:
            self._dm = None
        self._last_preview = None
        self._last_preview_key = None
        self._sync_settings_to_widgets()
        self._refresh_tool_badges()
        self._refresh_master_db_status()
        self._append_log(
            "success",
            f"Settings saved to {SETTINGS_PATH} | Output: {updated.resolve_output_dir()}",
        )
        messagebox.showinfo(
            "Saved",
            f"Settings were saved successfully.\n\nOutput folder:\n{updated.resolve_output_dir()}",
        )

    def _reset_settings_to_default(self) -> None:
        defaults = RuntimeSettings()
        try:
            defaults.save()
        except OSError as exc:
            messagebox.showerror("Unable to Reset Settings", str(exc))
            self._append_log("error", f"Settings reset failed: {exc}")
            return
        self.settings = defaults
        Config.image_format = defaults.image_format
        with self._dm_lock:
            self._dm = None
        self._last_preview = None
        self._last_preview_key = None
        self._sync_settings_to_widgets()
        self._refresh_tool_badges()
        self._refresh_master_db_status()
        self._append_log("info", f"Settings were reset to defaults and saved to {SETTINGS_PATH}.")

    def _refresh_tool_badges(self) -> None:
        vgm_ok = self.settings.resolve_vgmstream_path() is not None
        usm_ok = self.settings.resolve_usmtoolkit_path() is not None

        def _style_badge(lbl: tk.Label, name: str, ok: bool) -> None:
            if ok:
                lbl.configure(text=f"{name}: OK", bg="#E3F2E9", fg=COLORS["success"])
            else:
                lbl.configure(text=f"{name}: Not Found", bg="#F7ECD3", fg=COLORS["warn"])

        _style_badge(self.badge_unity, "UnityPy", HAS_UNITYPY)
        _style_badge(self.badge_vgm, "Audio codec", vgm_ok)
        _style_badge(self.badge_usm, "Video codec", usm_ok)

    def _open_vgmstream_repository(self) -> None:
        """Open the upstream vgmstream audio conversion repository."""
        webbrowser.open_new_tab("https://github.com/vgmstream/vgmstream")

    def _open_usmtoolkit_repository(self) -> None:
        """Open the upstream UsmToolkit source repository."""
        webbrowser.open_new_tab("https://github.com/Rikux3/UsmToolkit")

    def _open_roboninon_site(self) -> None:
        """Open Robo Ninon's main site, beyond the database endpoint integrated here."""
        webbrowser.open_new_tab("https://roboninon.win/")

    def _show_download_targets_tab(self) -> None:
        """Return to the single Download workspace."""
        self.notebook.select(self.download_tab)

    def _clear_preset_selection(self, *, mark_manual_edit: bool = False) -> None:
        """Clear any active preset row selection and disable Delete Preset."""
        if hasattr(self, "preset_tree"):
            try:
                selection = self.preset_tree.selection()
            except (tk.TclError, AttributeError):
                selection = ()
            if selection:
                if mark_manual_edit:
                    statuses = getattr(self, "_preset_status_by_index", None)
                    if isinstance(statuses, dict):
                        try:
                            index = int(selection[0])
                        except (TypeError, ValueError):
                            index = None
                        if index is not None and index in statuses:
                            statuses[index] = f"{statuses[index]} · Manual filters modified"
                try:
                    self.preset_tree.selection_remove(*selection)
                except (tk.TclError, AttributeError):
                    pass
        if hasattr(self, "btn_delete_preset"):
            try:
                self.btn_delete_preset.configure(state="disabled")
            except (tk.TclError, AttributeError):
                pass

    def _on_manual_filter_edit(self) -> None:
        """Invalidate preset verification when a user edits filters manually."""
        if getattr(self, "_applying_preset", False):
            if hasattr(self, "_validate_filters_live"):
                self._validate_filters_live()
            return
        self._active_capability_override = None
        self._clear_preset_selection(mark_manual_edit=True)
        if hasattr(self, "preset_desc_var"):
            self.preset_desc_var.set(
                "Manual filters are active. Preset verification no longer describes these edited values."
            )
        if hasattr(self, "_last_preview"):
            self._last_preview = None
            self._last_preview_key = None
        if hasattr(self, "_download_right_panel"):
            self._sync_download_capability_ui()
        elif hasattr(self, "_validate_filters_live"):
            self._validate_filters_live()

    def _update_filter_scope_hint(self) -> None:
        """Refresh the File Filter explanation when the manifest scope changes."""
        if hasattr(self, "filter_scope_var"):
            self.filter_scope_var.set(
                describe_filter_scope(self.manifest_filter_var.get())
            )

    def _preset_tooltip_text(self, event: Any) -> str:
        """Explain whether a preset applies fixed filters or performs a Delta comparison."""
        row = self.preset_tree.identify_row(event.y)
        if not row:
            return ""
        entries = getattr(self, "_preset_entries", PRESETS)
        try:
            preset = entries[int(row)]
        except (IndexError, ValueError):
            return ""
        if preset.get("manifest_filter") == "__CUSTOM__":
            return (
                "ALL CDN PATHS (*). Double-click this row to clear CDN Path, Manifest, AssetBundle, "
                "File, and Except filters. It does not start a download."
            )
        kind = preset.get("preset_type", "builtin")
        if kind == "delta":
            return (
                "DELTA UPDATE · Compare the current CDN manifest snapshot and validated Master DB "
                "against saved baselines. Added/hash-or-size-changed CDN targets and changed DB "
                "translation rows are queued separately. Choose All, Event-linked, or Unit-linked; "
                "optional audio/video raw files can be included. A first run may only establish a baseline. "
                "Delta is not a static filename filter: select it and click Run Delta Update to review changes "
                "and confirm the operation."
            )
        if kind == "custom":
            if preset.get("preset_kind") == "delta":
                return (
                    f"SAVED DELTA RECIPE · {preset['name']}\n"
                    f"Scope: {preset.get('delta_scope', 'all')} · "
                    f"Include audio/video: {bool(preset.get('delta_include_media', False))}\n\n"
                    "Select this recipe and click Run Delta Update to restore its scope, compare the current "
                    "CDN/Master DB snapshots, review changes, and confirm."
                )
            if preset.get("preset_kind") == "cdb":
                return (
                    f"SAVED CDB RECIPE · {preset['name']}\n\n"
                    "Stage A raw targets remain locked to masterdata_master_*.cdb(.sig). "
                    "Double-click to restore the saved Phase C1/C2 decode/export and verification options."
                )
            return (
                f"SAVED DOWNLOAD RECIPE · {preset['name']}\n\n"
                f"{preset.get('desc', '')}\n\n"
                "Double-click to restore the saved filters, exclusions, content profile, existing-file mode, "
                "and conversion choices. Then use Preview Targets and Start Download when ready."
            )
        status = getattr(self, "_preset_status_by_index", {}).get(
            int(row), "Not checked in this session."
        )
        return (
            f"{preset.get('label', 'Quick Target Preset')}\n"
            f"CDN path filter (applied): {preset.get('cdn', '*')}\n\n"
            f"{preset.get('desc', '')}\n\n"
            f"Verification status: {status}\n\n"
            "Double-click to verify the current TruthVersion and apply the resolved filters only. "
            "This does not preview or download. Use Preview Targets to inspect the exact targets."
        )


    def _on_preset_double_click(self, event: Any) -> str | None:
        """Double-click a normal preset to verify/apply filters without starting a download."""
        if getattr(self, "_busy", False):
            return "break"
        row = self.preset_tree.identify_row(event.y)
        if not row:
            return None
        self.preset_tree.selection_set(row)
        self._on_preset_selected()
        entries = getattr(self, "_preset_entries", PRESETS)
        try:
            preset = entries[int(row)]
        except (IndexError, ValueError):
            return "break"
        is_delta = preset.get("preset_type") == "delta" or (
            preset.get("preset_type") == "custom" and preset.get("preset_kind") == "delta"
        )
        if is_delta:
            self.preset_desc_var.set(
                "Delta Update has no fixed filename filters. Choose scope and click Run Delta Update."
            )
            return "break"
        self._apply_selected_quick_preset()
        return "break"


    def _selected_preset_entry(self) -> dict[str, Any] | None:
        if not hasattr(self, "preset_tree"):
            return None
        try:
            selection = self.preset_tree.selection()
        except (tk.TclError, AttributeError):
            return None
        if not selection:
            return None
        try:
            idx = int(selection[0])
            entries = getattr(self, "_preset_entries", PRESETS)
            return dict(entries[idx])
        except (IndexError, TypeError, ValueError):
            return None

    def _active_capability_profile(self) -> CapabilityProfile:
        override = getattr(self, "_active_capability_override", None)
        if isinstance(override, CapabilityProfile):
            return override
        if hasattr(self, "preset_tree"):
            selected = self._selected_preset_entry()
            if selected is not None:
                return resolve_preset_capability(selected)
            if hasattr(self, "cdn_path_display_var"):
                return resolve_preset_capability(
                    {"cdn_path_filter": self._cdn_path_filter_value()}
                )
        return resolve_preset_capability(None)

    def _schedule_download_panel_refresh(self) -> None:
        canvas = getattr(self, "download_filter_canvas", None)
        if canvas is None:
            return

        def _refresh() -> None:
            try:
                if not canvas.winfo_exists():
                    return
                sync_fn = getattr(self, "_sync_right_filter_scroll_fn", None)
                if callable(sync_fn):
                    sync_fn()
                self._install_control_tooltips(canvas)
            except tk.TclError:
                return

        try:
            canvas.after_idle(_refresh)
        except (tk.TclError, AttributeError):
            pass

    def _move_focus_from_unmapped_widget(self, profile: CapabilityProfile) -> None:
        root = getattr(self, "root", None)
        if root is None:
            return
        try:
            focused = root.focus_get()
        except (tk.TclError, AttributeError):
            return
        if focused is None:
            return
        try:
            if focused.winfo_ismapped():
                return
        except (tk.TclError, AttributeError):
            return
        panel = getattr(self, "_download_right_panel", None)
        candidates: list[Any] = []
        if panel is not None:
            if profile.panel_mode == "delta":
                candidates = [panel.delta_scope_combo, panel.btn_run_delta]
            elif profile.panel_mode == "cdb":
                candidates = [panel.cdb_mode_combo, panel.btn_cdb_local_run]
            else:
                candidates = [panel.manifest_filter_entry, panel.cdn_path_combo]
        if hasattr(self, "preset_tree"):
            candidates.append(self.preset_tree)
        for target in candidates:
            try:
                if target.winfo_exists() and target.winfo_ismapped():
                    target.focus_set()
                    return
            except (tk.TclError, AttributeError):
                continue

    def _sync_download_capability_ui(
        self, profile: CapabilityProfile | None = None
    ) -> None:
        active = profile or self._active_capability_profile()
        self._active_capability = active
        panel = getattr(self, "_download_right_panel", None)
        if panel is not None:
            if active.panel_mode == "delta" and hasattr(self, "settings"):
                try:
                    panel.delta_baseline_status_var.set(
                        _delta_baseline_summary(self.settings.resolve_output_dir())
                    )
                except OSError:
                    pass
            panel.apply_capability(active)
            self._move_focus_from_unmapped_widget(active)
            self._schedule_download_panel_refresh()

        if hasattr(self, "btn_preview"):
            try:
                if active.show_preview_targets_button:
                    self.btn_preview.grid()
                else:
                    self.btn_preview.grid_remove()
            except (tk.TclError, AttributeError):
                pass
        if hasattr(self, "btn_download"):
            try:
                if active.panel_mode != "delta":
                    self.btn_download.grid()
                else:
                    self.btn_download.grid_remove()
            except (tk.TclError, AttributeError):
                pass
        for attr in ("btn_metadata_queue", "btn_clear_metadata_queue"):
            btn = getattr(self, attr, None)
            if btn is not None:
                try:
                    if active.show_download_metadata_button:
                        btn.grid()
                    else:
                        btn.grid_remove()
                except (tk.TclError, AttributeError):
                    pass

        if hasattr(self, "_validate_filters_live"):
            self._validate_filters_live()
        else:
            self._update_download_action_summary()

    def _apply_cdb_panel_fields(self, preset: Mapping[str, Any]) -> None:
        panel = getattr(self, "_download_right_panel", None)
        if panel is None:
            return
        panel.cdb_decode_sqlite_var.set(bool(preset.get("cdb_decode_sqlite", False)))
        panel.cdb_export_nonstory_var.set(bool(preset.get("cdb_export_nonstory", False)))
        selected_cats = {
            str(item).strip().casefold()
            for item in (preset.get("cdb_export_categories") or ())
        }
        if not selected_cats:
            selected_cats = set(panel.cdb_category_vars)
        for key, var in panel.cdb_category_vars.items():
            var.set(key in selected_cats)
        fmt = str(preset.get("cdb_export_format", "csv") or "csv").strip().casefold()
        if fmt not in {"csv", "tsv", "json", "all"}:
            fmt = "csv"
        panel.cdb_export_format_var.set(fmt)
        panel.cdb_skip_signature_var.set(bool(preset.get("cdb_skip_signature", False)))
        if hasattr(panel, "cdb_overwrite_var"):
            panel.cdb_overwrite_var.set(bool(preset.get("cdb_overwrite", False)))
        panel.cdb_cert_path_var.set(str(preset.get("cdb_cert_path", "") or ""))
        panel.cdb_tally_path_var.set(str(preset.get("cdb_tally_path", "") or ""))
        panel.cdb_output_sqlite_var.set(str(preset.get("cdb_output_sqlite_path", "") or ""))
        panel.cdb_export_dir_var.set(str(preset.get("cdb_export_dir", "") or ""))
        panel.sync_cdb_option_states()

    def _on_preset_selected(self, _event: Any = None) -> None:
        """Show selected preset guidance and enable only the action relevant to its type."""
        if getattr(self, "_busy", False):
            return
        selection = self.preset_tree.selection()
        if not selection:
            return
        self._active_capability_override = None
        index = int(selection[0])
        entries = getattr(self, "_preset_entries", PRESETS)
        preset = entries[index]
        kind = preset.get("preset_type", "builtin")
        profile = resolve_preset_capability(preset)
        is_delta_recipe = profile.kind == PresetCapabilityKind.DELTA
        is_cdb_recipe = profile.kind == PresetCapabilityKind.CDB

        if hasattr(self, "btn_delete_preset"):
            self.btn_delete_preset.configure(
                state="normal" if kind == "custom" else "disabled"
            )
        if hasattr(self, "btn_run_delta"):
            self.btn_run_delta.configure(state="normal" if is_delta_recipe else "disabled")

        if kind == "delta":
            self.preset_desc_var.set(
                "DELTA UPDATE · Compare live CDN manifest and Master DB changes. "
                "Choose All, Event-linked, or Unit-linked scope, then click Run Delta Update. "
                "The first run may establish a baseline."
            )
            self.delta_scope_combo.configure(state="readonly")
            self.delta_include_media_check.configure(state="normal")
        elif kind == "custom" and is_delta_recipe:
            self.delta_scope_var.set({
                "all": "All new / changed",
                "event": "Event-linked only",
                "unit": "Unit-linked only",
            }.get(str(preset.get("delta_scope", "all")), "All new / changed"))
            self.delta_include_media_var.set(bool(preset.get("delta_include_media", False)))
            self.preset_desc_var.set(
                f"SAVED DELTA RECIPE · {preset['name']} · Scope and media inclusion restored. "
                "Click Run Delta Update to compare, review, and confirm."
            )
            self.delta_scope_combo.configure(state="readonly")
            self.delta_include_media_check.configure(state="normal")
        elif is_cdb_recipe:
            if kind == "custom":
                self._apply_cdb_panel_fields(preset)
                self.preset_desc_var.set(
                    f"SAVED CDB RECIPE · {preset['name']} · Stage A raw targets remain locked. "
                    "Use Preview Targets / Start Download for Stage A, or Inspect / Export Local 0003.cdb."
                )
            else:
                self.preset_desc_var.set(
                    "MASTER DATA (CDB) · Stage A raw targets are locked to masterdata_master_*.cdb(.sig). "
                    "Use Preview Targets / Start Download for Stage A, or Inspect / Export Local 0003.cdb."
                )
            self.delta_scope_combo.configure(state="disabled")
            self.delta_include_media_check.configure(state="disabled")
        elif kind == "custom":
            self.preset_desc_var.set(
                f"SAVED RECIPE · {preset['name']} · Double-click to restore filters and processing options. "
                "Preview Targets and Start Download remain separate actions."
            )
            self.delta_scope_combo.configure(state="disabled")
            self.delta_include_media_check.configure(state="disabled")
        elif preset.get("manifest_filter") == "__CUSTOM__":
            self.preset_desc_var.set(
                "ALL CDN PATHS (*) · Double-click clears every target/name filter and returns to all CDN roots. "
                "Preview Targets and Start Download remain separate actions."
            )
            self.delta_scope_combo.configure(state="disabled")
            self.delta_include_media_check.configure(state="disabled")
        else:
            self.preset_desc_var.set(
                f"QUICK SHORTCUT · {preset['label']} · Double-click verifies live matches and applies filters. "
                "It does not preview or download. Hover for details."
            )
            self.delta_scope_combo.configure(state="disabled")
            self.delta_include_media_check.configure(state="disabled")

        if hasattr(self, "_download_right_panel"):
            self._sync_download_capability_ui(profile)


    def _apply_selected_quick_preset(self) -> None:
        """Verify a built-in shortcut against live CDN manifests, then apply filters only."""
        if getattr(self, "_busy", False):
            return
        selection = self.preset_tree.selection()
        if not selection:
            messagebox.showinfo(
                "Select a Preset",
                "Select an ordinary Quick Target Preset first, then double-click to apply its filters.",
            )
            return

        preset_index = int(selection[0])
        preset = dict(self._preset_entries[preset_index])
        preset_type = preset.get("preset_type", "builtin")
        if preset_type == "delta":
            self.preset_desc_var.set(
                "Delta Update compares version snapshots and cannot be represented as fixed filename filters. "
                "Choose Run Delta Update to compare snapshots and review changes."
            )
            return
        if preset_type == "custom":
            if preset.get("preset_kind") == "delta":
                self.preset_desc_var.set(
                    "Saved Delta recipes do not contain static filters. Choose Run Delta Update."
                )
                return
            self._apply_saved_preset(preset)
            return
        if preset.get("manifest_filter") == "__CUSTOM__":
            self._apply_all_target_fallback()
            return


        self._preset_status_by_index[preset_index] = (
            f"Checking TruthVersion {self.version_var.get()}..."
        )
        self.preset_desc_var.set(
            f"Checking '{preset['label']}' against TruthVersion "
            f"{self.version_var.get()}..."
        )

        def _task(
            cb: DatamineCallbacks, cancel: threading.Event
        ) -> tuple[str, Any]:
            if cancel.is_set():
                raise RuntimeError("Preset verification cancelled.")
            dm = self._get_dataminer(cb, cancel)
            cb.on_stage(
                f"Verifying preset against live CDN manifests: {preset['label']}..."
            )
            manifests = dm.get_manifests(
                preset["manifest_filter"],
                base_dir=self.settings.resolve_output_dir(),
            )
            if cancel.is_set():
                raise RuntimeError("Preset verification cancelled.")
            try:
                return ("resolved", resolve_preset_targets(preset, manifests))
            except PresetResolutionError as exc:
                return ("no_match", exc)

        def _done(result: tuple[str, Any]) -> None:
            outcome, payload = result
            if outcome == "no_match":
                self._handle_preset_no_match(preset_index, preset, payload)
                return
            resolution = payload
            self._applying_preset = True
            try:
                self._set_cdn_path_filter_value(preset.get("cdn", "*"))
                self.manifest_filter_var.set(resolution.manifest_filter)
                self.bundle_filter_var.set(preset["assetbundle_filter"])
                self.file_filter_var.set(preset["file_filter"])
                self.literal_search_var.set(False)
                self._exact_target_requires_all_content = False
            finally:
                self._applying_preset = False
            self._last_preview = None
            self._last_preview_key = None
            targets = resolution.total_targets
            self._preset_status_by_index[preset_index] = (
                f"Verified · {targets:,} target(s) across "
                f"{len(resolution.manifest_names)} manifest(s)"
            )
            resolved_names = ", ".join(resolution.manifest_names[:4])
            if len(resolution.manifest_names) > 4:
                resolved_names += f" (+{len(resolution.manifest_names) - 4} more)"
            self.preset_desc_var.set(
                f"[VERIFIED · {targets:,} matching target(s) in "
                f"{len(resolution.manifest_names)} exact manifest(s)] "
                f"{resolved_names}. Preview before downloading."
            )
            self._active_capability_override = None
            self._sync_download_capability_ui(resolve_preset_capability(preset))
            self._show_download_targets_tab()
            self.stage_var.set(
                f"Preset verified: {targets:,} matching targets across "
                f"{len(resolution.manifest_names)} manifest(s). Review with Preview Targets."
            )
            self._append_log(
                "success",
                f"Quick preset '{preset['label']}' resolved to "
                f"{len(resolution.manifest_names)} exact manifest(s) and "
                f"{targets:,} matching target(s).",
            )
        def _error(exc: Exception) -> None:
            self._preset_status_by_index[preset_index] = (
                f"Verification failed: {type(exc).__name__}"
            )
            selected = self.preset_tree.selection()
            if str(preset_index) in selected:
                self.preset_tree.selection_remove(str(preset_index))
            self.preset_desc_var.set(
                f"[NOT APPLIED] Technical verification failure: {exc}"
            )
            self.stage_var.set(
                "Preset verification failed; existing filters were preserved."
            )
            messagebox.showerror(
                "Preset Verification Failed",
                f"Could not verify '{preset['label']}'.\n\n{exc}\n\n"
                "Your previous Download filters were not changed.",
            )

        self._run_in_background(_task, on_done=_done, on_error=_error)



    def _apply_saved_preset(self, preset: dict[str, Any]) -> None:
        """Restore all user-recorded filters and download/conversion decisions."""
        if getattr(self, "_busy", False):
            return
        saved_profile = resolve_preset_capability(preset)
        self._applying_preset = True
        try:
            if saved_profile.kind == PresetCapabilityKind.CDB:
                self._set_cdn_path_filter_value(CDB_CDN_PATH_FILTER)
                self.manifest_filter_var.set(CDB_MANIFEST_FILTER)
                self.bundle_filter_var.set(CDB_ASSETBUNDLE_FILTER)
                self.file_filter_var.set("")
                self.except_filter_var.set("")
                self.literal_search_var.set(False)
                self._apply_cdb_panel_fields(preset)
            else:
                self._set_cdn_path_filter_value(preset.get("cdn_path_filter", "*"))
                self.manifest_filter_var.set(str(preset.get("manifest_filter", "") or ""))
                self.bundle_filter_var.set(str(preset.get("assetbundle_filter", "") or ""))
                self.file_filter_var.set(str(preset.get("file_filter", "") or ""))
                self.except_filter_var.set(str(preset.get("except_filter", "") or ""))
                self.literal_search_var.set(bool(preset.get("literal", False)))
            profile = str(preset.get("asset_content_profile", BundleContentProfile.ALL.value))
            if profile not in BundleContentProfile.choices():
                profile = BundleContentProfile.ALL.value
            self.asset_content_profile_var.set(BundleContentProfile.label(profile))
            self.skip_unindexed_content_var.set(
                bool(preset.get("skip_unindexed_content_bundles", False))
            )
            self.delta_scope_var.set({
                "all": "All new / changed",
                "event": "Event-linked only",
                "unit": "Unit-linked only",
            }.get(str(preset.get("delta_scope", "all")), "All new / changed"))
            self.delta_include_media_var.set(bool(preset.get("delta_include_media", False)))
            for mode_label in self.quick_mode_combo.cget("values"):
                if str(mode_label).split(" ", 1)[0] == str(preset.get("download_mode", "skip")):
                    self.quick_mode_combo.set(mode_label)
                    break
            self.quick_enable_conv_var.set(bool(preset.get("enable_convert", False)))
            self.quick_conv_img.set(bool(preset.get("convert_images", True)))
            self.quick_conv_text.set(bool(preset.get("convert_text", True)))
            self.quick_conv_story.set(bool(preset.get("convert_storydata", True)))
            self.quick_conv_spine.set(bool(preset.get("convert_spine", False)))
            self.quick_conv_audio.set(bool(preset.get("convert_audio", False)))
            self.quick_conv_video.set(bool(preset.get("convert_video", False)))
            self._exact_target_requires_all_content = False
        finally:
            self._applying_preset = False

        self._on_asset_content_profile_changed()
        self._on_quick_mode_changed()
        self._on_quick_conv_toggled()
        self._active_capability_override = None
        self._sync_download_capability_ui(saved_profile)
        self._last_preview = None
        self._last_preview_key = None
        self._update_download_action_summary()
        self._show_download_targets_tab()
        self.preset_desc_var.set(
            f"SAVED RECIPE APPLIED · {preset['name']} · The recorded filters and handling/conversion choices are active."
        )
        self.stage_var.set(f"Saved preset '{preset['name']}' applied. Review with Preview Targets before downloading.")
        self._append_log("success", f"Restored saved user preset: {preset['name']}.")

    def _save_current_preset(self) -> None:
        """Save the complete current download recipe, not just its visible filter strings."""
        name = simpledialog.askstring(
            "Save Download Preset",
            "Name this download recipe (for example: Event text translation):",
            parent=self.root,
        )
        if name is None:
            return
        profile = self.asset_content_profile_options.get(
            self.asset_content_profile_var.get(),
            self.settings.asset_content_profile,
        )
        active_cap = self._active_capability_profile()
        if active_cap.kind == PresetCapabilityKind.DELTA:
            preset_kind = "delta"
        elif active_cap.kind == PresetCapabilityKind.CDB:
            preset_kind = "cdb"
        else:
            preset_kind = "download"

        panel = getattr(self, "_download_right_panel", None)
        cdb_fields: dict[str, Any] = {}
        if panel is not None:
            overwrite_var = getattr(panel, "cdb_overwrite_var", None)
            cdb_fields = {
                "cdb_decode_sqlite": bool(panel.cdb_decode_sqlite_var.get()),
                "cdb_export_nonstory": bool(panel.cdb_export_nonstory_var.get()),
                "cdb_export_categories": [
                    cat for cat, var in panel.cdb_category_vars.items() if var.get()
                ],
                "cdb_export_format": str(panel.cdb_export_format_var.get() or "csv"),
                "cdb_skip_signature": bool(panel.cdb_skip_signature_var.get()),
                "cdb_overwrite": bool(overwrite_var.get()) if overwrite_var is not None else False,
                "cdb_cert_path": str(panel.cdb_cert_path_var.get() or "").strip(),
                "cdb_tally_path": str(panel.cdb_tally_path_var.get() or "").strip(),
                "cdb_output_sqlite_path": str(panel.cdb_output_sqlite_var.get() or "").strip(),
                "cdb_export_dir": str(panel.cdb_export_dir_var.get() or "").strip(),
            }

        raw_mode = ""
        if hasattr(self, "quick_mode_var"):
            raw_mode = str(self.quick_mode_var.get() or "")
        if not raw_mode and hasattr(self, "quick_mode_combo"):
            raw_mode = str(self.quick_mode_combo.get() or "")
        download_mode_val = raw_mode.split(" ", 1)[0].strip() or self.settings.mode.value

        if preset_kind == "cdb":
            recipe = {
                "cdn_path_filter": CDB_CDN_PATH_FILTER,
                "manifest_filter": CDB_MANIFEST_FILTER,
                "assetbundle_filter": CDB_ASSETBUNDLE_FILTER,
                "file_filter": "",
                "except_filter": "",
                "literal": False,
                "asset_content_profile": BundleContentProfile.ALL.value,
                "skip_unindexed_content_bundles": False,
                "download_mode": download_mode_val,
                "enable_convert": False,
                "convert_images": False,
                "convert_text": False,
                "convert_storydata": False,
                "convert_spine": False,
                "convert_audio": False,
                "convert_video": False,
                "preset_kind": "cdb",
                "target_family": "cdb",
                **cdb_fields,
                "desc": "User-recorded CDB raw acquisition and read-only C1/C2 recipe.",
            }
        else:
            recipe = {
                "cdn_path_filter": self._cdn_path_filter_value(),
                "manifest_filter": self.manifest_filter_var.get().strip(),
                "assetbundle_filter": self.bundle_filter_var.get().strip(),
                "file_filter": self.file_filter_var.get().strip(),
                "except_filter": self.except_filter_var.get().strip(),
                "literal": bool(self.literal_search_var.get()),
                "asset_content_profile": profile,
                "skip_unindexed_content_bundles": bool(self.skip_unindexed_content_var.get()),
                "download_mode": download_mode_val,
                "enable_convert": bool(self.quick_enable_conv_var.get()),
                "convert_images": bool(self.quick_conv_img.get()),
                "convert_text": bool(self.quick_conv_text.get()),
                "convert_storydata": bool(self.quick_conv_story.get()),
                "convert_spine": bool(self.quick_conv_spine.get()),
                "convert_audio": bool(self.quick_conv_audio.get()),
                "convert_video": bool(self.quick_conv_video.get()),
                "preset_kind": preset_kind,
                "delta_scope": {
                    "All new / changed": "all",
                    "Event-linked only": "event",
                    "Unit-linked only": "unit",
                }.get(self.delta_scope_var.get(), "all"),
                "delta_include_media": bool(self.delta_include_media_var.get()),
                "desc": "User-recorded recipe for filters, content selection, existing-file handling, and conversion.",
            }
        try:
            saved = save_user_preset(name, recipe)
        except (OSError, TypeError, ValueError, PresetStoreError, TimeoutError) as exc:
            messagebox.showerror("Unable to Save Preset", str(exc))
            return
        self._refresh_preset_entries()
        for index, item in enumerate(self._preset_entries):
            if item.get("id") == saved["id"]:
                self.preset_tree.selection_set(str(index))
                self.preset_tree.see(str(index))
                break
        self._on_preset_selected()
        self._append_log("success", f"Saved user preset '{saved['name']}'.")
        messagebox.showinfo(
            "Preset Saved",
            f"'{saved['name']}' was saved with its filters, content profile, download mode, and conversion choices.",
        )

    def _delete_selected_preset(self) -> None:
        selection = self.preset_tree.selection()
        if not selection:
            return
        preset = self._preset_entries[int(selection[0])]
        if preset.get("preset_type") != "custom":
            messagebox.showinfo(
                "Built-in Preset",
                "Built-in shortcuts and Delta Update cannot be deleted. Only user-saved recipes can be removed.",
            )
            return
        if not messagebox.askyesno(
            "Delete Saved Preset",
            f"Delete the saved recipe '{preset['name']}'?",
            parent=self.root,
        ):
            return
        try:
            deleted = delete_user_preset(str(preset["id"]))
        except (OSError, ValueError, PresetStoreError, TimeoutError) as exc:
            messagebox.showerror("Unable to Delete Preset", str(exc))
            return
        if deleted:
            self._refresh_preset_entries()
            self.btn_delete_preset.configure(state="disabled")
            self.preset_desc_var.set("Saved preset deleted. Your active Download filters were not changed.")
            self._append_log("info", f"Deleted saved user preset '{preset['name']}'.")
        else:
            messagebox.showwarning("Preset Not Found", "The saved recipe no longer exists.")

    @staticmethod
    def _merge_download_summaries(
        first: DatamineSummary,
        second: DatamineSummary,
    ) -> DatamineSummary:
        for name in (
            "total_targets",
            "downloaded",
            "skipped",
            "failed_downloads",
            "converted",
            "skipped_convert",
            "failed_converts",
            "excluded_targets",
            "content_filtered_bundles",
            "content_indexed_bundles",
            "content_scan_failures",
            "unknown_content_skipped",
            "asset_inventory_indexed_bundles",
            "asset_inventory_indexed_objects",
            "asset_inventory_failures",
        ):
            setattr(first, name, int(getattr(first, name)) + int(getattr(second, name)))
        first.errors.extend(second.errors)
        first.cancelled = first.cancelled or second.cancelled
        return first

    def _start_delta_update(self) -> None:
        """Compare CDN/Master DB state, present typed candidate scope, and download in one flow."""
        try:
            requested_scope = self.delta_scope_var.get()
            scope = {
                "All new / changed": "all",
                "Event-linked only": "event",
                "Unit-linked only": "unit",
            }[requested_scope]
        except (KeyError, AttributeError):
            scope = "all"
        include_media = bool(self.delta_include_media_var.get())
        output_dir = self.settings.resolve_output_dir()

        self.preset_desc_var.set(
            f"Scanning current CDN TruthVersion {self.version_var.get()} and comparing its manifest entries and Master DB records..."
        )
        self.stage_var.set("Delta Update: comparing CDN and Master DB snapshots...")

        def _task(
            callbacks: DatamineCallbacks,
            cancel: threading.Event,
        ) -> tuple[Any, list[ManifestTarget], dict[str, Any]]:
            master_db: Path | None = None
            previous_db: Path | None = None
            callbacks.on_stage("Checking and updating the latest validated Master DB...")
            try:
                Dataminer.reset_database_cache()
                master_db = DatabaseUpdater.for_settings(
                    self.settings, MASTER_DB_PATH
                ).ensure_latest(
                    on_log=callbacks.on_log,
                    legacy_candidates=(
                        output_dir / "master.db",
                        Path.cwd() / "master.db",
                        *bundled_database_candidates(),
                    ),
                    cancel_event=cancel,
                )
                Dataminer.reset_database_cache()
                previous_db = master_db.with_name(master_db.name + ".bak")
                callbacks.on_log(
                    "success",
                    f"[DELTA] Master DB is ready: {master_db.name}. "
                    "The updater's previous validated snapshot will be used as the comparison baseline when available.",
                )
            except DatabaseUpdateCancelledError:
                Dataminer.reset_database_cache()
                raise
            except Exception as exc:
                Dataminer.reset_database_cache()
                validation = DatabaseUpdater.validate_database_file(MASTER_DB_PATH)
                if validation.valid:
                    master_db = MASTER_DB_PATH
                    previous_db = master_db.with_name(master_db.name + ".bak")
                    callbacks.on_log(
                        "warn",
                        "[DELTA] Could not check/update the Master DB source; "
                        f"using the validated local database instead: {type(exc).__name__}: {exc}",
                    )
                else:
                    master_db = None
                    previous_db = None
                    callbacks.on_log(
                        "warn",
                        "[DELTA] No validated Master DB is available. This run will compare CDN manifests only: "
                        f"{type(exc).__name__}: {exc}",
                    )

            if cancel.is_set():
                raise RuntimeError("Delta Update cancelled.")
            dm = self._get_dataminer(callbacks, cancel)
            callbacks.on_stage(f"Loading current TruthVersion {dm.version} CDN manifests...")
            manifest_downloader = RobustDownloader(
                self.settings, cancel_event=cancel, on_log=callbacks.on_log
            )
            try:
                current_manifests = dm.get_manifests(
                    "",
                    downloader=manifest_downloader,
                    mode=DownloadMode.SKIP,
                    base_dir=output_dir,
                )
                if cancel.is_set():
                    raise RuntimeError("Delta Update cancelled.")
                current_targets = build_manifest_targets(current_manifests)
            finally:
                manifest_downloader.close()

            baseline_targets = None
            baseline_version = None
            state_path = output_dir / ".kyouka_delta_state.json"
            state_exists = state_path.is_file()
            cached_versions = (
                discover_cached_manifest_versions(output_dir, dm.version)
                if not state_exists
                else []
            )
            for candidate_version in cached_versions:
                if cancel.is_set():
                    raise RuntimeError("Delta Update cancelled.")
                callbacks.on_stage(
                    f"Checking cached previous manifest snapshot {candidate_version}..."
                )
                candidate = _load_cached_manifest_snapshot(
                    candidate_version,
                    output_dir,
                    on_log=callbacks.on_log,
                    cancel_event=cancel,
                )
                if candidate is not None:
                    baseline_targets = candidate
                    baseline_version = candidate_version
                    break

            if cancel.is_set():
                raise RuntimeError("Delta Update cancelled.")
            callbacks.on_stage("Comparing CDN path/hash/size and changed Master DB records...")
            plan = prepare_delta_plan(
                output_dir=output_dir,
                current_truth_version=dm.version,
                current_targets=current_targets,
                master_db_path=master_db if master_db is not None and master_db.is_file() else None,
                previous_master_db_path=previous_db if previous_db is not None and previous_db.is_file() else None,
                baseline_truth_version=baseline_version,
                baseline_targets=baseline_targets,
            )
            selected = plan.select(scope, include_media=include_media)
            db_translation_path = None
            db_translation_entries = 0
            db_translation_pending = len(plan.pending_master_translation_items)
            if (
                plan.master_snapshot_available
                and master_db is not None
                and master_db.is_file()
                and plan.pending_master_translation_items
            ):
                db_translation_entries, db_translation_path = export_changed_master_translation_entries(
                    master_db,
                    plan.pending_master_translation_items,
                    output_dir / "translation" / f"master_db_delta_{dm.version}.json",
                )
                if db_translation_path is not None:
                    try:
                        resolved_db_rows = resolve_master_translation_records(
                            plan,
                            plan.pending_master_translation_items,
                            successful=True,
                        )
                        db_translation_pending = max(0, db_translation_pending - resolved_db_rows)
                        callbacks.on_log(
                            "success",
                            f"[DELTA] Master DB translation export saved; resolved {resolved_db_rows:,} pending row(s).",
                        )
                    except OSError as exc:
                        callbacks.on_log(
                            "warn",
                            "[DELTA] Translation JSON was saved but the pending-row state could not "
                            f"be updated: {type(exc).__name__}: {exc}. Rows will be checked again.",
                        )
                else:
                    callbacks.on_log(
                        "warn",
                        "[DELTA] Could not save the Master DB translation export. "
                        "Changed DB rows remain in the persistent Delta queue.",
                    )
            totals = {
                "scope": scope,
                "include_media": include_media,
                "scope_label": requested_scope,
                "estimated_bytes": sum(item.size for item in selected),
                "current_target_count": len(current_targets),
                "baseline_available": baseline_targets is not None,
                "master_snapshot_available": plan.master_snapshot_available,
                "cached_versions": cached_versions,
                "db_translation_entries": db_translation_entries,
                "db_translation_pending": db_translation_pending,
                "db_translation_path": str(db_translation_path) if db_translation_path else "",
            }
            return plan, selected, totals

        def _done(result: tuple[Any, list[ManifestTarget], dict[str, Any]]) -> None:
            plan, selected, totals = result
            estimated = _format_bytes(totals["estimated_bytes"])
            breakdown = (
                f"Added: {plan.added_count:,}\n"
                f"Changed hash/size: {plan.changed_count:,}\n"
                f"Changed/new Master DB records: {plan.changed_master_records:,}\n"
                f"Pending Unit candidates: {plan.unit_candidate_count:,}\n"
                f"Pending Event candidates: {plan.event_candidate_count:,}\n"
                f"Targets selected ({totals['scope_label']}): {len(selected):,}\n"
                f"Estimated download: {estimated}"
            )
            db_translation_note = (
                f"\nMaster DB translation entries added or updated: {totals['db_translation_entries']:,}"
                + (f"\nTranslation export: {totals['db_translation_path']}" if totals["db_translation_path"] else "")
                + (
                    f"\nWARNING: {totals['db_translation_pending']:,} changed Master DB row(s) remain queued; "
                    "the export file could not be confirmed as saved."
                    if totals["db_translation_pending"]
                    else ""
                )
            )
            master_coverage_note = (
                "\n\nWARNING: Master DB snapshot is incomplete for table(s): "
                + ", ".join(plan.master_snapshot_truncated_tables)
                + f". Only the first {250_000:,} rows per table were scanned. "
                "Changes outside that sample may not appear in this Delta result."
                if plan.master_snapshot_truncated_tables
                else ""
            )
            if not totals["master_snapshot_available"]:
                master_coverage_note += (
                    "\n\nMaster DB is unavailable or could not be inspected. "
                    "This run can compare CDN manifests only; no Master DB row delta or "
                    "Master DB translation export was produced."
                )
            if plan.baseline_initialized and not totals["baseline_available"]:
                baseline_note = (
                    "\n\nNo complete previous CDN manifest snapshot was available. "
                    "The current snapshot has been saved as a baseline; CDN additions/changes "
                    "cannot be proven until a later TruthVersion is compared. A previous Master DB "
                    "backup, when available, can still contribute typed Unit/Event candidates."
                )
            else:
                baseline_note = (
                    f"\n\nCDN baseline: TruthVersion {plan.baseline_truth_version or 'saved local state'}."
                )
            if plan.master_baseline_initialized:
                master_baseline_note = (
                    "\nNo previous Master DB snapshot/backup was available. The current Master DB "
                    "has been saved as a baseline; database-row changes can be detected after the next Master DB update."
                )
            else:
                master_baseline_note = ""
            baseline_note += master_baseline_note
            evidence_note = (
                "\n\nUnit/Event tags are candidates derived from changed typed Master DB IDs "
                "found as exact numeric tokens in CDN path/name fields. They are not semantic proof; "
                "targets without sufficient linkage remain available in All new / changed."
            )
            self.preset_desc_var.set(
                f"DELTA READY · {len(selected):,} selected target(s) · {estimated}. "
                "Review the breakdown and confirm to download."
            )
            self.stage_var.set(
                f"Delta Update ready: {len(selected):,} target(s), estimated {estimated}."
            )
            self._append_log(
                "info",
                f"[DELTA] TruthVersion {plan.current_truth_version}; "
                f"added={plan.added_count}, changed={plan.changed_count}, "
                f"Master DB changed records={plan.changed_master_records}, "
                f"DB translation entries={totals['db_translation_entries']}, selected={len(selected)}.",
            )
            review_notes = (
                breakdown
                + db_translation_note
                + master_coverage_note
                + baseline_note
                + evidence_note
                + (
                    "\n\nMaster DB translation export was written during the scan, before this download decision. "
                    "Cancelling the download does not undo that independent export."
                    if totals["db_translation_path"]
                    else ""
                )
            )
            if not selected:
                messagebox.showinfo(
                    "Delta Update",
                    review_notes
                    + "\n\nNo targets match the selected scope. Unselected Event/Unit candidates remain pending in the delta state.",
                    parent=self.root,
                )
                return
            self._show_delta_review(plan, selected, review_notes)

        self._run_in_background(_task, on_done=_done, show_log=True)

    def _show_delta_review(
        self,
        plan: Any,
        targets: list[ManifestTarget],
        notes: str,
    ) -> None:
        """Review all Delta targets with a bounded, searchable, selectable table."""
        if not targets:
            return

        win = tk.Toplevel(self.root)
        win.after_idle(lambda window=win: self._install_control_tooltips(window))
        win.title("Delta Update — Review Targets")
        win.geometry("1240x700")
        win.minsize(900, 520)
        win.configure(bg=COLORS["bg"])
        win.transient(self.root)
        win.columnconfigure(0, weight=1)
        win.rowconfigure(3, weight=1)

        header = ttk.Frame(win, style="Card.TFrame", padding=10)
        header.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 6))
        header.columnconfigure(0, weight=1)
        ttk.Label(
            header,
            text=f"Review {len(targets):,} Delta target(s) · TruthVersion {plan.current_truth_version}",
            style="Title.TLabel",
        ).grid(row=0, column=0, sticky="w")
        selection_var = tk.StringVar()
        ttk.Label(header, textvariable=selection_var, style="Section.TLabel").grid(
            row=1, column=0, sticky="w", pady=(4, 0)
        )

        note_frame = ttk.Frame(win, style="Card.TFrame", padding=(10, 6))
        note_frame.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 6))
        ttk.Label(
            note_frame,
            text=notes,
            style="Muted.TLabel",
            justify="left",
            wraplength=1160,
        ).pack(fill="x", anchor="w")

        filter_frame = ttk.Frame(win, style="Card.TFrame", padding=(8, 6))
        filter_frame.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 4))
        filter_frame.columnconfigure(1, weight=1)
        ttk.Label(filter_frame, text="Search targets:", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        search_var = tk.StringVar()
        search_entry = ttk.Entry(filter_frame, textvariable=search_var)
        search_entry.grid(row=0, column=1, sticky="ew")
        page_info_var = tk.StringVar(value="")
        ttk.Label(
            filter_frame, textvariable=page_info_var, style="Muted.TLabel"
        ).grid(row=0, column=2, sticky="e", padx=(10, 8))
        previous_page_button = ttk.Button(
            filter_frame, text="Previous", state="disabled"
        )
        previous_page_button.grid(row=0, column=3, padx=(0, 4))
        next_page_button = ttk.Button(
            filter_frame, text="Next", state="disabled"
        )
        next_page_button.grid(row=0, column=4)

        table_frame = ttk.Frame(win, style="Card.TFrame", padding=8)
        table_frame.grid(row=3, column=0, sticky="nsew", padx=10, pady=4)
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)
        columns = ("include", "kind", "name", "cdn_path", "change", "size", "evidence")
        tree = ttk.Treeview(
            table_frame, columns=columns, show="headings", selectmode="browse"
        )
        headers = (
            ("include", "Download", 78, False),
            ("kind", "Type", 105, False),
            ("name", "File Name", 255, True),
            ("cdn_path", "Original CDN Path", 300, True),
            ("change", "Change", 105, False),
            ("size", "Size", 95, False),
            ("evidence", "Candidate Evidence", 260, True),
        )
        for key, label, width, stretch in headers:
            tree.heading(key, text=label)
            tree.column(
                key,
                width=width,
                minwidth=65,
                stretch=stretch,
                anchor="e" if key == "size" else "w",
            )
        y_scroll = ttk.Scrollbar(table_frame, orient="vertical", command=tree.yview)
        x_scroll = ttk.Scrollbar(table_frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=y_scroll.set, xscrollcommand=x_scroll.set)
        tree.grid(row=0, column=0, sticky="nsew")
        y_scroll.grid(row=0, column=1, sticky="ns")
        x_scroll.grid(row=1, column=0, sticky="ew")

        selected_indexes = set(range(len(targets)))
        selected_total_bytes = sum(target.size for target in targets)
        page_state = {"page": 0}

        def update_selection_summary() -> None:
            count = len(selected_indexes)
            selection_var.set(
                f"Selected {count:,} / {len(targets):,} · Estimated download {_format_bytes(selected_total_bytes)}"
            )
            download_button.configure(
                text=f"Download Selected ({count:,})",
                state="normal" if count else "disabled",
            )

        def render_page() -> None:
            indices, current_page, page_count, match_count = _delta_review_page_indices(
                targets,
                search_var.get(),
                page_state["page"],
                DELTA_REVIEW_PAGE_SIZE,
            )
            page_state["page"] = current_page
            existing_rows = tree.get_children()
            if existing_rows:
                tree.delete(*existing_rows)
            for index in indices:
                target = targets[index]
                evidence = " · ".join(
                    str(value)
                    for value in (*target.tags, *target.evidence)
                    if str(value).strip()
                ) or "—"
                tree.insert(
                    "",
                    "end",
                    iid=str(index),
                    values=(
                        "✓" if index in selected_indexes else "—",
                        target.kind,
                        target.asset_name,
                        target.cdn_path,
                        target.reason or "pending",
                        _format_bytes(target.size),
                        evidence,
                    ),
                )
            if match_count:
                first = current_page * DELTA_REVIEW_PAGE_SIZE + 1
                last = first + len(indices) - 1
                page_info_var.set(
                    f"Showing {first:,}–{last:,} of {match_count:,} match(es) · "
                    f"Page {current_page + 1}/{page_count}"
                )
            else:
                page_info_var.set("No matching targets")
            previous_page_button.configure(
                state="normal" if current_page > 0 else "disabled"
            )
            next_page_button.configure(
                state="normal" if current_page + 1 < page_count else "disabled"
            )
            update_selection_summary()

        def change_page(offset: int) -> None:
            page_state["page"] += offset
            render_page()

        def on_search_changed(*_: Any) -> None:
            page_state["page"] = 0
            render_page()

        def set_all(selected: bool) -> None:
            nonlocal selected_total_bytes
            # These commands apply to the complete Delta result, not only the visible page.
            selected_indexes.clear()
            if selected:
                selected_indexes.update(range(len(targets)))
                selected_total_bytes = sum(target.size for target in targets)
            else:
                selected_total_bytes = 0
            render_page()

        def toggle_row(event: Any) -> str | None:
            row = tree.identify_row(event.y)
            if not row or tree.identify_column(event.x) != "#1":
                return None
            index = int(row)
            nonlocal selected_total_bytes
            if index in selected_indexes:
                selected_indexes.remove(index)
                selected_total_bytes -= targets[index].size
            else:
                selected_indexes.add(index)
                selected_total_bytes += targets[index].size
            current = list(tree.item(row, "values"))
            current[0] = "✓" if index in selected_indexes else "—"
            tree.item(row, values=current)
            update_selection_summary()
            return "break"

        previous_page_button.configure(command=lambda: change_page(-1))
        next_page_button.configure(command=lambda: change_page(1))
        search_var.trace_add("write", on_search_changed)
        tree.bind("<Button-1>", toggle_row)

        footer = ttk.Frame(win, style="Card.TFrame", padding=10)
        footer.grid(row=4, column=0, sticky="ew", padx=10, pady=(6, 10))
        footer.columnconfigure(0, weight=1)
        tools = ttk.Frame(footer, style="Card.TFrame")
        tools.grid(row=0, column=0, sticky="w")
        ttk.Button(
            tools,
            text="Select All Targets",
            command=lambda: set_all(True),
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            tools,
            text="Select No Targets",
            command=lambda: set_all(False),
        ).pack(side="left")
        actions = ttk.Frame(footer, style="Card.TFrame")
        actions.grid(row=0, column=1, sticky="e")
        ttk.Button(actions, text="Cancel", command=win.destroy).pack(
            side="left", padx=(0, 6)
        )
        download_button = ttk.Button(
            actions,
            text="Download Selected",
            style="Primary.TButton",
            command=lambda: confirm_selected(),
        )
        download_button.pack(side="left")

        def confirm_selected() -> None:
            selected_targets = [
                target for index, target in enumerate(targets)
                if index in selected_indexes
            ]
            if not selected_targets:
                messagebox.showinfo(
                    "No Delta Targets Selected",
                    "Select at least one target. Unselected targets remain pending.",
                    parent=win,
                )
                return
            estimated_bytes = sum(target.size for target in selected_targets)
            summary = (
                f"Selected targets: {len(selected_targets):,}\n"
                f"Estimated download: {_format_bytes(estimated_bytes)}\n"
                f"TruthVersion: {plan.current_truth_version}\n\n"
                "Only the selected CDN targets will be downloaded. Unselected targets remain pending."
            )
            if not messagebox.askyesno(
                "Confirm Delta Download", summary, parent=win
            ):
                return
            win.destroy()
            self._append_log(
                "info",
                f"[DELTA] User approved {len(selected_targets):,} of {len(targets):,} reviewed targets.",
            )
            self._download_delta_selection(plan, selected_targets, callbacks=None)

        render_page()
        search_entry.focus_set()
        win.bind("<Escape>", lambda _event: win.destroy())
        win.update_idletasks()
        x = max(0, self.root.winfo_rootx() + (self.root.winfo_width() - win.winfo_width()) // 2)
        y = max(0, self.root.winfo_rooty() + (self.root.winfo_height() - win.winfo_height()) // 2)
        win.geometry(f"+{x}+{y}")
        win.grab_set()
        win.focus_set()

    def _download_delta_selection(
        self,
        plan: Any,
        selected: list[ManifestTarget],
        *,
        callbacks: DatamineCallbacks | None = None,
    ) -> None:
        """Download new/changed CDN targets authoritatively and reuse unchanged Master DB candidates."""
        if not selected:
            return
        run_settings = replace(
            self.settings,
            enable_convert=True,
            asset_content_profile=BundleContentProfile.TEXT_AND_STORY.value,
            skip_unindexed_content_bundles=False,
            convert_images=False,
            convert_text=True,
            convert_storydata=True,
            convert_spine=False,
            convert_audio=False,
            convert_video=False,
        )
        refresh_targets = [
            item for item in selected if item.reason in {"added", "changed"}
        ]
        other = [
            item for item in selected if item.reason not in {"added", "changed"}
        ]

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> DatamineSummary:
            dm = self._get_dataminer(cb, cancel)
            aggregate = DatamineSummary()
            if other and not cancel.is_set():
                other_settings = replace(run_settings, download_mode=DownloadMode.SKIP.value)
                part = dm.download_cdn_assets(
                    [item.to_metadata_match() for item in other],
                    settings=other_settings,
                    content_profile=run_settings.asset_content_profile,
                    callbacks=cb,
                    cancel_event=cancel,
                )
                self._merge_download_summaries(aggregate, part)
            if refresh_targets and not cancel.is_set():
                changed_settings = replace(
                    run_settings,
                    download_mode=DownloadMode.REDOWNLOAD.value,
                )
                part = dm.download_cdn_assets(
                    [item.to_metadata_match() for item in refresh_targets],
                    settings=changed_settings,
                    content_profile=run_settings.asset_content_profile,
                    callbacks=cb,
                    cancel_event=cancel,
                )
                self._merge_download_summaries(aggregate, part)
            if (
                not cancel.is_set()
                and not aggregate.cancelled
                and aggregate.failed_downloads == 0
                and aggregate.failed_converts == 0
                and aggregate.content_scan_failures == 0
                and aggregate.asset_inventory_failures == 0
            ):
                removed = resolve_delta_targets(plan, selected, successful=True)
                cb.on_log(
                    "success",
                    f"[DELTA] Download stage completed; resolved {removed:,} queued Delta target(s).",
                )
            else:
                cb.on_log(
                    "warn",
                    "[DELTA] One or more downloads did not complete. Pending targets were retained.",
                )
            return aggregate

        self._run_in_background(_task, on_done=self._on_pipeline_finished, show_log=True)

    def _handle_preset_no_match(
        self,
        preset_index: int,
        preset: dict[str, str],
        error: PresetResolutionError,
    ) -> None:
        """Report an expected no-match result without treating it as a runtime error."""
        detail = str(error)
        self._preset_status_by_index[preset_index] = f"Not applied · {detail}"
        selected = self.preset_tree.selection()
        if str(preset_index) in selected:
            self.preset_tree.selection_remove(str(preset_index))
        self.preset_desc_var.set(
            f"[NOT APPLIED] {detail} Previous filters remain active."
        )
        self.stage_var.set(
            f"Preset '{preset['label']}' did not match this TruthVersion. "
            "Existing Download filters were preserved."
        )
        self._append_log(
            "warn",
            f"[PRESET NOT APPLIED] {preset['label']}: {detail} "
            "Existing filters were preserved.",
        )
        messagebox.showwarning(
            "Preset Not Applied",
            f"{detail}\n\n"
            "No filter was changed. Your previous Download filters remain active. "
            "Inspect the listed manifest(s) or choose another preset.",
        )

    def _cdn_path_filter_value(self) -> str:
        """Return the canonical CDN root selected in the visible dropdown."""
        label = self.cdn_path_display_var.get()
        return CDN_PATH_LABEL_TO_VALUE.get(str(label), "*")

    def _set_cdn_path_filter_value(self, value: str) -> None:
        """Set the visible dropdown from a canonical CDN root value."""
        canonical = str(value or "*").strip().casefold()
        self.cdn_path_display_var.set(
            CDN_PATH_VALUE_TO_LABEL.get(canonical, CDN_PATH_VALUE_TO_LABEL["*"])
        )

    def _apply_all_target_fallback(self) -> None:
        """Make the final * preset a predictable reset to all CDN paths/targets."""
        if getattr(self, "_busy", False):
            return
        self._applying_preset = True
        try:
            self._set_cdn_path_filter_value("*")
            self.manifest_filter_var.set("")
            self.bundle_filter_var.set("")
            self.file_filter_var.set("")
            self.except_filter_var.set("")
            self.literal_search_var.set(False)
            self.asset_content_profile_var.set(
                BundleContentProfile.label(BundleContentProfile.ALL.value)
            )
            self.skip_unindexed_content_var.set(False)
            self._exact_target_requires_all_content = False
        finally:
            self._applying_preset = False

        self._on_asset_content_profile_changed()
        self._last_preview = None
        self._last_preview_key = None
        self._active_capability_override = None
        self._clear_preset_selection()
        if hasattr(self, "_download_right_panel"):
            self._sync_download_capability_ui()
        else:
            self._validate_filters_live()
            self._update_download_action_summary()
        self._show_download_targets_tab()
        self.preset_desc_var.set(
            "ALL CDN PATHS (*) · CDN Path is unrestricted and Manifest, AssetBundle, File, and Except are empty. "
            "Bundle Content is set to All; download/conversion options are unchanged."
        )
        self.stage_var.set(
            "All CDN target filters cleared. Preview the full selection before downloading."
        )
        self._append_log("info", "Applied the All CDN Paths (*) fallback; target/name filters were cleared.")

    def _effective_filters(self) -> tuple[str, str, str, bool, str]:
        """Return non-leaking filters, RegEx mode, and CDN root for the active capability."""
        profile = self._active_capability_profile()
        mf, bf, ff, literal, cdn_path, _ex = sanitize_filters_for_capability(
            profile,
            manifest_filter=self.manifest_filter_var.get(),
            assetbundle_filter=self.bundle_filter_var.get(),
            file_filter=self.file_filter_var.get(),
            literal=self.literal_search_var.get(),
            cdn_path_filter=self._cdn_path_filter_value(),
            except_filter="",
        )
        return mf, bf, ff, literal, cdn_path

    def _effective_except_filter(self) -> str:
        """Return exclusion keywords only when the active capability supports exclusions."""
        profile = self._active_capability_profile()
        if not profile.show_exclude_filter:
            return ""
        return self.except_filter_var.get().strip()

    def _settings_for_current_target(self) -> RuntimeSettings:
        """Clone settings; enforce active capability constraints and exact-target overrides."""
        profile = self._active_capability_profile()
        return sanitize_settings_for_capability(
            self.settings,
            profile,
            force_all_bundle_content=bool(
                getattr(self, "_exact_target_requires_all_content", False)
            ),
        )

    def _update_download_action_summary(self) -> None:
        """Use the persistent action footer to summarize active filters and preview state."""
        if not hasattr(self, "action_target_summary_var"):
            return

        profile = self._active_capability_profile()
        if profile.kind == PresetCapabilityKind.DELTA:
            self.action_target_summary_var.set(
                "Delta Update  |  Live CDN & Master DB comparison (manual filters inactive)"
            )
            self.action_preview_summary_var.set(
                "Use Run Delta Update in the Delta panel to review and confirm targets."
            )
            return

        manifest, bundle, file_filter, literal, cdn_path = self._effective_filters()
        except_filter = self._effective_except_filter()

        def _brief(value: str, empty_label: str) -> str:
            compact = " ".join(value.split())
            if not compact:
                return empty_label
            return compact if len(compact) <= 26 else compact[:23] + "..."

        try:
            exclusions = len(parse_exclude_terms(except_filter))
        except ValueError:
            exclusions = 0

        mode = "literal" if literal else "regex"
        self.action_target_summary_var.set(
            f"Targets  |  Path: {cdn_path}  |  Manifest: {_brief(manifest, 'all')}  |  "
            f"Bundle: {_brief(bundle, 'all')}  |  "
            f"File: {_brief(file_filter, 'all')}  |  "
            f"Exclude: {exclusions}  |  {mode}"
        )

        if profile.kind == PresetCapabilityKind.CDB:
            profile_label = "Raw CDB/.sig only (UnityPy disabled)"
        elif self._exact_target_requires_all_content:
            profile_label = "All supported content (one-shot exact bundle)"
        elif not profile.show_bundle_content_filter:
            profile_label = "Direct media target (no bundle inspection)"
        else:
            profile_label = self.asset_content_profile_var.get().strip() or "all bundle content"
        current_key = self._current_preview_key(
            manifest,
            bundle,
            file_filter,
            literal,
            except_filter,
            cdn_path,
        )
        last_preview = getattr(self, "_last_preview", None)
        last_preview_key = getattr(self, "_last_preview_key", None)
        preview_is_stale = (
            last_preview is None or last_preview_key != current_key
        )
        if last_preview is None:
            preview_text = "Preview: not generated for these filters"
        elif preview_is_stale:
            preview_text = "Preview: outdated — run Preview Targets again for the current filters"
        else:
            preview = last_preview
            preview_text = (
                f"Preview: {preview.total_files:,} files  |  "
                f"{_format_bytes(preview.total_bytes)}  |  "
                f"{len(preview.matched_manifests)} manifest(s)  |  "
                f"{preview.excluded_targets:,} excluded"
            )
        self.action_preview_summary_var.set(
            f"{preview_text}  |  Content: {profile_label}"
        )
        if preview_is_stale and hasattr(self, "preview_tree"):
            self._preview_render_generation = getattr(self, "_preview_render_generation", 0) + 1
            existing_rows = self.preview_tree.get_children()
            if existing_rows:
                self.preview_tree.delete(*existing_rows)
            if hasattr(self, "preview_summary_var"):
                self.preview_summary_var.set(
                    "Preview is outdated for the current filters. Run Preview Targets again."
                    if last_preview is not None
                    else "No preview generated for the current filters."
                )

    def _validate_filters_live(self) -> bool:
        mf, bf, ff, literal, _cdn_path = self._effective_filters()
        except_text = self._effective_except_filter()
        try:
            compile_filter(mf, literal=literal)
            compile_filter(bf, literal=literal)
            compile_filter(ff, literal=literal)
            mode_tag = "Literal" if literal else "Regex"
            exclude_count = len(parse_exclude_terms(except_text))
            self.filter_status_label.configure(
                text=f"Valid filter ({mode_tag}; {exclude_count} exclusions)", fg=COLORS["success"]
            )
            self._update_download_action_summary()
            return True
        except ValueError as exc:
            self.filter_status_label.configure(text=str(exc), fg=COLORS["danger"])
            self._update_download_action_summary()
            return False

    # ------------------------------------------------------------------
    # Threading & Queue Dispatcher
    # ------------------------------------------------------------------
    def _set_busy(self, busy: bool) -> None:
        """Lock state-changing controls while keeping workspace navigation readable."""
        self._busy = busy
        protected = {
            id(getattr(self, "btn_cancel", None)),
            id(getattr(self, "btn_save_log", None)),
        }
        control_classes = {
            "TButton", "TCheckbutton", "TRadiobutton", "TEntry", "TSpinbox",
            "TCombobox", "TScale", "Button", "Checkbutton", "Radiobutton",
            "Entry", "Spinbox", "Scale",
        }

        if busy:
            saved_states: list[tuple[Any, str, Any]] = []
            stack = list(self.root.winfo_children())
            while stack:
                widget = stack.pop()
                try:
                    stack.extend(widget.winfo_children())
                except (tk.TclError, AttributeError):
                    pass
                if id(widget) in protected:
                    continue
                try:
                    widget_class = str(widget.winfo_class())
                except (tk.TclError, AttributeError):
                    continue
                if widget_class not in control_classes:
                    continue
                try:
                    if widget_class.startswith("T"):
                        was_disabled = bool(widget.instate(["disabled"]))
                        was_readonly = bool(widget.instate(["readonly"]))
                        saved_states.append((widget, "ttk", (was_disabled, was_readonly)))
                        widget.state(["disabled"])
                    else:
                        previous_state = str(widget.cget("state"))
                        saved_states.append((widget, "tk", previous_state))
                        widget.configure(state="disabled")
                except (tk.TclError, AttributeError):
                    continue
            self._busy_widget_states = saved_states
        else:
            for widget, widget_kind, previous in getattr(self, "_busy_widget_states", []):
                try:
                    if not widget.winfo_exists():
                        continue
                    if widget_kind == "ttk":
                        was_disabled, was_readonly = previous
                        widget.state(["disabled"] if was_disabled else ["!disabled"])
                        if was_readonly:
                            widget.state(["readonly"])
                    else:
                        widget.configure(state=previous)
                except (tk.TclError, AttributeError):
                    continue
            self._busy_widget_states = []

        self.btn_cancel.configure(state="normal" if busy else "disabled")
        if not busy and hasattr(self, "preset_tree"):
            try:
                # Preset rows remain selectable during a task. Recompute the
                # dependent Apply/Delta controls after restoring their states.
                if self.preset_tree.selection():
                    self._on_preset_selected()
            except (tk.TclError, AttributeError, IndexError, ValueError):
                pass

    def _run_in_background(
        self,
        task_fn: Callable[[DatamineCallbacks, threading.Event], Any],
        *,
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
        show_log: bool = False,
    ) -> None:
        if self._busy:
            messagebox.showinfo("Task in Progress", "Wait for the current task to finish or click Cancel.")
            return

        if show_log:
            self.notebook.select(self.log_tab)
            self.log_text.see("end")

        self._cancel_event.clear()
        self._set_busy(True)
        self.progress_bar.configure(mode="indeterminate")
        self.progress_bar.start(12)
        self.progress_pct_var.set("...")

        callbacks = DatamineCallbacks(
            on_log=lambda lvl, msg: self._queue_ui_event("log", (lvl, msg)),
            on_stage=lambda st: self._queue_ui_event("stage", st),
            on_progress=lambda stg, done, tot, item, summ: self._queue_ui_event(
                "progress", (stg, done, tot, item, summ)
            ),
        )

        def _worker() -> None:
            try:
                result = task_fn(callbacks, self._cancel_event)
                self._queue_ui_event("done", (on_done, result))
            except Exception as exc:
                self._queue_ui_event("error", (on_error, exc))

        self._worker_thread = threading.Thread(target=_worker, daemon=True)
        self._worker_thread.start()

    def _queue_ui_event(self, kind: str, payload: Any) -> None:
        """Queue UI activity with bounded loss, while preserving control signals."""
        event = (kind, payload)
        if kind in {"done", "error", "version"}:
            self._ui_control_queue.put(event)
            return

        for _ in range(4):
            try:
                self._ui_queue.put_nowait(event)
                return
            except queue.Full:
                try:
                    self._ui_queue.get_nowait()
                    self._dropped_ui_events += 1
                except queue.Empty:
                    continue
        # A producer racing the UI thread should not block a download/converter.
        self._dropped_ui_events += 1

    def _handle_ui_event(self, kind: str, payload: Any) -> None:
        """Apply one queued UI event on the Tk thread."""
        if kind == "log":
            lvl, msg = payload
            self._append_log(lvl, msg)
        elif kind == "stage":
            self.stage_var.set(str(payload))
        elif kind == "progress":
            stg, done, tot, item, summ = payload
            if tot > 0:
                self.progress_bar.stop()
                self.progress_bar.configure(mode="determinate", maximum=tot, value=done)
                pct = (done / tot) * 100.0
                self.progress_pct_var.set(f"{pct:.2f}% ({done:,}/{tot:,})")
                stage_label = str(stg or "").strip()
                if len(stage_label) > 28:
                    stage_label = stage_label[:27] + "…"
                item_label = str(item or "").strip()
                if len(item_label) > 44:
                    # Preserve the filename/path tail, where the useful target name lives.
                    item_label = "…" + item_label[-43:]
                status_text = (
                    f"{stage_label}: {item_label} — {pct:.2f}%"
                    if item_label else f"{stage_label} — {pct:.2f}%"
                )
                if len(status_text) > 84:
                    status_text = status_text[:83] + "…"
                self.stage_var.set(status_text)
            self.stats_var.set(
                f"DL: {summ.downloaded}  |  SKIP: {summ.skipped}  |  "
                f"FAIL DL: {summ.failed_downloads}  |  CONV: {summ.converted}  |  "
                f"FAIL CONV: {summ.failed_converts}"
            )
        elif kind == "version":
            self.version_var.set(str(payload))
        elif kind == "done":
            self.progress_bar.stop()
            self.progress_bar.configure(mode="determinate")
            self._set_busy(False)
            cb, res = payload
            if cb is not None:
                cb(res)
        elif kind == "error":
            self.progress_bar.stop()
            self.progress_bar.configure(mode="determinate")
            self._set_busy(False)
            cb, exc = payload
            self._append_log("error", f"[ERROR] {exc}")
            self.stage_var.set("An error occurred.")
            if cb is not None:
                cb(exc)
            else:
                messagebox.showerror("Error", str(exc))

    def _drain_queue(self) -> None:
        try:
            # Activity events are bounded and may discard stale updates. Drain them
            # first so the reliable completion/error event is applied last and wins.
            for _ in range(80):
                try:
                    kind, payload = self._ui_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._handle_ui_event(kind, payload)
                except Exception as exc:
                    try:
                        self._append_log(
                            "error",
                            f"[GUI] Failed to apply {kind!r} UI event: "
                            f"{type(exc).__name__}: {exc}",
                        )
                    except Exception:
                        # A failing/destroyed log widget must not stop queue polling.
                        pass

            # A separate, normally tiny queue protects done/error/version signals
            # from being evicted when high-volume activity updates fill the UI queue.
            for _ in range(20):
                try:
                    kind, payload = self._ui_control_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._handle_ui_event(kind, payload)
                except Exception as exc:
                    try:
                        self._append_log(
                            "error",
                            f"[GUI] Failed to apply control event {kind!r}: "
                            f"{type(exc).__name__}: {exc}",
                        )
                    except Exception:
                        pass

            if self._dropped_ui_events and self._ui_queue.empty():
                dropped = self._dropped_ui_events
                self._dropped_ui_events = 0
                self._append_log(
                    "warn",
                    f"[GUI] {dropped:,} stale UI update(s) were discarded to keep the activity queue bounded.",
                )
        finally:
            # Always keep the Tk poll alive, even if one event callback fails.
            try:
                self.root.after(60, self._drain_queue)
            except tk.TclError:
                # The main window may be closed while a worker is responding to cancellation.
                return

    def _get_dataminer(
        self,
        callbacks: DatamineCallbacks | None = None,
        cancel_event: threading.Event | None = None,
    ) -> Dataminer:
        with self._dm_lock:
            if (
                self._dm is None
                or (self.settings.version is not None and self._dm.version != self.settings.version)
            ):
                self._dm = Dataminer(
                    version=self.settings.version,
                    settings=self.settings,
                    on_log=callbacks.on_log if callbacks else None,
                    cancel_event=cancel_event,
                )
                self._queue_ui_event("version", self._dm.version)
            else:
                self._dm.settings = self.settings
            return self._dm

    def _request_cancel(self) -> None:
        self._cancel_event.set()
        self.stage_var.set("Stopping safely...")
        self._append_log("warn", "Cancellation requested. Waiting for active workers and cleaning up partial files...")

    # ------------------------------------------------------------------
    # Actions: Version, Preview, Download
    # ------------------------------------------------------------------
    def _start_version_detection(self, *, silent_if_cached: bool) -> None:
        if self._busy:
            return

        def _detect(cb: DatamineCallbacks, cancel: threading.Event) -> int:
            cb.on_stage("Detecting the latest TruthVersion...")
            ver = version_finder.get_latest_version(
                Config.host, on_log=cb.on_log, cancel_event=cancel
            )
            with self._dm_lock:
                self._dm = None
            return ver

        def _done(ver: int) -> None:
            cancel_event = getattr(self, "_cancel_event", None)
            if cancel_event is not None and cancel_event.is_set():
                _err(
                    version_finder.VersionDetectionCancelled(
                        "TruthVersion detection cancelled by user."
                    )
                )
                return
            self._startup_ready = True
            self._startup_truth_version = int(ver)
            self._startup_status = f"Ready · TruthVersion {ver}"
            self.version_var.set(str(ver))
            self.stage_var.set(f"Ready (TruthVersion {ver}).")
            self.progress_pct_var.set("100%")
            self.progress_bar.configure(maximum=100, value=100)

        def _err(exc: Exception) -> None:
            if isinstance(exc, version_finder.VersionDetectionCancelled):
                if self._startup_truth_version is not None:
                    self._startup_ready = True
                    source = "configured" if self.settings.version is not None else "cached"
                    self.version_var.set(str(self._startup_truth_version))
                    self._startup_status = (
                        f"Keeping {source} TruthVersion {self._startup_truth_version}; "
                        "detection cancelled"
                    )
                else:
                    self._startup_ready = False
                    self._startup_status = "TruthVersion detection cancelled"
                self.stage_var.set(self._startup_status + ".")
                if not silent_if_cached and self._startup_truth_version is None:
                    messagebox.showinfo(
                        "Version Detection Cancelled", self._startup_status + "."
                    )
                return

            self._startup_status = f"TruthVersion detection failed: {exc}"
            # A cached value is usable when the CDN is unavailable. Without a
            # cached value, the splash timeout will reveal the GUI honestly.
            if self._startup_truth_version is not None:
                self._startup_ready = True
                self._startup_status = (
                    f"Continuing with cached TruthVersion {self._startup_truth_version}"
                )
                self.stage_var.set(self._startup_status + ".")
            elif not silent_if_cached:
                messagebox.showwarning("Version Detection Failed", str(exc))

        self._run_in_background(_detect, on_done=_done, on_error=_err)

    def _populate_preview_tree(
        self,
        rows: list[tuple[str, str, str, str]],
        *,
        batch_size: int = 500,
    ) -> None:
        """Populate the full preview in UI-sized batches so large results stay responsive."""
        tree = self.preview_tree
        self._preview_render_generation = getattr(self, "_preview_render_generation", 0) + 1
        generation = self._preview_render_generation
        existing_rows = tree.get_children()
        if existing_rows:
            tree.delete(*existing_rows)

        def _insert_batch(offset: int = 0) -> None:
            try:
                if generation != self._preview_render_generation or not tree.winfo_exists():
                    return
                end = min(len(rows), offset + max(1, batch_size))
                for index in range(offset, end):
                    tree.insert(
                        "",
                        "end",
                        iid=f"preview-{index}",
                        values=rows[index],
                    )
                if end < len(rows):
                    self.root.after(1, _insert_batch, end)
                elif rows:
                    tree.yview_moveto(0)
            except tk.TclError:
                return

        _insert_batch()

    def _start_preview(self, *, confirm_download: bool = False) -> None:
        if self._active_capability_profile().kind == PresetCapabilityKind.DELTA:
            messagebox.showinfo(
                "Delta Update",
                "Delta Update compares live CDN and Master DB snapshots rather than static filters. "
                "Click Run Delta Update in the Delta panel.",
                parent=self.root,
            )
            return
        if not self._validate_filters_live():
            messagebox.showwarning("Invalid Filter", self.filter_status_label.cget("text"))
            return
        mf, bf, ff, literal, cdn_path = self._effective_filters()
        except_filter = self._effective_except_filter()
        preview_ui_key = self._current_preview_key(
            mf, bf, ff, literal, except_filter, cdn_path
        )
        preview_settings = self._settings_for_current_target()

        self.notebook.select(self.preview_tab)
        self._preview_render_generation = getattr(self, "_preview_render_generation", 0) + 1
        self._last_preview = None
        self._last_preview_key = None
        self._update_download_action_summary()
        existing_rows = self.preview_tree.get_children()
        if existing_rows:
            self.preview_tree.delete(*existing_rows)
        self.preview_summary_var.set("Resolving every matching target for the current filters...")

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> DataminePreview:
            dm = self._get_dataminer(cb, cancel)
            return dm.preview_targets(
                manifest_filter=mf,
                assetbundle_filter=bf,
                file_filter=ff,
                except_filter=except_filter,
                literal=literal,
                cdn_path_filter=cdn_path,
                settings=preview_settings,
                callbacks=cb,
                cancel_event=cancel,
            )

        def _done(preview: DataminePreview) -> None:
            self._last_preview = preview
            self._last_preview_key = preview_ui_key
            self.progress_bar.configure(maximum=100, value=100)
            self.progress_pct_var.set("Complete")
            self.stage_var.set(
                f"Preview complete: {preview.total_files} files ({_format_bytes(preview.total_bytes)})"
            )
            rows = _preview_display_rows(preview)
            self.preview_summary_var.set(
                f"{len(rows):,} actual target(s) · "
                f"{len(preview.matched_manifests):,} matched manifest(s) · "
                f"{_format_bytes(preview.total_bytes)} estimated · "
                f"{preview.excluded_targets:,} excluded"
            )
            self._populate_preview_tree(rows)

            self._update_download_action_summary()
            self._append_log(
                "info",
                f"Preview: {preview.total_files} matching files, {preview.excluded_targets} excluded, estimated size {_format_bytes(preview.total_bytes)}.",
            )
            if confirm_download:
                if preview.total_files <= 0:
                    messagebox.showinfo(
                        "No Download Targets",
                        "The selected preset matched no downloadable files for the current TruthVersion. Nothing was downloaded.",
                        parent=self.root,
                    )
                elif messagebox.askyesno(
                    "Confirm Quick Download",
                    f"Verified targets: {preview.total_files:,}\\n"
                    f"AssetBundles: {len(preview.bundles):,}\\n"
                    f"Master Data CDB/.sig: {len(getattr(preview, 'cdb_files', [])):,}\\n"
                    f"Audio: {len(preview.sounds):,}\\n"
                    f"Video: {len(preview.movies):,}\\n"
                    f"Excluded: {preview.excluded_targets:,}\\n"
                    f"Estimated download: {_format_bytes(preview.total_bytes)}\\n\\n"
                    "Start downloading these verified targets now?",
                    parent=self.root,
                ):
                    self._start_download()
                else:
                    self.stage_var.set("Quick download cancelled. Preview remains available.")

        def _error(exc: Exception) -> None:
            self.preview_summary_var.set(
                "Preview failed. See the Log tab for the error details."
            )

        self._run_in_background(_task, on_done=_done, on_error=_error)

    def _collect_cdb_panel_options(self) -> dict[str, Any]:
        """Collect validated CDB Phase C1/C2 options from the CDB panel."""
        panel = getattr(self, "_download_right_panel", None)
        if panel is None:
            return {}
        decode_sqlite = bool(panel.cdb_decode_sqlite_var.get())
        export_nonstory = bool(panel.cdb_export_nonstory_var.get())
        categories = [
            cat for cat, var in panel.cdb_category_vars.items() if var.get()
        ]
        export_format = str(panel.cdb_export_format_var.get() or "csv").strip().casefold()
        skip_signature = bool(panel.cdb_skip_signature_var.get())
        overwrite_var = getattr(panel, "cdb_overwrite_var", None)
        overwrite = bool(overwrite_var.get()) if overwrite_var is not None else False
        cert_raw = str(panel.cdb_cert_path_var.get() or "").strip()
        tally_raw = str(panel.cdb_tally_path_var.get() or "").strip()
        sqlite_raw = str(panel.cdb_output_sqlite_var.get() or "").strip()
        export_dir_raw = str(panel.cdb_export_dir_var.get() or "").strip()
        local_input_raw = str(panel.cdb_local_input_var.get() or "").strip()

        if skip_signature and (cert_raw or tally_raw):
            raise ValueError(
                "Skip RSA signature verification cannot be combined with a certificate or tally file."
            )
        if cert_raw and tally_raw:
            raise ValueError("Provide either a 472-byte certificate or a 524-byte tally, not both.")
        if not skip_signature and not cert_raw and not tally_raw:
            raise ValueError(
                "Select a 472-byte certificate / 524-byte tally, or check "
                "'Skip RSA signature verification (partial outcome)'."
            )
        if export_nonstory and not categories:
            raise ValueError(
                "Select at least one non-Story export category (Homescreen, Guildhouse, Skill, Monster)."
            )
        return {
            "decode_sqlite": decode_sqlite,
            "export_nonstory": export_nonstory,
            "categories": categories,
            "export_format": export_format,
            "skip_signature": skip_signature,
            "overwrite": overwrite,
            "certificate_path": Path(cert_raw) if cert_raw else None,
            "tally_path": Path(tally_raw) if tally_raw else None,
            "output_sqlite_path": Path(sqlite_raw) if sqlite_raw else None,
            "export_dir": Path(export_dir_raw) if export_dir_raw else None,
            "local_input_path": Path(local_input_raw) if local_input_raw else None,
        }

    def _find_local_cdb_0003(self, explicit: Path | None = None) -> Path | None:
        if explicit is not None:
            return explicit if explicit.is_file() else None
        output_dir = self.settings.resolve_output_dir()
        preferred = output_dir / "a" / "masterdata_master_0003.cdb"
        if preferred.is_file():
            return preferred
        if output_dir.is_dir():
            for match in output_dir.rglob("masterdata_master_0003.cdb"):
                if match.is_file():
                    return match
        return None

    def _execute_cdb_c1_c2(
        self,
        source_cdb: Path,
        opts: Mapping[str, Any],
        cb: DatamineCallbacks,
    ) -> dict[str, Any]:
        """Run read-only Phase C1 inspection and/or Phase C2 export on ``source_cdb``."""
        import tempfile

        output_dir = self.settings.resolve_output_dir()
        decode_sqlite = bool(opts.get("decode_sqlite", False))
        export_nonstory = bool(opts.get("export_nonstory", False))
        skip_signature = bool(opts.get("skip_signature", False))
        overwrite = bool(opts.get("overwrite", False))
        cert_path = opts.get("certificate_path")
        tally_path = opts.get("tally_path")
        output_sqlite = opts.get("output_sqlite_path")
        if decode_sqlite and output_sqlite is None:
            output_sqlite = source_cdb.with_suffix(".sqlite")

        if export_nonstory:
            export_dir = opts.get("export_dir") or (output_dir / "cdb_nonstory_export")
            cb.on_stage(f"Running Phase C1/C2 read-only export on {source_cdb.name}...")
            report = export_cdb_nonstory_texts(
                source_cdb,
                export_dir,
                categories=opts.get("categories") or ("homescreen", "guildhouse", "skill", "monster"),
                export_format=str(opts.get("export_format", "csv")),
                certificate_path=cert_path,
                tally_path=tally_path,
                skip_signature=skip_signature,
                output_sqlite_path=output_sqlite if decode_sqlite else None,
                overwrite=overwrite,
            )
            cb.on_log("info", format_cdb_export_summary(report))
            return report

        cb.on_stage(f"Running Phase C1 read-only Coneshell V3 inspection on {source_cdb.name}...")
        if decode_sqlite and output_sqlite is not None:
            report = inspect_cdb_v3(
                source_cdb,
                output_sqlite,
                certificate_path=cert_path,
                tally_path=tally_path,
                skip_signature=skip_signature,
                overwrite=overwrite,
            )
        else:
            with tempfile.TemporaryDirectory() as tmp:
                temp_sqlite = Path(tmp) / "inspect_0003.sqlite"
                report = inspect_cdb_v3(
                    source_cdb,
                    temp_sqlite,
                    certificate_path=cert_path,
                    tally_path=tally_path,
                    skip_signature=skip_signature,
                    overwrite=True,
                )
        outcome = str(report.get("outcome", "failed"))
        cb.on_log(
            "success" if outcome in {"complete", "partial"} else "error",
            f"[CDB C1] {source_cdb.name}: outcome={outcome}",
        )
        return report

    def _start_cdb_local_action(self) -> None:
        """Run Phase C1/C2 read-only inspection/export on a local 0003.cdb in background."""
        try:
            opts = self._collect_cdb_panel_options()
        except ValueError as exc:
            messagebox.showwarning("CDB Verification Options", str(exc), parent=self.root)
            return
        source_cdb = self._find_local_cdb_0003(opts.get("local_input_path"))
        if source_cdb is None:
            messagebox.showinfo(
                "Local 0003.cdb Not Found",
                "No local masterdata_master_0003.cdb was found. Download Stage A CDB targets "
                "first or browse to masterdata_master_0003.cdb.",
                parent=self.root,
            )
            return

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> dict[str, Any]:
            if cancel.is_set():
                raise RuntimeError("CDB inspection cancelled.")
            return self._execute_cdb_c1_c2(source_cdb, opts, cb)

        def _done(report: dict[str, Any]) -> None:
            outcome = str(report.get("outcome", "unknown"))
            self.stage_var.set(f"CDB inspection finished: outcome={outcome}")
            if outcome == "complete":
                messagebox.showinfo(
                    "CDB Read-Only Complete",
                    "Coneshell V3 0003.cdb completed with outcome: complete "
                    "(RSA + AES-GCM + SQLite verified).\n"
                    "Raw .cdb bytes were preserved untouched. See Log for details.",
                    parent=self.root,
                )
            elif outcome == "partial":
                detail = str(
                    report.get("message")
                    or "RSA verification skipped or incomplete source identity."
                )
                messagebox.showinfo(
                    "CDB Read-Only Partial",
                    "Coneshell V3 0003.cdb completed with outcome: partial "
                    "(RSA skipped or incomplete source identity).\n"
                    f"{detail}\n"
                    "Raw .cdb bytes were preserved untouched. See Log for details.",
                    parent=self.root,
                )
            else:
                messagebox.showerror(
                    "CDB Inspection Failed",
                    str(report.get("message") or f"Failed at stage {report.get('first_failed_stage')}"),
                    parent=self.root,
                )

        def _error(exc: Exception) -> None:
            self.stage_var.set("CDB inspection failed.")
            messagebox.showerror("CDB Inspection Error", str(exc), parent=self.root)

        self._run_in_background(_task, on_done=_done, on_error=_error, show_log=True)

    def _start_download(self) -> None:
        active_profile = self._active_capability_profile()
        if active_profile.kind == PresetCapabilityKind.DELTA:
            messagebox.showinfo(
                "Delta Update",
                "Delta Update compares live CDN and Master DB snapshots. Click Run Delta Update.",
                parent=self.root,
            )
            return
        if not self._validate_filters_live():
            messagebox.showwarning("Invalid Filter", self.filter_status_label.cget("text"))
            return

        cdb_post_opts: dict[str, Any] | None = None
        if active_profile.kind == PresetCapabilityKind.CDB and hasattr(self, "_download_right_panel"):
            panel = self._download_right_panel
            if panel.cdb_decode_sqlite_var.get() or panel.cdb_export_nonstory_var.get():
                try:
                    cdb_post_opts = self._collect_cdb_panel_options()
                except ValueError as exc:
                    messagebox.showwarning("CDB Post-Download Options", str(exc), parent=self.root)
                    return

        mf, bf, ff, literal, cdn_path = self._effective_filters()
        except_filter = self._effective_except_filter()
        preview_ui_key = self._current_preview_key(
            mf, bf, ff, literal, except_filter, cdn_path
        )
        if not mf and not bf and not ff and cdn_path == "*" and not except_filter:
            if not messagebox.askyesno(
                "Confirm Download All",
                "All filters are empty. This may download EVERY game asset (potentially tens of gigabytes). Continue?",
            ):
                return

        cached_preview = (
            self._last_preview
            if self._last_preview is not None
            and self._last_preview_key == preview_ui_key
            else None
        )
        run_settings = self._settings_for_current_target()

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> DatamineSummary:
            dm = self._get_dataminer(cb, cancel)
            summary = dm.datamine(
                manifest_filter=mf,
                assetbundle_filter=bf,
                file_filter=ff,
                except_filter=except_filter,
                literal=literal,
                cdn_path_filter=cdn_path,
                settings=run_settings,
                preview=cached_preview,
                callbacks=cb,
                cancel_event=cancel,
            )
            if (
                cdb_post_opts is not None
                and not cancel.is_set()
                and not summary.cancelled
                and summary.failed_downloads == 0
            ):
                local_0003 = self._find_local_cdb_0003(cdb_post_opts.get("local_input_path"))
                if local_0003 is not None:
                    try:
                        report = self._execute_cdb_c1_c2(local_0003, cdb_post_opts, cb)
                        if report.get("outcome") not in {"complete", "partial"}:
                            cb.on_log(
                                "warn",
                                f"[CDB] Raw Stage A download succeeded, but post-download C1/C2 failed: "
                                f"{report.get('message') or report.get('first_failed_stage')}",
                            )
                    except (CdbError, OSError, ValueError) as exc:
                        cb.on_log(
                            "warn",
                            f"[CDB] Raw Stage A download succeeded, but post-download C1/C2 failed: {exc}",
                        )
            return summary

        self._run_in_background(_task, on_done=self._on_pipeline_finished, show_log=True)

    def _on_pipeline_finished(self, summary: DatamineSummary) -> None:
        self._refresh_failed_table()
        self.stats_var.set(
            f"DL: {summary.downloaded}  |  SKIP: {summary.skipped}  |  "
            f"FAIL DL: {summary.failed_downloads}  |  CONV: {summary.converted}  |  "
            f"FAIL CONV: {summary.failed_converts}"
        )
        status_txt = "Cancelled" if summary.cancelled else "Complete"
        failure_count = summary.failed_downloads + summary.failed_converts
        self.stage_var.set(
            f"{status_txt} — {summary.downloaded:,} downloaded · "
            f"{summary.converted:,} converted · {failure_count:,} failed"
        )
        self._append_log(
            "warn" if (summary.failed_downloads or summary.failed_converts or summary.cancelled) else "success",
            f"=== RINGKASAN ({status_txt}) === Target: {summary.total_targets} | "
            f"DL: {summary.downloaded} | SKIP: {summary.skipped} | "
            f"FAIL DL: {summary.failed_downloads} | CONV: {summary.converted} | "
            f"CONTENT FILTERED: {summary.content_filtered_bundles} | "
            f"INDEXED: {summary.content_indexed_bundles} | "
            f"SCAN WARNINGS: {summary.content_scan_failures} | "
            f"FAIL CONV: {summary.failed_converts}",
        )

    # ------------------------------------------------------------------
    # Actions: Manifest Browser
    # ------------------------------------------------------------------
    def _start_load_manifests(self, *, force_refresh: bool) -> None:
        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> list[Any]:
            dm = self._get_dataminer(cb, cancel)
            cb.on_stage("Fetching manifest list from the CDN...")
            return dm.list_available_manifests(
                settings=self.settings,
                force_refresh=force_refresh,
                callbacks=cb,
                cancel_event=cancel,
            )

        def _done(manifests: list[Any]) -> None:
            self._loaded_manifests = manifests
            self._filter_manifest_tree()
            self.stage_var.set(f"Loaded {len(manifests)} manifest.")
            self.progress_bar.configure(maximum=100, value=100)
            self.progress_pct_var.set("100%")
            self._append_log("success", f"Loaded {len(manifests)} manifests from the CDN.")

        self._run_in_background(_task, on_done=_done)

    def _filter_manifest_tree(self) -> None:
        kw = self.manifest_search_var.get().strip().lower()
        for item in self.manifest_tree.get_children():
            self.manifest_tree.delete(item)
        shown = 0
        for idx, m in enumerate(self._loaded_manifests):
            desc = explain_manifest_name(m.name)
            if kw and kw not in m.name.lower() and kw not in desc.lower():
                continue
            size_str = _format_bytes(m.size) if getattr(m, "size", 0) > 0 else "-"
            self.manifest_tree.insert("", "end", iid=str(idx), values=(m.name, size_str, desc))
            shown += 1
        self.manifest_count_var.set(f"{shown} / {len(self._loaded_manifests)} manifests")

    def _get_selected_manifests(self) -> list[Any]:
        sels = self.manifest_tree.selection()
        return [self._loaded_manifests[int(i)] for i in sels if int(i) < len(self._loaded_manifests)]

    def _inspect_selected_manifest(self) -> None:
        selected = self._get_selected_manifests()
        if not selected:
            messagebox.showinfo("Select a Manifest", "Select a manifest from the table first.")
            return
        manifest = selected[0]

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> list[Any]:
            cb.on_stage(f"Reading {manifest.name}...")
            dm = self._get_dataminer(cb, cancel)
            ms = dm.get_manifests(
                f"^{re.escape(manifest.name)}$",
                base_dir=self.settings.resolve_output_dir(),
            )
            if not ms:
                return []
            return ms[0].get_files("")

        def _done(files: list[Any]) -> None:
            self.stage_var.set(f"Contents of {manifest.name}: {len(files)} files.")
            win = tk.Toplevel(self.root)
            win.after_idle(lambda window=win: self._install_control_tooltips(window))
            win.title(f"Manifest Contents: {manifest.name} ({len(files)} files)")
            win.geometry("1240x600")
            win.minsize(900, 460)
            win.configure(bg=COLORS["bg"])
            win.columnconfigure(0, weight=1)
            win.rowconfigure(1, weight=1)
            win.transient(self.root)

            top = ttk.Frame(win, style="Card.TFrame", padding=8)
            top.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
            top.columnconfigure(1, weight=1)
            ttk.Label(top, text="Search name or CDN path:", style="Card.TLabel").grid(
                row=0, column=0, padx=(0, 6)
            )
            q_var = tk.StringVar()
            q_entry = ttk.Entry(top, textvariable=q_var)
            q_entry.grid(row=0, column=1, sticky="ew")
            page_info_var = tk.StringVar(value="")
            ttk.Label(top, textvariable=page_info_var, style="Muted.TLabel").grid(
                row=0, column=2, padx=(8, 8)
            )
            previous_button = ttk.Button(top, text="Previous", state="disabled")
            previous_button.grid(row=0, column=3, padx=(0, 4))
            next_button = ttk.Button(top, text="Next", state="disabled")
            next_button.grid(row=0, column=4)

            tree = ttk.Treeview(
                win, columns=("name", "cdn_path", "local_path", "size"), show="headings"
            )
            tree.heading("name", text="File Name / Bundle")
            tree.heading("cdn_path", text="Original CDN Path")
            tree.heading("local_path", text="Local Output Path")
            tree.heading("size", text="Size")
            tree.column("name", width=260, anchor="w")
            tree.column("cdn_path", width=300, anchor="w")
            tree.column("local_path", width=520, anchor="w")
            tree.column("size", width=100, anchor="e", stretch=False)
            sb = ttk.Scrollbar(win, orient="vertical", command=tree.yview)
            tree.configure(yscrollcommand=sb.set)
            tree.grid(row=1, column=0, sticky="nsew", padx=(8, 0), pady=4)
            sb.grid(row=1, column=1, sticky="ns", pady=4, padx=(0, 8))

            def _path_text(value: Any) -> str:
                if value is None:
                    return "Unavailable"
                as_posix = getattr(value, "as_posix", None)
                return str(as_posix() if callable(as_posix) else value)

            def _local_relative(file_entry: Any) -> str:
                local_value = getattr(file_entry, "path", None)
                if local_value is None:
                    return "Unavailable"
                local_path = Path(local_value)
                base_dir = getattr(manifest, "_base_dir", None)
                try:
                    return (
                        local_path.relative_to(Path(base_dir)).as_posix()
                        if base_dir is not None
                        else local_path.as_posix()
                    )
                except (ValueError, OSError):
                    return local_path.as_posix()

            page_state = {"page": 0}

            def _render_page() -> None:
                indices, current_page, page_count, match_count = _delta_review_page_indices(
                    files,
                    q_var.get(),
                    page_state["page"],
                    DELTA_REVIEW_PAGE_SIZE,
                )
                page_state["page"] = current_page
                old_rows = tree.get_children()
                if old_rows:
                    tree.delete(*old_rows)
                for index in indices:
                    file_entry = files[index]
                    raw_path = getattr(file_entry, "raw_path", None)
                    tree.insert(
                        "", "end", iid=str(index),
                        values=(
                            file_entry.name,
                            _path_text(raw_path) if raw_path is not None else "Unavailable",
                            _local_relative(file_entry),
                            _format_bytes(getattr(file_entry, "size", 0)),
                        ),
                    )
                if match_count:
                    first = current_page * DELTA_REVIEW_PAGE_SIZE + 1
                    last = first + len(indices) - 1
                    page_info_var.set(
                        f"Showing {first:,}–{last:,} of {match_count:,} · "
                        f"Page {current_page + 1}/{page_count}"
                    )
                else:
                    page_info_var.set("No matching entries")
                previous_button.configure(
                    state="normal" if current_page > 0 else "disabled"
                )
                next_button.configure(
                    state="normal" if current_page + 1 < page_count else "disabled"
                )

            def _change_page(offset: int) -> None:
                page_state["page"] += offset
                _render_page()

            def _search_changed(*_: Any) -> None:
                page_state["page"] = 0
                _render_page()

            def _use_as_target(event: Any) -> str | None:
                row = tree.identify_row(event.y)
                if not row:
                    return None
                file_entry = files[int(row)]
                same_name_entries = [
                    entry for entry in files
                    if str(getattr(entry, "name", "")) == str(file_entry.name)
                ]
                if len(same_name_entries) > 1:
                    messagebox.showwarning(
                        "Filename Is Not Unique",
                        "This manifest contains multiple entries with the same filename. "
                        "The Download filename filter cannot distinguish their full paths, "
                        "so the handoff was cancelled to prevent an unintended download.",
                        parent=win,
                    )
                    return "break"
                raw_path = getattr(file_entry, "raw_path", None)
                if raw_path is None:
                    messagebox.showwarning(
                        "Original CDN Path Unavailable",
                        "This entry has no preserved original CDN path. It cannot be safely handed off.",
                        parent=win,
                    )
                    return "break"
                as_posix = getattr(raw_path, "as_posix", None)
                raw_path_text = str(as_posix() if callable(as_posix) else raw_path)
                if self._apply_exact_download_target(
                    manifest.name,
                    file_entry.name,
                    raw_cdn_path=raw_path_text,
                    source="Inspect Manifest",
                ):
                    win.destroy()
                return "break"

            previous_button.configure(command=lambda: _change_page(-1))
            next_button.configure(command=lambda: _change_page(1))
            q_var.trace_add("write", _search_changed)
            tree.bind("<Double-1>", _use_as_target)

            footer = ttk.Frame(win, style="Card.TFrame", padding=8)
            footer.grid(row=2, column=0, columnspan=2, sticky="ew", padx=8, pady=(4, 8))
            ttk.Label(
                footer,
                text=(
                    "Double-click a unique entry to prepare its exact CDN-root filter. "
                    "No download starts until Preview and Start Download."
                ),
                style="Muted.TLabel",
            ).pack(side="left")

            _render_page()
            q_entry.focus_set()
            win.bind("<Escape>", lambda _event: win.destroy())

        self._run_in_background(_task, on_done=_done)

    def _apply_exact_download_target(
        self,
        manifest_name: str,
        target_name: str,
        *,
        raw_cdn_path: str | None = None,
        source: str = "manifest inspection",
    ) -> bool:
        """Prepare one concrete CDN entry as exact filters without starting a download."""
        if getattr(self, "_busy", False):
            return False
        try:
            filters = build_exact_target_filters(
                manifest_name, target_name, raw_cdn_path=raw_cdn_path
            )
        except ValueError as exc:
            messagebox.showwarning("Unsupported Download Target", str(exc))
            return False
        if filters.cdn_path_filter == "*":
            messagebox.showwarning(
                "Original CDN Path Required",
                "The original CDN path could not be verified. Select the entry again from Inspect Manifest.",
            )
            return False

        self._applying_preset = True
        try:
            self._set_cdn_path_filter_value(filters.cdn_path_filter)
            self.manifest_filter_var.set(filters.manifest_filter)
            self.bundle_filter_var.set(filters.assetbundle_filter)
            self.file_filter_var.set(filters.file_filter)
            self.literal_search_var.set(False)
            self._exact_target_requires_all_content = filters.requires_all_bundle_content
        finally:
            self._applying_preset = False

        self._last_preview = None
        self._last_preview_key = None
        self._active_capability_override = None
        self._clear_preset_selection()

        if filters.requires_all_bundle_content:
            detail = (
                "All supported bundle content is enabled for this run only; "
                "the saved content profile is unchanged."
            )
        elif target_name.casefold().endswith(".awb"):
            detail = "Exact audio target; its original CDN root is preserved."
        elif target_name.casefold().endswith(".acb"):
            detail = "Exact audio container target; its original CDN root is preserved."
        else:
            detail = "Exact video target; its original CDN root is preserved."
        self.preset_desc_var.set(
            f"[Exact target · {source}] {manifest_name} → {target_name} · "
            f"CDN {filters.cdn_path_filter}. {detail}"
        )
        self._show_download_targets_tab()
        if hasattr(self, "_download_right_panel"):
            self._sync_download_capability_ui()
        else:
            self._validate_filters_live()
            self._update_download_action_summary()
        self.stage_var.set(
            f"Exact target prepared: {target_name} ({filters.cdn_path_filter}). Run Preview Targets before downloading."
        )
        self._append_log(
            "info",
            f"Prepared exact target from {source}: {manifest_name} → {target_name}; "
            f"CDN root {filters.cdn_path_filter}. No download was started.",
        )
        return True

    def _send_manifest_to_download_tab(self) -> None:
        if getattr(self, "_busy", False):
            return
        selected = self._get_selected_manifests()
        if not selected:
            messagebox.showinfo("Select a Manifest", "Select at least one manifest first.")
            return
        try:
            cdn_path_filter = manifest_cdn_path_filter(selected)
        except ValueError as exc:
            messagebox.showwarning("Unsupported Manifest Selection", str(exc))
            return

        pattern = "|".join(f"^{re.escape(m.name)}$" for m in selected)
        self._applying_preset = True
        try:
            self._exact_target_requires_all_content = False
            self.literal_search_var.set(False)
            self._set_cdn_path_filter_value(cdn_path_filter)
            self.manifest_filter_var.set(pattern)
            self.bundle_filter_var.set("")
            self.file_filter_var.set("")
        finally:
            self._applying_preset = False
        self._last_preview = None
        self._last_preview_key = None
        self._active_capability_override = None
        self._clear_preset_selection()
        self.preset_desc_var.set(
            f"[Manual CDN manifest] {len(selected)} selected · CDN roots {cdn_path_filter}. "
            "Review the actual targets in Preview."
        )
        self._show_download_targets_tab()
        if hasattr(self, "_download_right_panel"):
            self._sync_download_capability_ui()
        else:
            self._update_download_action_summary()
        self._append_log(
            "info",
            f"Manifest filter sent to Download tab: {pattern}; CDN roots: {cdn_path_filter}",
        )

    def _download_selected_manifests(self) -> None:
        selected = self._get_selected_manifests()
        if not selected:
            messagebox.showinfo("Select a Manifest", "Select at least one manifest first.")
            return
        pattern = "|".join(f"^{m.name}$" for m in selected)
        names = ", ".join(m.name for m in selected[:5])
        if len(selected) > 5:
            names += f" (+{len(selected) - 5} more)"
        if not messagebox.askyesno(
            "Confirm Download",
            f"Download the full contents of {len(selected)} selected manifests?\n({names})",
        ):
            return
        run_settings = replace(self.settings)

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> DatamineSummary:
            dm = self._get_dataminer(cb, cancel)
            return dm.datamine(
                manifest_filter=pattern,
                assetbundle_filter="",
                file_filter="",
                literal=False,
                settings=run_settings,
                callbacks=cb,
                cancel_event=cancel,
            )

        self._run_in_background(_task, on_done=self._on_pipeline_finished, show_log=True)

    # ------------------------------------------------------------------
    # Actions: Local Offline Converter
    # ------------------------------------------------------------------
    def _add_local_files(self) -> None:
        picked = filedialog.askopenfilenames(
            title="Select Raw Asset Files",
            filetypes=[
                ("Game Raw Assets", "*.unity3d *.awb *.usm"),
                ("Unity AssetBundle", "*.unity3d"),
                ("Audio Archive", "*.awb"),
                ("Criware Video", "*.usm"),
                ("All Files", "*.*"),
            ],
        )
        for p_str in picked:
            p = Path(p_str)
            if p not in self._local_paths:
                self._local_paths.append(p)
                self.local_listbox.insert("end", str(p))

    def _add_local_folder(self) -> None:
        folder = filedialog.askdirectory(title="Select a folder containing .unity3d / .awb / .usm files")
        if folder:
            p = Path(folder)
            if p not in self._local_paths:
                self._local_paths.append(p)
                self.local_listbox.insert("end", f"[FOLDER] {p}")

    def _clear_local_files(self) -> None:
        self._local_paths.clear()
        self.local_listbox.delete(0, "end")

    def _start_local_convert(self) -> None:
        if not self._local_paths:
            messagebox.showinfo("Empty List", "Add at least one file or folder first.")
            return
        conv_settings = replace(
            self.settings,
            enable_convert=True,
            download_mode=(
                DownloadMode.REDOWNLOAD.value
                if self.local_overwrite_var.get()
                else DownloadMode.SKIP.value
            ),
            convert_images=self.local_img_var.get(),
            convert_storydata=self.local_story_var.get(),
            convert_text=self.local_text_var.get(),
            convert_spine=self.local_spine_var.get(),
            convert_audio=self.local_audio_var.get(),
            convert_video=self.local_video_var.get(),
        )
        targets = list(self._local_paths)
        flt = self.local_filter_var.get().strip()

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> DatamineSummary:
            return Dataminer.convert_local_files(
                targets,
                file_filter=flt,
                literal=False,
                settings=conv_settings,
                callbacks=cb,
                cancel_event=cancel,
            )

        self._run_in_background(_task, on_done=self._on_pipeline_finished, show_log=True)

    # ------------------------------------------------------------------
    # Actions: Glossary & Decoder
    # ------------------------------------------------------------------
    def _run_decoder(self) -> None:
        target = self.decode_input_var.get().strip()
        lines = explain_asset_name(target) if target else ["Enter an asset path or numeric ID."]
        self.decode_output.configure(state="normal")
        self.decode_output.delete("1.0", "end")
        self.decode_output.insert("1.0", "\n".join(f"• {line}" for line in lines))
        self.decode_output.configure(state="disabled")

    def _populate_glossary_table(self, keyword: str) -> None:
        for child in self.gloss_tree.get_children():
            self.gloss_tree.delete(child)
        terms = search_glossary(keyword) if keyword.strip() else ASSET_GLOSSARY
        for term in terms:
            self.gloss_tree.insert(
                "", "end", values=(term.scope, term.code, term.meaning, term.notes)
            )

    # ------------------------------------------------------------------
    # Actions: Retry Failed
    # ------------------------------------------------------------------
    def _refresh_failed_table(self) -> None:
        for child in self.failed_tree.get_children():
            self.failed_tree.delete(child)
        try:
            records = Dataminer.load_failed_records()
        except RuntimeError as exc:
            self.failed_count_var.set("Failed-task queue needs recovery")
            self._append_log("error", f"Unable to read failed-task queue: {exc}")
            return
        for rec in records:
            self.failed_tree.insert(
                "",
                "end",
                values=(
                    rec.get("name", ""),
                    rec.get("source", "cdn"),
                    rec.get("kind", ""),
                    rec.get("failure_stage", "download"),
                    _format_bytes(int(rec.get("size", 0))),
                    rec.get("error", ""),
                ),
            )
        self.failed_count_var.set(f"{len(records)} failed tasks")

    def _clear_failed_list(self) -> None:
        Dataminer.clear_failed_records()
        self._refresh_failed_table()
        self._append_log("info", "The failed download list (failed_tasks.json) was cleared.")

    def _start_retry_failed(self) -> None:
        try:
            records = Dataminer.load_failed_records()
        except RuntimeError as exc:
            self._append_log("error", f"Cannot retry failed tasks: {exc}")
            messagebox.showerror(
                "Failed-task Queue Error",
                f"The saved retry queue could not be read. Its original file was left untouched.\n\n{exc}\n\nRecover the file or explicitly clear it before retrying.",
            )
            return
        if not records:
            messagebox.showinfo("Empty", "No failed files were found in failed_tasks.json.")
            return
        run_settings = replace(self.settings)

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> DatamineSummary:
            dm = self._get_dataminer(cb, cancel)
            return dm.retry_failed(
                settings=run_settings, callbacks=cb, cancel_event=cancel
            )

        self._run_in_background(_task, on_done=self._on_pipeline_finished, show_log=True)

    # ------------------------------------------------------------------
    # Actions: Spine .skel Builder
    # ------------------------------------------------------------------
    def _update_spine_hint(self) -> None:
        uid = self.spine_unit_var.get().strip()
        if uid.isdigit() and len(uid) == 6:
            self.spine_hint_var.set(f"Unit Info: {decode_unit_id(uid)}")
        else:
            self.spine_hint_var.set("Enter a 6-digit Unit ID (for example, 100111 for Hiyori).")

    def _validate_spine_uid(self) -> int | None:
        uid = self.spine_unit_var.get().strip()
        if not uid.isdigit() or len(uid) != 6:
            messagebox.showwarning("Invalid Unit ID", "Unit ID must contain exactly 6 digits (for example, 100111).")
            return None
        return int(uid)

    def _start_download_spine_deps(self) -> None:
        uid = self._validate_spine_uid()
        if uid is None:
            return
        run_settings = replace(self.settings)

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> DatamineSummary:
            dm = self._get_dataminer(cb, cancel)
            return dm.download_spine_dependencies(
                uid, settings=run_settings, callbacks=cb, cancel_event=cancel
            )

        self._run_in_background(_task, on_done=self._on_pipeline_finished, show_log=True)

    def _start_build_skel(self) -> None:
        uid = self._validate_spine_uid()
        if uid is None:
            return

        def _task(cb: DatamineCallbacks, cancel: threading.Event) -> Path | None:
            cb.on_stage(f"Building Spine .skel for Unit {uid}...")
            dm = self._get_dataminer(cb, cancel)
            return dm.get_skel(uid, on_log=cb.on_log)

        def _done(path: Path | None) -> None:
            self.progress_bar.configure(maximum=100, value=100)
            if path is not None:
                self.stage_var.set(f"Build complete: {path.name}")
                messagebox.showinfo("Build Complete", f"The .skel file was created successfully:\n{path.resolve()}")
            else:
                self.stage_var.set("Unable to build .skel (see the log).")
                messagebox.showwarning(
                    "Build Failed",
                    "Required .cysp files are missing or the Unit ID was not found. See the log for details.",
                )

        self._run_in_background(_task, on_done=_done, show_log=True)

    # ------------------------------------------------------------------
    # Miscellaneous Helpers
    # ------------------------------------------------------------------
    def _browse_output_dir(self) -> None:
        chosen = filedialog.askdirectory(title="Select Output Folder")
        if chosen:
            self.set_output_dir.set(chosen)

    def _browse_exe(self, target_var: tk.StringVar, tool_name: str) -> None:
        chosen = filedialog.askopenfilename(
            title=f"Select executable {tool_name}",
            filetypes=[("Executable", "*.exe"), ("All Files", "*.*")],
        )
        if chosen:
            target_var.set(chosen)

    def _open_output_folder(self) -> None:
        try:
            _open_folder_in_os(self.settings.resolve_output_dir())
        except Exception as exc:
            messagebox.showerror("Unable to Open Folder", str(exc))

    def _set_preview_text(self, text: str) -> None:
        self.preview_text.configure(state="normal")
        self.preview_text.delete("1.0", "end")
        self.preview_text.insert("1.0", text)
        self.preview_text.configure(state="disabled")

    def _append_log(self, level: str, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        tag = level if level in ("info", "success", "skip", "warn", "error") else "info"
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{ts}] {message}\n", tag)
        # Keep the long-running GUI responsive and memory use predictable.
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        excess = line_count - 5000
        if excess > 0:
            self.log_text.delete("1.0", f"{excess + 1}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
        if getattr(self, "_busy", False):
            return
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _save_log(self) -> None:
        dest = filedialog.asksaveasfilename(
            title="Save Session Log",
            defaultextension=".txt",
            initialfile="kyouka_log.txt",
            filetypes=[("Text File", "*.txt"), ("All Files", "*.*")],
        )
        if dest:
            Path(dest).write_text(self.log_text.get("1.0", "end"), encoding="utf-8")
            self._append_log("success", f"Log saved to {dest}")

    def _on_close(self) -> None:
        if self._busy:
            if getattr(self, "_close_when_idle", False):
                return
            if not messagebox.askyesno(
                "Task Still Running",
                "A download or conversion is still running. Stop the task and exit?",
            ):
                return
            # Keep Tk alive while the worker observes cancellation, terminates
            # any converter process tree, and flushes its final queue state.
            self._close_when_idle = True
            self._request_cancel()
            self._wait_for_cancelled_task_before_close()
            return
        self.root.destroy()

    def _wait_for_cancelled_task_before_close(self) -> None:
        """Destroy the window only after the cancelled background task has drained."""
        try:
            if not self.root.winfo_exists():
                return
        except tk.TclError:
            return

        if not self._busy:
            self.root.destroy()
            return

        try:
            self.root.after(100, self._wait_for_cancelled_task_before_close)
        except tk.TclError:
            return


SPLASH_STARTUP_TIMEOUT_SECONDS = 12.0


def _should_dismiss_startup_splash(
    startup_ready: bool,
    elapsed_seconds: float,
    *,
    timeout_seconds: float = SPLASH_STARTUP_TIMEOUT_SECONDS,
) -> bool:
    """Dismiss only when TruthVersion is ready or the bounded wait has expired."""
    return bool(startup_ready) or float(elapsed_seconds) >= max(0.0, float(timeout_seconds))


def launch_gui() -> None:
    """Keep the splash visible until TruthVersion is ready or its timeout expires."""
    root = tk.Tk()
    root.withdraw()
    apply_window_icon(root)
    splash = KyoukaSplashScreen(root, version=__version__)
    splash.set_status("Preparing the asset workspace...", 0.08)
    splash.process_events()
    try:
        app = KyoukaAssetExplorerApp(root)
        root.update_idletasks()
        started_at = time.monotonic()
        deadline = started_at + SPLASH_STARTUP_TIMEOUT_SECONDS

        def _show_main_window() -> None:
            splash.close()
            try:
                root.deiconify()
                root.lift()
            except tk.TclError:
                pass

        def _poll_startup() -> None:
            try:
                if not root.winfo_exists():
                    splash.close()
                    return
            except tk.TclError:
                splash.close()
                return

            if app._startup_ready:
                version = app._startup_truth_version
                status = (
                    f"Ready · TruthVersion {version}"
                    if version is not None
                    else "Ready · using configured version"
                )
                splash.set_status(status, 1.0)
                root.after(220, _show_main_window)
                return

            now = time.monotonic()
            elapsed = max(0.0, now - started_at)
            if _should_dismiss_startup_splash(
                False,
                elapsed,
                timeout_seconds=SPLASH_STARTUP_TIMEOUT_SECONDS,
            ):
                splash.set_status(
                    "Startup timeout · TruthVersion check continues in background",
                    0.96,
                )
                root.after(220, _show_main_window)
                return

            progress = min(0.9, 0.12 + elapsed / SPLASH_STARTUP_TIMEOUT_SECONDS * 0.72)
            splash.set_status(app._startup_status, progress)
            root.after(75, _poll_startup)

        root.after(0, _poll_startup)
        root.mainloop()
    except Exception:
        splash.close()
        root.destroy()
        raise


# Backward-compatible name for scripts importing the previous GUI class.
PAEStudioApp = KyoukaAssetExplorerApp


if __name__ == "__main__":
    launch_gui()
