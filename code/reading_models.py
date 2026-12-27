"""One structured Gal translation via explicit loopback, LocalLLM or ModelWorkbench.

No agents, tools, MW history, model discovery over the network or fallback.
The private subprocess isolates MW's application-wide registry from Gal and
enforces a total deadline, including local startup and blocked network reads.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import http.client
import json
import stat
import os
from pathlib import Path
import re
import subprocess
import sys
import time


_ROOT = Path(__file__).resolve().parents[1]
_LOCAL_SETTINGS = _ROOT / 'resources' / 'local_model.json'
_OFFLINE_SCRIPT = _ROOT.parent / 'LocalLLM' / 'scripts' / 'text_task.py'
_REPLY_LIMIT = 1_048_576
MAX_CHARS = 12_000
MAX_TOKENS = 2_048
_MUTEX = r'Local\Fuuko.GalWorkbench.Reading'


@dataclass(frozen=True)
class _Model:
    label: str
    name: str
    url: str
    local: bool = False


_LOOPBACK = 'http://127.0.0.1:18081/v1'
_OFFLINE = _Model('本机单次 · 自备模型', 'light', '', True)
_MODELS = {
    'local-fast': _Model('模型工作台 · 本机 fast', 'fast', _LOOPBACK, True),
    'local-daily': _Model('模型工作台 · 本机 daily', 'daily', _LOOPBACK, True),
    'deepseek-flash': _Model('云端 · DeepSeek Flash', 'deepseek-flash', 'https://api.deepseek.com/v1'),
    'qwen-flash': _Model('云端 · 千问 Flash（百炼北京）', 'qwen-flash',
                         'https://dashscope.aliyuncs.com/compatible-mode/v1'),
}
_CHOICES = {'offline-light': _OFFLINE, **_MODELS}


def options() -> list[dict]:
    """Supported choices. Merely opening the reader never starts a model."""
    return [dict(id=key, label=m.label, local=m.local, requested_model=m.name)
            for key, m in _CHOICES.items()]


class ModelError(ValueError):
    """Contains only a short locally authored diagnostic safe to show in Gal."""


def _validate(model, system, user):
    if not isinstance(model, str) or model not in _CHOICES:
        raise ModelError('请选择日语阅读支持的模型。')
    if not all(isinstance(x, str) and x.strip() for x in (system, user)):
        raise ModelError('翻译提示或文本为空。')
    if model == 'offline-light':
        # Match LocalLLM's UTF-8 limit after its template delimiter escaping.
        size = sum(len(x.replace('<|', '＜|').encode('utf-8')) for x in (system, user))
        if size > 6000:
            raise ModelError(f'本机单次最多 6000 字节（UTF-8），提示、记忆与选段合计 {size} 字节，请缩小选段。')
    elif len(system) + len(user) > MAX_CHARS:
        raise ModelError('当前原文和记忆超过 12000 字，请缩小选段或精简上下文。')
    return _CHOICES[model]


def _select(spec, sources):
    # Bind only direct sources, never a relay, CLI or an arbitrary host from a
    # game, imported document or caller. Reject ambiguous billing accounts.
    matches = [p for p in sources
               if p['base_url'] == spec.url and p['protocol'] == 'chat_completions'
               and p['auth']['mode'] == 'bearer' and not p.get('api_source_id')
               and (not spec.local or (p['id'] == 'local_llm' and p['vendor'] == 'local'))
               and any(m['id'] == spec.name for m in p['models'])]
    if not matches:
        raise ModelError('模型工作台中未找到匹配的直连来源，请检查该来源和模型目录。')
    if len(matches) != 1:
        raise ModelError('模型工作台中有多个匹配来源，无法确定计费账户，未发送。')
    return matches[0]


def _payload(spec, system, user, budget):
    if spec.local:
        extra = {'chat_template_kwargs': {'enable_thinking': False}}
    elif spec.name == 'deepseek-flash':
        extra = {'thinking': {'type': 'disabled'}}
    else:
        extra = {'enable_thinking': False}
    return {
        'model': spec.name, 'stream': False, 'temperature': 0.3,
        'response_format': {'type': 'json_object'},
        'max_tokens': min(MAX_TOKENS, budget),
        'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}],
        **extra,
    }


def _failure(exc, local):
    # Provider error bodies can contain the prompt, private paths or credentials.
    status = getattr(exc, 'http_status', None)
    if type(status) is int and 400 <= status <= 599:
        if status in (401, 403):
            return '来源未授权，请检查模型工作台中的凭据和模型权限。'
        if status in (409, 429):
            return '模型忙或已限流，请稍后再试。'
        if status == 503 and local:
            return '本机网关已暂停或引擎忙。若控制台已暂停，可选「本机单次」处理短句。'
        if status in (400, 413, 422):
            return f'模型拒绝了请求（HTTP {status}），请缩小选段并检查模型支持的参数。'
        return f'模型来源返回 HTTP {status}，未自动重试。'
    code = getattr(exc, 'code', None)
    if code in ('credential', 'missing_key', 'config_changed'):
        return '模型工作台来源已变更或凭据不可用，请核对来源配置。'
    if code == 'timeout':
        return '模型请求超时，上游可能仍在处理，未自动重试。'
    if local:
        return '本机模型调用失败，请检查本地 AI 控制台的网关和模型工作台的本机来源。'
    return '模型调用失败，请检查模型工作台来源、凭据及网络。未自动重试。'


def _request(model, spec, system, user, source, transport, normalize_usage):
    timeout = 180 if spec.local else 90
    body = _payload(spec, system, user, source['max_output_tokens'] or MAX_TOKENS)
    try:
        kind, data = transport._request(
            source, '/v1/chat/completions', body,
            timeout_seconds=min(timeout, source['timeout_seconds'] or timeout))
        if kind == 'sse':
            data = transport._chat_sse(data)
    except Exception as exc:
        raise ModelError(_failure(exc, spec.local)) from None
    return _answer(model, spec, data, normalize_usage)


def _answer(model, spec, data, normalize_usage):
    try:
        choice = data['choices'][0]
        message = choice['message']
        text = message.get('content')
    except (IndexError, KeyError, TypeError, AttributeError):
        raise ModelError('模型返回的消息结构无效，未自动重试。') from None
    if choice.get('finish_reason') == 'length':
        raise ModelError('模型输出超出长度限制，未保存，请缩小选段。')
    if (choice.get('finish_reason') != 'stop' or message.get('tool_calls')
            or message.get('function_call') or not isinstance(text, str) or not text.strip()):
        raise ModelError('模型没有给出完整的文本结果，未自动重试。')
    returned = data.get('model')
    if not isinstance(returned, str) or not re.fullmatch(r'[\w./:-]{1,120}', returned):
        returned = None
    return {'text': text.strip(), 'model': model, 'requested_model': spec.name,
            'returned_model': returned,
            'usage': normalize_usage(data.get('usage'), 'chat_completions')}


@contextmanager
def _single_request():
    """One inference across the Windows session's reader UI and CLI processes."""
    if sys.platform != 'win32':
        raise ModelError('本机模型任务锁需要 Windows。')
    import ctypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    # The lifetime of the named object itself acts as a non-queuing gate.
    ctypes.set_last_error(0)
    handle = kernel.CreateMutexW(None, False, _MUTEX)
    if not handle:
        raise ModelError('无法取得翻译任务锁，未发送。')
    try:
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            raise ModelError('已有翻译任务进行中，请等它完成后再操作。')
        yield
    finally:
        kernel.CloseHandle(handle)


