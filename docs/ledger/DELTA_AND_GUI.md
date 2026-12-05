# Delta Update, Presets, and GUI Workflows

## Delta engine design and current implementation

Module: `src/delta_update.py`.

- Manifest targets are materialized from Asset, Sound, and Movie manifests with typed identity: manifest kind + manifest name + original CDN path (`raw_path`, with `_path` fallback for legacy objects). Filename alone is not identity.
- CDN comparison uses additions/removals and content hash/expected-size changes. Same-size content with a changed hash is a change; same hash with a changed size is also a change.
- The local state file is `.kyouka_delta_state.json` under the configured output directory. A persistent sibling `.kyouka_delta_state.json.lock` coordinates complete read/modify/write transactions across independent processes (`msvcrt.locking` on Windows, `fcntl.flock` on POSIX), while the in-process re-entrant lock continues to serialize threads. Snapshot construction, state loading, queue merging/resolution, and atomic replacement all occur under that transaction lock. Writes use unique same-directory temporary files and `os.replace`; the lock file is intentionally not removed. It stores the prior manifest snapshot, Master DB row hashes/typed identifiers, pending targets, unresolved Master DB IDs, a bounded recent-change history, and pending translation rows. Unreadable JSON, non-object roots, unsupported schema versions, and malformed queue fields fail closed with a descriptive `RuntimeError` without overwriting pending work.
- Master DB snapshots cover the curated translation/Unit/Event table list in `MASTER_TRANSLATION_FIELDS`. Each row is hashed without storing full Japanese source text in the state file. Translation text is fetched from the current validated DB only when exporting, and retired tables are skipped individually so remaining valid tables continue exporting.
- Per-table snapshot scanning is capped at 250,000 rows. If the cap is reached, the affected table is disclosed as truncated and is excluded from claims of complete row-delta comparison. This is a deliberate safety bound, not proof that no rows beyond the sample changed.
- First run without a previous manifest or DB backup establishes a baseline. It must not claim all existing files/rows are newly added. The GUI explicitly explains when a previous CDN or Master DB baseline is unavailable.
- Candidate Unit/Event classification uses typed identifier columns from the current DB catalogue plus retained recent changed IDs. Numeric tokens in asset names/paths are candidate evidence only; they are not semantic proof. IDs from skill/action/navigation-comment tables are not automatically treated as Unit/Event IDs.
- Historical changed IDs are retained with a 5,000-record bound (refreshing recency order on re-observation) so a related CDN asset appearing in a later TruthVersion can still be recognized. Current DB IDs override older retained IDs for the same stable table/row key.
- Unmatched changed Unit/Event DB IDs remain in the persistent pending DB-ID queue until an appropriate CDN candidate is found; this queue is not arbitrarily truncated, so a large game update does not silently discard identifiers. Translation rows use a separate queue and are not discarded merely because the CDN association is unknown.
- Pending targets survive unselected scopes, cancelled/failed downloads, and failed conversion/indexing stages. A successful confirmed action resolves only the approved subset of targets. Re-run behavior and per-target partial success still require CI/GUI workflow review.
- Delta's one-click action checks/updates the Master DB through `DatabaseUpdater`, loads the live CDN manifests, builds a plan, exports changed Master DB translation entries, opens the paginated per-target Delta Review window (250 rows/page) with counts/estimated bytes/evidence caveats, and asks for confirmation before downloading.
- The translation output is `translation/master_db_delta_<TruthVersion>.json`. Existing entries are merged by a stable source-location `entry_id` (table + record key + field path, excluding mutable source text); source text changes preserve the previous source and set `translation_review_required=true`. Existing translator text is preserved rather than overwritten by the exporter's default empty translation field. A failed/unreadable export is not treated as successful queue resolution.
- New/changed CDN targets are refreshed using `DownloadMode.REDOWNLOAD`; Master-DB-only candidate targets use size-aware `DownloadMode.SKIP` so unchanged local files can be reused.
- The automatic Delta conversion profile is translation-oriented (`text_story`): TextAsset/story extraction on, image/Spine/audio/video conversion off. Optional audio/video inclusion means raw download only.

