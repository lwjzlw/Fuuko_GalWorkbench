"""Fuuko framing and manifest tests. Never open, register or stop a real app."""
from __future__ import annotations

import json
from http.client import HTTPConnection
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_embedding as embed  # noqa: E402
import gal_app  # noqa: E402
import gal_service as gs  # noqa: E402
import gal_runtime  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
FUUKO = embed._FUUKO
KIT = FUUKO / 'shared/wbkit.py'


class EmbeddingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {'FUUKO_DATA': temp.name})
        env.start()
        self.addCleanup(env.stop)
        self.path = Path(temp.name) / 'runtime.json'
        self.path.write_text('{}', encoding='utf-8')
        self.origin = 'http://127.0.0.1:17800'
        self.runtime = dict(app='fuuko', url=self.origin + '/', pid=os.getpid(), control='test-only')
        self.health = dict(ok=True, app='fuuko', pid=os.getpid())

    def test_exact_origin_no_secret_or_proxy(self):
        with patch.object(embed, '_kit') as kit, patch.object(embed, 'HTTPConnection') as connection:
            kit.return_value.read_runtime.return_value = self.runtime
            client = connection.return_value
            client.getresponse.return_value.status = 200
            client.getresponse.return_value.read.return_value = json.dumps(self.health).encode()
            self.assertEqual(embed.hub_origin(), self.origin)
            kit.return_value.read_runtime.assert_called_once_with(self.path)
            connection.assert_called_once_with('127.0.0.1', 17800, timeout=0.5)
            client.request.assert_called_once_with('GET', '/api/health')
            client.close.assert_called_once()

    def test_invalid_runtime_causes_no_network(self):
        with patch.object(embed, '_kit') as kit, patch.object(embed, 'HTTPConnection') as connection:
            for value in [None, {}, {**self.runtime, 'app': 'other'}]:
                kit.return_value.read_runtime.return_value = value
                self.assertEqual(embed.hub_origin(), '')
            for url in [self.origin + '/bad', self.origin + '/?test=1', self.origin + '#a',
                        'https://127.0.0.1:17800/', 'http://127.0.0.1:99999', 'http://127.0.0.1:0',
                        'http://localhost:17800', 'http://127.0.0.1:123@remote.invalid/',
                        'http://u:p@127.0.0.1:17800/', 'http://127.0.0.1:*', self.origin + '\n']:
                kit.return_value.read_runtime.return_value = {**self.runtime, 'url': url}
                self.assertEqual(embed.hub_origin(), '')
            connection.assert_not_called()

    def test_bad_health_fails_closed(self):
        with patch.object(embed, '_kit') as kit, patch.object(embed, 'HTTPConnection') as connection:
            kit.return_value.read_runtime.return_value = self.runtime
            client = connection.return_value
            response = client.getresponse.return_value
            for status, value in [(302, self.health), (400, self.health), (200, {'ok': True}),
                                  (200, {**self.health, 'app': 'other'}),
                                  (200, {**self.health, 'ok': False}),
                                  (200, {**self.health, 'pid': 0}),
                                  (200, {**self.health, 'pad': 'a'*4096})]:
                response.status = status
                response.read.return_value = json.dumps(value).encode()
                self.assertEqual(embed.hub_origin(), '')
            client.request.side_effect = TimeoutError()
            self.assertEqual(embed.hub_origin(), '')

    def test_uninstalled_hub_does_not_break_standalone(self):
        with patch.object(embed, '_kit', side_effect=FileNotFoundError()):
            self.assertEqual(embed.hub_origin(), '')

    @unittest.skipUnless(KIT.is_file(), 'optional sibling Fuuko')
    def test_live_isolated_wbkit_on_random_port(self):
        kit = embed._kit()
        hub = kit.WorkbenchApp('fuuko', '测试', self.path.parent, self.path, port=0)
        url = hub.start()
        try:
            self.assertEqual(embed.hub_origin(), url.rstrip('/'))
            with patch.object(kit, 'pid_alive', return_value=False):
                self.assertEqual(embed.hub_origin(), '')
        finally:
            hub.stop()
        self.assertEqual(embed.hub_origin(), '')

    @unittest.skipUnless((FUUKO / 'registry.py').is_file(), 'optional sibling Fuuko')
    def test_protocol_manifest_uses_one_runtime_and_disallows_force(self):
        # Keep Fuuko imports outside the test interpreter. The protocol parser
        # performs no registration, network access, application start or stop.
        probe = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import registry
