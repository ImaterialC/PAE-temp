# Kyouka Asset Explorer — Technical Ledger

**Ledger revision:** 1.0.101  
**Application version:** `src/__init__.py` is authoritative.  
**Repository:** `ImaterialC/Kyouka-Asset-Explorer-Beta`

## Purpose

**Audience:** AI contributors and maintainers. This is a technical reference, not a beginner guide or active work queue. Load only the one subsystem specification relevant to the task; never read every ledger file by default.

This is the technical-specification index for AI agents and maintainers. Detailed specifications are split by subsystem so an agent can load only the information needed for its task.

The ledger records **current implementation contracts**: architecture, module boundaries, data structures, APIs, schema relationships, processing behavior, and test ownership. It is not a general project diary.

## Scope boundaries

- User intent and product direction belong in `PROJECT_BRIEF.md`.
- Implemented / partial / absent capability state belongs in `IMPLEMENTATION_STATUS.md`.
- Current adjudicated data-source evidence belongs in `docs/research/RESEARCH_SUMMARY_2026-12-04.md`; `RESEARCH_NOTES.md` is the short entry point. Raw notebooks and original agent reports belong in the dated research archive.
- Approved work, priorities, and exit criteria belong in `ROADMAP.md`. Deferred wishlists and old proposals do not belong in the active roadmap.
- Current bug disposition belongs in `docs/audits/ACTIVE_FINDINGS.md`; fixed defects and chronological PR decisions belong in `docs/history/ENGINEERING_HISTORY.md`.
- Current session recovery information belongs in `ACTIVE_AUDIT_HANDOFF.md`.

Do not add wishlists, speculative ideas, current bug backlogs, or narratives of old defects to this ledger. Keep historical material in the history archive and verify current behavior against source and tests.

## Subsystem index

| Task / subsystem | Read this specification |
| :--- | :--- |
| Application structure, entry points, runtime, and source map | [Architecture](docs/ledger/ARCHITECTURE.md) |
| CDN manifests, filters, presets, downloader, retries, and failure queue | [Download pipeline](docs/ledger/DOWNLOAD_PIPELINE.md) |
| Unity inspection, TypeTrees, TextAssets, Story, Spine, and Parser Validation Lab | [Unity pipeline](docs/ledger/UNITY_PIPELINE.md) |
| Master DB lifecycle, schema catalogue, table relationships, and translation corpus export | [Master DB](docs/ledger/MASTER_DB.md) |
| Unity inventory schema, provenance, and DB/CDN/Unity evidence | [Inventory and evidence](docs/ledger/INVENTORY_AND_EVIDENCE.md) |
| Delta Update, saved recipes, GUI guidance, and worker policy | [Delta and GUI workflows](docs/ledger/DELTA_AND_GUI.md) |
| Quality gates, test map, reuse boundaries, and licensing | [Quality and reuse](docs/ledger/QUALITY_AND_REUSE.md) |

## Read procedure

1. Read `AGENTS.md`, then `AI_INDEX.md`.
2. Use the task-routing table in `AI_INDEX.md`.
3. Open only the relevant subsystem document(s) above.
4. Inspect the current source and tests before making or changing an implementation claim.
5. Consult the history archive only when a regression, design decision, or historical PR matters.

Never load all subsystem documents or the history archive by default.
