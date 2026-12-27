#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import find_played_games_by_date as played
from gal_discovery import is_resource_helper
import tool_paths
import windows_launch


LIBRARY_VERSION = 1
LIBRARY_FILE_NAME = "game_library.json"
NOISE_EXE_RE = re.compile(
    r"(?:unins|uninst|uninstall|setup|install|installer|patch|update|"
    r"config|support|tool|crash|redist|directx|vcredist|dxweb|"
    r"alpha|pack|protect|savedata|delete|register|pythonw?|nw)",
    re.IGNORECASE,
)
TOOL_DIR_NAMES = {"00_tools", "0tools", "tools", "code", "resources", "__pycache__"}
RUNTIME_DIR_NAMES = {
    "lib",
    "renpy",
    "python",
    "runtime",
    "py2-windows-i686",
    "py3-windows-x86_64",
    "windows-i686",
    "windows-x86_64",
}
GENERIC_MATCH_TOKENS = {
    "cache",
    "config",
    "dat",
    "data",
    "game",
    "global",
    "local",
    "profile",
    "save",
    "savedata",
    "saves",
    "system",
    "user",
    "userdata",
}


@dataclass
class GameRow:
    game_id: str
    root: str
    path: str
    title: str
    company: str
    display_name: str
    aliases: list[str]
    exe_paths: list[str]
    launch_exe: str = ""
    launch_method: str = "direct"
    guide_note: str = ""
    open_guide_on_launch: bool = False
    launch_translator_on_launch: bool = False
    save_locations: list[dict[str, object]] = field(default_factory=list)
    source: str = "library"
    latest: datetime | None = None
    hits: int = 0
    score: float | None = None
    play_seconds: int = 0
    play_sessions: list[dict[str, object]] = field(default_factory=list)
    analysis_notes: str = ""
    notes: str = ""
    engine: str = ""
    deleted: bool = False
    updated_at: str = ""


def default_library_path() -> Path:
    return tool_paths.resource_path(LIBRARY_FILE_NAME)


def normalize_text(value: str) -> str:
    return " ".join(value.strip().casefold().replace("\\", "/").split())


def token_has_name_value(token: str) -> bool:
    compact = token.replace("/", "").replace(" ", "")
    if token in GENERIC_MATCH_TOKENS or compact in GENERIC_MATCH_TOKENS:
        return False
    return len(compact) >= 4 or (len(compact) >= 2 and any(ord(char) > 127 for char in compact))


def parse_score(value: str) -> float:
    value = value.strip()
    if not value:
        raise ValueError("score is empty")
    score = float(value)
    if score < 0 or score > 100:
        raise ValueError("score must be between 0 and 100")
    return score


def format_score(score: float | None) -> str:
    if score is None:
        return "-"
    return str(int(score)) if float(score).is_integer() else f"{score:g}"


def format_duration(seconds: int | float | None) -> str:
    try:
        total = max(0, int(seconds or 0))
    except (TypeError, ValueError):
        total = 0
    hours, remainder = divmod(total, 3600)
    minutes, _seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    return f"{minutes}m"


def parse_play_hours(value: str) -> int:
    hours = float(value.strip())
    if hours < 0:
        raise ValueError("play time must be >= 0")
    return int(hours * 3600)


def parse_hours_filter(value: str) -> int:
    return parse_play_hours(value)


def parse_history_date(value: str) -> datetime:
    return played.parse_target_date(value)


def normalize_launch_method(value: object) -> str:
    method = str(value or "direct").strip().casefold()
    if method in {"le", "locale", "locale_emulator", "locale-emulator"}:
        return "locale_emulator"
    return "direct"


