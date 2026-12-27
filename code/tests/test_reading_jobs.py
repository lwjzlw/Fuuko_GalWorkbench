"""Isolated job lifecycle tests, original text and a fake model only."""
import json
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_app
import gal_service as gs
import reading_book as rb


def fake(model, system, user):
    lines = json.loads(user)["lines"]
    answer = {"lines": [{"id": line["id"], "zh": "译句保密"} for line in lines]}
    return dict(text=json.dumps(answer), model=model, seconds=0.3,
                usage={"input_tokens": 25, "output_tokens": 10, "private": "用量保密"})


class TranslationJobs(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tools = Path(temporary.name) / "tools"
        data = self.tools / "resources"
        gs.write_json(data / "game_library.json", {"games": {"fixture": {}}})
        self.service = gs.Workbench(self.tools)
        self.book = rb.Book(data / "reading/books", "fixture")
        self.book.append("共通", "場面保密", [dict(text="テスト保密[p]"), dict(text="雨。")])
        generate = patch.object(rb.models, "generate", side_effect=fake)
        self.generate = generate.start()
        self.addCleanup(generate.stop)
        self.started = threading.Event()
        self.release = threading.Event()
        self.addCleanup(self.finish)

    def finish(self):
        self.release.set()
        for job in self.service.jobs_view():
            self.wait(job["id"])

    def delayed(self, *args):
        self.started.set()
        if not self.release.wait(5):
            raise TimeoutError
        return fake(*args)

    def call(self, action, **params):
        return self.service.reading(dict(action=action, game_id="fixture", **params))

    def request(self, model="offline-light", lines=None):
        p = dict(scene=1, lines=lines or [1], model=model)
        context = self.call("context", **p)
        return dict(**p, stamp=context["stamp"], request_id=context["request_id"])

    def wait(self, jid):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            job = next(j for j in self.service.jobs_view() if j["id"] == jid)
            if job["status"] not in ("queued", "running"):
                return job
            time.sleep(.01)
        self.fail("translation did not finish")

    def test_nonblocking_queue_replay_and_private_receipt(self):
        self.generate.side_effect = self.delayed
        p = self.request()
        submitted = self.call("translate_job", **p, text="客户端保密")
        self.assertFalse(submitted["reused"])
        job = submitted["job"]
        self.assertTrue(self.started.wait(2))
        self.assertEqual((job["kind"], job["scene"], job["lines"]), ("translation", 1, [1]))
        self.assertEqual(self.service.reading_active, 0)
        self.assertEqual(self.call("view", scene=1)["rows"][0]["version"], 0)
        self.assertTrue(gal_app._begin_stop(self.service))
        self.assertFalse(self.service.shutting_down)
        self.assertEqual(self.call("translate_job", **p)["job"]["id"], job["id"])
        for action in ("translate", "translate_job"):
            with self.assertRaises(ValueError):
                self.call(action, **self.request(lines=[2]))
        self.release.set()
        result = self.wait(job["id"])
        self.assertEqual(result["status"], "completed")
        receipt = result["result"]
        self.assertEqual((receipt["scene"], receipt["lines"]), (1, [1]))
        self.assertEqual(receipt["usage"]["input_tokens"], 25)
        self.assertEqual(self.call("view", scene=1)["rows"][0]["zh"], "译句保密[p]")
        self.assertNotIn("保密", self.service.jobs_path.read_text(encoding="utf-8"))
        self.assertNotIn(p["stamp"], str(result))
        self.assertTrue(self.call("translate_job", **p)["reused"])
        self.service = gs.Workbench(self.tools)
        self.assertEqual(self.call("translate_job", **p)["job"]["id"], job["id"])
        self.generate.assert_called_once()

    def test_no_admission_for_wrong_stamp_model_permission_or_scope(self):
        p = self.request("deepseek-flash")
        for changes in ({}, {"allow_cloud": 1}, {"allow_cloud": True, "model": "qwen-flash"},
                        {"stamp": "0"*64}, {"request_id": "x"}, {"lines": [1, 2]}):
            with self.assertRaises(ValueError):
                self.call("translate_job", **{**p, **changes})
        self.call("revise", scene=1, line=1, zh="修订[p]", version=0)
        with self.assertRaises(ValueError):
            self.call("translate_job", **p, allow_cloud=True, replace_reviewed=True)
        p = self.request("deepseek-flash")
        with self.assertRaises(ValueError):
            self.call("translate_job", **p, allow_cloud=True)
        self.assertFalse(self.service.jobs)
        self.generate.assert_not_called()
        reply = self.call("translate_job", **p, allow_cloud=True, replace_reviewed=True)
        self.assertEqual(self.wait(reply["job"]["id"])["status"], "completed")
        self.generate.assert_called_once()

    def test_revision_while_model_running_wins(self):
        self.generate.side_effect = self.delayed
        job = self.call("translate_job", **self.request())["job"]
        self.assertTrue(self.started.wait(2))
        self.call("revise", scene=1, line=1, zh="人工保密[p]", version=0)
        self.release.set()
        self.assertEqual(self.wait(job["id"])["status"], "failed")
        self.assertEqual(self.call("view", scene=1)["rows"][0]["zh"], "人工保密[p]")
        self.assertNotIn("保密", self.service.jobs_path.read_text(encoding="utf-8"))

    def test_worker_rechecks_before_send(self):
        with patch.object(self.service, "queue", return_value={"job": {}}) as queue:
            self.call("translate_job", **self.request())
        self.call("revise", scene=1, line=1, zh="人工保密[p]", version=0)
        with self.assertRaises(ValueError):
            queue.call_args.args[1]({})
        self.generate.assert_not_called()

    def test_failure_redaction_stamp_consumption_and_deliberate_retry(self):
        p = self.request("qwen-flash")
        self.generate.side_effect = RuntimeError("上游保密")
        job = self.call("translate_job", **p, allow_cloud=True)["job"]
        self.assertEqual(self.wait(job["id"])["status"], "failed")
        self.assertNotIn("保密", self.service.jobs_path.read_text(encoding="utf-8"))
        self.assertTrue(self.call("translate_job", **p, allow_cloud=True)["reused"])
        for action in ("translate_job", "translate"):
            with self.assertRaises(ValueError):
                self.call(action, **{**p, "request_id": "b"*32}, allow_cloud=True)
        self.generate.assert_called_once()
        fresh = self.request("qwen-flash")
        self.assertNotEqual(p["stamp"], fresh["stamp"])
        self.generate.side_effect = fake
        fresh.pop("request_id")  # Original synchronous caller
        self.assertIn("run", self.call("translate", **fresh, allow_cloud=True))
        self.assertEqual(self.generate.call_count, 2)

    def test_legacy_sync_rejects_parallel_job_and_recovers(self):
        def attempt_parallel(*args):
            with self.assertRaises(ValueError):
                self.call("translate_job", **self.request(lines=[2]))
            self.assertFalse(self.service.jobs)
            return fake(*args)
        self.generate.side_effect = attempt_parallel
        self.call("translate", **self.request())
        self.generate.side_effect = fake
        job = self.call("translate_job", **self.request(lines=[2]))["job"]
        self.assertEqual(self.wait(job["id"])["status"], "completed")

    def test_invalid_response_no_partial_versions_and_no_raw_logs(self):
        self.generate.side_effect = lambda *_: {"text": "译文保密"}
        job = self.call("translate_job", **self.request(lines=[1, 2]))["job"]
        failed = self.wait(job["id"])
        self.assertEqual(failed["status"], "failed")
        self.assertIn("校验", failed["message"])
        self.assertNotIn("保密", self.service.jobs_path.read_text(encoding="utf-8"))
        self.assertFalse(any(r["version"] for r in self.book.view(1)["rows"]))

    def test_parallel_clicks_share_one_job_and_one_charge(self):
        p = self.request("deepseek-flash")
        self.generate.side_effect = self.delayed
        gate = threading.Barrier(4)
        def submit():
            gate.wait(3)
            return self.call("translate_job", **p, allow_cloud=True)
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = [f.result(timeout=4) for f in [pool.submit(submit) for _ in range(4)]]
        self.assertEqual(sum(not r["reused"] for r in replies), 1)
        self.assertEqual(len({r["job"]["id"] for r in replies}), 1)
        self.release.set()
        self.assertEqual(self.wait(replies[0]["job"]["id"])["status"], "completed")
        self.generate.assert_called_once()

    def test_failed_queue_start_can_be_retried_after_preview(self):
        p = self.request()
        with patch.object(self.service, "persist_jobs", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.call("translate_job", **p)
        self.assertFalse(self.service.jobs)
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("start")):
            with self.assertRaises(RuntimeError):
                self.call("translate_job", **p)
        self.assertEqual(self.service.jobs_view()[0]["status"], "failed")
        self.assertTrue(self.call("translate_job", **p)["reused"])
        self.generate.assert_not_called()
        fresh = self.request()
        self.assertNotEqual(p["request_id"], fresh["request_id"])
        self.assertEqual(p["stamp"], fresh["stamp"])  # No inference attempted
        job = self.call("translate_job", **fresh)["job"]
        self.assertEqual(self.wait(job["id"])["status"], "completed")
        self.generate.assert_called_once()

    def test_sync_cli_failed_attempt_survives_restart_only_fresh_preview_can_retry(self):
        p = self.request("qwen-flash")
        p.pop("request_id")
        self.generate.side_effect = RuntimeError("私密正文")
        with self.assertRaises(ValueError) as rejected:
            self.call("translate", **p, allow_cloud=True)
        self.assertNotIn("私密正文", str(rejected.exception))
        self.service = gs.Workbench(self.tools)
        with self.assertRaisesRegex(ValueError, "重新预览"):
            self.call("translate", **p, allow_cloud=True)
        self.generate.assert_called_once()
        self.generate.side_effect = fake
        fresh = self.request("qwen-flash")
        fresh.pop("request_id")
        self.assertNotEqual(fresh["stamp"], p["stamp"])
        result = self.call("translate", **fresh, allow_cloud=True)
        self.assertEqual(result["usage"]["input_tokens"], 25)
        self.assertEqual(self.generate.call_count, 2)

    def test_http_reconnect_poll_and_busy_stop(self):
        server = gal_app.make_server(self.service, 0)
        thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.generate.side_effect = self.delayed

        def http(path, data=None, headers=None):
            client = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
            try:
                client.request("GET" if data is None else "POST", path,
                               None if data is None else json.dumps(data).encode(),
                               headers or {"X-Gal-Token": self.service.token})
                reply = client.getresponse()
                return reply.status, json.load(reply)
            finally:
                client.close()

        p = {"game_id": "fixture", "scene": 1, "lines": [1], "model": "offline-light"}
        _, context = http("/api/reading", dict(p, action="context"))
        payload = dict(p, action="translate_job", stamp=context["stamp"], request_id=context["request_id"])
        status, task = http("/api/reading", payload)
        self.assertEqual(status, 200)
        self.assertTrue(self.started.wait(2))
        self.assertEqual(http("/api/jobs")[1]["jobs"][0]["status"], "running")
        self.assertEqual(http("/api/reading", payload)[1]["job"]["id"], task["job"]["id"])
        self.assertEqual(http("/api/shutdown", {}, {"X-WB-Control": server.control})[0], 409)
        self.release.set()
        self.wait(task["job"]["id"])
        _, jobs = http("/api/jobs")
        self.assertEqual(jobs["jobs"][0]["status"], "completed")
        self.assertNotIn("保密", str(jobs))
        _, scene = http("/api/reading", {"game_id": "fixture", "action": "view", "scene": 1})
        self.assertEqual(scene["rows"][0]["zh"], "译句保密[p]")
        self.generate.assert_called_once()


if __name__ == "__main__":
    unittest.main()
