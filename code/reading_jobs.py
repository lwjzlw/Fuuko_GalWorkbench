"""Non-blocking reading requests over the desktop's existing job lifecycle.

Only numeric locators, opaque IDs, configured model names and counters are
persisted with the job. The book is the single owner of the translated prose.
"""
from __future__ import annotations

import copy
import math
import re
from threading import RLock

from reading_book import digest
from reading_models import ModelError


_BUSY = "已有翻译或查词在处理，请稍后再试。"
_COUNTERS = ("input_tokens", "output_tokens", "cache_read_tokens", "uncached_input_tokens")
_COMPAT_LOCK = RLock()


def _busy(service):
    return (getattr(service, "_reading_sync", False)
            or any(j.get("kind") in ("translation","lookup") and j.get("status") in ("queued", "running")
                   for j in getattr(service, "jobs", ())))


def submit_lookup(service, game, text, word):
    import gal_live_book
    def run(job):
        try:
            return gal_live_book.lookup(text,word)
        except ModelError as error:
            raise ValueError(_failure(error)) from None
        except ValueError:
            raise ValueError("请在本句内选择不含标点的短词。若仍无法查到，请换一个词。") from None
        except Exception:
            raise ValueError("本机查词未完成。") from None
    with service.lock:
        if _busy(service):
            raise ValueError(_BUSY)
        return service.queue("查词 · 本机",run,kind="lookup",game_id=game)


def translate_now(service, book, request):
    """Keep the synchronous API/CLI reply while sharing admission with the UI."""
    lock = getattr(service, "lock", _COMPAT_LOCK)
    with lock:
        if _busy(service):
            raise ValueError(_BUSY)
        service._reading_sync = True
    try:
        return book.translate(request)
    except ValueError:
        raise
    except Exception as error:
        raise ValueError(_failure(error)) from None
    finally:
        with lock:
            service._reading_sync = False


def _receipt(reply, request):
    usage = reply.get("usage")
    counts = {}
    for key in _COUNTERS:
        value = usage.get(key) if isinstance(usage, dict) else None
        counts[key] = value if type(value) is int and value >= 0 else None
    seconds = reply.get("seconds")
    if type(seconds) not in (float, int) or not math.isfinite(seconds) or seconds < 0:
        seconds = None
    return dict(run=reply["run"], scene=request["scene"], lines=request["lines"],
                model=request["model"], seconds=seconds, usage=counts, omitted=reply["omitted"])


def _failure(error):
    # Workbench.queue persists str(exception). Never pass through free text,
    # including unexpected provider or database exception strings.
    if isinstance(error, ModelError):
        if "local_model.json" in str(error):
            return "请检查本机模型服务与 resources/local_model.json，配置示例见 docs/MODELS.md。"
        if "超时" in str(error):
            return "等待模型超时，上游可能仍在处理。未自动重试，请核对后再提交。"
        if "网关已暂停" in str(error):
            return "本机网关已暂停或引擎忙，可选本机单次处理短句。"
        if "单次任务" in str(error):
            return "本机单次任务未完成，请检查显卡占用或缩小选段。"
        return "模型调用未完成，请检查模型来源与选段。未自动重试。"
    if isinstance(error, ValueError):
        if hasattr(error, "receipt"):
            return "译文结构或控制符校验未通过，未写入。请缩小选段后重新预览。"
        return "选段或上下文已变化，未覆盖已有校订。请重新预览。"
    return "翻译任务未完成，请先核对阅读记录。未自动重试。"


def submit(service, book, p):
    # Discard any other client fields. Neither prompts nor prior text supplied
    # by a caller may substitute for the authorized database snapshot.
    request = {k: copy.deepcopy(p[k]) for k in ("scene", "lines", "model", "stamp")}
    request.update(allow_cloud=p.get("allow_cloud") is True,
                   replace_reviewed=p.get("replace_reviewed") is True)
    game = p["game_id"]
    # An HTTP replay carries the same id. A fresh preview gets a new id so a
    # crash before the worker even claimed its stamp cannot strand the user.
    request_id = p.get("request_id")
    if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
        raise ValueError("缺少有效的翻译任务编号，请重新预览。")
    key = digest([game, request, request_id])

    def run(job):
        try:
            # A fresh read and transactional claim happen immediately before
            # inference, not when the browser requested its preview.
            return _receipt(book.translate(request), request)
        except Exception as error:
            raise ValueError(_failure(error)) from None

    # The desktop RLock also protects queue() and transitions to terminal
    # states. A replay returns the existing job even after a lost HTTP reply.
    with service.lock:
        for job in reversed(service.jobs):
            if job.get("kind") == "translation" and job.get("translation_id") == key:
                return {"job": copy.deepcopy(job), "reused": True}
        if _busy(service):
            raise ValueError(_BUSY)
        model = book.check_translation(request)
        lines = request["lines"]
        result = service.queue(
            f"日语阅读 · {model['label']} · {len(lines)} 句", run,
            kind="translation", game_id=game,
            metadata=dict(scene=request["scene"], lines=lines, model=model["id"], translation_id=key))
        return {**result, "reused": False}
