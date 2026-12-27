"""Interpret game-file metadata without opening files or consulting the registry."""
from __future__ import annotations

from collections import defaultdict
import re

MAX_SCRIPT = 2 * 1024**2
_PLAIN = {".ks": "KAG", ".rpy": "Ren'Py", ".ass": "ASS", ".ssa": "SSA",
          ".srt": "SRT", ".vtt": "WebVTT", ".tsv": "TSV", ".csv": "CSV", ".jsonl": "JSONL"}
_MARKERS = set("""unityplayer.dll gameassembly.dll globalgamemanagers game.ini
gameexe.ini startup.tjs seen.txt pal.dll bgi.gdb bgi.hvl yspng.dll
rpg_core.js rmmz_core.js system.json nw.dll tyrano.js alicestart.ini
iarsys64.dll rio.ini live.dll gurugurusmf4.dll""".split())
_LABELS = {
    ".paz": "PAZ 资源包", ".wolf": "WOLF 数据包", ".wolf1": "WOLF 数据包",
    ".mps": "地图数据", ".hcb": "FVP 编译脚本", ".nsa": "NScripter 资源包",
    ".rpa": "Ren’Py 资源包", ".rpyc": "Ren’Py 编译脚本", ".rld": "ExHIBIT 脚本候选",
    ".xp3": "吉里吉里封包", ".pfs": "Artemis 封包候选", ".ypf": "YU-RIS 封包",
    ".cpz": "CMVS 资源包", ".int": "INT 资源候选", ".pak": "PAK 封包候选",
    ".arc": "ARC 封包候选", ".pac": "PAC 封包候选", ".pck": "PCK 封包候选",
    ".cpk": "CRI 容器候选", ".dbs": "Siglus 数据表", ".g00": "Key 图像",
    ".dat": "数据文件", ".bin": "二进制数据", ".tjs": "TJS 脚本",
    ".assets": "Unity 资源候选", ".ain": "AliceSoft 编译脚本",
    ".dll": "组件", ".exe": "程序", ".js": "脚本组件", ".ini": "配置",
}
_RPG = re.compile(r"(?:map\d{3,5}|commonevents)\.json")
_NS = re.compile(r"\d{1,3}\.txt")


def format_for(path: str) -> str:
    path = path.replace("\\", "/").casefold()
    if any(part.startswith(".") or part in {"tools", "tool", "backup", "backups", "savedata",
            "saves", "save", "patch", "patches", "crack", "logs", "userconfig", "config",
            "node_modules", "lib", "runtime", "renpy"} for part in path.split("/")[:-1]):
        return ""
    name = path.rsplit("/", 1)[-1]
    if _RPG.fullmatch(name) and path.rsplit("/", 2)[-2:-1] == ["data"]:
        return "RPG Maker MV/MZ"
    if _NS.fullmatch(name):
        return "NScripter"
    return _PLAIN.get("." + name.rsplit(".", 1)[-1], "")


def relevant(name: str) -> bool:
    name = name.casefold()
    ext = "." + name.rsplit(".", 1)[-1]
    return bool(name in _MARKERS or ext in _PLAIN or _NS.fullmatch(name)
                or _RPG.fullmatch(name) or ext in _LABELS and ext not in
                {".dll", ".exe", ".js", ".ini", ".g00", ".dbs", ".dat", ".bin", ".tjs"})


