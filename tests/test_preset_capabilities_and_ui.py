"""Headless regression tests for preset capabilities, modular UI panels, and Options menu."""
from __future__ import annotations

import ast
import json
import re
import tempfile
import threading
import tkinter as tk
from tkinter import ttk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.alias_catalog import AliasCatalog, AliasResolution
from src.cli import PRESETS
from src.config import RuntimeSettings
from src.gui import CDN_PATH_VALUE_TO_LABEL, DELTA_PRESET, KyoukaAssetExplorerApp
from src.metadata_catalog import MetadataCatalog, MetadataSearchResult
from src.preset_capabilities import (
    ALL_CONVERSION_FIELDS,
    CDB_ASSETBUNDLE_FILTER,
    CDB_CDN_PATH_FILTER,
    CDB_MANIFEST_FILTER,
    PresetCapabilityKind,
    resolve_preset_capability,
)
from src.preset_resolver import build_exact_target_filters
from src.ui.download_right_panel import (
    DownloadRightPanelWidgets,
    build_download_right_panel,
)
from src.ui.metadata_footer import (
    METADATA_EXPORT_LABELS,
    MetadataFooterWidgets,
    build_metadata_footer,
)


class FakeValue:
    def __init__(self, value=None) -> None:
        self.value = value

    def get(self):
        return self.value

    def set(self, value) -> None:
        self.value = value


class FakeGridWidget:
    def __init__(self, name: str = "widget", *, mapped: bool = True) -> None:
        self.name = name
        self.mapped = mapped
        self.configured: list[dict] = []
        self.grid_calls: list[dict] = []

    def grid(self, **kwargs) -> None:
        self.mapped = True
        self.grid_calls.append(dict(kwargs))

    def grid_remove(self) -> None:
        self.mapped = False

    def configure(self, **kwargs) -> None:
        self.configured.append(dict(kwargs))

    def winfo_ismapped(self) -> bool:
        return self.mapped

    def winfo_exists(self) -> bool:
        return True


class FakeTreeview:
    def __init__(self) -> None:
        self.rows: list[tuple[str, tuple]] = []
        self._selection: tuple[str, ...] = ()
        self.focused: str | None = None
        self.cleared_selections: list[tuple[str, ...]] = []

    def selection(self) -> tuple[str, ...]:
        return self._selection

    def selection_set(self, *items: str) -> None:
        self._selection = tuple(items)

    def selection_remove(self, *items: str) -> None:
        self.cleared_selections.append(tuple(items))
        self._selection = tuple(item for item in self._selection if item not in items)

    def get_children(self) -> tuple[str, ...]:
        return tuple(iid for iid, _values in self.rows)

    def delete(self, *items: str) -> None:
        drop = set(items)
        self.rows = [(iid, values) for iid, values in self.rows if iid not in drop]

    def insert(self, _parent: str, _index: str, *, iid: str, values: tuple, **_kw) -> str:
        self.rows.append((iid, values))
        return iid

    def focus(self, item: str) -> None:
        self.focused = item