manifest = Path(sys.argv[2])
app = registry.validate(json.loads(manifest.read_text(encoding='utf-8')), manifest)
args, cwd = registry.build_command(app)
assert app['id'] == 'gal' and app['open'] == ['tab', 'window']
assert Path(cwd) == manifest.parent and Path(app['icon']).is_file()
assert args[-1] == 'serve' and Path(cwd, args[-2]).is_file()
assert app['stop']['type'] == 'wbkit' and not app['stop']['allow_force']
assert app['health']['type'] == 'runtime'
assert app['stop']['runtime'] == app['health']['path'] == app['url']['runtime']
assert Path(app['url']['runtime']) == manifest.parent / 'resources/desktop/runtime.json'
"""
        subprocess.run([sys.executable, '-B', '-I', '-X', 'utf8', '-c', probe, str(FUUKO),
                        str(ROOT / 'workbench.json')], check=True, timeout=15,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


class DesktopProtocolTests(unittest.TestCase):
    """Use a fresh service, workspace and port. Never call a real model."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        tools = Path(temp.name)
        data = tools / 'resources'
        desktop = data / 'desktop'
        ui = tools / 'code/gal_ui'
        ui.mkdir(parents=True)
        for name in ('index.html', 'reading.js', 'reading.css'):
            (ui / name).write_text('sample', encoding='utf-8')
        import gal_setup
        gal_setup.ensure_workspace(tools)
        self.runtime = desktop / 'runtime.json'
        self.service = gs.Workbench(tools)
        self.server = gal_app.make_server(self.service, 0)
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.web = {'X-Gal-Token': self.service.token, 'Origin': self.base}
        self.host = {'X-WB-Control': self.server.control}
        for item in [patch.multiple(gs, TOOLS=tools, DATA=data, DESKTOP=desktop),
                     patch.object(gs, 'Workbench', return_value=self.service),
                     patch.multiple(gal_app, RUNTIME=self.runtime, make_server=lambda *_: self.server),
                     patch.object(gal_runtime, 'TOOLS', tools),
                     patch.dict(os.environ, {'FUUKO_DATA': str(tools / 'uninstalled')})]:
            item.start()
            self.addCleanup(item.stop)
        self.thread = threading.Thread(target=gal_app.serve, args=(0,), daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_test_server)
        deadline = time.monotonic() + 3
        while not self.runtime.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(self.runtime.exists())

    def stop_test_server(self):
        if self.thread.is_alive():
            self.server.shutdown()
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive())

    def call(self, path, headers=None, body=None):
        client = HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        try:
            client.request('GET' if body is None else 'POST', path,
                           None if body is None else json.dumps(body).encode(), headers or {})
            response = client.getresponse()
            raw = response.read()
            self.assertNotIn(self.server.control.encode(), raw)
            value = json.loads(raw) if 'json' in response.getheader('Content-Type') else raw
            return response.status, value, response.getheader('Content-Security-Policy')
        finally:
            client.close()

    def test_service_identity_and_independent_launcher_reuse(self):
        runtime = gs.read_json(self.runtime)
        self.assertEqual(runtime['control'], self.server.control)
        self.assertNotEqual(runtime['control'], self.service.token)
        self.assertEqual(runtime['url'], self.base + '/')
        status, health, _ = self.call('/api/health')
        self.assertEqual(status, 200)
        self.assertEqual((health['pid'], health['app']), (runtime['pid'], runtime['app']))
        self.assertEqual(health['version'], gs.read_json(ROOT / 'workbench.json')['version'])
        self.assertEqual(self.call('/api/state')[0], 200)
        with patch.object(gal_app.subprocess, 'Popen', side_effect=AssertionError('duplicate service')):
            public = gal_app.open_app(no_window=True)
        self.assertNotIn('control', public)
        self.assertEqual(public['url'], runtime['url'])
        self.assertEqual(self.call('/api/shutdown', self.host, {'force': False})[0], 200)
        self.thread.join(3)
        self.assertFalse(self.runtime.exists())

    def test_shutdown_requires_distinct_token_and_absent_origin(self):
        for headers in ({}, self.web, {**self.host, 'Origin': self.base},
                        {**self.host, 'Host': 'example.invalid'},
                        {'X-WB-Control': self.service.token}):
            self.assertEqual(self.call('/api/shutdown', headers, {})[0], 403)
        self.assertEqual(self.call('/api/stop', self.host, {})[0], 403)
        self.assertEqual(self.call('/api/shutdown', self.host, {'force': True})[0], 409)
        self.assertTrue(self.thread.is_alive())

    def test_refuse_both_stop_paths_during_active_work(self):
        for attr, value in [('jobs', [{'status': 'running'}]), ('jobs', [{'status': 'queued'}]),
                            ('reading_active', 1), ('record_connections', {'moon': {'status': 'starting'}}),
                            ('shutting_down', True)]:
            with patch.object(self.service, attr, value):
                status, reply, _ = self.call('/api/shutdown', self.host, {'force': False})
                self.assertEqual(status, 409)
                self.assertFalse(reply['allow_force'])
                self.assertEqual(self.call('/api/stop', self.web, {})[0], 400)
                self.assertTrue(self.thread.is_alive())
        self.assertEqual(self.call('/api/stop', self.web, {})[0], 200)

    def test_verified_parent_and_nested_reader(self):
        self.assertEqual(self.call('/')[2], "frame-ancestors 'none'")
        self.assertEqual(gal_runtime.desktop_frame_ancestor(), self.base)
        origin = 'http://127.0.0.1:17800'
        with patch.object(embed, 'hub_origin', return_value=origin):
            self.assertEqual(self.call('/index.html')[2], 'frame-ancestors ' + origin)
            self.assertEqual(gal_runtime.desktop_frame_ancestor(), self.base + ' ' + origin)
            with patch.object(gal_runtime, 'TOOLS', self.service.tools / 'missing'):
                self.assertEqual(gal_runtime.desktop_frame_ancestor(), "'none'")

    def test_reading_resources_and_same_origin_dispatch(self):
        for path in ('/reading.js', '/reading.css'):
            self.assertEqual(self.call(path)[:2], (200, b'sample'))
        self.assertEqual(self.call('/resources/desktop/runtime.json')[0], 404)
        with patch.object(gs.reading_api, 'dispatch', return_value={'ok': True}) as dispatch:
            body = {'action': 'test'}
            for headers in (self.host, {**self.web, 'Origin': 'http://127.0.0.1:17800'}):
                self.assertEqual(self.call('/api/reading', headers, body)[0], 403)
            dispatch.assert_not_called()
            self.assertEqual(self.call('/api/reading', self.web, body)[:2], (200, {'ok': True}))
            dispatch.assert_called_once_with(self.service, body)
            self.assertEqual(self.service.reading_active, 0)

    def test_shutdown_leaves_replaced_runtime_untouched(self):
        replacement = dict(pid=os.getpid(), control='another-test-service')
        gs.write_json(self.runtime, replacement, backup=False)
        self.assertEqual(self.call('/api/shutdown', self.host, {})[0], 200)
        self.thread.join(3)
        self.assertEqual(gs.read_json(self.runtime), replacement)


if __name__ == '__main__':
    unittest.main()