def _engines(files):
    names = {}
    kinds = defaultdict(list)
    for item in files:
        path = item["path"].replace("\\", "/")
        key = path.rsplit("/", 1)[-1].casefold()
        names.setdefault(key, path)
        kinds[key.rsplit(".", 1)[-1]].append(key)
    found = []

    def add(name, keys, advice="", level="high"):
        if keys and all(k in names for k in keys):
            found.append(dict(name=name, confidence=level, evidence=[names[k] for k in keys[:3]],
                              advice=advice or "目前可用随玩阅读记录屏上对白，暂不直接读取此类封包。"))

    def exe(prefix):
        return [k for k in kinds["exe"] if k.startswith(prefix)][:1]

    add("SiglusEngine", exe("siglusengine") or ["gameexe.dat", "scene.pck"],
        "可查看独立 G00 图片。要读对白，可以先用随玩阅读。")
    add("Unity", ["unityplayer.dll"] if "unityplayer.dll" in names else ["gameassembly.dll", "globalgamemanagers"])
    add("RealLive", exe("reallive") or ["seen.txt", "gameexe.ini"], "Seen.txt 通常是编译脚本。独立 G00 可直接看图。")
    if "tyrano.js" in names:
        add("TyranoScript", ["tyrano.js"], "可按标签分段预览独立的 KS 明文。")
    else:
        add("KiriKiri/KAG", kinds["xp3"][:1] or ["startup.tjs"], "可以查看文件清单，或直接选 KS 明文读一段。")
    for edition, core in (("MV", "rpg_core.js"), ("MZ", "rmmz_core.js")):
        add("RPG Maker " + edition, [core], "选 data 下的 Map 编号或 CommonEvents 文件，按事件、页和分支查看对白。")
    if "nw.dll" in names and not any(k in names for k in ("rpg_core.js", "rmmz_core.js", "tyrano.js")):
        add("NW.js 运行环境", ["nw.dll"], "未见 RPG Maker 核心文件，仅能确认运行环境。", "possible")
    wolf = kinds["wolf"] or kinds["wolf1"] or kinds["mps"]
    if wolf:
        add("WOLF RPG Editor", [wolf[0], "game.ini"])
    add("PAL / PAC", ["pal.dll", "bk.pac", "voice.pac"])
    add("PAZ / minori", ["scr.paz", "bg.paz", "sys.paz"])
    exhibit = [k for k in kinds["exe"] if re.fullmatch(r"exhibit(?:[_-].+)?\.exe", k)]
    if exhibit:
        add("ExHIBIT", exhibit[:1] + kinds["rld"][:1])
    add("Majiro", ["scenario.arc", "fastdata.arc", "stream.arc", "data1.arc"],
        "可用随玩阅读跟读原文。读档时请等确认框显示完整。")
    add("BGI/Ethornell", ["bgi.gdb"] if "bgi.gdb" in names else ["sysprg.arc", "sysgrp.arc", "bgi.hvl"])
    add("CatSystem2", ["kcs.int", "fes.int", "config.int"])
    add("YU-RIS", kinds["ypf"][:1] or ["yscfg.dat", "yssfs.dat"])
    add("CMVS", exe("cmvs32") or exe("cmvs64"))
    add("Ren'Py", (kinds["rpyc"] or kinds["rpa"] or kinds["rpy"])[:1], "独立 .rpy 可选择预览。编译脚本或 RPA 包请用随玩阅读。")
    add("NScripter/ONScripter", ["nscript.dat"] if "nscript.dat" in names else ["arc.nsa", "0.txt"],
        "可选数字编号的明文脚本。nscript.dat 和 NSA 封包不直接读取。")
    if kinds["hcb"]:
        add("FVP/FAVORITE", kinds["hcb"][:1] + (exe("fvploader") or ["se_sys.bin"]))
    if kinds["pfs"]:
        add("Artemis/PFS-based", kinds["pfs"][:1], level="possible")
    add("AliceSoft System", ["alicestart.ini"])
    add("PAK 资源组", ["script.pak", "param.pak", "sysse.pak"],
        "脚本、参数和音效分别打包。仅凭这组名称无法确定引擎。", "possible")
    if not found:
        for ext in ("arc", "pac", "pak", "nsa", "paz", "int", "cpk"):
            if kinds[ext]:
                add(ext.upper() + " 资源", kinds[ext][:2], "扩展名可能由多个引擎共用，可先用随玩阅读。", "possible")
                break
    return found


def high_confidence(files) -> str:
    strong = [e["name"] for e in _engines(files) if e["confidence"] == "high"]
    return strong[0] if len(strong) == 1 else ""


def analyze(files, registered="", truncated=False):
    engines = _engines(files)
    strong = [e["name"] for e in engines if e["confidence"] == "high"]
    scripts, formats = [], {}
    for item in files:
        path, size = item["path"], item.get("size", 0)
        ext = "." + path.rsplit(".", 1)[-1].casefold()
        candidate = format_for(path)
        if not candidate and ext not in _LABELS and ext not in {".txt", ".json"}:
            continue
        row = formats.setdefault(ext, dict(ext=ext, count=0, bytes=0,
            label=_LABELS.get(ext, _PLAIN.get(ext, "数据文件")), mode={
                ".xp3": "查看包目录", ".g00": "看图", ".dbs": "可选工具导出"}.get(ext, "仅识别")))
        row["bytes"] += size
        row["count"] += 1
        if candidate and 0 < size <= MAX_SCRIPT:
            scripts.append(dict(path=path, format=candidate, size=size))
            row["mode"] = "有明文候选"
    note = "按文件名推断，未打开文件。"
    if len(strong) > 1:
        note += "存在多组引擎标记，请按实际文件选择。"
    if truncated:
        note += "清单未列全，可能遗漏脚本。"
    return dict(registered=registered, engines=engines, identified=strong[0] if len(strong) == 1 else "",
                formats=sorted(formats.values(), key=lambda x: -x["count"]), scripts=scripts, note=note)
