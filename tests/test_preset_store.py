from __future__ import annotations

import json
import multiprocessing
import tempfile
import unittest
from pathlib import Path

from src.preset_capabilities import CDB_MANIFEST_FILTER
from src.preset_store import (
    PresetStoreError,
    _preset_transaction_lock,
    delete_user_preset,
    load_user_presets,
    save_user_preset,
)


def _signal_when_preset_lock_acquired(path, started, acquired) -> None:
    started.set()
    with _preset_transaction_lock(Path(path)):
        acquired.set()


def _hold_preset_lock_until_stopped(path, acquired, release_event) -> None:
    with _preset_transaction_lock(Path(path), timeout=5.0):
        acquired.set()
        release_event.wait(timeout=5.0)


class UserPresetStoreTests(unittest.TestCase):
    def test_save_and_reload_preserves_filters_and_download_choices(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "presets.json"
            saved = save_user_preset(
                "My Story Translation",
                {
                    "cdn_path_filter": "a/",
                    "manifest_filter": "story|hatsune",
                    "assetbundle_filter": "storydata",
                    "file_filter": "",
                    "except_filter": "test,old",
                    "literal": False,
                    "asset_content_profile": "text_story",
                    "skip_unindexed_content_bundles": False,
                    "download_mode": "skip",
                    "enable_convert": True,
                    "convert_images": False,
                    "convert_text": True,
                    "convert_storydata": True,
                    "convert_spine": False,
                    "convert_audio": False,
                    "convert_video": False,
                },
                path,
            )

            loaded = load_user_presets(path)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["id"], saved["id"])
            self.assertEqual(loaded[0]["cdn_path_filter"], "a/")
            self.assertEqual(loaded[0]["manifest_filter"], "story|hatsune")
            self.assertEqual(loaded[0]["except_filter"], "test,old")
            self.assertTrue(loaded[0]["enable_convert"])
            self.assertFalse(loaded[0]["convert_images"])
            self.assertTrue(loaded[0]["convert_storydata"])

    def test_saved_audio_preset_preserves_combined_sound_roots(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "presets.json"
            saved = save_user_preset(
                "Complete audio",
                {"cdn_path_filter": "v/|b/|s/"},
                path,
            )
            loaded = load_user_presets(path)
            self.assertEqual(saved["cdn_path_filter"], "v/|b/|s/")
            self.assertEqual(loaded[0]["cdn_path_filter"], "v/|b/|s/")

    def test_legacy_preset_without_cdn_path_defaults_to_all_roots(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "presets.json"
            path.write_text(
                json.dumps([{"id": "legacy", "name": "Legacy recipe", "manifest_filter": "story"}]),
                encoding="utf-8",
            )
            loaded = load_user_presets(path)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["cdn_path_filter"], "*")

    def test_invalid_cdn_path_is_rejected_instead_of_widened_to_all(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "presets.json"
            with self.assertRaisesRegex(ValueError, "invalid filters"):
                save_user_preset("Invalid CDN root", {"cdn_path_filter": "unknown/"}, path)
            self.assertEqual(load_user_presets(path), [])

    def test_saved_delta_recipe_preserves_scope_and_media_choice(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "presets.json"
            saved = save_user_preset(
                "Events only delta",
                {
                    "preset_kind": "delta",
                    "delta_scope": "event",
                    "delta_include_media": True,
                },
                path,
            )
            loaded = load_user_presets(path)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(saved["preset_kind"], "delta")
            self.assertEqual(loaded[0]["preset_kind"], "delta")
            self.assertEqual(loaded[0]["delta_scope"], "event")
            self.assertTrue(loaded[0]["delta_include_media"])

    def test_duplicate_names_are_rejected_case_insensitively(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "presets.json"
            save_user_preset("Story", {"manifest_filter": "story"}, path)
            with self.assertRaisesRegex(ValueError, "already exists"):
                save_user_preset("story", {"manifest_filter": "other"}, path)

    def test_invalid_regex_and_overlong_filters_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "presets.json"
            with self.assertRaises(ValueError):
                save_user_preset("Broken", {"manifest_filter": "["}, path)
            with self.assertRaises(ValueError):
                save_user_preset("Too Long", {"manifest_filter": "x" * 513}, path)
            self.assertEqual(load_user_presets(path), [])

    def test_delete_removes_only_selected_saved_recipe(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "presets.json"
            first = save_user_preset("One", {"manifest_filter": "story"}, path)
            second = save_user_preset("Two", {"manifest_filter": "bg"}, path)
            self.assertTrue(delete_user_preset(first["id"], path))
            self.assertFalse(delete_user_preset("missing-id", path))
            remaining = load_user_presets(path)
            self.assertEqual([item["name"] for item in remaining], ["Two"])
            self.assertEqual(remaining[0]["id"], second["id"])


    def test_preset_transactions_are_serialized_across_processes(self) -> None:
        context = multiprocessing.get_context("spawn")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "presets.json"
            started = context.Event()
            acquired = context.Event()
            with _preset_transaction_lock(path):
                process = context.Process(
                    target=_signal_when_preset_lock_acquired,
                    args=(str(path), started, acquired),
                )
                process.start()
                self.assertTrue(
                    started.wait(timeout=5),
                    "The competing process did not start its lock attempt.",
                )
                self.assertFalse(
                    acquired.wait(timeout=0.3),
                    "A second process entered the preset transaction while it was locked.",
                )

            self.assertTrue(
                acquired.wait(timeout=5),
                "The waiting process did not acquire the preset transaction lock.",
            )
            process.join(timeout=5)
            self.assertFalse(process.is_alive(), "The lock worker failed to exit.")
            self.assertEqual(process.exitcode, 0)

    def test_golden_1_0_98_user_presets_fixture_loads_with_safe_defaults(self) -> None:
        fixture_1098 = [
            {
                "id": "b1f62e34a8d94b7183c542e89d103c77",
                "name": "Story Event Text (1.0.98)",
                "desc": "Legacy 1.0.98 saved download recipe.",
                "cdn": "SAVED",
                "preset_type": "custom",
                "preset_kind": "download",
                "delta_scope": "all",
                "delta_include_media": False,
                "cdn_path_filter": "a/",
                "manifest_filter": "story|hatsune",
                "assetbundle_filter": "storydata",
                "file_filter": "",
                "except_filter": "dummy",
                "literal": False,
                "asset_content_profile": "text_story",
                "skip_unindexed_content_bundles": False,
                "download_mode": "skip",
                "enable_convert": True,
                "convert_images": False,
                "convert_text": True,
                "convert_storydata": True,
                "convert_spine": False,
                "convert_audio": False,
                "convert_video": False,
                "created_at": "2026-12-04T12:00:00+00:00",
            },
            {
                "id": "c2a19044d7e3461a9b80d29110ef5512",
                "name": "Legacy Pre-CDN-Root",
                "manifest_filter": "bg",
            },
        ]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "user_presets.json"
            path.write_text(json.dumps(fixture_1098, indent=2), encoding="utf-8")

            loaded = load_user_presets(path)
            self.assertEqual(len(loaded), 2)
            self.assertEqual(loaded[0]["name"], "Story Event Text (1.0.98)")
            self.assertEqual(loaded[0]["preset_kind"], "download")
            self.assertEqual(loaded[0]["cdn_path_filter"], "a/")
            self.assertFalse(loaded[0]["cdb_decode_sqlite"])
            self.assertFalse(loaded[0]["cdb_export_nonstory"])
            self.assertFalse(loaded[0]["cdb_overwrite"])
            self.assertEqual(
                loaded[0]["cdb_export_categories"],
                ["homescreen", "guildhouse", "skill", "monster"],
            )
            self.assertEqual(loaded[0]["cdb_export_format"], "csv")
            self.assertEqual(loaded[1]["cdn_path_filter"], "*")

    def test_saved_cdb_recipe_round_trip_preserves_all_cdb_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "user_presets.json"
            saved = save_user_preset(
                "0003 CDB Non-Story Export",
                {
                    "preset_kind": "cdb",
                    "cdn_path_filter": "a/",
                    "manifest_filter": CDB_MANIFEST_FILTER,
                    "assetbundle_filter": r"^masterdata_master_.*\.cdb(?:\.sig)?$",
                    "cdb_decode_sqlite": True,
                    "cdb_export_nonstory": True,
                    "cdb_export_categories": ["homescreen", "skill"],
                    "cdb_export_format": "tsv",
                    "cdb_skip_signature": True,
                    "cdb_overwrite": True,
                    "cdb_cert_path": "",
                    "cdb_tally_path": "",
                    "cdb_output_sqlite_path": "out/master_0003.sqlite",
                    "cdb_export_dir": "out/cdb_tsv",
                },
                path,
            )
            loaded = load_user_presets(path)
            self.assertEqual(len(loaded), 1)
            item = loaded[0]
            self.assertEqual(item["id"], saved["id"])
            self.assertEqual(item["preset_kind"], "cdb")
            self.assertEqual(item["target_family"], "cdb")
            self.assertTrue(item["cdb_decode_sqlite"])
            self.assertTrue(item["cdb_export_nonstory"])
            self.assertEqual(item["cdb_export_categories"], ["homescreen", "skill"])
            self.assertEqual(item["cdb_export_format"], "tsv")
            self.assertTrue(item["cdb_skip_signature"])
            self.assertTrue(item["cdb_overwrite"])
            self.assertEqual(item["cdb_output_sqlite_path"], "out/master_0003.sqlite")
            self.assertEqual(item["cdb_export_dir"], "out/cdb_tsv")

    def test_corrupt_user_presets_degrades_readonly_and_backs_up_without_overwriting(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "user_presets.json"
            corrupt_bytes = b"{not valid json!!!"
            path.write_bytes(corrupt_bytes)

            self.assertEqual(load_user_presets(path), [])
            self.assertEqual(path.read_bytes(), corrupt_bytes)

            with self.assertRaises(PresetStoreError):
                save_user_preset("New Recipe", {"manifest_filter": "story"}, path)
            self.assertEqual(path.read_bytes(), corrupt_bytes)
            backups = list(Path(temp).glob("user_presets.json.corrupt.*.bak"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), corrupt_bytes)

            with self.assertRaises(PresetStoreError):
                delete_user_preset("any-id", path)
            self.assertEqual(path.read_bytes(), corrupt_bytes)
            backups_after = list(Path(temp).glob("user_presets.json.corrupt.*.bak"))
            self.assertEqual(len(backups_after), 2)

    def test_preset_transaction_lock_raises_timeout_on_contention(self) -> None:
        context = multiprocessing.get_context("spawn")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "presets.json"
            acquired = context.Event()
            release_event = context.Event()
            holder = context.Process(
                target=_hold_preset_lock_until_stopped,
                args=(str(path), acquired, release_event),
            )
            holder.start()
            try:
                self.assertTrue(
                    acquired.wait(timeout=5),
                    "Lock holder process did not acquire lock in time.",
                )
                with self.assertRaises(TimeoutError):
                    with _preset_transaction_lock(path, timeout=0.15):
                        pass
            finally:
                release_event.set()
                holder.join(timeout=5)
                self.assertFalse(holder.is_alive())
                self.assertEqual(holder.exitcode, 0)


if __name__ == "__main__":
    unittest.main()
