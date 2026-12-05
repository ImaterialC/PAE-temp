#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
src/alias_catalog.py
====================
Stage 1 Synonym, Alias, and Romaji Resolution Catalog for Kyouka Asset Explorer.

Provides three deterministic, stdlib-only resolution layers:
1. Dynamic Kana -> Romaji normalization over live ``unit_data`` rows
   (from ``master.db``, synthetic unit lists, or decoded ``0003.cdb`` SQLite).
2. Curated packaged character/variant aliases (``config/aliases.json``) plus
   optional user overrides (``runtime_state_path("user_aliases.json")``).
3. Feature, category, and developer-codename synonyms bridging ``src/glossary.py``
   to Master DB tables and CDN prefixes.

All SQLite inspection in this module is strictly read-only. User alias storage
uses bounded schema validation, cross-process locking, atomic replacement, and
never overwrites malformed user JSON files.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import threading
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence
from urllib.parse import quote

from .config import APP_ROOT, runtime_state_path
from .glossary import ASSET_GLOSSARY, MANIFEST_HINTS
from .mdb import MDB

SCHEMA_VERSION = 1
DEFAULT_ALIASES_PATH = APP_ROOT / "config" / "aliases.json"

MAX_ALIAS_EXPANSIONS = 4
MAX_RESOLVED_UNIT_IDS = 12
MAX_CANDIDATES = 16
MAX_USER_TARGETS = 500
MAX_ALIASES_PER_TARGET = 50
MAX_ALIAS_LENGTH = 80
MAX_QUERY_LENGTH = 256
MAX_USER_ALIAS_FILE_BYTES = 256 * 1024  # 256 KiB
MIN_ASCII_ALIAS_LENGTH = 3
MAX_SQLITE_PROGRESS_TICKS = 500_000

_USER_ALIAS_LOCK = threading.RLock()

# SHA-256 digests of immutable early-game (unit_id, kana) pairs used only to
# detect the kana column inside obfuscated v1_<hash> unit_data tables from
# decoded Coneshell V3 0003.cdb databases without storing raw dialogue/names.
_UNIT_DATA_KANA_ANCHORS: tuple[tuple[int, str], ...] = (
    (100101, "dd907d4bd03716cff8c3bd166fe20eb56dd6b955e833fbda53f984d10d25d031"),
    (100201, "eff27386a5dfaf0260164a49e9649b6b2d60a0838853da36ecb1895157c2d1d4"),
    (100301, "751f413e39d904b8887a1512b74c1c723be71cb2fa5513d457e682e5dae9615a"),
)

_JAPANESE_CHAR_RE = re.compile(
    r"[\u3040-\u309f\u30a0-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff66-\uff9f]"
)
_TRAILING_VARIANT_RE = re.compile(r"[（(]([^（）()]+)[）)]\s*$")
_TOKEN_SPLIT_RE = re.compile(r"[\s._\-:()（）\[\]{}]+")

_MACRON_TRANSLATION = str.maketrans({
    "ā": "a",
    "ī": "i",
    "ū": "u",
    "ē": "e",
    "ō": "o",
})

_ROMAJI_KUNREI_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("cch", "tch"),
    ("dzu", "zu"),
    ("zya", "ja"),
    ("zyu", "ju"),
    ("zyo", "jo"),
    ("jya", "ja"),
    ("jyu", "ju"),
    ("jyo", "jo"),
    ("sya", "sha"),
    ("syu", "shu"),
    ("syo", "sho"),
    ("tya", "cha"),
    ("tyu", "chu"),
    ("tyo", "cho"),
    ("si", "shi"),
    ("ti", "chi"),
    ("tu", "tsu"),
    ("hu", "fu"),
    ("zi", "ji"),
    ("di", "ji"),
    ("du", "zu"),
    ("mb", "nb"),
    ("mp", "np"),
    ("mm", "nm"),
    ("ou", "o"),
    ("ei", "e"),
)

# Hiragana digraphs (two-character sequences) mapped to Hepburn Romaji.
_DIGRAPH_MAP: dict[str, str] = {
    "きゃ": "kya", "きゅ": "kyu", "きょ": "kyo",
    "しゃ": "sha", "しゅ": "shu", "しょ": "sho",
    "ちゃ": "cha", "ちゅ": "chu", "ちょ": "cho",
    "にゃ": "nya", "にゅ": "nyu", "にょ": "nyo",
    "ひゃ": "hya", "ひゅ": "hyu", "ひょ": "hyo",
    "みゃ": "mya", "みゅ": "myu", "みょ": "myo",
    "りゃ": "rya", "りゅ": "ryu", "りょ": "ryo",
    "ぎゃ": "gya", "ぎゅ": "gyu", "ぎょ": "gyo",
    "じゃ": "ja",  "じゅ": "ju",  "じょ": "jo",
    "ぢゃ": "ja",  "ぢゅ": "ju",  "ぢょ": "jo",
    "びゃ": "bya", "びゅ": "byu", "びょ": "byo",
    "ぴゃ": "pya", "ぴゅ": "pyu", "ぴょ": "pyo",
    # Extended loanword / Katakana combinations
    "ふぁ": "fa",  "ふぃ": "fi",  "ふぇ": "fe",  "ふぉ": "fo",  "ふゅ": "fyu",
    "ゔぁ": "va",  "ゔぃ": "vi",  "ゔぇ": "ve",  "ゔぉ": "vo",  "ゔゅ": "vyu",
    "うぃ": "wi",  "うぇ": "we",  "うぉ": "wo",
    "てぃ": "ti",  "でぃ": "di",  "てゅ": "tyu", "でゅ": "dyu",
    "とぅ": "tu",  "どぅ": "du",
    "しぇ": "she", "じぇ": "je",  "ちぇ": "che",
    "つぁ": "tsa", "つぃ": "tsi", "つぇ": "tse", "つぉ": "tso",
    "くぁ": "kwa", "くぃ": "kwi", "くぇ": "kwe", "くぉ": "kwo",
    "ぐぁ": "gwa",
    "いぇ": "ye",  "きぇ": "kye", "びぇ": "bye", "ぴぇ": "pye",
}

_MONOGRAPH_MAP: dict[str, str] = {
    "あ": "a",  "い": "i",   "う": "u",   "え": "e",  "お": "o",
    "ぁ": "a",  "ぃ": "i",   "ぅ": "u",   "ぇ": "e",  "ぉ": "o",
    "か": "ka", "き": "ki",  "く": "ku",  "け": "ke", "こ": "ko",
    "が": "ga", "ぎ": "gi",  "ぐ": "gu",  "げ": "ge", "ご": "go",
    "さ": "sa", "し": "shi", "す": "su",  "せ": "se", "そ": "so",
    "ざ": "za", "じ": "ji",  "ず": "zu",  "ぜ": "ze", "ぞ": "zo",
    "た": "ta", "ち": "chi", "つ": "tsu", "て": "te", "と": "to",
    "だ": "da", "ぢ": "ji",  "づ": "zu",  "で": "de", "ど": "do",
    "な": "na", "に": "ni",  "ぬ": "nu",  "ね": "ne", "の": "no",
    "は": "ha", "ひ": "hi",  "ふ": "fu",  "へ": "he", "ほ": "ho",
    "ば": "ba", "び": "bi",  "ぶ": "bu",  "べ": "be", "ぼ": "bo",
    "ぱ": "pa", "ぴ": "pi",  "ぷ": "pu",  "ぺ": "pe", "ぽ": "po",
    "ま": "ma", "み": "mi",  "む": "mu",  "め": "me", "も": "mo",
    "や": "ya", "ゆ": "yu",  "よ": "yo",
    "ゃ": "ya", "ゅ": "yu",  "ょ": "yo",
    "ら": "ra", "り": "ri",  "る": "ru",  "れ": "re", "ろ": "ro",
    "わ": "wa", "ゐ": "wi",  "ゑ": "we",  "を": "wo", "ゎ": "wa",
    "ん": "n",  "ゔ": "vu",
    "ヵ": "ka", "ヶ": "ke",
}

_ASCII_CONSONANTS = frozenset("bcdfghjklmnpqrstvwxyz")
_ASCII_VOWELS = frozenset("aiueo")

