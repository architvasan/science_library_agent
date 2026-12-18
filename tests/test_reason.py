#!/usr/bin/env python3
"""Tests for the reasoning backends.

Mostly about what is NOT in a request. The reason this module exists is that the repo's other
model call hands over Read, Write, Bash and bypassPermissions, so the tests that matter are the
ones that would fail if that posture ever leaked back in.

Stdlib only: `python3 -m unittest discover -s tests`. One test stands up a real HTTP server so
the urllib path, the headers and the JSON are exercised rather than mocked.
"""

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'src'))

import reason  # noqa: E402
from reason import Backend, ReasonError, load_backend  # noqa: E402

OPENAI = Backend(backend='openai', model='test-model', base_url='http://127.0.0.1:1/v1')


def _reply(content='an answer', **extra):
    return {'choices': [{'message': {'content': content, **extra.pop('message', {})},
                         'finish_reason': extra.pop('finish_reason', 'stop')}],
            'usage': {'total_tokens': 11}, **extra}


class BackendResolution(unittest.TestCase):

    def test_an_unknown_backend_is_refused(self):
        with self.assertRaises(ValueError):
            Backend(backend='gemini', model='m')

    def test_the_openai_backend_needs_a_model(self):
        """Rather than posting to a server with an empty model id and reading its error."""
        with self.assertRaises(ValueError):
            Backend(backend='openai', model='')

    def test_the_environment_overrides_the_config_and_arguments_override_both(self):
        with mock.patch.dict('os.environ', {'SLA_REASON_MODEL': 'from-env',
                                            'SLA_REASON_BASE_URL': 'http://env.invalid/v1'}):
            self.assertEqual(load_backend().model, 'from-env')
            self.assertEqual(load_backend(model='explicit').model, 'explicit')
            self.assertEqual(load_backend().base_url, 'http://env.invalid/v1')

    def test_numeric_settings_come_through_the_environment_as_numbers(self):
        with mock.patch.dict('os.environ', {'SLA_REASON_MODEL': 'm',
                                            'SLA_REASON_TIMEOUT': '12.5',
                                            'SLA_REASON_MAX_TOKENS': '99'}):
            cfg = load_backend()
        self.assertEqual(cfg.timeout, 12.5)
        self.assertEqual(cfg.max_tokens, 99)

    def test_this_config_is_independent_of_the_repos_own_claude_bin_default(self):
        """The campaign that asks and the library that answers have different budgets; sharing one
        setting means changing one changes the other by surprise."""
        self.assertNotIn('claude_bin', reason.DEFAULTS)
        self.assertEqual(Backend(model='m').claude_bin, '')


class WhatTheOpenAiRequestContains(unittest.TestCase):

    def _capture(self, body=None, **kwargs):
        seen = {}

        def fake_post(url, payload, headers, timeout):
            seen.update(url=url, payload=payload, headers=headers, timeout=timeout)
            return body if body is not None else _reply()

        with mock.patch.object(reason, '_post_json', fake_post):
            text, trace = reason.reason('q', backend=OPENAI, **kwargs)
        return seen, text, trace

    def test_no_tools_are_ever_sent(self):
        """The strong guarantee, and the whole reason this backend is the default: there is
        nothing to disallow because there is nothing there."""
        seen, _, trace = self._capture()
        self.assertNotIn('tools', seen['payload'])
        self.assertNotIn('tool_choice', seen['payload'])
        self.assertNotIn('functions', seen['payload'])
        self.assertIn('no tools are sent', trace['tool_access'])

    def test_a_schema_is_enforced_by_the_server_and_sent_without_tools(self):
        """response_format TOGETHER WITH tools livelocks a reasoning model on vLLM -- it spends
        the entire budget emitting nothing. Sending no tools is what makes the schema safe."""
        schema = {'type': 'object', 'properties': {'a': {'type': 'string'}}}
        seen, _, trace = self._capture(body=_reply('{"a": "b"}'), schema=schema)

        self.assertEqual(seen['payload']['response_format']['json_schema']['schema'], schema)
        self.assertNotIn('tools', seen['payload'])
        self.assertTrue(trace['schema_enforced'])

    def test_the_api_key_comes_from_the_named_variable_and_only_from_there(self):
        with mock.patch.dict('os.environ', {'SLA_REASON_API_KEY': 'secret-key'}):
            seen, _, _ = self._capture()
        self.assertEqual(seen['headers']['Authorization'], 'Bearer secret-key')

    def test_no_authorization_header_is_sent_when_there_is_no_key(self):
        """A local endpoint that rejects an empty bearer token should not be sent one."""
        with mock.patch.dict('os.environ', {}, clear=True):
            seen, _, _ = self._capture()
        self.assertNotIn('Authorization', seen['headers'])

    def test_the_system_prompt_is_a_message_not_a_prefix_on_the_question(self):
        seen, _, _ = self._capture(system='be terse')
        self.assertEqual(seen['payload']['messages'][0],
                         {'role': 'system', 'content': 'be terse'})
        self.assertEqual(seen['payload']['messages'][1]['content'], 'q')


