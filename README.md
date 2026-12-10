# science_library_agent

An autonomous literature agent that builds and curates a personal science library,
and hands you **one paper to read every day**. It runs on your own
[Claude Code](https://claude.com/claude-code) and learns from the reviews you write.

- **Seeds a corpus** of recent, relevant papers across subjects you define (~300 to start).
- **Adds N new papers a day** (default 10), de-duplicated against everything you already have.
- **Recommends one paper a day to actually read**, alternating between
  **biology-focused** and **method-development** papers.
- **Selects on five criteria** — subject relevance, reading clarity, scientific
  validity, excitement, and novelty — tuned by your feedback.
- **Learns from your reviews**: write a note per paper (plain Markdown, or in
  Obsidian), and the next day's picks adapt to what you liked, disliked, or couldn't get.

Metadata + abstracts are stored (no PDFs); paywalled papers are fair game — you
download the ones you want to read. The paper-fetching layer is **pure Python
standard library** (arXiv + Europe PMC), so the scheduled job has no dependencies
to break. The only external tool is the Claude Code CLI, used once a day for the
qualitative selection.

## How it works

```
                      ┌─────────────── scheduled daily (launchd / cron) ───────────────┐
  arXiv  ─┐           │  fetch_candidates  →  enrich_notes  →  read_reviews (digest)    │
  Europe  ├─ fetch ──▶│                                   ↓                              │
  PMC    ─┘           │          headless `claude -p`  (scores on 5 criteria,           │
                      │           reads your review digest, picks N + 1)                │
                      │                                   ↓                              │
                      │   add_papers → corpus metadata.jsonl + daily recommendation     │
                      └──────────────────────────────┬───────────────────────────────┘
                                                      ▼
                              you read the 1 recommendation, write a review
                                  (Markdown note; Obsidian optional)  ──┐
                                                      ▲                 │
                                                      └─────────────────┘  feeds tomorrow
```

## Requirements
- macOS or Linux, Python 3.9+ (standard library only — no `pip install` needed)
- [Claude Code](https://claude.com/claude-code) CLI (`claude`), authenticated
- Internet access (arXiv + Europe PMC APIs)

## Quickstart
```bash
git clone https://github.com/architvasan/science_library_agent.git
cd science_library_agent

# edit your fields first (or let setup copy the generic starter)
cp subjects.example.json subjects.json     # then edit subjects.json

# create the library, config, review folder, and scheduler; seed ~300 papers
python3 scripts/setup.py --library-dir ~/science_library --seed
```
Then enable the daily run (setup.py prints the exact commands):

**macOS (launchd):**
```bash
cp scripts/generated/com.sciencelibrary.agent.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.sciencelibrary.agent.plist
launchctl kickstart gui/$(id -u)/com.sciencelibrary.agent     # run once now (optional)
```
> Use `bootstrap`, not the deprecated `launchctl load` (which errors with
> `Load failed: 5: Input/output error` on recent macOS).

**Linux (cron):** add the line setup.py prints to `crontab -e`.

Run a full cycle any time without the scheduler:
```bash
scripts/daily_run.sh                 # fetch + enrich + digest + select + commit
scripts/daily_run.sh --fetch-only    # everything except the Claude step (no LLM, no cost)
```

Install the `/phone-a-paper` skill (concept → filed literature, in Claude Code):
```bash
python3 scripts/install_skill.py     # → ~/.claude/skills/phone-a-paper/, paths baked in
```

## Defining your subjects
Edit `subjects.json` (one folder per subject is created in the library):
```json
{
  "subjects": {
    "MachineLearning": {
      "class": "method",
      "sources": { "arxiv": { "cats": ["cs.LG","cs.AI"],
        "terms": ["foundation model","self-supervised learning"] } }
    },
    "Immunology": {
      "class": "bio",
      "sources": { "europepmc": { "terms": ["T cell receptor","antibody repertoire"] } }
    }
  }
}
```
- `class` is `bio` or `method` — used **only** to alternate the daily recommendation.
- `arxiv` (keyword + category) suits CS / physics / quantitative methods;
  `europepmc` (PubMed + bioRxiv/medRxiv, returns abstracts) suits the life sciences.
  A subject can use both.
- A real, worked 14-subject config is in `examples/subjects/protein-ml-hpc.json`.

## Writing reviews (the feedback loop)
Each run drops the day's pick into `Recommendations.md` and a **review stub** in the
`Reviews/` folder. Read the paper, then fill in your take:

```markdown
## My Review
Clear and genuinely novel, but the sample size is tiny — I'd want this at 1000×
the scale before trusting it.

## More like this
mechanistic interpretability of structure models

## Less like this
leaderboard-chasing benchmark papers
```
Set `status: read` / `verdict: liked` in the frontmatter (or Obsidian Properties).
You can also drop in notes on papers **you** found — plain prose works; it gets
enriched into a proper record automatically. `status: couldnt-obtain` makes the
next recommendation a replacement.

Using Obsidian? See [docs/obsidian.md](docs/obsidian.md).

## Dashboard (Netflix-style browse surface)
A local web app to browse your library and pick what to read next:

```bash
python3 src/serve_dashboard.py          # -> http://127.0.0.1:8787
```

Pure stdlib (`http.server`), **localhost-only**, run on demand (Ctrl-C to stop). It
reads your corpus / state / reviews **live on each request**, so it always reflects
the latest daily run and any review you just wrote — no rebuild step.

- **Hero** = today's Recommendation with its pitch + scores.
- **Shelves**: "Picked for you" (past recommendations), "On your reading list"
  (recommendations you haven't marked read), "Fresh from frontier journals" (live
  Cell/Nature/Science feed, 6h cache), and **one shelf per subject** (the library),
  all with procedural, subject-colored covers.
- **Every card shows a Hook** — a one-line "why interesting" tagline (falls back to
  the abstract's first sentence until backfilled; see `backfill_hooks.py`).
- **Search / Random / By title** (header): the box filters your library instantly as
  you type; **Search new** pulls papers live from arXiv + Europe PMC (same finders as
  the daily job, precise `AND` mode); **🎲 Random** draws a fresh random set across your
  subjects; **By title** does a typo-tolerant title lookup (Crossref + arXiv), so a
  misspelled title still finds the paper.
- **Click any card (or Today's recommendation) for the detail panel** — full "why
  interesting" blurb, the **full abstract** (scrollable), scores, **Open paper / PDF**,
  and the read-write actions below.
- **"✨ Recommend another"**: asks the real agent for a fresh pick on demand (optional
  free-text steer like "something controversial in biophysics"); it's logged like a
  daily recommendation and becomes the hero. Each click invokes the Claude CLI.

**Read-write actions (in each paper's popup)** — the catalog is where you work, not just
look (see [ADR 0003](docs/adr/0003-read-write-dashboard.md)):

- **📝 Notes** — create (if missing) and open the paper's review note. Obsidian users get
  an `obsidian://` deep link (set `obsidian_vault_name` in `config.json`); otherwise the
  note lives under `<library>/_daily/Reviews/` and opens in your default `.md` app. The
  popup also shows the **review you've written**, and a **Reviewed** shelf lists engaged
  papers.
- **✨ More like this** — asks the real agent for a paper similar to this one and records
  a **lineage** (parent → child) shown in the popup; a free **Related in your library**
  list sits alongside it.
- **➕ Add to library** — file a searched/looked-up paper into a subject; a fast local
  classifier **suggests the category** (pre-selected, override in the dropdown).
- **🗂 Move…** — reorganize a library paper into a different subject (never deletes).
- **＋ New category** (chip row) — create a subject; add search terms to let the daily job
  grow it, or leave them blank for a manual bucket.

- **⬇ Fetch new papers** (tab bar) — a large-scale, on-demand sweep: pulls fresh candidates
  across **all** your subjects and files the new ones into the corpus (deduped). It's a free,
  no-Claude version of the daily fetch, runs on a background thread with live progress, and only
  runs when you click it.
- **⚙ Settings** (tab bar) — choose which browser opens paper links (System default / Chrome /
  Brave / Firefox / Safari / Edge / Arc / custom bundle id), remembered across launches; applies
  in the desktop app and overrides the `PAPER_BROWSER_BUNDLE` env default below.
- **⤴ Share** — export a **dive**, a **category**, or a **single paper** (with your review notes)
  as two portable files written to `<library>/shared/`: a styled, **self-contained `.html`** your
  colleague opens in any browser — no app, no account, no Claude needed — and a `.md` to paste into
  Slack / email / a doc / Obsidian. A dive export leads with the **plan your agent proposed**. The
  Share button is on each dive report, on a filtered category, and in a paper's detail panel;
  "Reveal in Finder" (desktop app) opens the folder so you can attach the file. A **playlist**
  can be shared the same way.
- **🎵 Playlists** (tab) — Spotify-style custom collections that cut **across** subjects: a project
  list, a "for fun" queue, a re-read pile. A paper can be in many playlists, and playlists never
  fetch or move a paper's home subject. Add any paper from its detail popup (🎵 Playlist) — including
  a fresh search/frontier result, which gets filed into the library first. Sort a playlist by order
  added / title / year, or **drag to set a custom order**; rename, delete, or ⤴ Share it. Stored in
  `state["playlists"]`.
- **🛑 PubPeer integrity check** — every paper is checked against [PubPeer](https://pubpeer.com)
  (by DOI) as it's filed, so post-publication problems don't slip in unnoticed. It **flags, never
  blocks**: a paper is still added, but if PubPeer has it, the card and detail panel show a tier —
  **🛑 Retracted**, **⚠️ Concern raised**, or **💬 Commented** — with a link to the thread, so you
  judge for yourself. Tiers come from PubPeer's structured `updates` (retraction / expression-of-
  concern), not scraped sentiment — the same batch endpoint the official PubPeer browser extension
  uses, so no scraping or key is needed. Stored per-record as a `pubpeer` field; a **⚠️ Flagged · N**
  chip in the Library filter bar pulls up every flagged paper at once (grouped by subject). Toggle the
  check with `settings.pubpeer_check`. Sweep an existing library with `python src/pubpeer.py backfill`
  (add `--all` to re-check everything, e.g. to catch newly-posted retractions).

These write to your library/`subjects.json`/review folder/`state.json` locally; the unattended
daily job never uses them. You can also set a default browser for paper links (leaving your system
default alone) via the `PAPER_BROWSER_BUNDLE` env var, e.g. `com.brave.Browser`, for the desktop app.

### Native desktop app (macOS, optional)
Prefer a real app window over a browser tab? Build **PaperAgent.app** — the same
dashboard in its own window via Apple's WebKit (no browser), with a Dock/Launchpad icon:

```bash
python3 scripts/build_mac_app.py        # creates .venv-ui + PaperAgent.app
open PaperAgent.app                      # or double-click it in Finder
```

> **First launch (Gatekeeper):** this is an unsigned local build, so macOS may say
> *"PaperAgent.app cannot be opened because the developer cannot be verified."* Don't
> drag it to the Trash — **right-click (or Control-click) the app → Open → Open** once to
> approve it (on macOS 15+ use **System Settings → Privacy & Security → Open Anyway**).
> After that, a normal double-click works. You may also get a one-time prompt for access to
> your library folder — approve it. `open PaperAgent.app` from the terminal bypasses the
> prompt entirely.

The window starts the local server itself and is fully self-sufficient (search, random,
by-title, recommend, detail panels). This is the **only** part of the project that uses
third-party packages (`pywebview`, see `requirements-ui.txt`); they're isolated in a
dedicated `.venv-ui`, so the server and the scheduled daily job stay pure stdlib. A
compact **menu-bar** variant (`src/menubar_app.py`, needs `rumps`;
`build_mac_app.py --with-menubar`) is also available. Linux/other platforms keep the
browser dashboard above.

Design decisions are in [docs/adr/0001-local-web-app-over-static.md](docs/adr/0001-local-web-app-over-static.md),
[docs/adr/0002-native-desktop-window.md](docs/adr/0002-native-desktop-window.md), and
[docs/adr/0003-read-write-dashboard.md](docs/adr/0003-read-write-dashboard.md);
vocabulary in [GLOSSARY.md](GLOSSARY.md).

## `/phone-a-paper` skill (concept → filed literature)

A Claude Code skill (`skills/phone-a-paper/`) that turns a concept you're working on into
**real, filed literature**. Given a concept — a target, method, or claim — Claude dives the
local library *and* the live web (arXiv + Europe PMC + Crossref), curates the papers that
genuinely bear on it, files them into the corpus under a fitting category (creating one, with
auto-grown search terms, if none fits), records a **dive report**, and opens the dashboard to it.
The network pulls and corpus writes are done by a pure-stdlib engine, `src/literature_dive.py`,
reusing the same fetch/add layer as the daily job and the dashboard (one code path, no
reimplementation):

```bash
# pull candidates for a concept (arXiv + Europe PMC, precise AND-match + local corpus matches)
python3 src/literature_dive.py search --concept "allosteric kinase modulation" --out /tmp/lit.json
# resolve a known paper by (fuzzy) title to an addable record
python3 src/literature_dive.py lookup --title "Highly accurate protein structure prediction …"
# file the chosen candidates into a category (create it if missing)
python3 src/literature_dive.py add --from /tmp/lit.json --idx 0,2,5 --category NewTopic --create
# record a dive report (papers + why-each-helps + the plan) for the dashboard's Dives tab
python3 src/literature_dive.py report --from /tmp/dive.json
```

Claude curates between `search` and `add`; the engine never fabricates, dedups via the seen
index, and only ever appends. The **Dives** tab in the dashboard keeps every dive report — the
papers, *why each helps the task*, and the *plan* Claude drew up from them — and the app jumps
straight to a just-finished dive on launch. See `skills/phone-a-paper/SKILL.md` for install + usage.

## Layout
```
science_library_agent/            # this repo (the tool)
├── src/            paperlib.py, fetch_candidates.py, build_corpus.py,
│                   enrich_notes.py, read_reviews.py, add_papers.py,
│                   config_env.py, agent_prompt.md,
│                   serve_dashboard.py, recommend_now.py, backfill_hooks.py,
│                   literature_dive.py   (/phone-a-paper engine),
│                   share_export.py   (portable HTML/Markdown share files),
│                   playlists.py   (custom cross-subject collections),
│                   pubpeer.py   (PubPeer integrity check — flag retractions/concerns),
│                   desktop_app.py, menubar_app.py   (optional macOS UI)
├── skills/         phone-a-paper/   (Claude Code skill)
├── GLOSSARY.md, docs/adr/   (vocabulary + decisions)
├── scripts/        setup.py, install_skill.py, daily_run.sh, build_mac_app.py  (+ generated/)
├── docs/           obsidian.md, templates/
├── examples/       subjects/  (worked configs)
├── config.example.json, subjects.example.json

~/science_library/                # your library (configurable; gitignored if inside the repo)
├── <Subject>/metadata.jsonl      # the corpus — one JSON record per paper
├── .state/state.json             # seen-paper index, rec history, bio/method toggle
├── _daily/log/                   # run logs
└── _daily/Reviews/               # reviews (or your Obsidian folder, if configured)
```

## Tooling reference
| Command | Does |
|---|---|
| `scripts/setup.py` | one-time install: config, library, review folder, scheduler, optional seed |
| `scripts/daily_run.sh` | one full daily cycle (fetch → enrich → digest → select → commit) |
| `src/build_corpus.py --target-total N` | (re)build/top-up the corpus; idempotent |
| `src/fetch_candidates.py --out pool.json` | fetch a fresh candidate pool (debug) |
| `src/read_reviews.py` | print the current feedback digest |
| `src/enrich_notes.py [--dry-run]` | make free-form review notes database-ready |
| `src/serve_dashboard.py [--port N] [--no-open]` | the local Netflix-style dashboard (localhost web app) |
| `src/recommend_now.py [--steer "..."]` | one on-demand recommendation (same agent, recommendation-only) |
| `src/backfill_hooks.py [--dry-run]` | fill the per-paper `hook` tagline over an existing corpus |
| `scripts/build_mac_app.py [--dest DIR] [--with-menubar]` | build PaperAgent.app (native desktop window; macOS) |
| `src/desktop_app.py` | the dashboard in a native WebKit window (run by PaperAgent.app; needs `.venv-ui`) |
| `src/menubar_app.py` | optional macOS menu-bar launcher (needs `rumps`) |

All paths come from `config.json` (or `$SLA_CONFIG`). Re-running `setup.py` is safe.

## Notes & limits
- **Sources.** The keyword corpus comes from arXiv + Europe PMC. The daily
  *recommendation* also draws on **frontier-journal RSS feeds** (Cell/Nature/Science
  and families + bioRxiv — public, auth-free), so picks span frontier, novel,
  exciting, controversial and cross-field work, all steered by your reviews. Override
  the feed list with a `frontier_feeds` array in `config.json`. The "what's being
  discussed" signal is gathered via open-web search at recommendation time — the
  agent does **not** scrape LinkedIn (it blocks automation and forbids it in its ToS).
- Stores abstracts + metadata only, by design. Fetch PDFs yourself for papers you read.
- arXiv asks for ~3s between requests; a full fetch of many subjects takes a few minutes.
- The daily Claude step runs with `--permission-mode bypassPermissions` so it's
  unattended; it is scoped (`--add-dir`) to the library and (if set) the vault folder.
- On macOS the machine must be awake at the scheduled time (else it runs at next wake).

## License
MIT — see [LICENSE](LICENSE).
