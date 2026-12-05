"""Capability-driven right-hand panel stack for the Download workspace."""
from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass
from tkinter import filedialog, ttk
from typing import Any, Callable, Mapping, Sequence

from ..preset_capabilities import (
    ALL_CONVERSION_FIELDS,
    CDB_ASSETBUNDLE_FILTER,
    CDB_CDN_PATH_FILTER,
    CDB_MANIFEST_FILTER,
    CapabilityProfile,
)

CDB_EXPORT_CATEGORY_LABELS: tuple[tuple[str, str], ...] = (
    ("homescreen", "Homescreen"),
    ("guildhouse", "Guildhouse"),
    ("skill", "Skill"),
    ("monster", "Monster"),
)

_EXISTING_FILE_MODE_CHOICES: tuple[str, ...] = (
    "skip — Skip when file size matches (recommended)",
    "skip_any — Skip all files that already exist",
    "redownload — Force download again and overwrite",
)


@dataclass
class DownloadRightPanelWidgets:
    """References to the stacked Delta, CDB, and Standard right-hand panels."""

    host: ttk.Frame
    delta_panel: ttk.Frame
    cdb_panel: ttk.Frame
    standard_panel: ttk.Frame

    # Delta panel controls
    delta_baseline_status_var: tk.StringVar
    delta_scope_var: tk.StringVar
    delta_scope_combo: ttk.Combobox
    delta_include_media_var: tk.BooleanVar
    delta_include_media_check: ttk.Checkbutton
    btn_run_delta: ttk.Button

    # CDB panel controls
    cdb_mode_combo: ttk.Combobox
    cdb_decode_sqlite_var: tk.BooleanVar
    cdb_decode_sqlite_check: ttk.Checkbutton
    cdb_output_sqlite_var: tk.StringVar
    cdb_output_sqlite_entry: ttk.Entry
    cdb_output_sqlite_browse_btn: ttk.Button
    cdb_export_nonstory_var: tk.BooleanVar
    cdb_export_nonstory_check: ttk.Checkbutton
    cdb_category_vars: dict[str, tk.BooleanVar]
    cdb_category_checks: dict[str, ttk.Checkbutton]
    cdb_export_format_var: tk.StringVar
    cdb_export_format_combo: ttk.Combobox
    cdb_export_dir_var: tk.StringVar
    cdb_export_dir_entry: ttk.Entry
    cdb_export_dir_browse_btn: ttk.Button
    cdb_skip_signature_var: tk.BooleanVar
    cdb_skip_signature_check: ttk.Checkbutton
    cdb_overwrite_var: tk.BooleanVar
    cdb_overwrite_check: ttk.Checkbutton
    cdb_cert_path_var: tk.StringVar
    cdb_cert_entry: ttk.Entry
    cdb_cert_browse_btn: ttk.Button
    cdb_tally_path_var: tk.StringVar
    cdb_tally_entry: ttk.Entry
    cdb_tally_browse_btn: ttk.Button
    cdb_local_input_var: tk.StringVar
    cdb_local_input_entry: ttk.Entry
    cdb_local_input_browse_btn: ttk.Button
    btn_cdb_local_run: ttk.Button

    # Standard panel controls
    filter_box: ttk.LabelFrame
    except_box: ttk.LabelFrame
    content_box: ttk.LabelFrame
    run_box: ttk.LabelFrame
    regex_check: ttk.Checkbutton
    filter_status_label: tk.Label
    cdn_path_display_var: tk.StringVar
    cdn_path_combo: ttk.Combobox
    manifest_filter_var: tk.StringVar
    bundle_filter_var: tk.StringVar
    file_filter_var: tk.StringVar
    except_filter_var: tk.StringVar
    literal_search_var: tk.BooleanVar
    filter_scope_var: tk.StringVar
    manifest_filter_label: ttk.Label
    manifest_filter_entry: ttk.Entry
    bundle_filter_label: ttk.Label
    bundle_filter_entry: ttk.Entry
    file_filter_label: ttk.Label
    file_filter_entry: ttk.Entry
    except_filter_entry: ttk.Entry
    asset_content_profile_var: tk.StringVar
    asset_content_profile_options: dict[str, str]
    asset_content_profile_combo: ttk.Combobox
    skip_unindexed_content_var: tk.BooleanVar
    skip_unindexed_content_check: ttk.Checkbutton
    quick_mode_var: tk.StringVar
    quick_mode_combo: ttk.Combobox
    quick_enable_conv_var: tk.BooleanVar
    quick_enable_conv_check: ttk.Checkbutton
    sub_conv: ttk.Frame
    quick_conv_img: tk.BooleanVar
    quick_conv_story: tk.BooleanVar
    quick_conv_text: tk.BooleanVar
    quick_conv_spine: tk.BooleanVar
    quick_conv_audio: tk.BooleanVar
    quick_conv_video: tk.BooleanVar
    quick_conv_checks: list[ttk.Checkbutton]
    quick_conv_checks_by_field: dict[str, ttk.Checkbutton]

    def sync_cdb_option_states(self) -> None:
        """Keep CDB path/option widget states consistent with toggle selections."""
        decode_on = bool(self.cdb_decode_sqlite_var.get())
        export_on = bool(self.cdb_export_nonstory_var.get())
        skip_sig = bool(self.cdb_skip_signature_var.get())
        try:
            self.cdb_output_sqlite_entry.configure(
                state="normal" if decode_on else "disabled"
            )
            self.cdb_output_sqlite_browse_btn.configure(
                state="normal" if decode_on else "disabled"
            )
            for check in self.cdb_category_checks.values():
                check.configure(state="normal" if export_on else "disabled")
            self.cdb_export_format_combo.configure(
                state="readonly" if export_on else "disabled"
            )
            self.cdb_export_dir_entry.configure(
                state="normal" if export_on else "disabled"
            )
            self.cdb_export_dir_browse_btn.configure(
                state="normal" if export_on else "disabled"
            )
            sig_state = "disabled" if skip_sig else "normal"
            self.cdb_cert_entry.configure(state=sig_state)
            self.cdb_cert_browse_btn.configure(state=sig_state)
            self.cdb_tally_entry.configure(state=sig_state)
            self.cdb_tally_browse_btn.configure(state=sig_state)
        except (tk.TclError, AttributeError):
            pass

    def apply_capability(self, profile: CapabilityProfile) -> None:
        """Switch stacked panel and toggle child controls according to ``profile``."""
        mode = profile.panel_mode
        if mode == "delta":
            self.cdb_panel.grid_remove()
            self.standard_panel.grid_remove()
            self.delta_panel.grid()
            return
        if mode == "cdb":
            self.delta_panel.grid_remove()
            self.standard_panel.grid_remove()
            self.cdb_panel.grid()
            self.sync_cdb_option_states()
            return

        self.delta_panel.grid_remove()
        self.cdb_panel.grid_remove()
        self.standard_panel.grid()

        if profile.show_assetbundle_filter:
            self.bundle_filter_label.grid()
            self.bundle_filter_entry.grid()
        else:
            self.bundle_filter_label.grid_remove()
            self.bundle_filter_entry.grid_remove()

        if profile.show_file_filter:
            self.file_filter_label.grid()
            self.file_filter_entry.grid()
        else:
            self.file_filter_label.grid_remove()
            self.file_filter_entry.grid_remove()

        if profile.show_exclude_filter:
            self.except_box.grid()
        else:
            self.except_box.grid_remove()

        if profile.show_bundle_content_filter:
            self.content_box.grid()
        else:
            self.content_box.grid_remove()

        allowed = set(profile.allowed_conversion_fields)
        if allowed:
            self.quick_enable_conv_check.grid()
            self.sub_conv.grid()
            visible_idx = 0
            for field_name in ALL_CONVERSION_FIELDS:
                checkbox = self.quick_conv_checks_by_field.get(field_name)
                if checkbox is None:
                    continue
                if field_name in allowed:
                    checkbox.grid(
                        row=visible_idx // 3,
                        column=visible_idx % 3,
                        sticky="w",
                        padx=(0, 10),
                        pady=2,
                    )
                    visible_idx += 1
                else:
                    checkbox.grid_remove()
        else:
            self.quick_enable_conv_check.grid_remove()
            self.sub_conv.grid_remove()