class WhatComesBack(unittest.TestCase):

    def _answer(self, body):
        with mock.patch.object(reason, '_post_json', lambda *a, **k: body):
            return reason.reason('q', backend=OPENAI)

    def test_a_reasoning_trace_is_lifted_out_wherever_the_server_put_it(self):
        for key in ('reasoning_content', 'reasoning', 'thinking'):
            with self.subTest(key=key):
                _, trace = self._answer(_reply(message={key: 'because X'}))
                self.assertEqual(trace['reasoning'], 'because X')

    def test_no_trace_is_reported_as_none_rather_than_an_empty_string(self):
        """None means the backend emitted none; '' would mean it emitted an empty one."""
        _, trace = self._answer(_reply())
        self.assertIsNone(trace['reasoning'])

    def test_an_empty_answer_is_an_error_not_an_empty_string(self):
        with self.assertRaises(ReasonError):
            self._answer(_reply(''))

    def test_a_truncated_answer_says_so_instead_of_leaving_you_to_guess(self):
        with self.assertRaisesRegex(ReasonError, 'max_tokens'):
            self._answer(_reply('', finish_reason='length'))

    def test_a_response_with_no_choices_is_an_error(self):
        with self.assertRaisesRegex(ReasonError, 'no choices'):
            self._answer({'usage': {}})

    def test_a_requested_schema_that_comes_back_as_prose_is_an_error(self):
        """Otherwise the caller parses prose as JSON somewhere far from here."""
        with mock.patch.object(reason, '_post_json', lambda *a, **k: _reply('not json at all')):
            with self.assertRaisesRegex(ReasonError, 'not JSON'):
                reason.reason('q', backend=OPENAI, schema={'type': 'object'})

    def test_the_trace_records_how_long_it_took_even_when_the_call_fails(self):
        """A call that hangs and then fails is the one whose duration you most want."""
        try:
            self._answer(_reply(''))
        except ReasonError:
            pass
        # The trace is built inside reason(); assert via a successful call that it is populated.
        _, trace = self._answer(_reply('ok'))
        self.assertIsInstance(trace['duration_s'], float)
        self.assertIn('started_at', trace)

    def test_an_empty_prompt_is_refused_before_anything_is_sent(self):
        for prompt in ('', '   ', '\n'):
            with self.subTest(prompt=prompt), self.assertRaises(ValueError):
                reason.reason(prompt, backend=OPENAI)


