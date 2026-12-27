"""Isolated journal regression tests; never alter the game, helper, or production DB."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playthrough_journal import Journal


def dialogue(text, address, **extra):
    return {"kind": "dialogue", "text": text, "memory_address": address, "choices": [], **extra}


def choice(address, selected=None, labels=("左", "右")):
    options = [{"text": label, "selected": i == selected} for i, label in enumerate(labels)]
    return {"kind": "choice", "memory_address": address, "choices": options,
            "text": "\n".join(("✓ " if item["selected"] else "  ") + item["text"] for item in options)}


def snapshot(history, tick, pid=708, helper_pid=19384, **extra):
    captured = (datetime(2026, 9, 13, tzinfo=timezone.utc) + timedelta(seconds=tick)).isoformat()
    return {"history": history, "pid": pid, "helper_pid": helper_pid, "captured": captured,
            "status": "live", "reader_status": "ready", **extra}


CATALOG = {"scripts": [{"id": "DAY01A.SNX", "lines": [
    {"id": "a1", "kind": "dialogue", "text": "重复对白"},
    {"id": "a2", "kind": "dialogue", "text": "重复对白"},
    {"id": "b", "kind": "dialogue", "text": "另一句……"},
    {"id": "menu", "kind": "choice", "text": "左"},
    {"id": "title", "kind": "heading", "text": "第一天"},
]}]}


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="journal synthetic ")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "journal.sqlite3"
        self.journal = Journal(self.path, CATALOG)
        self.addCleanup(lambda: self.journal.close())

    def ingest(self, history, tick, **extra):
        return self.journal.ingest(snapshot(history, tick, **extra), f"raw.jsonl:{tick}")

    def test_ring_overlap_adds_only_new_occurrence_and_keeps_bootstrap_boundary(self):
        rows = [dialogue(f"line {i}", 0x10000 + i * 0x408) for i in range(101)]
        first = self.ingest(rows[:100], 1)
        second = self.ingest(rows[1:101], 2)
        unchanged = self.ingest(rows[1:101], 3)
        self.assertEqual((first["added"], second["added"], unchanged["added"]), (100, 1, 0))
        self.assertEqual(second["revision"], unchanged["revision"])
        summary = self.journal.summary()
        self.assertEqual(summary["events"], 101)
        self.assertEqual(summary["existing_cache_events"], 100)
        self.assertEqual(summary["segments"], 1)

    def test_partial_tail_completes_and_choice_selection_revises_without_duplicate(self):
        a, partial = dialogue("前一句", 100), dialogue("正在", 200)
        self.ingest([a, partial], 1)
        finished = dialogue("正在显示的完整对白", 200)
        completed = self.ingest([a, finished, choice(300)], 2)
        selected = self.ingest([a, finished, choice(300, 1)], 3)
        self.assertEqual((completed["added"], completed["updated"]), (1, 1))
        self.assertEqual((selected["added"], selected["updated"]), (0, 1))
        export = self.journal.export()
        self.assertEqual(len(export["events"]), 3)
        self.assertEqual(len(export["event_revisions"]), 2)
        self.assertEqual(export["events"][1]["initial"]["text"], "正在")
        self.assertEqual(export["events"][1]["payload"]["text"], finished["text"])

    def test_repeated_dialogue_and_repeated_menu_are_distinct_real_events(self):
        rows = [dialogue("重复对白", 100), choice(200, 0), dialogue("重复对白", 300), choice(400, 0)]
        self.ingest(rows[:2], 1)
        self.ingest(rows, 2)
        summary = self.journal.summary()
        self.assertEqual((summary["dialogue_events"], summary["choice_events"]), (2, 2))
        self.assertEqual(summary["coverage"]["deduplicated"]["matched_lines"], 1)

    def test_empty_tail_becomes_selected_menu_without_false_branch(self):
        a = dialogue("选择之前", 100)
        self.ingest([a, dialogue("", 200)], 1)
        result = self.ingest([a, choice(200, 1)], 2)
        self.assertEqual((result["reason"], result["added"], result["updated"]), ("continuous", 0, 1))
        summary = self.journal.summary()
        self.assertEqual((summary["events"], summary["dialogue_events"], summary["choice_events"], summary["segments"]), (2, 1, 1, 1))
        event = self.journal.export()["events"][-1]
        self.assertEqual(event["kind"], "choice")
        self.assertEqual(event["initial"]["text"], "")
        self.assertTrue(event["payload"]["choices"][1]["selected"])
        self.assertEqual(len(self.journal.history(kind="choice")["items"]), 1)

    def test_empty_tail_choice_completion_survives_ring_rotation_and_address_reuse(self):
        rows = [dialogue(f"line {i}", 0x10000 + i * 0x408) for i in range(99)]
        empty = dialogue("", 0x10000 + 99 * 0x408)
        self.ingest(rows + [empty], 1)
        result = self.ingest(rows[1:] + [choice(empty["memory_address"], 0), dialogue("后续", rows[0]["memory_address"])], 2)
        self.assertEqual((result["reason"], result["added"], result["updated"]), ("continuous", 1, 1))
        self.assertEqual((self.journal.summary()["events"], self.journal.summary()["choice_events"]), (101, 1))

    def test_blank_to_choice_is_not_accepted_without_tail_identity(self):
        a = dialogue("之前", 100)
        self.ingest([a, dialogue("", 200), dialogue("之后", 300)], 1)
        changed_middle = self.ingest([a, choice(200, 0), dialogue("之后", 300)], 2)
        self.assertEqual(changed_middle["reason"], "backlog_divergence")
        missing_address = dialogue("", None)
        self.ingest([a, missing_address], 3, pid=999)
        unidentified = self.ingest([a, choice(None, 0)], 4, pid=999)
        self.assertEqual(unidentified["reason"], "backlog_divergence")

    def test_recycled_address_does_not_collapse_later_identical_dialogue(self):
        rows = [dialogue("同一句", 0x10000 + i * 0x408) for i in range(100)]
        self.ingest(rows, 1)
        result = self.ingest(rows[1:] + [dialogue("同一句", rows[0]["memory_address"])], 2)
        self.assertEqual(result["added"], 1)
        self.assertEqual(self.journal.history()["total"], 101)

    def test_different_chosen_option_creates_branch_instead_of_rewriting_old_choice(self):
        a = dialogue("问题之前", 100)
        self.ingest([a, choice(200, 0)], 1)
        result = self.ingest([a, choice(200, 1)], 2)
        self.assertEqual((result["reason"], result["added"], result["updated"]), ("backlog_divergence", 1, 0))
        choices = self.journal.history(kind="choice")["items"]
        self.assertTrue(choices[0]["choices"][0]["selected"])
        self.assertTrue(choices[1]["choices"][1]["selected"])
        graph = self.journal.graph()
        self.assertEqual(graph["segments"][1]["parent_segment_id"], 1)
        self.assertTrue(any(edge["kind"] == "unrecorded" for edge in graph["edges"]))

    def test_cache_rollback_reuses_known_context_then_records_new_branch(self):
        a, b, c, d = [dialogue(text, i * 100) for i, text in enumerate("ABCD", 1)]
        self.ingest([a, b, c], 1)
        rollback = self.ingest([a, b], 2)
        after = self.ingest([a, b, d], 3)
        self.assertEqual((rollback["reason"], rollback["added"]), ("cache_rollback", 0))
        self.assertEqual(after["added"], 1)
        graph = self.journal.graph()
        branch = next(edge for edge in graph["edges"] if edge["kind"] == "unrecorded")
        anchor_node = next(node for node in graph["nodes"] if node["id"] == branch["source"])
        self.assertEqual(anchor_node["lines"][-1]["text"], "B")

    def test_no_overlap_records_gap_without_inventing_parent_route(self):
        self.ingest([dialogue("before", 100)], 1)
        result = self.ingest([dialogue("unrelated", 200)], 2)
        segment = self.journal.graph()["segments"][1]
        self.assertEqual(result["reason"], "overlap_lost")
        self.assertIsNone(segment["parent_segment_id"])
        self.assertEqual(segment["previous_segment_id"], 1)

    def test_game_pid_change_opens_segment_but_helper_reconnect_does_not(self):
        rows = [dialogue("test", 100)]
        self.ingest(rows, 1)
        reconnect = self.ingest(rows, 2, helper_pid=999)
        self.assertTrue(reconnect["reconnected"])
        self.assertEqual(reconnect["segment_id"], 1)
        restarted = self.ingest(rows, 3, pid=777, helper_pid=999)
        self.assertEqual(restarted["reason"], "process_changed")
        self.assertEqual(restarted["added"], 1)
        self.assertIsNone(self.journal.graph()["segments"][1]["parent_segment_id"])

    def test_restart_resumes_persisted_tail_and_source_ids_are_idempotent(self):
        a, b, c = dialogue("A", 100), dialogue("B", 200), dialogue("C", 300)
        frame = snapshot([a, b], 1)
        self.journal.ingest(frame, "raw.jsonl:1")
        self.journal.close()
        self.journal = Journal(self.path, CATALOG)
        duplicate = self.journal.ingest(frame, "raw.jsonl:1")
        self.assertTrue(duplicate["duplicate"])
        result = self.ingest([a, b, c], 2)
        self.assertEqual(result["added"], 1)
        self.assertEqual(self.journal.summary()["events"], 3)
        with self.assertRaises(ValueError):
            self.journal.ingest(snapshot([a], 10), "raw.jsonl:1")

    def test_stale_capture_and_waiting_retained_history_are_not_new_play(self):
        self.ingest([dialogue("new", 100)], 10)
        stale = self.ingest([dialogue("old", 200)], 1)
        inactive = self.ingest([dialogue("retained", 300)], 11, status="waiting_game")
        updating = self.ingest([dialogue("retained", 400)], 12, reader_status="updating")
        self.assertEqual(stale["ignored"], "out_of_order_capture")
        self.assertIn("ignored", inactive)
        self.assertIn("ignored", updating)
        self.assertEqual(self.journal.history()["total"], 1)

    def test_withheld_unstable_tail_is_not_a_cache_rollback(self):
        a, b = dialogue("A", 100), dialogue("正在", 200)
        self.ingest([a, b], 1)
        partial = self.ingest([a], 2, partial_tail=True, queue_history_count=2)
        self.assertEqual(partial["ignored"], "temporarily_withheld_tail")
        final = self.ingest([a, dialogue("正在显示全文", 200)], 3)
        self.assertEqual((final["updated"], final["added"]), (1, 0))
        self.assertEqual(self.journal.summary()["segments"], 1)

    def test_rolling_stable_prefix_can_append_without_false_segment(self):
        rows = [dialogue(f"line {i}", 0x10000 + i * 0x408) for i in range(101)]
        self.ingest(rows[:100], 1)
        partial = self.ingest(rows[1:100], 2, partial_tail=True, queue_history_count=100)
        self.assertEqual(partial["segment_id"], 1)
        final = self.ingest(rows[1:101], 3)
        self.assertEqual(final["added"], 1)
        self.assertEqual(self.journal.summary()["events"], 101)

    def test_permanent_history_has_no_100_record_ceiling_and_supports_paging_search(self):
        rows = [dialogue(f"正文 {i}", 0x10000 + i * 0x408) for i in range(250)]
        for tick, start in enumerate((0, 50, 100, 150), 1):
            self.ingest(rows[start:start + 100], tick)
        pages = [self.journal.history(offset=offset, limit=100) for offset in (0, 100, 200)]
        self.assertEqual([len(page["items"]) for page in pages], [100, 100, 50])
        self.assertEqual(pages[0]["total"], 250)
        self.assertEqual(len({item["id"] for page in pages for item in page["items"]}), 250)
        self.assertEqual(self.journal.history(query="正文 249")["items"][0]["text"], "正文 249")
        self.assertFalse(pages[-1]["has_more"])

    def test_coverage_counts_ambiguous_text_lower_bound_without_fake_source_ids(self):
        refs = [{"script": "DAY01A.SNX", "line_id": "a1"}, {"script": "DAY01A.SNX", "line_id": "a2"}]
        a = dialogue("重复对白", 100, matches=refs, match_count=2)
        self.ingest([a], 1)
        first = self.journal.summary()["coverage"]
        self.assertEqual(first["source_positions"]["observed_chars"], 4)
        self.assertEqual(first["source_positions"]["strict_matched_lines"], 0)
        self.assertEqual(first["source_positions"]["total_chars"], 13)  # 4 + 4 + 5; ellipses remain two glyphs.
        self.assertEqual(first["deduplicated"]["total_chars"], 9)
        a1 = dialogue("重复对白", 200, matches=[refs[0]], match_count=1)
        a2 = dialogue("重复对白", 300, matches=[refs[1]], match_count=1)
        self.ingest([a, a1, a2], 2)
        final = self.journal.summary()["coverage"]
        self.assertEqual(final["source_positions"]["observed_chars"], 8)
        self.assertEqual(final["source_positions"]["strict_matched_lines"], 2)
        self.assertEqual(final["deduplicated"]["observed_chars"], 4)

    def test_annotations_are_persistent_and_do_not_claim_mainline_impact(self):
        self.ingest([choice(100), dialogue("后续对白", 200)], 1)
        graph = self.journal.graph()
        node = next(node for node in graph["nodes"] if node["type"] == "choice")
        self.assertEqual(node["category"], "navigation")
        self.assertEqual(node["mainline_impact"], "unknown")
        self.assertEqual(node["following"][0]["text"], "后续对白")
        self.journal.annotate(node["id"], category="narrative", note="用户判断，待后续验证")
        self.assertEqual(self.journal.history(kind="narrative")["total"], 1)
        self.assertEqual(self.journal.history(kind="navigation")["total"], 0)
        self.assertEqual(self.journal.export()["annotations"][0]["mainline_impact"], "unknown")

    def test_moon_compass_menu_with_disabled_direction_is_navigation(self):
        labels = ("［―］―：―", "［←］西：走廊（休息室前）", "［→］东：走廊", "［↓］南：进入ＭＩＮＭＥＳ", "调查")
        self.ingest([choice(100, 3, labels)], 1)
        node = next(node for node in self.journal.graph()["nodes"] if node["type"] == "choice")
        self.assertEqual(node["category"], "navigation")
        self.assertEqual(node["mainline_impact"], "unknown")
        self.assertEqual(self.journal.history(kind="navigation")["total"], 1)

    def test_ordinary_directional_prose_and_sparse_compass_do_not_imply_navigation(self):
        ordinary = choice(100, 0, ("向东去旅行", "回家"))
        sparse = choice(200, 0, ("［→］东：走廊", "调查", "观察"))
        self.ingest([ordinary, sparse], 1)
        nodes = [node for node in self.journal.graph()["nodes"] if node["type"] == "choice"]
        self.assertEqual([node["category"] for node in nodes], ["unknown", "unknown"])

    def test_concurrent_ingest_and_reads_are_safe_and_do_not_duplicate_prefixes(self):
        rows = [dialogue(f"line {i}", 0x10000 + i * 0x408) for i in range(25)]
        def work(number):
            self.ingest(rows[:number], number)
            return self.journal.summary()["events"], self.journal.graph()["revision"]
        with ThreadPoolExecutor(max_workers=6) as executor:
            list(executor.map(work, range(1, 26)))
        self.assertEqual(self.journal.summary()["events"], 25)
        self.assertEqual(self.journal.summary()["segments"], 1)

    def test_wrong_game_id_is_rejected_without_changing_db(self):
        with self.assertRaises(ValueError):
            Journal(self.path, CATALOG, game_id="another-game")
        self.assertEqual(self.journal.summary()["events"], 0)


class JournalResetTests(unittest.TestCase):
    setUp = JournalTests.setUp
    ingest = JournalTests.ingest

    def reset(self, frame, name="before reset.sqlite3", **extra):
        return self.journal.reset(frame, backup_path=Path(self.temp.name) / name, **extra)

    def test_reset_backs_up_all_records_and_clears_visible_data_atomically(self):
        self.ingest([dialogue("重复对白", 100), choice(200)], 1)
        self.ingest([dialogue("重复对白", 100), choice(200, 1)], 2)
        self.journal.annotate("choice:2", category="narrative", note="保留在备份", mainline_impact="affects")
        before = self.journal.export()
        result = self.reset(snapshot([dialogue("另一句……", 300)], 3))
        self.assertGreater(result["revision"], before["summary"]["revision"])
        with closing(sqlite3.connect(result["backup_path"])) as backup:
            self.assertEqual(backup.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(backup.execute("SELECT COUNT(*) FROM events").fetchone()[0], 2)
            self.assertEqual(backup.execute("SELECT COUNT(*) FROM event_revisions").fetchone()[0], 1)
            self.assertEqual(backup.execute("SELECT note FROM annotations").fetchone()[0], "保留在备份")
        export = self.journal.export()
        for key in ("events", "event_revisions", "captures", "annotations", "annotation_revisions"):
            self.assertEqual(export[key], [])
        self.assertEqual(export["graph"]["nodes"], [])
        for key in ("events", "choice_events", "dialogue_events", "captures", "segments", "observed_chars"):
            self.assertEqual(export["summary"][key], 0)
        self.assertEqual(export["summary"]["total_chars"], 13)
        self.assertEqual(self.journal.history()["total"], 0)
        self.assertEqual(self.journal._checkpoint()["event_ids"], [None])
        self.assertEqual(self.journal._db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_baseline_55_items_stay_excluded_then_only_new_occurrences_count(self):
        rows = [dialogue(f"旧对白{i}", 100 + i) for i in range(55)]
        self.reset(snapshot(rows, 10))
        unchanged = self.ingest(rows, 11)
        self.assertEqual((unchanged["added"], self.journal.summary()["segments"]), (0, 0))
        current = rows + [dialogue("重复对白", 1000), dialogue("重复对白", 1001)]
        first = self.ingest(current, 12)
        self.assertEqual((first["added"], first["reason"]), (2, "reset_resume"))
        self.assertEqual(self.journal.summary()["existing_cache_events"], 0)
        self.assertEqual([item["text"] for item in self.journal.history()["items"]], ["重复对白"] * 2)
        self.assertEqual(self.journal.summary()["observed_chars"], 4)

    def test_nonempty_baseline_tail_completion_remains_excluded(self):
        self.reset(snapshot([dialogue("正在", 100)], 1))
        result = self.ingest([dialogue("正在显示的全部内容", 100)], 2)
        self.assertEqual((result["added"], result["updated"]), (0, 0))
        result = self.ingest([dialogue("正在显示的全部内容", 100), dialogue("下一句", 200)], 3)
        self.assertEqual(result["added"], 1)
        self.assertEqual(self.journal.history()["items"][0]["text"], "下一句")

    def test_empty_baseline_tail_first_text_or_menu_is_new_event(self):
        for index, new in enumerate((dialogue("新对白", 100), choice(100, 1))):
            with self.subTest(kind=new["kind"]):
                self.reset(snapshot([dialogue("", 100)], index * 10 + 1), f"empty {index}.sqlite3")
                result = self.ingest([new], index * 10 + 2)
                self.assertEqual((result["added"], result["updated"]), (1, 0))
                self.assertEqual(self.journal.history()["items"][0]["kind"], new["kind"])
                self.assertEqual(self.ingest([new], index * 10 + 3)["added"], 0)

    def test_baseline_unselected_choice_confirmation_counts_once_selected_choice_does_not(self):
        self.reset(snapshot([choice(100)], 1))
        self.assertEqual(self.ingest([choice(100)], 2)["added"], 0)
        self.assertEqual(self.ingest([choice(100, 1)], 3)["added"], 1)
        self.assertEqual(self.ingest([choice(100, 1)], 4)["added"], 0)
        self.assertTrue(self.journal.history()["items"][0]["choices"][1]["selected"])
        self.reset(snapshot([choice(100, 1)], 5), "second reset.sqlite3")
        self.assertEqual(self.ingest([choice(100, 1), dialogue("后续", 200)], 6)["added"], 1)
        self.assertEqual(self.journal.summary()["choice_events"], 0)

    def test_old_replay_stays_excluded_after_restart_but_post_boundary_spool_is_restored(self):
        a, b, c = dialogue("A", 100), dialogue("B", 200), dialogue("C", 300)
        spool = r"E:\journal data\live.events.jsonl"
        baseline = snapshot([a], 10, spool_path=spool, spool_seq=370)
        same_millisecond = snapshot([a, b], 10, spool_path=spool, spool_seq=371)
        later = snapshot([a, b, c], 11, spool_path=spool, spool_seq=372)
        for frame in (baseline, same_millisecond, later):
            self.journal.ingest(frame, f"spool:live.events.jsonl:{frame['spool_seq']}")
        self.reset(baseline)
        self.journal.close()
        self.journal = Journal(self.path, CATALOG)
        for frame, source in ((baseline, "spool:live.events.jsonl:370"),
                              (snapshot([dialogue("旧文本", 999)], 9), "oldraw.jsonl:100")):
            self.assertEqual(self.journal.ingest(frame, source)["ignored"], "before_reset_boundary")
        missing_time = {"history": [a], "status": "live"}
        self.assertEqual(self.journal.ingest(missing_time, "unknown-old")["ignored"], "capture_time_required_after_reset")
        self.assertEqual(self.journal.summary()["captures"], 0)
        self.assertEqual(self.journal.ingest(same_millisecond, "spool:live.events.jsonl:371")["added"], 1)
        self.assertEqual(self.journal.ingest(later, "spool:live.events.jsonl:372")["added"], 1)
        self.assertEqual([item["text"] for item in self.journal.history()["items"]], ["B", "C"])
        self.assertTrue(self.journal.ingest(later, "spool:live.events.jsonl:372")["duplicate"])

    def test_explicit_source_cutoff_rejects_old_records_even_with_new_timestamp(self):
        frame = snapshot([dialogue("起点", 100)], 10)
        self.reset(frame, source_id="capture.jsonl:120", source_cutoffs={"oldstream": 20})
        for source in ("capture.jsonl:119", "capture.jsonl:120", "oldstream:20"):
            result = self.journal.ingest(snapshot([dialogue("不能复活", 200)], 20), source)
            self.assertEqual(result["ignored"], "before_reset_boundary")
        self.assertEqual(self.journal.summary()["events"], 0)

    def test_real_cache_rewind_and_replayed_same_sentence_count_after_reset(self):
        a, b = dialogue("A", 100), dialogue("重复对白", 200)
        self.reset(snapshot([a, b], 1))
        rewind = self.ingest([a], 2)
        self.assertEqual(rewind["added"], 0)
        replayed = self.ingest([a, b], 3)
        self.assertEqual(replayed["added"], 1)
        self.assertEqual(self.journal.history()["items"][0]["text"], "重复对白")
        self.ingest([a], 4)
        self.assertEqual(self.ingest([a, b], 5)["added"], 1)
        self.assertEqual(self.journal.summary()["dialogue_events"], 2)

    def test_baseline_partial_tail_and_ring_rotation_keep_null_alignment(self):
        rows = [dialogue(f"line {i}", i + 100) for i in range(100)]
        self.reset(snapshot(rows, 1))
        self.assertEqual(self.ingest(rows[1:], 2, partial_tail=True, queue_history_count=100)["added"], 0)
        next_row = dialogue("new", rows[0]["memory_address"])
        self.assertEqual(self.ingest(rows[1:] + [next_row], 3)["added"], 1)
        self.assertEqual(self.journal.summary()["segments"], 1)

    def test_backup_failure_and_incomplete_baseline_leave_journal_unchanged(self):
        frame = snapshot([dialogue("保留", 100)], 1)
        self.journal.ingest(frame, "original")
        before = self.journal.export()
        occupied = Path(self.temp.name) / "occupied.sqlite3"
        occupied.write_bytes(b"keep backup")
        with self.assertRaises(FileExistsError):
            self.journal.reset(frame, backup_path=occupied)
        self.assertEqual(occupied.read_bytes(), b"keep backup")
        with self.assertRaises(ValueError):
            self.reset({**frame, "partial_tail": True})
        self.assertEqual(self.journal.export()["events"], before["events"])
        self.assertEqual(self.journal.summary()["revision"], before["summary"]["revision"])
        self.assertIsNone(self.journal.summary()["reset"])

    def test_other_open_journal_connection_observes_reset_checkpoint_and_cutoff(self):
        baseline = snapshot([dialogue("旧对白", 100)], 10)
        self.journal.ingest(baseline, "original")
        with Journal(self.path, CATALOG) as observer:
            self.reset(baseline)
            self.assertEqual(observer.summary()["events"], 0)
            self.assertIn("ignored", observer.ingest(baseline, "original"))
            result = observer.ingest(snapshot(baseline["history"] + [dialogue("新对白", 200)], 11), "new")
            self.assertEqual(result["added"], 1)
            self.assertEqual(self.journal.history()["total"], 1)


if __name__ == "__main__":
    unittest.main()
