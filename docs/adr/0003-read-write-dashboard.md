# 3. The dashboard becomes read-write (reviews, lineage, organization)

Date: 2026-12-08

Status: Accepted

## Context

ADR 0001 built the dashboard as a **display-only** window onto the corpus: it reads
`metadata.jsonl` / state / review notes live on every request, cards link out, and all
*writing* (reviews, organization) happens elsewhere — in Obsidian for reviews, in the
config/daily job for the corpus. ADR 0002 kept that stance when it added the native
desktop window.

In use, that boundary became friction. The reader is sitting in front of the catalog
and wants to act on a paper *from there*: start a review, see the review they already
wrote, pull up what a paper is related to or descended from, file a paper they just
found, fix a wrong category, or spin a new category — without dropping to a terminal,
editing JSON, or alt-tabbing to Obsidian first.

## Decision

Make the dashboard **read-write**, through a small set of localhost-only `POST`
endpoints in `serve_dashboard.py` backed by write helpers in `paperlib.py`. The daily
unattended job does **not** use any of them; it is unchanged. Six capabilities:

1. **Open/create a review note** (`/api/open_note`): ensure a review stub exists for
   *any* paper (not just a daily rec) and open it. For Obsidian users it returns an
   `obsidian://` deep link (needs `obsidian_vault_name` in config); otherwise the note
   lives under `<library>/_daily/Reviews/` and opens via the OS default `.md` handler.
2. **Show the review in the popup** (`/api/paper`): the detail panel displays the
   written review, status/verdict, and "more/less like this".
3. **A "Reviewed" shelf** of papers that have been engaged with.
4. **"More like this" + lineage** (`/api/recommend_similar`): asks the real agent
   (reusing `recommend_now`) for a paper similar to one already read, and records a
   parent→child **lineage** (`state.lineage`) shown in the popup. A *free* keyword
   "Related in your library" list sits alongside it for a zero-cost option.
5. **Add a category** (`/api/add_subject`): create a subject (+ its corpus dir); with
   search terms the daily job grows it, without them it is a manual bucket.
6. **Reorganize** (`/api/move_paper`): move a record between subjects' `metadata.jsonl`
   (never a destructive delete); gated in the UI to real corpus papers.

Plus two follow-ons in the same spirit: **file a searched paper into the library** with
a fast, free category **suggestion** the user can override (`/api/add_to_library` +
`suggest_subject`), and making **Today's recommendation** (the hero) open the same
detail popup as every other card.

## Consequences

- **Good:** the catalog is now where you *work*, not just look — reviewing, organizing,
  and growing the library happen in place. Still localhost-only; the daily job and the
  server stay pure stdlib; Obsidian stays optional (notes degrade to the local `_daily`
  folder + file open).
- **Cost / risk:** the server now mutates `metadata.jsonl`, `subjects.json`,
  `state.json`, and the review folder. Writes are kept safe (atomic temp-file rewrites;
  move appends-then-rewrites and never deletes; `add_*` dedups via the seen index). It is
  still a single-user localhost tool with no auth — appropriate for a personal dashboard,
  not for exposing to a network.
- **Key gotcha (encoded in code):** moves/adds key papers by `norm_key` (prefers
  doi > id > title). A dashboard card must therefore send its `id`/`doi`/`url`, not just
  the title, or the key won't match the stored record. The in-page forms do.
- **Reversibility:** easy. The endpoints are additive; deleting them returns the
  dashboard to the display-only behavior of ADR 0001/0002. No data migration.