# Compact emergency fallback if config/aliases.json is missing on a misconfigured install.
_BUILTIN_FALLBACK_CATALOG: dict[str, Any] = {
    "schema_version": SCHEMA_VERSION,
    "characters": {
        "ペコリーヌ": ["pecorine", "peco"],
        "キャル": ["karyl", "kyaru", "cal"],
        "コッコロ": ["kokkoro", "kokoro"],
        "キョウカ": ["kyouka", "kyoka"],
        "ユイ": ["yui"],
        "クリスティーナ": ["christina", "chris"],
        "ネネカ": ["neneka"],
        "アメス": ["ames", "amisu", "ameth", "fio"],
        "アン": ["an", "anne"],
    },
    "variants": {
        "サマー": ["summer", "swimsuit", "s.", "s"],
        "ニューイヤー": ["new year", "newyear", "ny.", "ny"],
        "プリンセス": ["princess", "prifes", "p.", "p"],
        "ハロウィン": ["halloween", "hw.", "hw"],
        "クリスマス": ["christmas", "xmas.", "xmas"],
        "バレンタイン": ["valentine", "v.", "v"],
        "オーエド": ["ooedo", "oedo", "o.", "o"],
        "ワンダー": ["wonderland", "wonder", "w.", "w"],
        "★6": ["star6", "6*", "6star"],
    },
    "features": {
        "homescreen": {
            "aliases": ["homescreen", "lobby", "mypage"],
            "terms": ["unit_comments", "mypage"],
            "tables": ["unit_comments"],
            "categories": ["Homescreen dialogue"],
            "cdn_prefixes": ["vo_cmn_", "a/mypage"],
            "glossary_codes": ["mypage"],
        },
        "guildhouse": {
            "aliases": ["guildhouse", "dorm", "room", "chibi"],
            "terms": ["room_unit_comments", "room_unit_comment", "room"],
            "tables": ["room_unit_comments", "room_unit_comment"],
            "categories": ["Guildhouse chibi chirps"],
            "cdn_prefixes": ["vo_room_", "a/room"],
            "glossary_codes": ["room"],
        },
        "monster": {
            "aliases": ["monster", "enemy", "boss"],
            "terms": ["unit_enemy_data", "enemy_comment_override"],
            "tables": ["unit_enemy_data", "enemy_comment_override"],
            "categories": ["Monster descriptions"],
            "cdn_prefixes": [],
            "glossary_codes": ["unit_enemy", "enemy_parameter"],
        },
        "skill": {
            "aliases": ["skill", "ub", "union burst"],
            "terms": ["skill_data", "skill_action", "unit_skill_data"],
            "tables": ["skill_data", "skill_action", "unit_skill_data", "unit_skill_data_rf"],
            "categories": ["Unit skills"],
            "cdn_prefixes": ["icon_skill_"],
            "glossary_codes": [],
        },
        "event": {
            "aliases": ["event", "hatsune"],
            "terms": ["hatsune", "event_story_detail", "seven_story_data"],
            "tables": ["event_story_detail", "seven_story_data", "event_navi_comment", "seven_navi_comment"],
            "categories": ["Story metadata"],
            "cdn_prefixes": ["hatsune", "a/hatsune"],
            "glossary_codes": ["hatsune"],
        },
        "side_story": {
            "aliases": ["side story", "shiori"],
            "terms": ["shiori", "event_story_detail", "seven_story_data"],
            "tables": ["event_story_detail", "seven_story_data"],
            "categories": ["Story metadata"],
            "cdn_prefixes": ["shiori", "a/shiori"],
            "glossary_codes": ["shiori"],
        },
        "subtitle": {
            "aliases": ["subtitle", "anime"],
            "terms": ["storydata_movie_", "movie_subtitle"],
            "tables": ["story_detail"],
            "categories": ["Story metadata"],
            "cdn_prefixes": ["storydata_movie_", "m/"],
            "glossary_codes": ["movie_subtitle", "m/"],
        },
    },
}


class AliasStoreError(ValueError):
    """Raised when reading/writing user_aliases.json encounters invalid or corrupt state."""


@dataclass(frozen=True)
class UnitAliasRecord:
    """Normalized read-only unit entry used for Layer 1 dynamic Romaji resolution."""

    unit_id: int
    unit_name: str = ""
    unit_name_jp: str = ""
    kana: str = ""


@dataclass(frozen=True)
class AliasUnitCandidate:
    """Single unit_data candidate matched during alias resolution."""

    unit_id: int
    unit_name: str = ""
    unit_name_jp: str = ""
    kana: str = ""
    match_source: str = ""


@dataclass(frozen=True)
class FeatureAliasSpec:
    """Curated Layer 3 feature/table/CDN synonym specification."""

    key: str
    aliases: tuple[str, ...]
    terms: tuple[str, ...]
    tables: tuple[str, ...]
    categories: tuple[str, ...]
    cdn_prefixes: tuple[str, ...]
    glossary_codes: tuple[str, ...]


@dataclass(frozen=True)
class AliasResolution:
    """Structured metadata returned by ``AliasCatalog.resolve``."""

    original_query: str
    normalized_query: str
    matched_aliases: tuple[str, ...] = ()
    expanded_terms: tuple[str, ...] = ()
    resolved_unit_ids: tuple[int, ...] = ()
    candidates: tuple[AliasUnitCandidate, ...] = ()
    suggested_tables: tuple[str, ...] = ()
    suggested_categories: tuple[str, ...] = ()
    cdn_prefixes: tuple[str, ...] = ()
    glossary_hints: tuple[str, ...] = ()
    variant_terms: tuple[str, ...] = ()
    rarity_hint: int | None = None
    ambiguous: bool = False
    blocked_reason: str = ""
    warnings: tuple[str, ...] = ()
    summary_note: str = ""

    @property
    def has_expansion(self) -> bool:
        return bool(
            self.expanded_terms
            or self.resolved_unit_ids
            or self.suggested_tables
        )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["has_expansion"] = self.has_expansion
        payload["matched_aliases"] = list(self.matched_aliases)
        payload["expanded_terms"] = list(self.expanded_terms)
        payload["resolved_unit_ids"] = list(self.resolved_unit_ids)
        payload["candidates"] = [asdict(item) for item in self.candidates]
        payload["suggested_tables"] = list(self.suggested_tables)
        payload["suggested_categories"] = list(self.suggested_categories)
        payload["cdn_prefixes"] = list(self.cdn_prefixes)
        payload["glossary_hints"] = list(self.glossary_hints)
        payload["variant_terms"] = list(self.variant_terms)
        payload["warnings"] = list(self.warnings)
        return payload


def _katakana_to_hiragana(text: str) -> str:
    chars: list[str] = []
    for ch in text:
        code = ord(ch)
        if 0x30A1 <= code <= 0x30F6:
            chars.append(chr(code - 0x60))
        elif code == 0x30FD:
            chars.append("\u309d")
        elif code == 0x30FE:
            chars.append("\u309e")
        else:
            chars.append(ch)
    return "".join(chars)


def _transliterate_hiragana(text: str) -> str:
    """Transliterate NFKC-normalized Hiragana text into clean Hepburn Romaji."""
    out: list[str] = []
    length = len(text)
    index = 0
    while index < length:
        ch = text[index]
        if ch == "っ":
            next_syllable = ""
            if index + 2 < length and text[index + 1 : index + 3] in _DIGRAPH_MAP:
                next_syllable = _DIGRAPH_MAP[text[index + 1 : index + 3]]
            elif index + 1 < length and text[index + 1] in _MONOGRAPH_MAP:
                next_syllable = _MONOGRAPH_MAP[text[index + 1]]
            if next_syllable and next_syllable[0] in _ASCII_CONSONANTS:
                if next_syllable.startswith("ch"):
                    out.append("t")
                else:
                    out.append(next_syllable[0])
            index += 1
            continue

        if ch == "ー":
            if out:
                prev_tail = out[-1][-1:]
                if prev_tail in _ASCII_VOWELS:
                    out.append(prev_tail)
            index += 1
            continue

        if index + 1 < length:
            pair = text[index : index + 2]
            if pair in _DIGRAPH_MAP:
                out.append(_DIGRAPH_MAP[pair])
                index += 2
                continue

        if ch in _MONOGRAPH_MAP:
            out.append(_MONOGRAPH_MAP[ch])
            index += 1
            continue

        out.append(ch)
        index += 1

    return "".join(out)