def _mw_root(parent):
    candidates = [parent / name for name in ('Fuuko_ModelWorkbench', 'ModelWorkbench', 'Fuuko_ModelWorkbench-main')
                  if (parent / name / 'mw_paths.py').is_file()]
    if len(candidates) != 1:
        raise ModelError('请在同级目录安装一份模型工作台，目录名为 Fuuko_ModelWorkbench 或 ModelWorkbench。')
    return candidates[0]


def _validate_local(settings):
    if (not isinstance(settings, dict) or set(settings) != {'port', 'model'}
            or type(settings['port']) is not int or not 1024 <= settings['port'] <= 65535
            or not isinstance(settings['model'], str)
            or not re.fullmatch(r'[\w][\w./:@+-]{0,119}', settings['model'])):
        raise ModelError('请检查 resources/local_model.json 中的 port 和 model，示例见 docs/MODELS.md。')
    return settings


def _local_target():
    """Only the user's private settings can select the loopback port and model."""
    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError
        return value
    try:
        info = _LOCAL_SETTINGS.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        raise ModelError('无法读取 resources/local_model.json。') from None
    try:
        if (not stat.S_ISREG(info.st_mode) or info.st_size > 4096 or info.st_nlink != 1
                or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or _LOCAL_SETTINGS.parent.is_symlink() or getattr(_LOCAL_SETTINGS.parent, "is_junction", lambda: False)()):
            raise ValueError
        with _LOCAL_SETTINGS.open('rb') as stream:
            raw = stream.read(4097)
        if len(raw) != info.st_size:
            raise ValueError
        settings = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique)
    except (OSError, ValueError, RecursionError):
        raise ModelError('无法读取 resources/local_model.json，请对照 docs/MODELS.md 检查。') from None
    return _validate_local(settings)


def _local_usage(usage, _protocol):
    def count(key):
        value = usage.get(key) if isinstance(usage, dict) else None
        return value if type(value) is int and 0 <= value < 2**63 else None
    return dict(input_tokens=count('prompt_tokens'), output_tokens=count('completion_tokens'),
                cache_read_tokens=None, uncached_input_tokens=None, cache_write_tokens=None, raw={})


