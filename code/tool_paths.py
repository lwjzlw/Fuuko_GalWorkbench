from __future__ import annotations

import os
import json
import re
import stat
import xml.etree.ElementTree as ET
from pathlib import Path


CONFIG_FILE_NAME = "config.json"
WINDOWS_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/](.*)$")


# Library layout.
# Legacy: <library>\00_tools\code (the tools live inside the game library).
# Separate: tools anywhere; the game
# library location is read from resources\library_location.json and confirmed
# by a small marker file in the library root, so a changed drive letter is
# found again without rewriting stable library IDs.
LEGACY_TOOL_DIR_NAMES = {"tools", "0tools", "00_tools"}
LIBRARY_LOCATION_FILE = "library_location.json"
LIBRARY_MARKER_NAME = ".gal_library.json"
LIBRARY_MARKER_APP = "gal-library"


def _small_config(path, limit):
    try:
        info = path.lstat()
        return (stat.S_ISREG(info.st_mode) and info.st_size <= limit
                and not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return False


def _read_json_object(path: Path) -> dict:
    if not _small_config(Path(path), 65536):
        return {}
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def workspace_id_for(tools_dir: Path) -> str:
    marker = _read_json_object(Path(tools_dir) / "resources" / "gal_workspace.json")
    return str(marker.get("workspace_id") or "") if marker.get("app") == "gal-workbench" else ""


def is_library_marker(root: Path, workspace_id: str) -> bool:
    if not workspace_id:
        return False
    marker = _read_json_object(Path(root) / LIBRARY_MARKER_NAME)
    return marker.get("app") == LIBRARY_MARKER_APP and marker.get("workspace_id") == workspace_id


def _drive_candidates(name: str) -> list[Path]:
    if os.name != "nt" or not name:
        return []
    result = []
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        drive = Path(f"{letter}:\\")
        try:
            if drive.exists():
                result.append(drive / name)
        except OSError:
            continue
    return result


def library_root_for(tools_dir: Path) -> Path:
    """Return the game library root for a tools directory; never writes files."""
    tools_dir = Path(tools_dir).resolve()
    if tools_dir.name.lower() in LEGACY_TOOL_DIR_NAMES and not (tools_dir / "workbench.json").is_file():
        return tools_dir.parent
    settings = _read_json_object(tools_dir / "resources" / LIBRARY_LOCATION_FILE)
    configured = str(settings.get("library_root") or "").strip()
    if not configured:
        return tools_dir
    configured_path = Path(configured)
    if not configured_path.is_absolute():
        configured_path = (tools_dir / configured_path).resolve()
    workspace = workspace_id_for(tools_dir)
    if is_library_marker(configured_path, workspace):
        return configured_path
    for candidate in _drive_candidates(configured_path.name):
        if is_library_marker(candidate, workspace):
            return candidate
    # The library disk may simply be unplugged: keep the configured path so
    # games show as missing instead of resolving against the tools folder.
    return configured_path


# Never derive install paths from cwd. The GUI, console and AI tools all run
# from different directories, and children can start after a drive change.
CODE_DIR = Path(__file__).resolve().parent
TOOLS_DIR = CODE_DIR.parent if CODE_DIR.name.lower() == "code" else CODE_DIR
ROOT_DIR = library_root_for(TOOLS_DIR)
RESOURCES_DIR = TOOLS_DIR / "resources"


def display_path(path: Path) -> str:
    try:
        rel = Path(path).resolve().relative_to(ROOT_DIR.resolve())
        return "." if str(rel) == "." else rel.as_posix()
    except (OSError, ValueError):
        return os.path.normcase(str(path))


def resource_path(name: str) -> Path:
    return RESOURCES_DIR / name


def scan_root_available(root: Path) -> bool:
    """A different disk can occupy the configured letter while Gal is offline."""
    root = Path(root)
    if not root.is_dir():
        return False
    if (root.resolve() == ROOT_DIR.resolve()
            and TOOLS_DIR.name.casefold() not in LEGACY_TOOL_DIR_NAMES
            and (RESOURCES_DIR / LIBRARY_LOCATION_FILE).is_file()):
        return is_library_marker(root, workspace_id_for(TOOLS_DIR))
    return True


def workspace_game_root(stored_root: str | Path, game_path: str | Path = "") -> Path:
    """Resolve a moved whole Gal workspace without rewriting stable library IDs.

    Existing external roots retain their meaning. A missing old root is moved
    only when its directory name, the current workspace marker, and the actual
    relative game directory all agree. This function never writes user data.
    """
    current = ROOT_DIR.resolve()
    old = Path(stored_root) if stored_root else current
    if not old.is_absolute():
        old = Path(os.path.abspath(current / old))
    if old == current or old.exists() or old.name.casefold() != current.name.casefold():
        return old
    relative = Path(game_path)
    if relative.is_absolute() or '..' in relative.parts:
        return old
    candidate = current / relative
    if not candidate.is_dir():
        return old
    marker_path = current / '00_tools' / 'resources' / 'gal_workspace.json'
    try:
        marker = json.loads(marker_path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        marker = None
    if isinstance(marker, dict) and marker.get('app') == 'gal-workbench' and marker.get('workspace_id'):
        return current
    # Tools kept outside the library: the library root carries its own marker.
    if is_library_marker(current, workspace_id_for(TOOLS_DIR)):
        return current
    return old


def resolve_game_path(value: str | Path, stored_root: str | Path, game_path: str | Path = "") -> Path:
    """Resolve relative game paths and absolute paths under a moved old root."""
    base = workspace_game_root(stored_root, game_path)
    path = Path(value)
    if not path.is_absolute():
        return Path(os.path.abspath(base / path))
    old = Path(stored_root) if stored_root else base
    if not old.is_absolute():
        old = Path(os.path.abspath(ROOT_DIR.resolve() / old))
    if base != old:
        try:
            return Path(os.path.abspath(base / path.relative_to(old)))
        except ValueError:
            pass
    return path


def ensure_resources_dir() -> Path:
    RESOURCES_DIR.mkdir(parents=True, exist_ok=True)
    return RESOURCES_DIR


def default_config() -> dict:
    return {
        "version": 1,
        "game_roots": ["."],
        "include_profile_dirs": False,
        "auto_match_external_saves": True,
        "locale_emulator": {
            "leproc_path": "",
            "config_path": "",
            "profile_name": "",
            "profile_guid": "",
            "arguments": ["-run"],
        },
        "translator": {
            "path": "",
        },
        "date_scan": {
            "range_days": 3,
            "top": 30,
            "samples": 5,
        },
        "rating": {
            "latest_count": 3,
        },
    }


def load_config() -> dict:
    path = resource_path(CONFIG_FILE_NAME)
    if not path.exists():
        config = default_config()
        save_config(config)
        return config
    try:
        with path.open("r", encoding="utf-8") as handle:
            config = json.load(handle)
    except (OSError, json.JSONDecodeError):
        config = default_config()

    defaults = default_config()
    if not isinstance(config, dict):
        config = defaults
    config.setdefault("version", defaults["version"])
    config.setdefault("game_roots", defaults["game_roots"])
    config.setdefault("include_profile_dirs", defaults["include_profile_dirs"])
    config.setdefault("auto_match_external_saves", defaults["auto_match_external_saves"])
    config.setdefault("locale_emulator", {})
    config.setdefault("translator", {})
    config.setdefault("date_scan", {})
    config.setdefault("rating", {})
    for key, value in defaults["locale_emulator"].items():
        config["locale_emulator"].setdefault(key, value)
    for key, value in defaults["translator"].items():
        config["translator"].setdefault(key, value)
    for key, value in defaults["date_scan"].items():
        config["date_scan"].setdefault(key, value)
    for key, value in defaults["rating"].items():
        config["rating"].setdefault(key, value)
    return config


def save_config(config: dict) -> None:
    ensure_resources_dir()
    path = resource_path(CONFIG_FILE_NAME)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(config, handle, ensure_ascii=False, indent=2)


def resolve_configured_path(value: str, base: Path | None = None) -> Path:
    drive_match = WINDOWS_DRIVE_RE.match(value)
    if drive_match and os.name != "nt":
        drive, rest = drive_match.groups()
        return Path("/mnt") / drive.casefold() / Path(rest.replace("\\", "/"))
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return (base or ROOT_DIR) / path


def locale_emulator_config(config: dict) -> dict:
    le_config = config.get("locale_emulator", {})
    return le_config if isinstance(le_config, dict) else {}


def locale_emulator_config_path(config: dict) -> Path | None:
    le_config = locale_emulator_config(config)
    configured = str(le_config.get("config_path") or "").strip()
    if configured:
        return resolve_configured_path(configured)
    leproc = str(le_config.get("leproc_path") or "").strip()
    if leproc:
        return resolve_configured_path(leproc).with_name("LEConfig.xml")
    return None


def locale_emulator_profiles(config: dict) -> list[dict[str, str]]:
    config_path = locale_emulator_config_path(config)
    if config_path is None or config_path.suffix.lower() != '.xml' or not _small_config(config_path, 1024**2):
        return []
    try:
        root = ET.parse(config_path).getroot()
    except (OSError, ET.ParseError):
        return []

    profiles: list[dict[str, str]] = []
    for profile in root.findall(".//Profile"):
        name = str(profile.get("Name") or "").strip()
        guid = str(profile.get("Guid") or "").strip()
        if not name and not guid:
            continue
        profiles.append(
            {
                "name": name,
                "guid": guid,
                "location": (profile.findtext("Location") or "").strip(),
                "timezone": (profile.findtext("Timezone") or "").strip(),
                "run_as_admin": (profile.findtext("RunAsAdmin") or "").strip(),
            }
        )
    return profiles


def locale_emulator_profile_label(config: dict) -> str:
    le_config = locale_emulator_config(config)
    name = str(le_config.get("profile_name") or "").strip()
    guid = str(le_config.get("profile_guid") or "").strip()
    if name and guid:
        return f"{name} ({guid})"
    return name or guid


def configured_game_roots(config: dict | None = None) -> list[Path]:
    config = config or load_config()
    roots = config.get("game_roots") or ["."]
    result: list[Path] = []
    for value in roots:
        if not isinstance(value, str) or not value.strip():
            continue
        path = resolve_configured_path(value)
        result.append(path)
    return result or [ROOT_DIR]


def profile_save_roots() -> list[Path]:
    env = os.environ
    candidates = [
        env.get("APPDATA"),
        env.get("LOCALAPPDATA"),
        Path(env.get("USERPROFILE", "")) / "AppData" / "LocalLow" if env.get("USERPROFILE") else None,
        Path(env.get("USERPROFILE", "")) / "Saved Games" if env.get("USERPROFILE") else None,
        Path(env.get("USERPROFILE", "")) / "Documents" if env.get("USERPROFILE") else None,
    ]
    result: list[Path] = []
    seen: set[str] = set()
    for item in candidates:
        if not item:
            continue
        path = Path(item).expanduser()
        key = os.path.normcase(str(path))
        if key in seen or not path.exists() or not path.is_dir():
            continue
        seen.add(key)
        result.append(path)
    return result
