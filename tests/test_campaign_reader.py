#!/usr/bin/env python3
"""Tests for the read-only library surface a campaign may call.

The claim under test is a negative one -- that nothing here can write -- so most of these assert
what was NOT invoked. A campaign running unattended for hours beside the user's daily job must not
be able to damage a hand-curated corpus.
"""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'src'))

import campaign_reader as cr  # noqa: E402
from reason import ReasonError  # noqa: E402

CANDIDATES = {'candidates': [{'title': 'A', 'where': 'web-new'},
                             {'title': 'B', 'where': 'web-have'},
                             {'title': 'C', 'where': 'corpus'},
                             {'title': 'D', 'where': 'web-new'}]}


class _Ran:
    """Record the argv and write the result file the real tool would have written."""

    def __init__(self, payload=CANDIDATES, returncode=0):
        self.payload, self.returncode, self.commands = payload, returncode, []

    def __call__(self, command, **_):
        self.commands.append(command)
        if self.returncode == 0:
            out = Path(command[command.index('--out') + 1])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(self.payload))
        return mock.Mock(returncode=self.returncode, stdout='', stderr='refused')


class OnlyReadingVerbsExist(unittest.TestCase):

    def test_the_writing_verbs_are_not_offered(self):
        """`add` files papers into the corpus and `report` rewrites the dive history. Both are
        read-modify-write on state with no lock, which is the race this module exists to avoid."""
        self.assertEqual(cr.READ_VERBS, ('search', 'lookup'))
        for verb in ('add', 'report', 'remove', 'enrich'):
            with self.subTest(verb=verb), self.assertRaises(ValueError):
                cr._run(verb, [], None)

    def test_the_module_exposes_no_function_that_writes(self):
        public = {name for name in dir(cr) if not name.startswith('_')}
        self.assertFalse(public & {'add', 'report', 'save', 'write', 'do_add', 'do_report'})

    def test_a_refused_verb_never_reaches_a_subprocess(self):
        ran = _Ran()
        with mock.patch.object(cr.subprocess, 'run', ran):
            with self.assertRaises(ValueError):
                cr._run('add', [], None)
        self.assertEqual(ran.commands, [])


class TheVerbsThatAreOffered(unittest.TestCase):

    def test_search_passes_the_concept_terms_and_limit(self, ):
        ran = _Ran()
        with mock.patch.object(cr.subprocess, 'run', ran):
            cr.search('excitability class', terms=['f-I curve', 'bifurcation'], max_results=7)

        command = ran.commands[0]
        self.assertEqual(command[2], 'search')
        self.assertIn('excitability class', command)
        self.assertIn('f-I curve,bifurcation', command)
        self.assertIn('7', command)

    def test_lookup_resolves_a_named_paper(self):
        ran = _Ran()
        with mock.patch.object(cr.subprocess, 'run', ran):
            cr.lookup('Excitability and oscillations in barnacle muscle fiber')
        self.assertEqual(ran.commands[0][2], 'lookup')

    def test_the_verb_appears_literally_in_the_argv_so_a_log_shows_what_ran(self):
        """The reason this is a subprocess rather than an import: what ran is auditable from a
        process listing, not inferred from which function was called."""
        ran = _Ran()
        with mock.patch.object(cr.subprocess, 'run', ran):
            cr.search('x')
        self.assertIn('search', ran.commands[0])
        self.assertNotIn('add', ran.commands[0])

    def test_a_tool_failure_is_reported_rather_than_returned_as_no_results(self):
        """Nothing found and the search failing are different answers, and conflating them makes
        a campaign conclude the literature is silent when the tool simply broke."""
        with mock.patch.object(cr.subprocess, 'run', _Ran(returncode=2)):
            with self.assertRaisesRegex(cr.LibraryError, 'exited 2'):
                cr.search('x')

    def test_an_empty_result_is_an_answer_not_an_error(self):
        with mock.patch.object(cr.subprocess, 'run', _Ran(payload={'candidates': []})):
            self.assertEqual(cr.search('x')['candidates'], [])

    def test_results_land_in_the_scratch_directory_given(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(cr.subprocess, 'run', _Ran()):
                cr.search('x', scratch_dir=tmp)
            self.assertTrue((Path(tmp) / 'search.json').is_file())


class TheModelWritesTheQuery(unittest.TestCase):

    QUERY = {'concept': 'class I vs class II excitability onset',
             'terms': ['saddle-node', 'Hopf bifurcation'],
             'reasoning': 'the onset bifurcation is the quantity at stake'}

    def test_the_query_and_the_trace_that_produced_it_both_come_back(self):
        """A model-written query is a judgement, and a judgement with no record is not
        reviewable."""
        with mock.patch.object(cr, 'reason',
                               lambda *a, **k: (json.dumps(self.QUERY), {'backend': 'openai'})):
            query, trace = cr.propose_query('are the two classes distinguishable?')

        self.assertEqual(query['concept'], self.QUERY['concept'])
        self.assertEqual(trace['backend'], 'openai')

    def test_the_query_schema_demands_a_reason_for_the_phrasing(self):
        self.assertIn('reasoning', cr.QUERY_SCHEMA['required'])
        self.assertFalse(cr.QUERY_SCHEMA['additionalProperties'])

    def test_the_system_prompt_forbids_inventing_a_result(self):
        """The model is writing a QUERY. A model that answers the question instead has
        substituted its own recall for the literature, which is the failure this whole path
        exists to avoid."""
        self.assertIn('not an answer', cr.QUERY_SYSTEM)
        self.assertIn('Do not', cr.QUERY_SYSTEM)

    def test_an_empty_concept_is_refused(self):
        with mock.patch.object(cr, 'reason',
                               lambda *a, **k: (json.dumps({'concept': '  ', 'terms': [],
                                                            'reasoning': 'x'}), {})):
            with self.assertRaises(ReasonError):
                cr.propose_query('h')

    def test_the_whole_chain_attaches_the_query_and_counts_what_is_new(self):
        with mock.patch.object(cr, 'reason',
                               lambda *a, **k: (json.dumps(self.QUERY), {'model': 'm'})):
            with mock.patch.object(cr.subprocess, 'run', _Ran()):
                found = cr.search_for_hypothesis('are the two classes distinguishable?')

        self.assertEqual(found['query']['concept'], self.QUERY['concept'])
        self.assertEqual(found['query_trace']['model'], 'm')
        self.assertEqual(len(found['candidates']), 4)
        self.assertEqual(found['n_new'], 2)        # only `web-new` can be filed later, by a human
        self.assertEqual(found['verbs_used'], ['search'])
        self.assertTrue(found['wrote_nothing'])


if __name__ == '__main__':
    unittest.main()
