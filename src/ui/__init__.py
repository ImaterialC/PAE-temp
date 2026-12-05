"""Modular Tkinter/ttk panel builders for Kyouka Asset Explorer.

Modules in this package must remain decoupled from ``src/gui.py`` and accept
explicit callbacks and pure capability profiles instead.
"""
from __future__ import annotations

from .download_right_panel import DownloadRightPanelWidgets, build_download_right_panel
from .metadata_footer import (
    METADATA_EXPORT_DESCRIPTIONS,
    METADATA_EXPORT_LABELS,
    MetadataFooterWidgets,
    build_metadata_footer,
)

__all__ = [
    "DownloadRightPanelWidgets",
    "METADATA_EXPORT_DESCRIPTIONS",
    "METADATA_EXPORT_LABELS",
    "MetadataFooterWidgets",
    "build_download_right_panel",
    "build_metadata_footer",
]
