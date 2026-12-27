"""Synthetic menu, local adapter and in-memory journal. No UI, game or model."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_auto_routes as auto
import gal_live as live
import gal_live_feed as feed
import gal_route_help as helper
import gal_routes


OPTIONS = ["灯りを探す", "朝まで待つ"]


def menu(index=None):
    return [dict(text=t, selected=i == index) for i, t in enumerate(OPTIONS)]


class AutomaticRoutes(unittest.TestCase):
    def setUp(self):
        tools = Path(self.enterContext(tempfile.TemporaryDirectory()))
        def validate(game):
            if game not in ("a", "b"):
                raise ValueError
            return {}

        def write_json(path, value, backup=False):
            self.assertTrue(path.is_relative_to(tools))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value), encoding="utf-8")

        self.enterContext(patch.dict(sys.modules, {"gal_service": SimpleNamespace(write_json=write_json)}))
        self.service = SimpleNamespace(get_game=validate, tools=tools, data=tools / "resources")
        self.manager = self.service.live = live.Manager(self.service)
        self.f = live.Follow(self.manager, "a", "session-one", live.DEFAULT, True)
        self.manager.active["a"] = self.f
        self.enterContext(patch.object(live.Follow, "start"))

    def route(self, action="map", **kwargs):
        return helper.dispatch(self.service, dict(action=action, game_id="a", **kwargs))

    def call(self, action, **kwargs):
        return self.manager.dispatch(dict(action=action, game_id="a", **kwargs))

    def send(self, event_id="e1", index=0, **kwargs):
        data = dict(event_id=event_id, active_id=self.f.id, source="engine-a",
                    event="choice_selected", choices=menu(index))
        return self.call("route_event", **dict(data, **kwargs))

    def trust(self):
        self.call("route_source", source="engine-a")

    def test_ocr_candidate_is_not_an_answer_even_when_text_echoes_it(self):
        self.f.commit(("", "どちらにする？"))
        key = self.f.propose(OPTIONS, 1, "ocr")
        self.assertEqual(self.f.propose(OPTIONS, None, "ocr"), key)
        self.f.commit(("", OPTIONS[1]))
        view = self.route()
        self.assertEqual(view["nodes"], [])
        self.assertIsNone(view["pending"][0]["index"])
        self.assertEqual(self.call("status")["pending_key"], key)
        result = self.route("add", title="手记", options=OPTIONS, source_key=key, version=0, index=0)
        self.assertEqual(result["nodes"][0]["visited"], [0])
        self.assertFalse(result["pending"])
        self.assertEqual(self.route("locate", id=1)["pos"], 0)
        self.assertEqual(self.route("correct_choice", version=1, id=1, index=1)["nodes"][0]["visited"], [1])

    def test_settings_persist_pause_and_disabled_stop_capture(self):
        self.trust()
        self.call("auto_routes", enabled=False)
        self.assertFalse(live.Manager(self.service).routes_enabled("a"))
        self.assertTrue(self.manager.routes_enabled("b"))
        self.assertIsNone(self.f.propose(OPTIONS, 0, "journal"))
        with self.assertRaises(ValueError):
            self.send()
        self.call("auto_routes", enabled=True)
        self.assertEqual(self.call("status")["route_source"], "engine-a")
        self.call("pause")
        with self.assertRaises(ValueError):
            self.send()
        self.call("resume")
        self.assertTrue(self.send()["recorded"])
        self.call("route_source", source="")
        self.assertFalse(self.send("e2")["recorded"])
        self.assertEqual(len(self.route()["nodes"]), 1)

    def test_only_trusted_explicit_selection_promotes_and_replay_does_not_undo_user_intent(self):
        key = self.send()["key"]
        self.assertEqual(self.route()["nodes"], [])
        self.assertIsNone(self.route()["pending"][0]["index"])
        self.trust()
        self.assertFalse(self.send(event="choice")["recorded"])
        self.assertFalse(self.send(choices=[dict(text=t, selected=True) for t in OPTIONS])["recorded"])
        self.assertFalse(self.send(index=None)["recorded"])
        saved = self.send(index=1)
        self.assertTrue(saved["recorded"])
        self.assertEqual(saved["key"], key)
        self.assertEqual(self.call("status")["route_notice"]["index"], 1)
        self.send(index=0)
        self.assertEqual(self.route()["version"], 1)
        self.assertEqual(self.route()["nodes"][0]["visited"], [1])
        self.assertEqual(self.route("undo", version=1)["pending"][0]["key"], key)
        self.assertFalse(self.send()["recorded"])
        self.assertEqual(self.route()["nodes"], [])
        self.route("ignore", key=key)
        self.send()
        self.assertFalse(self.route()["pending"])

    def test_continuity_preserves_personal_cursor_and_correction_moves_only_live_branch(self):
        first = self.route("add", title="自己的路线", kind="mark", version=0)
        self.trust()
        self.send()
        self.send("e2", index=1, previous_id="e1")
        view = self.route()
        manual, a, b = view["nodes"]
        self.assertEqual(view["current"], first["current"])
        self.assertIsNone(a["parent"])
        self.assertEqual((b["parent"], b["via"]), (a["id"], 0))
        fixed = self.route("correct_choice", id=a["id"], index=1, version=3)
        self.assertEqual(fixed["nodes"][-1]["via"], 1)
        self.assertEqual(fixed["nodes"][0], manual)
        self.assertEqual(self.route("undo", version=4)["nodes"], view["nodes"])
        with self.assertRaises(ValueError):
            self.route("correct_choice", id=a["id"], index=None, version=5)
        self.route("add", title="个人标记", kind="mark", parent=a["id"], via=0, version=5)
        with self.assertRaises(ValueError):
            self.route("correct_choice", id=a["id"], index=1, version=6)

    def test_reject_invalid_identifiers_and_session_leaks(self):
        self.trust()
        for args in [dict(active_id="other"), dict(source="moon"), dict(event_id="../test"),
                     dict(choices=[dict(text=t, selected=1) for t in OPTIONS]),
                     dict(event="cursor"), dict(previous_id="e1")]:
            with self.assertRaises(ValueError):
                self.send(**args)
        self.send()
        with self.assertRaises(ValueError):
            self.send(choices=[dict(text="a"), dict(text="b", selected=True)])
        old = self.f.id
        self.call("split", active_id=old)
        self.assertIsNone(self.call("status")["route_notice"])
        with self.assertRaises(ValueError):
            self.send("e2", previous_id="e1", active_id=old)
        self.send("e2", previous_id="e1")
        self.assertIsNone(self.route()["nodes"][-1]["parent"])
        self.assertEqual(gal_routes.dispatch(self.service, dict(game_id="b", action="map"))["nodes"], [])

    def test_manual_confirm_wins_even_if_late_finalization_differs(self):
        self.trust()
        key = self.send(event="choice")["key"]
        self.route("add", title="自记", options=OPTIONS, source_key=key, version=0, index=0)
        self.send(index=1)
        current = self.route()
        self.assertEqual(current["version"], 1)
        self.assertEqual(current["nodes"][0]["visited"], [0])
        self.assertFalse(current["pending"])

    def test_undo_of_ocr_entry_and_late_proof_cannot_recreate_a_visit(self):
        self.trust()
        key = self.f.propose(OPTIONS, None, "ocr")
        self.route("add", title="自记", options=OPTIONS, source_key=key, version=0, index=0)
        self.route("undo", version=1)
        self.assertFalse(self.send()["recorded"])
        self.f.commit(("", "波の音。"))
        self.assertFalse(self.send()["recorded"])
        self.assertEqual(self.route()["nodes"], [])
        self.assertEqual(len(self.route()["pending"]), 1)

    def test_untrusted_origin_cannot_forge_proof_by_passing_fields(self):
        answer = self.send(index=1, provider="MOON", origin="journal", recorded_index=1,
                           selected=True, evidence="selected", proof={"key":"b"*16}, auto_routes=True)
        self.assertFalse(answer["recorded"])
        candidate, = self.route()["pending"]
        self.assertIsNone(candidate["index"])
        self.assertEqual(candidate["origin"], "adapter")

    def test_verified_moon_stream_revisions_match_ocr_and_do_not_duplicate_on_manual_sync(self):
        import gal_moon_routes as moon
        path = self.service.tools / "synthetic.sqlite3"
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT);
            INSERT INTO metadata VALUES('game_id','moon');
            CREATE TABLE segments(id INTEGER PRIMARY KEY);
            INSERT INTO segments VALUES(1),(2);
            CREATE TABLE events(id INTEGER PRIMARY KEY,kind TEXT,payload_json TEXT,existing_cache INTEGER,
                                segment_id INTEGER,ordinal INTEGER,first_capture_id INTEGER,last_capture_id INTEGER);
            CREATE TABLE event_revisions(id INTEGER PRIMARY KEY,event_id INTEGER,reason TEXT,payload_json TEXT);
            CREATE TABLE captures(id INTEGER PRIMARY KEY,source_id TEXT,captured TEXT,status TEXT,segment_id INTEGER);
        """)
        def add(num, index=None, segment=1):
            db.execute("INSERT INTO captures VALUES(?,?,'2026-01-01','live',?)", (num, "capture:"+str(num), segment))
            db.execute("INSERT INTO events VALUES(?,'choice',?,0,?,?,?,?)",
                       (num, json.dumps(dict(choices=menu(index))), segment, num, num, num))
            db.commit()

        add(1, 0)
        self.enterContext(patch.object(feed, "_binding", return_value=(path, "events")))
        stream = feed.Feed(self.service.tools, Path("fake.exe"))
        def step():
            stream.poll()
            self.assertEqual(len(stream.proofs), 1)
            choice = stream.choices[0]
            return self.f.propose(choice["options"], choice["selected"], "journal", stream.proofs[0])

        self.assertEqual(stream.poll(), [])
        self.f.commit(("", "どちらにする？"))
        key = self.f.propose(OPTIONS, None, "ocr")
        add(2)
        self.assertEqual(key, step())
        self.assertFalse(self.route()["nodes"])
        data = json.dumps(dict(choices=menu(1)))
        db.execute("UPDATE events SET payload_json=? WHERE id=2", (data,))
        db.execute("INSERT INTO event_revisions VALUES(1,2,'choice_selected',?)", (data,))
        db.commit()
        self.assertEqual(step(), key)
        add(3, 0)
        step()
        add(4, 1, segment=2)
        step()
        view = self.route()
        self.assertFalse(view["pending"])
        a, b, c = view["nodes"]
        self.assertEqual(a["source_key"], key)
        self.assertEqual(a["visited"], [1])
        self.assertEqual((b["parent"], b["via"]), (a["id"], 1))
        self.assertIsNone(c["parent"])
        records = moon._nodes(db, moon._setup(db))[1:]
        self.assertEqual(gal_routes.import_moon(self.service, "a", view["version"], records)["imported"], 0)
