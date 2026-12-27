"""Optional local companion. Run with pythonw gal_live_float.py PORT GAME_ID."""
from __future__ import annotations

import json
from queue import Empty, Queue
import re
import sys
from threading import Thread
import time
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Notice(Exception):
    pass


class Client:
    """Only the worker thread uses this client. The token stays in memory."""
    def __init__(self, port, game):
        if type(port) is not int or not 1 <= port <= 65535 or not game:
            raise ValueError("缺少有效的本机端口或作品。")
        self.base = f"http://127.0.0.1:{port}"
        self.game = game
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.token = None

    def request(self, route, data=None):
        if data is None:
            if route not in ("/api/session", "/api/jobs?compact=1"):
                raise ValueError("未知请求。")
            req = Request(self.base + route)
        else:
            if route not in ("/api/live", "/api/assist"):
                raise ValueError("未知请求。")
            if self.token is None:
                token = self.request("/api/session").get("token")
                if not isinstance(token, str) or not re.fullmatch(r"[-_a-zA-Z0-9]{1,256}", token):
                    raise Notice("请在工作台重新打开小窗。")
                self.token = token
            raw = json.dumps(dict(data, game_id=self.game), ensure_ascii=False).encode("utf-8")
            req = Request(self.base + route, data=raw,
                          headers={"Content-Type": "application/json", "X-Gal-Token": self.token})
        try:
            with self.opener.open(req, timeout=4) as reply:
                result = json.loads(reply.read(4 * 1024 * 1024))
        except HTTPError as exc:
            with exc:
                if exc.code == 403:
                    self.token = None  # Refresh on the next poll. Never replay an action.
                if exc.code in (400, 409, 422):
                    message = json.loads(exc.read(4096)).get("error")
                    if isinstance(message, str) and message:
                        raise Notice(message[:160]) from None
                raise Notice("工作台暂不可用，请检查本机服务。") from None
        if not isinstance(result, dict):
            raise Notice("无法读取工作台的回应。")
        return result

    def status(self):
        state = self.request("/api/live", {"action": "status"})
        rows = state.get("rows")
        if (not isinstance(rows, list) or (rows and not isinstance(state.get("session_id"), str))
                or any(not isinstance(r, dict) or not isinstance(r.get("text"), str)
                       or not isinstance(r.get("speaker", ""), str) or type(r.get("scene")) is not int
                       or type(r.get("line")) is not int for r in rows)):
            raise Notice("游玩记录格式异常，请更新工作台。")
        return state

    def ask(self, goal, target, word=""):
        session, scene, line, text = target
        if goal == "lookup":
            if not word or len(word) > 24 or word not in text:
                raise Notice("请先在日文里拖选一个短词。")
            return self.request("/api/live", dict(action=goal, session_id=session, scene=scene, line=line, word=word))
        if goal not in ("notes", "translation"):
            raise ValueError("未知阅读动作。")
        return self.request("/api/assist", dict(goal=goal, scene=scene, line=line))

    def progress(self, job_id, goal, target):
        jobs = self.request("/api/jobs?compact=1")["jobs"]
        job = next((j for j in jobs if j["id"] == job_id), None)
        if not job:
            raise Notice("任务已不在近期列表，请回工作台查看。")
        if job["status"] in ("queued", "running"):
            return None
        if job["status"] != "completed":
            raise Notice(job.get("message") or "本次处理未完成。")
        result = job.get("result") or {}
        if goal == "lookup" or any(key in result for key in ("zh", "note", "pun")):
            return result
        # Translation jobs store a receipt. Never resubmit assist to fetch it.
        state = self.status()
        row = next((r for r in state["rows"] if identity(state, r) == target), None)
        if row is None:
            raise Notice("已保存，请在精读页查看这句。")
        return row


def identity(state, row):
    return state["session_id"], row["scene"], row["line"], row["text"]


def answer(goal, result):
    if goal == "lookup":
        kana = result.get("reading")
        return result["word"] + (f"（{kana}）" if kana else "") + "   " + result["meaning"]
    prefix = "前文有修订，请复核。 " if result.get("stale") else ""
    if goal == "notes":
        return prefix + ("\n".join(v for v in (result.get("note"), result.get("pun")) if v) or "这句没有额外词注。")
    return prefix + (result.get("zh") or "译文暂不可见，请在精读页复核。")


