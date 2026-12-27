"""Allow framing only by the verified, running sibling Fuuko workbench."""
from __future__ import annotations

from functools import lru_cache
from http.client import HTTPConnection, HTTPException
import importlib.util
import json
import os
from pathlib import Path
import re


_PARENT = Path(__file__).resolve().parents[2]
_FUUKO = next((_PARENT / name for name in ('Fuuko', 'Fuuko_Workbench', 'Fuuko_Workbench-main')
               if (_PARENT / name / 'shared/wbkit.py').is_file()), _PARENT / 'Fuuko')


def _runtime_path() -> Path:
    # Mirror fuuko_app.default_data_dir without importing the launcher or
    # calling running_service(), which may stop a service of another version.
    if os.environ.get('FUUKO_DATA'):
        base = Path(os.environ['FUUKO_DATA']).expanduser()
    else:
        legacy = Path(_FUUKO.anchor) / 'AppData' / 'Fuuko'
        if legacy.is_dir() and any((_FUUKO / 'apps').glob('*.json')):
            base = legacy
        else:
            base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local/share') / 'Fuuko'
    return base / 'runtime.json'


@lru_cache(maxsize=1)
def _kit():
    # Use Fuuko's own PID-reuse guard. Keep sys.path and Gal's imports intact.
    path = _FUUKO / 'shared/wbkit.py'
    spec = importlib.util.spec_from_file_location('_gal_fuuko_wbkit', path)
    if spec is None or spec.loader is None:
        raise ImportError('wbkit unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def hub_origin() -> str:
    """Return one canonical loopback origin, or '' to keep framing disabled."""
    try:
        path = _runtime_path()
        if str(path).startswith(('\\\\', '//')) or not path.is_file() or path.stat().st_size > 8192:
            return ''
        runtime = _kit().read_runtime(path)
        if not runtime or runtime.get('app') != 'fuuko':
            return ''
        match = re.fullmatch(r'http://127\.0\.0\.1:([1-9][0-9]{0,4})/?', runtime['url'])
        if not match or (port := int(match[1])) > 65535:
            return ''
        # Never follow redirects, consult proxies, or send the control secret.
        client = HTTPConnection('127.0.0.1', port, timeout=0.5)
        try:
            client.request('GET', '/api/health')
            response = client.getresponse()
            if response.status != 200:
                return ''
            raw = response.read(4097)
        finally:
            client.close()
        if len(raw) > 4096:
            return ''
        health = json.loads(raw)
        if (isinstance(health, dict) and health.get('ok') is True and health.get('app') == 'fuuko'
                and type(health.get('pid')) is int and health['pid'] == runtime['pid']):
            return f'http://127.0.0.1:{port}'
    except (ImportError, AttributeError, OSError, HTTPException, KeyError, TypeError,
            ValueError, RuntimeError, SyntaxError):
        pass
    return ''
