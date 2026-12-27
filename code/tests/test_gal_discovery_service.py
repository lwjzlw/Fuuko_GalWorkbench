import copy
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_discovery
import gal_service as gs


class DiscoveryServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'Gal'
        self.tools = self.root / '00_tools'
        self.data = self.tools / 'resources'
        self.data.mkdir(parents=True)
        old_root = Path(self.temp.name) / 'missing-drive' / 'Gal'
        self.library = {
            'version': 1,
            'future_library_metadata': {'keep': ['all', {'nested': True}]},
            'games': {},
        }
        for game_id, path, hidden in (
                ('legacy-visible-id', 'Studio/Known', False),
                ('legacy-hidden-id', 'Studio/Hidden', True)):
            self.file(path + '/game.exe')
            self.library['games'][game_id] = {
                'root': str(old_root), 'path': path, 'title': path.split('/')[-1],
                'display_name': 'Keep display name', 'aliases': ['Keep alias'],
                'launch_exe': path + '/game.exe', 'exe_paths': [path + '/game.exe'],
                'launch_method': 'direct', 'score': 89, 'play_seconds': 3600,
                'play_sessions': [{'session_id': game_id + '-session', 'seconds': 3600}],
                'notes': 'Keep notes', 'deleted': hidden, 'hidden': hidden,
                'save_locations': [{'path': path + '/savedata', 'confirmed': True}],
                'unknown_future_field': {'nested': [1, {'preserve': True}]},
            }
        gs.write_json(self.data / 'game_library.json', self.library)
        gs.write_json(self.data / 'gal_workspace.json', {'app': 'gal-workbench'})
        self.service = gs.Workbench(self.tools)
        self.cache_path = self.service.desktop / 'library_discovery_cache.json'

    def file(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'synthetic executable; never run')
        return path

    def candidate(self, path, executable='game.exe', alternatives=()):
        executables = [path + '/' + name for name in (executable, *alternatives)]
        for relative in executables:
            self.file(relative)
        return {
            'path': path, 'title': path.split('/')[-1], 'company': 'Studio',
            'engine': 'Synthetic engine', 'launch_exe': executables[0],
            'exe_paths': executables,
        }

    def completed_scan(self, candidates):
        self.service.jobs = [{
            'id': 'test-scan', 'kind': 'discovery', 'status': 'completed',
            'result': {'candidates': copy.deepcopy(candidates), 'stats': {}, 'warnings': []},
        }]
        return 'test-scan'

    def import_games(self, selections, scan_id='test-scan'):
        return self.service.import_discovered({'scan_id': scan_id, 'games': selections})

    def wait_job(self, identifier):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            job = next(job for job in self.service.jobs_view() if job['id'] == identifier)
            if job['status'] not in ('queued', 'running'):
                return job
            time.sleep(.01)
        self.fail('discovery job did not finish')

    def assert_existing_library_preserved(self, current):
        for key, value in self.library.items():
            if key != 'games':
                self.assertEqual(current[key], value)
        for game_id, entry in self.library['games'].items():
            self.assertEqual(current['games'][game_id], entry)

    def test_import_respects_explicit_later_launch_selection(self):
        candidate = self.candidate('Studio/Later')
        self.completed_scan([candidate])
        result = self.import_games([{'path': candidate['path'], 'launch_exe': ''}])
        entry = self.service.library()['games'][result['added'][0]]
        self.assertEqual(entry['launch_exe'], '')
        self.assertEqual(entry['exe_paths'], candidate['exe_paths'])

    def test_import_rejects_later_selection_when_all_programs_disappeared(self):
        candidate = self.candidate('Studio/Gone')
        self.completed_scan([candidate])
        (self.root / candidate['launch_exe']).unlink()
        before = self.service.library_path.read_bytes()
        with self.assertRaises(ValueError):
            self.import_games([{'path': candidate['path'], 'launch_exe': ''}])
        self.assertEqual(self.service.library_path.read_bytes(), before)

    def test_import_adds_only_selected_candidate_and_preserves_old_library(self):
        selected = self.candidate('Studio/Selected')
        unselected = self.candidate('Studio/Unselected')
        self.completed_scan([selected, unselected])

        result = self.import_games([{'path': selected['path']}])

        self.assertTrue(result['ok'])
        self.assertEqual(len(result['added']), 1)
        self.assertEqual(result['skipped'], [])
        library = self.service.library()
        self.assertEqual(set(library['games']), set(self.library['games']) | set(result['added']))
        self.assert_existing_library_preserved(library)
        entry = library['games'][result['added'][0]]
        self.assertEqual(entry['path'], selected['path'])
        self.assertEqual(entry['launch_exe'], selected['launch_exe'])
        self.assertEqual(entry['source'], 'desktop_scan')
        self.assertEqual(entry['engine'], selected['engine'])

    def test_import_keeps_explicit_nested_launch_and_all_scanned_executables(self):
        candidate = self.candidate('Studio/Wrapped', 'Start.exe', ('StartData/GameData/Game.exe',))
        nested = candidate['exe_paths'][1]
        self.completed_scan([candidate])

        result = self.import_games([{'path': candidate['path'], 'launch_exe': nested}])

        entry = self.service.get_game(result['added'][0])
        self.assertEqual(entry['path'], candidate['path'])
        self.assertEqual(entry['launch_exe'], nested)
        self.assertEqual(set(entry['exe_paths']), set(candidate['exe_paths']))
        self.assertEqual(self.service.resolve(entry, nested), self.root / nested)

    def test_import_skips_visible_and_hidden_existing_entries_without_overwriting(self):
        known = self.candidate('Studio/Known')
        hidden = self.candidate('Studio/Hidden')
        new = self.candidate('Studio/New')
        self.completed_scan([known, hidden, new])

        result = self.import_games([{'path': item['path']} for item in (known, hidden, new)])

        self.assertEqual(result['skipped'], [known['path'], hidden['path']])
        self.assertEqual(len(result['added']), 1)
        self.assert_existing_library_preserved(self.service.library())
        self.assertEqual(self.service.get_game(result['added'][0])['path'], new['path'])

    def test_import_same_candidate_twice_is_skipped_without_another_write(self):
        candidate = self.candidate('Studio/New')
        self.completed_scan([candidate])
        first = self.import_games([{'path': candidate['path']}])
        before = self.service.library_path.read_bytes()

        with patch.object(gs, 'write_json', wraps=gs.write_json) as write:
            second = self.import_games([{'path': candidate['path']}])

        self.assertEqual(len(first['added']), 1)
        self.assertEqual(second['added'], [])
        self.assertEqual(second['skipped'], [candidate['path']])
        self.assertEqual(self.service.library_path.read_bytes(), before)
        write.assert_not_called()

    def test_import_rejects_unscanned_path_or_launch_atomically(self):
        first = self.candidate('Studio/First')
        second = self.candidate('Studio/Second')
        unscanned = self.candidate('Studio/Unscanned')
        unscanned_exe = self.file(second['path'] + '/not-in-scan.exe').relative_to(self.root).as_posix()
        self.completed_scan([first, second])
        before = self.service.library_path.read_bytes()
        invalid_selections = (
            {'path': unscanned['path']},
            {'path': second['path'], 'launch_exe': unscanned_exe},
            {'path': first['path']},
        )
        for invalid in invalid_selections:
            with self.subTest(invalid=invalid), patch.object(gs, 'write_json', wraps=gs.write_json) as write:
                with self.assertRaises(ValueError):
                    self.import_games([{'path': first['path']}, invalid])
                self.assertEqual(self.service.library_path.read_bytes(), before)
                write.assert_not_called()

    def test_import_rechecks_deleted_launch_and_does_not_partially_save_batch(self):
        first = self.candidate('Studio/Valid')
        stale = self.candidate('Studio/Stale')
        self.completed_scan([first, stale])
        (self.root / stale['launch_exe']).unlink()
        before = self.service.library_path.read_bytes()

        for selection in ({'path': stale['path']},
                          {'path': stale['path'], 'launch_exe': stale['launch_exe']}):
            with self.subTest(selection=selection), patch.object(gs, 'write_json', wraps=gs.write_json) as write:
                with self.assertRaises(ValueError):
                    self.import_games([{'path': first['path']}, selection])
                self.assertEqual(self.service.library_path.read_bytes(), before)
                self.assertEqual(self.service.library(), self.library)
                write.assert_not_called()

    def test_import_requires_the_completed_discovery_job(self):
        candidate = self.candidate('Studio/New')
        before = self.service.library_path.read_bytes()
        for kind, status, scan_id in (
                ('discovery', 'completed', 'missing-scan'),
                ('discovery', 'running', 'test-scan'),
                ('discovery', 'failed', 'test-scan'),
                ('tool', 'completed', 'test-scan')):
            with self.subTest(kind=kind, status=status, scan_id=scan_id):
                self.completed_scan([candidate])
                self.service.jobs[0].update(kind=kind, status=status)
                with self.assertRaises(ValueError):
                    self.import_games([{'path': candidate['path']}], scan_id=scan_id)
                self.assertEqual(self.service.library_path.read_bytes(), before)

    def test_scan_runs_in_background_passes_hidden_paths_and_replaces_cache(self):
        old_cache = {'version': 1, 'directories': {'old': {'sentinel': True}}}
        new_cache = {'version': 1, 'directories': {'new': {'sentinel': True}}}
        gs.write_json(self.cache_path, old_cache, backup=False)
        candidate = self.candidate('Studio/New')
        scanner_result = {
            'candidates': [candidate], 'stats': {'cache_hits': 3},
            'warnings': ['synthetic warning'], 'cache': new_cache,
        }
        entered, release = threading.Event(), threading.Event()
        before = self.service.library_path.read_bytes()

        def scan(root, existing, cache):
            self.assertEqual(root, self.root)
            self.assertEqual(set(existing), {self.root / item['path'] for item in self.library['games'].values()})
            self.assertEqual(cache, old_cache)
            entered.set()
            if not release.wait(3):
                raise RuntimeError('test did not release scanner')
            return copy.deepcopy(scanner_result)

        with patch.object(gal_discovery, 'discover_games', side_effect=scan) as scanner:
            job_id = self.service.scan_library()['job']['id']
            try:
                self.assertTrue(entered.wait(1))
                self.assertIn(self.service.jobs_view()[0]['status'], ('queued', 'running'))
                with self.assertRaises(ValueError):
                    self.service.scan_library()
                self.assertEqual(self.service.library_path.read_bytes(), before)
            finally:
                release.set()
                completed = self.wait_job(job_id)
        scanner.assert_called_once()
        self.assertEqual(completed['status'], 'completed')
        self.assertEqual(completed['result'], {key: value for key, value in scanner_result.items() if key != 'cache'})
        self.assertEqual(gs.read_json(self.cache_path), new_cache)
        self.assertEqual(self.service.library_path.read_bytes(), before)
        saved_job = next(job for job in gs.read_json(self.service.jobs_path) if job['id'] == job_id)
        self.assertEqual(saved_job['status'], 'completed')
        self.assertNotIn('cache', saved_job['result'])

    def test_scan_ignores_corrupt_cache_and_leaves_library_unchanged(self):
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text('{broken json', encoding='utf-8')
        result = {'candidates': [], 'stats': {}, 'warnings': [], 'cache': {'version': 1}}
        before = self.service.library_path.read_bytes()

        with patch.object(gal_discovery, 'discover_games', return_value=copy.deepcopy(result)) as scanner:
            completed = self.wait_job(self.service.scan_library()['job']['id'])

        self.assertEqual(completed['status'], 'completed')
        self.assertEqual(scanner.call_args.args[2], {})
        self.assertEqual(gs.read_json(self.cache_path), result['cache'])
        self.assertEqual(self.service.library_path.read_bytes(), before)

    def test_scan_failure_preserves_existing_cache_and_library(self):
        gs.write_json(self.cache_path, {'version': 1, 'keep': True}, backup=False)
        cache_before = self.cache_path.read_bytes()
        library_before = self.service.library_path.read_bytes()

        with patch.object(gal_discovery, 'discover_games', side_effect=OSError('synthetic scan failure')):
            completed = self.wait_job(self.service.scan_library()['job']['id'])

        self.assertEqual(completed['status'], 'failed')
        self.assertIn('synthetic scan failure', completed['message'])
        self.assertEqual(self.cache_path.read_bytes(), cache_before)
        self.assertEqual(self.service.library_path.read_bytes(), library_before)


if __name__ == '__main__':
    unittest.main()
