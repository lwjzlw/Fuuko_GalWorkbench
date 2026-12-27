"""Synthetic reader, mock HTTP only. No Tk interpreter, sockets or clipboard."""
from io import BytesIO
import json
from pathlib import Path
from queue import Queue
import sys
from threading import Thread
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import ProxyHandler

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_live_float as panel


def status(*ids, session="a"):
    rows = [dict(scene=9, line=i, text=f"小雨だ。{i}", speaker="千波", zh="下着小雨。", note="小雨", pun=None)
            for i in ids]
    return dict(rows=rows, session_id=session, running=True, paused=False, message="")


class FloatTests(unittest.TestCase):
    def setUp(self):
        self.api = panel.Client(23456, "test")
        self.reply = []
        self.requests = []

        def fake(req, timeout):
            self.requests.append(req)
            data = self.reply.pop(0)
            if isinstance(data, Exception):
                raise data
            return BytesIO(json.dumps(data).encode("utf-8"))

        self.api.opener.open = fake
        self.target = ("a", 9, 3, "小雨だ。3")

    def test_network_whitelist_and_session(self):
        for port in (False, -1, 0, 65536, "1/../example"):
            with self.assertRaises(ValueError):
                panel.Client(port, "test")
        for path, args in (("https://example.invalid", None), ("/api/live", None),
                           ("/api/session", {}), ("/api/stop", {}), ("/api/jobs?compact=0", None)):
            with self.assertRaises(ValueError):
                self.api.request(path, args)
        self.assertFalse(self.requests)
        for handler in self.api.opener.handlers:
            if isinstance(handler, ProxyHandler):
                self.assertEqual(handler.proxies, {})
        block = next(h for h in self.api.opener.handlers if isinstance(h, panel.NoRedirect))
        self.assertIsNone(block.redirect_request())
        self.reply.extend([{"token": "test-secret"}, status(1, 2, 3), {"job": {"id": "word"}}])
        self.api.status()
        self.api.ask("lookup", self.target, "小雨")
        self.assertEqual([r.full_url for r in self.requests], [
            f"http://127.0.0.1:23456/api/{path}" for path in ("session", "live", "live")])
        bootstrap, state, ask = self.requests
        self.assertEqual(bootstrap.get_method(), "GET")
        for req in (state, ask):
            self.assertEqual(req.get_method(), "POST")
            self.assertEqual(req.get_header("X-gal-token"), "test-secret")
            self.assertNotIn(b"test-secret", req.data)
        self.assertEqual(json.loads(ask.data), dict(action="lookup", game_id="test", session_id="a",
                                                   scene=9, line=3, word="小雨"))

    def test_lost_authorization_does_not_replay_assist(self):
        self.reply.extend([{"token": "old"}, HTTPError("", 403, "", {}, BytesIO()),
                           {"token": "new"}, status(3)])
        with self.assertRaises(panel.Notice):
            self.api.ask("translation", self.target)
        self.api.status()
        self.assertEqual(len([r for r in self.requests if r.full_url.endswith("/assist")]), 1)
        self.assertEqual(self.requests[-1].get_header("X-gal-token"), "new")

    def test_jobs_fetch_only_requested_result(self):
        self.reply.extend([{"token": "fake"}, {"job": {"id": "x"}},
                           {"jobs": [{"id": "x", "status": "running"}]},
                           {"jobs": [{"id": "x", "status": "completed", "result": {"run": "id"}}]},
                           status(1, 2, 3, 4)])
        self.api.ask("translation", self.target)
        self.assertEqual(json.loads(self.requests[-1].data), dict(goal="translation", game_id="test", scene=9, line=3))
        self.assertIsNone(self.api.progress("x", "translation", self.target))
        result = self.api.progress("x", "translation", self.target)
        self.assertEqual(panel.answer("translation", result), "下着小雨。")
        self.assertEqual(panel.answer("notes", result), "小雨")
        self.assertEqual(sum(r.full_url.endswith("/assist") for r in self.requests), 1)
        self.assertEqual(sum(r.full_url.endswith("/jobs?compact=1") for r in self.requests), 2)

    def test_moved_session_and_errors(self):
        self.reply.extend([{"jobs": [{"id": "a", "status": "completed"}]},
                           {"token": "fake"}, status(3, session="b"),
                           {"jobs": [{"id": "x", "status": "failed", "message": "测试失败"}]}])
        with self.assertRaisesRegex(panel.Notice, "精读页"):
            self.api.progress("a", "translation", self.target)
        with self.assertRaisesRegex(panel.Notice, "测试失败"):
            self.api.progress("x", "notes", self.target)

    def test_lookup_result_and_invalid_selection(self):
        for word in ("", "雨天"):
            with self.assertRaises(panel.Notice):
                self.api.ask("lookup", self.target, word)
        self.assertFalse(self.requests)
        result = dict(word="小雨", reading="こさめ", meaning="细雨")
        self.reply.append({"jobs": [{"id": "a", "status": "completed", "result": result}]})
        self.assertEqual(panel.answer("lookup", self.api.progress("a", "lookup", self.target)), "小雨（こさめ）   细雨")

    def test_selection_holds_and_follow_resumes(self):
        c = panel.Cursor()
        c.update(status(1, 2, 3))
        c.move(0)
        c.update(status(2, 3, 4))
        self.assertEqual(c.target, self.target)
        c.move(-1)
        self.assertEqual(c.target[2], 2)
        c.move(1)
        self.assertEqual(c.target, self.target)
        c.move(None)
        self.assertTrue(c.follow)
        self.assertEqual(c.target[2], 4)
        c.move(-1)
        c.update(status(3, 4, 5, session="b"))
        self.assertTrue(c.follow)
        self.assertEqual(c.target[2], 5)
        c.update(status())
        self.assertIsNone(c.target)

    def test_worker_offloads_requests_and_closes_cleanly(self):
        commands, results = Queue(), Queue()
        self.reply.extend([dict(token="fake"), dict(note="小雨")])
        commands.put(("ask", 3, ("notes", self.target, "")))
        commands.put(None)
        thread = Thread(target=panel.worker, args=(self.api, commands, results), daemon=True)
        thread.start()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results.get_nowait(), ("ask", 3, {"note": "小雨"}, ""))

    def test_details_hidden_until_requested_and_stale_reply_discarded(self):
        win = panel.Window.__new__(panel.Window)
        win.root, win.ja, win.detail, win.info = Mock(), Mock(), Mock(), Mock()
        win.cursor, win.results, win.actions = panel.Cursor(), Queue(), []
        win.displayed = win.pending = None
        win.prev, win.next, win.follow = Mock(), Mock(), Mock()
        win.results.put(("status", None, status(1, 2), ""))
        win.tick()
        self.assertNotIn("下着小雨", str(win.detail.insert.call_args_list))
        key = win.pending = object()
        win.move(-1)
        win.results.put(("ask", key, {"zh": "下着小雨。"}, ""))
        win.tick()
        self.assertNotIn("下着小雨", str(win.detail.insert.call_args_list))


if __name__ == "__main__":
    unittest.main()
