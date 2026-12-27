#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Iterable

import tool_paths

DEFAULT_MIN_SCORE = 7
CACHE_VERSION = 1
CACHE_FILE_NAME = "find_played_games_cache.json"

SAVE_SEGMENT_RE = re.compile(
    r"^(?:save|saves|savedata.*|save[ _.\-]?data.*|userdata.*|"
    r"user[ _.\-]?data.*|profile|profiles|.*\u30bb\u30fc\u30d6.*|.*\u5b58\u6863.*)$",
    re.IGNORECASE,
)
SAVE_PATH_RE = re.compile(
    r"(?:^|[\\/])(?:save|saves|savedata[^\\/]*|save[ _.\-]?data[^\\/]*|"
    r"userdata[^\\/]*|user[ _.\-]?data[^\\/]*|profile|profiles|"
    r"[^\\/]*\u30bb\u30fc\u30d6[^\\/]*|[^\\/]*\u5b58\u6863[^\\/]*)(?:[\\/]|$)",
    re.IGNORECASE,
)
SAVE_WORD_RE = re.compile(
    r"(?:save|autosave|auto|quick|qsave|system|global|persistent|profile|"
    r"slot|bookmark|readflag|seen|record|config|option|envdata|sysdata)",
    re.IGNORECASE,
)
LOW_CONFIDENCE_PATH_RE = re.compile(
    r"(?:^|[\\/])(?:patch|backup|crack|download|setup|installer|unpack|temp|"
    r"tmp|cache|logs?|screenshots?|__pycache__)(?:[\\/]|$)|"
    r"\u5168\s*cg|\u5b58\u6863.*\u5907\u4efd|\u5907\u4efd|"
    r"\u8865\u4e01|\u7834\u89e3",
    re.IGNORECASE,
)