---

## User-recorded presets

Module: `src/preset_store.py`.

- User recipes are stored in `user_presets.json` through the existing runtime-state path helper.
- Maximum 100 recipes; names are 1–60 characters; filter expressions are validated and bounded to 512 characters.
- Ordinary recipes retain CDN Path (`*`, `a/`, `v/`, `b/`, `s/`, `v/|b/|s/`, `m/`; legacy presets without the field default to `*`, and invalid values are rejected), Manifest Filter, AssetBundle Filter, File Filter, Except, literal mode, content profile, strict-unindexed behavior, existing-file mode, master conversion switch, and each per-type conversion switch.
- Delta recipes retain `preset_kind=delta`, `delta_scope=all|event|unit`, and `delta_include_media`.
- CDB recipes retain `preset_kind=cdb`, `target_family=cdb`, and typed optional read-only C1/C2 fields (`cdb_decode_sqlite`, `cdb_export_nonstory`, `cdb_export_categories`, `cdb_export_format`, `cdb_skip_signature`, `cdb_cert_path`, `cdb_tally_path`, `cdb_output_sqlite_path`, `cdb_export_dir`).
- Corrupt `user_presets.json` degrades read-only to `[]` on `load_user_presets()`, while `save_user_preset()` and `delete_user_preset()` preserve a `.corrupt.<timestamp>.bak` backup and raise `PresetStoreError` (`ValueError`) rather than overwriting corrupt data.
- Save/delete read-modify-write transactions are serialized across independent application processes by a persistent sibling `user_presets.json.lock` file (`msvcrt.locking` on Windows with a bounded `5.0s` default timeout raising `TimeoutError`, `fcntl.flock` with `LOCK_NB` + bounded timeout on POSIX), in addition to the in-process re-entrant lock. The lock is held across duplicate-name/capacity checks and atomic replacement; keep the lock file persistent rather than unlinking it.
- Delta is the first row in the preset tree, and Master Data (CDB) is highlighted separately from Common presets. Double-clicking an ordinary Quick Target Preset or saved download recipe verifies/restores filters only; users explicitly run **Preview Targets** and **Start Download**. **Run Delta Update** in the dedicated Delta panel runs the live CDN/Master DB comparison, translation export, and review/confirmation flow.
- The preset tooltip resolves against the combined `_preset_entries` list, not the built-in `PRESETS` array.

---

## Context-aware Download capability panels, Metadata footer, and Options menu

Modules: `src/preset_capabilities.py`, `src/ui/download_right_panel.py`, `src/ui/metadata_footer.py`, `src/gui.py`.

- **Capability resolution (`src/preset_capabilities.py`):** `resolve_preset_capability()` maps presets and CDN roots into immutable `CapabilityProfile` values (`DELTA`, `CDB`, `ASSET_BUNDLE`, `SOUND`, `MOVIE`, `CUSTOM`) strictly from typed fields (`preset_type`, `preset_kind`, `target_family`, `cdn_path_filter`/`cdn`), never from display labels or regex heuristics.
- **Stacked right-hand panels (`src/ui/download_right_panel.py`):** The Download right pane stacks dedicated `delta`, `cdb` (Stage A locked targets + read-only Phase C1/C2 inspect/export controls), and `standard` (`ASSET_BUNDLE`, `SOUND`, `MOVIE`, `CUSTOM`) panels in one grid cell via `grid()` / `grid_remove()`. Non-leakage sanitizers (`sanitize_filters_for_capability`, `sanitize_settings_for_capability`) ensure hidden Unity filters and conversion switches cannot leak into `DELTA`, `CDB`, `SOUND`, or `MOVIE` runs, and `.cdb`/`.sig` remain rejected by `build_exact_target_filters`.
- **Metadata footer & Alias banner (`src/ui/metadata_footer.py`, `src/gui.py`):** Collapses the 5 Metadata export buttons into a single `ttk.Menubutton` (`Export... ▾`) in a weighted 3-column grid footer alongside `Find Supporting CDN Assets...` and `Cross-check DB ↔ Unity Text`. Alias resolution notes render in a dedicated `ttk.Label` banner outside `metadata_tree` so `iid=str(index)` stays strictly aligned with `_metadata_results`.
- **Top `Options` menu:** Adds `Edit User Aliases (user_aliases.json)...` (creates a clean `schema_version: 1` template when missing and never overwrites malformed JSON), `Open Alias Folder...`, and `Reload Aliases` (clears `MetadataCatalog` alias caches and reloads `user_aliases.json` cleanly without restart).