class Cursor:
    """Pin by session and line, never by an index in the sliding 60-row window."""
    def __init__(self):
        self.state = {"rows": []}
        self.index = -1
        self.follow = True

    @property
    def target(self):
        if self.index >= 0:
            return identity(self.state, self.state["rows"][self.index])
        return None

    def update(self, state):
        old = self.target
        self.state = state
        if not self.follow and old:
            for i, row in enumerate(state["rows"]):
                if identity(state, row)[:3] == old[:3]:
                    self.index = i
                    return
        self.move(None)

    def move(self, step):
        size = len(self.state["rows"])
        self.follow = step is None
        self.index = size - 1 if self.follow else min(size - 1, max(0, self.index + step))


def worker(api, commands, results):
    """Status and job polls share one daemon thread. Tk never waits on HTTP."""
    next_poll = 0
    while True:
        try:
            command = commands.get(timeout=max(0, next_poll - time.monotonic()))
            if command is None:
                return
        except Empty:
            command = ("status", None, ())
            next_poll = time.monotonic() + 1.2
        operation, key, args = command
        try:
            data = getattr(api, operation)(*args)
            results.put((operation, key, data, ""))
        except Notice as exc:
            results.put((operation, key, None, str(exc)))
        except Exception:
            results.put((operation, key, None, "未能连接工作台，请检查本机服务。"))