def normalize_play_sessions(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    result: list[dict[str, object]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        start = str(item.get("start") or "")
        end = str(item.get("end") or "")
        try:
            seconds = int(item.get("seconds") or 0)
        except (TypeError, ValueError):
            seconds = 0
        if not start or seconds < 0:
            continue
        result.append(
            {
                "start": start,
                "end": end,
                "seconds": seconds,
                "method": str(item.get("method") or "direct"),
            }
        )
    return result


def normalize_save_location(item: object, default_confirmed: bool = True) -> dict[str, object] | None:
    if isinstance(item, str):
        path = item.strip()
        if not path:
            return None
        return {"path": path, "confirmed": default_confirmed, "source": "manual"}
    if not isinstance(item, dict):
        return None
    path = str(item.get("path") or "").strip()
    if not path:
        return None
    return {
        "path": path,
        "confirmed": bool(item.get("confirmed", default_confirmed)),
        "source": str(item.get("source") or "manual"),
    }


def normalize_save_locations(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    result: list[dict[str, object]] = []
    seen: set[str] = set()
    for item in value:
        location = normalize_save_location(item)
        if location is None:
            continue
        key = normalize_text(str(location["path"]))
        if key in seen:
            continue
        seen.add(key)
        result.append(location)
    return result


def discovered_save_location(root_abs: str, path: str) -> dict[str, object]:
    location_path = str(Path(root_abs) / Path(path)) if path and path != "." else root_abs
    return {"path": location_path, "confirmed": False, "source": "auto"}


def merge_save_locations(
    existing: list[dict[str, object]],
    discovered: list[dict[str, object]],
) -> list[dict[str, object]]:
    result = normalize_save_locations(existing)
    by_path = {normalize_text(str(item["path"])): item for item in result}
    for item in discovered:
        location = normalize_save_location(item, default_confirmed=False)
        if location is None:
            continue
        key = normalize_text(str(location["path"]))
        if key in by_path:
            continue
        by_path[key] = location
        result.append(location)
    return result


def save_locations_to_prompt(locations: list[dict[str, object]]) -> str:
    parts: list[str] = []
    for location in normalize_save_locations(locations):
        prefix = "" if location.get("confirmed") else "?"
        parts.append(f"{prefix}{location['path']}")
    return "; ".join(parts)


def parse_save_locations(value: str) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for raw_part in value.replace("；", ";").split(";"):
        part = raw_part.strip()
        if not part:
            continue
        confirmed = True
        if part.startswith(("?", "？")):
            confirmed = False
            part = part[1:].strip()
        if part:
            result.append({"path": part, "confirmed": confirmed, "source": "manual"})
    return normalize_save_locations(result)


def save_location_paths(locations: list[dict[str, object]]) -> list[str]:
    return [str(location["path"]) for location in normalize_save_locations(locations)]


def resolve_config_path(value: str) -> Path:
    return tool_paths.resolve_configured_path(value)


def candidate_leproc_paths(config: dict) -> list[Path]:
    le_config = config.get("locale_emulator", {}) if isinstance(config.get("locale_emulator"), dict) else {}
    candidates: list[Path] = []
    configured = str(le_config.get("leproc_path") or "").strip()
    if configured:
        candidates.append(resolve_config_path(configured))
    which = shutil.which("LEProc.exe") or shutil.which("LEProc")
    if which:
        candidates.append(Path(which))
    for env_name in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
        base = os.environ.get(env_name)
        if base:
            candidates.append(Path(base) / "Locale Emulator" / "LEProc.exe")
            candidates.append(Path(base) / "Locale.Emulator" / "LEProc.exe")
    result: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = normalize_text(str(path))
        if key in seen:
            continue
        seen.add(key)
        result.append(path)
    return result


def find_leproc(config: dict) -> Path | None:
    for path in candidate_leproc_paths(config):
        if path.exists() and path.is_file():
            return path
    return None


def translator_path(config: dict) -> Path | None:
    translator_config = config.get("translator", {}) if isinstance(config.get("translator"), dict) else {}
    configured = str(translator_config.get("path") or "").strip()
    candidates: list[Path] = []
    if configured:
        candidates.append(resolve_config_path(configured))
    for path in candidates:
        if path.exists() and path.is_file():
            return path
    return None


def locale_emulator_arguments(config: dict) -> list[str]:
    le_config = tool_paths.locale_emulator_config(config)
    arguments = le_config.get("arguments", ["-run"])
    raw_arguments: list[str] = []
    if isinstance(arguments, list):
        raw_arguments = [str(item) for item in arguments if str(item).strip()]
    if isinstance(arguments, str) and arguments.strip():
        raw_arguments = [arguments.strip()]
    if not isinstance(arguments, (list, str)) or not raw_arguments:
        raw_arguments = ["-run"]

    profile_guid = str(le_config.get("profile_guid") or "").strip()
    profile_name = str(le_config.get("profile_name") or "").strip()
    if not profile_guid and profile_name:
        for profile in tool_paths.locale_emulator_profiles(config):
            if profile_name.casefold() == profile.get("name", "").casefold():
                profile_guid = profile.get("guid", "")
                break
    if not profile_guid and any("{profile_guid}" in item for item in raw_arguments):
        return ["-run"]

    return [
        item.replace("{profile_guid}", profile_guid).replace("{profile_name}", profile_name)
        for item in raw_arguments
    ]


def load_library(path: Path) -> dict:
    if not path.exists():
        return {"version": LIBRARY_VERSION, "games": {}}
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {"version": LIBRARY_VERSION, "games": {}}
    if not isinstance(data, dict) or data.get("version") != LIBRARY_VERSION:
        return {"version": LIBRARY_VERSION, "games": {}}
    if not isinstance(data.get("games"), dict):
        data["games"] = {}
    return data


def save_library(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    tmp_path.replace(path)


def split_game_path(path: str) -> tuple[str, str]:
    parts = [part for part in path.replace("\\", "/").split("/") if part]
    if not parts:
        return "", path
    company = parts[0] if len(parts) > 1 else ""
    title = parts[-1]
    return company, title


def game_id(root: Path, path: str) -> str:
    return f"{played.root_cache_key(root)}::{path.replace('\\', '/')}"


def is_tool_relative_path(path: str) -> bool:
    first = path.replace("\\", "/").split("/", 1)[0].casefold()
    return first in TOOL_DIR_NAMES


def is_runtime_relative_path(path: str) -> bool:
    parts = [part.casefold() for part in path.replace("\\", "/").split("/") if part]
    return any(part in RUNTIME_DIR_NAMES for part in parts)


def is_playable_exe(name: str) -> bool:
    if not name.lower().endswith(".exe") or is_resource_helper(name):
        return False
    return not NOISE_EXE_RE.search(name)


def normalize_rel_path(path: Path) -> str:
    text = "." if str(path) == "." else path.as_posix()
    return "" if text == "." else text


def scan_exe_catalog(root: Path) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            rel_current = current.relative_to(root)
        except ValueError:
            rel_current = Path(".")
        rel_text = normalize_rel_path(rel_current)
        if rel_text and (is_tool_relative_path(rel_text) or is_runtime_relative_path(rel_text)):
            continue

        playable_exes: list[str] = []
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if played.should_skip_dir(entry.name, False):
                                continue
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False) and is_playable_exe(entry.name):
                            exe_rel = normalize_rel_path((current / entry.name).relative_to(root))
                            playable_exes.append(exe_rel)
                    except OSError:
                        continue
        except OSError:
            continue

        if playable_exes:
            result[rel_text] = sorted(playable_exes)
    return result


def ensure_cache(args: argparse.Namespace, root: Path) -> dict:
    cache_path = args.cache
    cache = played.load_cache(cache_path)
    cache_roots = cache.setdefault("roots", {})
    key = played.root_cache_key(root)
    root_cache = cache_roots.get(key)
    needs_write = False

    if args.rebuild_cache or not root_cache or root_cache.get("all_files") is not False:
        root_cache = played.build_root_cache(root, False)
        cache_roots[key] = root_cache
        needs_write = True
    elif args.refresh_cache:
        root_cache, _status = played.refresh_root_cache(root, root_cache, False, False)
        cache_roots[key] = root_cache
        needs_write = True

    if needs_write:
        played.save_cache(cache_path, cache)
    return root_cache or {"files": {}}


def configured_roots(args: argparse.Namespace) -> list[Path]:
    roots = [Path(value).expanduser() for value in args.root] if args.root else tool_paths.configured_game_roots()
    return [root for root in roots if tool_paths.scan_root_available(root)]


def save_activity_roots(args: argparse.Namespace) -> list[Path]:
    roots = configured_roots(args)
    if args.include_profile_dirs:
        roots = [*roots, *tool_paths.profile_save_roots()]
    result: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = os.path.normcase(str(root))
        if key in seen or not root.exists() or not root.is_dir():
            continue
        seen.add(key)
        result.append(root)
    return result


def should_auto_match_external_saves(args: argparse.Namespace) -> bool:
    if getattr(args, "manual_external_saves", False):
        return False
    return bool(tool_paths.load_config().get("auto_match_external_saves", True))


def root_key_set(roots: list[Path]) -> set[str]:
    return {played.root_cache_key(root) for root in roots}


def row_from_library(game_id_value: str, item: dict) -> GameRow:
    path = str(item.get("path") or item.get("name") or game_id_value)
    company, title = split_game_path(path)
    score = item.get("score")
    try:
        score_value = float(score) if score is not None and score != "" else None
    except (TypeError, ValueError):
        score_value = None
    aliases = item.get("aliases") if isinstance(item.get("aliases"), list) else []
    exe_paths = item.get("exe_paths") if isinstance(item.get("exe_paths"), list) else []
    play_seconds = item.get("play_seconds")
    try:
        play_seconds_value = int(play_seconds or 0)
    except (TypeError, ValueError):
        play_seconds_value = 0
    save_locations = item.get("save_locations")
    if not isinstance(save_locations, list):
        save_locations = item.get("save_paths")
    stored_root = str(item.get("root") or "")
    resolved_root = tool_paths.workspace_game_root(stored_root, path)
    moved = Path(stored_root).is_absolute() and resolved_root != Path(stored_root)
    def active_path(value: object) -> str:
        text = str(value or "")
        if moved and text and Path(text).is_absolute():
            return str(tool_paths.resolve_game_path(text, stored_root, path))
        return text
    resolved_saves = normalize_save_locations(save_locations)
    for location in resolved_saves:
        location["path"] = active_path(location["path"])
    return GameRow(
        game_id=game_id_value,
        root=str(resolved_root),
        path=path,
        company=str(item.get("company") or company),
        title=str(item.get("title") or title),
        # Empty is a persistent preference: display the original title at render
        # time. Legacy names/aliases never become an implicit custom name.
        display_name=str(item.get("display_name") or "").strip(),
        aliases=[str(alias) for alias in aliases if str(alias).strip()],
        exe_paths=[active_path(exe_path) for exe_path in exe_paths if str(exe_path).strip()],
        launch_exe=active_path(item.get("launch_exe")),
        launch_method=normalize_launch_method(item.get("launch_method")),
        guide_note=active_path(item.get("guide_note")),
        open_guide_on_launch=bool(item.get("open_guide_on_launch", False)),
        launch_translator_on_launch=bool(item.get("launch_translator_on_launch", False)),
        save_locations=resolved_saves,
        source=str(item.get("source") or "library"),
        score=score_value,
        play_seconds=max(0, play_seconds_value),
        play_sessions=normalize_play_sessions(item.get("play_sessions")),
        analysis_notes=str(item.get("analysis_notes") or ""),
        notes=str(item.get("notes") or ""),
        engine=str(item.get("engine") or ""),
        deleted=bool(item.get("deleted", False)),
        updated_at=str(item.get("updated_at") or ""),
    )


def build_catalog(args: argparse.Namespace, library: dict) -> dict[str, GameRow]:
    deleted_game_ids = {
        game_id_value
        for game_id_value, item in library.get("games", {}).items()
        if isinstance(item, dict) and item.get("deleted")
    }
    rows = {
        game_id_value: row_from_library(game_id_value, item)
        for game_id_value, item in library.get("games", {}).items()
        if isinstance(item, dict) and not item.get("deleted")
    }
    # On a drive move, stable IDs still contain the old root. Match actual game
    # locations before inventing a scan ID, including hidden rows so scans do
    # not resurrect deleted entries under a different drive-letter ID.
    existing_locations: dict[str, list[str]] = {}
    for identifier, item in library.get("games", {}).items():
        if not isinstance(item, dict):
            continue
        location = tool_paths.resolve_game_path(str(item.get("path") or ""),
                                               str(item.get("root") or ""),
                                               str(item.get("path") or ""))
        existing_locations.setdefault(os.path.normcase(str(location)), []).append(identifier)

    def scan_id(root: Path, relative: str) -> str | None:
        proposed = game_id(root, relative)
        if proposed in library.get("games", {}):
            return proposed
        location = os.path.normcase(os.path.abspath(root / relative))
        matches = existing_locations.get(location, [])
        if len(matches) > 1:
            return None  # preserve ambiguous existing entries; never add a third
        return matches[0] if matches else proposed
    game_roots = configured_roots(args)
    game_root_keys = root_key_set(game_roots)
    auto_match_external = should_auto_match_external_saves(args)

    for root in game_roots:
        root_abs = played.root_cache_root(root)
        exe_catalog = scan_exe_catalog(root)
        for path, exe_paths in exe_catalog.items():
            if not path or is_tool_relative_path(path):
                continue
            key = scan_id(root, path)
            if key is None or key in deleted_game_ids:
                continue
            row = rows.get(key)
            company, title = split_game_path(path)
            if row is None:
                rows[key] = GameRow(
                    game_id=key,
                    root=root_abs,
                    path=path,
                    company=company,
                    title=title,
                    display_name="",
                    aliases=[],
                    exe_paths=exe_paths,
                    source="exe",
                )
            else:
                row.root = row.root or root_abs
                row.path = row.path or path
                row.company = row.company or company
                row.title = row.title or title
                row.exe_paths = sorted(set([*row.exe_paths, *exe_paths]))
                if row.launch_exe and row.launch_exe not in row.exe_paths:
                    row.exe_paths.append(row.launch_exe)
                row.launch_method = normalize_launch_method(row.launch_method)
                row.source = row.source if row.source == "library" else "exe"

    root_rows: dict[str, list[GameRow]] = {}
    for row in rows.values():
        root_rows.setdefault(os.path.normcase(row.root), []).append(row)

    for root in save_activity_roots(args):
        root_cache = ensure_cache(args, root)
        root_abs = played.root_cache_root(root)
        is_game_root = played.root_cache_key(root) in game_root_keys
        grouped: dict[str, tuple[datetime, int]] = {}
        for record in root_cache.get("files", {}).values():
            try:
                rel_path = played.rel_path_from_key(record["rel"])
                mtime = datetime.fromtimestamp(record["mtime_ns"] / 1_000_000_000)
            except (KeyError, TypeError, ValueError, OSError):
                continue
            path = played.infer_game_name(rel_path).replace("\\", "/")
            if not path or is_tool_relative_path(path):
                continue
            latest, hits = grouped.get(path, (datetime.min, 0))
            grouped[path] = (max(latest, mtime), hits + 1)

        for path, (latest, hits) in grouped.items():
            candidates = root_rows.get(os.path.normcase(root_abs), [])
            matched = best_exe_match(path, candidates)
            if matched is None and not is_game_root:
                matched = best_save_location_match(path, root_abs, list(rows.values()))
            if matched is None and not is_game_root and auto_match_external:
                matched = best_info_match(path, list(rows.values()))
            if matched is None and not is_game_root:
                continue
            key = matched.game_id if matched else scan_id(root, path)
            if key is None or key in deleted_game_ids:
                continue
            row = rows.get(key)
            company, title = split_game_path(path)
            location = discovered_save_location(root_abs, path)
            if row is None:
                row = GameRow(
                    game_id=key,
                    root=root_abs,
                    path=path,
                    company=company,
                    title=title,
                    display_name="",
                    aliases=[],
                    exe_paths=[],
                    source="save",
                    latest=latest,
                    hits=hits,
                    save_locations=[location],
                )
                rows[key] = row
                root_rows.setdefault(os.path.normcase(root_abs), []).append(row)
            else:
                row.root = row.root or root_abs
                row.path = row.path or path
                row.company = row.company or company
                row.title = row.title or title
                row.latest = max(row.latest or datetime.min, latest)
                row.hits += hits
                row.save_locations = merge_save_locations(row.save_locations, [location])
                if row.source == "library":
                    pass
                elif row.exe_paths:
                    row.source = "exe+save"
                else:
                    row.source = "save"

    return rows


def best_exe_match(save_path: str, rows: list[GameRow]) -> GameRow | None:
    save_norm = save_path.strip("/")
    best: tuple[int, GameRow] | None = None
    for row in rows:
        row_path = row.path.strip("/")
        if not row.exe_paths:
            continue
        if save_norm == row_path or save_norm.startswith(row_path + "/") or row_path.startswith(save_norm + "/"):
            score = len(row_path)
            if best is None or score > best[0]:
                best = (score, row)
    return best[1] if best else None


def info_match_tokens(row: GameRow) -> list[str]:
    raw_tokens = [row.path, row.title, row.display_name, *row.aliases, *save_location_paths(row.save_locations)]
    for part in row.path.replace("\\", "/").split("/"):
        raw_tokens.append(part)

    tokens: list[str] = []
    seen: set[str] = set()
    for token in raw_tokens:
        normalized = normalize_text(token)
        if not token_has_name_value(normalized) or normalized in seen:
            continue
        seen.add(normalized)
        tokens.append(normalized)
    return tokens


def best_info_match(save_path: str, rows: list[GameRow]) -> GameRow | None:
    save_norm = normalize_text(save_path)
    best: tuple[int, GameRow] | None = None
    for row in rows:
        for token in info_match_tokens(row):
            if token in save_norm or save_norm in token:
                score = len(token)
                if best is None or score > best[0]:
                    best = (score, row)
    return best[1] if best else None


def best_save_location_match(save_path: str, root_abs: str, rows: list[GameRow]) -> GameRow | None:
    absolute_path = str(Path(root_abs) / Path(save_path)) if save_path and save_path != "." else root_abs
    candidates = [normalize_text(save_path), normalize_text(absolute_path)]
    best: tuple[int, GameRow] | None = None
    for row in rows:
        for location in normalize_save_locations(row.save_locations):
            if location.get("source") == "auto" and not location.get("confirmed"):
                continue
            location_norm = normalize_text(str(location["path"]))
            if not token_has_name_value(location_norm):
                continue
            if any(candidate and (candidate in location_norm or location_norm in candidate) for candidate in candidates):
                score = len(location_norm)
                if best is None or score > best[0]:
                    best = (score, row)
    return best[1] if best else None


def row_search_text(row: GameRow) -> str:
    parts = [
        row.path,
        row.title,
        row.company,
        row.display_name,
        row.source,
        row.launch_exe,
        row.launch_method,
        row.guide_note,
        *row.aliases,
        *row.exe_paths,
        *save_location_paths(row.save_locations),
    ]
    return normalize_text(" ".join(part for part in parts if part))


def filter_rows(
    rows: list[GameRow],
    query: str = "",
    company: str = "",
    min_score: float | None = None,
    max_score: float | None = None,
    min_play_seconds: int | None = None,
    max_play_seconds: int | None = None,
    history_start: datetime | None = None,
    history_end: datetime | None = None,
) -> list[GameRow]:
    query_norm = normalize_text(query)
    company_norm = normalize_text(company)
    result = []
    for row in rows:
        if query_norm and query_norm not in row_search_text(row):
            continue
        if company_norm and company_norm not in normalize_text(row.company):
            continue
        if min_score is not None and (row.score is None or row.score < min_score):
            continue
        if max_score is not None and (row.score is None or row.score > max_score):
            continue
        if min_play_seconds is not None and row.play_seconds < min_play_seconds:
            continue
        if max_play_seconds is not None and row.play_seconds > max_play_seconds:
            continue
        if history_start is not None and (row.latest is None or row.latest < history_start):
            continue
        if history_end is not None and (row.latest is None or row.latest >= history_end):
            continue
        result.append(row)
    return result


def sort_rows(rows: list[GameRow], sort_by: str = "default") -> list[GameRow]:
    if sort_by == "time":
        return sorted(rows, key=lambda row: (row.play_seconds, row.latest or datetime.min, row.path), reverse=True)
    if sort_by == "history":
        return sorted(rows, key=lambda row: (row.latest or datetime.min, row.play_seconds, row.path), reverse=True)
    if sort_by == "score":
        return sorted(
            rows,
            key=lambda row: (row.score is not None, row.score if row.score is not None else -1, row.path),
            reverse=True,
        )
    if sort_by == "name":
        return sorted(rows, key=lambda row: normalize_text(row.display_name or row.title or row.path))
    return sorted(
        rows,
        key=lambda row: (
            row.score is not None,
            row.score if row.score is not None else -1,
            row.latest or datetime.min,
            row.path,
        ),
        reverse=True,
    )


def prompt(message: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default not in (None, "") else ""
    try:
        value = input(f"{message}{suffix}: ").strip()
    except EOFError:
        return default or ""
    return default if value == "" and default is not None else value


def print_rows(rows: list[GameRow], limit: int = 20) -> None:
    if not rows:
        print("没有找到游戏。")
        return
    print(f"{'#':>2} {'score':>7} {'time':>8} {'run':<3} {'latest':<16} {'src':<8} {'company':<18} title / path")
    print("-" * 128)
    for index, row in enumerate(rows[:limit], start=1):
        latest = row.latest.strftime("%Y-%m-%d %H:%M") if row.latest else "-"
        title = row.display_name or row.title
        path = row.path if row.path != title else ""
        suffix = f"  ({path})" if path else ""
        run_flag = "LE" if row.launch_exe and row.launch_method == "locale_emulator" else ("yes" if row.launch_exe else "-")
        print(
            f"{index:>2} {format_score(row.score):>7} {format_duration(row.play_seconds):>8} "
            f"{run_flag:<3} {latest:<16} {row.source[:8]:<8} {row.company[:18]:<18} {title}{suffix}"
        )


def latest_rows(rows: list[GameRow], limit: int) -> list[GameRow]:
    with_activity = [row for row in rows if row.latest]
    return sorted(with_activity, key=lambda row: (row.latest or datetime.min, row.hits), reverse=True)[:limit]


def history_window(start_value: str | None, end_value: str | None) -> tuple[datetime | None, datetime | None]:
    start = parse_history_date(start_value) if start_value else None
    end = parse_history_date(end_value) + timedelta(days=1) if end_value else None
    return start, end


def choose_game(args: argparse.Namespace, rows: list[GameRow]) -> GameRow | None:
    if args.game_id:
        for row in rows:
            if row.game_id == args.game_id:
                return row
        print(f"没有找到 game id: {args.game_id}")
        return None

    if args.query or args.company:
        candidates = sort_rows(filter_rows(rows, args.query or "", args.company or ""))
        if not candidates:
            print("没有找到匹配的游戏。")
            return None
    else:
        candidates = latest_rows(rows, args.latest_count)
        if not candidates:
            candidates = sort_rows(rows)[: args.latest_count]

    print("选择要记录/修改的游戏：")
    print_rows(candidates, limit=args.limit)
    print("  S. 重新搜索")
    print("  Q. 取消")

    while True:
        choice = prompt("选择序号", "1").casefold()
        if choice == "q":
            return None
        if choice == "s":
            query = prompt("名称/别名/路径关键词")
            company = prompt("会社关键词（可留空）")
            candidates = sort_rows(filter_rows(rows, query, company))
            print_rows(candidates, limit=args.limit)
            continue
        if choice.isdigit():
            index = int(choice)
            if 1 <= index <= min(len(candidates), args.limit):
                return candidates[index - 1]
        print("请输入序号、S 或 Q。")


def parse_aliases(value: str) -> list[str]:
    return [part.strip() for part in value.replace("，", ",").split(",") if part.strip()]


def choose_launch_exe(row: GameRow) -> str:
    if not row.exe_paths:
        return prompt("启动EXE路径（没有自动候选，可留空）", row.launch_exe)

    print("候选 EXE：")
    for index, exe_path in enumerate(row.exe_paths, start=1):
        marker = " *" if exe_path == row.launch_exe else ""
        print(f"  {index}. {exe_path}{marker}")
    print("  C. 清除启动项")
    print("  M. 手动输入路径")

    default = ""
    if row.launch_exe in row.exe_paths:
        default = str(row.exe_paths.index(row.launch_exe) + 1)
    elif row.exe_paths:
        default = "1"

    while True:
        choice = prompt("启动EXE（序号/C/M，留空保留）", default if not row.launch_exe else "").casefold()
        if not choice:
            return row.launch_exe
        if choice == "c":
            return ""
        if choice == "m":
            return prompt("启动EXE路径", row.launch_exe)
        if choice.isdigit():
            index = int(choice)
            if 1 <= index <= len(row.exe_paths):
                return row.exe_paths[index - 1]
        print("请输入候选序号、C 或 M。")


def choose_launch_method(row: GameRow) -> str:
    current = normalize_launch_method(row.launch_method)
    default = "2" if current == "locale_emulator" else "1"
    print("启动方式：")
    print("  1. 普通启动")
    print("  2. Locale Emulator 转区启动")
    while True:
        choice = prompt("启动方式（1/2，留空保留）", default).casefold()
        if choice in {"", "1", "direct", "普通"}:
            return "direct"
        if choice in {"2", "le", "locale", "locale_emulator", "转区"}:
            return "locale_emulator"
        print("请输入 1 或 2。")


def library_item_from_row(row: GameRow, now: str, existing: dict | None = None) -> dict:
    item = dict(existing or {})
    item.setdefault("created_at", now)
    item.update(
        {
            "root": row.root,
            "path": row.path,
            "company": row.company,
            "title": row.title,
            "display_name": row.display_name.strip(),
            "aliases": row.aliases,
            "exe_paths": row.exe_paths,
            "launch_exe": row.launch_exe,
            "launch_method": normalize_launch_method(row.launch_method),
            "guide_note": row.guide_note,
            "open_guide_on_launch": row.open_guide_on_launch,
            "launch_translator_on_launch": row.launch_translator_on_launch,
            "save_locations": normalize_save_locations(row.save_locations),
            "source": row.source,
            "score": row.score,
            "play_seconds": max(0, int(row.play_seconds or 0)),
            "play_sessions": normalize_play_sessions(row.play_sessions),
            "analysis_notes": row.analysis_notes,
            "notes": row.notes,
            "deleted": row.deleted,
            "updated_at": now,
        }
    )
    item.pop("launch_helpers", None)
    if row.deleted:
        item["deleted_at"] = now
    else:
        item.pop("deleted_at", None)
    return item


def edit_game(row: GameRow, args: argparse.Namespace) -> GameRow | None:
    print()
    print("当前游戏信息：")
    print(f"  路径    : {row.path}")
    print(f"  根目录  : {row.root}")
    print(f"  会社    : {row.company}")
    print(f"  标题    : {row.title}")
    print(f"  显示名  : {row.display_name or '（自动使用原名）'}")
    print(f"  别名    : {', '.join(row.aliases) if row.aliases else '-'}")
    print(f"  来源    : {row.source}")
    print(f"  EXE     : {', '.join(row.exe_paths[:5]) if row.exe_paths else '-'}")
    print(f"  启动EXE : {row.launch_exe or '-'}")
    print(f"  启动方式: {'Locale Emulator' if row.launch_method == 'locale_emulator' else '普通启动'}")
    print(f"  攻略笔记: {row.guide_note or '-'}")
    print(f"  启动笔记: {'是' if row.open_guide_on_launch else '否'}")
    print(f"  翻译器  : {'启动时打开' if row.launch_translator_on_launch else '不自动打开'}")
    print("  存档位置:")
    save_locations = normalize_save_locations(row.save_locations)
    if save_locations:
        for location in save_locations:
            status = "已确认" if location.get("confirmed") else "未确认"
            print(f"    - [{status}] {location['path']}")
    else:
        print("    -")
    print(f"  当前评分: {format_score(row.score)}")
    print(f"  游戏时间: {format_duration(row.play_seconds)}")
    if row.notes:
        print(f"  备注    : {row.notes}")
    print()

    action = prompt("操作：回车=修改游戏信息，D=删除条目，Q=取消", "").casefold()
    if action == "q":
        return None
    if action == "d":
        confirm_delete = prompt("删除后会隐藏该条目并保留排除记录，确认？y/N", "N").casefold()
        if confirm_delete.startswith("y"):
            row.deleted = True
            return row
        return None

    row.company = prompt("会社", row.company)
    row.title = prompt("标题", row.title)
    display_name = prompt("显示名（留空保留，输入 /原名 恢复默认）", row.display_name).strip()
    row.display_name = "" if display_name == "/原名" else display_name
    row.aliases = parse_aliases(prompt("别名（逗号分隔）", ", ".join(row.aliases)))
    row.launch_exe = choose_launch_exe(row)
    if row.launch_exe and row.launch_exe not in row.exe_paths:
        row.exe_paths.append(row.launch_exe)
    row.launch_method = choose_launch_method(row)
    row.guide_note = prompt("攻略笔记路径或URL（留空保留）", row.guide_note)
    open_guide = prompt("启动游戏时同时打开攻略笔记？y/N", "Y" if row.open_guide_on_launch else "N").casefold()
    row.open_guide_on_launch = open_guide.startswith("y")
    open_translator = prompt(
        "启动游戏时同时打开 LunaTranslator？y/N",
        "Y" if row.launch_translator_on_launch else "N",
    ).casefold()
    row.launch_translator_on_launch = open_translator.startswith("y")
    print("存档位置输入格式：分号分隔；前缀 ? 表示未确认；留空保留；输入 C 清空。")
    raw_locations = prompt("存档位置")
    if raw_locations.casefold() == "c":
        row.save_locations = []
    elif raw_locations:
        row.save_locations = parse_save_locations(raw_locations)

    score_value = getattr(args, "score", None)
    while score_value is None:
        default_score = "" if row.score is None else format_score(row.score)
        raw = prompt("评分（0-100，留空保留）", default_score)
        if raw == "":
            break
        try:
            score_value = parse_score(raw)
        except ValueError as exc:
            print(f"评分无效：{exc}")
    if score_value is not None:
        row.score = float(score_value)

    raw_play_time = prompt("累计游戏时间（小时，留空保留）")
    if raw_play_time:
        try:
            row.play_seconds = parse_play_hours(raw_play_time)
        except ValueError as exc:
            print(f"游戏时间无效：{exc}")

    row.notes = prompt("备注", row.notes)
    confirm = prompt("保存？Y/n", "Y").casefold()
    if confirm.startswith("n"):
        return None
    return row


def command_record(args: argparse.Namespace) -> int:
    library = load_library(args.library)
    rows = list(build_catalog(args, library).values())
    row = choose_game(args, rows)
    if row is None:
        print("已取消。")
        return 0

    existing = library.setdefault("games", {}).get(row.game_id)
    edited = edit_game(row, args)
    if edited is None:
        print("已取消。")
        return 0

    now = datetime.now().isoformat(timespec="seconds")
    library["games"][edited.game_id] = library_item_from_row(edited, now, existing)
    save_library(args.library, library)
    if edited.deleted:
        print(f"已删除/隐藏：{edited.display_name or edited.title or edited.path}。排除记录已保留，刷新后不会自动恢复同一条目。")
        print(f"游戏库：{tool_paths.display_path(args.library)}")
        return 0
    print(f"已保存：{edited.display_name or edited.title or edited.path} = {format_score(edited.score)}")
    print(f"游戏库：{tool_paths.display_path(args.library)}")
    return 0


def run_game_analysis_menu(row: GameRow) -> None:
    script = Path(__file__).resolve().with_name("engine_analysis_workbench.py")
    tools_dir = script.parent.parent
    args = [
        sys.executable,
        str(script),
        "--game-root",
        row.root,
        "--game-path",
        row.path,
        "--display-name",
        row.display_name or row.title or row.path,
        "--game-id",
        row.game_id,
        "--engine",
        row.engine,
    ]
    for location in normalize_save_locations(row.save_locations):
        args.extend(["--save-location", str(location["path"])])
    for exe_path in row.exe_paths[:8]:
        args.extend(["--exe", exe_path])
    args.append("menu")
    subprocess.run(args, cwd=str(tools_dir))


def show_game_analysis_menu(row: GameRow) -> None:
    run_game_analysis_menu(row)


def choose_selected_row_action(row: GameRow) -> str:
    print()
    print(f"已选择：{row.display_name or row.title or row.path}")
    print("  M. 修改游戏信息")
    print("  A. 游戏程序和资源分析")
    print("  Q. 取消")
    while True:
        choice = prompt("选择操作", "M").casefold()
        if choice in {"", "m", "modify", "edit"}:
            return "modify"
        if choice in {"a", "analysis", "analyze"}:
            return "analysis"
        if choice in {"q", "quit", "cancel"}:
            return "cancel"
        print("请输入 M、A 或 Q。")


def command_search(args: argparse.Namespace) -> int:
    library = load_library(args.library)
    catalog = build_catalog(args, library)
    rows = list(catalog.values())
    try:
        history_start, history_end = history_window(args.history_start, args.history_end)
    except ValueError as exc:
        print(f"历史日期无效：{exc}")
        return 1
    filtered = sort_rows(
        filter_rows(
            rows,
            args.query or "",
            args.company or "",
            args.min_score,
            args.max_score,
            args.min_hours,
            args.max_hours,
            history_start,
            history_end,
        ),
        args.sort,
    )
    if args.rated_only:
        filtered = [row for row in filtered if row.score is not None]

    if not filtered:
        print("没有找到游戏记录。")
        return 0

    print(f"找到 {len(filtered)} 条游戏记录：")
    print_rows(filtered, limit=args.limit)
    if args.edit:
        row = choose_game_for_edit(filtered, args.limit)
        if row is None:
            return 0
        action = choose_selected_row_action(row)
        if action == "cancel":
            return 0
        if action == "analysis":
            show_game_analysis_menu(row)
            return 0
        existing = library.setdefault("games", {}).get(row.game_id)
        edited = edit_game(row, args)
        if edited is None:
            print("已取消。")
            return 0
        now = datetime.now().isoformat(timespec="seconds")
        library["games"][edited.game_id] = library_item_from_row(edited, now, existing)
        save_library(args.library, library)
        if edited.deleted:
            print(f"已删除/隐藏：{edited.display_name or edited.title or edited.path}。排除记录已保留。")
            return 0
        print(f"已保存：{edited.display_name or edited.title or edited.path} = {format_score(edited.score)}")
    return 0


def resolve_launch_path(row: GameRow) -> Path:
    return tool_paths.resolve_game_path(row.launch_exe, row.root, row.path)


def resolve_row_path(row: GameRow, value: str) -> Path:
    return tool_paths.resolve_game_path(value, row.root, row.path)


def launch_command(row: GameRow, exe_path: Path, config: dict) -> list[str] | None:
    method = normalize_launch_method(row.launch_method)
    if method == "locale_emulator":
        leproc = find_leproc(config)
        if leproc is None:
            print("没有找到 Locale Emulator 的 LEProc.exe。请在 config.json 的 locale_emulator.leproc_path 中设置。")
            return None
        return [str(leproc), *locale_emulator_arguments(config), str(exe_path)]
    return [str(exe_path)]


def confirm_launch_path(row: GameRow, exe_path: Path, command: list[str]) -> bool:
    print_launch_target(row, exe_path, command)
    try:
        answer = input("确认启动这个路径？Y/n: ").strip().casefold()
    except EOFError:
        return False
    return not answer.startswith("n")


def print_launch_target(row: GameRow, exe_path: Path, command: list[str]) -> None:
    config = tool_paths.load_config()
    print(f"启动：{row.display_name or row.title or row.path}")
    print(f"EXE ：{exe_path}")
    print(f"方式：{'Locale Emulator' if row.launch_method == 'locale_emulator' else '普通启动'}")
    if row.launch_method == "locale_emulator":
        profile = tool_paths.locale_emulator_profile_label(config)
        if profile:
            print(f"配置：{profile}")
    if row.guide_note and row.open_guide_on_launch:
        print(f"攻略：{row.guide_note}")
    if row.launch_translator_on_launch:
        translator = translator_path(config)
        print(f"翻译：{translator if translator else '未找到 LunaTranslator.exe'}")
    print(f"命令：{' '.join(command)}")


def open_guide_note(row: GameRow) -> None:
    note = row.guide_note.strip()
    if not note or not row.open_guide_on_launch:
        return
    try:
        if hasattr(os, "startfile"):
            os.startfile(note)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", note])
    except OSError as exc:
        print(f"攻略笔记打开失败：{exc}")


def open_translator(row: GameRow) -> None:
    if not row.launch_translator_on_launch:
        return
    config = tool_paths.load_config()
    path = translator_path(config)
    if path is None:
        print("没有找到 LunaTranslator.exe。请在 config.json 的 translator.path 中设置。")
        return
    try:
        subprocess.Popen([str(path)], cwd=str(path.parent))
        print(f"已启动 LunaTranslator：{path}")
    except OSError as exc:
        print(f"LunaTranslator 启动失败：{exc}")


def wait_for_process_name(exe_name: str) -> None:
    if os.name != "nt":
        return
    deadline = time.time() + 30
    has_seen_process = False
    while True:
        result = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {exe_name}"],
            capture_output=True,
            text=True,
            errors="replace",
        )
        is_running = exe_name.casefold() in result.stdout.casefold()
        if is_running:
            has_seen_process = True
        if not is_running and (has_seen_process or time.time() >= deadline):
            return
        try:
            time.sleep(5)
        except KeyboardInterrupt:
            return


def launch_row(row: GameRow, dry_run: bool = False, no_wait: bool = False) -> tuple[int, int, dict[str, object] | None]:
    if not row.launch_exe:
        print("这个游戏还没有设置启动 EXE。")
        return 1, 0, None

    exe_path = resolve_launch_path(row)
    root = tool_paths.workspace_game_root(row.root, row.path)
    if root.is_dir() and not tool_paths.scan_root_available(root):
        print(f"游戏库身份标记不匹配：{root}")
        return 1, 0, None
    if is_resource_helper(exe_path.name):
        print(f"当前设置为辅助工具，请在游戏信息中重新选择启动程序：{exe_path.name}")
        return 1, 0, None
    if not exe_path.exists():
        print(f"启动 EXE 不存在：{exe_path}")
        return 1, 0, None

    config = tool_paths.load_config()
    command = launch_command(row, exe_path, config)
    if command is None:
        return 1, 0, None

    if dry_run:
        print_launch_target(row, exe_path, command)
        return 0, 0, None
    if not confirm_launch_path(row, exe_path, command):
        print("已取消启动。")
        return 0, 0, None

    open_guide_note(row)
    open_translator(row)

    try:
        try:
            process = subprocess.Popen(command, cwd=str(exe_path.parent))
        except OSError as exc:
            if os.name != "nt" or getattr(exc, "winerror", None) != 740:
                raise
            print("此启动程序需要管理员权限，Windows 将显示 UAC 确认窗口。")
            process = windows_launch.run_elevated(command, cwd=str(exe_path.parent))
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1223:
            print("已取消管理员启动，本次不会累计游戏时间。")
        else:
            print(f"游戏启动失败：{exc}\n启动 EXE：{exe_path}")
        return 1, 0, None

    # Starting the clock after launch excludes time spent answering the UAC prompt.
    start = datetime.now()
    started_at = time.monotonic()
    print(f"已开始计时：{start:%Y-%m-%d %H:%M:%S}")
    try:
        if no_wait:
            print("已启动但未等待退出，本次不会累计游戏时间。")
            return 0, 0, None
        exit_code = process.wait()
        if exit_code == 0 and row.launch_method == "locale_emulator":
            wait_for_process_name(exe_path.name)
    except OSError as exc:
        print(f"无法确认游戏退出，本次未累计时间：{exc}")
        return 1, 0, None
    except KeyboardInterrupt:
        print("\n已停止等待，本次未累计时间。")
        return 0, 0, None
    finally:
        if isinstance(process, windows_launch.ElevatedProcess):
            process.close()
    end = datetime.now()
    seconds = max(0, int(time.monotonic() - started_at))
    if exit_code != 0:
        print(f"游戏进程异常退出，退出码：{exit_code} (0x{exit_code & 0xFFFFFFFF:08X})。")
        if seconds < 10:
            print("启动后不足 10 秒即异常退出，本次不会累计游戏时间。")
            return 1, 0, None
        print("已保留退出前的游玩时间。")
    session = {
        "start": start.isoformat(timespec="seconds"),
        "end": end.isoformat(timespec="seconds"),
        "seconds": seconds,
        "method": normalize_launch_method(row.launch_method),
    }
    print(f"本次游戏时间：{format_duration(seconds)}")
    return 0, seconds, session


def command_launch(args: argparse.Namespace) -> int:
    library = load_library(args.library)
    rows = list(build_catalog(args, library).values())
    filtered = sort_rows(filter_rows(rows, args.query or "", args.company or ""))
    if args.launchable_only or not args.query:
        filtered = [row for row in filtered if row.launch_exe]

    if not filtered:
        print("没有找到已设置启动 EXE 的游戏。可以先用“记录/修改游戏信息”设置启动EXE。")
        return 0

    print("选择要启动的游戏：")
    print_rows(filtered, limit=args.limit)
    row = choose_game_for_edit(filtered, args.limit)
    if row is None:
        return 0

    if not row.launch_exe:
        print("该条目还没有启动 EXE。")
        if prompt("现在设置？Y/n", "Y").casefold().startswith("n"):
            return 0
        existing = library.setdefault("games", {}).get(row.game_id)
        edited = edit_game(row, args)
        if edited is None:
            print("未设置启动 EXE。")
            return 0
        now = datetime.now().isoformat(timespec="seconds")
        library["games"][edited.game_id] = library_item_from_row(edited, now, existing)
        save_library(args.library, library)
        if edited.deleted:
            print(f"已删除/隐藏：{edited.display_name or edited.title or edited.path}。排除记录已保留。")
            return 0
        if not edited.launch_exe:
            print("未设置启动 EXE。")
            return 0
        row = edited

    code, seconds, session = launch_row(row, dry_run=args.dry_run, no_wait=args.no_wait)
    if code != 0 or seconds <= 0 or session is None:
        return code

    now = datetime.now().isoformat(timespec="seconds")
    existing = library.setdefault("games", {}).get(row.game_id)
    row.play_seconds = max(0, int(row.play_seconds or 0)) + seconds
    row.play_sessions = [*normalize_play_sessions(row.play_sessions), session]
    library["games"][row.game_id] = library_item_from_row(row, now, existing)
    save_library(args.library, library)
    print(f"累计游戏时间：{format_duration(row.play_seconds)}")
    print(f"游戏库：{tool_paths.display_path(args.library)}")
    return code


def choose_game_for_edit(rows: list[GameRow], limit: int) -> GameRow | None:
    shown = rows[:limit]
    if not shown:
        return None
    print()
    print("输入序号可选择条目，直接回车返回。")
    while True:
        choice = prompt("修改哪一项", "")
        if not choice:
            return None
        if choice.isdigit():
            index = int(choice)
            if 1 <= index <= len(shown):
                return shown[index - 1]
        print("请输入列表中的序号，或直接回车返回。")


def build_parser() -> argparse.ArgumentParser:
    config = tool_paths.load_config()
    default_latest_count = int(config.get("rating", {}).get("latest_count", 3))
    default_include_profile_dirs = bool(config.get("include_profile_dirs", False))

    parser = argparse.ArgumentParser(description="Record and search game metadata/ratings.")
    parser.add_argument("--library", type=Path, default=default_library_path(), help="Game library JSON file.")
    parser.add_argument(
        "--root",
        action="append",
        default=[],
        help="Game root. Can be used multiple times. Default: config.json game_roots.",
    )
    parser.add_argument("--cache", type=Path, default=played.default_cache_path(), help="Save/activity cache file.")
    parser.add_argument(
        "--include-profile-dirs",
        action="store_true",
        default=default_include_profile_dirs,
        help="Also use AppData, LocalLow, Saved Games, and Documents as save-activity clues.",
    )
    parser.add_argument(
        "--manual-external-saves",
        action="store_true",
        help="For profile-dir saves, only use save locations already recorded in game info.",
    )
    parser.add_argument("--refresh-cache", action="store_true", help="Refresh save cache before searching games.")
    parser.add_argument("--rebuild-cache", action="store_true", help="Rebuild save cache before searching games.")

    subparsers = parser.add_subparsers(dest="command", required=True)

    record = subparsers.add_parser("record", help="Record or update game info/rating.")
    record.add_argument("query", nargs="?", help="Name/path/alias keyword. If omitted, latest save activity is shown.")
    record.add_argument("--company", help="Company keyword.")
    record.add_argument("--game-id", help="Exact game id from the library/cache.")
    record.add_argument("--score", type=parse_score, help="Score from 0 to 100.")
    record.add_argument("--latest-count", type=int, default=default_latest_count, help="Latest-save candidates to show.")
    record.add_argument("--limit", type=int, default=20, help="Search result rows to show.")
    record.set_defaults(func=command_record)

    search = subparsers.add_parser("search", help="Search games by name/company/score range.")
    search.add_argument("query", nargs="?", help="Name/path/alias keyword.")
    search.add_argument("--company", help="Company keyword.")
    search.add_argument("--min-score", type=parse_score, help="Minimum score.")
    search.add_argument("--max-score", type=parse_score, help="Maximum score.")
    search.add_argument("--min-hours", type=parse_hours_filter, help="Minimum recorded play time in hours.")
    search.add_argument("--max-hours", type=parse_hours_filter, help="Maximum recorded play time in hours.")
    search.add_argument("--history-start", help="Only show games with latest save/activity on or after this date.")
    search.add_argument("--history-end", help="Only show games with latest save/activity on or before this date.")
    search.add_argument(
        "--sort",
        choices=("default", "name", "score", "time", "history"),
        default="default",
        help="Sort result rows.",
    )
    search.add_argument("--rated-only", action="store_true", help="Only show games with a saved rating.")
    search.add_argument("--edit", action="store_true", help="After listing results, choose one to edit.")
    search.add_argument("--limit", type=int, default=50, help="Maximum rows to show.")
    search.set_defaults(func=command_search)

    launch = subparsers.add_parser("launch", help="Launch a game with configured launch_exe.")
    launch.add_argument("query", nargs="?", help="Name/path/alias keyword.")
    launch.add_argument("--company", help="Company keyword.")
    launch.add_argument("--limit", type=int, default=30, help="Maximum rows to show.")
    launch.add_argument("--launchable-only", action="store_true", help="Only show games with launch_exe.")
    launch.add_argument("--dry-run", action="store_true", help="Print launch target without starting it.")
    launch.add_argument("--no-wait", action="store_true", help="Start the game and return immediately without timing.")
    launch.set_defaults(func=command_launch)

    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    if hasattr(args, "latest_count") and args.latest_count < 1:
        parser.error("--latest-count must be >= 1")
    if hasattr(args, "limit") and args.limit < 1:
        parser.error("--limit must be >= 1")
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