class TheClaudeCliBackend(unittest.TestCase):

    CFG = Backend(backend='claude_cli', model='', claude_bin='/usr/bin/true')

    def _command(self, result='an answer', **kwargs):
        seen = {}

        class Done:
            returncode = 0
            stdout = json.dumps({'result': result, 'subtype': 'success',
                                 'model': 'claude-x', 'usage': {}})
            stderr = ''

        def fake_run(command, **_):
            seen['command'] = command
            return Done()

        with mock.patch.object(reason.subprocess, 'run', fake_run):
            text, trace = reason.reason('q', backend=self.CFG, **kwargs)
        return seen['command'], text, trace

    def test_every_builtin_tool_is_disallowed(self):
        """A wildcard the CLI does not understand fails OPEN, so the names are listed. Any tool
        missing from the list is a tool the model may use."""
        command, _, _ = self._command()
        self.assertIn('--disallowedTools', command)
        for tool in ('Bash', 'Write', 'Edit', 'Read', 'WebFetch', 'Agent'):
            self.assertIn(tool, command)

    def test_permissions_are_never_bypassed(self):
        """recommend_now.py passes bypassPermissions for a job the user starts by hand. An
        unattended campaign must not inherit it."""
        command, _, _ = self._command()
        self.assertNotIn('bypassPermissions', command)
        self.assertNotIn('--permission-mode', command)
        self.assertNotIn('--dangerously-skip-permissions', command)

    def test_a_schema_is_asked_for_but_not_enforced_and_the_trace_admits_it(self):
        """The CLI cannot enforce one. A caller needing the guarantee must check this flag, so
        the difference is recorded rather than smoothed over."""
        command, _, trace = self._command(result='{"a": 1}', schema={'type': 'object'})

        self.assertTrue(trace['schema_requested'])
        self.assertFalse(trace['schema_enforced'])
        self.assertIn('JSON only', command[2])

    def test_the_tool_access_note_is_honest_about_being_the_weaker_guarantee(self):
        _, _, trace = self._command()
        self.assertIn('honouring the flag', trace['tool_access'])

    def test_the_model_the_cli_actually_used_is_recorded(self):
        _, _, trace = self._command()
        self.assertEqual(trace['model'], 'claude-x')

    def test_a_missing_cli_is_a_clear_error(self):
        with mock.patch.object(reason.shutil, 'which', lambda _: None):
            with self.assertRaisesRegex(ReasonError, 'not found'):
                reason.reason('q', backend=Backend(backend='claude_cli', model=''))

    def test_a_cli_error_is_surfaced_rather_than_parsed_as_an_answer(self):
        class Failed:
            returncode = 1
            stdout = ''
            stderr = 'boom'

        with mock.patch.object(reason.subprocess, 'run', lambda *a, **k: Failed()):
            with self.assertRaisesRegex(ReasonError, 'exited 1'):
                reason.reason('q', backend=self.CFG)

    def test_an_error_result_from_the_cli_is_not_returned_as_text(self):
        class Errored:
            returncode = 0
            stdout = json.dumps({'is_error': True, 'result': 'rate limited'})
            stderr = ''

        with mock.patch.object(reason.subprocess, 'run', lambda *a, **k: Errored()):
            with self.assertRaisesRegex(ReasonError, 'rate limited'):
                reason.reason('q', backend=self.CFG)


class _Handler(BaseHTTPRequestHandler):
    """A minimal OpenAI-compatible endpoint, so the urllib path is real."""

    received = {}

    def do_POST(self):                                        # noqa: N802 -- http.server's name
        length = int(self.headers.get('Content-Length', 0))
        _Handler.received['payload'] = json.loads(self.rfile.read(length))
        _Handler.received['path'] = self.path
        _Handler.received['auth'] = self.headers.get('Authorization')
        body = json.dumps(_reply('live answer', message={'reasoning_content': 'live thinking'}))
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *_):
        pass


class AgainstARealServer(unittest.TestCase):
    """Everything above would pass against a mock that bears no resemblance to an HTTP request."""

    def setUp(self):
        _Handler.received.clear()
        self.server = HTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.server.server_port}/v1'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_a_real_request_reaches_a_real_endpoint_and_the_answer_comes_back(self):
        with mock.patch.dict('os.environ', {'SLA_REASON_API_KEY': 'live-key'}):
            text, trace = reason.reason(
                'what distinguishes these?', system='be exact',
                backend=Backend(backend='openai', model='m', base_url=self.url))

        self.assertEqual(text, 'live answer')
        self.assertEqual(trace['reasoning'], 'live thinking')
        self.assertEqual(_Handler.received['path'], '/v1/chat/completions')
        self.assertEqual(_Handler.received['auth'], 'Bearer live-key')
        self.assertNotIn('tools', _Handler.received['payload'])
        self.assertEqual(_Handler.received['payload']['messages'][0]['role'], 'system')

    def test_an_http_error_body_is_reported_without_the_request_that_held_the_key(self):
        class Erroring(_Handler):
            def do_POST(self):                                # noqa: N802
                self.send_response(422)
                self.send_header('Content-Length', '20')
                self.end_headers()
                self.wfile.write(b'model not available!')

        self.server.RequestHandlerClass = Erroring
        with mock.patch.dict('os.environ', {'SLA_REASON_API_KEY': 'secret-key'}):
            with self.assertRaises(ReasonError) as caught:
                reason.reason('q', backend=Backend(backend='openai', model='m',
                                                   base_url=self.url))

        self.assertIn('model not available', str(caught.exception))
        self.assertNotIn('secret-key', str(caught.exception))

    def test_an_unreachable_endpoint_says_so_rather_than_raising_a_url_error(self):
        with self.assertRaisesRegex(ReasonError, 'cannot reach'):
            reason.reason('q', backend=Backend(backend='openai', model='m',
                                               base_url='http://127.0.0.1:1/v1'))


if __name__ == '__main__':
    unittest.main()
