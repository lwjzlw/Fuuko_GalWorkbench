"""Local, game-centric desktop workbench. Existing library IDs and records stay authoritative."""
from __future__ import annotations

import copy
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path, PureWindowsPath
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from urllib.parse import urlparse

import rating_tool
import tool_paths
import windows_launch
import gal_timing
import gal_discovery
import gal_resources
import gal_engine
import reading_api

CODE = Path(__file__).resolve().parent
TOOLS = CODE.parent
DATA = TOOLS / 'resources'
DESKTOP = DATA / 'desktop'


def now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def read_json(path, default=None):
    if not path.exists():
        return copy.deepcopy(default)
    return json.loads(path.read_text(encoding='utf-8-sig'))


def write_json(path, value, backup=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(value, ensure_ascii=False, indent=2) + '\n'
    if backup and path.is_file():
        dest = path.parent / 'backups' / (path.stem + '_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f') + path.suffix)
        dest.parent.mkdir(exist_ok=True)
        shutil.copy2(path, dest)
    temporary = path.with_name(path.name + '.' + secrets.token_hex(5) + '.tmp')
    try:
        with temporary.open('x', encoding='utf-8') as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def local_url(value):
    parsed = urlparse(str(value))
    if (parsed.scheme != 'http' or parsed.hostname not in {'127.0.0.1', 'localhost', '::1'}
            or parsed.username or parsed.password or not parsed.port):
        raise ValueError('记录页地址须为带端口的本机 http 地址。')
    return str(value)


def tool(identifier, title, description, requires_game=False, fields=None):
    return dict(id=identifier, title=title, description=description,
                requires_game=requires_game, fields=fields or [])


SOURCE = {'name': 'source', 'label': '资源路径（相对游戏文件夹）', 'type': 'text', 'required': True}
TOOL_DEFS = [
    tool('index_refresh', '刷新存档活动索引', '增量更新存档与活动时间，用来回忆近期游玩的作品。'),
    tool('index_rebuild', '重建存档活动索引', '目录大量变化时使用；保留游戏信息、评分和阅读记录。'),
    tool('inventory', '扫描游戏库存', '整理目录、程序、压缩包和说明文件，输出库存报告。', fields=[
        {'name': 'bucket', 'label': '顶层目录（留空扫描全库）', 'type': 'text'},
        {'name': 'depth', 'label': '扫描深度', 'type': 'number', 'default': 4}]),
    tool('analysis_snapshot', '目录与资源概览', '仅列程序、封包和脚本的文件名与大小，不打开内容。', True),
    tool('g00_inspect', 'G00 图片清单', '列出游戏内的 G00 资源。', True),
    tool('g00_decode', 'G00 转为 PNG', '保留已有成果，默认续转。目录可按前缀筛选，多帧图可分帧。', True, [SOURCE,
         {'name':'prefix','label':'文件名前缀（可留空）','type':'text'},
         {'name':'all_frames','label':'另存独立帧','type':'checkbox'}]),
    tool('kirikiri_inspect', 'Kirikiri / KAG 概览', '仅列 XP3、脚本和存档文件的名称与大小。', True),

]


