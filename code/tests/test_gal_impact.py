"""Synthetic KAG data and manually recorded trees. No game or script runs."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_impact as impact


OPTIONS = ["橋へ", "丘へ"]
MENU = """@glink text=橋へ target=*west
@glink text=丘へ target=*east
@s
"""
LINK = """[link target=*west]橋へ[endlink]
[link target=*east]丘へ[endlink]
[s]
"""


def joined(a="", b="", tail="", menu=MENU):
    return f"""{menu}
*west
{a}
@jump target=*join
*east
{b}
@jump target=*join
*join
{tail}
"""


def result(*scripts):
    return impact.analyze(scripts).get(impact.key(OPTIONS), {"kind": "unknown"})


class ScriptSignals(unittest.TestCase):
    def test_order_and_normalization_do_not_store_visible_labels(self):
        self.assertEqual(impact.key(["Ａ  B", "  雪"]), impact.key(["AB", "雪"]))
        self.assertNotEqual(impact.key(OPTIONS), impact.key(OPTIONS[::-1]))
        signals = impact.analyze([joined("秘密の小舟。", "夜空の星。", "灯台の鍵。")])
        signal = signals[impact.key(OPTIONS)]
        self.assertEqual(signal["kind"], "short")
        self.assertEqual(signal["source"], "脚本")
        raw = json.dumps(signals, ensure_ascii=False)
        for hidden in [*OPTIONS, "小舟", "星", "灯台", "west", "east"]:
            self.assertNotIn(hidden, raw)

    def test_link_text_tags_and_comments(self):
        script = joined("; 条件なし\n水の音。[p]", "丘の灯。[r]", menu=LINK)
        self.assertEqual(result(script)["kind"], "short")
        self.assertEqual(result(script, joined())["kind"], "unknown")

    def test_state_read_after_join(self):
        for tag in ('@if exp="f.seen"', '@jump target=*extra cond="f.seen == 1"'):
            with self.subTest(tag=tag):
                script = joined('@eval exp="f.seen=1"', '@eval exp="f.seen=0"', tag + "\n*extra\n朝だ。")
                row = result(script)
                self.assertEqual(row["kind"], "later")
                self.assertNotIn("f.seen", row["reason"])

    def test_unobserved_and_overwritten_flags_are_not_evidence(self):
        for tail in ("光る。", '@eval exp="sf.seen=false"\n@if exp="sf.seen"', '@if exp="sf.other"'):
            with self.subTest(tail=tail):
                script = joined('@eval exp="sf.seen=true"', '@eval exp="sf.seen=false"', tail)
                self.assertEqual(result(script)["kind"], "unknown")

    def test_distinct_stops_only_infer_route_when_both_are_known(self):
        script = MENU + "*west\n雨だ。\n@close\n*east\n星だ。\n@gotostart"
        self.assertEqual(result(script)["kind"], "route")
        self.assertEqual(result(script.replace("@gotostart", "@custom"))["kind"], "unknown")

    def test_unresolved_targets_dynamic_commands_and_long_arms(self):
        scripts = [
            joined(menu=MENU.replace("target=*west", "target=*unknown")),
            joined(menu=MENU.replace("target=*west", "target=*west storage=x.ks")),
            joined(menu=MENU.replace("target=*east", "target=*east cond=f.done")),
            joined("*west\n名前が重なる。"),
            joined("@special_handler"),
            joined('@eval exp="f.count+=1"'),
            joined("お早う。\n" * 13),
        ]
        for text in scripts:
            with self.subTest(text=text):
                self.assertEqual(result(text)["kind"], "unknown")

    def test_unparsed_array_write_must_not_be_treated_as_dialogue(self):
        script = joined('@eval exp="f.x=f.arr[0]"', "", '@if exp="f.x"')
        self.assertEqual(result(script)["kind"], "unknown")

    def test_comparison_never_distinguishes_known_values(self):
        script = joined('@eval exp="f.x=1"', '@eval exp="f.x=0"', '@if exp="f.x==2"')
        self.assertEqual(result(script)["kind"], "unknown")

    def test_mutually_recursive_jumps_do_not_prove_a_join(self):
        script = MENU + "*west\n@jump target=*east\n*east\n@jump target=*west"
        self.assertEqual(result(script)["kind"], "unknown")

    def test_mutually_exclusive_links_do_not_form_a_single_menu(self):
        conditional = """@if exp=f.locked
@glink text=橋へ target=*west
@else
@glink text=丘へ target=*east
@endif
@s
"""
        self.assertEqual(result(joined(menu=conditional))["kind"], "unknown")

    def test_embedded_script_strings_do_not_create_menus(self):
        embedded = """@iscript