def _local_request(settings, system, user):
    """One HTTP request with a fixed address and path. No redirects, proxies or API keys."""
    settings = _validate_local(settings)
    spec = _Model(_OFFLINE.label, settings['model'], '', True)
    body = _payload(spec, system, user, MAX_TOKENS)
    # The plain chat completions protocol does not require vendor-specific template flags.
    body.pop('chat_template_kwargs', None)
    conn = http.client.HTTPConnection('127.0.0.1', settings['port'], timeout=180)
    try:
        conn.request('POST', '/v1/chat/completions', json.dumps(body, ensure_ascii=False).encode('utf-8'),
                     {'Content-Type': 'application/json', 'Accept': 'application/json'})
        with conn.getresponse() as reply:
            if reply.status != 200:
                raise ModelError(f'本机服务返回 HTTP {reply.status}。请检查 resources/local_model.json 及服务设置。')
            raw = reply.read(_REPLY_LIMIT + 1)
    except TimeoutError:
        raise ModelError('本机模型服务超时，未自动重试。') from None
    except (OSError, http.client.HTTPException):
        raise ModelError('无法连接本机模型服务，请检查 resources/local_model.json 及服务状态。') from None
    finally:
        conn.close()
    if len(raw) > _REPLY_LIMIT:
        raise ModelError('本机模型返回的内容过长，未保存。')
    try:
        data = json.loads(raw.decode('utf-8'))
    except (ValueError, RecursionError):
        raise ModelError('本机模型未返回有效的 JSON 响应。') from None
    return _answer('offline-light', spec, data, _local_usage)


def _worker(model, system, user, local=None):
    spec = _validate(model, system, user)
    with _single_request():
        if spec is _OFFLINE:
            return _local_request(local, system, user)
        sys.path.insert(0, str(_mw_root(_ROOT.parent)))
        import mw_paths  # noqa: F401 — registers only MW's application folders
        import mw
        import providers
        import transport
        from usage_stats import normalize_usage

        data = mw.default_data_dir()
        if not (data / 'providers.json').is_file():
            raise ModelError('模型工作台还未配置来源。')
        transport.configure(data)
        source = _select(spec, providers._read())
        source = providers.effective_provider(source, spec.name)
        if spec.local:
            os.environ['NO_PROXY'] = '127.0.0.1,localhost'
        return _request(model, spec, system, user, source, transport, normalize_usage)


def _offline_light(system, user):
    if not _OFFLINE_SCRIPT.is_file():
        raise ModelError('请先配置本机模型服务 resources/local_model.json，示例见 docs/MODELS.md。')
    raw = json.dumps({'messages': [{'role': 'system', 'content': system},
                                   {'role': 'user', 'content': user}]}, ensure_ascii=False).encode('utf-8')
    if len(raw) > 32768:
        raise ModelError('本机单次请求编码后超过 32768 字节，请缩小选段。')
    # Run directly so timeout cleanup targets the owner of the private GPU job.
    with _single_request():
        try:
            result = subprocess.run(
                [sys.executable, '-I', '-B', '-X', 'utf8', str(_OFFLINE_SCRIPT),
                 'light', '--json', '--max-tokens', '1536'],
                cwd=_OFFLINE_SCRIPT.parents[1], input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=225, check=True)
            text = json.loads(result.stdout)['content']
            if not isinstance(text, str) or not isinstance(json.loads(text), dict):
                raise ValueError
        except subprocess.TimeoutExpired:
            raise ModelError('本机单次任务超时，未自动重试。') from None
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            raise ModelError('本机单次任务未完成，请检查显卡占用、已有模型服务及轻档安装，或缩小选段。') from None
    # The official script returns only content. Never invent usage counters.
    usage = dict(input_tokens=None, output_tokens=None, cache_read_tokens=None,
                 uncached_input_tokens=None, cache_write_tokens=None, raw={})
    return dict(text=text, model='offline-light', requested_model='light', returned_model=None, usage=usage)


def generate(model: str, system: str, user: str) -> dict:
    """Exactly one explicit model. The reader validates the translated JSON."""
    spec = _validate(model, system, user)
    start = time.monotonic()
    args = [model, system, user]
    if spec is _OFFLINE:
        local = _local_target()
        if local is None:
            response = _offline_light(system, user)
            return {**response, 'seconds': round(time.monotonic() - start, 3)}
        args.append(local)
    raw = json.dumps(args, ensure_ascii=False).encode('utf-8')
    try:
        result = subprocess.run(
            [sys.executable, '-I', '-B', '-X', 'utf8', str(Path(__file__).resolve()), '--worker'],
            input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            timeout=225 if spec.local else 105, check=True)
        response = json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        raise ModelError('等待模型超时，上游可能仍在处理，未自动重试。') from None
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ModelError('模型工作台适配进程异常，请检查 Python 和工作台安装。') from None
    if response.get('error'):
        raise ModelError(response['error'])
    return {**response, 'seconds': round(time.monotonic() - start, 3)}


if __name__ == '__main__' and sys.argv[1:] == ['--worker']:
    try:
        reply = _worker(*json.loads(sys.stdin.buffer.read(160_000)))
    except ModelError as error:
        reply = {'error': str(error)}
    except Exception:
        reply = {'error': '模型工作台适配失败，请核对工作台版本和来源目录。'}
    sys.stdout.buffer.write(json.dumps(reply, ensure_ascii=False).encode('utf-8'))
