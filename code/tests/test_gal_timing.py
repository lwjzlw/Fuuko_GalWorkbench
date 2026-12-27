import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_timing as gt


class Clock:
    def __init__(self):
        self.tick = 0.0
    def time(self):
        return 1_700_000_000 + self.tick
    def monotonic(self):
        return self.tick
    def sleep(self, seconds):
        self.tick += seconds


class Handle:
    def __init__(self, identity, clock, end, code=0, owned=True):
        self.identity, self.clock, self.end, self.code = identity, clock, end, code
        self.owned, self.closed = owned, False
    def state(self):
        running = self.clock.tick < self.end
        return dict(running=running, exit_code=None if running else self.code,
                    ended=None if running else 1_700_000_000 + self.end)
    def close(self):
        if self.owned:
            self.closed = True


class Probe:
    def __init__(self, clock, path):
        self.clock, self.path, self.handles = clock, path, []
        self.launch_handle = None
    def add(self, pid, born, end, parent=0, code=0, path=None, owned=True):
        creation = int((1_700_000_000 + born) * 10_000_000) + gt.FILETIME_UNIX
        handle = Handle(gt.ProcessIdentity(pid, parent, creation, path or self.path), self.clock, end, code, owned)
        self.handles.append((born, handle))
        return handle
    def snapshot(self, target):
        return [h.identity for born, h in self.handles if born <= self.clock.tick < h.end
                and gt.path_key(h.identity.path) == gt.path_key(target)]
    def open(self, identity):
        return next(h for _, h in self.handles if h.identity.key == identity.key)
    def launched(self, process):
        return self.launch_handle


class TimingTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.path = str(Path('synthetic-game.exe').resolve())
        self.probe = Probe(self.clock, self.path)
        self.saved = []
    def run_monitor(self, launch, **kwargs):
        return gt.monitor(['synthetic-only'], self.path, launch, self.saved.append,
                          _probe=self.probe, _clock=self.clock, session_id='stable-session',
                          startup_timeout=3, handoff_grace=.5, **kwargs)
    def direct(self, end=12, code=0):
        handle = self.probe.add(10, self.clock.tick, end, code=code, owned=False)
        self.probe.launch_handle = handle
        return object()

    def test_direct_checkpoints_absolute_elapsed_and_preserves_launch_handle(self):
        result = self.run_monitor(self.direct)
        self.assertEqual(result['seconds'], 12)
        self.assertEqual([x['seconds'] for x in self.saved], [0, 5, 10, 12])
        self.assertEqual({x['session_id'] for x in self.saved}, {'stable-session'})
        self.assertTrue(self.saved[-1]['final'])
        self.assertFalse(self.probe.launch_handle.closed)
        self.assertEqual(result['pid'], 10)

    def test_uac_wait_is_not_counted(self):
        def launch():
            self.clock.sleep(40)
            return self.direct(end=45)
        result = self.run_monitor(launch)
        self.assertEqual(result['seconds'], 5)
        self.assertEqual(result['start'], gt._iso(1_700_000_040))

    def test_preexisting_exact_game_does_not_count_for_launcher_success(self):
        self.probe.add(8, -20, 100)
        def launch():
            self.probe.launch_handle = self.probe.add(10, 0, .1, path=self.path + '.launcher', owned=False)
            return object()
        with self.assertRaises(gt.TargetNotObserved):
            self.run_monitor(launch)
        self.assertEqual(self.saved, [])
        self.assertLess(self.clock.tick, 4)

    def test_same_basename_other_folder_cannot_be_adopted(self):
        def launch():
            self.probe.add(12, .25, 20, path=str(Path('another') / Path(self.path).name))
            return object()
        with self.assertRaises(gt.TargetNotObserved):
            self.run_monitor(launch)
        self.assertEqual(self.saved, [])

    def test_le_launcher_handoff_counts_only_observed_game(self):
        def launch():
            self.probe.launch_handle = self.probe.add(10, 0, .1, path=self.path + '.launcher', owned=False)
            self.probe.add(11, 1, 8, parent=10)
            return object()
        result = self.run_monitor(launch)
        self.assertEqual(result['seconds'], 7)
        self.assertEqual(result['pid'], 11)
        self.assertTrue(self.probe.handles[-1][1].closed)

    def test_direct_parent_child_handoff_keeps_whole_session(self):
        def launch():
            self.direct(end=1)
            self.probe.add(11, .5, 8, parent=10)
            return object()
        result = self.run_monitor(launch)
        self.assertEqual(result['seconds'], 8)
        self.assertEqual(len(result['processes']), 2)

    def test_late_discovery_uses_real_child_creation_time(self):
        def launch():
            self.direct(end=1)
            self.probe.add(11, .9, 8.25, parent=10)
            return object()
        result = self.run_monitor(launch)
        self.assertEqual(result['seconds'], 8)

    def test_reused_parent_pid_does_not_establish_descendance(self):
        def launch():
            self.direct(end=1)
            self.probe.add(11, 1.25, 80, parent=10)
            return object()
        result = self.run_monitor(launch)
        self.assertEqual(result['seconds'], 1)
        self.assertEqual(len(result['processes']), 1)

    def test_unrelated_new_same_path_after_exit_is_not_followed(self):
        def launch():
            self.direct(end=1)
            self.probe.add(12, 1.25, 100, parent=999)
            return object()
        result = self.run_monitor(launch)
        self.assertEqual(result['seconds'], 1)
        self.assertEqual(len(result['processes']), 1)

    def test_pid_reuse_is_new_identity_and_old_existing_pid_is_excluded(self):
        old = self.probe.add(12, -20, .5)
        def launch():
            self.probe.add(12, 1, 7)
            return object()
        result = self.run_monitor(launch)
        self.assertEqual(result['seconds'], 6)
        self.assertNotEqual(result['creation'], str(old.identity.creation))

    def test_no_target_emits_no_checkpoint_even_when_launcher_exit_zero(self):
        def launch():
            self.probe.launch_handle = self.probe.add(10, 0, 0, path=self.path + '.launcher', owned=False)
            return object()
        with self.assertRaisesRegex(gt.TargetNotObserved, '0'):
            self.run_monitor(launch)
        self.assertEqual(self.saved, [])

    def test_ambiguous_new_targets_are_not_guessed(self):
        def launch():
            self.probe.add(11, .25, 20)
            self.probe.add(12, .25, 20)
            return object()
        with self.assertRaises(gt.TargetNotObserved):
            self.run_monitor(launch)
        self.assertEqual(self.saved, [])

    def test_launch_cancellation_has_no_records(self):
        def launch():
            raise OSError('UAC cancelled')
        with self.assertRaises(OSError):
            self.run_monitor(launch)
        self.assertEqual(self.saved, [])

    def test_process_exit_code_preserved(self):
        result = self.run_monitor(lambda: self.direct(end=2, code=5))
        self.assertEqual(result['seconds'], 2)
        self.assertEqual(result['exit_code'], 5)

    def test_checkpoint_failure_never_terminates_game_and_closes_owned_queries(self):
        def launch():
            self.probe.add(11, .25, 20)
            return object()
        def fail(value):
            raise OSError('disk unavailable')
        with self.assertRaisesRegex(OSError, 'disk'):
            gt.monitor(['fake'], self.path, launch, fail, _probe=self.probe, _clock=self.clock)
        self.assertTrue(self.probe.handles[0][1].closed)
        self.assertTrue(self.probe.handles[0][1].state()['running'])


if __name__ == '__main__':
    unittest.main()
