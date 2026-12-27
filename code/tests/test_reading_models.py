"""No model, provider credentials or running service required."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from tempfile import TemporaryDirectory
from threading import Thread
from contextlib import nullcontext
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import reading_models as models  # noqa: E402


def source(spec):
    return dict(base_url=spec.url, id='local_llm' if spec.local else 'official',
                vendor='local' if spec.local else 'vendor', models=[{'id': spec.name}],
                protocol='chat_completions', auth={'mode': 'bearer'}, timeout_seconds=0,
                max_output_tokens=0)


class ReadingModelsTest(unittest.TestCase):
    def setUp(self):
        # Never read the user's settings in a release checkout.
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.settings = self.base / 'local_model.json'
        configured = patch.object(models, '_LOCAL_SETTINGS', self.settings)
        configured.start()
        self.addCleanup(configured.stop)
        self.transport = Mock()
        self.usage = Mock(return_value={'input_tokens': 23, 'output_tokens': 11})
        self.reply = {'model': 'vendor-2026', 'usage': {'prompt_tokens': 23, 'completion_tokens': 11},
                      'choices': [{'message': {'content': ' {"text":"黄昏"} ', 'reasoning_content': 'PRIVATE'},
                                   'finish_reason': 'stop'}]}
        self.transport._request.return_value = 'json', self.reply

    def request(self, key='local-fast', **overrides):
        spec = models._MODELS[key]
        item = {**source(spec), **overrides}
        return models._request(key, spec, '只输出 JSON', '夕暮れ', item, self.transport, self.usage)

    @patch.object(models.subprocess, 'run')
    def test_choices_and_invalid_inputs_never_infer(self, run):
        self.assertEqual(models.options()[0]['id'], 'offline-light')
        self.assertTrue(models.options()[0]['local'])
        self.assertEqual([row['id'] for row in models.options() if not row['local']],
                         ['deepseek-flash', 'qwen-flash'])
        for name, system, text in [('auto', 'a', 'b'), (None, 'a', 'b'), ('local-fast', ' ', 'a'),
                                   ('qwen-flash', 'a', ''), ('local-daily', 'a', 'b' * models.MAX_CHARS)]:
            with self.assertRaises(models.ModelError):
                models.generate(name, system, text)
        run.assert_not_called()

    @patch.object(models.subprocess, 'run')
    def test_offline_uses_utf8_limit_before_model_or_gateway(self, run):
        with self.assertRaisesRegex(models.ModelError, '6001 字节'):
            models.generate('offline-light', 'A', '夕' * 2000)
        with self.assertRaisesRegex(models.ModelError, '6002 字节'):
            models.generate('offline-light', '<|', 'A' * 5998)
        run.assert_not_called()

    @patch.object(models, '_single_request', return_value=nullcontext())
    @patch.object(models.subprocess, 'run')
    def test_offline_one_shot_no_mw_fallback(self, run, gate):
        with patch.object(Path, 'is_file', return_value=True):
            run.return_value.stdout = json.dumps({'content': '{"lines":[]}'}).encode()
            result = models.generate('offline-light', 'JSON', '夕' * 1998 + 'aa')
            self.assertEqual(result['model'], 'offline-light')
            self.assertIsNone(result['usage']['input_tokens'])
            self.assertEqual(run.call_args.args[0][-5:], [str(models._OFFLINE_SCRIPT), 'light', '--json',
                                                           '--max-tokens', '1536'])
            messages = json.loads(run.call_args.kwargs['input'])['messages']
            self.assertEqual([m['role'] for m in messages], ['system', 'user'])
            gate.assert_called_once()
            run.reset_mock()
            run.side_effect = subprocess.CalledProcessError(1, ['private'])
            with self.assertRaisesRegex(models.ModelError, '单次任务未完成'):
                models.generate('offline-light', 'JSON', '夕')
            run.assert_called_once()

    def test_mw_directory_selection(self):
        for name in ('Fuuko_ModelWorkbench', 'ModelWorkbench', 'Fuuko_ModelWorkbench-main'):
            p = self.base / name
            p.mkdir()
            (p / 'mw_paths.py').touch()
            self.assertEqual(models._mw_root(self.base), p)
            (p / 'mw_paths.py').unlink()
        with self.assertRaises(models.ModelError):
            models._mw_root(self.base)
        for name in ('Fuuko_ModelWorkbench', 'ModelWorkbench'):
            (self.base / name / 'mw_paths.py').touch()
        with self.assertRaises(models.ModelError):
            models._mw_root(self.base)

    def test_no_endpoint_no_implicit_network(self):
        with patch.object(models, '_OFFLINE_SCRIPT', self.base / 'missing.py'), \
                patch.object(models.subprocess, 'run') as run:
            with self.assertRaisesRegex(models.ModelError, 'local_model.json'):
                models.generate('offline-light', 'JSON', '夕暮れ')
            run.assert_not_called()

    def test_bad_endpoint_never_enters_worker_or_other_provider(self):
        valid = {'port': 11621, 'model': 'local/example:small'}
        configs = [{**valid, 'port': v} for v in ('1080', 80, 65536, True, 16000.5)]
        configs += [{**valid, 'model': v} for v in ('', '\n', 'a b', None, 'a'*121)]
        configs += [{**valid, 'host': 'example.invalid'}, {**valid, 'api_key': 'unused'}, {}, []]
        texts = [json.dumps(v) for v in configs] + [
            '{"port":11621,"port":11622,"model":"local"}', ' '*4097, '{']
        with patch.object(models.subprocess, 'run') as run, patch.object(models, '_offline_light') as old:
            for text in texts:
                self.settings.write_text(text, encoding='utf-8')
                with self.assertRaisesRegex(models.ModelError, 'local_model.json'):
                    models.generate('offline-light', 'JSON', '夕暮れ')
            run.assert_not_called()
            old.assert_not_called()

    def loopback(self, status, payload):
        # All response data and addresses belong to this test.
        visits = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                visits.append((self.path, self.headers.get('Authorization'), body))
                self.send_response(status)
                self.send_header('Content-Length', str(len(payload)))
                if status in (302, 307):
                    self.send_header('Location', '/outside')
                self.end_headers()
                self.wfile.write(payload)
            def log_message(self, *args):
                pass
        server = HTTPServer(('127.0.0.1', 0), Handler)
        t = Thread(target=server.serve_forever, args=(.03,), daemon=True)
        t.start()
        self.addCleanup(server.server_close)
        self.addCleanup(t.join, 3)
        self.addCleanup(server.shutdown)
        self.settings.write_text(json.dumps({'port': server.server_port, 'model': 'local/example:small'}),
                                 encoding='utf-8-sig')
        return visits

    @unittest.skipUnless(sys.platform == 'win32', 'Windows 模型工作进程')
    def test_loopback_worker_uses_only_explicit_settings(self):
        visits = self.loopback(200, json.dumps(self.reply).encode())
        with patch.dict(os.environ, {'HTTP_PROXY': 'http://127.0.0.1:1', 'NO_PROXY': ''}), \
                patch.object(models, '_offline_light') as old:
            result = models.generate('offline-light', '只输出 JSON', '夕暮れ')
            old.assert_not_called()
        self.assertEqual(len(visits), 1)
        path, auth, body = visits[0]
        self.assertIsNone(auth)
        self.assertEqual(path, '/v1/chat/completions')
        self.assertEqual(body['model'], 'local/example:small')
        self.assertEqual(body['response_format'], {'type': 'json_object'})
        self.assertEqual(body['messages'][-1]['content'], '夕暮れ')
        self.assertFalse(body['stream'])
        self.assertNotIn('tools', body)
        self.assertNotIn('chat_template_kwargs', body)
        self.assertEqual(result['requested_model'], body['model'])
        self.assertEqual(result['returned_model'], self.reply['model'])
        self.assertEqual(result['text'], '{"text":"黄昏"}')
        self.assertEqual(result['usage']['output_tokens'], 11)
        self.assertNotIn('PRIVATE', str(result))

    def test_redirect_bad_body_and_oversized_response(self):
        for status, payload in [(302, b'PRIVATE'), (307, b'PRIVATE'), (200, b'PRIVATE'),
                                (200, b' '*120), (401, b'PRIVATE'), (500, b'PRIVATE')]:
            with self.subTest(status=status, size=len(payload)):
                visits = self.loopback(status, payload)
                with patch.object(models, '_REPLY_LIMIT', 100), self.assertRaises(models.ModelError) as raised:
                    models._local_request(models._local_target(), 'JSON', '夕暮れ')
                self.assertNotIn('PRIVATE', str(raised.exception))
                self.assertEqual(len(visits), 1)
                self.assertEqual(visits[0][0], '/v1/chat/completions')

    def test_local_usage_never_copies_freeform_data(self):
        for usage in (None, [], {'prompt_tokens': True, 'completion_tokens': -4, 'metadata':'PRIVATE'}):
            result = models._local_usage(usage, 'chat_completions')
            self.assertIsNone(result['input_tokens'])
            self.assertIsNone(result['output_tokens'])
            self.assertNotIn('PRIVATE', str(result))

    def test_sources_bind_to_one_direct_model(self):
        for spec in models._MODELS.values():
            item = source(spec)
            self.assertIs(models._select(spec, [item]), item)
            for changes in (dict(base_url='https://example.invalid/v1'), dict(protocol='cli'),
                            dict(auth={'mode': 'none'}), dict(api_source_id='relay'), dict(models=[])):
                with self.assertRaises(models.ModelError):
                    models._select(spec, [{**item, **changes}])
            with self.assertRaises(models.ModelError):
                models._select(spec, [item, dict(item)])
            if spec.local:
                with self.assertRaises(models.ModelError):
                    models._select(spec, [{**item, 'id': 'other'}])

    def test_explicit_model_single_request_no_tools_no_reasoning(self):
        for key, spec in models._MODELS.items():
            self.transport.reset_mock()
            result = self.request(key)
            self.assertEqual(result['text'], '{"text":"黄昏"}')
            self.assertEqual(result['requested_model'], spec.name)
            self.assertEqual(result['returned_model'], 'vendor-2026')
            self.assertEqual(result['usage']['input_tokens'], 23)
            self.assertNotIn('PRIVATE', str(result))
            self.usage.assert_called_with(self.reply['usage'], 'chat_completions')
            self.transport._request.assert_called_once()
            _, path, body = self.transport._request.call_args.args
            self.assertEqual(path, '/v1/chat/completions')
            self.assertEqual(body['model'], spec.name)
            self.assertEqual(body['max_tokens'], 2048)
            self.assertEqual(body['response_format'], {'type': 'json_object'})
            self.assertEqual([m['content'] for m in body['messages']], ['只输出 JSON', '夕暮れ'])
            self.assertNotIn('tools', body)
            if spec.local:
                self.assertFalse(body['chat_template_kwargs']['enable_thinking'])
            elif key == 'qwen-flash':
                self.assertFalse(body['enable_thinking'])
            else:
                self.assertEqual(body['thinking'], {'type': 'disabled'})

    def test_respects_lower_source_limits(self):
        self.request('qwen-flash', max_output_tokens=1024, timeout_seconds=15)
        call = self.transport._request.call_args
        self.assertEqual(call.args[2]['max_tokens'], 1024)
        self.assertEqual(call.kwargs['timeout_seconds'], 15)

    def test_incomplete_and_tool_outputs_rejected(self):
        for choice in [None, {}, {'finish_reason': 'length', 'message': {'content': 'x'}},
                       {'finish_reason': 'stop', 'message': {'content': ''}},
                       {'finish_reason': 'stop', 'message': {'content': '{}', 'tool_calls': ['x']}}]:
            self.reply['choices'] = [choice]
            with self.assertRaises(models.ModelError):
                self.request()

    def test_sse_normalized_and_missing_usage_stays_unknown(self):
        self.reply.pop('usage')
        self.transport._request.return_value = 'sse', 'mock frames'
        self.transport._chat_sse.return_value = self.reply
        self.request()
        self.transport._chat_sse.assert_called_once_with('mock frames')
        self.usage.assert_called_once_with(None, 'chat_completions')

    def test_network_exception_redacted_no_retry(self):
        error = RuntimeError('CONFIDENTIAL')
        error.http_status = 503
        self.transport._request.side_effect = error
        with self.assertRaisesRegex(models.ModelError, '503') as raised:
            self.request('deepseek-flash')
        self.assertNotIn('CONFIDENTIAL', str(raised.exception))
        self.transport._request.assert_called_once()

    @patch.object(models.subprocess, 'run')
    def test_isolated_pipe_input_and_total_deadline(self, run):
        run.return_value.stdout = json.dumps(self.request('qwen-flash')).encode()
        value = models.generate('qwen-flash', 'JSON', '夕暮れ')
        self.assertGreaterEqual(value['seconds'], 0)
        self.assertNotIn('夕暮れ', str(run.call_args.args))
        self.assertIn('-I', run.call_args.args[0])
        self.assertEqual(json.loads(run.call_args.kwargs['input']), ['qwen-flash', 'JSON', '夕暮れ'])
        self.assertEqual(run.call_args.kwargs['timeout'], 105)
        run.reset_mock()
        run.side_effect = subprocess.TimeoutExpired('CONFIDENTIAL', 225)
        with self.assertRaisesRegex(models.ModelError, '超时'):
            models.generate('local-daily', 'JSON', '夕暮れ')
        run.assert_called_once()

    @unittest.skipUnless(sys.platform == 'win32', 'Windows 会话互斥锁')
    @patch.object(models, '_MUTEX', models._MUTEX + '.test.' + str(os.getpid()))
    def test_windows_gate_recovers_after_exit(self):
        with models._single_request():
            with self.assertRaisesRegex(models.ModelError, '进行中'):
                with models._single_request():
                    self.fail('parallel inference')
        with models._single_request():
            pass


if __name__ == '__main__':
    unittest.main()
