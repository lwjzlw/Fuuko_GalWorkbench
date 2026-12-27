"""Original dual-route fixture. All unit tests run without a model connection."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import reading_book as rb
import reading_text as rt
from reading_sources import parse_text

PROLOGUE = r"""【澪】先輩、あの時計台のこと、みんな「待ち針」って呼ぶんです。
【澪】針が止まってから、ずっと誰かを待ってるみたいでしょ？[p]
【僕】「待ち針」か。指に刺さりそうな名前だな。"""
EAST = r"""【澪】先輩、青い鍵のことは、二人だけの秘密ですよ。[r]
【僕】%sの刻印。これ、待ち針の鍵じゃないか。\n"""
WEST = r"""【律】赤い切符は、あたしが預かっとく。いいね、{name}？
【律】待ち針で待ち合わせ？　あんた、ほんと待つのが好きだね。[p]"""
NEXT = "【澪】先輩。待ち針、今、動きましたよ。"
FIX = "学长，那座钟楼，大家都叫它「等人针」。"
MEM = [dict(kind="称呼",key="先輩",value="学长"),dict(kind="术语",key="待ち針",value="等人针"),
       dict(kind="语气",key="澪",value="亲近而礼貌"),dict(kind="双关",key="待ち針",value="珠针，亦可拆作等人的指针")]


def fixture(book):
    p=book.append("共通","雨の前",parse_text(PROLOGUE))["scene"]
    a=book.append("東","青い鍵",parse_text(EAST),fork=p)["scene"]
    b=book.append("西","赤い切符",parse_text(WEST),fork=p)["scene"]
    n=book.append("東","音",parse_text(NEXT))["scene"]
    return p,a,b,n


def request(book,sid,model="local-fast",lines=None):
    p=dict(scene=sid,lines=lines or [r["id"] for r in book.view(sid)["rows"]],model=model)
    context=book.translate(p,True)
    return {**p,"stamp":context["stamp"]},context["context"]


def fake(model,system,user):
    rows = json.loads(user)["lines"]
    return dict(text=json.dumps({"lines":[dict(id=r["id"],zh="译"+r["ja"],note="词",pun="梗",
                facts=[dict(kind="事件",key="测试",value=r["ja"])]) for r in rows]}),
                model=model,usage={},seconds=0)


class TestBook(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.book=rb.Book(self.root,"a")
        self.p,self.a,self.b,self.n=fixture(self.book)
        mock=patch.object(rb.models,"generate",side_effect=fake)
        self.generate=mock.start()
        self.addCleanup(mock.stop)

    def translate(self,sid):
        self.book.translate(request(self.book,sid)[0])

    def test_original_dual_route(self):
        self.translate(self.p)
        self.book.revise(dict(scene=self.p,line=1,version=1,zh=FIX,facts=MEM))
        self.translate(self.a)
        self.book.append("共通","後日談",parse_text("未来の正体"))
        cb=rb.compact(request(self.book,self.b)[1])
        self.assertIn("等人针",cb)
        for hidden in ("青い鍵","未来の正体","動きました"):
            self.assertNotIn(hidden,cb)
        self.translate(self.b)
        an=rb.compact(request(self.book,self.n)[1])
        self.assertIn("青い鍵",an)
        self.assertNotIn("赤い切符",an)
        self.translate(self.n)
        self.assertEqual(2,len(self.book.history(self.p,1)["versions"]))
        self.assertTrue(self.book.view(self.p,1)["rows"][0]["restricted"])
        self.assertFalse(self.book.view(self.p,1)["memory"])
        with self.assertRaises(ValueError):
            self.book.revise(dict(scene=self.p,line=1,version=1,zh="冲突"))

    def test_exports(self):
        for sid in (self.p,self.a,self.b,self.n):
            self.translate(sid)
        for fmt in ("jsonl","tsv","txt","tmx"):
            result=self.book.export(dict(scene=self.n,format=fmt,whole=True))
            f=Path(result["path"])
            self.assertIn("青い鍵",f.read_text(encoding="utf-8"))
            self.assertNotIn("赤い切符",f.read_text(encoding="utf-8"))
            self.assertEqual(result["count"],6)
            if fmt=="tmx":
                self.assertEqual(len(ElementTree.parse(f).findall("body/tu")),6)
        self.book.revise(dict(scene=self.p,line=1,version=1,zh=FIX,facts=MEM))
        self.assertTrue(self.book.review(self.n)[1])
        with self.assertRaises(ValueError):
            self.book.export(dict(scene=self.n,format="txt"))
        self.translate(self.n)
        self.assertIn("核对",str(self.book.review(self.n)[1]))

    def test_no_duplicate(self):
        self.assertEqual(fixture(self.book),(1,2,3,4))
        with self.assertRaises(ValueError):
            self.book.append("共通","新", [dict(text="原",route="東")])
        with self.assertRaises(ValueError):
            self.book.append("西","新",parse_text("原"),fork=0)

    def test_stale_preview(self):
        p,_=request(self.book,self.p)
        other=rb.Book(self.root,"b")
        fixture(other)
        for wrong in ({**p,"lines":[2,3]},{**p,"lines":[3,4]},{**p,"model":"deepseek-flash"}):
            with self.assertRaises(ValueError):
                self.book.translate(wrong)
        with self.assertRaises(ValueError):
            other.translate(p)
        self.book.revise(dict(scene=1,line=1,version=0,zh="手工"))
        with self.assertRaises(ValueError):
            self.book.translate(p)
        self.generate.assert_not_called()

    def test_concurrent_change(self):
        def during(*args):
            self.book.revise(dict(scene=1,line=1,version=0,zh="手工"))
            return fake(*args)
        self.generate.side_effect=during
        with self.assertRaises(ValueError):
            self.translate(self.a)
        self.assertEqual(0,self.book.view(self.a)["rows"][0]["version"])

    def test_bad_reply_is_atomic(self):
        def broken(*a):
            value=fake(*a)
            raw=json.loads(value["text"])
            raw["lines"][1]["zh"]="多出[r]控制符"
            value["text"]=json.dumps(raw)
            return value
        self.generate.side_effect=broken
        with self.assertRaises(ValueError):
            self.translate(self.a)
        self.assertTrue(all(not x["version"] for x in self.book.view(self.a)["rows"]))

    def test_control(self):
        self.assertEqual(rt.split_edges(r"%sの刻印。\n"),("","⟪1⟫の刻印。","⟪2⟫"))
        self.assertEqual(rt.split_edges("朝だ{name}"),("","朝だ⟪1⟫",""))
        s=r"\V[1]先輩%s$heroさん[r]{{x}}{name} %02d %1$s %ls \wait <b>あ</b>\n"+"\r\n\t@wait time=500"
        masked, tokens=rt.protect(s)
        self.assertEqual(s,rt.restore(s,masked))
        rt.check_pair(s,s.replace("さん","先生"))
        for token in tokens:
            with self.assertRaises(ValueError):
                rt.check_pair(s,s.replace(token,""))
        for bad in ("⟪2⟫⟪1⟫","⟪1⟫⟪1⟫","⟪1⟫⟪2⟫[wait]","假"):
            self.assertRaises(ValueError,rt.restore,"[r]テスト[p]","译"+bad)

    def test_local_retranslate(self):
        self.translate(self.p)
        self.book.translate(request(self.book,self.p,lines=[2])[0])
        self.assertEqual([1,2,1],[r["version"] for r in self.book.view(self.p)["rows"]])
        self.assertTrue(self.book.view(self.p)["rows"][-1]["stale"])
        self.assertEqual([],self.book.history(self.a,2)["versions"])

    def test_keyed_small_model_protocol(self):
        lines=[dict(id=21,text="%sの%02d枚[r]"),dict(id=22,text="はい")]
        answer='{"21":{"zh":"⟪1⟫的⟪2⟫张"},"22":{"zh":"好"}}'
        self.assertEqual(rt.parse_answer(answer,lines)[0]["zh"],"%s的%02d张[r]")
        self.assertIn('"22":',rt.system_for("offline-light",[21,22]))
        self.assertRaises(ValueError,rt.parse_answer,answer.replace('"22"','"21"'),lines)

    def test_direct_upload(self):
        import base64,reading_api
        from types import SimpleNamespace
        service=SimpleNamespace(tools=self.root,data=self.root,get_game=lambda g:g)
        data=base64.b64encode("*s1\n朝[r]\n*s2\n夜[p]".encode("cp932")).decode()
        p=dict(game_id="x",filename="table.ks",upload=data)
        v=reading_api.dispatch(service,dict(p,action="preview"))
        self.assertEqual([x["text"] for x in v["rows"]],["朝[r]"])
        q=dict(p,action="import",route="共通",title="朝",stamp=v["stamp"])
        self.assertRaises(ValueError,reading_api.dispatch,service,dict(q,offset=1))
        self.assertEqual(reading_api.dispatch(service,q)["scene"],1)

    def test_future_translation_not_in_smaller_selection(self):
        self.translate(self.p)
        self.book.revise(dict(scene=self.p,line=1,version=1,zh="批末才知道",facts=MEM))
        for i in (1,2):
            ctx=request(self.book,self.p,lines=[i])[1]
            self.assertNotIn("批末才知道",rb.compact(ctx))
            self.assertNotIn("等人针",rb.compact(ctx))
        self.assertIn("批末才知道",rb.compact(request(self.book,self.a)[1]))

    def test_memory_relevance_across_long_chapter(self):
        self.book.revise(dict(scene=1,line=1,version=0,zh=FIX,facts=MEM))
        self.book.append("東","回想",parse_text("\n".join(["物語"*140]*12)))
        last=self.book.append("東","雨",parse_text(NEXT))["scene"]
        p,c=request(self.book,last,model="offline-light")
        self.assertIn("等人针",rb.compact(c["memory"]))
        self.assertLessEqual(len((rt.system_for(p["model"],p["lines"])+rb.compact(c)).encode()),6000)


if __name__=="__main__":
    unittest.main()
