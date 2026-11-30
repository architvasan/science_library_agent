# Obsidian integration (optional)

The agent works fine without Obsidian — reviews just live as Markdown under
`<library_dir>/_daily/Reviews/`. But if you keep notes in Obsidian, you can write
your reviews there and the agent will read them.

## Enable it
Point `vault_agent_dir` at a folder inside your vault (setup.py does this for you):

```bash
python3 scripts/setup.py \
  --library-dir ~/science_library \
  --vault-dir "~/Documents/MyVault/Paper Agent" \
  --vault-reviews-relpath "Paper Agent/Reviews" \
  --seed
```

`--vault-reviews-relpath` is the `Reviews` folder's path **relative to the vault
root** — it's only used so the generated `Paper Agent.base` filters to the right
folder.

This creates, inside the vault folder:
- `Reviews/` — one note per paper. The agent drops a stub for each recommendation.
- `Reviews.md` — optional quick one-line jots.
- `_templates/Paper Note.md` — copy to start a note on a paper you found.
- `Paper Agent.base` — a Bases table of all your review notes (status/verdict/subject).

## How the feedback loop works
1. Each run, the agent writes today's recommendation to `Recommendations.md` and a
   **stub note** in `Reviews/` with frontmatter (`status: to-read`, `verdict: `,
   subject, url, …) plus the abstract and a pitch.
2. You read the paper, open the stub, write under `## My Review`, and set `status`
   (`read` / `couldnt-obtain`) and `verdict` in the Properties panel.
3. You can also drop in notes on papers **you** found — any format. A plain prose
   note is fine; `enrich_notes.py` adds the frontmatter automatically (matching the
   subject by keywords, pulling the title from your first heading) **without
   touching your prose or any field you set**.
4. Next run, `read_reviews.py` turns all of that into a digest the agent reads to
   steer the next picks.

## Notes
- The review section heading is flexible: `## My Review`, `## Review`, or `### Review`
  all work; with no review heading, your whole note body is used.
- `status: couldnt-obtain` (or a "couldn't get it" line in `Reviews.md`) makes the
  next recommendation a replacement for that paper.
- **Bases** is a core Obsidian plugin (1.9+). On older versions, use community
  **Dataview** instead, or just browse the folder and use tags.
- The agent only ever reads/writes the configured folder — it never touches the
  rest of your vault.
