"""One Gal request per UTF-8 stdin document. No arbitrary URLs or CLI flags."""
from __future__ import annotations

import http.client
import json
from pathlib import PureWindowsPath
import re
import sys
from urllib.parse import urlencode


OPS = {"status", "search", "tools", "files", "task", "jobs", "reading", "protection", "assist", "backup", "live", "routes"}
LIVE = ("status", "current", "recent", "lookup")
READING = {"sources", "preview", "catalog", "import", "view", "history",
           "revise", "context", "translate", "translate_job", "check", "export"}
# New UI tools stay UI-only until their parameter and side-effect contracts
# are reviewed here. In particular, no external viewer or arbitrary plugin.
TASKS = {"index_refresh", "index_rebuild", "inventory", "analysis_snapshot",
         "g00_inspect", "g00_decode", "kirikiri_inspect"}
MAX_REQUEST = 1024**2
_HIDDEN = {"token", "control", "x-gal-token", "x-wb-control", "api_key", "authorization"}


class ClientError(RuntimeError):
    pass


def _clean(value, token=""):
    if isinstance(value, dict):
        return {k: _clean(v, token) for k, v in value.items() if k.casefold() not in _HIDDEN}
    if isinstance(value, list):
        return [_clean(v, token) for v in value]
    if isinstance(value, str) and token:
        return value.replace(token, "[已隐藏]")
    return value


def _port(url):
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9]\d{0,4})/", str(url), flags=re.ASCII)
    if not match or int(match[1]) > 65535:
        raise ClientError("拒绝非 Gal 本机地址。")
    return int(match[1])


def _http(port, path, body=None, token="", timeout=15):
    # Direct connection bypasses environment proxies and never follows Location.
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
        if len(data) > MAX_REQUEST:
            raise ClientError("请求超过 1 MiB，请拆分。")
        if not token:
            raise ClientError("缺少本机工作台验证信息。")
        headers = {"Content-Type": "application/json", "X-Gal-Token": token}
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET" if body is None else "POST", path, body=data, headers=headers)
        reply = conn.getresponse()
        if 300 <= reply.status < 400:
            raise ClientError("拒绝本机服务重定向。")
        if reply.status not in (200, 400, 409, 413):
            raise ClientError(f"本机工作台返回 HTTP {reply.status}。")
        result = json.loads(reply.read())
        if not isinstance(result, dict):
            raise ClientError("工作台响应格式无效。")
        if reply.status != 200:
            message = str(result.get("error", "工作台拒绝了操作。")) if token else "工作台读取失败。"
            raise ClientError(_clean(message, token)[:600])
        return result
    finally:
        conn.close()


def _health(url):
    if not url.endswith("/api/health"):
        raise ClientError("拒绝非健康探测路径。")
    return _http(_port(url.removesuffix("api/health")), "/api/health", timeout=5)


def _runtime():
    import gal_app
    # In this one-shot process the launcher's health probe must also avoid
    # redirects/proxies. Keep the existing PID, tools and workspace checks.
    original = gal_app.request_json
    try:
        gal_app.request_json = _health
        return gal_app.active_runtime() or gal_app.open_app(no_window=True)
    finally:
        gal_app.request_json = original


def _select(row, fields):
    return {key: row[key] for key in fields.split() if key in row}


def _job(row):
    out = _select(row, "id game_id kind title status started finished message model scene lines")
    if isinstance(row.get("result"), dict):
        out["result"] = _select(row["result"], "report run scene lines model seconds usage omitted count bytes folder file word reading meaning")
    return out


def _search(state, query):
    value = str(query.get("query", "")).strip().casefold()
    limit = query.get("limit", 20)
    if type(limit) is not int or not 1 <= limit <= 250:
        raise ClientError("limit 应为 1 到 250。")
    fields = "id title display_name shelf_title aliases brand company maker engine"
    games = []
    for g in state["games"]:
        edition, vn = g.get("edition") or {}, g.get("vndb") or {}
        if g.get("deleted") and query.get("hidden") is not True:
            continue
        if not value and edition.get("folded") and query.get("all_editions") is not True:
            continue
        if re.fullmatch("v[1-9][0-9]*", value):
            if value != vn.get("id"):
                continue
        elif value not in " ".join(map(str, [*_select(g, fields + " path").values(),
                *_select(vn, "title alttitle titles aliases developers").values()])).casefold():
            continue
        row = _select(g, fields + " available")
        if vn:
            row["vndb_id"] = vn["id"]
        if edition:
            row["edition"] = _select(edition,"role folded parent trials")
        games.append(row)
    return {"count": len(games), "games": games[:limit]}


def _task(body, tools):
    tool = next((t for t in tools if t["id"] == body["action"]), None)
    if not tool or tool["id"] not in TASKS:
        raise ClientError("此工具不在 Gal CLI 可用范围内。")
    fields = {f["name"] for f in tool["fields"]}
    if set(body) - fields - {"action", "game_id"}:
        raise ClientError("含有工具未声明的参数。")
    for key in ("bucket", "source"):
        if key in body:
            value = body[key]
            if not isinstance(value, str):
                raise ClientError("请使用相对路径。")
            path = PureWindowsPath(value.strip())
            if path.anchor or ":" in value or ".." in path.parts or "\0" in value:
                raise ClientError("资源路径必须在选中目录内。")
    return body