---

## Compact GUI workflow and control-event delivery

Module: `src/gui.py`.

- **Workspace layout:** TruthVersion, tool/Master DB status indicators, and a compact Open Folder action live in the header. The primary notebook hosts Download, Preview, Manifests, Converter, Glossary, Failed, Spine, Settings, Metadata, and Log. The right-side filter column uses an adaptive vertical scrollbar that appears only when controls exceed available height. A fixed footer outside the notebook holds task stage, statistics, progress bar, percentage, and Cancel.
- **Task locking:** Active background jobs automatically select the Log tab (while preview/metadata browse keeps its workspace) and disable state-changing controls while keeping Cancel, Save Log, and read-only navigation available. Saved widget states are restored upon completion or failure.
- **Reliable control-event delivery:** High-volume `log`/`stage`/`progress` traffic uses a bounded activity queue (`maxsize` 5000) where stale updates may be dropped under backpressure. Control events (`done`/`error`/`version`) use a separate `queue.SimpleQueue` and are drained after activity events so completion/error state wins. `_handle_ui_event()` isolates per-event exceptions and reschedules `root.after(60, _drain_queue)` inside `finally` so Tk polling stays alive after callback errors.

---

## GUI tooltips and beginner guidance

- The GUI installs delayed hover tooltips recursively for buttons, checkboxes, radio buttons, entries, spinboxes, comboboxes, scales, tree views, notebooks, clickable labels, scrollbars, listboxes, and text widgets.
- Common high-impact controls have specific explanations; other controls receive a contextual fallback based on their widget type and containing LabelFrame.
- Notebook tab tooltips explain each workspace and nested Download section.
- Delta, saved Delta recipes, saved download recipes, and built-in quick presets have distinct preset-row explanations.
- **F1** / **Help → Quick Guide** provides concise task recipes for Story, CG, Character Still, Delta, and Manifest inspection.
- Tk Menu command rows are not child widgets and were not covered by the initial recursive installer. Help-menu command rows have explicit hover guidance through their menu-index binding.

---

## Multi-core worker policy

- Download concurrency and conversion/parsing concurrency are separate settings and resource pools.
- Download threads have an application cap of 12 (network I/O bound).
- Conversion/parse workers use separate Python processes for CPU-heavy Unity parsing/conversion.
- `available_cpu_count()` prefers `os.process_cpu_count()` when available, then OS affinity (including Windows process affinity via `GetProcessAffinityMask`), then `os.cpu_count()`.
- The default conversion count is CPU-aware: use all available CPUs for 1–2 CPU environments, otherwise reserve one CPU for desktop responsiveness, with a minimum of one and a maximum of **8**.
- `MAX_CONVERSION_WORKERS = 8` is an application safety cap, not a hardware limitation and not proof that only eight cores can be used. On a 16/24/32-core machine the application still caps conversion/parse processes at 8 until a measured stress-test justifies changing it.
- Settings migration upgrades the old hard-coded default of 2 to the CPU-aware default, but preserves a custom legacy worker count. Existing explicit settings are clamped to available CPU affinity and the app safety cap.
- Do not increase 8 based on core count alone. Measure peak RSS, throughput, UI responsiveness, cancellation latency, and UnityPy stability on representative bundles at 1/2/4/8 processes first.
- Tests cover CPU fallback, CPU-aware migration, preservation of a custom legacy count, and clamping to affinity/safety cap. CI must confirm Windows behavior of the affinity API and multiprocessing.
