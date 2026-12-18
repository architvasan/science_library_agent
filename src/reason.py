#!/usr/bin/env python3
"""One reasoning call, any backend, with the trace it produced.

The library agent's thinking has until now been done one of two ways: by Claude following a
SKILL.md inside a session, or by shelling out to the `claude` CLI. Both tie the agent to one
vendor, and the CLI route in `recommend_now.py` hands the model Read, Write, Bash and
`--permission-mode bypassPermissions` across the papers root and the Obsidian vault. That is a
reasonable posture for a job the user starts by hand on their own machine. It is NOT a posture to
inherit when a long-running campaign is the caller, so nothing here inherits it.

Two guarantees, and they are not equally strong, which is why the trace records which one you got:

  openai      No tools exist in the request. There is nothing to disallow, so nothing can run.
  claude_cli  Every built-in tool is named in --disallowedTools and no permission mode is
              overridden. This depends on the CLI honouring the flag -- a weaker guarantee than
              having sent no tools at all, and `trace['tool_access']` says so.

A reasoning trace is returned whenever the backend produces one, because a derivation nobody can
inspect is an assertion. `trace` is always present and never None; its `reasoning` field is None
when the backend did not emit one, which is different from a backend that emitted an empty one.

Stdlib only, like the rest of this repo: urllib, not `requests` or an SDK.

    from reason import reason
    text, trace = reason('Which of these papers measures binding directly?')
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace

BACKENDS = ('openai', 'claude_cli')

# Named explicitly rather than with a wildcard: a wildcard that the CLI does not understand fails
# OPEN, and a typo in one name would too. Any tool this list misses is a tool the model may use,
# so it is better to be long and auditable. Checked against `claude --help` on 2026-12-18.
CLI_TOOLS = ('Agent', 'Bash', 'BashOutput', 'Edit', 'ExitPlanMode', 'Glob', 'Grep', 'KillShell',
             'NotebookEdit', 'Read', 'Task', 'TodoWrite', 'WebFetch', 'WebSearch', 'Write')

DEFAULTS = {
    'backend': 'openai',
    'model': '',
    'base_url': 'http://127.0.0.1:61612/v1',
    'api_key_env': 'SLA_REASON_API_KEY',
    'timeout': 300.0,
    'max_tokens': 4096,
    'temperature': 0.0,
}


class ReasonError(RuntimeError):
    """A reasoning call that produced no usable answer. Never carries a key or a header."""


@dataclass(frozen=True)
class Backend:
    """Where a reasoning call goes. Independent of any other config in this repo or outside it."""

    backend: str = DEFAULTS['backend']
    model: str = DEFAULTS['model']
    base_url: str = DEFAULTS['base_url']
    api_key_env: str = DEFAULTS['api_key_env']
    timeout: float = DEFAULTS['timeout']
    max_tokens: int = DEFAULTS['max_tokens']
    temperature: float = DEFAULTS['temperature']
    claude_bin: str = ''
    extra_body: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.backend not in BACKENDS:
            raise ValueError(f'unknown backend {self.backend!r}; expected one of {BACKENDS}')
        if self.backend == 'openai' and not self.model:
            raise ValueError('the openai backend needs a model id; set reason.model in config.json '
                             'or SLA_REASON_MODEL')


def load_backend(**overrides) -> Backend:
    """Config file, then environment, then explicit arguments. Later wins.

    Deliberately separate from loam's model config and from this repo's `claude_bin`: the campaign
    that asks a question and the library that answers it are different systems with different
    budgets, and sharing one setting means changing one changes the other by surprise.
    """
    settings = dict(DEFAULTS)
    try:
        import paperlib
        settings.update(getattr(paperlib, '_CFG', {}).get('reason') or {})
    except Exception:
        pass                      # the library's config is optional; the environment can supply it

    for key, env in (('backend', 'SLA_REASON_BACKEND'), ('model', 'SLA_REASON_MODEL'),
                     ('base_url', 'SLA_REASON_BASE_URL'), ('api_key_env', 'SLA_REASON_API_KEY_ENV'),
                     ('claude_bin', 'SLA_CLAUDE_BIN')):
        if os.environ.get(env):
            settings[key] = os.environ[env]
    for key, env in (('timeout', 'SLA_REASON_TIMEOUT'), ('temperature', 'SLA_REASON_TEMPERATURE')):
        if os.environ.get(env):
            settings[key] = float(os.environ[env])
    if os.environ.get('SLA_REASON_MAX_TOKENS'):
        settings['max_tokens'] = int(os.environ['SLA_REASON_MAX_TOKENS'])

    settings.update({k: v for k, v in overrides.items() if v is not None})
    return Backend(**{k: v for k, v in settings.items()
                      if k in Backend.__dataclass_fields__})


def _new_trace(cfg: Backend, prompt: str, system: str | None, schema: dict | None) -> dict:
    return {'backend': cfg.backend, 'model': cfg.model, 'started_at': time.time(),
            'prompt': prompt, 'system': system, 'reasoning': None,
            'schema_requested': schema is not None, 'schema_enforced': False,
            'tool_access': None, 'usage': None, 'stop_reason': None, 'duration_s': None}


def _post_json(url: str, payload: dict, headers: dict, timeout: float) -> dict:
    request = urllib.request.Request(url, data=json.dumps(payload).encode(), method='POST',
                                     headers={'Content-Type': 'application/json', **headers})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:   # noqa: S310 -- http(s) checked by caller
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        # The body often says what is wrong; the request -- which holds the key -- never appears.
        detail = exc.read().decode(errors='replace')[:800]
        raise ReasonError(f'HTTP {exc.code} from the reasoning endpoint: {detail}') from None
    except urllib.error.URLError as exc:
        raise ReasonError(f'cannot reach the reasoning endpoint: {exc.reason}') from None
    except TimeoutError:
        raise ReasonError(f'the reasoning endpoint did not answer within {timeout:g}s') from None


def _reason_openai(prompt: str, cfg: Backend, system: str | None, schema: dict | None,
                   trace: dict) -> str:
    payload = {
        'model': cfg.model,
        'messages': ([{'role': 'system', 'content': system}] if system else [])
                    + [{'role': 'user', 'content': prompt}],
        'max_tokens': cfg.max_tokens,
        'temperature': cfg.temperature,
        **cfg.extra_body,
    }
    if schema is not None:
        # Schema WITHOUT tools. The two together livelock a reasoning model on vLLM: it spends the
        # whole token budget emitting nothing. This function never sends tools, which is what makes
        # the combination safe here -- do not add any.
        payload['response_format'] = {'type': 'json_schema',
                                      'json_schema': {'name': 'answer', 'strict': True,
                                                      'schema': schema}}
        trace['schema_enforced'] = True
    trace['tool_access'] = 'none: no tools are sent, so there is nothing to run'

    key = os.environ.get(cfg.api_key_env, '')
    body = _post_json(f'{cfg.base_url.rstrip("/")}/chat/completions', payload,
                      {'Authorization': f'Bearer {key}'} if key else {}, cfg.timeout)

    choices = body.get('choices') or []
    if not choices:
        raise ReasonError(f'the reasoning endpoint returned no choices: {str(body)[:400]}')
    message = choices[0].get('message') or {}
    trace['stop_reason'] = choices[0].get('finish_reason')
    trace['usage'] = body.get('usage')
    # Where each server puts the thinking. Checked in order; the first present one wins.
    for key_name in ('reasoning_content', 'reasoning', 'thinking'):
        if message.get(key_name):
            trace['reasoning'] = message[key_name]
            break
    text = message.get('content') or ''
    if not text.strip():
        raise ReasonError(
            'the reasoning endpoint returned an empty answer'
            + (f" (finish_reason={trace['stop_reason']}; raising max_tokens may help)"
               if trace['stop_reason'] == 'length' else ''))
    return text


def _reason_claude_cli(prompt: str, cfg: Backend, system: str | None, schema: dict | None,
                       trace: dict) -> str:
    binary = cfg.claude_bin or shutil.which('claude')
    if not binary:
        raise ReasonError('the claude CLI was not found; set claude_bin or SLA_CLAUDE_BIN')

    asked = prompt
    if schema is not None:
        # The CLI cannot enforce a schema, so this ASKS for one. The difference is recorded rather
        # than smoothed over: a caller that needs enforcement must use the openai backend.
        asked = (f'{prompt}\n\nAnswer with JSON only, conforming to this schema:\n'
                 f'{json.dumps(schema, indent=1)}')

    command = [binary, '-p', asked, '--output-format', 'json',
               '--disallowedTools', *CLI_TOOLS]
    if system:
        command += ['--append-system-prompt', system]
    # No --permission-mode: the default denies anything needing approval, and bypassPermissions --
    # which recommend_now.py passes for an interactive job -- is never set here.
    trace['tool_access'] = ('every built-in tool named in --disallowedTools; depends on the CLI '
                            'honouring the flag')

    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=cfg.timeout,
                              check=False)
    except subprocess.TimeoutExpired:
        raise ReasonError(f'the claude CLI did not answer within {cfg.timeout:g}s') from None
    if done.returncode != 0:
        raise ReasonError(f'the claude CLI exited {done.returncode}: '
                          f'{(done.stderr or done.stdout)[:500]}')

    try:
        body = json.loads(done.stdout)
    except json.JSONDecodeError:
        raise ReasonError(f'the claude CLI returned no JSON: {done.stdout[:400]}') from None

    trace['stop_reason'] = body.get('subtype') or body.get('stop_reason')
    trace['usage'] = body.get('usage')
    trace['model'] = body.get('model') or cfg.model
    if body.get('is_error'):
        raise ReasonError(f'the claude CLI reported an error: {str(body.get("result"))[:400]}')
    text = body.get('result') or ''
    if not str(text).strip():
        raise ReasonError('the claude CLI returned an empty answer')
    return str(text)


_BACKENDS = {'openai': _reason_openai, 'claude_cli': _reason_claude_cli}


def reason(prompt: str, *, schema: dict | None = None, system: str | None = None,
           backend: Backend | str | None = None, **overrides) -> tuple[str, dict]:
    """Ask one question, get the answer and the trace that produced it.

    `schema` requests JSON. On the openai backend the server enforces it; on the CLI it is asked
    for in the prompt and the answer is parsed but not guaranteed. `trace['schema_enforced']` is
    the difference, and a caller that needs the guarantee should check it rather than assume.

    Returns (text, trace). On a schema request the text is the raw JSON string, so a caller that
    wants the object parses it -- this returns what the model said, not an interpretation of it.
    """
    cfg = (backend if isinstance(backend, Backend)
           else load_backend(**({'backend': backend} if backend else {}), **overrides))
    if not prompt or not prompt.strip():
        raise ValueError('reason() needs a prompt')

    trace = _new_trace(cfg, prompt, system, schema)
    started = time.monotonic()
    try:
        text = _BACKENDS[cfg.backend](prompt, cfg, system, schema, trace)
    finally:
        trace['duration_s'] = round(time.monotonic() - started, 3)

    if schema is not None:
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            raise ReasonError(
                f'a schema was requested but the answer is not JSON ({exc}); '
                f"schema_enforced={trace['schema_enforced']}") from None
    return text, trace


def main() -> int:
    import argparse
    import sys

    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('prompt')
    ap.add_argument('--backend', choices=BACKENDS)
    ap.add_argument('--model')
    ap.add_argument('--base-url', dest='base_url')
    ap.add_argument('--system')
    ap.add_argument('--schema', help='path to a JSON Schema file')
    ap.add_argument('--trace', action='store_true', help='print the trace as JSON on stderr')
    args = ap.parse_args()

    schema = json.loads(open(args.schema).read()) if args.schema else None
    try:
        text, trace = reason(args.prompt, schema=schema, system=args.system,
                             backend=args.backend, model=args.model, base_url=args.base_url)
    except (ReasonError, ValueError) as exc:
        print(f'{type(exc).__name__}: {exc}', file=sys.stderr)
        return 1
    print(text)
    if args.trace:
        print(json.dumps(trace, indent=1, default=str), file=sys.stderr)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
