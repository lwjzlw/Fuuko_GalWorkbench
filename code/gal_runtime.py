"""Shared local service lock and verified parent origin."""
import json
import os
from pathlib import Path
import urllib.request
from urllib.parse import urlsplit

import gal_embedding

TOOLS = Path(__file__).resolve().parents[1]


def desktop_frame_ancestor() -> str:
    """Require the companion desktop before allowing its verified Fuuko parent."""
    try:
        runtime = json.loads((TOOLS / 'resources/desktop/runtime.json').read_text(encoding='utf-8'))
        marker = json.loads((TOOLS / 'resources/gal_workspace.json').read_text(encoding='utf-8'))
        url = urlsplit(runtime['url'])
        if (runtime.get('app') != 'gal-workbench' or type(runtime.get('pid')) is not int or runtime['pid'] <= 0
                or url.scheme != 'http' or url.hostname != '127.0.0.1' or not url.port
                or url.netloc != f'127.0.0.1:{url.port}' or url.path not in ('', '/')
                or url.query or url.fragment or Path(runtime['tools']).resolve() != TOOLS.resolve()
                or marker.get('app') != 'gal-workbench' or not marker.get('workspace_id')
                or runtime.get('workspace_id') != marker['workspace_id']):
            return "'none'"
        origin = f'http://127.0.0.1:{url.port}'
        with urllib.request.urlopen(origin + '/api/health', timeout=.6) as response:
            if getattr(response, 'url', origin + '/api/health') != origin + '/api/health':
                return "'none'"
            health = json.load(response)
        if (isinstance(health, dict) and health.get('app') == 'gal-workbench'
                and health.get('pid') == runtime.get('pid')
                and health.get('workspace_id') == marker['workspace_id']
                and Path(health['tools']).resolve() == TOOLS.resolve()):
            hub = gal_embedding.hub_origin()
            return origin + ' ' + hub if hub else origin
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return "'none'"


class ReaderAlreadyRunning(RuntimeError):
    pass


class StateConflict(ValueError):
    pass


class ServerLease:
    """One writer process per reader data directory; OS releases the lock on exit."""
    def __init__(self, directory: Path):
        self.path = directory / "work_out" / "reader.lock"
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open("a+b")
        if self.file.seek(0, 2) == 0:
            self.file.write(b"0")
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            raise ReaderAlreadyRunning("同一数据目录的查看器已在启动或运行。") from exc
        return self

    def __exit__(self, *exc):
        self.file.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
        self.file.close()
