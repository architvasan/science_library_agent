#!/usr/bin/env python3
"""On-demand recommendation: pick ONE new paper to read right now, without waiting
for the 07:30 daily run and without adding 10 papers to the corpus.

It invokes the SAME headless agent the daily run uses (claude -p), but in a
recommendation-only mode: the agent reads the review digest (the user's feedback =
the recommender), the state (to alternate bio/method and avoid repeats), the cached
frontier feed, and an optional free-text STEER, then picks + verifies ONE paper and
commits it via add_papers.py (picks:[]). The delivered rec is logged like any daily
recommendation (rec_history, Recommendations.md, a review stub), so it shows up in
the dashboard's hero + "Picked for you" and feeds the review loop.

    python3 _system/recommend_now.py                      # review-driven pick
    python3 _system/recommend_now.py --steer "something controversial in biophysics"

Used by the dashboard's "Recommend another" button (serve_dashboard.py /api/recommend).
"""
import argparse, json, os, subprocess, sys, tempfile
from shutil import which
import paperlib as P

ADD_CMD = f"{P.PYTHON_BIN} {os.path.join(P.REPO_ROOT, 'src', 'add_papers.py')}"

PROMPT = """POOL={pool}
DIGEST={digest}
STATE_PATH={state}
FRONTIER={frontier}
ADD_CMD={add_cmd}
STEER={steer}

You are the paper agent, invoked ON DEMAND to recommend ONE new paper to read right
now (NOT the full daily run). Do NOT add any papers to the corpus.

1. Read DIGEST (the user's own reviews — the PRIMARY steering signal) and STATE_PATH
   (`rec_history` so you never repeat a past recommendation; `last_rec_class`).
2. If STEER is non-empty, it is the user's explicit request for THIS pick (a topic, a
   mood, a flavor) — honor it above the default alternation. If STEER is empty, today's
   class = the opposite of `last_rec_class`.
3. Pick the single most worth-reading paper. Draw from: the cached FRONTIER feed (JSON
   at the FRONTIER path — Cell/Nature/Science + families, bioRxiv), a WebSearch for
   what's exciting/debated right now, or a known landmark. It does NOT need to be in any
   pool. Favor genuinely NEW methods or a fresh biophysical way of seeing over
   application/demo papers, even from top labs. Aim for the frontier/novel/exciting/
   controversial/cross-field mix — all filtered through the reviews.
4. Do not repeat anything in `rec_history`. Apply an author-diversity preference (don't
   just echo groups that dominate the corpus) unless a review asks otherwise.
5. VERIFY the paper exists before recommending it: confirm title/authors/journal/date/DOI
   via the open Crossref (api.crossref.org/works/<doi>) or Europe PMC REST API (publisher
   pages block automated fetch). Never recommend a paper you could not verify.
6. Write {decisions} with EMPTY picks and the recommendation, exactly:
   {{"picks": [], "recommendation": {{"title":"...","authors":["..."],"year":2026,
     "url":"...","doi":null,"subject":"<one of the corpus subjects>","class":"bio"|"method",
     "source":"...","abstract":"...",
     "hook":"<one short phrase (<=120 chars): why this is an interesting read>",
     "pitch":"<2-4 sentences: why THIS paper, right now, for this user>",
     "scores":{{"relevance":5,"clarity":4,"validity":5,"excitement":5,"novelty":4}},
     "replaces": null}}}}
7. Then run exactly:  {add_cmd} --in {decisions}
8. Print one line: the recommended title + class.
"""


def recommend(steer="", timeout=360):
    """Run one on-demand recommendation. Returns (ok, rec_or_error)."""
    claude = P._CFG.get("claude_bin") or which("claude") or next(
        (c for c in (os.path.expanduser("~/.claude/local/claude"),
                     os.path.expanduser("~/.local/bin/claude"),
                     "/opt/homebrew/bin/claude") if os.path.exists(c)), None)
    if not claude:
        return False, {"error": "claude CLI not found (set claude_bin in config.json)"}

    # fresh inputs
    digest_txt, _ = P.build_review_digest()
    P.frontier_cached(force=False)      # ensure the cache exists (<=6h old)
    tmp = tempfile.mkdtemp(prefix="recnow_")
    digest = os.path.join(tmp, "digest.md")
    decisions = os.path.join(tmp, "decisions.json")
    with open(digest, "w") as f:
        f.write(digest_txt)

    before = len(P.load_state().get("rec_history", []))
    prompt = PROMPT.format(pool="(none — on-demand)", digest=digest, state=P.STATE_PATH,
                           frontier=P.FRONTIER_CACHE, add_cmd=ADD_CMD, steer=steer or "",
                           decisions=decisions)
    add_dirs = ["--add-dir", P.LIBRARY_DIR]
    if P.VAULT_AGENT_DIR != P.DAILY_DIR:          # Obsidian vault configured -> scope it in too
        add_dirs += ["--add-dir", P.VAULT_AGENT_DIR]
    try:
        r = subprocess.run(
            [claude, "-p", prompt, "--permission-mode", "bypassPermissions",
             "--allowedTools", "Read", "Write", "Bash", "WebSearch", "Glob", "Grep",
             *add_dirs],
            capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, {"error": "recommendation timed out (agent took too long)"}

    state = P.load_state()
    hist = state.get("rec_history", [])
    if len(hist) > before:              # a new rec was delivered
        return True, hist[-1]
    return False, {"error": "no recommendation was produced",
                   "detail": (r.stdout or r.stderr or "")[-400:]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--steer", default="")
    ap.add_argument("--timeout", type=int, default=360)
    args = ap.parse_args()
    ok, res = recommend(args.steer, timeout=args.timeout)
    print(json.dumps({"ok": ok, "recommendation": res}, indent=2, ensure_ascii=False))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
