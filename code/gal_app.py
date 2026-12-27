"""Start the local Gal desktop service and its native window."""
from __future__ import annotations
import argparse
import contextlib
import json
import mimetypes
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
import urllib.request

import gal_embedding

APP = 'gal-workbench'
VERSION = '0.7.0'
RUNTIME = Path(__file__).resolve().parents[1] / 'resources/desktop/runtime.json'


def request_json(url, body=None):
    request = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                     headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.load(response)


def active_runtime():
    try:
        # A client attaching to an existing service needs no storage drivers,
        # removable-library probes, launchers or model imports.
        tools = RUNTIME.parents[2]
        value = json.loads(RUNTIME.read_text(encoding='utf-8-sig'))
        parsed = urlparse(value['url'])
        if (value.get('app') != APP or not parsed.port
                or value['url'] != f'http://127.0.0.1:{parsed.port}/'
                or Path(value['tools']).resolve() != tools
                or type(value.get('pid')) is not int or value['pid'] <= 0):
            return None
        health = request_json(value['url'].rstrip('/') + '/api/health')
        if (health.get('app') == APP and health.get('pid') == value['pid']
                and Path(health['tools']).resolve() == tools
                and health.get('workspace_id') == value['workspace_id']
                == json.loads((tools / 'resources/gal_workspace.json').read_text(encoding='utf-8-sig'))['workspace_id']):
            # The native launcher prints this result. Never expose the private
            # shutdown credential or future internal runtime fields.
            return {k: value[k] for k in ('app', 'pid', 'url', 'tools', 'workspace_id')}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def _begin_stop(service):
    # Serialize with task admission, including translations and timer startup.
    with service.lock:
        if service.shutting_down:
            return '正在关闭或准备拔出硬盘，请等待当前操作完成。'
        if getattr(service, 'listing', None):
            return '正在列出资源，请等待完成。'
        if getattr(service, 'reading_active', 0):
            return '阅读或翻译任务仍在进行，请先等待完成。'
        if any(j['status'] in ('queued', 'running') for j in service.jobs):
            return '任务或游戏计时仍在进行，请先等待完成；关闭窗口即可隐藏工作台。'
        if any(v.get('status') == 'starting' for v in service.record_connections.values()):
            return '阅读后台仍在启动，请等待连接完成。'
        service.shutting_down = True
    return ''


