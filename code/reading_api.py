"""Single local action surface; no file paths or shell commands from a reader."""
from pathlib import Path
import os
import re

from reading_book import Book, COMMON, preview, public_sources
import reading_jobs


def dispatch(service, p):
    op = p.get("action")
    if op == "sources":
        return {"sources":[dict(id=k,label=v["label"],kind=v["kind"]) for k,v in public_sources(service.tools).items()]}
    if op == "preview":
        return preview(service.tools,p)
    game = p.get("game_id")
    service.get_game(game)
    import gal_storage
    book = Book(gal_storage.reading(service.data.parent) / "books", game)
    if op == "catalog":
        return book.catalog(p.get("route",COMMON))
    if op == "import":
        data = preview(service.tools,p)
        if p.get("stamp") != data["stamp"]:
            raise ValueError("来源发生变化，请重新预览。")
        rows = data["rows"]
        start, end = p.get("start",1), p.get("end",len(rows))
        if type(start) != int or type(end) != int or not 1 <= start <= end <= len(rows):
            raise ValueError("请在预览范围内选择连续的原文。")
        return book.append(p["route"],p["title"],rows[start-1:end],data["source"],p.get("fork"))
    if op == "view":
        return book.view(p["scene"],p.get("through"))
    if op == "history":
        return book.history(p["scene"],p["line"])
    if op == "revise":
        return book.revise(p)
    if op == "context":
        return book.translate(p, preview_only=True)
    if op == "translate":
        return reading_jobs.translate_now(service, book, p)
    if op == "translate_job":
        return reading_jobs.submit(service, book, p)
    if op == "check":
        rows,issues = book.review(p["scene"],p.get("whole") is True)
        return dict(issues=issues,count=len(rows))
    if op == "export":
        return book.export(p)
    if op == "show_export":
        name = p["file"]
        if not re.fullmatch(r"scene-[0-9]+-[0-9a-f]{12}\.(?:txt|tsv|jsonl|tmx)",name):
            raise ValueError("无效的导出文件名。")
        path = (book.base/"exports"/name).resolve()
        if not path.is_file() or path.parent != book.base.resolve()/"exports":
            raise ValueError("导出文件已移动。")
        os.startfile(str(path.parent))
        return {"ok":True}
    raise ValueError("未知阅读动作。")
