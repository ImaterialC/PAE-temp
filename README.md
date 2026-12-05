# Kyouka Asset Explorer

**Version 1.0.101** · A desktop and command-line toolkit for discovering, downloading, inspecting, and extracting Princess Connect! Re:Dive assets.

Kyouka brings CDN manifests, Master DB metadata, and local Unity AssetBundle inspection into one workflow. It helps you find the files behind game content and examine them locally.

This is an independent community project. It is not affiliated with, endorsed by, or supported by Cygames.

## Get started

**Requirements:** Python 3.12 recommended. Install the packages listed in `requirements.txt`.

- **Windows desktop app:** run `run_gui.bat`.
- **Windows terminal:** run `run_cli.bat`.
- **Linux / macOS:** run `run_gui.sh`.
- **Manual install:** `python -m pip install -r requirements.txt`
- **Manual GUI launch:** `python kyouka_asset_explorer.py`
- **Manual CLI launch:** `python kyouka_asset_explorer.py --cli`
- **CLI help:** `python kyouka_asset_explorer.py --help`

## Typical workflow

1. Choose a Quick Target Preset or search the available CDN manifests.
2. Select **Preview Targets** and review the exact files and filters.
3. Select **Start Download** to acquire the chosen assets.
4. Inspect local Unity bundles and extract supported content.
5. Use Master DB Explorer and Unity inventory to research metadata and local asset evidence.

For guided help inside the application, press **F1** or open **Help → Quick Guide**.

Use **Delta Update** to compare changes between CDN manifest versions and the available Master DB state.

## Kyouka's place in the translation workflow

Kyouka is the **datamining stage**: after a game/CDN update, identify new or changed resources, preview and selectively download them, inspect/index them, and retain the original raw files. Text downloads remain raw; supported parsers may additionally emit readable text or JSON. Other resource types may be converted when supported. Parsed/converted files are derivatives and never replace the raw source.

The downstream responsibilities are separate:

1. [Misora-Editor](https://github.com/ImaterialC/Misora-Editor) is the dedicated Story editor. Kyouka discovers/acquires the current storydata resources; Misora handles subsequent Story editing.
2. [PriconneRe-TL](https://github.com/ImaterialC/PriconneRe-TL) is the downstream translator/runtime project using BepInEx and XUnity.AutoTranslator. The user's asset-swap plugin operates in that environment, where prepared assets are integrated for game use.

CAT/translation automation, Story editing, asset-swap application, and game deployment are not Kyouka features. Kyouka's output is reliable raw data, optional parser/conversion results, and provenance for the downstream workflow.

## What it supports

- CDN manifest discovery and filtered downloads.
- AssetBundle and raw Master Data CDB/.sig downloads with manifest size/MD5 verification and SHA-256 provenance, plus read-only Coneshell V3 (`0003.cdb`) inspection/extraction via CLI (`--inspect-cdb`) and Parser Lab.
- Local Unity object inspection and supported extraction.
- Master DB search (with English/Romaji/variant alias resolution and `--resolve-alias`), Unit browsing, and translation-oriented exports.
- Local Unity inventory and DB/CDN/Unity evidence correlation.
- Separate CDN pool-token, manifest MD5, and local Unity file MD5/SHA-256 provenance.
- Manifest-scoped Skill icon candidates derived from `skill_data.icon_type`.
- Story ID CDN candidates scoped to storydata2_assetmanifest.
- Story, Spine, and optional audio/video conversion tools.
- GUI guidance and command-line workflows.

Unity AssetBundle inspection requires UnityPy. Audio/video conversion requires the corresponding external tools. Raw downloads remain available without UnityPy.

## Documentation and research

- [AI context index](AI_INDEX.md)
- [Current implementation status](IMPLEMENTATION_STATUS.md)
- [Active research register](docs/research/RESEARCH_SUMMARY_2026-12-04.md)
- [Approved roadmap](ROADMAP.md)
- [Active audit findings](docs/audits/ACTIVE_FINDINGS.md)
- [Audit archive index](docs/audits/README.md)

## Important boundaries

For the current Master DB CDB / Coneshell research gate, AI contributors must start with [CDB_PHASE_B_STATUS.md](CDB_PHASE_B_STATUS.md). It records the current evidence, the independent raw-acquisition milestone, unresolved reader gates, and the explicit boundary that no CDB reader is integrated into Kyouka.

Kyouka is currently a discovery, datamining, download, inspection, indexing, and extraction tool. Raw Master Data CDB/.sig acquisition is a datamining operation only; Parser Lab still reports these formats as unsupported. **CDB decryption, SQLite extraction, generic asset replacement/repacking, and Master DB CDB rebuilding are not implemented.** Finding a matching filename or ID does not prove that a bundle contains the target text.

## Project and license

Source code is distributed under the MIT License; see [LICENSE](LICENSE). Game files, third-party artwork, and external tools may have separate ownership and licensing terms.

For development and AI-agent documentation, start with [AGENTS.md](AGENTS.md) and [AI_INDEX.md](AI_INDEX.md). The technical ledger is an AI/maintainer reference, split by subsystem; it should not be read in full for ordinary use.


**Story acceptance fixtures are external:** set `KYOUKA_STORY_SAMPLE_DIR` to a local sample directory, or keep `Kyouka-Reference/sample/` as a sibling repository. Beta does not commit raw game `.unity3d` fixture binaries; acceptance tests inspect external bytes read-only and verify digests before and after parsing.