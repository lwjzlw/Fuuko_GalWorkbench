import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_service as gs
import gal_app
import gal_runtime
import io


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'Gal'
        self.tools = self.root / '00_tools'
        self.data = self.tools / 'resources'
        self.data.mkdir(parents=True)
        self.folder = self.root / 'Studio' / 'Game'
        self.folder.mkdir(parents=True)
        (self.folder / 'game.exe').write_bytes(b'not executable; never launched')
        old = Path(self.temp.name) / 'missing' / 'Gal'
        self.gid = 'original-drive::Studio/Game'
        self.library = {'version': 1, 'extra': {'preserve': True}, 'games': {self.gid: {
            'root': str(old), 'path': 'Studio/Game', 'title': '原名', 'display_name': '原名',
            'company': 'Studio', 'aliases': [], 'launch_exe': 'Studio/Game/game.exe', 'exe_paths': [],
            'launch_method': 'direct', 'score': 88, 'play_seconds': 30, 'play_sessions': [],
            'unknown_future_field': {'kept': 1}, 'save_locations': [], 'deleted': False}}}
        gs.write_json(self.data / 'game_library.json', self.library)
        gs.write_json(self.data / 'gal_workspace.json', {'app': 'gal-workbench', 'workspace_id': 'test-id'})
        self.service = gs.Workbench(self.tools)

    def tearDown(self):
        self.temp.cleanup()

    def wait_job(self, identifier):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            job = next(j for j in self.service.jobs_view() if j['id'] == identifier)
            if job['status'] not in ('queued', 'running'):
                return job
            time.sleep(.01)
        self.fail('job did not finish')

    def checkpoint(self, seconds=3, **extra):
        return dict(session_id='test-session', start='2026-01-01T00:00:00+08:00',
                    last_seen='2026-01-01T00:00:03+08:00', seconds=seconds, pid=12345,
                    creation='123', processes=[], target_observed=True, final=True,
                    **extra)

    def test_state_relocates_missing_whole_root_without_writing_library(self):
        self.library['games'][self.gid]['save_locations'] = [{'path': str(Path(self.library['games'][self.gid]['root']) / 'Studio/Game/sav'), 'confirmed': True}]
        gs.write_json(self.data / 'game_library.json', self.library, backup=False)
        before = (self.data / 'game_library.json').read_bytes()
        state = self.service.state()
        game = state['games'][0]
        self.assertEqual(game['id'], self.gid)
        self.assertEqual(Path(game['launch_path']), self.folder / 'game.exe')
        self.assertTrue(game['launch_available'])
        self.assertEqual(Path(game['save_paths'][0]), self.folder / 'sav')
        self.assertEqual(game['save_locations'], self.library['games'][self.gid]['save_locations'])
        self.assertEqual((self.data / 'game_library.json').read_bytes(), before)

    def test_existing_other_root_is_never_rebased(self):
        old = Path(self.library['games'][self.gid]['root'])
        old.mkdir(parents=True)
        self.assertEqual(self.service.game_root(self.library['games'][self.gid]), old)

    def test_display_name_is_independent_and_empty_tracks_original_title(self):
        self.service.update_game(self.gid, {'aliases': ['搜索别名'], 'display_name': '  自定义名称  '})
        game = self.service.state()['games'][0]
        self.assertEqual(game['display_name'], '自定义名称')
        self.assertEqual(game['title'], '原名')
        self.assertEqual(game['aliases'], ['搜索别名'])
        self.service.update_game(self.gid, {'display_name': '  '})
        self.service.update_game(self.gid, {'title': '修正后的原名'})
        game = self.service.state()['games'][0]
        self.assertEqual(game['display_name'], '')
        self.assertEqual(game['title'], '修正后的原名')
        self.assertEqual(game['aliases'], ['搜索别名'])
        self.assertEqual(self.service.library()['games'][self.gid]['display_name'], '')

    def test_display_name_rejects_invalid_input_without_replacing_library(self):
        before = self.service.library_path.read_bytes()
        for value in (None, 123, 'x' * 501):
            with self.assertRaises(ValueError):
                self.service.update_game(self.gid, {'display_name': value})
        self.assertEqual(self.service.library_path.read_bytes(), before)

    def test_edit_preserves_ids_unknown_fields_and_backup(self):
        self.service.update_game(self.gid, {'score': 92, 'notes': 'new'})
        value = self.service.library()
        self.assertEqual(set(value['games']), {self.gid})
        self.assertEqual(value['extra'], {'preserve': True})
        self.assertEqual(value['games'][self.gid]['unknown_future_field'], {'kept': 1})
        backup = list((self.data / 'backups').glob('game_library_*.json'))
        self.assertEqual(len(backup), 1)
        self.assertEqual(gs.read_json(backup[0]), self.library)

    def test_invalid_edit_does_not_write(self):
        before = (self.data / 'game_library.json').read_bytes()
        for patch_value in ({'score': 101}, {'score': float('nan')}, {'root': 'elsewhere'}, {'play_seconds': -1}, {'aliases': 'wrong'}):
            with self.assertRaises(ValueError):
                self.service.update_game(self.gid, patch_value)
        self.assertEqual((self.data / 'game_library.json').read_bytes(), before)

    def test_quick_failed_game_launch_does_not_count_time(self):
        with patch.object(gs.gal_timing, 'monitor', return_value=self.checkpoint(exit_code=5)):
            job = self.service.launch(self.gid)['job']
            result = self.wait_job(job['id'])
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(self.service.library()['games'][self.gid]['play_seconds'], 30)
        self.assertEqual(self.service.library()['games'][self.gid]['play_sessions'], [])

    def test_launch_failure_does_not_count_time(self):
        with patch.object(gs.gal_timing, 'monitor', side_effect=OSError('cancelled')):
            job = self.service.launch(self.gid)['job']
            self.assertEqual(self.wait_job(job['id'])['status'], 'failed')
        self.assertEqual(self.service.library(), self.library)

    def test_metadata_edit_during_play_is_preserved_and_duplicate_launch_rejected(self):
        finished = threading.Event()
        def monitor(*args, **kwargs):
            finished.wait(3)
            result = self.checkpoint(exit_code=0)
            args[3](result)
            return result
        with patch.object(gs.gal_timing, 'monitor', side_effect=monitor):
            job = self.service.launch(self.gid)['job']
            with self.assertRaises(ValueError):
                self.service.launch(self.gid)
            self.service.update_game(self.gid, {'notes': 'changed while playing'})
            finished.set()
            self.assertEqual(self.wait_job(job['id'])['status'], 'completed')
        entry = self.service.library()['games'][self.gid]
        self.assertEqual(entry['notes'], 'changed while playing')
        self.assertEqual(len(entry['play_sessions']), 1)

    def test_restart_settles_only_last_confirmed_time_and_is_idempotent(self):
        checkpoint = self.checkpoint(seconds=13)
        checkpoint['final'] = False
        jobs = [{'id': 'job', 'kind': 'launch', 'game_id': self.gid, 'status': 'running',
                 'checkpoint': checkpoint, 'settlement_due': True}]
        gs.write_json(self.service.jobs_path, jobs)
        restored = gs.Workbench(self.tools)
        entry = restored.get_game(self.gid)
        self.assertEqual(entry['play_seconds'], 43)
        self.assertTrue(entry['play_sessions'][0]['interrupted'])
        self.assertEqual(entry['play_sessions'][0]['end'], checkpoint['last_seen'])
        # Simulate interruption after library write but before clearing the job.
        gs.write_json(self.service.jobs_path, jobs)
        again = gs.Workbench(self.tools).get_game(self.gid)
        self.assertEqual(again['play_seconds'], 43)
        self.assertEqual(len(again['play_sessions']), 1)

    def test_bare_executable_name_uses_game_folder(self):
        self.service.update_game(self.gid, {'launch_exe': 'game.exe'})
        item = self.service.get_game(self.gid)
        self.assertEqual(self.service.resolve(item, item['launch_exe']), self.folder / 'game.exe')

    def test_register_game_normalizes_copied_paths_relative_to_workspace(self):
        previous_cwd = Path.cwd()
        try:
            os.chdir(self.temp.name)
            for index, quote in enumerate(('"', "'", '')):
                with self.subTest(quote=quote):
                    folder = self.root / 'Studio' / f'New Game {index}'
                    folder.mkdir()
                    relative = folder.relative_to(self.root).as_posix()
                    # A matching path in cwd must never win over the workspace.
                    decoy = Path(self.temp.name) / relative
                    decoy.mkdir(parents=True)
                    path = str(folder) if index == 0 else relative
                    result = self.service.register_game({
                        'path': f' \t{quote}{path}{quote} \t', 'title': ' \t ',
                    })
                    entry = self.service.get_game(result['id'])
                    self.assertEqual(entry['path'], relative)
                    self.assertEqual(self.service.resolve(entry, entry['path']), folder)
                    self.assertEqual(entry['title'], folder.name)
                    self.assertEqual(entry['display_name'], '')
            self.assertEqual(self.service.get_game(self.gid), self.library['games'][self.gid])
        finally:
            os.chdir(previous_cwd)

    def test_register_game_rejects_invalid_folders_without_writing(self):
        outside = Path(self.temp.name) / 'Outside'
        outside.mkdir()
        not_exe = self.root / 'notes.txt'
        not_exe.write_text('not a game', encoding='utf-8')
        invalid = ('', ' \t ', '""', "''", '.', str(self.root), str(self.tools),
                   str(self.data), str(outside), '../Outside', 'missing', str(not_exe))
        before = self.service.library_path.read_bytes()
        for path in invalid:
            with self.subTest(path=path):
                self.service.library_path.write_bytes(before)
                with self.assertRaises(ValueError):
                    self.service.register_game({'path': path, 'title': 'invalid'})
                self.assertEqual(self.service.library_path.read_bytes(), before)

    def test_register_game_accepts_executable_path_and_uses_it_as_launch(self):
        folder = self.root / 'Studio' / 'Executable Input'
        folder.mkdir()
        preferred = folder / 'chosen.EXE'
        preferred.write_bytes(b'not executable; never launched')
        (folder / 'another.exe').write_bytes(b'not executable; never launched')
        result = self.service.register_game({'path': f'  "{preferred}"  ', 'title': ''})
        entry = self.service.get_game(result['id'])
        self.assertEqual(entry['path'], folder.relative_to(self.root).as_posix())
        self.assertEqual(entry['title'], folder.name)
        self.assertEqual(entry['launch_exe'], preferred.relative_to(self.root).as_posix())
        self.assertIn(entry['launch_exe'], entry['exe_paths'])

    def test_register_game_normalizes_explicit_nested_launch_and_lists_it(self):
        for index, quote in enumerate(('"', "'")):
            with self.subTest(quote=quote):
                folder = self.root / 'Studio' / f'Nested Launch {index}'
                nested = folder / 'bin' / 'start.exe'
                nested.parent.mkdir(parents=True)
                nested.write_bytes(b'not executable; never launched')
                (folder / 'other.exe').write_bytes(b'not executable; never launched')
                launch = 'bin/start.exe' if index == 0 else str(nested)
                result = self.service.register_game({
                    'path': str(folder), 'launch_exe': f' \t{quote}{launch}{quote} \t',
                })
                entry = self.service.get_game(result['id'])
                expected = nested.relative_to(self.root).as_posix()
                self.assertEqual(entry['launch_exe'], expected)
                self.assertIn(expected, entry['exe_paths'])
                self.assertEqual(entry['exe_paths'].count(expected), 1)

    def test_register_game_rejects_invalid_launch_without_writing(self):
        folder = self.root / 'Studio' / 'Invalid Launch'
        folder.mkdir()
        (folder / 'notes.txt').write_text('not executable', encoding='utf-8')
        (folder / 'directory.exe').mkdir()
        sibling_exe = self.root / 'Studio' / 'outside.exe'
        sibling_exe.write_bytes(b'not executable; never launched')
        external_exe = Path(self.temp.name) / 'external.exe'
        external_exe.write_bytes(b'not executable; never launched')
        before = self.service.library_path.read_bytes()
        for launch in ('missing.exe', 'notes.txt', 'directory.exe', '../outside.exe',
                       str(sibling_exe), f' "{external_exe}" '):
            with self.subTest(launch=launch):
                with self.assertRaises(ValueError):
                    self.service.register_game({'path': str(folder), 'launch_exe': launch})
                self.assertEqual(self.service.library_path.read_bytes(), before)

    def test_register_game_auto_selects_only_playable_local_executable(self):
        folder = self.root / 'Studio' / 'Single Candidate'
        folder.mkdir()
        for name in ('game.EXE', 'setup.exe', 'unins000.exe', 'config.exe'):
            (folder / name).write_bytes(b'not executable; never launched')
        nested = folder / 'bin' / 'another.exe'
        nested.parent.mkdir()
        nested.write_bytes(b'not executable; never launched')
        result = self.service.register_game({'path': str(folder), 'launch_exe': ' \t '})
        entry = self.service.get_game(result['id'])
        self.assertEqual(entry['launch_exe'], (folder / 'game.EXE').relative_to(self.root).as_posix())
        self.assertIn(entry['launch_exe'], entry['exe_paths'])

    def test_register_game_leaves_launch_unset_without_unique_local_candidate(self):
        for name, executables in (('No Candidate', ('setup.exe',)),
                                  ('Multiple Candidates', ('first.exe', 'second.exe'))):
            with self.subTest(name=name):
                folder = self.root / 'Studio' / name
                folder.mkdir()
                for executable in executables:
                    (folder / executable).write_bytes(b'not executable; never launched')
                nested = folder / 'bin' / 'game.exe'
                nested.parent.mkdir()
                nested.write_bytes(b'not executable; never launched')
                result = self.service.register_game({'path': str(folder)})
                entry = self.service.get_game(result['id'])
                self.assertEqual(entry['launch_exe'], '')

    def test_register_game_rejects_existing_and_hidden_entries_preserving_history(self):
        for flags in ({}, {'deleted': True}, {'hidden': True}):
            with self.subTest(flags=flags):
                library = copy.deepcopy(self.library)
                original = library['games'][self.gid]
                original.update(flags)
                original['play_sessions'] = [{'session_id': 'existing', 'seconds': 30}]
                original['notes'] = 'keep previous notes'
                gs.write_json(self.service.library_path, library, backup=False)
                before = self.service.library_path.read_bytes()
                for path in (str(self.folder), f' "{self.folder / "game.exe"}" '):
                    with self.subTest(path=path):
                        with self.assertRaises(ValueError):
                            self.service.register_game({'path': path, 'title': 'replacement'})
                        self.assertEqual(self.service.library_path.read_bytes(), before)
                        self.assertEqual(self.service.library(), library)

    def test_record_registration_rejects_remote_and_script_urls(self):
        for url in ('javascript:alert(1)', 'https://example.com/', 'http://127.0.0.1/', 'http://user@localhost:8000/'):
            with self.assertRaises(ValueError):
                self.service.register_record({'game_id': self.gid, 'title': 'x', 'url': url})
        result = self.service.register_record({'game_id': self.gid, 'title': '本机记录', 'url': 'http://127.0.0.1:8000/#history'})
        self.assertEqual(self.service.open_record(result['record']['id'])['url'], 'http://127.0.0.1:8000/#history')

    def test_resource_path_escape_rejected_before_job(self):
        with self.assertRaises(ValueError):
            self.service.task({'action': 'g00_decode', 'game_id': self.gid, 'source': '../../00_tools/resources/game_library.json'})
        self.assertEqual(self.service.jobs, [])

    def test_http_requires_token_and_same_origin(self):
        server = gal_app.make_server(self.service, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            with urllib.request.urlopen(base + '/api/state') as response:
                state = json.load(response)
            body = json.dumps({'id': self.gid, 'patch': {'notes': 'from UI'}}).encode()
            for headers in ({}, {'X-Gal-Token': state['token'], 'Origin': 'https://foreign.invalid'}):
                request = urllib.request.Request(base + '/api/games/update', data=body, headers=headers)
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(request)
                self.assertEqual(error.exception.code, 403)
            request = urllib.request.Request(base + '/api/games/update', data=body,
                                            headers={'X-Gal-Token': state['token'], 'Origin': base})
            with urllib.request.urlopen(request) as response:
                self.assertTrue(json.load(response)['ok'])
            self.assertEqual(self.service.get_game(self.gid)['notes'], 'from UI')
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_reader_embeds_only_verified_desktop_origin(self):
        runtime = dict(url='http://127.0.0.1:12345/', app='gal-workbench', tools=str(self.tools),
                       pid=123, workspace_id='test-id')
        gs.write_json(self.service.desktop / 'runtime.json', runtime)
        health = dict(app='gal-workbench', tools=str(self.tools), pid=123, workspace_id='test-id')
        with patch.object(gal_runtime, 'TOOLS', self.tools):
            with patch.object(gal_runtime.urllib.request, 'urlopen', return_value=io.BytesIO(json.dumps(health).encode())):
                self.assertEqual(gal_runtime.desktop_frame_ancestor(), 'http://127.0.0.1:12345')
            health['pid'] = 999
            with patch.object(gal_runtime.urllib.request, 'urlopen', return_value=io.BytesIO(json.dumps(health).encode())):
                self.assertEqual(gal_runtime.desktop_frame_ancestor(), "'none'")
            runtime['url'] = 'https://example.com:12345/'
            gs.write_json(self.service.desktop / 'runtime.json', runtime)
            with patch.object(gal_runtime.urllib.request, 'urlopen') as request:
                self.assertEqual(gal_runtime.desktop_frame_ancestor(), "'none'")
                request.assert_not_called()


if __name__ == '__main__':
    unittest.main()