def _browse_open_file(var: tk.StringVar, title: str, filetypes: list[tuple[str, str]]) -> None:
    selected = filedialog.askopenfilename(title=title, filetypes=filetypes)
    if selected:
        var.set(selected)


def _browse_save_sqlite(var: tk.StringVar) -> None:
    selected = filedialog.asksaveasfilename(
        title="Decoded SQLite Output Path (Read-Only Extraction)",
        defaultextension=".sqlite",
        filetypes=[("SQLite database", "*.sqlite *.db"), ("All files", "*.*")],
        initialfile="masterdata_master_0003.sqlite",
    )
    if selected:
        var.set(selected)


def _browse_directory(var: tk.StringVar, title: str) -> None:
    selected = filedialog.askdirectory(title=title)
    if selected:
        var.set(selected)


def build_download_right_panel(
    parent: ttk.Frame,
    *,
    colors: Mapping[str, str],
    cdn_path_choices: Sequence[tuple[str, str]],
    bundle_content_options: Mapping[str, str],
    initial_filter_scope: str,
    initial_mode: str,
    on_manual_filter_edit: Callable[[], None],
    on_validate_filters: Callable[[], None],
    on_content_profile_changed: Callable[[], None],
    on_quick_mode_changed: Callable[[], None],
    on_quick_conv_toggled: Callable[[], None],
    on_push_quick_settings: Callable[[], None],
    on_run_delta: Callable[[], None],
    on_run_cdb_local: Callable[[], None],
    bind_tooltip: Callable[[tk.Widget, Callable[[Any], str]], None],
) -> DownloadRightPanelWidgets:
    """Build the stacked Delta, CDB, and Standard Download right-hand panels."""
    parent.columnconfigure(0, weight=1)
    parent.rowconfigure(0, weight=1)

    cdn_path_value_to_label = {value: label for label, value in cdn_path_choices}
    cdn_path_labels = tuple(label for label, _value in cdn_path_choices)

    # ------------------------------------------------------------------
    # Shared variables synced across panels where applicable
    # ------------------------------------------------------------------
    quick_mode_var = tk.StringVar(value=initial_mode)
    delta_scope_var = tk.StringVar(value="All new / changed")
    delta_include_media_var = tk.BooleanVar(value=False)
    delta_baseline_status_var = tk.StringVar(
        value="Baseline status: run Delta Update to inspect saved manifest and Master DB snapshots."
    )

    manifest_filter_var = tk.StringVar(value="story")
    bundle_filter_var = tk.StringVar(value="storydata")
    file_filter_var = tk.StringVar(value="")
    except_filter_var = tk.StringVar(value="")
    literal_search_var = tk.BooleanVar(value=False)
    filter_scope_var = tk.StringVar(value=initial_filter_scope)
    cdn_path_display_var = tk.StringVar(value=cdn_path_value_to_label.get("a/", cdn_path_labels[0]))

    # ------------------------------------------------------------------
    # 1. Dedicated Delta Update Panel
    # ------------------------------------------------------------------
    delta_panel = ttk.Frame(parent)
    delta_panel.grid(row=0, column=0, sticky="nsew")
    delta_panel.columnconfigure(0, weight=1)

    delta_info_box = ttk.LabelFrame(
        delta_panel, text="Delta Update — Live CDN & Master DB Comparison", padding=(10, 8)
    )
    delta_info_box.grid(row=0, column=0, sticky="ew")
    delta_info_box.columnconfigure(0, weight=1)
    ttk.Label(
        delta_info_box,
        text=(
            "Compare the active TruthVersion CDN manifests and validated Master DB against your saved "
            "baselines. Additions and hash/size changes are queued for review before any download starts."
        ),
        style="Muted.TLabel",
        wraplength=520,
        justify="left",
    ).grid(row=0, column=0, sticky="ew", pady=(0, 6))
    ttk.Label(
        delta_info_box,
        textvariable=delta_baseline_status_var,
        style="Section.TLabel",
        wraplength=520,
        justify="left",
    ).grid(row=1, column=0, sticky="ew")

    delta_options = ttk.LabelFrame(delta_panel, text="Delta Update Scope & Options", padding=(10, 8))
    delta_options.grid(row=1, column=0, sticky="ew", pady=(8, 0))
    delta_options.columnconfigure(1, weight=1)
    ttk.Label(delta_options, text="Scope:", style="Card.TLabel").grid(
        row=0, column=0, sticky="w", padx=(0, 8), pady=3
    )
    delta_scope_combo = ttk.Combobox(
        delta_options,
        textvariable=delta_scope_var,
        state="readonly",
        values=("All new / changed", "Event-linked only", "Unit-linked only"),
        width=22,
    )
    delta_scope_combo.grid(row=0, column=1, sticky="ew", pady=3)
    delta_include_media_check = ttk.Checkbutton(
        delta_options,
        text="Include A/V (raw .awb / .usm)",
        variable=delta_include_media_var,
    )
    delta_include_media_check.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))

    delta_action_box = ttk.Frame(delta_panel, style="Card.TFrame", padding=(10, 10))
    delta_action_box.grid(row=2, column=0, sticky="ew", pady=(8, 0))
    delta_action_box.columnconfigure(0, weight=1)
    ttk.Label(
        delta_action_box,
        text=(
            "Use Save Preset… on the left to save this scope and Include A/V choice as a reusable "
            "Delta recipe. Delta does not use manual filename filters."
        ),
        style="Muted.TLabel",
        wraplength=520,
        justify="left",
    ).grid(row=0, column=0, sticky="ew", pady=(0, 8))
    btn_run_delta = ttk.Button(
        delta_action_box,
        text="Run Delta Update",
        style="Primary.TButton",
        command=on_run_delta,
    )
    btn_run_delta.grid(row=1, column=0, sticky="w")

    bind_tooltip(
        delta_scope_combo,
        lambda _event: (
            "Choose which pending CDN additions/content changes and candidate links are included. "
            "All new / changed keeps every change; Event-linked only or Unit-linked only narrows "
            "the selected subset using typed Master DB identifiers. ID/path matches are candidates, "
            "not proof that a target belongs to that Unit or Event. Unselected pending targets remain queued."
        ),
    )
    bind_tooltip(
        delta_include_media_check,
        lambda _event: (
            "Also include new or changed audio (.awb) and video (.usm) manifest files in this Delta run. "
            "They are downloaded as raw files only and are not converted by the translation-focused Delta workflow."
        ),
    )
    bind_tooltip(
        btn_run_delta,
        lambda _event: (
            "Run the live Delta comparison, not a static filename preset. It checks the selected Master DB "
            "source and current CDN snapshot against saved baselines, applies the selected All/Event/Unit scope, "
            "optionally includes raw audio/video, exports changed Japanese DB rows, then presents the target "
            "breakdown for review and confirmation."
        ),
    )

    # ------------------------------------------------------------------
    # 2. Dedicated CDB Panel (Stage A + Phase C1/C2 Read-Only)
    # ------------------------------------------------------------------
    cdb_panel = ttk.Frame(parent)
    cdb_panel.grid(row=0, column=0, sticky="nsew")
    cdb_panel.columnconfigure(0, weight=1)

    cdb_target_box = ttk.LabelFrame(
        cdb_panel, text="Master Data (CDB) — Locked Stage A Targets", padding=(8, 6)
    )
    cdb_target_box.grid(row=0, column=0, sticky="ew")
    cdb_target_box.columnconfigure(1, weight=1)
    for row_idx, (field_label, field_value) in enumerate(
        (
            ("CDN Root:", f"{CDB_CDN_PATH_FILTER} — Unity AssetBundles (locked)"),
            ("Manifest Filter:", CDB_MANIFEST_FILTER),
            ("Target Pattern:", CDB_ASSETBUNDLE_FILTER),
        )
    ):
        ttk.Label(cdb_target_box, text=field_label, style="Section.TLabel").grid(
            row=row_idx, column=0, sticky="w", padx=(0, 8), pady=2
        )
        locked_entry = ttk.Entry(cdb_target_box)
        locked_entry.insert(0, field_value)
        locked_entry.configure(state="readonly")
        locked_entry.grid(row=row_idx, column=1, sticky="ew", pady=2)

    ttk.Label(
        cdb_target_box,
        text="0004.cdb and detached .sig remain raw/unsupported; zero UnityPy or CDB repacking.",
        style="Muted.TLabel",
        wraplength=520,
        justify="left",
    ).grid(row=3, column=0, columnspan=2, sticky="ew", pady=(5, 0))

    cdb_dl_box = ttk.LabelFrame(cdb_panel, text="Stage A Raw Download Mode", padding=(8, 6))
    cdb_dl_box.grid(row=1, column=0, sticky="ew", pady=(6, 0))
    cdb_dl_box.columnconfigure(1, weight=1)
    ttk.Label(cdb_dl_box, text="Existing File Mode:", style="Card.TLabel").grid(
        row=0, column=0, sticky="w", padx=(0, 8)
    )
    cdb_mode_combo = ttk.Combobox(
        cdb_dl_box,
        textvariable=quick_mode_var,
        state="readonly",
        values=list(_EXISTING_FILE_MODE_CHOICES),
    )
    cdb_mode_combo.grid(row=0, column=1, sticky="ew")
    cdb_mode_combo.bind("<<ComboboxSelected>>", lambda _e: on_quick_mode_changed())

    cdb_c12_box = ttk.LabelFrame(
        cdb_panel,
        text="Phase C1 / C2 — Read-Only 0003.cdb Inspect & Non-Story Export",
        padding=(8, 6),
    )
    cdb_c12_box.grid(row=2, column=0, sticky="ew", pady=(6, 0))
    cdb_c12_box.columnconfigure(1, weight=1)

    cdb_decode_sqlite_var = tk.BooleanVar(value=False)
    cdb_output_sqlite_var = tk.StringVar(value="")
    cdb_export_nonstory_var = tk.BooleanVar(value=False)
    cdb_category_vars: dict[str, tk.BooleanVar] = {
        cat: tk.BooleanVar(value=True) for cat, _label in CDB_EXPORT_CATEGORY_LABELS
    }
    cdb_export_format_var = tk.StringVar(value="csv")
    cdb_export_dir_var = tk.StringVar(value="")
    cdb_skip_signature_var = tk.BooleanVar(value=False)
    cdb_overwrite_var = tk.BooleanVar(value=False)
    cdb_cert_path_var = tk.StringVar(value="")
    cdb_tally_path_var = tk.StringVar(value="")
    cdb_local_input_var = tk.StringVar(value="")

    cdb_decode_sqlite_check = ttk.Checkbutton(
        cdb_c12_box,
        text="Decode 0003.cdb -> SQLite (read-only)",
        variable=cdb_decode_sqlite_var,
    )
    cdb_decode_sqlite_check.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 3))

    ttk.Label(cdb_c12_box, text="Output SQLite (--cdb-output):", style="Card.TLabel").grid(
        row=1, column=0, sticky="w", padx=(16, 6), pady=2
    )
    cdb_output_sqlite_entry = ttk.Entry(cdb_c12_box, textvariable=cdb_output_sqlite_var)
    cdb_output_sqlite_entry.grid(row=1, column=1, sticky="ew", pady=2)
    cdb_output_sqlite_browse_btn = ttk.Button(
        cdb_c12_box,
        text="Browse...",
        command=lambda: _browse_save_sqlite(cdb_output_sqlite_var),
    )
    cdb_output_sqlite_browse_btn.grid(row=1, column=2, padx=(6, 0), pady=2)

    cdb_export_nonstory_check = ttk.Checkbutton(
        cdb_c12_box,
        text="Export Non-Story Text (Homescreen / Guildhouse / Skill / Monster)",
        variable=cdb_export_nonstory_var,
    )
    cdb_export_nonstory_check.grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 3))

    cdb_cat_row = ttk.Frame(cdb_c12_box, style="Card.TFrame")
    cdb_cat_row.grid(row=3, column=0, columnspan=3, sticky="ew", padx=(16, 0), pady=2)
    cdb_category_checks: dict[str, ttk.Checkbutton] = {}
    for col_idx, (cat_key, cat_label) in enumerate(CDB_EXPORT_CATEGORY_LABELS):
        cdb_cat_row.columnconfigure(col_idx, weight=1)
        chk = ttk.Checkbutton(
            cdb_cat_row,
            text=cat_label,
            variable=cdb_category_vars[cat_key],
        )
        chk.grid(row=0, column=col_idx, sticky="w", padx=(0, 8))
        cdb_category_checks[cat_key] = chk

    ttk.Label(cdb_c12_box, text="Export Format:", style="Card.TLabel").grid(
        row=4, column=0, sticky="w", padx=(16, 6), pady=2
    )
    cdb_export_format_combo = ttk.Combobox(
        cdb_c12_box,
        textvariable=cdb_export_format_var,
        state="readonly",
        values=("csv", "tsv", "json", "all"),
        width=12,
    )
    cdb_export_format_combo.grid(row=4, column=1, sticky="w", pady=2)

    ttk.Label(cdb_c12_box, text="Export Directory:", style="Card.TLabel").grid(
        row=5, column=0, sticky="w", padx=(16, 6), pady=2
    )
    cdb_export_dir_entry = ttk.Entry(cdb_c12_box, textvariable=cdb_export_dir_var)
    cdb_export_dir_entry.grid(row=5, column=1, sticky="ew", pady=2)
    cdb_export_dir_browse_btn = ttk.Button(
        cdb_c12_box,
        text="Browse...",
        command=lambda: _browse_directory(
            cdb_export_dir_var, "Select Export Directory for Non-Story CDB Text"
        ),
    )
    cdb_export_dir_browse_btn.grid(row=5, column=2, padx=(6, 0), pady=2)

    cdb_skip_signature_check = ttk.Checkbutton(
        cdb_c12_box,
        text="Skip RSA signature verification (partial outcome)",
        variable=cdb_skip_signature_var,
    )
    cdb_skip_signature_check.grid(row=6, column=0, columnspan=3, sticky="w", pady=(6, 2))

    ttk.Label(cdb_c12_box, text="472-byte Cert:", style="Card.TLabel").grid(
        row=7, column=0, sticky="w", padx=(16, 6), pady=2
    )
    cdb_cert_entry = ttk.Entry(cdb_c12_box, textvariable=cdb_cert_path_var)
    cdb_cert_entry.grid(row=7, column=1, sticky="ew", pady=2)
    cdb_cert_browse_btn = ttk.Button(
        cdb_c12_box,
        text="Browse...",
        command=lambda: _browse_open_file(
            cdb_cert_path_var,
            "Select 472-byte Coneshell V3 Certificate",
            [("Certificate / Binary", "*.bin *.cert *.der *.*"), ("All files", "*.*")],
        ),
    )
    cdb_cert_browse_btn.grid(row=7, column=2, padx=(6, 0), pady=2)

    ttk.Label(cdb_c12_box, text="524-byte Tally:", style="Card.TLabel").grid(
        row=8, column=0, sticky="w", padx=(16, 6), pady=2
    )
    cdb_tally_entry = ttk.Entry(cdb_c12_box, textvariable=cdb_tally_path_var)
    cdb_tally_entry.grid(row=8, column=1, sticky="ew", pady=2)
    cdb_tally_browse_btn = ttk.Button(
        cdb_c12_box,
        text="Browse...",
        command=lambda: _browse_open_file(
            cdb_tally_path_var,
            "Select 524-byte Coneshell V3 Tally",
            [("Tally / Binary", "*.bin *.tally *.*"), ("All files", "*.*")],
        ),
    )
    cdb_tally_browse_btn.grid(row=8, column=2, padx=(6, 0), pady=2)

    ttk.Label(cdb_c12_box, text="Local 0003.cdb:", style="Card.TLabel").grid(
        row=9, column=0, sticky="w", padx=(0, 6), pady=(6, 2)
    )
    cdb_local_input_entry = ttk.Entry(cdb_c12_box, textvariable=cdb_local_input_var)
    cdb_local_input_entry.grid(row=9, column=1, sticky="ew", pady=(6, 2))
    cdb_local_input_browse_btn = ttk.Button(
        cdb_c12_box,
        text="Browse...",
        command=lambda: _browse_open_file(
            cdb_local_input_var,
            "Select Local masterdata_master_0003.cdb",
            [("Coneshell V3 CDB", "*.cdb"), ("All files", "*.*")],
        ),
    )
    cdb_local_input_browse_btn.grid(row=9, column=2, padx=(6, 0), pady=(6, 2))

    cdb_overwrite_check = ttk.Checkbutton(
        cdb_c12_box,
        text="Allow overwriting existing SQLite / export files",
        variable=cdb_overwrite_var,
    )
    cdb_overwrite_check.grid(row=10, column=0, columnspan=3, sticky="w", pady=(6, 2))

    btn_cdb_local_run = ttk.Button(
        cdb_c12_box,
        text="Inspect / Export Local 0003.cdb",
        style="Primary.TButton",
        command=on_run_cdb_local,
    )
    btn_cdb_local_run.grid(row=11, column=0, columnspan=3, sticky="w", pady=(8, 0))

    bind_tooltip(
        cdb_overwrite_check,
        lambda _e: (
            "Disabled by default to prevent overwriting an existing decoded SQLite database, "
            "non-Story export files, or provenance JSON."
        ),
    )

    bind_tooltip(
        cdb_decode_sqlite_check,
        lambda _e: (
            "Read-only decode of Coneshell V3 masterdata_master_0003.cdb into a validated SQLite "
            "file via src/coneshell_v3.py. Raw .cdb bytes are never modified."
        ),
    )
    bind_tooltip(
        cdb_export_nonstory_check,
        lambda _e: (
            "Extract non-Story text from decoded 0003.cdb using cryptographic anchor fingerprinting "
            "(Homescreen, Guildhouse, Skill, Monster) into formula-hardened CSV/TSV/JSON."
        ),
    )
    bind_tooltip(
        cdb_skip_signature_check,
        lambda _e: (
            "Explicitly bypass RSA-2048 publisher signature verification when no 472-byte cert or "
            "524-byte tally is provided. Produces a 'partial' outcome."
        ),
    )
    bind_tooltip(
        btn_cdb_local_run,
        lambda _e: (
            "Run Phase C1 inspection and/or Phase C2 non-Story export on an already-downloaded "
            "masterdata_master_0003.cdb in a background thread without blocking the GUI."
        ),
    )

    # ------------------------------------------------------------------
    # 3. Standard Panel (ASSET_BUNDLE, SOUND, MOVIE, CUSTOM)
    # ------------------------------------------------------------------
    standard_panel = ttk.Frame(parent)
    standard_panel.grid(row=0, column=0, sticky="nsew")
    standard_panel.columnconfigure(0, weight=1)

    filter_box = ttk.LabelFrame(standard_panel, text="Target Filters", padding=(6, 5))
    filter_box.grid(row=0, column=0, sticky="ew")
    filter_box.columnconfigure(1, weight=1)

    filter_header = ttk.Frame(filter_box, style="Card.TFrame")
    filter_header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 1))
    filter_header.columnconfigure(1, weight=1)
    regex_check = ttk.Checkbutton(
        filter_header,
        text="RegEx",
        variable=literal_search_var,
        onvalue=False,
        offvalue=True,
        command=on_manual_filter_edit,
    )
    regex_check.grid(row=0, column=0, sticky="w")
    filter_status_label = tk.Label(
        filter_header,
        text="Valid filter",
        bg=colors["surface"],
        fg=colors["success"],
        font=("Segoe UI", 9, "bold"),
    )
    filter_status_label.grid(row=0, column=1, sticky="e")
    bind_tooltip(
        regex_check,
        lambda _event: (
            "Checked by default: Manifest Filter, AssetBundle Filter, and File Filter use regular expressions "
            "(for example ^story, voice_.*, or a|b). Uncheck RegEx to treat those three fields as literal text. "
            "Except is always a comma-separated, case-insensitive filename exclusion; it is not regex."
        ),
    )

    cdn_path_combo = ttk.Combobox(
        filter_box,
        textvariable=cdn_path_display_var,
        state="readonly",
        values=cdn_path_labels,
    )
    cdn_path_combo.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(1, 3))
    cdn_path_combo.bind("<<ComboboxSelected>>", lambda _event: on_manual_filter_edit())
    bind_tooltip(
        cdn_path_combo,
        lambda _event: (
            "Restrict targets by their original CDN root folder: a/ Unity bundles, v/ character voices, "
            "b/ background music, s/ sound effects, and m/ videos. The final * option includes every root. "
            "This filter is applied before download and is separate from the manifest/filename filters."
        ),
    )

    filter_help = {
        "Manifest Filter": (
            "Filters CDN manifest names before entries are searched, for example assetmanifest, "
            "soundmanifest, or movie2manifest. It does not filter filenames inside a manifest."
        ),
        "AssetBundle Filter": (
            "For AssetBundle manifests, matches .unity3d bundle filenames before download. "
            "It is not a content-type filter: a .unity3d file is a container and may hold mixed objects."
        ),
        "File Filter": (
            "Matches downloadable .awb/.usm filenames before download. For Unity AssetBundles, "
            "it matches indexed/inspected Unity object names after the bundle is local; it cannot "
            "select a specific object without downloading its containing bundle."
        ),
    }
    manifest_filter_label = ttk.Label(filter_box, text="Manifest Filter", style="Section.TLabel")
    manifest_filter_label.grid(row=2, column=0, sticky="w", pady=2, padx=(0, 8))
    manifest_filter_entry = ttk.Entry(filter_box, textvariable=manifest_filter_var)
    manifest_filter_entry.grid(row=2, column=1, sticky="ew", pady=2)

    bundle_filter_label = ttk.Label(filter_box, text="AssetBundle Filter", style="Section.TLabel")
    bundle_filter_label.grid(row=3, column=0, sticky="w", pady=2, padx=(0, 8))
    bundle_filter_entry = ttk.Entry(filter_box, textvariable=bundle_filter_var)
    bundle_filter_entry.grid(row=3, column=1, sticky="ew", pady=2)

    file_filter_label = ttk.Label(filter_box, text="File Filter", style="Section.TLabel")
    file_filter_label.grid(row=4, column=0, sticky="w", pady=2, padx=(0, 8))
    file_filter_entry = ttk.Entry(filter_box, textvariable=file_filter_var)
    file_filter_entry.grid(row=4, column=1, sticky="ew", pady=2)

    for lbl_text, lbl_widget, entry_widget, var in (
        ("Manifest Filter", manifest_filter_label, manifest_filter_entry, manifest_filter_var),
        ("AssetBundle Filter", bundle_filter_label, bundle_filter_entry, bundle_filter_var),
        ("File Filter", file_filter_label, file_filter_entry, file_filter_var),
    ):
        bind_tooltip(lbl_widget, lambda _event, value=filter_help[lbl_text]: value)
        bind_tooltip(entry_widget, lambda _event, value=filter_help[lbl_text]: value)
        var.trace_add("write", lambda *_: on_manual_filter_edit())

    except_box = ttk.LabelFrame(standard_panel, text="Exclude Download Targets", padding=(6, 4))
    except_box.grid(row=1, column=0, sticky="ew", pady=(4, 0))
    except_box.columnconfigure(1, weight=1)
    ttk.Label(except_box, text="Skip names containing:", style="Card.TLabel").grid(
        row=0, column=0, sticky="w", padx=(0, 8)
    )
    except_filter_entry = ttk.Entry(except_box, textvariable=except_filter_var)
    except_filter_entry.grid(row=0, column=1, sticky="ew")
    bind_tooltip(
        except_filter_entry,
        lambda _event: (
            "Exclude downloadable targets whose filename contains any of these comma-separated keywords. "
            "Matching is case-insensitive. This is a filename exclusion, not a content/object-type filter."
        ),
    )
    except_filter_var.trace_add("write", lambda *_: on_validate_filters())

    content_box = ttk.LabelFrame(standard_panel, text="Filter by Bundle Content", padding=(6, 4))
    content_box.grid(row=2, column=0, sticky="ew", pady=(4, 0))
    content_box.columnconfigure(1, weight=1)
    asset_content_profile_var = tk.StringVar()
    asset_content_profile_options = dict(bundle_content_options)
    ttk.Label(content_box, text="Include bundles containing:", style="Card.TLabel").grid(
        row=0, column=0, sticky="w", padx=(0, 8), pady=4
    )
    asset_content_profile_combo = ttk.Combobox(
        content_box,
        textvariable=asset_content_profile_var,
        state="readonly",
        values=list(asset_content_profile_options),
        width=38,
    )
    asset_content_profile_combo.grid(row=0, column=1, sticky="ew", padx=(0, 8), pady=4)
    bind_tooltip(
        asset_content_profile_combo,
        lambda _event: (
            "This is a post-download content-selection step, not a filename filter. A .unity3d file is a "
            "container, so the bundle must be downloaded before its objects can be inspected. When conversion "
            "is enabled, only supported matching objects are extracted. An unindexed bundle may need one initial "
            "download and scan before the local content index can recognise it."
        ),
    )
    asset_content_profile_combo.bind(
        "<<ComboboxSelected>>", lambda _e: on_content_profile_changed()
    )

    skip_unindexed_content_var = tk.BooleanVar(value=False)
    skip_unindexed_content_check = ttk.Checkbutton(
        content_box,
        text="Strict cache-only: skip bundles not indexed yet (may miss new content)",
        variable=skip_unindexed_content_var,
        command=on_content_profile_changed,
    )
    skip_unindexed_content_check.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))
    bind_tooltip(
        skip_unindexed_content_check,
        lambda _event: (
            "Only consider bundles already present in the local content index. This can skip unindexed "
            "bundles before download, but may miss genuinely new targets until you perform a normal scan. "
            "Without this strict option, content filtering inspects a bundle after it has been downloaded."
        ),
    )

    run_box = ttk.LabelFrame(standard_panel, text="Download Options", padding=(6, 5))
    run_box.grid(row=3, column=0, sticky="ew", pady=(4, 0))
    run_box.columnconfigure(1, weight=1)
    ttk.Label(run_box, text="Existing File Mode:", style="Card.TLabel").grid(
        row=0, column=0, sticky="w", padx=(0, 8)
    )
    quick_mode_combo = ttk.Combobox(
        run_box,
        textvariable=quick_mode_var,
        state="readonly",
        values=list(_EXISTING_FILE_MODE_CHOICES),
    )
    quick_mode_combo.grid(row=0, column=1, sticky="ew")
    quick_mode_combo.bind("<<ComboboxSelected>>", lambda _e: on_quick_mode_changed())
    bind_tooltip(
        quick_mode_combo,
        lambda _event: (
            "Skip reuses an existing file only when the expected size (and AssetBundle content MD5) "
            "matches. Skip Any reuses any non-empty existing file without verifying its contents. "
            "Redownload fetches again and atomically replaces the destination only after the new file passes checks."
        ),
    )

    quick_enable_conv_var = tk.BooleanVar(value=False)
    quick_enable_conv_check = ttk.Checkbutton(
        run_box,
        text="Enable conversion after download (disable to keep raw files only)",
        variable=quick_enable_conv_var,
        command=on_quick_conv_toggled,
    )
    quick_enable_conv_check.grid(row=1, column=0, columnspan=2, sticky="w", pady=(5, 3))
    bind_tooltip(
        quick_enable_conv_check,
        lambda _event: (
            "Run the enabled extractors/converters after a raw file downloads. Turn this off to keep "
            "the original verified files only. Conversion failures are tracked separately and do not "
            "discard a valid raw download."
        ),
    )

    sub_conv = ttk.Frame(run_box, style="Card.TFrame")
    sub_conv.grid(row=2, column=0, columnspan=2, sticky="ew", padx=(18, 0))
    for col in range(3):
        sub_conv.columnconfigure(col, weight=1)

    quick_conv_img = tk.BooleanVar(value=True)
    quick_conv_story = tk.BooleanVar(value=True)
    quick_conv_text = tk.BooleanVar(value=True)
    quick_conv_spine = tk.BooleanVar(value=False)
    quick_conv_audio = tk.BooleanVar(value=False)
    quick_conv_video = tk.BooleanVar(value=False)

    field_var_labels = (
        ("convert_images", "Images (.png/.webp)", quick_conv_img),
        ("convert_storydata", "Storydata (.json)", quick_conv_story),
        ("convert_text", "TextAssets (.txt)", quick_conv_text),
        ("convert_spine", "Spine (.cysp)", quick_conv_spine),
        ("convert_audio", "Audio (.wav)", quick_conv_audio),
        ("convert_video", "Video (.mp4)", quick_conv_video),
    )
    quick_conv_checks: list[ttk.Checkbutton] = []
    quick_conv_checks_by_field: dict[str, ttk.Checkbutton] = {}
    for index, (field_name, label, var) in enumerate(field_var_labels):
        cb = ttk.Checkbutton(
            sub_conv,
            text=label,
            variable=var,
            command=on_push_quick_settings,
        )
        cb.grid(row=index // 3, column=index % 3, sticky="w", padx=(0, 10), pady=2)
        quick_conv_checks.append(cb)
        quick_conv_checks_by_field[field_name] = cb

    widgets = DownloadRightPanelWidgets(
        host=parent,
        delta_panel=delta_panel,
        cdb_panel=cdb_panel,
        standard_panel=standard_panel,
        delta_baseline_status_var=delta_baseline_status_var,
        delta_scope_var=delta_scope_var,
        delta_scope_combo=delta_scope_combo,
        delta_include_media_var=delta_include_media_var,
        delta_include_media_check=delta_include_media_check,
        btn_run_delta=btn_run_delta,
        cdb_mode_combo=cdb_mode_combo,
        cdb_decode_sqlite_var=cdb_decode_sqlite_var,
        cdb_decode_sqlite_check=cdb_decode_sqlite_check,
        cdb_output_sqlite_var=cdb_output_sqlite_var,
        cdb_output_sqlite_entry=cdb_output_sqlite_entry,
        cdb_output_sqlite_browse_btn=cdb_output_sqlite_browse_btn,
        cdb_export_nonstory_var=cdb_export_nonstory_var,
        cdb_export_nonstory_check=cdb_export_nonstory_check,
        cdb_category_vars=cdb_category_vars,
        cdb_category_checks=cdb_category_checks,
        cdb_export_format_var=cdb_export_format_var,
        cdb_export_format_combo=cdb_export_format_combo,
        cdb_export_dir_var=cdb_export_dir_var,
        cdb_export_dir_entry=cdb_export_dir_entry,
        cdb_export_dir_browse_btn=cdb_export_dir_browse_btn,
        cdb_skip_signature_var=cdb_skip_signature_var,
        cdb_skip_signature_check=cdb_skip_signature_check,
        cdb_overwrite_var=cdb_overwrite_var,
        cdb_overwrite_check=cdb_overwrite_check,
        cdb_cert_path_var=cdb_cert_path_var,
        cdb_cert_entry=cdb_cert_entry,
        cdb_cert_browse_btn=cdb_cert_browse_btn,
        cdb_tally_path_var=cdb_tally_path_var,
        cdb_tally_entry=cdb_tally_entry,
        cdb_tally_browse_btn=cdb_tally_browse_btn,
        cdb_local_input_var=cdb_local_input_var,
        cdb_local_input_entry=cdb_local_input_entry,
        cdb_local_input_browse_btn=cdb_local_input_browse_btn,
        btn_cdb_local_run=btn_cdb_local_run,
        filter_box=filter_box,
        except_box=except_box,
        content_box=content_box,
        run_box=run_box,
        regex_check=regex_check,
        filter_status_label=filter_status_label,
        cdn_path_display_var=cdn_path_display_var,
        cdn_path_combo=cdn_path_combo,
        manifest_filter_var=manifest_filter_var,
        bundle_filter_var=bundle_filter_var,
        file_filter_var=file_filter_var,
        except_filter_var=except_filter_var,
        literal_search_var=literal_search_var,
        filter_scope_var=filter_scope_var,
        manifest_filter_label=manifest_filter_label,
        manifest_filter_entry=manifest_filter_entry,
        bundle_filter_label=bundle_filter_label,
        bundle_filter_entry=bundle_filter_entry,
        file_filter_label=file_filter_label,
        file_filter_entry=file_filter_entry,
        except_filter_entry=except_filter_entry,
        asset_content_profile_var=asset_content_profile_var,
        asset_content_profile_options=asset_content_profile_options,
        asset_content_profile_combo=asset_content_profile_combo,
        skip_unindexed_content_var=skip_unindexed_content_var,
        skip_unindexed_content_check=skip_unindexed_content_check,
        quick_mode_var=quick_mode_var,
        quick_mode_combo=quick_mode_combo,
        quick_enable_conv_var=quick_enable_conv_var,
        quick_enable_conv_check=quick_enable_conv_check,
        sub_conv=sub_conv,
        quick_conv_img=quick_conv_img,
        quick_conv_story=quick_conv_story,
        quick_conv_text=quick_conv_text,
        quick_conv_spine=quick_conv_spine,
        quick_conv_audio=quick_conv_audio,
        quick_conv_video=quick_conv_video,
        quick_conv_checks=quick_conv_checks,
        quick_conv_checks_by_field=quick_conv_checks_by_field,
    )

    cdb_decode_sqlite_check.configure(command=widgets.sync_cdb_option_states)
    cdb_export_nonstory_check.configure(command=widgets.sync_cdb_option_states)
    cdb_skip_signature_check.configure(command=widgets.sync_cdb_option_states)
    widgets.sync_cdb_option_states()

    return widgets