var menu = "[glink text=橋へ target=*west][glink text=丘へ target=*east][s]";
@endscript
"""
        self.assertEqual(result(joined(menu=embedded))["kind"], "unknown")

    def test_menu_limit(self):
        with self.assertRaises(ValueError):
            impact.analyze([MENU.replace("橋へ", f"橋へ{i}") for i in range(501)])

    def test_scalar_predicates_must_actually_split_known_arms(self):
        for left, right, cond, expected in [
            ("true", "false", "!f.gate", "later"), ("2", "1", "f.gate>=2", "later"),
            ("2", "1", "f.gate", "unknown"), ("4", "2", "f.gate!=3", "unknown"),
            ("true", "1", "f.gate==1", "unknown"), ("1", "0", "f.gate&&f.extra", "unknown"),
        ]:
            with self.subTest(left=left, right=right, cond=cond):
                script = joined(f"@eval exp=f.gate={left}", f"@eval exp=f.gate={right}",
                                f"@if exp={cond}\n音がする。\n@endif")
                self.assertEqual(result(script)["kind"], expected)
        self.assertEqual(result(joined("@eval exp=f.gate=1", "", "@if exp=f.gate"))["kind"], "unknown")

    def test_unsupported_scopes_and_incomplete_directives(self):
        for script in [
            joined(menu="[if exp=\"f.a[0]\"]\n" + MENU + "[endif]\n"),
            joined(menu="[macro name=menu]\n" + MENU + "[endmacro]\n"),
            joined(menu="@ignore\n" + MENU + "@endignore\n"),
            joined(menu="[glink text=\n" + MENU + "]\n"),
            joined("[eval exp=\"f.a=f.arr[0]\"]"),
            joined("[jump target=*join target=*unknown]"),
            joined("[playse storage=&f.side]"),
            joined("[jump target=*join\n storage=file.ks]"),
            joined("[foo]\n@jump target=*join"),
            joined("@jump target=*unknown"),
            joined(menu=MENU.replace("target=*east", "target=*east onclick=x")),
        ]:
            with self.subTest(script=script):
                self.assertEqual(result(script)["kind"], "unknown")

    def test_script_budgets_reject_before_unbounded_tracing(self):
        for scripts in (["x" * 16385], ["\n" * 50001], ["[p]" * 1000 + "\n" for _ in range(201)],
                        [""] * 257, ["a" * 1000000] * 9):
            with self.assertRaises(ValueError):
                impact.analyze(scripts)
        labels = "".join(f"*n{i}\n@jump target=*join\n" for i in range(32))
        suffix = labels + "*join\n" + "雨。\n" * 700
        menus = ["".join(f"@glink text=路{j}-{i} target=*n{i}\n" for i in range(32)) + "@s\n"
                 for j in range(25)]
        with self.assertRaisesRegex(ValueError, "路径过多"):
            impact.analyze(["".join(menus) + suffix])

    def test_common_display_tags_and_localized_labels(self):
        s = """[glink text="橋へ" target=*橋 x=12 y=20 size=18]
[r]
[glink text='丘へ' target=*丘 x=12 y=40]
[s]
*橋|道
水面。[p]
@jump target=*家
*丘|山
夕暮れ。
@jump target=*家
*家
ただいま。"""
        self.assertEqual(result(s)["kind"], "short")


def node(identifier, parent=None, via=None, kind="choice", title="秘密の道", options=None):
    return dict(id=identifier, parent=parent, via=via, kind=kind, title=title,
                options=options or (OPTIONS if kind == "choice" else []))


class PlayedSignals(unittest.TestCase):
    def test_actual_different_endings_are_hints_and_do_not_leak_titles(self):
        rows = [node(1), node(2, 1, 0, "mark"), node(3, 2, None, "end", "夕日"),
                node(4, 1, 1), node(5, 4, 0, "end", "朝露")]
        actual = impact.played(rows)
        self.assertEqual(set(actual), {1})
        self.assertEqual(actual[1]["kind"], "route")
        self.assertEqual(actual[1]["source"], "游玩对照")
        for hidden in ("秘密", "夕日", "朝露"):
            self.assertNotIn(hidden, str(actual))

    def test_same_answer_different_endings_are_insufficient(self):
        rows = [node(1), node(2, 1, 0, "end", "夕日"), node(3, 1, 0, "end", "朝露")]
        self.assertNotIn(1, impact.played(rows))
        rows[2].update(via=1, title="夕日")
        self.assertNotIn(1, impact.played(rows))

    def test_matching_next_choice_does_not_prove_no_hidden_flags(self):
        rows = [node(1), node(2, 1, 0), node(3, 1, 1)]
        self.assertEqual(impact.played(rows)[1]["kind"], "unknown")
        rows[2].update(options=OPTIONS[::-1])
        self.assertNotIn(1, impact.played(rows))

    def test_title_typography_is_not_a_new_ending(self):
        rows = [node(1), node(2, 1, 0, "end", "ＥＮＤ　１"), node(3, 1, 1, "end", "END 1")]
        self.assertNotIn(1, impact.played(rows))


if __name__ == "__main__":
    unittest.main()
