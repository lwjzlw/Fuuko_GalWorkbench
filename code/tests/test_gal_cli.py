"""Ephemeral loopback + original lines only, never attach to the desktop service."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import gal_cli as cli
    import reading_api
    import reading_models


class GalCliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.calls = []
        self.secret = "fake-loopback-secret"
        self.job = {"id": "test", "kind": "tool", "status": "queued", "control": "private"}
        self.state = dict(
            token=self.secret, config={"password": "private"},
            stats={"games": 1}, games=[{"id": "rain", "title": "雨の庭", "notes": "private"}],
            tools=[{"id": "g00_decode", "fields": [{"name": "source"}]}, {"id": "g00_view"}])
        self.service = SimpleNamespace(tools=self.root, data=self.root / "data", get_game=lambda game: {})
        case = self

        class Fixture(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, result, code=200):
                raw = json.dumps(result).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                case.calls.append(self.path)
                if self.path == "/api/session":
                    self.reply(dict(token=case.secret, tools=case.state["tools"]))
                elif self.path == "/api/state":
                    self.reply(case.state)
                elif self.path == "/api/jobs":
                    self.reply({"jobs": [case.job, {"kind": "launch", "id": "hidden"}]})
                elif self.path == "/api/games/files?id=rain%2F%26":
                    self.reply({"files": []})
                elif self.path == "/api/health":
                    self.send_response(302)
                    self.send_header("Location", "/redirect-not-allowed")
                    self.end_headers()
                else:
                    self.reply({}, 404)

            def do_POST(self):
                case.calls.append(self.path)
                if self.headers.get("X-Gal-Token") != case.secret:
                    return self.reply({}, 403)
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/tasks":
                    return self.reply({"job": case.job})
                if self.path != "/api/reading":
                    return self.reply({}, 404)
                try:
                    self.reply(reading_api.dispatch(case.service, body))
                except ValueError as exc:
                    self.reply({"error": f"{exc} {case.secret}"}, 400)

        server = HTTPServer(("127.0.0.1", 0), Fixture)
        self.addCleanup(server.server_close)
        t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        t.start()
        self.addCleanup(t.join, 1)
        self.addCleanup(server.shutdown)
        self.runtime = dict(url=f"http://127.0.0.1:{server.server_port}/", pid=1, app="gal-workbench")
        self.app = SimpleNamespace(request_json=Mock(), active_runtime=Mock(return_value=self.runtime),
                                   open_app=Mock(return_value=self.runtime))
        mods = patch.dict(sys.modules, {"gal_app": self.app})
        mods.start()
        self.addCleanup(mods.stop)
        generate = patch.object(reading_models, "generate", side_effect=AssertionError("no real models"))
        self.generate = generate.start()
        self.addCleanup(generate.stop)

    def read(self, action, **payload):
        return cli.execute(dict(op="reading", action=action, game_id="rain", **payload))

    def scene(self):
        text = "【白】「{name}、雨だよ」"
        preview = self.read("preview", text=text)
        return self.read("import", text=text, title="雨", route="共通", stamp=preview["stamp"])["scene"]

    def test_discovery_search_tasks_and_no_state_leaks(self):
        self.app.active_runtime.return_value = None
        self.assertEqual(cli.execute({"op": "status"})["stats"]["games"], 1)
        self.app.open_app.assert_called_once_with(no_window=True)
        self.app.active_runtime.return_value = self.runtime
        games = cli.execute({"op": "search", "query": "庭"})
        self.assertEqual(games["games"][0]["id"], "rain")
        tools = cli.execute({"op": "tools"})
        self.assertFalse(tools["tools"][1]["cli_available"])
        self.assertEqual(cli.execute({"op": "files", "game_id": "rain/&"})["files"], [])
        queued = cli.execute(dict(op="task", action="g00_decode", game_id="rain", source="dot.g00"))
        jobs = cli.execute(dict(op="jobs", id=queued["job"]["id"]))
        self.assertEqual(jobs["jobs"], [queued["job"]])
        output = str([games, tools, queued, jobs])
        self.assertNotIn("private", output)
        self.assertNotIn(self.secret, output)

    def test_block_external_hosts_redirects_and_launch(self):
        for url in ("https://127.0.0.1:81/", "http://127.0.0.1:80@host/", "http://host/",
                    "http://localhost:80/", "http://127.0.0.1:99999/"):
            with self.subTest(url=url), self.assertRaises(cli.ClientError):
                cli._port(url)
        with self.assertRaises(cli.ClientError):
            cli._health(self.runtime["url"] + "api/health")
        self.assertEqual(self.calls, ["/api/health"])
        for request in ({"op": "launch"}, dict(op="task", action="g00_view"),
                        dict(op="task", action="g00_decode", source="../outside.g00"),
                        dict(op="task", action="g00_decode", command="blocked"),
                        dict(op="reading", action="show_export")):
            with self.subTest(request=request), self.assertRaises(cli.ClientError):
                cli.execute(request)
        self.assertNotIn("/api/tasks", self.calls)
        self.assertNotIn("/api/reading", self.calls)

    def test_health_probe_restores_launcher_on_redirect(self):
        original = self.app.request_json
        self.app.active_runtime.side_effect = lambda: self.app.request_json(self.runtime["url"] + "api/health")
        with self.assertRaises(cli.ClientError):
            cli.execute({"op": "status"})
        self.assertIs(self.app.request_json, original)
        self.assertEqual(self.calls, ["/api/health"])
        self.app.open_app.assert_not_called()

    def test_local_model_is_pinned_without_cloud_authorization(self):
        scene = self.scene()
        local = next(m for m in self.read("catalog")["models"] if m["local"])
        stamp = self.read("context", scene=scene, lines=[1], model=local["id"])["stamp"]
        self.generate.side_effect = None
        self.generate.return_value = {"text": json.dumps({"lines": [{"id": 1, "zh": "「⟪1⟫，下雨了」"}]})}
        self.read("translate", scene=scene, lines=[1], stamp=stamp, model=local["id"])
        self.generate.assert_called_once()
        self.assertEqual(self.generate.call_args.args[0], local["id"])

    def test_translation_requires_stamp_model_and_cloud_approval(self):
        scene = self.scene()
        ids = {"scene": scene, "lines": [1]}
        cloud = next(m for m in self.read("catalog")["models"] if not m["local"])
        stamp = self.read("context", model=cloud["id"], **ids)["stamp"]
        for extra in ({"model": cloud["id"]}, {"stamp": stamp},
                      {"stamp": stamp, "model": cloud["id"], "allow_cloud": 1},
                      {"stamp": stamp, "model": "unknown"}):
            with self.subTest(extra=extra), self.assertRaises(cli.ClientError):
                self.read("translate", **ids, **extra)
        self.generate.assert_not_called()
        self.generate.side_effect = None
        self.generate.return_value = {"text": json.dumps({"lines": [{"id": 1, "zh": "「⟪1⟫，下雨了」"}]})}
        self.read("translate", **ids, model=cloud["id"], stamp=stamp, allow_cloud=True)
        self.generate.assert_called_once()
        self.assertEqual(self.read("view", scene=scene)["rows"][0]["zh"], "「{name}，下雨了」")
        with self.assertRaises(cli.ClientError):
            self.read("translate", **ids, model=cloud["id"], stamp=stamp, allow_cloud=True)
        self.generate.assert_called_once()

    def test_revision_history_check_and_export(self):
        scene = self.scene()
        self.assertEqual(len(self.read("check", scene=scene)["issues"]), 1)
        with self.assertRaises(cli.ClientError) as exc:
            self.read("revise", scene=scene, line=1, version=0, zh="雨。")
        self.assertNotIn(self.secret, str(exc.exception))
        self.read("revise", scene=scene, line=1, version=0, zh="「{name}，下雨了」")
        self.assertEqual(self.read("history", scene=scene, line=1)["versions"][0]["version"], 1)
        out = self.read("export", scene=scene, format="tmx")
        self.assertTrue(Path(out["path"]).resolve().is_relative_to(self.root.resolve()))
        self.assertIn("{name}，下雨了", Path(out["path"]).read_text(encoding="utf8"))

    def test_json_stdin_and_bad_input(self):
        for data, code in [(b'{"op":"status"}', 0), (b"{", 1), (b'{"op":"launch"}', 1)]:
            out = io.BytesIO()
            with patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data))), \
                    patch.object(sys, "stdout", SimpleNamespace(buffer=out)):
                self.assertEqual(cli.main(), code)
            self.assertNotIn(self.secret, str(json.loads(out.getvalue())))
