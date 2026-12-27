"""First run for an independent copy. No directory search until explicitly bound."""
from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import tool_paths


def _create(path: Path, document: dict):
    with path.open('x', encoding='utf-8') as handle:
        json.dump(document, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
        handle.flush()
        os.fsync(handle.fileno())


def ensure_workspace(tools: Path) -> str:
    folder = Path(tools) / 'resources'
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / 'gal_workspace.json'
    if not os.path.lexists(marker):
        if any((folder / name).exists() for name in ('game_library.json', tool_paths.LIBRARY_LOCATION_FILE)):
            raise ValueError('已存在旧库，请先从同一份备份恢复 gal_workspace.json。')
        _create(marker, dict(app='gal-workbench', workspace_id=str(uuid4()), portable=True))
    workspace = tool_paths.workspace_id_for(tools)
    try:
        UUID(workspace)
    except ValueError as exc:
        raise ValueError('工作区标记无效，请从备份恢复 gal_workspace.json。') from exc
    return workspace


def bind(service, body: dict):
    from gal_service import write_json
    root = body.get('root')
    if body.get('confirmed') is not True or not isinstance(root, str) or not root.strip():
        raise ValueError('请确认游戏目录。')
    path = Path(root.strip())
    if (not path.is_absolute() or not path.name or '..' in path.parts or
            str(path).startswith(('\\\\', '//')) or any(':' in v for v in path.parts[1:])):
        raise ValueError('请使用已有游戏目录的完整本机路径，不能选择整个磁盘。')
    folder = path.resolve(strict=True)
    tools = service.tools.resolve()
    if (not folder.name or not folder.is_dir() or str(folder).startswith(('\\\\', '//'))
            or tools.is_relative_to(folder) or folder.is_relative_to(tools)):
        raise ValueError('请把工作台和游戏库放在两个独立目录下。')
    location = service.data / tool_paths.LIBRARY_LOCATION_FILE
    marker = folder / tool_paths.LIBRARY_MARKER_NAME
    with service.state_lock, service.lock:
        if service.shutting_down or any(job['status'] in ('running', 'queued') for job in service.jobs):
            raise ValueError('请等待后台任务完成。')
        key = ensure_workspace(tools)
        if key != service.workspace.get('workspace_id'):
            raise ValueError('工作区标记发生变化，请重启工作台。')
        if os.path.lexists(location):
            if service.root.resolve() == folder and service.disk_ready():
                return dict(ok=True)
            raise ValueError('此工作台已有游戏目录。请接回对应的游戏盘。')
        if not os.path.lexists(marker):
            if service.library()['games']:
                raise ValueError('已有登记记录，请使用带原标记的游戏库。')
            _create(marker, dict(app=tool_paths.LIBRARY_MARKER_APP, workspace_id=key))
        if not tool_paths.is_library_marker(folder, key):
            raise ValueError('目录已有其他工作区的标记，已保留原文件。请使用配套工作台或恢复原 resources。')
        write_json(location, dict(library_root=str(folder)), backup=False)
        service.root = folder
        tool_paths.ROOT_DIR = folder
        service._path_checks.clear()
        return dict(ok=True)