SAVE_EXT_SCORES = {
    ".sav": 8,
    ".save": 8,
    ".savegame": 8,
    ".rpgsave": 8,
    ".rvdata": 8,
    ".rvdata2": 8,
    ".rvdata3": 8,
    ".ksd": 8,
    ".asd": 8,
    ".svd": 8,
    ".sud": 8,
    ".gdb": 7,
    ".slot": 7,
    ".lsd": 7,
    ".ssg": 7,
    ".ngsave": 7,
    ".sol": 6,
    ".dat": 5,
    ".data": 5,
    ".bin": 4,
    ".ini": 3,
    ".cfg": 3,
    ".json": 3,
    ".xml": 3,
    ".txt": 2,
    ".bak": 1,
    ".log": 1,
}
THUMBNAIL_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
NOISE_EXTS = {
    ".exe",
    ".dll",
    ".ocx",
    ".sys",
    ".ttf",
    ".otf",
    ".xp3",
    ".arc",
    ".pak",
    ".pck",
    ".rpa",
    ".rpy",
    ".rpyc",
    ".mp4",
    ".webm",
    ".avi",
    ".mkv",
    ".mp3",
    ".ogg",
    ".wav",
    ".flac",
    ".m4a",
    ".zip",
    ".rar",
    ".7z",
    ".iso",
    ".msi",
    ".cab",
    ".pdf",
    ".html",
    ".htm",
    ".lnk",
}
SKIP_DIR_NAMES = {
    ".git",
    ".hg",
    ".svn",
    ".agents",
    ".codex",
    "00_tools",
    "0tools",
    "tools",
    "$recycle.bin",
    "system volume information",
    "node_modules",
    "__pycache__",
}
ASSET_DIR_RE = re.compile(
    r"^(?:movie.*|video.*|bgm|music|voice.*|voices|sound|audio|image.*|"
    r"picture.*|sprite.*|font.*|locale.*|manual|docs?|wallpaper.*|op|ed|"
    r"plugin.*|\u5b57\u4f53)$",
    re.IGNORECASE,
)
LOW_CONFIDENCE_DIR_RE = re.compile(
    r"(?:patch|backup|crack|download|setup|installer|unpack|temp|tmp|cache|"
    r"logs?|screenshots?|\u8865\u4e01|\u5907\u4efd|\u7834\u89e3)",
    re.IGNORECASE,
)
ENGINE_CONTAINER_SEGMENTS = {
    "game",
    "www",
    "dat",
    "data",
    "gamedata",
    "startdata",
    "steamemu",
    "steam_emu",
    "local",
}
GENERIC_MATCH_TOKENS = {
    "cache",
    "config",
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
class Evidence:
    mtime: datetime
    score: int
    rel_path: str
    size: int
    reasons: tuple[str, ...]


@dataclass
class Bucket:
    root: str
    game: str
    score: int = 0
    hits: int = 0
    save_hits: int = 0
    latest: datetime | None = None
    samples: list[Evidence] = field(default_factory=list)

    def add(self, evidence: Evidence, looks_like_save: bool) -> None:
        self.score += max(evidence.score, 0)
        self.hits += 1
        if looks_like_save:
            self.save_hits += 1
        if self.latest is None or evidence.mtime > self.latest:
            self.latest = evidence.mtime
        self.samples.append(evidence)
        if len(self.samples) > 30:
            self.samples.sort(key=lambda item: (item.score, item.mtime), reverse=True)
            del self.samples[30:]


def parse_target_date(value: str) -> datetime:
    value = value.strip()
    formats = ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y%m%d")
    for fmt in formats:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            pass

    match = re.fullmatch(r"(\d{4})\D+(\d{1,2})\D+(\d{1,2})\D*", value)
    if match:
        year, month, day = (int(part) for part in match.groups())
        return datetime(year, month, day)

    raise ValueError(
        f"Cannot parse date: {value!r}. Try 2025-05-01, 2025/5/1, or 20250501."
    )


def compute_date_window(args: argparse.Namespace, target: datetime) -> tuple[datetime, datetime, int]:
    before_days = args.before_days if args.before_days is not None else args.days
    after_days = args.after_days if args.after_days is not None else args.days

    if before_days < 0:
        raise ValueError("--before-days must be >= 0")
    if after_days < 0:
        raise ValueError("--after-days must be >= 0")

    if args.start_date:
        start_date = parse_target_date(args.start_date).date()
    else:
        start_date = target.date() - timedelta(days=before_days)

    if args.end_date:
        end_date = parse_target_date(args.end_date).date()
    else:
        end_date = target.date() + timedelta(days=after_days)

    if start_date > end_date:
        raise ValueError("--start-date must be earlier than or equal to --end-date")

    start = datetime.combine(start_date, time.min)
    end = datetime.combine(end_date + timedelta(days=1), time.min)
    score_days = max(
        abs((target.date() - start_date).days),
        abs((end_date - target.date()).days),
        before_days,
        after_days,
    )
    return start, end, score_days


def iter_scan_roots(args: argparse.Namespace) -> list[Path]:
    roots = [Path(root).expanduser() for root in args.root]

    if args.include_profile_dirs:
        env = os.environ
        profile_candidates = [
            env.get("APPDATA"),
            env.get("LOCALAPPDATA"),
            Path(env.get("USERPROFILE", "")) / "AppData" / "LocalLow"
            if env.get("USERPROFILE")
            else None,
            Path(env.get("USERPROFILE", "")) / "Saved Games"
            if env.get("USERPROFILE")
            else None,
            Path(env.get("USERPROFILE", "")) / "Documents"
            if env.get("USERPROFILE")
            else None,
        ]
        roots.extend(Path(item).expanduser() for item in profile_candidates if item)

    resolved: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = root_cache_key(root)
        if key in seen or not root.exists() or not root.is_dir():
            continue
        seen.add(key)
        resolved.append(root)
    return resolved


def is_candidate_file_name(name: str) -> bool:
    path = Path(name)
    ext = path.suffix.lower()
    has_save_word = bool(SAVE_WORD_RE.search(name))
    if has_save_word:
        return True
    if ext in {".sav", ".save", ".savegame", ".rpgsave", ".rvdata", ".rvdata2", ".rvdata3"}:
        return True
    if ext in {".ksd", ".asd", ".svd", ".sud", ".gdb", ".slot", ".lsd", ".ssg", ".ngsave", ".sol"}:
        return True
    return False


def should_skip_dir(name: str, parent_is_save_dir: bool) -> bool:
    lowered = name.lower()
    if lowered in SKIP_DIR_NAMES or lowered.endswith(".tmp") or lowered.endswith(".bak"):
        return True
    if parent_is_save_dir or is_save_segment(name):
        return False
    if LOW_CONFIDENCE_DIR_RE.search(name):
        return True
    if ASSET_DIR_RE.match(name):
        return True
    return False


def walk_candidate_files(root: Path, all_files: bool) -> Iterable[Path]:
    stack: list[tuple[Path, bool]] = [(root, False)]
    while stack:
        current_path, parent_is_save_dir = stack.pop()
        try:
            with os.scandir(current_path) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if should_skip_dir(entry.name, parent_is_save_dir):
                                continue
                            child_is_save_dir = parent_is_save_dir or is_save_segment(entry.name)
                            stack.append((Path(entry.path), child_is_save_dir))
                        elif entry.is_file(follow_symlinks=False):
                            if all_files or parent_is_save_dir or is_candidate_file_name(entry.name):
                                yield Path(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue


def rel_key(path: Path) -> str:
    if str(path) == ".":
        return ""
    return path.as_posix()


def rel_path_from_key(key: str) -> Path:
    if not key:
        return Path(".")
    return Path(*key.split("/"))


def path_for_key(root: Path, key: str) -> Path:
    return root if not key else root / rel_path_from_key(key)


def safe_stat(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except OSError:
        return None


def safe_dir_stat(path: Path) -> os.stat_result | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat if path.is_dir() else None


def path_text(path: Path) -> str:
    return str(path).replace("/", "\\")


def normalize_match_text(value: str) -> str:
    return " ".join(value.strip().casefold().replace("\\", "/").split())


def token_has_name_value(token: str) -> bool:
    compact = token.replace("/", "").replace(" ", "")
    if token in GENERIC_MATCH_TOKENS or compact in GENERIC_MATCH_TOKENS:
        return False
    return len(compact) >= 4 or (len(compact) >= 2 and any(ord(char) > 127 for char in compact))


def add_known_game_token(tokens: set[str], value: str) -> None:
    token = normalize_match_text(value).strip("/")
    if token and token_has_name_value(token):
        tokens.add(token)


def is_save_segment(segment: str) -> bool:
    return bool(SAVE_SEGMENT_RE.match(segment))


def infer_game_name(rel_path: Path) -> str:
    parts = rel_path.parts
    if not parts:
        return "."

    dir_parts = parts[:-1] if len(parts) > 1 else parts
    marker_index = -1
    for index, segment in enumerate(dir_parts):
        if is_save_segment(segment):
            marker_index = index
            break

    if marker_index >= 0:
        stop = marker_index
        while stop > 0 and dir_parts[stop - 1].lower() in ENGINE_CONTAINER_SEGMENTS:
            stop -= 1
        if stop <= 0:
            stop = 1
        return str(Path(*parts[:stop]))

    if len(parts) >= 2:
        return str(Path(parts[0], parts[1]))
    return parts[0]


def add_game_path_tokens(tokens: set[str], value: str) -> None:
    text = value.replace("\\", "/").strip("/")
    if not text:
        return
    parts = [part for part in text.split("/") if part]
    if len(parts) >= 2:
        add_known_game_token(tokens, "/".join(parts[:2]))
        add_known_game_token(tokens, parts[1])
    elif parts:
        add_known_game_token(tokens, parts[0])
    add_known_game_token(tokens, text)
    if len(parts) > 2:
        add_known_game_token(tokens, parts[-1])


def load_library_match_tokens(save_locations_only: bool = False) -> set[str]:
    path = tool_paths.resource_path("game_library.json")
    tokens: set[str] = set()
    if not path.exists():
        return tokens
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return tokens

    games = data.get("games", {}) if isinstance(data, dict) else {}
    if not isinstance(games, dict):
        return tokens

    for item in games.values():
        if not isinstance(item, dict) or item.get("deleted"):
            continue
        if not save_locations_only:
            for key in ("path", "title", "display_name", "name"):
                value = item.get(key)
                if isinstance(value, str):
                    add_game_path_tokens(tokens, value)
            aliases = item.get("aliases")
            if isinstance(aliases, list):
                for alias in aliases:
                    if isinstance(alias, str):
                        add_known_game_token(tokens, alias)
        locations = item.get("save_locations")
        if isinstance(locations, list):
            for location in locations:
                if isinstance(location, str):
                    add_game_path_tokens(tokens, location)
                elif isinstance(location, dict) and isinstance(location.get("path"), str):
                    add_game_path_tokens(tokens, location["path"])
    return tokens


def add_cached_game_dir_tokens(tokens: set[str], root_cache: dict) -> None:
    dirs = root_cache.get("dirs", {})
    if not isinstance(dirs, dict):
        return
    for rel in dirs:
        if isinstance(rel, str):
            add_game_path_tokens(tokens, rel)


def add_live_game_dir_tokens(tokens: set[str], root: Path) -> None:
    try:
        with os.scandir(root) as entries:
            first_level = [entry for entry in entries if entry.is_dir(follow_symlinks=False)]
    except OSError:
        return

    for entry in first_level:
        if should_skip_dir(entry.name, False):
            continue
        add_game_path_tokens(tokens, entry.name)
        try:
            with os.scandir(entry.path) as child_entries:
                for child in child_entries:
                    if child.is_dir(follow_symlinks=False) and not should_skip_dir(child.name, False):
                        add_game_path_tokens(tokens, f"{entry.name}/{child.name}")
        except OSError:
            continue


def collect_known_game_tokens(args: argparse.Namespace, primary_roots: list[Path]) -> set[str]:
    auto_match_external = bool(tool_paths.load_config().get("auto_match_external_saves", True))
    tokens = load_library_match_tokens(save_locations_only=not auto_match_external)
    if not auto_match_external:
        return tokens
    cache = load_cache(args.cache) if not args.no_cache else {"roots": {}}
    cache_roots = cache.get("roots", {}) if isinstance(cache, dict) else {}
    for root in primary_roots:
        root_cache = cache_roots.get(root_cache_key(root)) if isinstance(cache_roots, dict) else None
        if isinstance(root_cache, dict):
            add_cached_game_dir_tokens(tokens, root_cache)
        else:
            add_live_game_dir_tokens(tokens, root)
    return tokens


def matches_known_game(game: str, tokens: set[str]) -> bool:
    game_norm = normalize_match_text(game).strip("/")
    if not game_norm:
        return False
    return any(token in game_norm or game_norm in token for token in tokens)


def score_file(
    rel_path: Path, mtime: datetime, target: datetime, days: int
) -> tuple[int, bool, tuple[str, ...]]:
    rel_text = path_text(rel_path)
    name = rel_path.name
    ext = rel_path.suffix.lower()

    in_save_path = bool(SAVE_PATH_RE.search(rel_text))
    has_save_word = bool(SAVE_WORD_RE.search(name))
    low_confidence = bool(LOW_CONFIDENCE_PATH_RE.search(rel_text))

    score = 0
    reasons: list[str] = []

    if in_save_path:
        score += 10
        reasons.append("save-dir")

    ext_score = SAVE_EXT_SCORES.get(ext, 0)
    if ext_score:
        broad_ext = ext in {".dat", ".bin", ".ini", ".cfg", ".json", ".xml", ".txt", ".bak", ".log"}
        if broad_ext and not in_save_path and not has_save_word:
            score += 1
            reasons.append("weak-ext")
        else:
            score += ext_score
            reasons.append(f"ext:{ext}")

    if has_save_word:
        score += 3
        reasons.append("save-name")

    if ext in THUMBNAIL_EXTS and in_save_path:
        score += 2
        reasons.append("thumbnail")

    if ext in NOISE_EXTS and not in_save_path:
        score -= 8
        reasons.append("asset/ext-noise")

    if low_confidence:
        score -= 6
        reasons.append("low-confidence-path")

    distance_days = abs((mtime.date() - target.date()).days)
    score += max(0, days + 1 - distance_days)
    reasons.append(f"{distance_days}d-from-target")

    looks_like_save = in_save_path or ext_score >= 6 or has_save_word
    return score, looks_like_save, tuple(reasons)


def default_cache_path() -> Path:
    return tool_paths.resource_path(CACHE_FILE_NAME)


def load_cache(path: Path) -> dict:
    if not path.exists():
        return {"version": CACHE_VERSION, "roots": {}}
    try:
        with path.open("r", encoding="utf-8") as handle:
            cache = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {"version": CACHE_VERSION, "roots": {}}
    if not isinstance(cache, dict) or cache.get("version") != CACHE_VERSION:
        return {"version": CACHE_VERSION, "roots": {}}
    if not isinstance(cache.get("roots"), dict):
        cache["roots"] = {}
    return cache


def save_cache(path: Path, cache: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        json.dump(cache, handle, ensure_ascii=False, indent=2)
    tmp_path.replace(path)


def root_cache_key(root: Path) -> str:
    try:
        return os.path.normcase(str(root.resolve()))
    except OSError:
        return os.path.normcase(str(root.absolute()))


def root_cache_root(root: Path) -> str:
    try:
        return str(root.resolve())
    except OSError:
        return str(root.absolute())


def make_file_record(root: Path, path: Path, stat: os.stat_result) -> dict:
    rel = rel_key(path.relative_to(root))
    return {
        "mtime_ns": stat.st_mtime_ns,
        "size": stat.st_size,
        "rel": rel,
    }


def make_dir_record(stat: os.stat_result, is_save_dir: bool) -> dict:
    return {
        "mtime_ns": stat.st_mtime_ns,
        "is_save_dir": is_save_dir,
    }


def build_root_cache(root: Path, all_files: bool) -> dict:
    files: dict[str, dict] = {}
    dirs: dict[str, dict] = {}
    stack: list[tuple[Path, bool]] = [(root, False)]

    root_stat = safe_dir_stat(root)
    if root_stat is not None:
        dirs[""] = make_dir_record(root_stat, False)

    while stack:
        current_path, parent_is_save_dir = stack.pop()
        try:
            rel_current = current_path.relative_to(root)
        except ValueError:
            rel_current = Path(".")
        current_key = rel_key(rel_current)

        current_stat = safe_dir_stat(current_path)
        if current_stat is not None and current_key not in dirs:
            dirs[current_key] = make_dir_record(current_stat, parent_is_save_dir)

        try:
            with os.scandir(current_path) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if should_skip_dir(entry.name, parent_is_save_dir):
                                continue
                            child_is_save_dir = parent_is_save_dir or is_save_segment(entry.name)
                            child_path = Path(entry.path)
                            child_key = rel_key(child_path.relative_to(root))
                            child_stat = entry.stat(follow_symlinks=False)
                            dirs[child_key] = make_dir_record(child_stat, child_is_save_dir)
                            stack.append((child_path, child_is_save_dir))
                        elif entry.is_file(follow_symlinks=False):
                            if all_files or parent_is_save_dir or is_candidate_file_name(entry.name):
                                file_path = Path(entry.path)
                                stat = entry.stat(follow_symlinks=False)
                                record = make_file_record(root, file_path, stat)
                                files[record["rel"]] = record
                    except OSError:
                        continue
        except OSError:
            continue

    return {
        "root": root_cache_root(root),
        "all_files": all_files,
        "files": files,
        "dirs": dirs,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }


def remove_cached_subtree(root_cache: dict, dir_key: str) -> None:
    files = root_cache.setdefault("files", {})
    dirs = root_cache.setdefault("dirs", {})
    prefix = f"{dir_key}/" if dir_key else ""

    for rel in list(files):
        if not dir_key or rel.startswith(prefix):
            files.pop(rel, None)
    for rel in list(dirs):
        if rel == dir_key or (prefix and rel.startswith(prefix)):
            dirs.pop(rel, None)


def scan_new_subtree(root: Path, start_path: Path, start_is_save_dir: bool, all_files: bool, root_cache: dict) -> None:
    files = root_cache.setdefault("files", {})
    dirs = root_cache.setdefault("dirs", {})
    stack: list[tuple[Path, bool]] = [(start_path, start_is_save_dir)]

    while stack:
        current_path, parent_is_save_dir = stack.pop()
        current_stat = safe_dir_stat(current_path)
        if current_stat is None:
            continue
        current_key = rel_key(current_path.relative_to(root))
        dirs[current_key] = make_dir_record(current_stat, parent_is_save_dir)

        try:
            with os.scandir(current_path) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if should_skip_dir(entry.name, parent_is_save_dir):
                                continue
                            child_path = Path(entry.path)
                            child_is_save_dir = parent_is_save_dir or is_save_segment(entry.name)
                            stack.append((child_path, child_is_save_dir))
                        elif entry.is_file(follow_symlinks=False):
                            if all_files or parent_is_save_dir or is_candidate_file_name(entry.name):
                                file_path = Path(entry.path)
                                stat = entry.stat(follow_symlinks=False)
                                record = make_file_record(root, file_path, stat)
                                files[record["rel"]] = record
                    except OSError:
                        continue
        except OSError:
            continue


def scan_changed_dir(root: Path, dir_key: str, all_files: bool, root_cache: dict) -> None:
    files = root_cache.setdefault("files", {})
    dirs = root_cache.setdefault("dirs", {})
    current_path = path_for_key(root, dir_key)
    current_stat = safe_dir_stat(current_path)
    if current_stat is None:
        remove_cached_subtree(root_cache, dir_key)
        return

    current_record = dirs.get(dir_key, {})
    parent_is_save_dir = bool(current_record.get("is_save_dir"))
    dirs[dir_key] = make_dir_record(current_stat, parent_is_save_dir)
    seen_children: set[str] = set()

    try:
        with os.scandir(current_path) as entries:
            for entry in entries:
                child_path = Path(entry.path)
                try:
                    child_key = rel_key(child_path.relative_to(root))
                    seen_children.add(child_key)
                    if entry.is_dir(follow_symlinks=False):
                        if should_skip_dir(entry.name, parent_is_save_dir):
                            remove_cached_subtree(root_cache, child_key)
                            continue
                        child_is_save_dir = parent_is_save_dir or is_save_segment(entry.name)
                        stat = entry.stat(follow_symlinks=False)
                        was_known = child_key in dirs
                        dirs[child_key] = make_dir_record(stat, child_is_save_dir)
                        if not was_known:
                            scan_new_subtree(root, child_path, child_is_save_dir, all_files, root_cache)
                    elif entry.is_file(follow_symlinks=False):
                        if all_files or parent_is_save_dir or is_candidate_file_name(entry.name):
                            stat = entry.stat(follow_symlinks=False)
                            record = make_file_record(root, child_path, stat)
                            files[record["rel"]] = record
                except OSError:
                    continue
    except OSError:
        return

    child_prefix = f"{dir_key}/" if dir_key else ""
    for rel in list(files):
        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        if parent == dir_key:
            filename = rel.rsplit("/", 1)[-1]
            if (child_prefix + filename if child_prefix else filename) not in seen_children:
                files.pop(rel, None)


def refresh_root_cache(root: Path, root_cache: dict | None, all_files: bool, rebuild: bool) -> tuple[dict, str]:
    if rebuild or not root_cache or root_cache.get("all_files") != all_files:
        return build_root_cache(root, all_files), "rebuilt"

    root_cache.setdefault("files", {})
    root_cache.setdefault("dirs", {})
    changed_dirs: list[str] = []

    for rel, record in list(root_cache["files"].items()):
        path = path_for_key(root, rel)
        stat = safe_stat(path)
        if stat is None:
            root_cache["files"].pop(rel, None)
            continue
        if record.get("mtime_ns") != stat.st_mtime_ns or record.get("size") != stat.st_size:
            root_cache["files"][rel] = make_file_record(root, path, stat)

    if "" not in root_cache["dirs"]:
        root_stat = safe_dir_stat(root)
        if root_stat is not None:
            root_cache["dirs"][""] = make_dir_record(root_stat, False)

    for rel, record in list(root_cache["dirs"].items()):
        path = path_for_key(root, rel)
        stat = safe_dir_stat(path)
        if stat is None:
            remove_cached_subtree(root_cache, rel)
            continue
        if record.get("mtime_ns") != stat.st_mtime_ns:
            changed_dirs.append(rel)

    changed_dirs.sort(key=lambda item: (item.count("/"), item))
    for rel in changed_dirs:
        if rel in root_cache["dirs"]:
            scan_changed_dir(root, rel, all_files, root_cache)

    root_cache["root"] = root_cache_root(root)
    root_cache["all_files"] = all_files
    root_cache["updated_at"] = datetime.now().isoformat(timespec="seconds")
    return root_cache, "refreshed"


def iter_cached_records(args: argparse.Namespace, roots: list[Path]) -> tuple[dict[str, list[dict]], list[str]]:
    if args.no_cache:
        records_by_root: dict[str, list[dict]] = {}
        for root in roots:
            records: list[dict] = []
            for path in walk_candidate_files(root, args.all_files):
                stat = safe_stat(path)
                if stat is None:
                    continue
                records.append(make_file_record(root, path, stat))
            records_by_root[str(root)] = records
        return records_by_root, ["cache disabled"]

    cache_path = args.cache
    cache = load_cache(cache_path)
    cache_roots = cache.setdefault("roots", {})
    next_cache_roots = {} if args.rebuild_cache else cache_roots
    records_by_root = {}
    messages: list[str] = []
    cache_dirty = False

    for root in roots:
        key = root_cache_key(root)
        existing_root_cache = cache_roots.get(key)
        can_load_existing = (
            existing_root_cache
            and existing_root_cache.get("all_files") == args.all_files
            and not args.rebuild_cache
            and not args.refresh_cache
        )
        if can_load_existing:
            root_cache, status = existing_root_cache, "loaded"
        else:
            root_cache, status = refresh_root_cache(
                root,
                existing_root_cache,
                args.all_files,
                args.rebuild_cache,
            )
            cache_dirty = True
        next_cache_roots[key] = root_cache
        records_by_root[str(root)] = list(root_cache.get("files", {}).values())
        messages.append(f"{status}: {tool_paths.display_path(root)}")

    if args.rebuild_cache:
        cache["roots"] = next_cache_roots
    if cache_dirty:
        save_cache(cache_path, cache)
    return records_by_root, messages


def collect(args: argparse.Namespace) -> tuple[list[Bucket], list[Path], datetime, datetime]:
    target = parse_target_date(args.date)
    start, end, score_days = compute_date_window(args, target)

    primary_roots = [Path(root).expanduser() for root in args.root]
    primary_root_keys = {root_cache_key(root) for root in primary_roots}
    roots = iter_scan_roots(args)
    buckets: dict[tuple[str, str], Bucket] = {}
    min_score = args.min_score
    if args.all_files and args.min_score == DEFAULT_MIN_SCORE:
        min_score = 1

    records_by_root, cache_messages = iter_cached_records(args, roots)
    args.cache_messages = cache_messages
    known_game_tokens = collect_known_game_tokens(args, primary_roots)

    for root in roots:
        is_primary_root = root_cache_key(root) in primary_root_keys
        for record in records_by_root.get(str(root), []):
            try:
                rel_path = rel_path_from_key(record["rel"])
                mtime = datetime.fromtimestamp(record["mtime_ns"] / 1_000_000_000)
                size = int(record.get("size", 0))
            except (KeyError, TypeError, ValueError, OSError):
                continue
            if mtime < start or mtime >= end:
                continue

            score, looks_like_save, reasons = score_file(rel_path, mtime, target, score_days)
            if args.all_files and score < 1:
                score = 1
            if score < min_score:
                continue

            game = infer_game_name(rel_path)
            if not is_primary_root and not matches_known_game(game, known_game_tokens):
                continue
            key = (str(root), game)
            bucket = buckets.get(key)
            if bucket is None:
                bucket = Bucket(root=tool_paths.display_path(root), game=game)
                buckets[key] = bucket
            bucket.add(
                Evidence(
                    mtime=mtime,
                    score=score,
                    rel_path=str(rel_path),
                    size=size,
                    reasons=reasons,
                ),
                looks_like_save=looks_like_save,
            )

    ordered = sorted(
        buckets.values(),
        key=lambda item: (item.score, item.save_hits, item.latest or datetime.min),
        reverse=True,
    )
    return ordered, roots, start, end


def trim(value: str, width: int) -> str:
    if len(value) <= width:
        return value
    return value[: max(0, width - 3)] + "..."


def print_table(buckets: list[Bucket], roots: list[Path], start: datetime, end: datetime, args: argparse.Namespace) -> None:
    print("Played-game save/activity scan")
    print(f"Date window : {start:%Y-%m-%d %H:%M}  to  {(end - timedelta(seconds=1)):%Y-%m-%d %H:%M}")
    print("Scan roots  :")
    for root in roots:
        print(f"  - {tool_paths.display_path(root)}")
    if getattr(args, "no_cache", False):
        print("Cache       : disabled")
    else:
        print(f"Cache       : {tool_paths.display_path(args.cache)}")
        for message in getattr(args, "cache_messages", [])[:5]:
            print(f"  - {message}")
    print()

    if not buckets:
        print("No likely save/activity files found in that window.")
        print("Try --all-files, --min-score 1, or --include-profile-dirs if the game saves outside this folder.")
        return

    rows = buckets[: args.top]
    print(f"Top {len(rows)} possible games:")
    header = f"{'#':>2} {'score':>6} {'hits':>5} {'save':>5} {'latest':<16} game"
    print(header)
    print("-" * len(header))
    for index, bucket in enumerate(rows, start=1):
        latest = bucket.latest.strftime("%Y-%m-%d %H:%M") if bucket.latest else "-"
        print(
            f"{index:>2} {bucket.score:>6} {bucket.hits:>5} {bucket.save_hits:>5} "
            f"{latest:<16} {trim(bucket.game, 90)}"
        )

    print()
    print("Evidence samples:")
    for index, bucket in enumerate(rows, start=1):
        print(f"[{index}] {bucket.game}")
        samples = sorted(bucket.samples, key=lambda item: (item.score, item.mtime), reverse=True)
        for sample in samples[: args.samples]:
            reasons = ",".join(sample.reasons[:4])
            print(
                f"  {sample.mtime:%Y-%m-%d %H:%M}  score={sample.score:<3} "
                f"{sample.rel_path}  ({reasons})"
            )
        print()


def write_csv(path: Path, buckets: list[Bucket]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(["rank", "score", "hits", "save_hits", "latest", "root", "game", "sample_paths"])
        for rank, bucket in enumerate(buckets, start=1):
            samples = sorted(bucket.samples, key=lambda item: (item.score, item.mtime), reverse=True)
            writer.writerow(
                [
                    rank,
                    bucket.score,
                    bucket.hits,
                    bucket.save_hits,
                    bucket.latest.strftime("%Y-%m-%d %H:%M:%S") if bucket.latest else "",
                    bucket.root,
                    bucket.game,
                    " | ".join(sample.rel_path for sample in samples[:10]),
                ]
            )


def write_json(path: Path, buckets: list[Bucket]) -> None:
    payload = []
    for rank, bucket in enumerate(buckets, start=1):
        samples = sorted(bucket.samples, key=lambda item: (item.score, item.mtime), reverse=True)
        payload.append(
            {
                "rank": rank,
                "score": bucket.score,
                "hits": bucket.hits,
                "save_hits": bucket.save_hits,
                "latest": bucket.latest.isoformat(timespec="seconds") if bucket.latest else None,
                "root": bucket.root,
                "game": bucket.game,
                "samples": [
                    {
                        "mtime": sample.mtime.isoformat(timespec="seconds"),
                        "score": sample.score,
                        "path": sample.rel_path,
                        "size": sample.size,
                        "reasons": list(sample.reasons),
                    }
                    for sample in samples[:20]
                ],
            }
        )
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Find likely game saves/activity around a date and summarize which games "
            "were probably played."
        )
    )
    parser.add_argument("date", help="Target date, for example 2025-05-01, 2025/5/1, or 20250501.")
    parser.add_argument(
        "--root",
        action="append",
        default=[],
        help="Folder to scan. Can be used multiple times. Defaults to the configured game roots.",
    )
    parser.add_argument(
        "--days",
        "--range-days",
        dest="days",
        type=int,
        default=3,
        help="Days before/after the target date to include. Default: 3.",
    )
    parser.add_argument(
        "--before-days",
        type=int,
        default=None,
        help="Days before the target date to include. Overrides --days for the start side.",
    )
    parser.add_argument(
        "--after-days",
        type=int,
        default=None,
        help="Days after the target date to include. Overrides --days for the end side.",
    )
    parser.add_argument(
        "--start-date",
        help="Inclusive window start date, for example 2025-05-01. Overrides --before-days.",
    )
    parser.add_argument(
        "--end-date",
        help="Inclusive window end date, for example 2025-05-10. Overrides --after-days.",
    )
    parser.add_argument("--top", type=int, default=30, help="How many game groups to show. Default: 30.")
    parser.add_argument("--samples", type=int, default=5, help="Evidence files shown per game. Default: 5.")
    parser.add_argument(
        "--min-score",
        type=int,
        default=DEFAULT_MIN_SCORE,
        help=f"Minimum per-file confidence score. Default: {DEFAULT_MIN_SCORE}.",
    )
    parser.add_argument(
        "--all-files",
        action="store_true",
        help=(
            "Stat every modified file in the date window. Default mode is faster and only "
            "stats files in likely save dirs plus save-like filenames."
        ),
    )
    parser.add_argument(
        "--include-profile-dirs",
        action="store_true",
        default=bool(tool_paths.load_config().get("include_profile_dirs", False)),
        help="Also scan AppData, LocalLow, Saved Games, and Documents. Can also be enabled in config.json.",
    )
    parser.add_argument(
        "--cache",
        type=Path,
        default=default_cache_path(),
        help=f"Cache/index file. Default: {default_cache_path()}.",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Do not read or write the cache; scan live candidate files only.",
    )
    parser.add_argument(
        "--rebuild-cache",
        action="store_true",
        help="Ignore existing cache entries for selected roots and rebuild the index.",
    )
    parser.add_argument(
        "--refresh-cache",
        action="store_true",
        help=(
            "Incrementally refresh an existing cache before querying it. Without this, "
            "an existing cache is loaded directly for fast date lookups."
        ),
    )
    parser.add_argument("--csv", type=Path, help="Write summary CSV to this path.")
    parser.add_argument("--json", type=Path, help="Write detailed JSON to this path.")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.root:
        args.root = [str(root) for root in tool_paths.configured_game_roots()]
    # Rebuilding with only AppData available would replace the game cache with
    # unrelated profile records. Refuse before scanning or writing anything.
    for root in args.root:
        if not tool_paths.scan_root_available(Path(root).expanduser()):
            parser.error(f"游戏库未连接或身份标记不匹配，已保留原索引：{root}")
    if args.days < 0:
        parser.error("--days/--range-days must be >= 0")

    try:
        buckets, roots, start, end = collect(args)
    except ValueError as exc:
        parser.error(str(exc))

    print_table(buckets, roots, start, end, args)

    if args.csv:
        write_csv(args.csv, buckets)
        print(f"Wrote CSV: {args.csv}")
    if args.json:
        write_json(args.json, buckets)
        print(f"Wrote JSON: {args.json}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