def kana_to_romaji(text: str) -> str:
    """Convert Katakana/Hiragana (including half-width) to lowercase Hepburn Romaji.

    Full-width ASCII/punctuation is NFKC-normalized before transliteration.
    """
    nfkc = unicodedata.normalize("NFKC", str(text or ""))
    hiragana = _katakana_to_hiragana(nfkc)
    return _transliterate_hiragana(hiragana).lower()


def _fold_romaji_variants(romaji: str) -> str:
    """Canonicalize macrons, Kunrei/Hepburn, syllabic n, and long-vowel variants."""
    folded = unicodedata.normalize("NFKC", str(romaji or "")).lower()
    # Fold macrons before stripping non-ASCII characters (e.g. "kyōka" -> "kyoka").
    folded = folded.translate(_MACRON_TRANSLATION)
    # Strip punctuation/spaces/apostrophes/parentheses while preserving ASCII letters/digits.
    folded = re.sub(r"[^a-z0-9]+", "", folded)
    if not folded:
        return ""
    for src_seq, dst_seq in _ROMAJI_KUNREI_REPLACEMENTS:
        folded = folded.replace(src_seq, dst_seq)
    # Collapse standard Japanese long vowels (aa/ii/uu/ee/oo -> single).
    folded = re.sub(r"([aiueo])\1+", r"\1", folded)
    return folded


def normalize_romaji(text: str) -> str:
    """Normalize Kana or Latin/Romaji input into a canonical ASCII lookup key.

    Handles full-width/half-width NFKC conversion, Hiragana/Katakana digraphs,
    geminate ``ッ``/``っ``, long vowel ``ー``, ``ン``/``ん``, and Kunrei/Hepburn +
    long-vowel equivalences (``ou``/``oo``/``o``, ``uu``/``u``, ``shi``/``si``,
    ``chi``/``ti``, ``tsu``/``tu``, ``fu``/``hu``, ``ji``/``zi``).
    """
    hepburn = kana_to_romaji(text)
    return _fold_romaji_variants(hepburn)


