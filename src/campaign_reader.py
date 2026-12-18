#!/usr/bin/env python3
"""The library, read-only, for a long-running campaign to call.

A campaign is not a person at a keyboard. It runs unattended, for hours, possibly several
hypotheses at once, and it must not be able to damage a corpus the user curates by hand. So this
module exposes the two verbs that only read -- `search` and `lookup` -- and does not expose `add`
or `report` at all.

Why that matters here specifically: `paperlib.save_state` writes through a temp file and
`os.replace`, so a READER always sees one whole state, never half of one. What is missing is
mutual exclusion between WRITERS: state.json is a read-modify-write of a couple of hundred
kilobytes with no lock around it, so two writers race and the loser's records vanish silently. A
campaign writing concurrently with the user's daily job is exactly that race. Reading is safe
today; writing needs a lock that does not exist yet.

The verbs run as a SUBPROCESS rather than an import, for two reasons. The campaign's process
never imports a module that is able to write, so a later refactor cannot quietly give it the
ability. And the verb appears literally in the argv, so what ran is auditable from a process
listing or a log rather than inferred from which function was called.

    from campaign_reader import search_for_hypothesis
    found = search_for_hypothesis('Class I and Class II excitability are distinguishable ...')
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from reason import ReasonError, reason

HERE = Path(__file__).resolve().parent
DIVE = HERE / 'literature_dive.py'

# The allowlist. `add` files papers into the corpus and `report` rewrites the dashboard's dive
# history; both are read-modify-write on unlocked state, and neither is offered here.
READ_VERBS = ('search', 'lookup')

QUERY_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['concept', 'terms', 'reasoning'],
    'properties': {
        'concept': {'type': 'string',
                    'description': 'the search phrase: the specific claim, method or quantity, '
                                   'not a broad topic'},
        'terms': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 6,
                  'description': '2-4 precise extra terms that sharpen recall'},
        'reasoning': {'type': 'string',
                      'description': 'why this phrasing will find work that bears on the '
                                     'hypothesis, and what it deliberately excludes'},
    },
}

QUERY_SYSTEM = (
    'You turn a hypothesis into a literature search. arXiv is AND-matched, so an over-specific '
    'phrase returns nothing: name the quantity or mechanism at stake, not the whole hypothesis. '
    'Prefer the term a paper that measured this would have used in its own abstract. Do not '
    'invent a paper, an author or a result -- you are writing a QUERY, not an answer.'
)


class LibraryError(RuntimeError):
    """A library read that failed. Never raised for an empty result: nothing found is an answer."""


def _run(verb: str, args: list[str], scratch_dir: str | os.PathLike | None) -> dict:
    if verb not in READ_VERBS:
        raise ValueError(f'{verb!r} is not a read-only verb; this module offers {READ_VERBS}')

    scratch = Path(scratch_dir) if scratch_dir else Path(tempfile.mkdtemp(prefix='sla-read-'))
    scratch.mkdir(parents=True, exist_ok=True)
    out = scratch / f'{verb}.json'
    done = subprocess.run([sys.executable, str(DIVE), verb, *args, '--out', str(out)],
                          capture_output=True, text=True, check=False, timeout=300)
    if done.returncode != 0:
        raise LibraryError(f'literature_dive {verb} exited {done.returncode}: '
                           f'{(done.stderr or done.stdout)[:500]}')
    try:
        return json.loads(out.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise LibraryError(f'literature_dive {verb} wrote no readable result: {exc}') from None


def search(concept: str, *, terms: list[str] | None = None, max_results: int = 15,
           scratch_dir=None) -> dict:
    """Candidates for a concept, tagged `web-new`, `web-have` or `corpus`. Writes nothing."""
    args = ['--concept', concept, '--max', str(max_results)]
    if terms:
        args += ['--terms', ','.join(terms)]
    return _run('search', args, scratch_dir)


def lookup(title: str, *, scratch_dir=None) -> dict:
    """Resolve a paper you can name to an addable record. Writes nothing."""
    return _run('lookup', ['--title', title], scratch_dir)


def propose_query(hypothesis: str, **reason_kwargs) -> tuple[dict, dict]:
    """Have a model write the query, and keep what it wrote and why.

    The hypothesis is free text, so something has to turn it into terms a search engine answers.
    Doing that with a model rather than keyword extraction is the point -- but then the query is a
    judgement, and a judgement with no record is not reviewable. The trace is returned beside it.
    """
    text, trace = reason(
        f'Write a literature search for this hypothesis.\n\nHYPOTHESIS:\n{hypothesis}',
        schema=QUERY_SCHEMA, system=QUERY_SYSTEM, **reason_kwargs)
    query = json.loads(text)
    if not query.get('concept', '').strip():
        raise ReasonError('the model returned an empty search concept')
    return query, trace


def search_for_hypothesis(hypothesis: str, *, max_results: int = 15, scratch_dir=None,
                          **reason_kwargs) -> dict:
    """Hypothesis -> model-written query -> candidates, with the query and its trace attached.

    Returns the candidates AND how they were found. A later reviewer asking why a paper is in the
    set, or why an obvious one is missing, needs the query to answer it, and reconstructing a
    query after the fact is guesswork.
    """
    query, trace = propose_query(hypothesis, **reason_kwargs)
    found = search(query['concept'], terms=query.get('terms'), max_results=max_results,
                   scratch_dir=scratch_dir)
    candidates = found.get('candidates', found if isinstance(found, list) else [])
    return {
        'hypothesis': hypothesis,
        'query': query,
        'query_trace': trace,
        'candidates': candidates,
        'n_new': sum(1 for c in candidates if isinstance(c, dict) and c.get('where') == 'web-new'),
        'wrote_nothing': True,
        'verbs_used': ['search'],
    }


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('hypothesis')
    ap.add_argument('--max', type=int, default=15, dest='max_results')
    ap.add_argument('--scratch-dir')
    ap.add_argument('--backend')
    ap.add_argument('--model')
    args = ap.parse_args()

    try:
        result = search_for_hypothesis(
            args.hypothesis, max_results=args.max_results, scratch_dir=args.scratch_dir,
            **({'backend': args.backend} if args.backend else {}),
            **({'model': args.model} if args.model else {}))
    except (LibraryError, ReasonError, ValueError) as exc:
        print(f'{type(exc).__name__}: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(result, indent=1, default=str))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
