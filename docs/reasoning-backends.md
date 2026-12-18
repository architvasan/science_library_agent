# Reasoning backends

`src/reason.py` makes one reasoning call and returns the answer with the trace that produced it.
`src/campaign_reader.py` is the read-only library surface a long-running campaign may call.

## Why these exist

The agent's thinking was previously done two ways: by Claude following a `SKILL.md` inside a
session, or by shelling out to the `claude` CLI. Both tie the agent to one vendor. And the CLI
route in `recommend_now.py` passes:

```
--permission-mode bypassPermissions --allowedTools Read Write Bash WebSearch Glob Grep
```

across the papers root and the Obsidian vault. For a job the user starts by hand on their own
machine, that is a reasonable trade. It is **not** a posture to inherit when the caller is a
campaign running unattended for hours, so nothing in `reason.py` inherits it.

## The two guarantees are not equal

| backend | how tools are excluded | strength |
|---|---|---|
| `openai` (default) | no tools are in the request | nothing to run, nothing to honour |
| `claude_cli` | every built-in named in `--disallowedTools`, no permission mode overridden | depends on the CLI honouring the flag |

`trace['tool_access']` records which you got. The tool list is spelled out name by name rather
than with a wildcard, because a wildcard the CLI does not understand **fails open** — and so does
a typo. Any tool missing from that list is a tool the model may use.

## Use

```python
from reason import reason

text, trace = reason('Which of these papers measures binding directly?')
text, trace = reason(question, schema=MY_SCHEMA)       # JSON out
text, trace = reason(question, backend='claude_cli')   # the other backend
```

```bash
python3 src/reason.py "your question" --trace
python3 src/campaign_reader.py "a free-text hypothesis" --max 15
```

Configure under `reason` in `config.json`, or by environment: `SLA_REASON_BACKEND`,
`SLA_REASON_MODEL`, `SLA_REASON_BASE_URL`, `SLA_REASON_TIMEOUT`, `SLA_REASON_MAX_TOKENS`. The
**API key is never stored in config** — set the variable named by `api_key_env`. Later sources
win: config, then environment, then explicit arguments.

This config is deliberately separate from `claude_bin` and from any calling system's model
settings. The campaign that asks a question and the library that answers it have different
budgets, and one shared setting means changing one changes the other by surprise.

## Schemas: enforced versus asked for

With `schema=`, the `openai` backend sends `response_format` and the **server** enforces it. The
CLI cannot, so there the schema is appended to the prompt and the answer is parsed but not
guaranteed. `trace['schema_enforced']` is the difference; a caller needing the guarantee should
check it rather than assume. Either way, a schema request whose answer is not JSON raises instead
of handing prose to a caller that will `json.loads` it somewhere far away.

One trap worth naming: `response_format` **together with tools** livelocks a reasoning model on
vLLM — it spends its whole token budget emitting nothing. `reason.py` never sends tools, which is
what makes the schema safe here. Do not add any.

## Reading the library from a campaign

`campaign_reader` offers `search` and `lookup`, and does not offer `add` or `report`.

The reason is specific. `paperlib.save_state` writes through a temp file and `os.replace`, so a
**reader** always sees one whole state, never half of one. What is missing is mutual exclusion
between **writers**: `state.json` is an unguarded read-modify-write of a couple of hundred
kilobytes, so two writers race and the loser's records vanish silently. A campaign writing
concurrently with the daily job is exactly that race. **Reading is safe today; writing needs a
lock that does not exist yet.**

So a campaign proposes and a human files. `search_for_hypothesis` returns candidates tagged
`web-new`, `web-have` or `corpus` — only `web-new` could be filed, and filing stays a human step
through the existing `/phone-a-paper` path.

The verbs run as a subprocess rather than an import, for two reasons: the campaign's process
never imports a module that is *able* to write, so a later refactor cannot quietly give it the
ability; and the verb appears literally in the argv, so what ran is auditable from a process
listing rather than inferred from which function was called.

## The query is a judgement, so it is recorded

A free-text hypothesis has to become terms a search engine answers. `propose_query` has a model
write them, under a schema that **requires a stated reason for the phrasing**, and returns that
reason and the full trace alongside the query. A reviewer asking why a paper is in the set — or
why an obvious one is missing — needs the query to answer it, and reconstructing one after the
fact is guesswork.

The system prompt tells the model it is writing a *query*, not an answer, and forbids inventing a
paper or a result. A model that answers from recall instead of searching has substituted itself
for the literature, which is the failure this whole path exists to avoid.

## Tests

```bash
python3 -m unittest discover -s tests
```

43 tests, stdlib only, no network and no model. Most of them assert what is **not** in a request,
since that is what would break if the `bypassPermissions` posture ever leaked back in. One test
stands up a real local HTTP server so the urllib path, the headers and the JSON are exercised
rather than mocked — every other test here would pass against a mock bearing no resemblance to an
HTTP request.

## Limits

- No live model is exercised by the tests. The first real call against a new endpoint can still
  fail on a model id or an auth scheme no test covers.
- `claude_cli` reads the user's own Claude Code credentials. That is fine for a job they start;
  for an unattended campaign, prefer `openai` with a key scoped to it.
- Nothing here rate-limits. A campaign that calls `reason` in a tight loop will hit whatever the
  endpoint enforces, and will see it as an HTTP error.