def make_server(service, port=16273):
    import gal_service as gs
    from gal_catalog import Catalog
    catalog = Catalog(service)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            try:
                print(gs.now(), fmt % args, flush=True)
            except (OSError, ValueError):
                pass

        def send(self, body, status=200, mime='application/json; charset=utf-8'):
            raw = json.dumps(body, ensure_ascii=False).encode('utf-8') if not isinstance(body, bytes) else body
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            if mime.startswith('text/html'):
                ancestor = gal_embedding.hub_origin() or "'none'"
                self.send_header('Content-Security-Policy', 'frame-ancestors ' + ancestor)
            self.end_headers()
            self.wfile.write(raw)

        def valid_host(self):
            return self.headers.get_all('Host') == [f'127.0.0.1:{self.server.server_port}']

        def valid_token(self, header, expected):
            values = self.headers.get_all(header) or []
            return (len(values) == 1 and values[0].isascii()
                    and secrets.compare_digest(values[0], expected))

        def do_GET(self):
            if not self.valid_host():
                return self.send({'error': '无效的本机地址。'}, 403)
            try:
                path = urlparse(self.path).path
                if path == '/api/health':
                    return self.send(dict(ok=True, app=APP, version=VERSION, pid=os.getpid(), tools=str(service.tools),
                                          workspace_id=service.workspace.get('workspace_id')))
                if path == '/api/session':
                    return self.send(dict(token=service.token, version=VERSION, tools=gs.TOOL_DEFS))
                if path == '/api/state':
                    return self.send(dict(catalog.view(service.state()), version=VERSION,
                                          library_bound=(service.data / "library_location.json").is_file()))
                if path == '/api/cover':
                    key = parse_qs(urlparse(self.path).query).get('id', [''])[0]
                    try:
                        raw = catalog.picture(key)
                    except (OSError, ValueError):
                        raw = None
                    if raw:
                        return self.send(raw, mime='image/jpeg')
                    return self.send({'error': '没有这张本地封面。'}, 404)
                if path == '/api/jobs':
                    params = parse_qs(urlparse(self.path).query)
                    return self.send({'jobs': service.jobs_view(compact=params.get('compact') == ['1'],
                                                                scan=params.get('scan', [''])[0])})
                if path == '/api/games/files':
                    game_id = parse_qs(urlparse(self.path).query).get('id', [''])[0]
                    return self.send(service.resource_files(game_id))
                if path == '/api/picture':
                    try:
                        return self.send(service.picture(parse_qs(urlparse(self.path).query).get('id', [''])[0]), mime='image/png')
                    except (OSError, ValueError):
                        return self.send({'error':'找不到这张预览图。'}, 404)
                if path == '/api/records/status':
                    identifier = parse_qs(urlparse(self.path).query).get('id', [''])[0]
                    return self.send(service.record_status(identifier))
                files = {'/': 'index.html', '/index.html': 'index.html', '/app.js': 'app.js',
                         '/actions.js': 'actions.js', '/actions.css': 'actions.css',
                         '/vndb.js': 'vndb.js', '/folio.css': 'folio.css',
                         '/live.js': 'live.js', '/live.css': 'live.css',
                         '/routes.js': 'routes.js', '/routes.css': 'routes.css',
                         '/reading.js': 'reading.js', '/reading.css': 'reading.css',
                         '/style.css': 'style.css', '/styles.css': 'style.css',
                         '/favicon.ico': 'app.ico'}
                if path not in files:
                    return self.send({'error': '页面不存在。'}, 404)
                file = service.tools / 'code/gal_ui' / files[path]
                if not file.is_file():
                    return self.send({'error': '页面文件尚未就绪。'}, 503)
                return self.send(file.read_bytes(), mime=(mimetypes.guess_type(file.name)[0] or 'application/octet-stream'))
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            except Exception as exc:
                self.send({'error': str(exc)}, 500)

        def do_POST(self):
            route = urlparse(self.path).path
            origins = self.headers.get_all('Origin') or []
            expected = f'http://127.0.0.1:{self.server.server_port}'
            if route == '/api/shutdown':
                authorized = not origins and self.valid_token('X-WB-Control', self.server.control)
            else:
                authorized = (not origins or origins == [expected]) and self.valid_token('X-Gal-Token', service.token)
            if not self.valid_host() or not authorized:
                return self.send({'error': '本机请求验证失败，请刷新页面。'}, 403)
            try:
                length = int(self.headers.get('Content-Length', 0))
                if not 0 < length <= 1024 * 1024:
                    return self.send({'error': '请求大小无效。'}, 413)
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError('请求应是 JSON 对象。')
                if route == '/api/library/bind':
                    import gal_setup
                    result = gal_setup.bind(service, body)
                elif route == '/api/vndb':
                    result = catalog.request(body)
                elif route == '/api/reading':
                    result = service.reading(body)
                elif route == '/api/routes':
                    result = service.route_request(body)
                elif route == '/api/live':
                    service.live.port = self.server.server_port
                    result = service.live_request(body)
                elif route == '/api/protection':
                    import gal_protection
                    result = gal_protection.report()
                elif route == '/api/backup':
                    result = service.backup_data()
                elif route == '/api/storage/open':
                    import gal_storage
                    home = gal_storage.home(service.data.parent)
                    if not home.is_dir():
                        raise ValueError('尚未创建资料目录。')
                    os.startfile(str(home))
                    result = {'ok': True}
                elif route == '/api/assist':
                    result = service.assist(body)
                elif route == '/api/games/update':
                    result = service.update_game(body.get('id'), body.get('patch'))
                elif route == '/api/games/register':
                    result = service.register_game(body)
                elif route == '/api/games/scan':
                    result = service.scan_library()
                elif route == '/api/games/import':
                    result = service.import_discovered(body)
                elif route == '/api/games/launch':
                    result = service.launch(body.get('id'))
                elif route == '/api/games/open':
                    result = service.open_game(body.get('id'), body.get('action'), body.get('index', 0))
                elif route == '/api/config':
                    result = service.save_config(body.get('config'))
                elif route == '/api/tasks':
                    result = service.task(body)
                elif route == '/api/records/open':
                    result = service.open_record(body.get('id'))
                elif route == '/api/records/register':
                    result = service.register_record(body)
                elif route == '/api/jobs/open':
                    result = service.open_job(body.get('id'))
                elif route == '/api/prepare-eject':
                    result = service.prepare_eject()
                    try:
                        self.send(result)
                        self.wfile.flush()
                    finally:
                        threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                elif route in ('/api/stop', '/api/shutdown'):
                    if body.get('force', False) is not False:
                        return self.send({'error': '不支持强制关闭。', 'allow_force': False}, 409)
                    busy = _begin_stop(service)
                    if busy:
                        if route == '/api/stop':
                            raise ValueError(busy)
                        return self.send({'error': busy, 'allow_force': False}, 409)
                    try:
                        self.send({'ok': True})
                        self.wfile.flush()
                    finally:
                        threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                else:
                    return self.send({'error': '接口不存在。'}, 404)
                return self.send(result)
            except (ValueError, KeyError, TypeError, OSError) as exc:
                self.send({'error': str(exc)}, 400)
            except Exception as exc:
                traceback.print_exc()
                self.send({'error': str(exc)}, 500)

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = False
        control = secrets.token_urlsafe(24)

    try:
        return Server(('127.0.0.1', port), Handler)
    except OSError as exc:
        if port and (getattr(exc, 'winerror', None) == 10048 or exc.errno in (48, 98, 10048)):
            return Server(('127.0.0.1', 0), Handler)
        raise