def _normalize_ascii_phrase(text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", str(text or "")).casefold().strip()
    return re.sub(r"\s+", " ", nfkc)


def _compact_ascii_key(text: str) -> str:
    nfkc = (
        unicodedata.normalize("NFKC", str(text or ""))
        .casefold()
        .translate(_MACRON_TRANSLATION)
    )
    return re.sub(r"[^a-z0-9*]+", "", nfkc)


def _is_pure_kana(text: str) -> bool:
    if not text:
        return False
    for ch in text:
        if ch.isspace() or ch in "ー・･":
            continue
        code = ord(ch)
        if not (0x3040 <= code <= 0x309F or 0x30A0 <= code <= 0x30FF):
            return False
    return True


def _strip_variant_suffix(name: str) -> tuple[str, str]:
    cleaned = unicodedata.normalize("NFKC", str(name or "")).strip()
    if not cleaned:
        return "", ""
    match = _TRAILING_VARIANT_RE.search(cleaned)
    if not match:
        return cleaned, ""
    base = cleaned[: match.start()].strip()
    variant = match.group(1).strip()
    return (base or cleaned), variant


def _contains_japanese(text: str) -> bool:
    return bool(_JAPANESE_CHAR_RE.search(text or ""))


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _sqlite_ro_uri(path: Path) -> str:
    resolved = path.expanduser().resolve()
    quoted = quote(resolved.as_posix(), safe="/:")
    return f"file:{quoted}?mode=ro&immutable=1"


def _default_user_aliases_path() -> Path:
    return runtime_state_path("user_aliases.json")


@contextmanager
def _user_alias_transaction_lock(path: Path) -> Iterator[None]:
    """Serialize user_aliases.json read/modify/write transactions across processes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f"{path.name}.lock")
    with _USER_ALIAS_LOCK:
        with lock_path.open("a+b") as lock_file:
            if os.name == "nt":
                import msvcrt

                lock_file.seek(0)
                while True:
                    try:
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        time.sleep(0.05)
                try:
                    yield
                finally:
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _normalize_str_list(raw: Any, *, max_items: int, max_len: int) -> list[str]:
    if not isinstance(raw, list):
        raise AliasStoreError("Alias list must be a JSON array of strings.")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw[:max_items]:
        if not isinstance(item, str):
            raise AliasStoreError("Alias entries must be strings.")
        val = unicodedata.normalize("NFKC", item).strip()
        if not val or len(val) > max_len:
            continue
        key = val.casefold()
        if key not in seen:
            seen.add(key)
            cleaned.append(val)
    return cleaned


def _validate_catalog_payload(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise AliasStoreError("Alias JSON root must be an object.")
    version = raw.get("schema_version")
    if version != SCHEMA_VERSION:
        raise AliasStoreError(
            f"Unsupported alias schema_version {version!r}; expected {SCHEMA_VERSION}."
        )

    characters: dict[str, list[str]] = {}
    raw_chars = raw.get("characters", {})
    if not isinstance(raw_chars, dict):
        raise AliasStoreError("'characters' must be an object mapping canonical names to alias arrays.")
    for idx, (target, aliases) in enumerate(raw_chars.items()):
        if idx >= MAX_USER_TARGETS:
            break
        key = unicodedata.normalize("NFKC", str(target or "")).strip()
        if not key or len(key) > MAX_ALIAS_LENGTH:
            continue
        cleaned = _normalize_str_list(
            aliases, max_items=MAX_ALIASES_PER_TARGET, max_len=MAX_ALIAS_LENGTH
        )
        if cleaned:
            characters[key] = cleaned

    variants: dict[str, list[str]] = {}
    raw_variants = raw.get("variants", {})
    if not isinstance(raw_variants, dict):
        raise AliasStoreError("'variants' must be an object mapping variant terms to alias arrays.")
    for idx, (target, aliases) in enumerate(raw_variants.items()):
        if idx >= MAX_USER_TARGETS:
            break
        key = unicodedata.normalize("NFKC", str(target or "")).strip()
        if not key or len(key) > MAX_ALIAS_LENGTH:
            continue
        cleaned = _normalize_str_list(
            aliases, max_items=MAX_ALIASES_PER_TARGET, max_len=MAX_ALIAS_LENGTH
        )
        if cleaned:
            variants[key] = cleaned

    features: dict[str, dict[str, list[str]]] = {}
    raw_features = raw.get("features", {})
    if not isinstance(raw_features, dict):
        raise AliasStoreError("'features' must be an object.")
    for idx, (feat_key, spec) in enumerate(raw_features.items()):
        if idx >= MAX_USER_TARGETS:
            break
        fkey = unicodedata.normalize("NFKC", str(feat_key or "")).strip()
        if not fkey or len(fkey) > MAX_ALIAS_LENGTH or not isinstance(spec, dict):
            raise AliasStoreError(f"Feature entry {feat_key!r} must be an object.")
        features[fkey] = {
            "aliases": _normalize_str_list(spec.get("aliases", []), max_items=MAX_ALIASES_PER_TARGET, max_len=MAX_ALIAS_LENGTH),
            "terms": _normalize_str_list(spec.get("terms", []), max_items=MAX_ALIASES_PER_TARGET, max_len=MAX_ALIAS_LENGTH),
            "tables": _normalize_str_list(spec.get("tables", []), max_items=MAX_ALIASES_PER_TARGET, max_len=MAX_ALIAS_LENGTH),
            "categories": _normalize_str_list(spec.get("categories", []), max_items=MAX_ALIASES_PER_TARGET, max_len=MAX_ALIAS_LENGTH),
            "cdn_prefixes": _normalize_str_list(spec.get("cdn_prefixes", []), max_items=MAX_ALIASES_PER_TARGET, max_len=MAX_ALIAS_LENGTH),
            "glossary_codes": _normalize_str_list(spec.get("glossary_codes", []), max_items=MAX_ALIASES_PER_TARGET, max_len=MAX_ALIAS_LENGTH),
        }

    return {
        "schema_version": SCHEMA_VERSION,
        "characters": characters,
        "variants": variants,
        "features": features,
    }


def _read_user_aliases_with_status(
    path: Path,
) -> tuple[dict[str, Any] | None, str | None]:
    """Read and validate user_aliases.json without mutating malformed files."""
    if not path.exists():
        return None, None
    try:
        st = path.lstat()
    except OSError as exc:
        return None, f"Could not stat user aliases file {path.name}: {exc}"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None, f"Ignoring non-regular user aliases file {path.name}."
    if st.st_size > MAX_USER_ALIAS_FILE_BYTES:
        return None, (
            f"Ignoring oversized user aliases file {path.name} "
            f"({st.st_size} bytes > {MAX_USER_ALIAS_FILE_BYTES})."
        )
    try:
        raw_text = path.read_text(encoding="utf-8")
        raw_obj = json.loads(raw_text)
        validated = _validate_catalog_payload(raw_obj)
        return validated, None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, AliasStoreError) as exc:
        return None, f"Malformed user aliases file {path.name}; using packaged defaults ({exc})."


def load_user_aliases(path: Path | str | None = None) -> tuple[dict[str, Any], str | None]:
    """Load validated user aliases, degrading read-only with a warning on corruption."""
    target = Path(path) if path is not None else _default_user_aliases_path()
    with _USER_ALIAS_LOCK:
        payload, warning = _read_user_aliases_with_status(target)
        if payload is None:
            return {
                "schema_version": SCHEMA_VERSION,
                "characters": {},
                "variants": {},
                "features": {},
            }, warning
        return payload, None


def ensure_user_aliases_template(
    path: Path | str | None = None,
) -> tuple[Path, bool, str | None]:
    """Create a clean schema_version=1 user_aliases.json if missing; never overwrite existing files.

    Returns ``(target_path, created, warning)`` where ``warning`` is non-None when
    an existing file is malformed or cannot be validated.
    """
    target = Path(path) if path is not None else _default_user_aliases_path()
    with _user_alias_transaction_lock(target):
        if not target.exists():
            template = {
                "schema_version": SCHEMA_VERSION,
                "characters": {},
                "variants": {},
                "features": {},
            }
            _write_json_atomic(target, template)
            return target, True, None
        _payload, warning = _read_user_aliases_with_status(target)
        return target, False, warning


def _backup_corrupt_user_file(path: Path) -> Path | None:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = path.with_name(f"{path.name}.corrupt.{timestamp}.bak")
    try:
        backup.write_bytes(path.read_bytes())
        return backup
    except OSError:
        return None


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def save_user_alias_character(
    canonical_name: str,
    aliases: Sequence[str],
    *,
    path: Path | str | None = None,
) -> dict[str, Any]:
    """Atomically upsert one character alias mapping under cross-process lock.

    If an existing ``user_aliases.json`` is corrupt, preserves/backs up the file
    and raises ``AliasStoreError`` instead of overwriting it.
    """
    clean_name = unicodedata.normalize("NFKC", str(canonical_name or "")).strip()
    if not clean_name or len(clean_name) > MAX_ALIAS_LENGTH:
        raise AliasStoreError("Canonical character name must be 1-80 characters.")
    clean_aliases = _normalize_str_list(
        list(aliases), max_items=MAX_ALIASES_PER_TARGET, max_len=MAX_ALIAS_LENGTH
    )
    if not clean_aliases:
        raise AliasStoreError("At least one non-empty alias is required.")

    target = Path(path) if path is not None else _default_user_aliases_path()
    with _user_alias_transaction_lock(target):
        existing, warning = _read_user_aliases_with_status(target)
        if warning is not None:
            backup = _backup_corrupt_user_file(target)
            backup_note = f" Backup preserved at {backup}." if backup is not None else ""
            raise AliasStoreError(
                f"Refusing to overwrite corrupt {target.name}: {warning}{backup_note}"
            )
        payload = existing or {
            "schema_version": SCHEMA_VERSION,
            "characters": {},
            "variants": {},
            "features": {},
        }
        chars = dict(payload.get("characters", {}))
        if clean_name not in chars and len(chars) >= MAX_USER_TARGETS:
            raise AliasStoreError(f"User character alias limit ({MAX_USER_TARGETS}) reached.")
        chars[clean_name] = clean_aliases
        payload["characters"] = chars
        validated = _validate_catalog_payload(payload)
        _write_json_atomic(target, validated)
        return validated


def delete_user_alias_character(
    canonical_name: str,
    *,
    path: Path | str | None = None,
) -> bool:
    """Atomically delete one character alias entry under cross-process lock."""
    clean_name = unicodedata.normalize("NFKC", str(canonical_name or "")).strip()
    target = Path(path) if path is not None else _default_user_aliases_path()
    with _user_alias_transaction_lock(target):
        if not target.exists():
            return False
        existing, warning = _read_user_aliases_with_status(target)
        if warning is not None or existing is None:
            backup = _backup_corrupt_user_file(target)
            backup_note = f" Backup preserved at {backup}." if backup is not None else ""
            raise AliasStoreError(
                f"Refusing to mutate corrupt {target.name}: {warning or 'unreadable'}.{backup_note}"
            )
        chars = dict(existing.get("characters", {}))
        if clean_name not in chars:
            return False
        del chars[clean_name]
        existing["characters"] = chars
        validated = _validate_catalog_payload(existing)
        _write_json_atomic(target, validated)
        return True


def _coerce_unit_record(item: UnitAliasRecord | Mapping[str, Any] | Sequence[Any]) -> UnitAliasRecord | None:
    if isinstance(item, UnitAliasRecord):
        return item if item.unit_id > 0 else None
    if isinstance(item, Mapping):
        try:
            uid = int(item.get("unit_id") or 0)
        except (TypeError, ValueError, OverflowError):
            return None
        if uid <= 0:
            return None
        return UnitAliasRecord(
            unit_id=uid,
            unit_name=str(item.get("unit_name") or "").strip(),
            unit_name_jp=str(item.get("unit_name_jp") or "").strip(),
            kana=str(item.get("kana") or "").strip(),
        )
    if isinstance(item, (tuple, list)) and len(item) >= 2:
        try:
            uid = int(item[0] or 0)
        except (TypeError, ValueError, OverflowError):
            return None
        if uid <= 0:
            return None
        if len(item) == 2:
            return UnitAliasRecord(unit_id=uid, unit_name=str(item[1] or "").strip())
        if len(item) == 3:
            return UnitAliasRecord(
                unit_id=uid,
                unit_name=str(item[1] or "").strip(),
                kana=str(item[2] or "").strip(),
            )
        return UnitAliasRecord(
            unit_id=uid,
            unit_name=str(item[1] or "").strip(),
            unit_name_jp=str(item[2] or "").strip(),
            kana=str(item[3] or "").strip(),
        )
    return None


def load_units_from_mdb(database: MDB, *, limit: int = 5000) -> list[UnitAliasRecord]:
    """Read ``unit_data`` rows safely from an open read-only ``MDB`` handle."""
    tables = {
        str(row[0])
        for row in database.fetchall(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    if "unit_data" not in tables:
        return []
    columns = {
        str(row[1])
        for row in database.fetchall('PRAGMA table_info("unit_data")')
    }
    if "unit_id" not in columns:
        return []
    selected = [
        col for col in ("unit_id", "unit_name", "unit_name_jp", "kana")
        if col in columns
    ]
    rows = database.fetchall(
        "SELECT "
        + ", ".join(_quote_ident(col) for col in selected)
        + ' FROM "unit_data" WHERE "unit_id" IS NOT NULL AND "unit_id" > 0 '
        + 'ORDER BY "unit_id" ASC LIMIT ?',
        (max(1, min(int(limit), 20000)),),
    )
    records: list[UnitAliasRecord] = []
    seen: set[int] = set()
    for row in rows:
        mapping = {selected[idx]: row[idx] for idx in range(len(selected))}
        rec = _coerce_unit_record(mapping)
        if rec is None or rec.unit_id in seen:
            continue
        seen.add(rec.unit_id)
        records.append(rec)
    return records


def _detect_obfuscated_kana_column(
    cursor: sqlite3.Cursor,
    table_name: str,
    unit_id_col: str,
    text_cols: Sequence[str],
) -> str | None:
    anchor_map = dict(_UNIT_DATA_KANA_ANCHORS)
    anchor_keys = tuple(anchor_map.keys())
    placeholders = ", ".join("?" for _ in anchor_keys)
    select_cols = ", ".join(_quote_ident(col) for col in (unit_id_col, *text_cols))
    rows = cursor.execute(
        f"SELECT {select_cols} FROM {_quote_ident(table_name)} "
        f"WHERE {_quote_ident(unit_id_col)} IN ({placeholders})",
        anchor_keys,
    ).fetchall()
    hits_by_col: dict[str, set[int]] = {col: set() for col in text_cols}
    for row in rows:
        uid = row[0]
        if isinstance(uid, bool) or not isinstance(uid, int):
            continue
        expected = anchor_map.get(uid)
        if expected is None:
            continue
        for idx, col in enumerate(text_cols, start=1):
            val = row[idx]
            if isinstance(val, str):
                digest = hashlib.sha256(f"{uid}|{val}".encode("utf-8")).hexdigest()
                if digest == expected:
                    hits_by_col[col].add(uid)
    winners = [col for col, hits in hits_by_col.items() if len(hits) >= 2]
    return winners[0] if len(winners) == 1 else None


def load_units_from_sqlite(
    sqlite_path: Path | str,
    *,
    limit: int = 5000,
) -> list[UnitAliasRecord]:
    """Load ``unit_data`` rows read-only from either ``master.db`` or decoded ``0003.cdb``.

    Opens SQLite strictly via ``?mode=ro&immutable=1`` with ``PRAGMA query_only = ON``
    and a bounded VM progress handler.
    """
    path = Path(sqlite_path).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"SQLite file not found: {path}")
    st = path.lstat()
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ValueError("Database path must be a regular non-symlink file.")

    ticks = 0

    def _progress() -> int:
        nonlocal ticks
        ticks += 1
        return 1 if ticks > MAX_SQLITE_PROGRESS_TICKS else 0

    conn = sqlite3.connect(_sqlite_ro_uri(path), uri=True)
    try:
        conn.set_progress_handler(_progress, 1_000)
        conn.execute("PRAGMA query_only = ON")
        cursor = conn.cursor()
        tables = {
            str(row[0])
            for row in cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        capped_limit = max(1, min(int(limit), 20000))

        if "unit_data" in tables:
            pragma = cursor.execute('PRAGMA table_info("unit_data")').fetchall()
            cols = {str(r[1]) for r in pragma}
            if "unit_id" not in cols:
                return []
            selected = [c for c in ("unit_id", "unit_name", "unit_name_jp", "kana") if c in cols]
            rows = cursor.execute(
                "SELECT "
                + ", ".join(_quote_ident(c) for c in selected)
                + ' FROM "unit_data" WHERE "unit_id" IS NOT NULL AND "unit_id" > 0 '
                + 'ORDER BY "unit_id" ASC LIMIT ?',
                (capped_limit,),
            ).fetchall()
            records: list[UnitAliasRecord] = []
            seen: set[int] = set()
            for row in rows:
                rec = _coerce_unit_record({selected[i]: row[i] for i in range(len(selected))})
                if rec is not None and rec.unit_id not in seen:
                    seen.add(rec.unit_id)
                    records.append(rec)
            return records

        # Obfuscated Coneshell V3 decoded SQLite fallback (v1_<hash> twin tables)
        if any(name.startswith("v1_") for name in tables):
            from .cdb_anchor_map import DEFAULT_ANCHOR_SPECS, resolve_cdb_anchor_map

            unit_spec = tuple(
                spec for spec in DEFAULT_ANCHOR_SPECS if spec.logical_name == "unit_data"
            )
            anchor_report = resolve_cdb_anchor_map(
                path,
                required_tables=("unit_data",),
                anchor_specs=unit_spec,
            )
            unit_res = anchor_report.get("resolved_tables", {}).get("unit_data")
            if unit_res is None:
                return []
            phys_table = unit_res["canonical_table"]
            uid_col = unit_res["columns"].get("unit_id")
            name_col = unit_res["columns"].get("unit_name")
            if not uid_col or not name_col:
                return []
            pragma = cursor.execute(f"PRAGMA table_info({_quote_ident(phys_table)})").fetchall()
            text_cols = [
                str(r[1])
                for r in pragma
                if any(tok in str(r[2] or "").upper() for tok in ("TEXT", "CHAR", "CLOB"))
                and str(r[1]) != name_col
            ]
            kana_col = _detect_obfuscated_kana_column(cursor, phys_table, uid_col, text_cols)
            select_list = [_quote_ident(uid_col), _quote_ident(name_col)]
            if kana_col:
                select_list.append(_quote_ident(kana_col))
            rows = cursor.execute(
                f"SELECT {', '.join(select_list)} FROM {_quote_ident(phys_table)} "
                f"WHERE {_quote_ident(uid_col)} IS NOT NULL AND {_quote_ident(uid_col)} > 0 "
                f"ORDER BY {_quote_ident(uid_col)} ASC LIMIT ?",
                (capped_limit,),
            ).fetchall()
            records = []
            seen = set()
            for row in rows:
                uid_val = row[0]
                if isinstance(uid_val, bool) or not isinstance(uid_val, int) or uid_val <= 0:
                    continue
                if uid_val in seen:
                    continue
                seen.add(uid_val)
                raw_name = str(row[1] or "").strip()
                raw_kana = str(row[2] or "").strip() if kana_col and len(row) > 2 else ""
                records.append(
                    UnitAliasRecord(
                        unit_id=uid_val,
                        unit_name=raw_name,
                        unit_name_jp=raw_name if _contains_japanese(raw_name) else "",
                        kana=raw_kana,
                    )
                )
            return records

        return []
    finally:
        try:
            conn.set_progress_handler(None, 0)
        except sqlite3.Error:
            pass
        conn.close()


class AliasCatalog:
    """Three-layer deterministic synonym, variant, and Kana/Romaji resolver."""

    def __init__(
        self,
        *,
        packaged_path: Path | str | None = None,
        user_path: Path | str | None = None,
        units: Iterable[UnitAliasRecord | Mapping[str, Any] | Sequence[Any]] | None = None,
        unit_loader: Callable[[], Iterable[UnitAliasRecord | Mapping[str, Any] | Sequence[Any]]] | None = None,
    ) -> None:
        self._packaged_path = Path(packaged_path) if packaged_path is not None else DEFAULT_ALIASES_PATH
        self._user_path = Path(user_path) if user_path is not None else _default_user_aliases_path()
        self._unit_loader = unit_loader
        self._units_loaded = units is not None
        self._units: list[UnitAliasRecord] = []
        self._warnings: list[str] = []

        # Layer 2 & 3 normalized indexes
        self._char_exact_map: dict[str, list[str]] = {}
        self._char_romaji_map: dict[str, list[str]] = {}
        self._variant_phrase_map: dict[str, tuple[str, tuple[str, ...]]] = {}
        self._variant_canonical_aliases: dict[str, list[str]] = {}
        self._feature_phrase_map: dict[str, FeatureAliasSpec] = {}
        self._glossary_lookup: dict[str, str] = {
            term.code.lower(): f"{term.code}: {term.meaning}"
            for term in ASSET_GLOSSARY
        }

        # Layer 1 normalized indexes (built lazily or from provided units)
        self._hepburn_to_units: dict[str, list[UnitAliasRecord]] = {}
        self._romaji_to_units: dict[str, list[UnitAliasRecord]] = {}
        self._base_name_to_units: dict[str, list[UnitAliasRecord]] = {}

        self._load_catalog_definitions()
        if units is not None:
            self._index_units(units)

    @property
    def warnings(self) -> tuple[str, ...]:
        return tuple(self._warnings)

    @classmethod
    def from_mdb(
        cls,
        database: MDB,
        *,
        packaged_path: Path | str | None = None,
        user_path: Path | str | None = None,
    ) -> "AliasCatalog":
        return cls(
            packaged_path=packaged_path,
            user_path=user_path,
            unit_loader=lambda: load_units_from_mdb(database),
        )

    @classmethod
    def from_sqlite(
        cls,
        sqlite_path: Path | str,
        *,
        packaged_path: Path | str | None = None,
        user_path: Path | str | None = None,
    ) -> "AliasCatalog":
        target = Path(sqlite_path)
        return cls(
            packaged_path=packaged_path,
            user_path=user_path,
            unit_loader=lambda: load_units_from_sqlite(target),
        )

    def refresh_units(self) -> None:
        self._units_loaded = False
        self._ensure_units_loaded()

    def _ensure_units_loaded(self) -> None:
        if self._units_loaded:
            return
        self._units_loaded = True
        if self._unit_loader is None:
            return
        try:
            loaded = self._unit_loader()
            self._index_units(loaded)
        except Exception as exc:
            self._warnings.append(f"Unit alias index could not be loaded: {exc}")

    def _index_units(
        self, items: Iterable[UnitAliasRecord | Mapping[str, Any] | Sequence[Any]]
    ) -> None:
        self._units = []
        self._hepburn_to_units.clear()
        self._romaji_to_units.clear()
        self._base_name_to_units.clear()

        seen_ids: set[int] = set()
        for raw in items:
            rec = _coerce_unit_record(raw)
            if rec is None or rec.unit_id in seen_ids:
                continue
            seen_ids.add(rec.unit_id)
            self._units.append(rec)

            base_jp, _ = _strip_variant_suffix(rec.unit_name_jp)
            base_en, _ = _strip_variant_suffix(rec.unit_name)
            if not base_jp and _contains_japanese(rec.unit_name):
                base_jp, _ = _strip_variant_suffix(rec.unit_name)

            # Index by base Japanese name & base English name
            for base_label in (base_jp, base_en, rec.kana):
                if base_label:
                    cf = unicodedata.normalize("NFKC", base_label).casefold()
                    self._base_name_to_units.setdefault(cf, []).append(rec)

            # Index by kana & base Kana -> Hepburn and folded Romaji
            kana_sources = [rec.kana]
            if base_jp and _is_pure_kana(base_jp):
                kana_sources.append(base_jp)
            for kana_src in kana_sources:
                if not kana_src:
                    continue
                hep = re.sub(r"[^a-z0-9]+", "", kana_to_romaji(kana_src))
                if len(hep) >= 2:
                    bucket = self._hepburn_to_units.setdefault(hep, [])
                    if rec not in bucket:
                        bucket.append(rec)
                folded = normalize_romaji(kana_src)
                if len(folded) >= MIN_ASCII_ALIAS_LENGTH:
                    bucket = self._romaji_to_units.setdefault(folded, [])
                    if rec not in bucket:
                        bucket.append(rec)

            # Also index Latin unit_name base (if ASCII-only) for Robo Ninon DBs
            if base_en and not _contains_japanese(base_en):
                ascii_key = _compact_ascii_key(base_en)
                if len(ascii_key) >= 2:
                    bucket = self._hepburn_to_units.setdefault(ascii_key, [])
                    if rec not in bucket:
                        bucket.append(rec)
                folded_en = normalize_romaji(base_en)
                if len(folded_en) >= MIN_ASCII_ALIAS_LENGTH:
                    bucket = self._romaji_to_units.setdefault(folded_en, [])
                    if rec not in bucket:
                        bucket.append(rec)

    def _load_catalog_definitions(self) -> None:
        packaged: dict[str, Any] = _BUILTIN_FALLBACK_CATALOG
        if self._packaged_path.is_file():
            try:
                raw_pkg = json.loads(self._packaged_path.read_text(encoding="utf-8"))
                packaged = _validate_catalog_payload(raw_pkg)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError, AliasStoreError) as exc:
                self._warnings.append(
                    f"Using built-in alias fallback because {self._packaged_path.name} failed validation: {exc}"
                )

        user_payload, user_warning = load_user_aliases(self._user_path)
        if user_warning:
            self._warnings.append(user_warning)

        self._build_layer2_and_layer3(packaged, user_payload)

    def _build_layer2_and_layer3(
        self,
        packaged: Mapping[str, Any],
        user_payload: Mapping[str, Any],
    ) -> None:
        self._char_exact_map.clear()
        self._char_romaji_map.clear()
        self._variant_phrase_map.clear()
        self._variant_canonical_aliases.clear()
        self._feature_phrase_map.clear()

        # Track alias keys claimed by user overrides so user entries take precedence.
        user_claimed_char_keys: set[str] = set()
        for target, aliases in user_payload.get("characters", {}).items():
            for alias in aliases:
                key = _compact_ascii_key(alias)
                if len(key) >= 2:
                    user_claimed_char_keys.add(key)
                    self._add_char_mapping(key, target, user_priority=True)

        for target, aliases in packaged.get("characters", {}).items():
            for alias in aliases:
                key = _compact_ascii_key(alias)
                if len(key) < 2 or key in user_claimed_char_keys:
                    continue
                self._add_char_mapping(key, target, user_priority=False)

        # Variants (require delimiter-bounded attachment to a resolvable base unit)
        user_claimed_variant_keys: set[str] = set()
        merged_variants: dict[str, list[str]] = {}
        for source_map, is_user in (
            (user_payload.get("variants", {}), True),
            (packaged.get("variants", {}), False),
        ):
            for canonical_jp, aliases in source_map.items():
                bucket = merged_variants.setdefault(canonical_jp, [])
                for alias in aliases:
                    norm = _normalize_ascii_phrase(alias).rstrip(".")
                    if not norm:
                        continue
                    if is_user:
                        user_claimed_variant_keys.add(norm)
                    elif norm in user_claimed_variant_keys:
                        continue
                    if alias not in bucket:
                        bucket.append(alias)

        for canonical_jp, aliases in merged_variants.items():
            long_aliases = tuple(
                _normalize_ascii_phrase(a).rstrip(".")
                for a in aliases
                if len(_normalize_ascii_phrase(a).rstrip(".")) >= MIN_ASCII_ALIAS_LENGTH
                and not _normalize_ascii_phrase(a).startswith("6")
            )
            self._variant_canonical_aliases[canonical_jp] = list(long_aliases)
            for alias in aliases:
                norm_phrase = _normalize_ascii_phrase(alias)
                for variant_key in dict.fromkeys((norm_phrase, norm_phrase.rstrip("."))):
                    if variant_key:
                        self._variant_phrase_map[variant_key] = (canonical_jp, long_aliases)

        # Features (Layer 3), user entries override packaged aliases on key conflict.
        merged_features: dict[str, dict[str, Any]] = {}
        for key, spec in packaged.get("features", {}).items():
            merged_features[key] = dict(spec)
        for key, spec in user_payload.get("features", {}).items():
            merged_features[key] = dict(spec)

        user_feature_aliases: set[str] = {
            _normalize_ascii_phrase(alias)
            for spec in user_payload.get("features", {}).values()
            for alias in spec.get("aliases", ())
            if _normalize_ascii_phrase(alias)
        }
        for key, raw_spec in merged_features.items():
            spec = FeatureAliasSpec(
                key=key,
                aliases=tuple(raw_spec.get("aliases", ())),
                terms=tuple(raw_spec.get("terms", ())),
                tables=tuple(raw_spec.get("tables", ())),
                categories=tuple(raw_spec.get("categories", ())),
                cdn_prefixes=tuple(raw_spec.get("cdn_prefixes", ())),
                glossary_codes=tuple(raw_spec.get("glossary_codes", ())),
            )
            is_user_feat = key in user_payload.get("features", {})
            for alias in spec.aliases:
                norm_alias = _normalize_ascii_phrase(alias)
                if not norm_alias:
                    continue
                if not is_user_feat and norm_alias in user_feature_aliases:
                    continue
                self._feature_phrase_map[norm_alias] = spec

    def _add_char_mapping(self, key: str, target: str, *, user_priority: bool) -> None:
        exact_list = self._char_exact_map.setdefault(key, [])
        if target not in exact_list:
            if user_priority:
                exact_list.insert(0, target)
            else:
                exact_list.append(target)

        rom_key = _fold_romaji_variants(key)
        if len(rom_key) >= MIN_ASCII_ALIAS_LENGTH:
            rom_list = self._char_romaji_map.setdefault(rom_key, [])
            if target not in rom_list:
                if user_priority:
                    rom_list.insert(0, target)
                else:
                    rom_list.append(target)

    def _resolve_base_unit(
        self, base_query: str
    ) -> tuple[list[str], list[UnitAliasRecord], list[str], bool]:
        """Resolve a base character query (no variant tokens) across Layer 2 and Layer 1.

        Returns ``(canonical_names, unit_records, matched_aliases, romaji_collided)``.
        """
        self._ensure_units_loaded()
        ascii_key = _compact_ascii_key(base_query)
        if len(ascii_key) < 2:
            return [], [], [], False

        is_exact_two_char = len(ascii_key) < MIN_ASCII_ALIAS_LENGTH
        if is_exact_two_char:
            if (
                _normalize_ascii_phrase(base_query) != ascii_key
                or ascii_key in self._variant_phrase_map
                or ascii_key in self._feature_phrase_map
            ):
                return [], [], [], False

        rom_key = "" if is_exact_two_char else normalize_romaji(base_query)
        canonical_names: list[str] = []
        matched_aliases: list[str] = []
        records: list[UnitAliasRecord] = []
        seen_unit_ids: set[int] = set()
        collided = False

        def _add_record(rec: UnitAliasRecord) -> None:
            if rec.unit_id not in seen_unit_ids:
                seen_unit_ids.add(rec.unit_id)
                records.append(rec)

        # Layer 2 exact alias hit first (handles non-phonetic names like "karyl", "peco", "christina")
        layer2_hits = self._char_exact_map.get(ascii_key)
        if not is_exact_two_char and not layer2_hits and rom_key:
            layer2_hits = self._char_romaji_map.get(rom_key)
        if layer2_hits:
            matched_aliases.append(base_query.strip())
            for name in layer2_hits:
                if name not in canonical_names:
                    canonical_names.append(name)
                for rec in self._base_name_to_units.get(name.casefold(), ()):
                    _add_record(rec)

        # Layer 1 dynamic kana/Romaji match: prefer exact Hepburn before folded Romaji.
        hep_hits = self._hepburn_to_units.get(ascii_key, [])
        folded_hits = self._romaji_to_units.get(rom_key, []) if (not is_exact_two_char and rom_key) else []
        if hep_hits:
            matched_aliases.append(base_query.strip())
            for rec in hep_hits:
                _add_record(rec)
            # Also check if distinct folded Romaji candidates collide (e.g. yuki vs yuuki).
            for rec in folded_hits:
                _add_record(rec)
        elif folded_hits:
            matched_aliases.append(base_query.strip())
            for rec in folded_hits:
                _add_record(rec)

        # Collect distinct canonical Japanese base names from Layer 1 records.
        distinct_jp_bases: list[str] = []
        for rec in records:
            base_jp, _ = _strip_variant_suffix(rec.unit_name_jp or rec.unit_name)
            if base_jp and base_jp not in distinct_jp_bases:
                distinct_jp_bases.append(base_jp)
            if base_jp and base_jp not in canonical_names:
                canonical_names.append(base_jp)

        if len(distinct_jp_bases) > 1 or len(canonical_names) > 1:
            collided = True

        # Deduplicate matched_aliases preserving order
        matched_aliases = list(dict.fromkeys(matched_aliases))
        return canonical_names, records, matched_aliases, collided

    def _split_composite_query(
        self, cleaned_query: str
    ) -> list[tuple[str, str, tuple[str, tuple[str, ...]]]]:
        """Parse delimiter-bounded variant + base unit splits (longest phrases first)."""
        raw_tokens = [tok for tok in _TOKEN_SPLIT_RE.split(cleaned_query.casefold()) if tok]
        # Re-check dot-suffixed single tokens too (e.g. "s.kyouka" -> "s" and "kyouka")
        if len(raw_tokens) < 2:
            return []

        splits: list[tuple[str, str, tuple[str, tuple[str, ...]]]] = []
        n = len(raw_tokens)
        # Search longest contiguous variant phrase (length 3 down to 1) at start or end.
        for span_len in range(min(3, n - 1), 0, -1):
            # Prefix variant
            prefix_phrase = " ".join(raw_tokens[:span_len])
            if prefix_phrase in self._variant_phrase_map:
                base_part = " ".join(raw_tokens[span_len:]).strip()
                if len(_compact_ascii_key(base_part)) >= 2:
                    splits.append(
                        (prefix_phrase, base_part, self._variant_phrase_map[prefix_phrase])
                    )
            # Suffix variant
            suffix_phrase = " ".join(raw_tokens[n - span_len :])
            if suffix_phrase in self._variant_phrase_map:
                base_part = " ".join(raw_tokens[: n - span_len]).strip()
                if len(_compact_ascii_key(base_part)) >= 2:
                    splits.append(
                        (suffix_phrase, base_part, self._variant_phrase_map[suffix_phrase])
                    )
        return splits

    def _build_glossary_hints(self, spec: FeatureAliasSpec) -> tuple[str, ...]:
        hints: list[str] = []
        for code in spec.glossary_codes:
            hint = self._glossary_lookup.get(code.lower())
            if hint and hint not in hints:
                hints.append(hint)
        for prefix in spec.cdn_prefixes:
            clean = prefix.strip("/").split("_", 1)[0].lower()
            desc = MANIFEST_HINTS.get(clean)
            if desc:
                entry = f"{clean}: {desc}"
                if entry not in hints:
                    hints.append(entry)
        return tuple(hints[:4])

    def resolve(self, query: str) -> AliasResolution:
        """Resolve a user query deterministically across Layers 1, 2, and 3."""
        raw_query = str(query or "")
        trimmed = unicodedata.normalize("NFKC", raw_query).strip()
        if not trimmed:
            return AliasResolution(
                original_query=raw_query,
                normalized_query="",
                warnings=self.warnings,
            )
        if len(trimmed) > MAX_QUERY_LENGTH:
            return AliasResolution(
                original_query=raw_query,
                normalized_query=trimmed[:MAX_QUERY_LENGTH],
                blocked_reason="query_too_long",
                warnings=self.warnings,
            )

        # Numeric IDs and Japanese text queries go directly to literal/ID SQL search.
        if trimmed.isascii() and trimmed.isdigit():
            return AliasResolution(
                original_query=raw_query,
                normalized_query=trimmed,
                warnings=self.warnings,
            )
        if _contains_japanese(trimmed):
            return AliasResolution(
                original_query=raw_query,
                normalized_query=trimmed,
                warnings=self.warnings,
            )

        norm_phrase = _normalize_ascii_phrase(trimmed)
        compact_ascii = _compact_ascii_key(trimmed)

        # Layer 3: Exact feature/category/codename phrase match first (includes "ub", "side story", etc.)
        if norm_phrase in self._feature_phrase_map:
            spec = self._feature_phrase_map[norm_phrase]
            expanded = tuple(spec.terms[:MAX_ALIAS_EXPANSIONS])
            hints = self._build_glossary_hints(spec)
            table_preview = ", ".join(spec.tables[:3]) if spec.tables else ", ".join(expanded[:2])
            cdn_note = f" (CDN: {', '.join(spec.cdn_prefixes[:2])})" if spec.cdn_prefixes else ""
            summary = f'Alias resolved: "{trimmed}" -> {table_preview}{cdn_note}'
            return AliasResolution(
                original_query=raw_query,
                normalized_query=norm_phrase,
                matched_aliases=(trimmed,),
                expanded_terms=expanded,
                suggested_tables=spec.tables,
                suggested_categories=spec.categories,
                cdn_prefixes=spec.cdn_prefixes,
                glossary_hints=hints,
                ambiguous=False,
                warnings=self.warnings,
                summary_note=summary,
            )

        # Short-token and standalone variant guard: never expand standalone "s", "ny", "p.", "6*", etc.
        stripped_dot = norm_phrase.rstrip(".")
        if norm_phrase in self._variant_phrase_map or stripped_dot in self._variant_phrase_map:
            return AliasResolution(
                original_query=raw_query,
                normalized_query=norm_phrase,
                blocked_reason="standalone_variant_requires_base_unit",
                warnings=self.warnings,
            )
        if len(compact_ascii) < 2:
            return AliasResolution(
                original_query=raw_query,
                normalized_query=norm_phrase,
                blocked_reason="short_token_guard",
                warnings=self.warnings,
            )

        # Layer 2 + Layer 1: Try composite variant+base split first (longest phrase first).
        missing_variant_in_db = False
        for variant_token, base_part, (variant_jp, variant_en_aliases) in self._split_composite_query(trimmed):
            base_names, base_records, base_matched, collided = self._resolve_base_unit(base_part)
            if not base_names and not base_records:
                continue

            is_rarity_hint = variant_jp == "★6"
            rarity_hint = 6 if is_rarity_hint else None

            if is_rarity_hint:
                filtered_records = list(base_records)
            else:
                filtered_records = []
                for rec in base_records:
                    haystack_jp = unicodedata.normalize("NFKC", rec.unit_name_jp or rec.unit_name)
                    haystack_en = _normalize_ascii_phrase(rec.unit_name)
                    if variant_jp in haystack_jp or any(
                        re.search(rf"(^|[^a-z0-9]){re.escape(v_en)}([^a-z0-9]|$)", haystack_en)
                        for v_en in variant_en_aliases
                    ):
                        filtered_records.append(rec)

            if self._units and not filtered_records and not is_rarity_hint:
                missing_variant_in_db = True
                continue

            expanded_list: list[str] = []
            for rec in filtered_records:
                for candidate_label in (rec.unit_name_jp, rec.unit_name):
                    clean_label = str(candidate_label or "").strip()
                    if (
                        clean_label
                        and clean_label.casefold() != trimmed.casefold()
                        and clean_label not in expanded_list
                    ):
                        expanded_list.append(clean_label)

            if not self._units and not expanded_list and not is_rarity_hint:
                for base_jp in base_names:
                    composite_jp = f"{base_jp}（{variant_jp}）"
                    if composite_jp not in expanded_list:
                        expanded_list.append(composite_jp)
            elif is_rarity_hint:
                for base_jp in base_names:
                    if base_jp not in expanded_list:
                        expanded_list.append(base_jp)

            expanded_terms = tuple(expanded_list[:MAX_ALIAS_EXPANSIONS])
            resolved_ids = tuple(
                rec.unit_id for rec in filtered_records[:MAX_RESOLVED_UNIT_IDS]
            )
            candidates = tuple(
                AliasUnitCandidate(
                    unit_id=rec.unit_id,
                    unit_name=rec.unit_name,
                    unit_name_jp=rec.unit_name_jp,
                    kana=rec.kana,
                    match_source="composite_variant",
                )
                for rec in filtered_records[:MAX_CANDIDATES]
            )
            ambiguous = collided or len(filtered_records) > 1
            matched_aliases = tuple(dict.fromkeys((trimmed, variant_token, *base_matched)))
            primary_label = expanded_terms[0] if expanded_terms else (base_names[0] if base_names else trimmed)
            if len(resolved_ids) == 1:
                summary = f'Alias resolved: "{trimmed}" -> {primary_label} (unit_id {resolved_ids[0]})'
            elif len(resolved_ids) > 1:
                id_preview = ", ".join(str(uid) for uid in resolved_ids[:3])
                suffix = "..." if len(resolved_ids) > 3 else ""
                summary = (
                    f'Alias resolved (ambiguous): "{trimmed}" -> {primary_label} '
                    f"({len(resolved_ids)} unit_ids: {id_preview}{suffix})"
                )
            elif is_rarity_hint:
                summary = f'Alias resolved: "{trimmed}" -> {primary_label} (6-star rarity hint)'
            else:
                summary = f'Alias resolved: "{trimmed}" -> {primary_label}'

            return AliasResolution(
                original_query=raw_query,
                normalized_query=norm_phrase,
                matched_aliases=matched_aliases,
                expanded_terms=expanded_terms,
                resolved_unit_ids=resolved_ids,
                candidates=candidates,
                variant_terms=(variant_jp,),
                rarity_hint=rarity_hint,
                ambiguous=ambiguous,
                warnings=self.warnings,
                summary_note=summary,
            )

        if missing_variant_in_db:
            return AliasResolution(
                original_query=raw_query,
                normalized_query=norm_phrase,
                blocked_reason="no_matching_variant_in_db",
                warnings=self.warnings,
            )

        # Single base-unit lookup across Layer 2 + Layer 1
        base_names, base_records, base_matched, collided = self._resolve_base_unit(trimmed)
        if base_names or base_records:
            expanded_list: list[str] = []

            def _add_non_subsumed(candidate: str) -> None:
                clean_label = str(candidate or "").strip()
                if not clean_label or clean_label.casefold() == trimmed.casefold():
                    return
                if any(existing.casefold() in clean_label.casefold() for existing in expanded_list):
                    return
                expanded_list.append(clean_label)

            for name in base_names:
                _add_non_subsumed(name)
            for rec in base_records:
                base_jp_rec, _ = _strip_variant_suffix(rec.unit_name_jp or rec.unit_name)
                if base_jp_rec:
                    _add_non_subsumed(base_jp_rec)
                base_en_rec, _ = _strip_variant_suffix(rec.unit_name)
                if base_en_rec:
                    _add_non_subsumed(base_en_rec)
                _add_non_subsumed(rec.unit_name_jp)
                _add_non_subsumed(rec.unit_name)

            expanded_terms = tuple(expanded_list[:MAX_ALIAS_EXPANSIONS])
            resolved_ids = tuple(
                rec.unit_id for rec in base_records[:MAX_RESOLVED_UNIT_IDS]
            )
            candidates = tuple(
                AliasUnitCandidate(
                    unit_id=rec.unit_id,
                    unit_name=rec.unit_name,
                    unit_name_jp=rec.unit_name_jp,
                    kana=rec.kana,
                    match_source="unit_index",
                )
                for rec in base_records[:MAX_CANDIDATES]
            )
            ambiguous = collided or len(base_records) > 1
            term_preview = ", ".join(expanded_terms[:2]) if expanded_terms else trimmed
            if len(resolved_ids) == 1:
                summary = f'Alias resolved: "{trimmed}" -> {term_preview} (unit_id {resolved_ids[0]})'
            elif len(resolved_ids) > 1:
                id_preview = ", ".join(str(uid) for uid in resolved_ids[:3])
                suffix = "..." if len(resolved_ids) > 3 else ""
                tag = " (ambiguous)" if collided else ""
                summary = (
                    f'Alias resolved{tag}: "{trimmed}" -> {term_preview} '
                    f"({len(resolved_ids)} unit_ids: {id_preview}{suffix})"
                )
            else:
                summary = f'Alias resolved: "{trimmed}" -> {term_preview}'

            return AliasResolution(
                original_query=raw_query,
                normalized_query=norm_phrase,
                matched_aliases=tuple(base_matched or (trimmed,)),
                expanded_terms=expanded_terms,
                resolved_unit_ids=resolved_ids,
                candidates=candidates,
                ambiguous=ambiguous,
                warnings=self.warnings,
                summary_note=summary,
            )

        # Check if composite variant parsing was blocked because the remaining base token is too short.
        raw_tokens = [tok for tok in _TOKEN_SPLIT_RE.split(trimmed.casefold()) if tok]
        if len(raw_tokens) >= 2:
            for tok in (raw_tokens[0], raw_tokens[-1]):
                if tok in self._variant_phrase_map:
                    other = " ".join(raw_tokens[1:] if tok == raw_tokens[0] else raw_tokens[:-1])
                    if len(_compact_ascii_key(other)) < MIN_ASCII_ALIAS_LENGTH:
                        return AliasResolution(
                            original_query=raw_query,
                            normalized_query=norm_phrase,
                            blocked_reason="short_token_guard",
                            warnings=self.warnings,
                        )

        if len(compact_ascii) < MIN_ASCII_ALIAS_LENGTH:
            return AliasResolution(
                original_query=raw_query,
                normalized_query=norm_phrase,
                blocked_reason="short_token_guard",
                warnings=self.warnings,
            )

        return AliasResolution(
            original_query=raw_query,
            normalized_query=norm_phrase,
            warnings=self.warnings,
        )


__all__ = [
    "AliasCatalog",
    "AliasResolution",
    "AliasStoreError",
    "AliasUnitCandidate",
    "DEFAULT_ALIASES_PATH",
    "FeatureAliasSpec",
    "MAX_ALIAS_EXPANSIONS",
    "MAX_RESOLVED_UNIT_IDS",
    "MIN_ASCII_ALIAS_LENGTH",
    "SCHEMA_VERSION",
    "UnitAliasRecord",
    "delete_user_alias_character",
    "ensure_user_aliases_template",
    "kana_to_romaji",
    "load_units_from_mdb",
    "load_units_from_sqlite",
    "load_user_aliases",
    "normalize_romaji",
    "save_user_alias_character",
]
