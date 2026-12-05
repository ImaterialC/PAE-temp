"""Compact grid-based Metadata footer with a single Export Menubutton."""
from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk
from typing import Any, Callable

METADATA_EXPORT_LABELS: tuple[str, ...] = (
    "Export Search Results (JSON)",
    "Export Translation Entries",
    "Export All Japanese Text",
    "Export Category Corpus",
    "Export Indexed Unity Text",
)

METADATA_EXPORT_DESCRIPTIONS: dict[int, str] = {
    0: "Save the currently displayed database search records and their complete fields to JSON.",
    1: (
        "Flatten Japanese text from the current search results into translation entries. "
        "Each entry keeps its source table, record key, field path, context, and an empty translation field."
    ),
    2: (
        "Scan every textual column in master.db for Japanese content and export each value "
        "with its table, record key, field, context, and empty translation field. This does not use the CDN."
    ),
    3: (
        "Stream every Japanese-bearing cell from the selected Master DB category, "
        "not just the first 250 search results. Export as JSON, Excel-friendly CSV, or TSV."
    ),
    4: (
        "Export Japanese strings extracted from indexed Unity TextAssets and available "
        "MonoBehaviour/ScriptableObject TypeTrees. Each entry keeps its exact bundle, Path ID, and field path."
    ),
}

_DB_DEPENDENT_MENU_INDICES: tuple[int, ...] = (0, 1, 2, 3)


@dataclass
class MetadataFooterWidgets:
    """Footer bar holding the Export Menubutton and primary Metadata actions."""

    container: ttk.Frame
    btn_export_menu: ttk.Menubutton
    export_menu: tk.Menu
    btn_find_related_cdn: ttk.Button
    btn_cross_reference_unity: ttk.Button
    menu_item_labels: tuple[str, ...]

    def set_db_export_enabled(self, available: bool) -> None:
        """Enable or disable DB-dependent Export menu entries while keeping Unity export active."""
        state = "normal" if available else "disabled"
        for idx in _DB_DEPENDENT_MENU_INDICES:
            try:
                self.export_menu.entryconfigure(idx, state=state)
            except (tk.TclError, AttributeError):
                continue


def build_metadata_footer(
    parent: ttk.Widget,
    *,
    on_export_results: Callable[[], None],
    on_export_translation: Callable[[], None],
    on_export_all_japanese: Callable[[], None],
    on_export_category_corpus: Callable[[], None],
    on_export_unity_text: Callable[[], None],
    on_find_related_cdn: Callable[[], None],
    on_cross_reference_unity: Callable[[], None],
    on_menu_hint: Callable[[str], None],
    bind_tooltip: Callable[[tk.Widget, Callable[[Any], str]], None],
) -> MetadataFooterWidgets:
    """Construct the weighted grid footer row for the Metadata results pane."""
    container = ttk.Frame(parent, style="Card.TFrame")
    container.columnconfigure(0, weight=0)
    container.columnconfigure(1, weight=1)
    container.columnconfigure(2, weight=1)

    btn_export_menu = ttk.Menubutton(
        container,
        text="Export... ▾",
        direction="below",
        takefocus=True,
    )
    export_menu = tk.Menu(btn_export_menu, tearoff=False, takefocus=1)
    commands = (
        on_export_results,
        on_export_translation,
        on_export_all_japanese,
        on_export_category_corpus,
        on_export_unity_text,
    )
    for label, cmd in zip(METADATA_EXPORT_LABELS, commands):
        export_menu.add_command(label=label, command=cmd)
    btn_export_menu.configure(menu=export_menu)
    btn_export_menu.grid(row=0, column=0, sticky="w", padx=(0, 8))

    def _on_menu_select(_event: Any = None) -> None:
        try:
            active_idx = export_menu.index("active")
        except (tk.TclError, AttributeError, ValueError):
            return
        if isinstance(active_idx, int) and active_idx in METADATA_EXPORT_DESCRIPTIONS:
            on_menu_hint(METADATA_EXPORT_DESCRIPTIONS[active_idx])

    export_menu.bind("<<MenuSelect>>", _on_menu_select, add="+")

    btn_find_related_cdn = ttk.Button(
        container,
        text="Find Supporting CDN Assets...",
        style="Primary.TButton",
        command=on_find_related_cdn,
    )
    btn_find_related_cdn.grid(row=0, column=1, sticky="ew", padx=(0, 8))

    btn_cross_reference_unity = ttk.Button(
        container,
        text="Cross-check DB ↔ Unity Text",
        command=on_cross_reference_unity,
    )
    btn_cross_reference_unity.grid(row=0, column=2, sticky="ew")

    bind_tooltip(
        btn_export_menu,
        lambda _event: (
            "Export Metadata search results, translation entries, full DB text, category corpora, "
            "or indexed Unity text."
        ),
    )
    bind_tooltip(
        btn_find_related_cdn,
        lambda _event: (
            "Search the current TruthVersion CDN manifests for supporting files such as voices, "
            "images, or bundles. Japanese database text is exported separately from master.db."
        ),
    )
    bind_tooltip(
        btn_cross_reference_unity,
        lambda _event: (
            "Compare Japanese strings in the selected master.db record with exact serialized text "
            "in the indexed local Unity inventory, then combine that evidence with DB-linked CDN "
            "filename candidates. Identifier-only matches are never labelled as verified."
        ),
    )

    return MetadataFooterWidgets(
        container=container,
        btn_export_menu=btn_export_menu,
        export_menu=export_menu,
        btn_find_related_cdn=btn_find_related_cdn,
        btn_cross_reference_unity=btn_cross_reference_unity,
        menu_item_labels=METADATA_EXPORT_LABELS,
    )
