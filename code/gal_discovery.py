"""Incremental, metadata-only discovery of unregistered game folders.

The cache is an inventory of *structural* directories, not of save activity.
Callers must include hidden/deleted registrations in ``existing_folders``.
No executable is run, and no game resource or executable content is read.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat
from typing import Callable
import gal_engine


CACHE_VERSION = 3
MAX_DIRECTORIES = 20_000
MAX_DEPTH = 128
REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
SKIP_DIRECTORIES = {
    "00_tools", "0gamedata", "tools", "tool", "__pycache__", "__macosx",
    "node_modules", "$recycle.bin", "system volume information",
    "savedata", "save", "saves", "save_data", "screenshots", "captures",
    "backup", "backups", "patch", "patches", "crack", "cracks", "logs",
    "runtime", "runtimes", "redist", "_commonredist", "directx", "vcredist",
    "installer", "installers", "uninstall", "support", "sdk",
    "renpy", "python", "lib", "libs", "py2-windows-i686",
    "py3-windows-x86_64", "windows-i686", "windows-x86_64",
    "bgm", "wav", "koe", "voice", "voices", "g00", "gan", "mov",
    "movie", "movies", "dat", "assets", "resources", "www", "locales",
    "补丁", "存档", "备份", "工具", "安装辅助", "运行库",
}
HELPER_EXE = re.compile(
    r"^(?:unins|uninst|uninstall|setup|install|installer|config|setting|"
    r"enginesetting|syscfg|cs2conf|patch|update|updater|crash|unitycrash|"
    r"tracelog|filecheck|dxsetup|dxwebsetup|vcredist|vc_redist|"
    r"register|regsvr32|opensavefolder|resetconfig|startmenu)", re.I,
)
RESOURCE_HELPERS = {
    "krkrextract.exe", "siglusextract.exe",
    "check file corruption tool.exe", "engine configuration.exe",
}
HELPER_NAMES = {
    *RESOURCE_HELPERS,
    "python.exe", "pythonw.exe", "node.exe", "java.exe", "javaw.exe",
    "7z.exe", "7za.exe", "unrar.exe", "ffmpeg.exe", "ffprobe.exe",
    "werfault.exe", "notification_helper.exe", "chrome_proxy.exe",
    "leproc.exe", "ntlea.exe", "ntleas.exe", "localeemulator.exe",
    "alpharomdie.exe", "vnt_app.exe", "windowresizer.exe", "pal_edit.exe", "efzrevival.exe",
}
MARKER_NAMES = {
    "gameexe.dat", "gameexe.ini", "scene.pck", "seen.txt", "startup.tjs",
    "scenario.arc", "fastdata.arc", "stream.arc", "data1.arc",
    "unityplayer.dll", "bgi.gdb", "bgi.hvl", "package.json",
}


def is_resource_helper(name: str) -> bool:
    """Known auxiliary programs that must never become game launches."""
    return name.casefold() in RESOURCE_HELPERS


def _skip_directory(name: str) -> bool:
    return (name.startswith(".") or name.casefold() in SKIP_DIRECTORIES
            or any(word in name for word in ("补丁", "表情包", "技能表", "出招表"))
            or bool(re.search(r"(?:^|[\s_\-])(?:crack|patch)(?:es)?$", name, re.I)))


def _playable(name: str) -> bool:
    folded = name.casefold()
    return (folded.endswith(".exe") and folded not in HELPER_NAMES
            and not HELPER_EXE.search(name)
            and not re.search(r"(?:config|setting|settings|setup|uninstall)\.exe$", name, re.I)
            and not re.search(r"(?:update|patch)(?:[_\-.]?\d[\w.\-]*)?\.exe$", name, re.I)
            and not any(word in name for word in ("卸载", "安装", "设置", "配置", "补丁", "修正", "备份", "自释放", "出招表", "鼠标替换")))


def _plain_name(value: object) -> bool:
    return (isinstance(value, str) and value not in {"", ".", ".."}
            and not any(char in value for char in ("/", "\\", "\x00", ":")))


def _linked(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & REPARSE_POINT)


def discover_games(root: Path, existing_folders: list[Path], cache: dict | None = None,
                   progress: Callable[[dict], None] | None = None) -> dict:
    """Return candidates and a replacement JSON-serializable cache.

    Unchanged directory listings are reused, but every unregistered structural
    directory is stat'ed on each pass. Candidate files are revalidated even if
    their containing directory's timestamp was preserved. ``progress`` receives
    a dictionary of current stats plus ``path`` and ``finished``.
    """
    root = Path(os.path.abspath(root))
    stats = dict(directories_checked=0, directories_read=0, cache_hits=0,
                 existing_skipped=0, excluded_skipped=0, links_skipped=0,
                 files_checked=0, candidates=0, errors=0, limit_reached=False)
    warnings: list[str] = []
    candidates: list[dict] = []
    records: dict[str, dict] = {}
    loaded: dict[str, dict | None] = {}
    checked_files: dict[str, bool] = {}

    def report(path: str = "", finished: bool = False) -> None:
        if progress is not None:
            progress(dict(stats, path=path, finished=finished))

    def warn(path: str, error: object) -> None:
        stats["errors"] += 1
        if len(warnings) < 200:
            warnings.append(f"{path}: {error}")

    root_identity = {"path": os.path.normcase(str(root))}
    try:
        root_info = root.lstat()
        if _linked(root_info) or not stat.S_ISDIR(root_info.st_mode):
            raise OSError("游戏库根目录不是普通目录，已跳过链接或重解析点")
        root_identity.update(device=root_info.st_dev, inode=root_info.st_ino)
    except OSError as exc:
        warn(str(root), exc)
        report(finished=True)
        return dict(candidates=[], cache=dict(version=CACHE_VERSION, root=root_identity, directories={}),
                    stats=stats, warnings=warnings)

    old_records = {}
    if (isinstance(cache, dict) and cache.get("version") == CACHE_VERSION
            and cache.get("root") == root_identity and isinstance(cache.get("directories"), dict)):
        old_records = cache["directories"]
    known = set()
    for folder in existing_folders:
        folder = Path(folder)
        if not folder.is_absolute():
            folder = root / folder
        try:
            relative = Path(os.path.abspath(folder)).relative_to(root).as_posix()
        except ValueError:
            continue
        known.add(relative.casefold())

    def existing(relative: str) -> bool:
        key = relative.casefold()
        return "." in known or any(key == item or key.startswith(item + "/") for item in known)

    def contains_existing(relative: str) -> bool:
        prefix = "" if relative == "." else relative.casefold() + "/"
        return any(item.startswith(prefix) for item in known)

    def child(relative: str, name: str) -> str:
        return name if relative == "." else relative + "/" + name

    def snapshot(relative: str, refresh: bool = False) -> dict | None:
        if existing(relative):
            stats["existing_skipped"] += 1
            return None
        if relative in loaded and not refresh:
            return loaded[relative]
        if relative not in loaded and stats["directories_checked"] >= MAX_DIRECTORIES:
            if not stats["limit_reached"]:
                warnings.append(f"结构目录达到扫描上限 {MAX_DIRECTORIES}，本次结果可能不完整")
            stats["limit_reached"] = True
            return None
        path = root / relative
        stats["directories_checked"] += 1
        try:
            info = root_info if relative == "." else path.lstat()
            if _linked(info):
                stats["links_skipped"] += 1
                loaded[relative] = None
                return None
            if not stat.S_ISDIR(info.st_mode):
                loaded[relative] = None
                return None
            stamp = [info.st_mtime_ns, info.st_dev, info.st_ino]
            old = old_records.get(relative)
            valid_old = (isinstance(old, dict) and old.get("stamp") == stamp
                         and all(isinstance(old.get(key), list)
                                 and all(_plain_name(name) for name in old[key])
                                 for key in ("children", "exes", "markers")))
            if valid_old and not refresh:
                result = dict(stamp=stamp, children=list(old["children"]),
                              exes=list(old["exes"]), markers=list(old["markers"]))
                stats["cache_hits"] += 1
            else:
                children, exes, markers = [], [], []
                with os.scandir(path) as entries:
                    for entry in entries:
                        if entry.is_symlink():
                            stats["links_skipped"] += 1
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            children.append(entry.name)
                        elif entry.is_file(follow_symlinks=False):
                            name = entry.name.casefold()
                            if name.endswith(".exe"):
                                exes.append(entry.name)
                            if (name in MARKER_NAMES or name.endswith((".xp3", ".rpa", ".ypf", ".hcb", ".rld"))
                                    or name in {"pal.dll", "bk.pac", "voice.pac", "bg.paz", "sys.paz", "scr.paz",
                                                "se_sys.bin", "nscript.dat", "kcs.int", "config.int", "fes.int",
                                                "yscfg.dat", "yssfs.dat", "alicestart.ini", "tyrano.js"}):
                                markers.append(entry.name)
                result = dict(stamp=stamp, children=sorted(children, key=str.casefold),
                              exes=sorted(exes, key=str.casefold), markers=sorted(markers, key=str.casefold))
                stats["directories_read"] += 1
            records[relative] = result
            loaded[relative] = result
            if stats["directories_checked"] % 32 == 1:
                report(relative)
            return result
        except FileNotFoundError:
            # Deletions between cached parent listings and this pass are normal.
            records.pop(relative, None)
            loaded[relative] = None
            return None
        except OSError as exc:
            records.pop(relative, None)
            loaded[relative] = None
            warn(relative, exc)
            return None

    def regular_file(relative: str) -> bool:
        if relative in checked_files:
            return checked_files[relative]
        stats["files_checked"] += 1
        try:
            info = (root / relative).lstat()
            valid = stat.S_ISREG(info.st_mode) and not _linked(info)
            if _linked(info):
                stats["links_skipped"] += 1
        except FileNotFoundError:
            valid = False
        except OSError as exc:
            warn(relative, exc)
            valid = False
        checked_files[relative] = valid
        return valid

    def make_candidate(relative: str, exes: list[str], launch: str, engine: str = "") -> dict:
        return dict(path=relative, title=(root / relative).name, company="",
                    exe_paths=exes, launch_exe=launch, engine=engine)

    def wrapper(relative: str, record: dict, exes: list[str]) -> tuple[bool, dict | None]:
        names = {name.casefold(): name for name in record["children"]}
        starts = [name for name in exes if Path(name).name.casefold() == "start.exe"]
        if not starts or "startdata" not in names:
            return False, None
        data = child(relative, names["startdata"])
        inner = snapshot(data)
        if inner is None:
            return True, None
        game_names = {name.casefold(): name for name in inner["children"]}
        menu = next((name for name in inner["exes"] if name.casefold() == "startmenu.exe"), None)
        if not menu or "gamedata" not in game_names:
            return False, None
        game = child(data, game_names["gamedata"])
        game_record = snapshot(game)
        if game_record is None:
            return True, None
        game_exes = {name.casefold(): name for name in game_record["exes"]}
        markers = {name.casefold(): name for name in game_record["markers"]}
        required = [child(data, menu)]
        if "siglusengine.exe" in game_exes and {"gameexe.dat", "scene.pck"} <= markers.keys():
            engine_path = child(game, game_exes["siglusengine.exe"])
            required += [engine_path, child(game, markers["gameexe.dat"]), child(game, markers["scene.pck"])]
            if all(regular_file(path) for path in required):
                return True, make_candidate(relative, starts + [engine_path], engine_path, "SiglusEngine")
        warn(relative, "StartData 启动结构不完整，未自动登记")
        return True, None

    def engine(record: dict, exes: list[str]) -> str:
        names = {Path(name).name.casefold() for name in exes}
        markers = {name.casefold() for name in record["markers"]}
        directories = {name.casefold() for name in record["children"]}
        if any(name.startswith("siglusengine") for name in names):
            return "SiglusEngine"
        if "unityplayer.dll" in markers:
            return "Unity"
        if "renpy" in directories:
            return "Ren'Py"
        if "reallive.exe" in names or "seen.txt" in markers:
            return "RealLive"
        if "startup.tjs" in markers or any(name.endswith(".xp3") for name in markers):
            return "Kirikiri"
        return gal_engine.high_confidence({"path": name} for name in markers | names)

    stack = [(".", 0)]
    while stack:
        relative, depth = stack.pop()
        if depth > MAX_DEPTH:
            warn(relative, f"超过目录深度上限 {MAX_DEPTH}")
            continue
        record = snapshot(relative)
        if record is None:
            continue
        playable = [child(relative, name) for name in record["exes"] if _playable(name)]
        if playable and not all(regular_file(path) for path in playable):
            record = snapshot(relative, refresh=True)
            if record is None:
                continue
            playable = [child(relative, name) for name in record["exes"]
                        if _playable(name) and regular_file(child(relative, name))]
        recognized, wrapped = wrapper(relative, record, playable)
        if recognized:
            if relative != "." and wrapped is not None and not contains_existing(relative):
                candidates.append(wrapped)
                stats["candidates"] += 1
            continue
        if relative != "." and playable and not contains_existing(relative):
            candidates.append(make_candidate(relative, playable, playable[0] if len(playable) == 1 else "",
                                             engine(record, playable)))
            stats["candidates"] += 1
            continue
        for name in reversed(record["children"]):
            if _skip_directory(name):
                stats["excluded_skipped"] += 1
                continue
            stack.append((child(relative, name), depth + 1))
        if stats["limit_reached"]:
            break
    candidates.sort(key=lambda candidate: candidate["path"].casefold())
    report(finished=True)
    return dict(candidates=candidates,
                cache=dict(version=CACHE_VERSION, root=root_identity, directories=records),
                stats=stats, warnings=warnings)
