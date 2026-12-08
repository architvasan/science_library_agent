---
name: phone-a-paper
description: Turn a concept you're working on into real, filed literature. Takes the current question/idea (plus relevant memory), dives the local paper library AND the live web (arXiv + Europe PMC + Crossref) for papers that bear on it, files a curated set into the corpus under a fitting category (creating a new one if none fits), optionally opens the dashboard to show them, and reports the literature with why each paper helps. Use when you want supporting/adjacent literature for a concept, target, method, or claim — "phone a paper", "find me literature on X", "what's known about Y", "back this with papers".
---

# /phone-a-paper — concept → filed literature

Given a concept the user is working on, find the literature that bears on it, **file a curated set
into the paper corpus**, optionally show it in the dashboard, and report it. This runs in-session:
*you* are the agent that reads the concept, judges relevance, and chooses the category. A stdlib
engine does the network pulls and corpus writes; you do the thinking in between.

**Engine:** `$SLA_ROOT/src/literature_dive.py`, where `$SLA_ROOT` is your checkout of this repo.
Run it by absolute path (it imports its siblings `paperlib`/`serve_dashboard` from `src/`), with the
same `SLA_CONFIG` environment this repo's other scripts use so it reads your library. Put the
candidates JSON in a scratch/temp path, not in the repo.

Recommended behaviour (tune to taste): **add the curated set, then show it** rather than asking for
approval on every run, and **auto-create a new category** when none fits. Both are choices — if you'd
rather confirm the shortlist first, present the `web-new` candidates and file only on the user's pick.

## Steps

### 1. Fix the concept
- If the user gave an argument (`/phone-a-paper <concept>`), that's the concept.
- Otherwise distill it from the recent conversation — the specific target / method / claim, not a
  vague topic. State the concept you settled on in one line.
- Skim any configured memory for context and the user's standards before judging relevance; curate
  for genuine relevance over keyword overlap.

### 2. Dive
```
python3 "$SLA_ROOT/src/literature_dive.py" \
  search --concept "<concept>" --terms "<optional,comma,terms>" --max 15 --out <SCRATCH>/phone.json
```
- `--terms` sharpens recall; add 2–4 precise terms when the bare concept is thin. arXiv is AND-matched
  (precise), so a 1-result pull usually means the phrase was too specific — retry looser.
- Read `<SCRATCH>/phone.json`. Candidates are tagged `web-new` (not in the library — addable),
  `web-have` (already in it), `corpus` (an existing library paper that matches — context/lineage).
- For landmark papers you know by name that didn't surface, resolve them with
  `literature_dive.py lookup --title "<title>" --out <SCRATCH>/look.json`, then file from that file.
- A broad WebSearch is fine for orientation, but only arXiv/Europe PMC/Crossref records are addable
  (they carry title/abstract/doi/url) — route anything you find back through `lookup` to file it.

### 3. Curate
Pick the `web-new` candidates that genuinely help the concept — typically ~5–10, quality over count.
Read the abstracts; drop keyword-only matches. If nothing is genuinely relevant, **say so and stop** —
do not file filler. Note the `corpus`/`web-have` matches: they show what the library already holds.

### 4. Choose the category
- If `suggested_category` (or another existing one in `subject_names`) genuinely fits, use it.
- Otherwise create one: a `CamelCase` name in the project's convention and a `--class` (`method` for
  ML/computational/algorithmic, `bio` for biology/biophysics). New categories auto-grow — the engine
  derives search terms from the name so the daily job keeps feeding it.

### 5. File them
```
python3 "$SLA_ROOT/src/literature_dive.py" add --from <SCRATCH>/phone.json \
  --idx <chosen,idx,list> --category <Name> [--create --class method|bio]
```
The engine dedups via the seen index (`added` may be < requested if some were already stored).

### 6. Record the dive report (this is what opens in the app)
Write a dive JSON and record it — this becomes a **Dives** tab entry in the dashboard: the papers,
**why each helps the task**, and the **plan you'll follow**. Build `<SCRATCH>/dive.json`:
```json
{
  "concept": "<the concept>",
  "task": "<one line: what the user was actually working on>",
  "category": "<Name>", "category_created": true,
  "papers": [ {"title":"…","why":"how THIS paper helps the task (tie it to the task, not a summary)",
               "url":"…","doi":"…","year":2024,"source":"…"} ],
  "plan": ["step 1 you'll take based on these papers", "step 2", "…"]
}
```
Pull each paper's title/url/doi/year/source from the candidates you filed; write the `why` and `plan`
yourself. Then:
```
python3 "$SLA_ROOT/src/literature_dive.py" report --from <SCRATCH>/dive.json
```
This appends the dive (history kept, newest first) and marks it so the dashboard jumps straight to it
on next launch. The `plan` is the heart of it — concrete next steps, not a recap.

### 7. Open the dashboard (lands on the new dive)
The page loads its data on boot, so (re)launch the viewer and it opens straight to this dive's report
in the **Dives** tab (which persists to revisit): the desktop app
(`python3 "$SLA_ROOT/src/desktop_app.py"`, needs the UI venv) or the plain server
(`python3 "$SLA_ROOT/src/serve_dashboard.py"`, open the printed localhost URL). If a window is already
open, its ⟳ Refresh button / refocusing loads the new dive into the Dives tab, but only a (re)launch
auto-jumps to it.

### 8. Report in chat
Also summarize: the papers you filed with a one-line **why it helps** for each, the category (say if
you created it), the **plan**, and what the library already had (the corpus matches). Be honest about
coverage gaps and anything you couldn't find.

## Guardrails
- Only `web-new` papers get filed; never fabricate a paper, DOI, or abstract. Everything filed comes
  from a real fetch/lookup record.
- All writes go through the engine (atomic, deduped, never destructive). Don't hand-edit `metadata.jsonl`.
- The search is scoped to the categories the library already tracks, so results stay in your domains.

## Installing this skill
Run the installer from your checkout — it copies this skill to `~/.claude/skills/phone-a-paper/` and
bakes in the absolute `$SLA_ROOT` path so it works from any working directory:
```
python3 scripts/install_skill.py                 # --dest ./.claude/skills for a project-scoped skill
python3 scripts/install_skill.py --config ~/my/config.json   # if your config lives elsewhere
```
(Manual alternative: copy this directory to `~/.claude/skills/phone-a-paper/` and replace the
`$SLA_ROOT` references above with the absolute path to your checkout.)