class PresetCapabilitiesAndUiTests(unittest.TestCase):
    def test_resolve_all_six_preset_capabilities_without_label_heuristics(self) -> None:
        delta_profile = resolve_preset_capability(DELTA_PRESET)
        self.assertEqual(delta_profile.kind, PresetCapabilityKind.DELTA)
        self.assertTrue(delta_profile.is_special)
        self.assertEqual(delta_profile.panel_mode, "delta")
        self.assertEqual(delta_profile.allowed_conversion_fields, ())
        self.assertFalse(delta_profile.show_preview_targets_button)
        self.assertFalse(delta_profile.show_download_metadata_button)

        saved_delta = resolve_preset_capability(
            {"preset_type": "custom", "preset_kind": "delta", "label": "Sound Music Fake"}
        )
        self.assertEqual(saved_delta.kind, PresetCapabilityKind.DELTA)

        cdb_builtin = next(p for p in PRESETS if p.get("target_family") == "cdb")
        cdb_profile = resolve_preset_capability(cdb_builtin)
        self.assertEqual(cdb_profile.kind, PresetCapabilityKind.CDB)
        self.assertTrue(cdb_profile.is_special)
        self.assertEqual(cdb_profile.panel_mode, "cdb")
        self.assertTrue(cdb_profile.lock_target_filters)
        self.assertFalse(cdb_profile.show_file_filter)
        self.assertFalse(cdb_profile.show_exclude_filter)
        self.assertFalse(cdb_profile.show_bundle_content_filter)
        self.assertEqual(cdb_profile.allowed_conversion_fields, ())
        self.assertTrue(cdb_profile.show_preview_targets_button)
        self.assertFalse(cdb_profile.show_download_metadata_button)

        saved_cdb = resolve_preset_capability(
            {"preset_type": "custom", "preset_kind": "cdb", "cdn": "SAVED", "cdn_path_filter": "*"}
        )
        self.assertEqual(saved_cdb.kind, PresetCapabilityKind.CDB)

        # Misleading label must never override typed metadata / cdn_path_filter
        ab_profile = resolve_preset_capability(
            {"label": "Video Movie Sound Fake", "cdn": "a/", "preset_type": "builtin"}
        )
        self.assertEqual(ab_profile.kind, PresetCapabilityKind.ASSET_BUNDLE)
        self.assertFalse(ab_profile.is_special)
        self.assertEqual(ab_profile.panel_mode, "standard")
        self.assertTrue(ab_profile.show_bundle_content_filter)
        self.assertEqual(
            ab_profile.allowed_conversion_fields,
            ("convert_images", "convert_storydata", "convert_text", "convert_spine"),
        )

        sound_profile = resolve_preset_capability(
            {"label": "AssetBundle Fake", "cdn": "SAVED", "cdn_path_filter": "v/|b/|s/"}
        )
        self.assertEqual(sound_profile.kind, PresetCapabilityKind.SOUND)
        self.assertFalse(sound_profile.show_assetbundle_filter)
        self.assertFalse(sound_profile.show_bundle_content_filter)
        self.assertTrue(sound_profile.show_file_filter)
        self.assertEqual(sound_profile.allowed_conversion_fields, ("convert_audio",))

        movie_profile = resolve_preset_capability({"cdn": "m/"})
        self.assertEqual(movie_profile.kind, PresetCapabilityKind.MOVIE)
        self.assertFalse(movie_profile.show_assetbundle_filter)
        self.assertFalse(movie_profile.show_bundle_content_filter)
        self.assertTrue(movie_profile.show_file_filter)
        self.assertEqual(movie_profile.allowed_conversion_fields, ("convert_video",))

        custom_profile = resolve_preset_capability({"cdn": "*", "manifest_filter": "__CUSTOM__"})
        self.assertEqual(custom_profile.kind, PresetCapabilityKind.CUSTOM)
        self.assertEqual(custom_profile.allowed_conversion_fields, ALL_CONVERSION_FIELDS)
        self.assertTrue(custom_profile.show_assetbundle_filter)
        self.assertTrue(custom_profile.show_bundle_content_filter)

    def _make_fake_panel(self) -> DownloadRightPanelWidgets:
        panel = object.__new__(DownloadRightPanelWidgets)
        panel.delta_panel = FakeGridWidget("delta_panel")
        panel.cdb_panel = FakeGridWidget("cdb_panel")
        panel.standard_panel = FakeGridWidget("standard_panel")
        panel.bundle_filter_label = FakeGridWidget("bundle_filter_label")
        panel.bundle_filter_entry = FakeGridWidget("bundle_filter_entry")
        panel.file_filter_label = FakeGridWidget("file_filter_label")
        panel.file_filter_entry = FakeGridWidget("file_filter_entry")
        panel.except_box = FakeGridWidget("except_box")
        panel.content_box = FakeGridWidget("content_box")
        panel.quick_enable_conv_check = FakeGridWidget("quick_enable_conv_check")
        panel.sub_conv = FakeGridWidget("sub_conv")
        panel.quick_conv_checks_by_field = {
            field: FakeGridWidget(field) for field in ALL_CONVERSION_FIELDS
        }
        panel.delta_baseline_status_var = FakeValue("")
        panel.delta_scope_var = FakeValue("All new / changed")
        panel.delta_include_media_var = FakeValue(False)
        panel.cdb_decode_sqlite_var = FakeValue(False)
        panel.cdb_export_nonstory_var = FakeValue(False)
        panel.cdb_skip_signature_var = FakeValue(False)
        panel.cdb_overwrite_var = FakeValue(False)
        panel.cdb_output_sqlite_entry = FakeGridWidget("cdb_output_sqlite_entry")
        panel.cdb_output_sqlite_browse_btn = FakeGridWidget("cdb_output_sqlite_browse_btn")
        panel.cdb_category_checks = {"homescreen": FakeGridWidget("homescreen")}
        panel.cdb_export_format_combo = FakeGridWidget("cdb_export_format_combo")
        panel.cdb_export_dir_entry = FakeGridWidget("cdb_export_dir_entry")
        panel.cdb_export_dir_browse_btn = FakeGridWidget("cdb_export_dir_browse_btn")
        panel.cdb_cert_entry = FakeGridWidget("cdb_cert_entry")
        panel.cdb_cert_browse_btn = FakeGridWidget("cdb_cert_browse_btn")
        panel.cdb_tally_entry = FakeGridWidget("cdb_tally_entry")
        panel.cdb_tally_browse_btn = FakeGridWidget("cdb_tally_browse_btn")
        return panel

    def _make_capability_app(self) -> tuple[KyoukaAssetExplorerApp, DownloadRightPanelWidgets]:
        panel = self._make_fake_panel()
        app = object.__new__(KyoukaAssetExplorerApp)
        app._busy = False
        app.settings = RuntimeSettings()
        app._download_right_panel = panel
        app._preset_entries = [dict(DELTA_PRESET), *[{**p, "preset_type": "builtin"} for p in PRESETS]]
        app._preset_status_by_index = {}
        app.preset_tree = FakeTreeview()
        for idx, entry in enumerate(app._preset_entries):
            app.preset_tree.insert("", "end", iid=str(idx), values=(entry.get("cdn", "*"), entry.get("label", "")))
        app.btn_delete_preset = FakeGridWidget("btn_delete_preset")
        app.btn_run_delta = FakeGridWidget("btn_run_delta")
        app.btn_preview = FakeGridWidget("btn_preview")
        app.btn_download = FakeGridWidget("btn_download")
        app.btn_metadata_queue = FakeGridWidget("btn_metadata_queue")
        app.btn_clear_metadata_queue = FakeGridWidget("btn_clear_metadata_queue")
        app.delta_scope_combo = FakeGridWidget("delta_scope_combo")
        app.delta_include_media_check = FakeGridWidget("delta_include_media_check")
        app.delta_scope_var = panel.delta_scope_var
        app.delta_include_media_var = panel.delta_include_media_var
        app.preset_desc_var = FakeValue("")
        app.stage_var = FakeValue("")
        app.manifest_filter_var = FakeValue("")
        app.bundle_filter_var = FakeValue("")
        app.file_filter_var = FakeValue("")
        app.except_filter_var = FakeValue("")
        app.literal_search_var = FakeValue(False)
        app.cdn_path_display_var = FakeValue("* — All CDN Paths")
        app.asset_content_profile_var = FakeValue("All supported")
        app.filter_status_label = FakeGridWidget("filter_status_label")
        app.action_target_summary_var = FakeValue("")
        app.action_preview_summary_var = FakeValue("")
        app._exact_target_requires_all_content = False
        app._last_preview = None
        app._last_preview_key = None
        app._show_download_targets_tab = Mock()
        app._append_log = Mock()
        return app, panel

    def test_exact_target_and_manifest_handoff_clear_delta_selection_and_restore_capability(self) -> None:
        app, panel = self._make_capability_app()

        # Start selected on row "0" (DELTA)
        app.preset_tree.selection_set("0")
        KyoukaAssetExplorerApp._on_preset_selected(app)
        self.assertEqual(app._active_capability.kind, PresetCapabilityKind.DELTA)
        self.assertFalse(app.btn_preview.mapped)
        self.assertFalse(app.btn_download.mapped)
        self.assertTrue(panel.delta_panel.mapped)
        self.assertEqual(KyoukaAssetExplorerApp._effective_filters(app), ("", "", "", False, "*"))

        # Hand off exact .unity3d target (a/) even if a stale capability override existed
        app._active_capability_override = resolve_preset_capability(DELTA_PRESET)
        applied = KyoukaAssetExplorerApp._apply_exact_download_target(
            app,
            "storydata2_assetmanifest",
            "storydata_1001.unity3d",
            raw_cdn_path="a/storydata_1001.unity3d",
        )
        self.assertTrue(applied)
        self.assertEqual(app.preset_tree.selection(), ())
        self.assertIsNone(app._active_capability_override)
        self.assertEqual(app._active_capability.kind, PresetCapabilityKind.ASSET_BUNDLE)
        self.assertTrue(panel.standard_panel.mapped)
        self.assertFalse(panel.delta_panel.mapped)
        self.assertTrue(app.btn_preview.mapped)
        self.assertTrue(app.btn_download.mapped)
        self.assertEqual(
            KyoukaAssetExplorerApp._effective_filters(app),
            ("^(?:storydata2_assetmanifest)$", r"^(?:storydata_1001\.unity3d)$", "", False, "a/"),
        )

        # Return to row "0" (DELTA), then send an m/ Movie manifest to Download tab
        app.preset_tree.selection_set("0")
        KyoukaAssetExplorerApp._on_preset_selected(app)
        self.assertEqual(app._active_capability.kind, PresetCapabilityKind.DELTA)
        app._active_capability_override = resolve_preset_capability(DELTA_PRESET)
        app._get_selected_manifests = Mock(return_value=[SimpleNamespace(name="movie2manifest")])
        KyoukaAssetExplorerApp._send_manifest_to_download_tab(app)

        self.assertEqual(app.preset_tree.selection(), ())
        self.assertIsNone(app._active_capability_override)
        self.assertEqual(app._active_capability.kind, PresetCapabilityKind.MOVIE)
        self.assertTrue(panel.standard_panel.mapped)
        self.assertTrue(app.btn_preview.mapped)
        self.assertTrue(app.btn_download.mapped)
        self.assertEqual(
            KyoukaAssetExplorerApp._effective_filters(app),
            ("^movie2manifest$", "", "", False, "m/"),
        )

    def test_manual_cdn_path_edit_transitions_from_sound_preset_to_asset_bundle(self) -> None:
        app, panel = self._make_capability_app()
        voice_idx = str(
            next(i for i, item in enumerate(app._preset_entries) if item.get("cdn") == "v/")
        )
        app.preset_tree.selection_set(voice_idx)
        KyoukaAssetExplorerApp._on_preset_selected(app)
        self.assertEqual(app._active_capability.kind, PresetCapabilityKind.SOUND)
        self.assertTrue(panel.quick_conv_checks_by_field["convert_audio"].mapped)
        self.assertFalse(panel.quick_conv_checks_by_field["convert_images"].mapped)

        # Manual CDN Path changes update capability immediately across a/ -> v/ -> m/ -> *
        app.cdn_path_display_var.set(CDN_PATH_VALUE_TO_LABEL["a/"])
        KyoukaAssetExplorerApp._on_manual_filter_edit(app)
        self.assertEqual(app.preset_tree.selection(), ())
        self.assertEqual(app._active_capability_profile().kind, PresetCapabilityKind.ASSET_BUNDLE)
        self.assertEqual(app._active_capability.kind, PresetCapabilityKind.ASSET_BUNDLE)
        self.assertTrue(panel.quick_conv_checks_by_field["convert_images"].mapped)
        self.assertFalse(panel.quick_conv_checks_by_field["convert_audio"].mapped)

        app.cdn_path_display_var.set(CDN_PATH_VALUE_TO_LABEL["v/"])
        KyoukaAssetExplorerApp._on_manual_filter_edit(app)
        self.assertEqual(app._active_capability.kind, PresetCapabilityKind.SOUND)
        self.assertTrue(panel.quick_conv_checks_by_field["convert_audio"].mapped)

        app.cdn_path_display_var.set(CDN_PATH_VALUE_TO_LABEL["m/"])
        KyoukaAssetExplorerApp._on_manual_filter_edit(app)
        self.assertEqual(app._active_capability.kind, PresetCapabilityKind.MOVIE)
        self.assertTrue(panel.quick_conv_checks_by_field["convert_video"].mapped)

        app.cdn_path_display_var.set(CDN_PATH_VALUE_TO_LABEL["*"])
        KyoukaAssetExplorerApp._on_manual_filter_edit(app)
        self.assertEqual(app._active_capability.kind, PresetCapabilityKind.CUSTOM)
        for field in ALL_CONVERSION_FIELDS:
            self.assertTrue(panel.quick_conv_checks_by_field[field].mapped)

    def test_cdb_local_action_accepts_complete_outcome_and_forwards_overwrite_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root_dir = Path(temp)
            cdb_file = root_dir / "a" / "masterdata_master_0003.cdb"
            cdb_file.parent.mkdir(parents=True, exist_ok=True)
            cdb_file.write_bytes(b"placeholder")
            cert_file = root_dir / "cert.bin"
            cert_file.write_bytes(b"\x00" * 472)

            panel = SimpleNamespace(
                cdb_decode_sqlite_var=FakeValue(True),
                cdb_export_nonstory_var=FakeValue(False),
                cdb_category_vars={
                    "homescreen": FakeValue(True),
                    "guildhouse": FakeValue(False),
                    "skill": FakeValue(False),
                    "monster": FakeValue(False),
                },
                cdb_export_format_var=FakeValue("csv"),
                cdb_skip_signature_var=FakeValue(False),
                cdb_overwrite_var=FakeValue(False),
                cdb_cert_path_var=FakeValue(str(cert_file)),
                cdb_tally_path_var=FakeValue(""),
                cdb_output_sqlite_var=FakeValue(str(root_dir / "decoded.sqlite")),
                cdb_export_dir_var=FakeValue(str(root_dir / "export")),
                cdb_local_input_var=FakeValue(""),
            )

            app = object.__new__(KyoukaAssetExplorerApp)
            app.root = object()
            app.settings = RuntimeSettings(output_dir=str(root_dir))
            app._download_right_panel = panel
            app.stage_var = FakeValue("")

            def run_bg(task_fn, *, on_done=None, on_error=None, show_log=False):
                cb = SimpleNamespace(on_stage=Mock(), on_log=Mock())
                result = task_fn(cb, threading.Event())
                if on_done:
                    on_done(result)

            app._run_in_background = run_bg
            complete_report = {"outcome": "complete"}
            with (
                patch("src.gui.inspect_cdb_v3", return_value=complete_report) as mock_inspect,
                patch("src.gui.messagebox.showinfo") as info,
                patch("src.gui.messagebox.showerror") as err,
            ):
                KyoukaAssetExplorerApp._start_cdb_local_action(app)

            mock_inspect.assert_called_once()
            self.assertFalse(mock_inspect.call_args.kwargs["overwrite"])
            info.assert_called_once()
            err.assert_not_called()

            # Checking cdb_overwrite_var forwards overwrite=True
            panel.cdb_overwrite_var.set(True)
            with (
                patch("src.gui.inspect_cdb_v3", return_value=complete_report) as mock_inspect,
                patch("src.gui.messagebox.showinfo") as info,
                patch("src.gui.messagebox.showerror") as err,
            ):
                KyoukaAssetExplorerApp._start_cdb_local_action(app)

            mock_inspect.assert_called_once()
            self.assertTrue(mock_inspect.call_args.kwargs["overwrite"])
            info.assert_called_once()
            err.assert_not_called()

    def test_cdb_manifest_filter_matches_only_masterdata_assetmanifest(self) -> None:
        pattern = re.compile(CDB_MANIFEST_FILTER, re.IGNORECASE)
        self.assertIsNotNone(pattern.search("masterdata_assetmanifest"))
        self.assertIsNone(pattern.search("storydata2_assetmanifest"))
        self.assertIsNone(pattern.search("icon2_assetmanifest"))

    def test_capability_transitions_switch_panels_and_widget_visibility(self) -> None:
        panel = self._make_fake_panel()

        # 1. DELTA
        panel.apply_capability(resolve_preset_capability(DELTA_PRESET))
        self.assertTrue(panel.delta_panel.mapped)
        self.assertFalse(panel.cdb_panel.mapped)
        self.assertFalse(panel.standard_panel.mapped)

        # 2. CDB
        panel.apply_capability(resolve_preset_capability({"target_family": "cdb"}))
        self.assertFalse(panel.delta_panel.mapped)
        self.assertTrue(panel.cdb_panel.mapped)
        self.assertFalse(panel.standard_panel.mapped)

        # 3. ASSET_BUNDLE
        panel.apply_capability(resolve_preset_capability({"cdn": "a/"}))
        self.assertTrue(panel.standard_panel.mapped)
        self.assertTrue(panel.bundle_filter_entry.mapped)
        self.assertTrue(panel.content_box.mapped)
        self.assertTrue(panel.quick_conv_checks_by_field["convert_images"].mapped)
        self.assertFalse(panel.quick_conv_checks_by_field["convert_audio"].mapped)
        self.assertFalse(panel.quick_conv_checks_by_field["convert_video"].mapped)

        # 4. SOUND
        panel.apply_capability(resolve_preset_capability({"cdn": "v/"}))
        self.assertTrue(panel.standard_panel.mapped)
        self.assertFalse(panel.bundle_filter_entry.mapped)
        self.assertFalse(panel.content_box.mapped)
        self.assertTrue(panel.file_filter_entry.mapped)
        self.assertTrue(panel.quick_conv_checks_by_field["convert_audio"].mapped)
        self.assertFalse(panel.quick_conv_checks_by_field["convert_images"].mapped)
        self.assertFalse(panel.quick_conv_checks_by_field["convert_video"].mapped)

        # 5. MOVIE
        panel.apply_capability(resolve_preset_capability({"cdn": "m/"}))
        self.assertFalse(panel.bundle_filter_entry.mapped)
        self.assertFalse(panel.content_box.mapped)
        self.assertTrue(panel.quick_conv_checks_by_field["convert_video"].mapped)
        self.assertFalse(panel.quick_conv_checks_by_field["convert_audio"].mapped)

        # 6. CUSTOM
        panel.apply_capability(resolve_preset_capability({"cdn": "*"}))
        self.assertTrue(panel.bundle_filter_entry.mapped)
        self.assertTrue(panel.content_box.mapped)
        for field in ALL_CONVERSION_FIELDS:
            self.assertTrue(panel.quick_conv_checks_by_field[field].mapped)

    def test_non_leakage_of_hidden_unity_filters_and_cdb_exact_target_rejection(self) -> None:
        app = object.__new__(KyoukaAssetExplorerApp)
        app.settings = RuntimeSettings(
            enable_convert=True,
            convert_images=True,
            convert_text=True,
            convert_storydata=True,
            convert_spine=True,
            convert_audio=True,
            convert_video=True,
            asset_content_profile="text_story",
            skip_unindexed_content_bundles=True,
        )
        app.manifest_filter_var = FakeValue("story")
        app.bundle_filter_var = FakeValue("storydata")
        app.file_filter_var = FakeValue("secret_obj")
        app.except_filter_var = FakeValue("dummy")
        app.literal_search_var = FakeValue(True)
        app.cdn_path_display_var = FakeValue("a/ — Unity AssetBundles")
        app._exact_target_requires_all_content = False
        app.preset_tree = FakeTreeview()
        app._preset_entries = [
            dict(DELTA_PRESET),
            dict(PRESETS[0]),  # CDB
            dict(PRESETS[6]),  # Sound (v/)
            dict(PRESETS[9]),  # Movie (m/)
            dict(PRESETS[1]),  # AssetBundle (a/)
        ]

        # DELTA must never leak Unity filters or conversions
        app.preset_tree.selection_set("0")
        self.assertEqual(KyoukaAssetExplorerApp._effective_filters(app), ("", "", "", False, "*"))
        self.assertEqual(KyoukaAssetExplorerApp._effective_except_filter(app), "")
        delta_settings = KyoukaAssetExplorerApp._settings_for_current_target(app)
        self.assertFalse(delta_settings.enable_convert)
        self.assertEqual(delta_settings.asset_content_profile, "all")
        self.assertFalse(delta_settings.skip_unindexed_content_bundles)

        # CDB must lock filters to canonical Stage A CDB target and disable all conversions
        app.preset_tree.selection_set("1")
        self.assertEqual(
            KyoukaAssetExplorerApp._effective_filters(app),
            (CDB_MANIFEST_FILTER, CDB_ASSETBUNDLE_FILTER, "", False, CDB_CDN_PATH_FILTER),
        )
        self.assertEqual(KyoukaAssetExplorerApp._effective_except_filter(app), "")
        cdb_settings = KyoukaAssetExplorerApp._settings_for_current_target(app)
        self.assertFalse(cdb_settings.enable_convert)
        self.assertFalse(cdb_settings.convert_images)
        self.assertFalse(cdb_settings.convert_storydata)
        self.assertFalse(cdb_settings.convert_audio)
        self.assertEqual(cdb_settings.asset_content_profile, "all")

        # SOUND must clear hidden assetbundle_filter & non-audio conversions
        app.preset_tree.selection_set("2")
        mf, bf, ff, _lit, _cdn = KyoukaAssetExplorerApp._effective_filters(app)
        self.assertEqual(bf, "")
        self.assertEqual(ff, "secret_obj")
        sound_settings = KyoukaAssetExplorerApp._settings_for_current_target(app)
        self.assertTrue(sound_settings.convert_audio)
        self.assertFalse(sound_settings.convert_images)
        self.assertFalse(sound_settings.convert_video)
        self.assertEqual(sound_settings.asset_content_profile, "all")

        # MOVIE must clear hidden assetbundle_filter & non-video conversions
        app.preset_tree.selection_set("3")
        _mf, bf, _ff, _lit, _cdn = KyoukaAssetExplorerApp._effective_filters(app)
        self.assertEqual(bf, "")
        movie_settings = KyoukaAssetExplorerApp._settings_for_current_target(app)
        self.assertTrue(movie_settings.convert_video)
        self.assertFalse(movie_settings.convert_audio)
        self.assertFalse(movie_settings.convert_images)

        # ASSET_BUNDLE must clear audio/video conversions
        app.preset_tree.selection_set("4")
        ab_settings = KyoukaAssetExplorerApp._settings_for_current_target(app)
        self.assertTrue(ab_settings.convert_images)
        self.assertFalse(ab_settings.convert_audio)
        self.assertFalse(ab_settings.convert_video)

        # .cdb and .sig must remain rejected by Unity exact-target whitelist
        for target_name in ("masterdata_master_0003.cdb", "masterdata_master_0004.cdb.sig"):
            with self.assertRaisesRegex(ValueError, "Unsupported manifest target type"):
                build_exact_target_filters(
                    "assetmanifest", target_name, raw_cdn_path=f"a/{target_name}"
                )
            with patch("src.gui.messagebox.showwarning") as warn:
                app._busy = False
                self.assertFalse(
                    KyoukaAssetExplorerApp._apply_exact_download_target(
                        app, "assetmanifest", target_name, raw_cdn_path=f"a/{target_name}"
                    )
                )
                warn.assert_called_once()

    def test_ui_modules_do_not_import_gui_and_no_tuple_pady_on_tk_label(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        ui_dir = repo_root / "src" / "ui"
        for py_file in ui_dir.glob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn("gui", alias.name.split("."))
                elif isinstance(node, ast.ImportFrom):
                    module_name = node.module or ""
                    self.assertNotIn("gui", module_name.split("."))
                    if node.level > 0:
                        for alias in node.names:
                            self.assertNotEqual(alias.name, "gui")

        for py_file in [repo_root / "src" / "gui.py", *ui_dir.glob("*.py")]:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr == "Label" and getattr(node.func.value, "id", "") == "tk":
                        for kw in node.keywords:
                            if kw.arg == "pady":
                                self.assertNotIsInstance(
                                    kw.value,
                                    (ast.Tuple, ast.List),
                                    f"Tuple pady on tk.Label in {py_file}:{node.lineno}",
                                )

    def test_cdb_local_action_validates_rsa_and_runs_in_background(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root_dir = Path(temp)
            cdb_file = root_dir / "a" / "masterdata_master_0003.cdb"
            cdb_file.parent.mkdir(parents=True, exist_ok=True)
            cdb_file.write_bytes(b"placeholder")

            panel = SimpleNamespace(
                cdb_decode_sqlite_var=FakeValue(True),
                cdb_export_nonstory_var=FakeValue(True),
                cdb_category_vars={
                    "homescreen": FakeValue(True),
                    "guildhouse": FakeValue(False),
                    "skill": FakeValue(True),
                    "monster": FakeValue(False),
                },
                cdb_export_format_var=FakeValue("csv"),
                cdb_skip_signature_var=FakeValue(False),
                cdb_cert_path_var=FakeValue(""),
                cdb_tally_path_var=FakeValue(""),
                cdb_output_sqlite_var=FakeValue(str(root_dir / "out.sqlite")),
                cdb_export_dir_var=FakeValue(str(root_dir / "export")),
                cdb_local_input_var=FakeValue(""),
            )

            app = object.__new__(KyoukaAssetExplorerApp)
            app.root = object()
            app.settings = RuntimeSettings(output_dir=str(root_dir))
            app._download_right_panel = panel
            app.stage_var = FakeValue("")
            app._run_in_background = Mock()

            # Missing RSA cert/tally and skip_signature=False -> blocked with warning
            with patch("src.gui.messagebox.showwarning") as warn:
                KyoukaAssetExplorerApp._start_cdb_local_action(app)
                warn.assert_called_once()
                app._run_in_background.assert_not_called()

            # Valid skip_signature=True -> dispatched to background worker calling export_cdb_nonstory_texts
            panel.cdb_skip_signature_var.set(True)
            captured = {}

            def run_bg(task_fn, *, on_done=None, on_error=None, show_log=False):
                captured["show_log"] = show_log
                cb = SimpleNamespace(on_stage=Mock(), on_log=Mock())
                result = task_fn(cb, threading.Event())
                if on_done:
                    on_done(result)

            app._run_in_background = run_bg
            fake_report = {"outcome": "partial", "exported_row_counts": {"total_exported_entries": 2}}
            with (
                patch("src.gui.export_cdb_nonstory_texts", return_value=fake_report) as mock_export,
                patch("src.gui.format_cdb_export_summary", return_value="CDB_OK"),
                patch("src.gui.messagebox.showinfo") as info,
            ):
                KyoukaAssetExplorerApp._start_cdb_local_action(app)

            self.assertTrue(captured["show_log"])
            mock_export.assert_called_once()
            self.assertEqual(mock_export.call_args.args[0], cdb_file)
            self.assertEqual(mock_export.call_args.kwargs["categories"], ["homescreen", "skill"])
            self.assertTrue(mock_export.call_args.kwargs["skip_signature"])
            info.assert_called_once()

    def test_metadata_footer_menubutton_state_sync_and_callbacks(self) -> None:
        menu = Mock()
        footer = MetadataFooterWidgets(
            container=Mock(),
            btn_export_menu=Mock(),
            export_menu=menu,
            btn_find_related_cdn=Mock(),
            btn_cross_reference_unity=Mock(),
            menu_item_labels=METADATA_EXPORT_LABELS,
        )
        self.assertEqual(len(footer.menu_item_labels), 5)

        footer.set_db_export_enabled(False)
        self.assertEqual(menu.entryconfigure.call_count, 4)
        for idx in (0, 1, 2, 3):
            menu.entryconfigure.assert_any_call(idx, state="disabled")

        menu.entryconfigure.reset_mock()
        footer.set_db_export_enabled(True)
        for idx in (0, 1, 2, 3):
            menu.entryconfigure.assert_any_call(idx, state="normal")

        for method_name in (
            "_export_metadata_results",
            "_export_translation_entries",
            "_export_all_japanese_text",
            "_export_metadata_category_corpus",
            "_export_indexed_unity_text",
        ):
            self.assertTrue(callable(getattr(KyoukaAssetExplorerApp, method_name)))

    def test_metadata_alias_banner_updates_outside_tree_without_shifting_iids(self) -> None:
        app = object.__new__(KyoukaAssetExplorerApp)
        app._require_master_db = Mock(return_value=True)
        app.metadata_query_var = FakeValue("summer kyouka")
        app.metadata_category_var = FakeValue("All metadata categories")
        app.metadata_count_var = FakeValue("")
        app.metadata_alias_banner_var = FakeValue("")
        app.metadata_alias_banner_label = FakeGridWidget("alias_banner", mapped=False)
        app.metadata_tree = FakeTreeview()
        app.metadata_tree.rows = [("stale", ("old",))]
        app.metadata_tree.selection_set("stale")
        app._show_selected_metadata_record = Mock()
        app._set_metadata_detail = Mock()

        class ResultList(list):
            alias_resolution = None

        fake_results = ResultList(
            [
                MetadataSearchResult(
                    table_name="unit_data",
                    key="122701",
                    title="キョウカ（サマー）",
                    preview="Summer Kyouka",
                    values={"unit_id": 122701},
                ),
                MetadataSearchResult(
                    table_name="unit_comments",
                    key="1227001",
                    title="Comment",
                    preview="Hello",
                    values={"id": 1227001},
                ),
            ]
        )
        fake_results.alias_resolution = AliasResolution(
            original_query="summer kyouka",
            normalized_query="summer kyouka",
            expanded_terms=("キョウカ（サマー）",),
            summary_note="Resolved alias 'summer kyouka' -> キョウカ（サマー） [122701]",
        )
        catalog = Mock()
        catalog.search.return_value = fake_results
        app._get_dataminer = Mock(return_value=SimpleNamespace(get_metadata_catalog=lambda: catalog))

        def run_bg(task_fn, *, on_done=None, **_kwargs):
            res = task_fn(SimpleNamespace(on_stage=Mock()), threading.Event())
            if on_done:
                on_done(res)

        app._run_in_background = run_bg
        KyoukaAssetExplorerApp._start_metadata_search(app)

        # Selection cleared on rebuild, tree holds strictly result rows with exact iids 0, 1
        self.assertIn(("stale",), app.metadata_tree.cleared_selections)
        self.assertEqual(app.metadata_tree.get_children(), ("0", "1"))
        self.assertIn("Resolved alias", app.metadata_alias_banner_var.get())
        self.assertTrue(app.metadata_alias_banner_label.mapped)
        self.assertNotIn("Resolved alias", app.metadata_count_var.get())

        # Subsequent search without alias expansion hides and clears banner cleanly
        plain_results = ResultList([fake_results[0]])
        plain_results.alias_resolution = AliasResolution(
            original_query="122701",
            normalized_query="122701",
        )
        catalog.search.return_value = plain_results
        app.metadata_query_var.set("122701")
        KyoukaAssetExplorerApp._start_metadata_search(app)

        self.assertEqual(app.metadata_alias_banner_var.get(), "")
        self.assertFalse(app.metadata_alias_banner_label.mapped)
        self.assertEqual(app.metadata_tree.get_children(), ("0",))

    def test_options_menu_edit_open_and_reload_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            alias_path = Path(temp) / "user_aliases.json"
            app = object.__new__(KyoukaAssetExplorerApp)
            app.root = object()
            app.stage_var = FakeValue("")
            app.metadata_alias_banner_var = FakeValue("")
            app.metadata_alias_banner_label = FakeGridWidget("alias_banner", mapped=False)
            app._append_log = Mock()

            # 1. Missing user_aliases.json -> writes valid schema_version=1 template & opens file
            with (
                patch("src.alias_catalog.runtime_state_path", return_value=alias_path),
                patch("src.gui.runtime_state_path", return_value=alias_path),
                patch("src.gui._open_file_in_os") as open_file,
                patch("src.gui.messagebox.showwarning") as warn,
            ):
                KyoukaAssetExplorerApp._edit_user_aliases(app)
                open_file.assert_called_once_with(alias_path)
                warn.assert_not_called()
            payload = json.loads(alias_path.read_text(encoding="utf-8"))
            self.assertEqual(
                payload,
                {"schema_version": 1, "characters": {}, "variants": {}, "features": {}},
            )

            # 2. Corrupt user_aliases.json -> never overwritten, warns user, still opens file
            corrupt_bytes = b"{broken json"
            alias_path.write_bytes(corrupt_bytes)
            with (
                patch("src.alias_catalog.runtime_state_path", return_value=alias_path),
                patch("src.gui.runtime_state_path", return_value=alias_path),
                patch("src.gui._open_file_in_os") as open_file,
                patch("src.gui.messagebox.showwarning") as warn,
            ):
                KyoukaAssetExplorerApp._edit_user_aliases(app)
                open_file.assert_called_once_with(alias_path)
                warn.assert_called_once()
            self.assertEqual(alias_path.read_bytes(), corrupt_bytes)

            # 3. Open Alias Folder opens containing folder
            with (
                patch("src.gui.runtime_state_path", return_value=alias_path),
                patch("src.gui._open_folder_in_os") as open_folder,
            ):
                KyoukaAssetExplorerApp._open_alias_folder(app)
                open_folder.assert_called_once_with(alias_path.parent)

            # 4. Reload Aliases clears MetadataCatalog cache and surfaces warnings on corrupt JSON
            with (
                patch("src.alias_catalog.runtime_state_path", return_value=alias_path),
                patch.object(MetadataCatalog, "clear_japanese_text_cache") as clear_cache,
                patch("src.gui.messagebox.showwarning") as warn,
            ):
                KyoukaAssetExplorerApp._reload_aliases(app)
                clear_cache.assert_called_once()
                warn.assert_called_once()
                self.assertIn("Alias reload warning", app.metadata_alias_banner_var.get())

            # 5. Reload Aliases clears banner when JSON is valid
            alias_path.write_text(
                json.dumps({"schema_version": 1, "characters": {"キョウカ": ["kyouka_custom"]}, "variants": {}, "features": {}}),
                encoding="utf-8",
            )
            with (
                patch("src.alias_catalog.runtime_state_path", return_value=alias_path),
                patch.object(MetadataCatalog, "clear_japanese_text_cache") as clear_cache,
                patch("src.gui.messagebox.showwarning") as warn,
            ):
                KyoukaAssetExplorerApp._reload_aliases(app)
                clear_cache.assert_called_once()
                warn.assert_not_called()
                self.assertEqual(app.metadata_alias_banner_var.get(), "")
                self.assertIn("cleanly", app.stage_var.get())

    def test_real_tk_panels_switch_and_footer_constructs_cleanly_when_display_available(self) -> None:
        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"Real Tk display unavailable in this environment: {exc}")

        try:
            container = tk.Frame(root)
            container.pack(fill="both", expand=True)
            right = ttk.Frame(container)
            right.pack(fill="both", expand=True)

            panel = build_download_right_panel(
                right,
                colors={"surface": "#FFFFFF", "success": "#438866", "danger": "#B84F67"},
                cdn_path_choices=(("a/ — Unity AssetBundles", "a/"), ("* — All CDN Paths", "*")),
                bundle_content_options={"All supported": "all"},
                initial_filter_scope="ASSET MODE",
                initial_mode="skip",
                on_manual_filter_edit=lambda: None,
                on_validate_filters=lambda: None,
                on_content_profile_changed=lambda: None,
                on_quick_mode_changed=lambda: None,
                on_quick_conv_toggled=lambda: None,
                on_push_quick_settings=lambda: None,
                on_run_delta=lambda: None,
                on_run_cdb_local=lambda: None,
                bind_tooltip=lambda _w, _fn: None,
            )
            for sample in (
                DELTA_PRESET,
                {"target_family": "cdb"},
                {"cdn": "a/"},
                {"cdn": "v/"},
                {"cdn": "m/"},
                {"cdn": "*"},
            ):
                panel.apply_capability(resolve_preset_capability(sample))
                root.update_idletasks()

            footer = build_metadata_footer(
                container,
                on_export_results=lambda: None,
                on_export_translation=lambda: None,
                on_export_all_japanese=lambda: None,
                on_export_category_corpus=lambda: None,
                on_export_unity_text=lambda: None,
                on_find_related_cdn=lambda: None,
                on_cross_reference_unity=lambda: None,
                on_menu_hint=lambda _text: None,
                bind_tooltip=lambda _w, _fn: None,
            )
            footer.container.pack(fill="x")
            footer.set_db_export_enabled(False)
            footer.set_db_export_enabled(True)
            root.update_idletasks()
            self.assertEqual(footer.export_menu.index("end"), 4)

            # Also verify full menubar, Download tab, and Metadata tab construction in real Tk
            app = object.__new__(KyoukaAssetExplorerApp)
            app.root = root
            app.settings = RuntimeSettings()
            app._user_presets = []
            app._preset_entries = [
                dict(DELTA_PRESET),
                *[{**p, "preset_type": "builtin"} for p in PRESETS],
            ]
            app._preset_status_by_index = {}
            app._busy = False
            app._last_preview = None
            app._last_preview_key = None
            app._exact_target_requires_all_content = False
            app._metadata_download_queue = []
            app.version_var = tk.StringVar(value="10071800")
            app.stage_var = tk.StringVar(value="Ready.")
            app.notebook = ttk.Notebook(container)
            app.notebook.pack(fill="both", expand=True)

            KyoukaAssetExplorerApp._build_menubar(app)
            KyoukaAssetExplorerApp._build_tab_download(app)
            KyoukaAssetExplorerApp._build_tab_metadata(app)
            root.update_idletasks()

            # Cycle preset selections in live preset_tree (Delta -> CDB -> Sound -> Movie -> Custom)
            for idx in ("0", "1", "7", "10", "13"):
                app.preset_tree.selection_set(idx)
                KyoukaAssetExplorerApp._on_preset_selected(app)
                root.update_idletasks()

            self.assertEqual(app.options_menu.entrycget(0, "label"), "Edit User Aliases (user_aliases.json)...")
            self.assertEqual(app.options_menu.entrycget(1, "label"), "Open Alias Folder...")
            self.assertEqual(app.options_menu.entrycget(3, "label"), "Reload Aliases")
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
