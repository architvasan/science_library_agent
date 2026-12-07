# Glossary — science_library_agent

Canonical vocabulary for the agent and its dashboard. This is a glossary only;
implementation details do not belong here.

## Corpus
The full set of papers stored across the subject directories
(`<LibraryDir>/<Subject>/metadata.jsonl`). The **library** / **catalog**. In the
dashboard this is the browsable catalog.

## Recommendation
The agent's **single daily pick** — the one paper the user is meant to *read* that
day. It carries a written **pitch** ("Why today") and five scores. The newest
Recommendation is the dashboard **hero**; past Recommendations form the "Picked for
you" shelf. Not a synonym for "anything shown on the dashboard".

## Addition
The N papers appended to the Corpus each day to grow the library. Additions are not
read-worthy picks; they carry only a terse `reason`.

## Frontier item
A transient journal-RSS headline (Cell / Nature / Science and families + bioRxiv),
pulled live at run time. A source signal, not a stored Corpus paper. Cached to
`.state/latest_frontier.json` with a TTL.

## Review
The user's written feedback on a paper (a Markdown note, plain or in Obsidian), with
a `status` (read / couldnt-obtain) and `verdict` (loved / liked / meh / disliked).
Reviews steer future Recommendations.

## Pitch
The 2–4 sentence "Why today" prose the agent writes for a Recommendation. The full
why-blurb for the daily pick.

## Hook
A one-line "why this is an interesting read" tagline attached to *every* paper (the
`hook` field in `metadata.jsonl`). Written by the agent when a paper enters the
Corpus (backfillable over an existing corpus via `src/backfill_hooks.py`). Distinct
from the Pitch: the Hook is a short phrase on any card; the Pitch is the daily
Recommendation's full prose.

## Shelf
A horizontal, scrollable row of paper cards in the dashboard (the Netflix UI
primitive).

## Hero
The large banner at the top of the dashboard showing the current day's
Recommendation with its pitch.