def execute(request):
    if not isinstance(request, dict) or request.get("op") not in OPS:
        raise ClientError("op 请指定 status、search、tools、files、task、jobs、protection、assist、backup、live、routes 或 reading。")
    body = dict(request)
    op = body.pop("op")
    action = body.get("action")
    if op == "reading" and action not in READING:
        raise ClientError("不支持该阅读动作。")
    if op == "task" and action not in TASKS:
        raise ClientError("不支持该资源工具。")
    if op == "reading" and action in ("translate", "translate_job"):
        if not re.fullmatch("[0-9a-f]{64}", str(body.get("stamp", ""))) or not body.get("model"):
            raise ClientError("请先用 context 取得当前选段的 stamp，再明确选择模型。")
    runtime = _runtime()
    port = _port(runtime["url"])
    if op == "jobs":
        rows = _http(port, "/api/jobs")["jobs"]
        return {"jobs": [_job(r) for r in rows if (r.get("kind") in {"tool", "translation", "picture", "backup"}
                         or (r.get("kind")=="lookup" and r.get("id")==body.get("id")))
                         and ("id" not in body or r["id"] == body["id"])]}
    if op == "files":
        if not isinstance(body.get("game_id"), str) or not body["game_id"]:
            raise ClientError("需要 game_id。")
        return _clean(_http(port, "/api/games/files?" + urlencode({"id": body["game_id"]})))

    state = _http(port, "/api/state" if op in ("status", "search") else "/api/session", timeout=45)
    token = state["token"]
    if not isinstance(token, str) or not token or not token.isascii() or not token.isprintable():
        raise ClientError("请检查 Gal 服务版本。")

    def reading(payload):
        return _http(port, "/api/reading", payload, token, timeout=270 if payload["action"] == "translate" else 30)

    if op == "status":
        result = dict(app=runtime["app"], pid=runtime["pid"], stats=state["stats"])
    elif op == "routes":
        if action not in ("status","current","path","add","choose","edit"):
            raise ClientError("请选择 status、current、path、add、choose 或 edit。")
        writing=action in ("add","choose","edit")
        if writing and body.pop("confirmed",False) is not True:
            raise ClientError("请确认要记录的内容。")
        payload=body if writing else dict(game_id=body.get("game_id"),action="map")
        reply=_http(port,"/api/routes",payload,token)
        result=dict(current=reply["current"],version=reply["version"],count=len(reply["nodes"]),pending=len(reply["pending"]))
        if action in ("current","path"):
            nodes={node["id"]:node for node in reply["nodes"]}
            result["path"]=[dict(_select(nodes[s["id"]],"id title kind options save assessment signals"),index=s["index"])
                            for s in reply["path"][-(1 if action=="current" else 60):]]
    elif op == "live":
        if action not in LIVE:
            raise ClientError("请指定 status、current、recent 或 lookup。")
        if action == "lookup":
            reply = _http(port, "/api/live", body, token)
            result = {"job": _job(reply["job"])}
        else:
            limit = body.pop("limit", 10)
            if type(limit) is not int or not 1 <= limit <= 60:
                raise ClientError("请指定 1 到 60 句。")
            reply = _http(port, "/api/live", dict(body,action="status"), token)
            rows = reply.pop("rows")
            if action != "status":
                # An ended game's newest nonempty session can be a different route.
                if not reply.get("running") and not body.get("session_id"):
                    rows = []
                reply["rows"] = [_select(row,"scene line speaker text pos route title")
                                  for row in rows[-(limit if action=="recent" else 1):]]
            result = reply
    elif op in ("assist", "backup"):
        reply = _http(port, "/api/" + op, body, token, timeout=25)
        result = {"job": _job(reply["job"])} if "job" in reply else reply
    elif op == "protection":
        result = _http(port, "/api/protection", {}, token, timeout=25)
    elif op == "search":
        result = _search(state, body)
    elif op == "tools":
        result = {"tools": [dict(t, cli_available=t["id"] in TASKS) for t in state["tools"]],
                  "reading": sorted(READING), "live": list(LIVE),
                  "routes":["status","current","path","add","choose","edit"]}
    elif op == "task":
        reply = _http(port, "/api/tasks", _task(body, state["tools"]), token)
        result = {"job": _job(reply["job"])}
    else:
        if action in ("translate", "translate_job"):
            options = reading({"action": "catalog", "game_id": body.get("game_id")})["models"]
            selected = next((m for m in options if m["id"] == body["model"]), None)
            if not selected:
                raise ClientError("模型不在本工作台的可选目录。")
            if selected.get("local") is not True and body.get("allow_cloud") is not True:
                raise ClientError("本次会发送选段和上下文到云端，需取得用户对本次发送的明确授权。")
        result = reading(body)
    return _clean(result, token)


def main():
    try:
        raw = sys.stdin.buffer.read(MAX_REQUEST + 1)
        if len(raw) > MAX_REQUEST:
            raise ClientError("请求超过 1 MiB，请拆分。")
        value = execute(json.loads(raw.decode("utf-8-sig")))
        status = 0
    except ClientError as exc:
        value, status = {"error": str(exc)}, 1
    except (OSError, http.client.HTTPException):
        value, status = {"error": "本机连接中断或超时。请核对状态与历史，未自动重试。"}, 1
    except Exception:
        value, status = {"error": "请检查 UTF-8 JSON 操作、参数及 Gal 服务版本。"}, 1
    sys.stdout.buffer.write((json.dumps(value, ensure_ascii=False) + "\n").encode())
    return status


if __name__ == "__main__":
    raise SystemExit(main())
