# 1. Local web app for the dashboard, not a static HTML file

Date: 2026-12-04
Status: Accepted

## Context

The agent needed a browsable "Netflix-style" dashboard over the Corpus (one shelf
per subject) with the daily Recommendation as a hero, review badges, and search. The
rest of the system is deliberately **pure-stdlib, zero-dependency** so the unattended
scheduled job cannot break on a missing package, and it is **display-only** (the
dashboard surfaces the agent's decisions; it does not re-compute recommendations).

A **static HTML file** regenerated each day would be zero-maintenance and offline.
That holds until one requirement: the user wants to **type a phrase and pull *new*
papers** from arXiv / Europe PMC / frontier journals on demand, and to **ask for a
new recommendation** from the page. A static file cannot fetch live or run the agent;
those need a running process.

## Decision

Build a **local web app** served by Python's stdlib `http.server`
(`src/serve_dashboard.py`), bound to **`127.0.0.1` only**, launched on demand (not an
always-on daemon). It reads `metadata.jsonl` / `state.json` / the review notes live
on each request, caches the frontier feed with a 6h TTL, exposes a search box that
filters the local Corpus instantly *and* pulls new literature live (same `fetch_arxiv`
/ `fetch_europepmc` as the daily finder, in `match="and"` mode for precision), and a
`POST /api/recommend` that runs the real agent in recommendation-only mode
(`src/recommend_now.py`). No Flask — stdlib only, to preserve the zero-dependency
rule. The app stays **read-only toward the review notes**; reviewing continues in the
user's notes/Obsidian.

## Consequences

- **Good:** live keyword literature search and on-demand recommendations in-page;
  always-fresh data (picks up the daily run and new reviews with no rebuild); still
  zero third-party deps; still private (localhost-bound).
- **Cost:** it is a process the user starts (`serve_dashboard.py`) rather than a file
  they double-click; a port (8787) is occupied while running; each on-demand
  recommendation invokes the Claude CLI (tokens, ~1–2 min).
- **Reversibility:** moderate. Render logic is reusable, but reverting to a static
  file would give up live search + on-demand recs, and moving to Flask would add a
  dependency and rewrite the request handling.
- **Deferred (TODO):** (1) in-page review write-back alongside note editing — needs
  single-writer handling; (2) porting from stdlib `http.server` to Flask once
  routing/templating outgrows the handler.