class Window:
    def __init__(self, root, api):
        import tkinter as tk
        self.root = root
        self.cursor = Cursor()
        self.displayed = self.pending = None
        self.commands, self.results = Queue(), Queue()
        paper, ink, teal = "#f7f6f1", "#202d39", "#116960"
        root.title("随玩阅读 · Gal")
        root.configure(bg=paper)
        root.minsize(440, 210)
        # Let the window manager handle drag, resizing, minimize and close.
        # Set once, without any periodic focus, raise or activation calls.
        root.attributes("-topmost", True)
        root.protocol("WM_DELETE_WINDOW", self.close)
        ui = ("Microsoft YaHei UI", 10)
        top = tk.Frame(root, bg=paper)
        top.pack(fill="x", padx=12, pady=(9, 3))
        self.info = tk.Label(top, text="连接工作台…", font=ui, bg=paper, fg=teal, anchor="w")
        navigation = tk.Frame(top, bg=paper)
        navigation.pack(side="right")
        self.info.pack(side="left", expand=True, fill="x")

        def button(parent, title, action, dark=False):
            widget = tk.Button(parent, text=title, command=action, font=ui, relief="flat", bd=0,
                               padx=10, pady=4, bg=teal if dark else "#e4eae7", fg="white" if dark else ink,
                               activebackground="#cee3db", activeforeground=ink, cursor="hand2")
            widget.pack(side="left", padx=2)
            return widget

        self.prev = button(navigation, "上一句", lambda: self.move(-1))
        self.next = button(navigation, "下一句", lambda: self.move(1))
        self.follow = button(navigation, "跟随", lambda: self.move(None), True)
        self.ja = tk.Text(root, height=3, width=32, wrap="char", font=("Yu Gothic UI", 15),
                          padx=14, pady=6, fg=ink, bg=paper, selectbackground=teal, selectforeground="white",
                          exportselection=False, relief="flat", state="disabled", takefocus=False)
        self.ja.pack(fill="both", expand=True)
        self.ja.bind("<ButtonPress-1>", lambda _: self.move(0))
        tools = tk.Frame(root, bg=paper)
        tools.pack(fill="x", padx=12, pady=(3, 7))
        self.actions = [button(tools, title, lambda g=goal: self.ask(g), goal == "lookup")
                        for title, goal in (("查选词", "lookup"), ("词注", "notes"), ("译文", "translation"))]
        button(tools, "收起", self.clear)
        self.detail = tk.Text(root, height=2, width=32, wrap="char", font=("Microsoft YaHei UI", 11),
                              bg="#e8efea", fg=ink, bd=0, padx=14, pady=8, exportselection=False,
                              takefocus=False, state="disabled")
        self.detail.pack(fill="both", expand=True)
        for box in (self.ja, self.detail):
            for event in ("<<Copy>>", "<<Paste>>", "<<Cut>>", "<<PasteSelection>>"):
                box.bind(event, lambda _: "break")
        root.bind("<Alt-Left>", lambda _: self.move(-1))
        root.bind("<Alt-Right>", lambda _: self.move(1))
        root.bind("<Escape>", lambda _: self.move(None))
        self.clear()
        Thread(target=worker, args=(api, self.commands, self.results), daemon=True).start()
        root.after(80, self.tick)

    @staticmethod
    def show(box, text):
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box.configure(state="disabled")

    def clear(self):
        self.pending = None
        hint = "中文识别 · 按 Esc 回到当前句" if self.cursor.state.get("ocr_language")=="zh" else "拖选日文查词 · 按 Esc 回到当前句"
        if self.cursor.follow and self.cursor.state.get("rewind_notice"):
            hint = "疑似读档，已另开记录 · 在随玩页回顾旧路线"
        self.show(self.detail, hint)
        self.buttons()

    def buttons(self):
        c = self.cursor
        self.prev.configure(state="normal" if c.index > 0 else "disabled")
        self.next.configure(state="normal" if 0 <= c.index < len(c.state["rows"]) - 1 else "disabled")
        self.follow.configure(text="跟随中" if c.follow else "跟随")
        for btn in self.actions:
            btn.configure(state="normal" if c.target and self.pending is None and c.state.get("ocr_language")!="zh" else "disabled")

    def move(self, step):
        self.cursor.move(step)
        if step is None:
            self.clear()
        self.render()

    def render(self):
        c = self.cursor
        if c.target != self.displayed:
            self.displayed = c.target
            self.clear()
            self.show(self.ja, c.target[-1] if c.target else "")
        if c.target:
            if not c.follow or not c.state.get("running"):
                status = "回顾"
            elif c.state.get("paused") or not c.state.get("enabled", True):
                status = "已暂停"
            else:
                status = "随玩中"
            speaker = c.state["rows"][c.index].get("speaker", "")[:12]
            self.info.configure(text=f"{status}   {c.index+1}/{len(c.state['rows'])}   {speaker}")
        else:
            self.info.configure(text="等待读取原文")
            self.show(self.ja, c.state.get("message") or "请在工作台开启随玩阅读。")
        hint=c.state.get("choice_hint")
        if hint and c.follow and c.state.get("running"):
            label="游戏中点选" if hint.get("watching") else "待补选"
            self.info.configure(text=f"{label} · {hint['label']} · {hint['count']} 项")
        receipt=c.state.get("route_notice")
        if receipt and c.follow and c.state.get("running"):
            label=receipt.get("confidence") or "路线图已记"
            self.info.configure(text=f"{label} · 第 {receipt['index']+1} 项")
        self.buttons()

    def ask(self, goal):
        if self.pending or not self.displayed or self.cursor.state.get("ocr_language")=="zh":
            return
        self.move(0)
        word = self.ja.get("sel.first", "sel.last").strip() if self.ja.tag_ranges("sel") else ""
        key = self.pending = object()
        self.goal = goal
        self.show(self.detail, "本机处理中…")
        self.buttons()
        self.commands.put(("ask", key, (goal, self.displayed, word)))

    def tick(self):
        while not self.results.empty():
            operation, key, reply, error = self.results.get_nowait()
            if operation == "status":
                if error:
                    self.info.configure(text=error[:23])
                else:
                    self.cursor.update(reply)
                    self.render()
            elif key is self.pending:
                if not error and (reply is None or reply.get("job")):
                    if reply is not None:
                        self.job = reply["job"]["id"]
                    self.root.after(1100, lambda k=key: self.poll(k))
                else:
                    self.pending = None
                    try:
                        value = error or answer(self.goal, reply)
                    except (KeyError, TypeError):
                        value = "本次未取得有效内容。"
                    self.show(self.detail, value)
                    self.buttons()
        self.root.after(90, self.tick)

    def poll(self, key):
        if self.pending is key:
            self.commands.put(("progress", key, (self.job, self.goal, self.displayed)))

    def close(self):
        self.commands.put(None)
        self.root.destroy()


if __name__ == "__main__":
    import tkinter as tk
    if len(sys.argv) != 3 or not sys.argv[1].isascii() or not sys.argv[1].isdigit():
        raise SystemExit(2)
    client = Client(int(sys.argv[1]), sys.argv[2])
    window = tk.Tk()
    Window(window, client)
    window.mainloop()