class Workbench:
    def __init__(self, tools=TOOLS):
        self.tools = Path(tools).resolve()
        self.root = tool_paths.library_root_for(self.tools)
        self.data = self.tools / 'resources'
        self.desktop = self.data / 'desktop'
        self.library_path = self.data / 'game_library.json'
        self.config_path = self.data / 'config.json'
        self.records_path = self.desktop / 'records.json'
        self.jobs_path = self.desktop / 'jobs.json'
        self.lock = threading.RLock()
        self.maintenance_lock = threading.Lock()
        self.listing = set()
        self.state_lock = threading.Lock()
        self.token = secrets.token_urlsafe(32)
        self.workspace = read_json(self.data / 'gal_workspace.json', {})
        self.jobs = read_json(self.jobs_path, [])
        recovered = False
        for job in self.jobs:
            checkpoint = job.get('checkpoint')
            if checkpoint and job.get('settlement_due'):
                self.settle_session(job.get('game_id'), checkpoint, interrupted=True)
                job['settlement_due'] = False
                recovered = True
            if job['status'] in ('queued', 'running'):
                job.update(status='interrupted', message='上次后台已退出；未确认完成。', finished=now())
                if checkpoint and checkpoint.get('seconds'):
                    job['message'] = f"已保留中断前确认的 {checkpoint['seconds']} 秒；停机期间未计时。"
                recovered = True
        if recovered:
            self.persist_jobs()
        self._activity_stamp = None
        self._activity = {}
        self._path_checks = {}
        self.record_connections = {}
        self.shutting_down = False
        self.reading_active = 0
        import gal_live
        self.live = gal_live.Manager(self)

    def route_request(self, values):
        import gal_route_help
        with self.lock:
            if self.shutting_down:
                raise ValueError('正在关闭工作台。')
            self.reading_active += 1
        try:
            return gal_route_help.dispatch(self, values)
        finally:
            with self.lock:
                self.reading_active -= 1

    def live_request(self, values):
        with self.lock:
            if self.shutting_down:
                raise ValueError('正在关闭工作台。')
            self.reading_active += 1
        try:
            return self.live.dispatch(values)
        finally:
            with self.lock:
                self.reading_active -= 1

    def reading(self, values):
        with self.lock:
            if self.shutting_down:
                raise ValueError('工作台正在退出，请稍后再试。')
            self.reading_active += 1
        try:
            return reading_api.dispatch(self, values)
        finally:
            with self.lock:
                self.reading_active -= 1

    def prepare_eject(self):
        with self.lock:
            if self.listing:
                raise ValueError('正在列出资源，请等待完成。')
            if self.reading_active:
                raise ValueError('正在读写原文或翻译，请等处理完成。')
            if self.shutting_down:
                raise ValueError('正在准备拔出硬盘，请等待当前操作完成。')
            if any(job.get('status') in ('queued', 'running') for job in self.jobs):
                raise ValueError('任务或游戏计时仍在进行，请先等待完成。')
            if any(value.get('status') == 'starting' for value in self.record_connections.values()):
                raise ValueError('阅读后台仍在启动，请等待连接完成后重试。')
            library = self.library()
            self.shutting_down = True
        try:
            probe = gal_timing.WindowsProbe()
            checked = set()
            for entry in library['games'].values():
                paths = [entry.get('launch_exe')] + list(entry.get('exe_paths') or [])
                for value in paths:
                    if not isinstance(value, str) or not value:
                        continue
                    path = self.resolve(entry, value)
                    key = gal_timing.path_key(path)
                    if path.suffix.casefold() != '.exe' or key in checked:
                        continue
                    checked.add(key)
                    running = probe.snapshot(path)
                    if running:
                        title = entry.get('display_name') or entry.get('title') or path.name
                        pids = ', '.join(str(process.pid) for process in running)
                        raise ValueError(f'游戏程序仍在运行：{title}（PID {pids}）。请先在游戏内保存并退出。')
            return {'ok': True, 'message': '工作台已停止。关闭窗口后，请使用 Windows 安全弹出硬盘。'}
        except BaseException:
            with self.lock:
                self.shutting_down = False
            raise

    def exists(self, path, kind='exists'):
        key = (str(path), kind)
        cached = self._path_checks.get(key)
        if cached and time.monotonic() - cached[0] < 15:
            return cached[1]
        result = getattr(path, kind)()
        self._path_checks[key] = (time.monotonic(), result)
        return result

    def library(self):
        library = read_json(self.library_path, {'version': 1, 'games': {}})
        if not isinstance(library, dict) or not isinstance(library.get('games'), dict):
            raise ValueError('游戏库结构无效，已保留原文件。')
        return library

    def config(self):
        config = tool_paths.default_config()
        saved = read_json(self.config_path, {})
        for key, value in saved.items():
            if isinstance(value, dict) and isinstance(config.get(key), dict):
                config[key].update(value)
            else:
                config[key] = value
        return config

    def game_root(self, entry):
        old = Path(entry.get('root') or self.root)
        if old == self.root:
            return self.root
        if not old.is_absolute():
            return Path(os.path.abspath(self.root / old))
        # The library lives with the tools; only its missing, same-layout Gal
        # root can be relocated. Existing roots and external games stay exact.
        if (old.name.casefold() == self.root.name.casefold() and not self.exists(old)
                and self.workspace.get('app') == 'gal-workbench'
                and self.exists(self.root / entry.get('path', ''), 'is_dir')):
            return self.root
        return old

    def resolve(self, entry, value):
        path = Path(value)
        base = self.game_root(entry)
        if not path.is_absolute():
            return Path(os.path.abspath(base / path))
        old = Path(entry.get('root') or self.root)
        if base != old:
            try:
                return Path(os.path.abspath(base / path.relative_to(old)))
            except ValueError:
                pass
        return Path(os.path.abspath(path))

    def get_game(self, game_id):
        library = self.library()
        if game_id not in library['games']:
            raise ValueError('游戏条目不存在，请刷新游戏库。')
        return library['games'][game_id]

    def activity_index(self, library):
        path = self.data / 'find_played_games_cache.json'
        stamp = (path.stat().st_mtime_ns if path.exists() else 0,
                 self.library_path.stat().st_mtime_ns if self.library_path.exists() else 0)
        if stamp == self._activity_stamp:
            return self._activity
        cache = read_json(path, {'roots': {}})
        # Match explicit game folders / save locations, choosing the nearest
        # ancestor rather than ambiguous game-name substring matches.
        folders = {}
        for gid, entry in library['games'].items():
            candidates = [self.resolve(entry, entry.get('path', ''))]
            candidates += [self.resolve(entry, x['path']) for x in entry.get('save_locations', [])
                           if isinstance(x, dict) and x.get('path') and x.get('confirmed')]
            for candidate in candidates:
                folders.setdefault(os.path.normcase(str(candidate)), []).append(gid)
        latest = {}
        for group in cache.get('roots', {}).values():
            old_root = Path(group.get('root', ''))
            root = self.root if (old_root != self.root and old_root.name.casefold() == self.root.name.casefold() and not self.exists(old_root)) else old_root
            for name, item in group.get('files', {}).items():
                file_path = root / item.get('rel', name)
                ids = []
                for parent in (file_path, *file_path.parents):
                    ids = folders.get(os.path.normcase(str(parent)), [])
                    if ids:
                        break
                stamp_ns = item.get('mtime_ns', 0)
                for gid in ids:
                    if stamp_ns > latest.get(gid, 0):
                        latest[gid] = stamp_ns
        self._activity = {gid: datetime.fromtimestamp(ns / 1e9).astimezone().isoformat(timespec='seconds') for gid, ns in latest.items()}
        self._activity_stamp = stamp
        return self._activity

    def records(self, library=None):
        return read_json(self.records_path, [])

    def disk_ready(self):
        if (self.data / tool_paths.LIBRARY_LOCATION_FILE).is_file():
            return tool_paths.is_library_marker(self.root, self.workspace.get('workspace_id'))
        return not self.workspace.get("portable") and tool_paths.scan_root_available(self.root)

    def require_disk(self):
        if not self.disk_ready():
            raise ValueError('游戏盘未接入或标记不匹配。已保留原记录，接回原盘后请刷新。')

    def state(self):
        # Use an independent lock for slow metadata and cached activity.
        # Background translations and timing checkpoints use self.lock.
        with self.state_lock:
            ready = self.disk_ready()
            if not ready:
                self._path_checks.clear()
            library = self.library()
            latest = self.activity_index(library)
            records = self.records(library)
            games, activities = [], []
            for gid, item in library['games'].items():
                game = copy.deepcopy(item)
                base = self.game_root(item)
                folder = self.resolve(item, item.get('path', ''))
                launch = self.resolve(item, item['launch_exe']) if item.get('launch_exe') else None
                if launch and gal_discovery.is_resource_helper(launch.name):
                    game['launch_warning'] = '登记的程序是辅助工具，请在编辑信息里改选游戏主程序。'
                    launch = None
                stamps = [latest.get(gid)] + [x.get('end') for x in item.get('play_sessions', [])]
                stamps += [r.get('last_activity') for r in records if r['game_id'] == gid]
                stamps = [x for x in stamps if isinstance(x, str) and x]
                game.update(id=gid, root=str(base), folder=str(folder),
                            save_paths=[str(self.resolve(item, s['path'])) if s.get('path') else ''
                                        for s in item.get('save_locations', [])],
                            title=item.get('title') or folder.name,
                            display_name=str(item.get('display_name') or '').strip(),
                            launch_path=str(launch) if launch else '', available=ready and self.exists(folder, 'is_dir'),
                            launch_available=bool(ready and launch and self.exists(launch, 'is_file')), latest=max(stamps) if stamps else None,
                            play_seconds=item.get('play_seconds') or 0)
                games.append(game)
                for session in item.get('play_sessions', []):
                    activities.append(dict(game_id=gid, title=game['display_name'] or game['title'], started=session.get('start'),
                                           end=session.get('end'), seconds=session.get('seconds', 0),
                                           status='interrupted' if session.get('interrupted') else 'completed', source='session'))
                if latest.get(gid):
                    activities.append(dict(game_id=gid, title=game['display_name'] or game['title'], started=latest[gid],
                                           end=None, seconds=None, status='observed', source='save'))
            jobs = self.jobs_view(compact=True)
            for job in jobs:
                if job.get('kind') == 'launch' and job['status'] == 'running':
                    activities.append(dict(game_id=job['game_id'], title=job['title'], started=job.get('play_started', job['started']),
                                           end=None, seconds=job.get('seconds', 0), status='running', source='session'))
            visible = [g for g in games if not g.get('deleted')]
            return dict(token=self.token, games=games, records=records, activities=activities,
                        config=self.config(), locale_profiles=tool_paths.locale_emulator_profiles(self.config()),
                        stats=dict(games=len(visible), launchable=sum(g['launch_available'] for g in visible),
                                   played_hours=round(sum(g['play_seconds'] for g in visible) / 3600, 1),
                                   rated=sum(g.get('score') is not None for g in visible), records=len(records)),
                        tools=TOOL_DEFS, jobs=jobs, root=str(self.root), disk_ready=ready)

    def update_game(self, game_id, patch):
        if not isinstance(patch, dict):
            raise ValueError('游戏信息格式无效。')
        allowed = {'title', 'display_name', 'company', 'aliases', 'score', 'notes', 'analysis_notes', 'engine',
                   'launch_exe', 'launch_method', 'guide_note', 'open_guide_on_launch',
                   'launch_translator_on_launch', 'save_locations', 'deleted', 'play_seconds'}
        if set(patch) - allowed:
            raise ValueError('包含不可编辑字段。')
        clean = copy.deepcopy(patch)
        for key, value in clean.items():
            if key == 'display_name':
                if not isinstance(value, str) or len(value.strip()) > 500:
                    raise ValueError('显示名应为不超过 500 字的文字；留空使用原名。')
                clean[key] = value.strip()
            elif key == 'score':
                if value not in (None, '') and (isinstance(value, bool) or not math.isfinite(float(value)) or not 0 <= float(value) <= 100):
                    raise ValueError('评分应在 0 到 100 之间。')
                clean[key] = None if value in (None, '') else float(value)
            elif key == 'play_seconds':
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                    raise ValueError('游戏时间应为非负秒数。')
                clean[key] = int(value)
            elif key == 'aliases':
                if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
                    raise ValueError('别名应是文字列表。')
            elif key == 'save_locations':
                if not isinstance(value, list) or any(not isinstance(x, dict) or not isinstance(x.get('path'), str) for x in value):
                    raise ValueError('存档位置格式无效。')
            elif key in {'deleted', 'open_guide_on_launch', 'launch_translator_on_launch'}:
                if not isinstance(value, bool):
                    raise ValueError('开关值必须是 true 或 false。')
            elif not isinstance(value, str) or len(value) > 50000:
                raise ValueError('文本字段格式无效或过长。')
        if clean.get('launch_method', 'direct') not in ('direct', 'locale_emulator'):
            raise ValueError('启动方式只支持普通启动或 Locale Emulator。')
        with self.lock:
            library = self.library()
            entry = library['games'].get(game_id)
            if entry is None:
                raise ValueError('游戏不存在。')
            launch = clean.get('launch_exe')
            if launch and gal_discovery.is_resource_helper(Path(launch).name):
                raise ValueError('请选择游戏主程序，不能把辅助工具作为游戏启动。')
            if launch and not Path(launch).is_absolute() and len(Path(launch).parts) == 1:
                candidate = self.resolve(entry, entry.get('path', '')) / launch
                if candidate.is_file():
                    clean['launch_exe'] = str(candidate.relative_to(self.game_root(entry)))
            entry.update(clean, updated_at=now())
            write_json(self.library_path, library)
        return {'ok': True}

    @staticmethod
    def registration_text(value, path=False):
        if value is None:
            return ''
        if not isinstance(value, str):
            raise ValueError('路径和游戏信息应填写文字。')
        value = value.strip()
        if path and len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1].strip()
        return value

    def registration_entry(self, values):
        self.require_disk()
        raw_path = self.registration_text(values.get('path'), path=True)
        if not raw_path:
            raise ValueError('请填写游戏文件夹或 EXE 路径。')
        folder = (self.root / raw_path).resolve()
        launch = self.registration_text(values.get('launch_exe'), path=True)
        if folder.is_file() and folder.suffix.casefold() == '.exe':
            launch = launch or str(folder)
            folder = folder.parent
        if (folder == self.root or not folder.is_dir() or not folder.is_relative_to(self.root)
                or folder.is_relative_to(self.tools)):
            raise ValueError('请选择 Gal 游戏目录中的文件夹。')
        title = self.registration_text(values.get('title')) or folder.name
        if len(title) > 500:
            raise ValueError('游戏名称不能超过 500 字。')
        relative = folder.relative_to(self.root).as_posix()
        candidates = sorted(p for p in folder.iterdir()
                            if p.is_file() and not p.is_symlink()
                            and rating_tool.is_playable_exe(p.name))
        executable = (folder / launch).resolve() if launch else (candidates[0].resolve() if len(candidates) == 1 else None)
        if executable and gal_discovery.is_resource_helper(executable.name):
            raise ValueError('请选择游戏主程序，不能登记辅助工具。')
        if executable and (not executable.is_file() or executable.suffix.casefold() != '.exe'
                           or not executable.is_relative_to(folder)):
            raise ValueError('启动程序应是游戏目录内存在的 EXE。')
        if executable and executable not in candidates:
            candidates.append(executable)
        gid = str(self.root).casefold() + '::' + relative
        entry = dict(root=str(self.root), path=relative, title=title, display_name='',
            company=self.registration_text(values.get('company')), aliases=[],
            exe_paths=[p.relative_to(self.root).as_posix() for p in candidates],
            launch_exe=executable.relative_to(self.root).as_posix() if executable else '', launch_method='direct',
            score=None, play_seconds=0, play_sessions=[], save_locations=[], notes='', deleted=False,
            source='desktop_manual', created_at=now(), updated_at=now())
        return folder, gid, entry

    def register_game(self, values):
        folder, gid, entry = self.registration_entry(values)
        with self.lock:
            library = self.library()
            if any(self.resolve(item, item.get('path', '')) == folder for item in library['games'].values()):
                raise ValueError('该文件夹已有游戏条目，请直接编辑或恢复。')
            library['games'][gid] = entry
            write_json(self.library_path, library)
        return dict(ok=True, id=gid, needs_launch=not bool(entry['launch_exe']))

    def scan_library(self):
        self.require_disk()
        def run(job):
            self.require_disk()
            import gal_discovery
            cache_path = self.desktop / 'library_discovery_cache.json'
            with self.lock:
                existing = [self.resolve(item, item['path']) for item in self.library()['games'].values()
                            if item.get('path')]
            try:
                cache = read_json(cache_path, {})
            except (OSError, ValueError):
                cache = {}
            result = gal_discovery.discover_games(self.root, existing, cache)
            write_json(cache_path, result.pop('cache'), backup=False)
            return result
        return self.queue('扫描新增游戏', run, kind='discovery')

    def import_discovered(self, values):
        self.require_disk()
        selections = values.get('games')
        if not isinstance(selections, list) or not selections or len(selections) > 1000:
            raise ValueError('请选择要加入的游戏。')
        with self.lock:
            job = next((j for j in self.jobs if j['id'] == values.get('scan_id') and j['kind'] == 'discovery'), None)
            if not job or job['status'] != 'completed':
                raise ValueError('请先完成扫描，再选择游戏。')
            candidates = {item['path']: item for item in job.get('result', {}).get('candidates', [])}
            library = self.library()
            existing = {self.resolve(item, item.get('path', '')) for item in library['games'].values()}
            added, skipped, seen = [], [], set()
            for selection in selections:
                if not isinstance(selection, dict) or not isinstance(selection.get('path'), str):
                    raise ValueError('扫描选择格式无效。')
                path = selection['path']
                if path not in candidates or path in seen:
                    raise ValueError('选择包含扫描结果之外的目录或重复条目，请重新扫描。')
                seen.add(path)
                candidate = candidates[path]
                launch = selection.get('launch_exe', candidate.get('launch_exe', ''))
                if not isinstance(launch, str) or (launch and launch not in candidate['exe_paths']):
                    raise ValueError('请选择扫描识别到的启动程序。')
                folder = (self.root / path).resolve()
                if folder in existing:
                    skipped.append(path)
                    continue
                if not any((self.root / p).is_file() for p in candidate['exe_paths']):
                    raise ValueError('扫描到的游戏程序已不存在，请重新扫描。')
                folder, gid, entry = self.registration_entry(dict(path=path, title=candidate['title'],
                    company=candidate.get('company', ''), launch_exe=str(self.root / launch) if launch else ''))
                if not launch:
                    entry['launch_exe'] = ''
                entry['source'] = 'desktop_scan'
                entry['engine'] = candidate.get('engine', '')
                entry['exe_paths'] = sorted(set(entry['exe_paths'] + [p for p in candidate['exe_paths']
                    if (self.root / p).resolve().is_relative_to(folder) and (self.root / p).is_file()]))
                library['games'][gid] = entry
                existing.add(folder)
                added.append(gid)
            if added:
                write_json(self.library_path, library)
        return dict(ok=True, added=added, skipped=skipped)

    def save_config(self, patch):
        if not isinstance(patch, dict):
            raise ValueError('配置应是 JSON 对象。')
        with self.lock:
            config = self.config()
            for key, value in patch.items():
                if key not in config:
                    raise ValueError('未知配置项：' + key)
                if isinstance(config[key], dict):
                    if not isinstance(value, dict):
                        raise ValueError('配置分组应是对象。')
                    config[key].update(value)
                else:
                    config[key] = value
            if not isinstance(config['game_roots'], list) or not config['game_roots'] or any(not isinstance(x, str) or not x.strip() for x in config['game_roots']):
                raise ValueError('游戏根目录应是非空路径列表。')
            for key in ('include_profile_dirs', 'auto_match_external_saves'):
                if not isinstance(config[key], bool):
                    raise ValueError('扫描开关应是布尔值。')
            for key in ('range_days', 'top', 'samples'):
                val = config['date_scan'][key]
                if isinstance(val, bool) or not isinstance(val, int) or not 0 <= val <= 10000:
                    raise ValueError('日期扫描参数应为合理的非负整数。')
            for group, keys in [('locale_emulator', ('leproc_path', 'config_path', 'profile_name', 'profile_guid')),
                                ('translator', ('path',))]:
                if any(not isinstance(config[group].get(key), str) for key in keys):
                    raise ValueError('外部工具的路径与名称应是文字。')
            count = config['rating'].get('latest_count')
            if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 1000:
                raise ValueError('最近记录数量应在 1 到 1000 之间。')
            if not isinstance(config['locale_emulator']['arguments'], list) or any(not isinstance(x, str) for x in config['locale_emulator']['arguments']):
                raise ValueError('Locale Emulator 参数应是字符串数组。')
            write_json(self.config_path, config)
        return {'ok': True}

    def persist_jobs(self):
        # A dictionary entry and its context belong to the reader, not to
        # persistent service diagnostics. Keep live replies in memory only.
        jobs = [{k:v for k,v in j.items() if k!='result'} if j.get('kind')=='lookup' else j for j in self.jobs]
        write_json(self.jobs_path, jobs, backup=False)

    def jobs_view(self, compact=False, scan=''):
        with self.lock:
            recent = self.jobs[-150:][::-1]
            if not compact:
                return copy.deepcopy(recent)
            rows = []
            for j in recent:
                item = {k: v for k, v in j.items() if k not in ('checkpoint', 'translation_id')}
                if j.get('kind') == 'discovery' and j.get('id') != scan:
                    item.pop('result', None)
                rows.append(item)
            return copy.deepcopy(rows)

    def queue(self, title, work, kind='tool', game_id=None, metadata=None):
        with self.lock:
            if self.shutting_down:
                raise ValueError('正在准备拔出硬盘，暂不能启动新任务。')
            if any(j['kind'] == kind and (kind != 'launch' or j.get('game_id') == game_id)
                   and j['status'] in ('queued', 'running') for j in self.jobs):
                raise ValueError('同类任务正在执行，请等待当前任务完成。')
            job = dict(id=secrets.token_hex(8), title=title, kind=kind, game_id=game_id,
                       status='queued', started=now(), finished=None, message='正在准备。')
            if metadata:
                if set(metadata) - {'scene', 'lines', 'model', 'translation_id'}:
                    raise ValueError('不支持的任务字段。')
                job.update(copy.deepcopy(metadata))
            self.jobs.append(job)
            try:
                self.persist_jobs()
            except Exception:
                self.jobs.remove(job)
                raise
        def run():
            try:
                with self.lock:
                    job.update(status='running', message='正在执行。')
                    self.persist_jobs()
                result = work(job)
                with self.lock:
                    job.update(status='completed', result=result, message='已完成。', finished=now())
                    self.persist_jobs()
            except Exception as exc:
                with self.lock:
                    job.update(status='failed', message=str(exc), finished=now())
                    self.persist_jobs()
        with self.lock:
            try:
                threading.Thread(target=run, daemon=True).start()
            except Exception:
                job.update(status='failed', message='未能启动后台任务。', finished=now())
                self.persist_jobs()
                raise
            return {'job': copy.deepcopy(job)}

    def launch(self, game_id):
        self.require_disk()
        entry = self.get_game(game_id)
        if entry.get('deleted') or not entry.get('launch_exe'):
            raise ValueError('请先设置启动程序并恢复该游戏条目。')
        exe = self.resolve(entry, entry['launch_exe'])
        if gal_discovery.is_resource_helper(exe.name):
            raise ValueError('登记的程序是辅助工具，请先改选游戏主程序。')
        if not exe.is_file() or exe.suffix.casefold() != '.exe':
            raise ValueError('启动程序不存在：' + str(exe))
        row = rating_tool.row_from_library(game_id, entry)
        row.root, row.launch_exe = str(self.game_root(entry)), str(exe)
        command = rating_tool.launch_command(row, exe, self.config())
        if not command:
            raise ValueError('Locale Emulator 未配置或不存在，请检查设置。')
        def run(job):
            launched = []
            auxiliary_opened = False
            feed = self.live.new_feed(exe) if self.live.config(game_id)[1] else None
            def launch_process():
                self.require_disk()
                try:
                    process = subprocess.Popen(command, cwd=str(exe.parent))
                except OSError as exc:
                    if getattr(exc, 'winerror', None) != 740:
                        raise
                    process = windows_launch.run_elevated(command, cwd=str(exe.parent))
                launched.append(process)
                return process
            def checkpoint(value):
                nonlocal auxiliary_opened
                value = {**value, 'method': row.launch_method}
                with self.lock:
                    job.update(checkpoint=value, seconds=value['seconds'], settlement_due=True,
                               play_started=value['start'], pid=value['pid'],
                               message='游戏运行中，正在累计本次时长。')
                    self.persist_jobs()
                # Failure to read dialogue must never affect launch or timing.
                try:
                    self.live.observe(game_id, exe, value, feed)
                except Exception:
                    self.live.error = '随玩阅读未启动，计时继续。'
                if not auxiliary_opened:
                    auxiliary_opened = True
                    if entry.get('open_guide_on_launch') and entry.get('guide_note'):
                        try:
                            self.open_game(game_id, 'guide')
                        except (OSError, ValueError):
                            pass
                    translator = rating_tool.translator_path(self.config()) if entry.get('launch_translator_on_launch') else None
                    if translator:
                        try:
                            subprocess.Popen([str(translator)], cwd=str(translator.parent))
                        except OSError:
                            pass
            try:
                result = gal_timing.monitor(command, exe, launch_process, checkpoint, session_id=job['id'])
            finally:
                try:
                    self.live.finish(game_id)
                except Exception:
                    self.live.error = '随玩阅读已停止。'
                for process in launched:
                    if isinstance(process, windows_launch.ElevatedProcess):
                        process.close()
            result['method'] = row.launch_method
            with self.lock:
                if result.get('exit_code') and result['seconds'] < 10:
                    job['settlement_due'] = False
                    self.persist_jobs()
                    raise ValueError(f"程序启动后立即异常退出（{result['exit_code']}），没有累计时长。")
                self.settle_session(game_id, result)
                job['settlement_due'] = False
                self.persist_jobs()
            return result
        return self.queue(row.display_name or row.title, run, kind='launch', game_id=game_id)

    def settle_session(self, game_id, checkpoint, interrupted=False):
        """Apply one absolute timing checkpoint exactly once, including recovery."""
        if (not checkpoint.get('target_observed') or not checkpoint.get('session_id')
                or (checkpoint.get('final') and checkpoint.get('exit_code') and checkpoint.get('seconds', 0) < 10)):
            return
        seconds = max(0, int(checkpoint.get('seconds', 0)))
        if interrupted and not seconds:
            return
        with self.lock:
            library = self.library()
            current = library['games'].get(game_id)
            if current is None:
                raise ValueError('游玩记录关联的游戏条目不存在；计时检查点已保留。')
            sessions = current.setdefault('play_sessions', [])
            if any(s.get('session_id') == checkpoint['session_id'] for s in sessions):
                return
            session = dict(session_id=checkpoint['session_id'], start=checkpoint['start'],
                           end=checkpoint.get('end') or checkpoint['last_seen'], seconds=seconds,
                           method=checkpoint.get('method', 'direct'), exit_code=checkpoint.get('exit_code'),
                           interrupted=interrupted, processes=checkpoint.get('processes', []))
            current['play_seconds'] = int(current.get('play_seconds') or 0) + seconds
            sessions.append(session)
            current['updated_at'] = now()
            write_json(self.library_path, library)

    def open_game(self, game_id, action, index=0):
        self.require_disk()
        entry = self.get_game(game_id)
        if action == 'folder':
            path = self.resolve(entry, entry.get('path', ''))
        elif action == 'save':
            saves = entry.get('save_locations', [])
            if not isinstance(index, int) or index < 0 or index >= len(saves):
                raise ValueError('该存档位置不存在。')
            path = self.resolve(entry, saves[index]['path'])
        elif action == 'guide':
            value = entry.get('guide_note', '')
            if not value:
                raise ValueError('尚未设置攻略。')
            if urlparse(value).scheme in ('https', 'http'):
                os.startfile(value)
                return {'ok': True}
            path = self.resolve(entry, value)
        else:
            raise ValueError('未知打开操作。')
        if not path.exists():
            raise ValueError('路径不存在：' + str(path))
        if path.is_file():
            if action == 'save':
                path = path.parent
            elif action != 'guide' or path.suffix.lower() not in {'.txt','.pdf','.md','.png','.jpg','.jpeg','.webp','.html','.htm'}:
                raise ValueError('仅可打开文件夹或常见攻略文档。程序请通过启动按钮运行。')
        os.startfile(str(path))
        return {'ok': True}

    def open_record(self, identifier):
        with self.lock:
            if self.shutting_down:
                raise ValueError('正在准备拔出硬盘，暂不能打开阅读后台。')
            record = next((r for r in self.records() if r['id'] == identifier), None)
            if not record:
                raise ValueError('记录页不存在。')
            return dict(url=local_url(record['url']), title=record['title'], status='ready')

    def record_status(self, identifier):
        with self.lock:
            return copy.deepcopy(self.record_connections.get(identifier, {'status': 'idle'}))

    def register_record(self, values):
        self.get_game(values.get('game_id'))
        url = local_url(values.get('url'))
        title = str(values.get('title', '')).strip()
        if not title or len(title) > 150:
            raise ValueError('请填写简短的记录页名称。')
        with self.lock:
            records = read_json(self.records_path, [])
            if any(r['url'] == url and r['game_id'] == values['game_id'] for r in records):
                raise ValueError('该游戏已登记这个记录页。')
            record = dict(id=secrets.token_hex(8), title=title, game_id=values['game_id'], url=url, type='web',
                          description='已登记的本机记录页；请先启动它自己的记录服务。')
            records.append(record)
            write_json(self.records_path, records)
        return dict(ok=True, record=record)

    def task(self, values):
        action = values.get('action')
        self.require_disk()
        definition = next((x for x in TOOL_DEFS if x['id'] == action), None)
        if not definition:
            raise ValueError('未知工具。')
        entry = self.get_game(values.get('game_id')) if definition['requires_game'] else None
        arguments = []
        if entry:
            folder = self.resolve(entry, entry.get('path', ''))
            if not folder.is_dir():
                raise ValueError('游戏文件夹不存在。')
            arguments = ['--game-root', str(self.game_root(entry)), '--game-path', entry['path'],
                         '--display-name', entry.get('display_name') or entry.get('title') or folder.name,
                         '--game-id', values['game_id'], '--engine', entry.get('engine') or '']
            for save in entry.get('save_locations', []):
                if save.get('path') and save.get('confirmed'):
                    arguments += ['--save-location', str(self.resolve(entry, save['path']))]
        source = None
        if any(f.get('name') == 'source' for f in definition['fields']):
            value = str(values.get('source') or '').strip()
            if not value:
                raise ValueError('请填写资源路径。')
            source = folder / value
            gal_resources.validate_source(action, folder, source)
        def run(job):
            self.require_disk()
            if source is not None:
                gal_resources.validate_source(action, folder, source)
            reports = self.desktop / 'reports'
            reports.mkdir(parents=True, exist_ok=True)
            report = reports / (job['id'] + '.txt')
            job['result'] = {'report': str(report)}
            if action in ('analysis_snapshot', 'kirikiri_inspect'):
                listing = self.resource_files(values['game_id'])
                files = listing['files']
                if action == 'kirikiri_inspect':
                    files = [f for f in files if f['ext'] in {'.xp3', '.ks', '.tjs', '.ksd', '.tsd'}]
                with report.open('x', encoding='utf-8') as out:
                    print(definition['title'], now(), folder, sep='\n', file=out)
                    print('仅文件名和字节数。清单有上限，未打开文件内容。', file=out)
                    if listing['truncated']:
                        print('已达上限，仅列出部分候选。', file=out)
                    for f in files:
                        print(f['size'], f['path'], sep='\t', file=out)
                return dict(report=str(report), count=len(files), truncated=listing['truncated'])
            if action in ('index_refresh', 'index_rebuild'):
                script = 'find_played_games_by_date.py'
                args = ['2000-01-01', '--top', '1', '--refresh-cache' if action == 'index_refresh' else '--rebuild-cache']
            elif action == 'inventory':
                script = 'library_inventory_scan.py'
                depth = int(values.get('depth') or 4)
                if not 1 <= depth <= 12:
                    raise ValueError('扫描深度应在 1 到 12 之间。')
                args = ['--max-depth', str(depth)]
                bucket = str(values.get('bucket') or '').strip()
                if bucket:
                    candidate = (self.root / bucket).resolve()
                    if candidate.parent != self.root or not candidate.is_dir() or candidate == self.tools:
                        raise ValueError('请选择 Gal 下的顶层游戏目录。')
                    args += ['--bucket', bucket]
            else:
                plans = {
                    'g00_inspect': ('g00_workbench.py', ['list']),
                    'g00_decode': ('g00_workbench.py', ['convert', '--g00-path', str(source),
                                   '--skip-existing','--no-external-fallback',
                                   *(['--all-frames'] if values.get('all_frames') is True else []),
                                   *(['--prefix='+str(values['prefix'])] if values.get('prefix') else [])]),
                }
                script, tail = plans[action]
                args = arguments + tail
            command = [sys.executable, '-X', 'utf8', str(self.tools / 'code' / script), *args]
            with report.open('w', encoding='utf-8') as output:
                output.write(definition['title'] + '\n' + now() + '\n\n')
                output.flush()
                child = subprocess.Popen(command, cwd=str(self.tools), stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                         creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                code = child.wait()
            if code:
                raise ValueError('工具未完成，请查看输出报告。退出码：' + str(code))
            if action in ('index_refresh', 'index_rebuild'):
                self._activity_stamp = None
            return {'report': str(report)}
        return self.queue(definition['title'], run, game_id=values.get('game_id'))

    def open_job(self, identifier):
        job = next((x for x in self.jobs if x['id'] == identifier), None)
        path = Path((job or {}).get('result', {}).get('report', ''))
        if not path.is_file() or not path.resolve().is_relative_to((self.desktop / 'reports').resolve()):
            raise ValueError('这个任务没有可打开的输出报告。')
        os.startfile(str(path))
        return {'ok': True}

    def resource_files(self, game_id):
        if not isinstance(game_id, str):
            raise ValueError('请选择游戏。')
        with self.lock:
            if self.shutting_down or game_id in self.listing:
                raise ValueError('正在列出资源或准备退出，请稍后重试。')
            self.listing.add(game_id)
        try:
            self.require_disk()
            entry = self.get_game(game_id)
            result = gal_resources.list_resources(self.resolve(entry, entry.get('path', '')))
            result['analysis'] = gal_engine.analyze(result['files'], entry.get('engine', ''), result['truncated'])
            return result
        finally:
            with self.lock:
                self.listing.discard(game_id)

    def backup_data(self):
        def run(job):
            from gal_backup import snapshot
            receipt = snapshot(self, self.tools.parent / 'GalWorkbench-Backups')
            report = self.desktop / 'reports' / (job['id'] + '.txt')
            report.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(receipt['report'], report)
            return dict(receipt, report=str(report))
        return self.queue('备份游戏库和阅读资料', run, kind='backup')

    def assist(self, request):
        """Only discover names until a particular resource is selected."""
        game_id, goal = request.get('game_id'), request.get('goal')
        entry = self.get_game(game_id)
        if goal in ('script_preview', 'script_import'):
            import gal_scripts
            with self.lock:
                if self.shutting_down:
                    raise ValueError('工作台正在退出，请稍后再试。')
                self.reading_active += 1
            try:
                return gal_scripts.dispatch(self, entry, request)
            finally:
                with self.lock:
                    self.reading_active -= 1
        if goal in ('notes', 'translation'):
            # Shortcut for the local reader skill. Never retry a chargeable
            # model, replace an edit or leak the rest of the scene.
            scene, line = request.get('scene'), request.get('line')
            if type(line) is not int or type(scene) is not int:
                raise ValueError('请选择已导入场景中的一句原文。')
            def read(op, **kw):
                return self.reading(dict(action=op, game_id=game_id, scene=scene, **kw))
            row = read('view', through=line)['rows'][-1]
            if row.get('restricted'):
                raise ValueError('已有译稿参考了后文，未展开也未覆盖。')
            if row.get('zh'):
                fields = ('note', 'pun') if goal == 'notes' else ('zh',)
                return dict(line=line, scene=scene, stale=bool(row.get('stale')),
                            **{field: row.get(field) or '' for field in fields})
            args = dict(lines=[line], model='offline-light')
            preview = read('context', **args)
            # Check for a manual or background edit between view and context.
            current = read('view', through=line)['rows'][-1]
            if current['version'] != row['version']:
                raise ValueError('已有更新，请重新读取。')
            return read('translate_job', **args, stamp=preview['stamp'], request_id=preview['request_id'])
        if goal == 'read':
            import re
            import unicodedata
            def norm(name):
                return ''.join(c for c in unicodedata.normalize('NFKC', name or '').casefold() if c.isalnum())
            names = {norm(v) for v in (entry.get('title'), entry.get('display_name'), *(entry.get('aliases') or []))}
            candidates = self.reading({'game_id': game_id, 'action': 'sources'})['sources']
            matches = [source for source in candidates
                       if any(len(s) >= 2 and s in names for s in
                              (norm(re.sub(r'_[a-fA-F0-9]{8}$', '', part.strip()))
                               for part in source['label'].split('·')))]
            return dict(records=[r['title'] for r in self.records() if r['game_id'] == game_id],
                        sources=matches, needs_verification=True)
        if goal == 'saves':
            return dict(locations=[dict(index=i, confirmed=bool(v.get('confirmed')), path=v['path'])
                                   for i, v in enumerate(entry.get('save_locations', [])) if v.get('path')])
        if goal == 'images':
            listing = self.resource_files(game_id)
            return dict(choices=[f for f in listing['files'] if f['ext'] == '.g00'], truncated=listing['truncated'])
        if goal != 'picture':
            raise ValueError('请选择想找的内容。')
        self.require_disk()
        relative = request.get('source')
        if not isinstance(relative, str) or not relative or Path(relative).anchor:
            raise ValueError('请先选择一张游戏内的图片。')
        folder = self.resolve(entry, entry.get('path', ''))
        source = folder / relative
        gal_resources.validate_source('g00_view', folder, source)
        def convert(job):
            self.require_disk()
            return gal_resources.convert_image(folder, source, self.desktop / 'pictures' / job['id'])
        return self.queue('查看图片 · ' + source.name, convert, kind='picture', game_id=game_id)

    def picture(self, job_id):
        with self.lock:
            job = next((j for j in self.jobs if j['id'] == job_id and j['kind'] == 'picture'
                        and j['status'] == 'completed'), None)
            if not job or len(job_id) != 16 or any(c not in '0123456789abcdef' for c in job_id):
                raise ValueError('图片尚未就绪。')
            path = Path(job['result']['file'])
        if (path.suffix.lower() != '.png' or path.resolve().parent != self.desktop / 'pictures' / job_id
                or not path.is_file() or path.stat().st_size > 96 * 1024 * 1024):
            raise ValueError('输出图片不可用。')
        return path.read_bytes()