def serve(port):
    import gal_service as gs
    from gal_runtime import ServerLease
    with ServerLease(gs.DESKTOP / 'service'):
        import gal_setup
        gal_setup.ensure_workspace(gs.TOOLS)
        service = gs.Workbench()
        server = make_server(service, port)
        try:
            runtime = dict(app=APP, pid=os.getpid(), url=f'http://127.0.0.1:{server.server_port}/',
                           tools=str(gs.TOOLS), workspace_id=service.workspace['workspace_id'],
                           started=gs.now(), control=server.control)
            gs.write_json(RUNTIME, runtime, backup=False)
            server.serve_forever()
        finally:
            server.server_close()
            with contextlib.suppress(OSError, ValueError):
                current = gs.read_json(RUNTIME, {})
                if (isinstance(current, dict) and current.get('pid') == os.getpid()
                        and current.get('control') == server.control):
                    RUNTIME.unlink()


def open_app(no_window=False, port=16273):
    import gal_service as gs
    from gal_runtime import ServerLease
    gs.DESKTOP.mkdir(parents=True, exist_ok=True)
    with ServerLease(gs.DESKTOP / 'launcher'):
        runtime = active_runtime()
        if not runtime:
            with (gs.DESKTOP / 'server.log').open('a', encoding='utf-8') as log:
                subprocess.Popen([sys.executable, '-X', 'utf8', str(Path(__file__).resolve()), 'serve', '--port', str(port)],
                                 cwd=str(gs.TOOLS), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                 creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                runtime = active_runtime()
                if runtime:
                    break
                time.sleep(.2)
            if not runtime:
                raise RuntimeError('工作台服务未能启动，请查看 resources/desktop/server.log。')
        if not no_window:
            native = gs.TOOLS / 'host' / 'GalWorkbench.exe'
            if native.is_file():
                subprocess.Popen([str(native)], cwd=str(native.parent))
            else:
                import webbrowser
                webbrowser.open(runtime['url'])
        return runtime


def main():
    from gal_runtime import ReaderAlreadyRunning
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', nargs='?', choices=['open', 'serve'], default='open')
    parser.add_argument('--no-window', action='store_true')
    parser.add_argument('--port', type=int, default=16273)
    args = parser.parse_args()
    try:
        if args.command == 'serve':
            serve(args.port)
        else:
            result = open_app(args.no_window, args.port)
            if sys.stdout:
                print(json.dumps(result, ensure_ascii=False))
        return 0
    except ReaderAlreadyRunning:
        return 0
    except Exception as exc:
        if sys.stderr:
            traceback.print_exc()
        if os.name == 'nt' and not args.no_window and args.command == 'open':
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(exc), 'Gal 工作台', 0x10)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
