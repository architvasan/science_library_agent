#!/usr/bin/env python3
"""Local web dashboard for the Claude_Suggestions paper agent — a Netflix-style
browse surface over the Corpus, with the daily Recommendation as a hero.

Pure Python standard library only (http.server), to keep the zero-dependency rule
that protects the unattended daily job. Run it on demand:

    python3 _system/serve_dashboard.py          # -> http://127.0.0.1:8787
    python3 _system/serve_dashboard.py --port 9000 --no-open

It binds to 127.0.0.1 ONLY (never the network). It reads metadata.jsonl /
state.json / the Obsidian Reviews live on each request, so it always reflects the
latest daily run and any review you just wrote. Frontier headlines are served from
a 6h cache. The search box filters the local library instantly and (on Enter) pulls
NEW papers live from arXiv + Europe PMC into a results shelf (display-only).

Design decisions: see docs/adr/0001-local-web-app-over-static.md
Vocabulary:          see GLOSSARY.md
TODO (deferred): in-page review write-back to Obsidian; optional Flask port.
"""
import argparse, json, os, re, threading, webbrowser
import urllib.parse
import concurrent.futures as cf
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import paperlib as P
import recommend_now

# ------------------------------------------------------------------ data loading
_norm = lambda s: re.sub(r"[^a-z0-9]", "", (s or "").lower())


def load_corpus():
    """Every stored paper across the 14 subjects, newest-added first per subject."""
    subjects = P.load_subjects()
    out = []
    for name, cfg in subjects.items():
        p = P.metadata_path(name)
        if not os.path.exists(p):
            continue
        recs = []
        with open(p) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:  # noqa
                    continue
                recs.append(r)
        recs.sort(key=lambda r: (r.get("added_at") or "", r.get("year") or 0), reverse=True)
        out.append({"name": name, "class": cfg.get("class", "method"), "papers": recs})
    return out


def reviews_index():
    """Map normalized-title -> {status, verdict} from the Obsidian Reviews folder."""
    idx = {}
    for _path, fm, body in P.iter_review_notes():
        title = fm.get("title") or ""
        if not title:
            continue
        verdict = (fm.get("verdict") or "").strip()
        status = (fm.get("status") or "").strip().lower()
        idx[_norm(title)] = {"status": status, "verdict": verdict,
                             "reviewed": bool(P.note_is_reviewed(fm, body))}
    return idx


_REC_BLOCK = re.compile(
    r"^##\s+(?P<date>\d{4}-\d{2}-\d{2})\s+—\s+recommendation\s+\((?P<cls>\w+)\)\s*$"
    r"(?P<body>.*?)(?=^##\s+\d{4}-\d{2}-\d{2}\s+—|\Z)", re.S | re.M)


def past_recommendations():
    """Parse Recommendations.md for the rich fields (pitch + scores) that
    rec_history lacks. Returns newest-first list of recommendation dicts."""
    path = P.VAULT_REC_FILE
    if not os.path.exists(path):
        return []
    try:
        with open(path) as f:
            text = f.read()
    except Exception:  # noqa
        return []
    out = []
    for m in _REC_BLOCK.finditer(text):
        body = m.group("body")
        tm = re.search(r"\*\*(.+?)\*\*", body)
        title = tm.group(1).strip() if tm else ""
        why = re.search(r"\*\*Why today:\*\*\s*(.+?)\n\n", body, re.S)
        link = re.search(r"Link:\s*(\S+)", body)
        subj = re.search(r"Subject area:\s*(.+)", body)
        authline = re.search(r"\*\*.+?\*\*\s*\n(.+?)\n", body)
        scores = {}
        sm = re.search(r"_Scores \(1-5\):\s*(.+?)_", body)
        if sm:
            for pair in sm.group(1).split(","):
                if ":" in pair:
                    k, _, v = pair.partition(":")
                    try:
                        scores[k.strip()] = int(v.strip())
                    except ValueError:
                        pass
        out.append({
            "date": m.group("date"), "class": m.group("cls"), "title": title,
            "pitch": (why.group(1).strip() if why else ""),
            "url": (link.group(1) if link else ""),
            "subject": (subj.group(1).strip() if subj else ""),
            "authors_line": (authline.group(1).strip() if authline else ""),
            "scores": scores,
        })
    return out


def build_payload():
    corpus = load_corpus()
    revs = reviews_index()
    recs = past_recommendations()
    state = P.load_state()

    def review_of(title):
        return revs.get(_norm(title), {})

    # annotate corpus cards with hook + review badge
    total = 0
    for shelf in corpus:
        for r in shelf["papers"]:
            total += 1
            r["hook"] = P.hook_for(r)
            r["review"] = review_of(r.get("title", ""))
            # keep payload lean: drop the big duplicate field
            r.pop("summary", None)

    for r in recs:
        r["review"] = review_of(r.get("title", ""))

    hero = recs[0] if recs else None
    picked = recs[1:] if len(recs) > 1 else []
    reading_list = [r for r in recs
                    if (r.get("review", {}).get("status") or "to-read") not in ("read",)
                    and not r.get("review", {}).get("reviewed")]
    reading_list.sort(key=lambda r: r.get("date", ""))     # oldest unreviewed first

    n_reviewed = sum(1 for v in revs.values() if v.get("reviewed"))
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "hero": hero,
        "picked": picked,
        "reading_list": reading_list,
        "subjects": corpus,
        "stats": {"papers": total, "subjects": len(corpus),
                  "reviews": n_reviewed, "daily_runs": state.get("daily_runs", 0),
                  "recommendations": len(recs)},
    }


# ------------------------------------------------------------------ live search
# Uses the SAME fetch layer as the daily candidate finder (fetch_candidates.py):
# paperlib.fetch_arxiv + paperlib.fetch_europepmc. The free-text phrase is split
# into terms and run exactly like a subject's configured terms; arXiv is scoped to
# the union of the categories your subjects already search, so results stay in your
# domains. One code path, no reimplementation.
_SEARCH_STOP = {"the", "and", "for", "with", "from", "via", "using", "use", "of", "in",
                "on", "to", "a", "an", "new", "novel", "based", "approach", "method",
                "methods", "model", "models", "learning", "deep"}


def _tokens(phrase):
    return [w for w in re.split(r"\s+", phrase.strip()) if len(w) > 1]


def _sig_tokens(phrase):
    """Content words that a result must actually contain (drops stopwords/filler)."""
    return [t.lower() for t in _tokens(phrase)
            if len(t) > 2 and t.lower() not in _SEARCH_STOP]


def _match(r, sig):
    """(# sig tokens in title+abstract, # in title), WORD-BOUNDARY matched so
    'base' doesn't match 'cell-based'/'database'. Used to AND-filter and rank."""
    title = (r.get("title") or "").lower()
    text = title + " " + (r.get("abstract") or "").lower()
    def hit(t, s):
        return 1 if re.search(r"\b" + re.escape(t) + r"\b", s) else 0
    return sum(hit(t, text) for t in sig), sum(hit(t, title) for t in sig)


def _safe(fn, *a, **k):
    """Call an upstream fetcher, swallowing network errors into an empty list so one
    dead source never 500s the dashboard."""
    try:
        return fn(*a, **k)
    except Exception:  # noqa
        return []


def _bounded(fut, timeout=35):
    """Result of a future, or [] if it didn't finish in time (a slow/throttled source
    returns nothing rather than hanging the request)."""
    try:
        return fut.result(timeout=timeout)
    except Exception:  # noqa  (TimeoutError -> partial results)
        return []


def _all_arxiv_cats():
    cats = set()
    for cfg in P.load_subjects().values():
        for c in cfg.get("sources", {}).get("arxiv", {}).get("cats", []):
            cats.add(c)
    return sorted(cats)


def literature_search(phrase):
    phrase = (phrase or "").strip()[:160]
    if not phrase:
        return {"query": "", "results": []}
    terms = _tokens(phrase) or [phrase]

    # arXiv and Europe PMC in parallel (same daily-finder functions, just not serial).
    # Each is bounded so one slow/throttled source can't hang the search box; whatever
    # arrived in time is returned, the orphan fetch finishes harmlessly in the pool.
    ex = cf.ThreadPoolExecutor(max_workers=2)
    # match="and": every query word must be present -> precise results, not OR-noise
    fa = ex.submit(_safe, P.fetch_arxiv, _all_arxiv_cats(), terms, 15, 3.0, "and")
    fp = ex.submit(_safe, P.fetch_europepmc, terms, 15, 2023, 1.0, "and")
    ax, pm = _bounded(fa), _bounded(fp)
    ex.shutdown(wait=False, cancel_futures=True)
    seen_corpus = P.load_state().get("seen", {})
    sig = _sig_tokens(phrase)
    cand, seen = [], set()
    for r in (ax + pm):
        if not r.get("abstract"):
            continue
        k = P.norm_key(r)
        if k in seen:
            continue
        seen.add(k)
        nt, ntitle = _match(r, sig)
        r["_nt"], r["_ntitle"] = nt, ntitle
        r["in_corpus"] = k in seen_corpus
        r["hook"] = P.hook_for(r)
        r["relevance"] = round((nt + 0.5 * ntitle) / max(1, len(sig)), 2)
        cand.append(r)

    # Precision: require ALL significant query words (AND), not just any. Relax to
    # all-but-one only if the strict set is thin, so a good query isn't drowned in the
    # OR-recall noise that made unrelated papers rank highly.
    if sig:
        need = len(sig)
        kept = [r for r in cand if r["_nt"] >= need]
        if len(kept) < 5:
            kept = [r for r in cand if r["_nt"] >= max(1, need - 1)]
    else:
        kept = cand
    kept.sort(key=lambda r: (r["_nt"], r["_ntitle"], r.get("date") or ""), reverse=True)
    for r in kept:
        r.pop("_nt", None)
        r.pop("_ntitle", None)
    return {"query": phrase, "label": "Search: " + phrase, "results": kept[:24]}


# -------------------------------------------------------------- random fresh pull
def random_papers(cats_sel=None, n=15):
    """A random set of NEW (not-yet-seen) papers, pulled fresh from the same sources
    as the daily finder. `cats_sel` restricts to those subjects; None = all subjects.

    Kept to at most two upstream calls (one arXiv over the union of selected
    categories, one Europe PMC over a sample of the bio terms) so it stays fast and
    polite regardless of how many subjects are selected; the result is shuffled."""
    import random
    subjects = P.load_subjects()
    sel = ({k: v for k, v in subjects.items() if k in cats_sel}
           if cats_sel else subjects)
    if not sel:                                   # unknown category names -> fall back to all
        sel = subjects
    arxiv_cats, arxiv_terms, epmc_terms = set(), [], []
    for cfg in sel.values():
        src = cfg.get("sources", {})
        ax = src.get("arxiv", {})
        for c in ax.get("cats", []):
            arxiv_cats.add(c)
        arxiv_terms += ax.get("terms", [])
        epmc_terms += src.get("europepmc", {}).get("terms", [])
    random.shuffle(arxiv_terms)
    random.shuffle(epmc_terms)
    at, et = arxiv_terms[:12], epmc_terms[:12]    # a random slice of the vocab each call

    ex = cf.ThreadPoolExecutor(max_workers=2)
    fa = ex.submit(_safe, P.fetch_arxiv, sorted(arxiv_cats), at, 40, 3.0, "or") if at else None
    fp = ex.submit(_safe, P.fetch_europepmc, et, 40, 2023, 1.0, "or") if et else None
    ax_res = _bounded(fa) if fa else []
    pm_res = _bounded(fp) if fp else []
    ex.shutdown(wait=False, cancel_futures=True)

    seen = P.load_state().get("seen", {})
    pool, got = [], set()
    for r in (ax_res + pm_res):
        if not r.get("abstract"):
            continue
        k = P.norm_key(r)
        if k in seen or k in got:                 # exclude what you've already got / been shown
            continue
        got.add(k)
        r["hook"] = P.hook_for(r)
        r["in_corpus"] = False
        pool.append(r)
    random.shuffle(pool)
    scope = ", ".join(sorted(cats_sel)) if cats_sel else "all categories"
    return {"label": "🎲 Random fresh papers · " + scope, "results": pool[:n]}


# ------------------------------------------------------------- fuzzy title lookup
_JATS = re.compile(r"<[^>]+>")


def _crossref_by_title(q, rows=20):
    """Typo-tolerant TITLE search via Crossref (indexes journals + arXiv/bioRxiv
    DOIs). query.title (not query.bibliographic) is what actually ranks the paper
    you named first. Returns records in the dashboard's shape."""
    params = urllib.parse.urlencode({
        "query.title": q, "rows": rows,
        "select": "title,author,issued,DOI,URL,abstract,container-title"})
    data = P._get("https://api.crossref.org/works?" + params)
    j = json.loads(data)
    out = []
    for it in j.get("message", {}).get("items", []):
        title = P._clean(" ".join(it.get("title") or []))
        if not title:
            continue
        auth = [" ".join(x for x in (a.get("given"), a.get("family")) if x)
                for a in (it.get("author") or [])]
        dp = (it.get("issued") or {}).get("date-parts") or [[]]
        year = dp[0][0] if dp and dp[0] else None
        doi = it.get("DOI")
        url = it.get("URL") or (f"https://doi.org/{doi}" if doi else "")
        abstract = P._clean(_JATS.sub(" ", it.get("abstract") or ""))
        out.append({
            "id": "doi:" + (doi or title[:24]),
            "title": title, "abstract": abstract, "authors": auth[:12],
            "year": year, "date": str(year or ""), "source": "crossref",
            "url": url, "doi": doi,
            "container": P._clean(" ".join(it.get("container-title") or [])),
        })
    return out


def title_lookup(q):
    """Resolve a (possibly misspelled) title to real papers. Crossref does the
    typo-tolerant retrieval; difflib re-ranks by closeness to what you typed; arXiv
    backfills if Crossref is thin. Each hit is flagged if already in your library."""
    import difflib
    q = (q or "").strip()[:200]
    if not q:
        return {"label": "", "results": []}
    seen = P.load_state().get("seen", {})

    def ratio(r):
        return difflib.SequenceMatcher(None, q.lower(), (r.get("title") or "").lower()).ratio()

    def annotate(r):
        r["in_corpus"] = P.norm_key(r) in seen
        r["hook"] = P.hook_for(r)
        r["_score"] = round(ratio(r), 3)

    res = _safe(_crossref_by_title, q, 20)
    for r in res:
        annotate(r)
    if len({_norm(r.get("title")) for r in res}) < 3:   # thin -> add an arXiv pass
        ax = _safe(P.fetch_arxiv, _all_arxiv_cats(), _tokens(q), 10, 3.0, "or")
        for r in ax:
            annotate(r)
        res += ax
    # Dedup by normalized TITLE, not DOI: Crossref returns the same paper under many
    # DOIs (preprint, versions, reprints) and norm_key keys on DOI, so title-dedup is
    # what actually collapses them. Keep the closest-titled copy, preferring one that
    # carries an abstract then a link.
    best = {}
    for r in res:
        k = _norm(r.get("title"))
        if not k:
            continue
        cur = best.get(k)
        better = (cur is None or r["_score"] > cur["_score"]
                  or (r["_score"] == cur["_score"]
                      and (bool(r.get("abstract")), bool(r.get("url")))
                      > (bool(cur.get("abstract")), bool(cur.get("url")))))
        if better:
            best[k] = r
    out = sorted(best.values(), key=lambda r: r["_score"], reverse=True)
    for r in out:
        r.pop("_score", None)
    return {"label": "📄 Best matches for: " + q, "results": out[:8]}


# ------------------------------------------------------------------ http handler
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):          # quiet; we print our own startup line
        pass

    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        try:
            if u.path == "/":
                self._send(200, PAGE, "text/html")
            elif u.path == "/api/data":
                self._send(200, build_payload())
            elif u.path == "/api/frontier":
                items, fetched = P.frontier_cached(ttl_hours=6)
                self._send(200, {"fetched_at": fetched, "items": items})
            elif u.path == "/api/literature":
                q = urllib.parse.parse_qs(u.query).get("q", [""])[0]
                self._send(200, literature_search(q))
            elif u.path == "/api/random":
                qs = urllib.parse.parse_qs(u.query)
                cats = [c for c in (qs.get("cats", [""])[0].split(",")) if c.strip()]
                try:
                    n = max(1, min(40, int(qs.get("n", ["15"])[0])))
                except ValueError:
                    n = 15
                self._send(200, random_papers(cats or None, n))
            elif u.path == "/api/title":
                q = urllib.parse.parse_qs(u.query).get("q", [""])[0]
                self._send(200, title_lookup(q))
            elif u.path == "/api/subjects":
                self._send(200, {"subjects": sorted(P.load_subjects().keys())})
            else:
                self._send(404, {"error": "not found"})
        except Exception as e:          # noqa  — never let the dev server 500 silently
            self._send(500, {"error": repr(e)})

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        try:
            if u.path == "/api/recommend":
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n).decode("utf-8") if n else "{}"
                steer = (json.loads(body or "{}").get("steer") or "").strip()[:200]
                ok, res = recommend_now.recommend(steer)
                self._send(200, {"ok": ok, "recommendation": res})
            else:
                self._send(404, {"error": "not found"})
        except Exception as e:          # noqa
            self._send(500, {"error": repr(e)})


# ------------------------------------------------------------------ the page
PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Paper Agent — Library</title>
<style>
:root{--bg:#0b0d10;--bg2:#15181d;--card:#1b1f27;--fg:#f3f5f7;--mut:#8b94a3;--line:#262b34;--accent:#e50914}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
a{color:inherit;text-decoration:none}
header{position:sticky;top:0;z-index:40;background:rgba(11,13,16,.92);backdrop-filter:blur(8px);
  border-bottom:1px solid var(--line);padding:14px 32px;display:flex;align-items:center;gap:20px;flex-wrap:wrap}
.brand{font-weight:800;letter-spacing:.5px;font-size:20px}.brand b{color:var(--accent)}
.search{flex:1;min-width:220px;display:flex;gap:8px}
.search input{flex:1;background:var(--bg2);border:1px solid var(--line);border-radius:8px;color:var(--fg);
  padding:9px 13px;font-size:14px}
.search button{background:var(--accent);border:0;color:#fff;border-radius:8px;padding:0 15px;font-weight:600;cursor:pointer;white-space:nowrap}
.search button.alt{background:var(--bg2);border:1px solid var(--line);color:var(--fg)}
.search button.alt:hover{border-color:#3a4252}
.stat{color:var(--mut);font-size:12px}
.chips{padding:12px 32px 0;display:flex;gap:8px;flex-wrap:wrap}
.chip{background:var(--bg2);border:1px solid var(--line);color:var(--mut);border-radius:999px;
  padding:5px 12px;font-size:12.5px;cursor:pointer;user-select:none}
.chip.on{background:var(--fg);color:#0b0d10;border-color:var(--fg);font-weight:600}
.recbar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:14px 32px 0;
  padding:12px 16px;background:linear-gradient(120deg,#1a1410,#16181d);border:1px solid var(--line);border-radius:12px}
.recbar .rl{font-weight:700;font-size:14px}
.recbar input{flex:1;min-width:200px;background:var(--bg2);border:1px solid var(--line);border-radius:8px;
  color:var(--fg);padding:8px 12px;font-size:13.5px}
.recbar button{background:#caa84a;border:0;color:#1a1205;border-radius:8px;padding:9px 16px;font-weight:700;cursor:pointer}
.recbar button:disabled{opacity:.6;cursor:progress}
.recmsg{color:var(--mut);font-size:12.5px;flex-basis:100%}
.recmsg.live{color:#e9c46a}
main{padding:8px 0 80px}
.hero{margin:20px 32px 10px;border-radius:16px;padding:30px 34px;position:relative;overflow:hidden;
  border:1px solid var(--line);background:linear-gradient(120deg,#1d2430,#11141a)}
.hero .tag{display:inline-block;background:var(--accent);color:#fff;font-size:11px;font-weight:700;
  letter-spacing:.8px;padding:4px 10px;border-radius:5px;text-transform:uppercase}
.hero h1{margin:12px 0 6px;font-size:27px;line-height:1.25;max-width:70ch}
.hero .meta{color:var(--mut);font-size:13.5px;margin-bottom:12px}
.hero .pitch{max-width:80ch;font-size:15.5px;color:#dfe4ea}
.hero .scores{margin-top:14px;display:flex;gap:7px;flex-wrap:wrap}
.pip{background:#0e1116;border:1px solid var(--line);border-radius:6px;padding:4px 9px;font-size:11.5px;color:var(--mut)}
.pip b{color:var(--fg)}
.hero a.read{display:inline-block;margin-top:16px;background:var(--fg);color:#0b0d10;font-weight:700;
  padding:9px 18px;border-radius:8px}
.shelf{margin:26px 0 0}
.shelf h2{font-size:17px;margin:0 0 10px;padding:0 32px;display:flex;align-items:center;gap:10px}
.shelf h2 .n{color:var(--mut);font-size:13px;font-weight:500}
.row{display:flex;gap:14px;overflow-x:auto;padding:4px 32px 14px;scroll-snap-type:x proximity}
.row::-webkit-scrollbar{height:8px}.row::-webkit-scrollbar-thumb{background:var(--line);border-radius:4px}
.card{flex:0 0 232px;scroll-snap-align:start;background:var(--card);border:1px solid var(--line);
  border-radius:11px;overflow:hidden;cursor:pointer;transition:transform .12s,border-color .12s;display:flex;flex-direction:column}
.card:hover{transform:translateY(-4px);border-color:#3a4252}
.cover{height:118px;padding:13px 14px;display:flex;flex-direction:column;justify-content:space-between;position:relative}
.cover .cls{font-size:10px;font-weight:700;letter-spacing:1px;text-transform:uppercase;opacity:.85}
.cover .ct{font-size:14px;font-weight:700;line-height:1.28;max-height:3.9em;overflow:hidden;color:#fff;
  text-shadow:0 1px 3px rgba(0,0,0,.45)}
.badge{position:absolute;top:9px;right:11px;font-size:15px}
.body{padding:11px 14px 13px;display:flex;flex-direction:column;gap:6px}
.auth{color:var(--mut);font-size:11.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hook{font-size:12.6px;color:#cfd6df;max-height:5.6em;overflow:hidden}
.src{color:var(--mut);font-size:11px;margin-top:auto}
.empty{color:var(--mut);padding:0 32px;font-size:13.5px}
.loading{color:var(--mut);padding:6px 32px;font-size:13px}
footer{color:var(--mut);font-size:12px;padding:30px 32px;border-top:1px solid var(--line);margin-top:40px}
mark{background:#4a3b00;color:#ffe08a;border-radius:2px}
/* detail panel */
.modal{position:fixed;inset:0;z-index:100;display:none;align-items:flex-start;justify-content:center;
  background:rgba(0,0,0,.62);backdrop-filter:blur(3px);padding:5vh 16px;overflow:auto}
.modal.open{display:flex}
.sheet{background:var(--card);border:1px solid var(--line);border-radius:16px;max-width:780px;width:100%;
  box-shadow:0 20px 60px rgba(0,0,0,.5);overflow:hidden}
.sheet .top{padding:22px 26px;position:relative}
.sheet .cls{font-size:10.5px;font-weight:700;letter-spacing:1px;text-transform:uppercase;opacity:.9;color:#fff}
.sheet h2{margin:8px 0 6px;font-size:22px;line-height:1.28;color:#fff;max-width:60ch}
.sheet .meta{color:#e8edf3;font-size:13px;opacity:.95}
.sheet .x{position:absolute;top:14px;right:16px;font-size:22px;line-height:1;color:#fff;opacity:.85;
  cursor:pointer;background:rgba(0,0,0,.25);border-radius:50%;width:30px;height:30px;display:flex;align-items:center;justify-content:center}
.sheet .x:hover{opacity:1}
.sheet .bd{padding:20px 26px 24px}
.sheet .lab{font-size:11px;font-weight:700;letter-spacing:.8px;text-transform:uppercase;color:var(--mut);margin:0 0 6px}
.sheet .blurb{font-size:15px;color:#e7ecf2;margin:0 0 18px;line-height:1.55}
.sheet .abs{font-size:14px;color:#cfd6df;line-height:1.6;max-height:38vh;overflow:auto;
  background:#12151b;border:1px solid var(--line);border-radius:10px;padding:14px 16px;white-space:pre-wrap}
.sheet .none{color:var(--mut);font-size:13.5px;font-style:italic}
.sheet .acts{display:flex;gap:10px;flex-wrap:wrap;margin-top:18px}
.sheet .acts a,.sheet .acts button{background:var(--fg);color:#0b0d10;font-weight:700;border:0;border-radius:8px;
  padding:9px 16px;cursor:pointer;font-size:13.5px}
.sheet .acts .sec{background:var(--bg2);color:var(--fg);border:1px solid var(--line);font-weight:600}
.sheet .scores{margin-top:14px;display:flex;gap:7px;flex-wrap:wrap}
</style></head>
<body>
<header>
  <div class="brand">Paper<b>·</b>Agent</div>
  <form class="search" onsubmit="return doSearch(event)">
    <input id="q" placeholder="Filter your library… (Enter = search new by topic)" autocomplete="off">
    <button type="submit">Search new ↗</button>
    <button type="button" class="alt" onclick="doTitle()" title="Find a paper by title (typos OK)">By title</button>
    <button type="button" class="alt" onclick="doRandom()" title="A random fresh set across all your subjects">🎲 Random</button>
  </form>
  <div class="stat" id="stat"></div>
</header>
<div class="chips" id="chips"></div>
<div class="recbar">
  <span class="rl">✨ Want another read?</span>
  <input id="steer" placeholder="optional steer — e.g. “something controversial in biophysics”, “a new method I could use”" autocomplete="off">
  <button id="recbtn" onclick="doRecommend()">Recommend another</button>
  <span class="recmsg" id="recmsg"></span>
</div>
<main id="main"><div class="loading">Loading your library…</div></main>
<footer id="foot"></footer>
<div class="modal" id="modal" onclick="if(event.target===this)closeDetail()"></div>

<script>
let DATA=null, FILTER={q:"",subject:null,cls:null,status:null};

const esc=s=>(""+(s==null?"":s)).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
// Open a paper's page. In the native PaperAgent.app window (WKWebView) window.open is
// a no-op, so hand the URL to the Python bridge, which opens your default browser.
// In an ordinary browser there's no bridge, so fall back to a normal new tab.
function openPaper(url){
  if(!url||url==="#")return;
  try{
    if(window.pywebview&&window.pywebview.api&&window.pywebview.api.open_external){
      window.pywebview.api.open_external(url);return;
    }
  }catch(e){}
  window.open(url,"_blank");
}
function hue(s){let h=0;for(const c of (s||""))h=(h*31+c.charCodeAt(0))%360;return h;}
function cover(cls,subj,title){
  const h=hue(subj); const g=`linear-gradient(145deg,hsl(${h} 48% 26%),hsl(${(h+40)%360} 55% 15%))`;
  return `<div class="cover" style="background:${g}">
    <div class="cls">${esc(cls||"")} · ${esc(subj||"")}</div>
    <div class="ct">${esc(title)}</div></div>`;
}
const BADGE={loved:"❤️",liked:"👍",meh:"😐",disliked:"👎","couldnt-obtain":"⚠️","couldn't-obtain":"⚠️"};
function badge(rv){if(!rv)return"";const v=(rv.verdict||"").toLowerCase();const s=(rv.status||"").toLowerCase();
  let e=BADGE[v]||BADGE[s]||(rv.reviewed?"✓":"");return e?`<span class="badge" title="${esc(v||s)}">${e}</span>`:"";}
function authStr(a){if(!a||!a.length)return"";return a.slice(0,3).join(", ")+(a.length>3?" +"+(a.length-3):"");}

// Registry so a card's full record is reachable by the detail panel. Rebuilt each
// render() so it never grows unbounded.
let CARD_REG={}, CARD_SEQ=0;
function regCard(p){const id="c"+(CARD_SEQ++);CARD_REG[id]=p;return id;}

function card(p,opts={}){
  const subj=p.subject||opts.subject||"", cls=p.class||opts.cls||"";
  const rv=p.review||null;
  const hook=p.pitch||p.hook||"";
  const inc=p.in_corpus?`<span class="src">● in library</span>`:"";
  const id=regCard({...p,_subj:subj,_cls:cls});
  return `<div class="card" onclick="openDetail('${id}')">
    ${cover(cls,subj,p.title)}${badge(rv)}
    <div class="body">
      <div class="auth">${esc(authStr(p.authors))}${p.year?" · "+p.year:""}</div>
      <div class="hook">${esc(hook)}</div>
      <div class="src">${esc(p.source||"")} ${inc}</div>
    </div></div>`;
}

// Detail panel: full blurb + full abstract + link out. Opened by clicking any card.
function openDetail(id){
  const p=CARD_REG[id]; if(!p)return;
  const subj=p.subject||p._subj||"", cls=p.class||p._cls||"";
  const h=hue(subj); const g=`linear-gradient(135deg,hsl(${h} 48% 26%),hsl(${(h+40)%360} 55% 15%))`;
  const blurb=p.pitch||p.hook||"";
  const abs=p.abstract||"";
  const rv=p.review||null; const bg=badge(rv);
  const meta=[authStr(p.authors),p.year,subj,p.source].filter(Boolean).map(esc).join(" · ");
  const sc=Object.entries(p.scores||{}).map(([k,v])=>`<span class="pip">${esc(k)} <b>${v}</b></span>`).join("");
  let pdf="";
  if((p.url||"").includes("arxiv.org/abs/"))pdf=p.url.replace("/abs/","/pdf/");
  const acts=[
    p.url?`<a href="#" onclick="openPaper('${esc(p.url)}');return false;">Open paper ↗</a>`:"",
    pdf?`<a href="#" class="sec" onclick="openPaper('${esc(pdf)}');return false;">PDF ↗</a>`:"",
    `<button class="sec" onclick="closeDetail()">Close</button>`,
  ].filter(Boolean).join("");
  document.getElementById("modal").innerHTML=`<div class="sheet">
    <div class="top" style="background:${g}">
      <div class="x" onclick="closeDetail()" title="Close">×</div>
      <div class="cls">${esc(cls)}${subj?" · "+esc(subj):""}</div>
      <h2>${esc(p.title)} ${bg}</h2>
      <div class="meta">${meta||""}</div>
      ${sc?`<div class="scores">${sc}</div>`:""}
    </div>
    <div class="bd">
      ${blurb?`<div class="lab">Why it's interesting</div><div class="blurb">${esc(blurb)}</div>`:""}
      <div class="lab">Abstract</div>
      ${abs?`<div class="abs">${esc(abs)}</div>`:`<div class="none">No abstract stored for this entry — open the paper to read it.</div>`}
      <div class="acts">${acts}</div>
    </div></div>`;
  document.getElementById("modal").classList.add("open");
}
function closeDetail(){const m=document.getElementById("modal");m.classList.remove("open");m.innerHTML="";}
document.addEventListener("keydown",e=>{if(e.key==="Escape")closeDetail();});
function shelf(title,items,opts={}){
  if(!items||!items.length)return opts.keep?`<section class="shelf"><h2>${esc(title)}</h2>
    <div class="empty">${esc(opts.empty||"Nothing here yet.")}</div></section>`:"";
  return `<section class="shelf"><h2>${esc(title)} <span class="n">${items.length}</span></h2>
    <div class="row">${items.map(p=>card(p,opts)).join("")}</div></section>`;
}
function heroHTML(h){
  if(!h)return"";
  const sc=Object.entries(h.scores||{}).map(([k,v])=>`<span class="pip">${esc(k)} <b>${v}</b></span>`).join("");
  return `<div class="hero">
    <span class="tag">Today's recommendation · ${esc(h.class||"")}</span>
    <h1>${esc(h.title)}</h1>
    <div class="meta">${esc(h.authors_line||"")} ${h.subject?"· "+esc(h.subject):""} · ${esc(h.date||"")}</div>
    <div class="pitch">${esc(h.pitch||"")}</div>
    <div class="scores">${sc}</div>
    ${h.url?`<a class="read" href="${esc(h.url)}" onclick="openPaper('${esc(h.url)}');return false;">Read it ↗</a>`:""}
  </div>`;
}

function matches(p,subj,cls){
  const q=FILTER.q.toLowerCase();
  if(FILTER.cls && (p.class||cls)!==FILTER.cls)return false;
  if(FILTER.status){const rv=p.review||{};const st=rv.reviewed?"reviewed":"unread";
    if(FILTER.status==="loved" && (rv.verdict||"").toLowerCase()!=="loved")return false;
    if(FILTER.status==="reviewed" && !rv.reviewed)return false;
    if(FILTER.status==="unread" && rv.reviewed)return false;}
  if(!q)return true;
  const hay=((p.title||"")+" "+(p.authors||[]).join(" ")+" "+(p.abstract||p.hook||"")+" "+(subj||"")).toLowerCase();
  return hay.includes(q);
}
function hl(s){if(!FILTER.q)return esc(s);const q=FILTER.q.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
  return esc(s).replace(new RegExp("("+q+")","ig"),"<mark>$1</mark>");}

function render(){
  CARD_REG={};CARD_SEQ=0;                       // fresh card registry for this render
  const d=DATA; const m=document.getElementById("main"); let h="";
  // chips
  const subs=d.subjects.map(s=>s.name);
  let chips=`<span class="chip ${!FILTER.cls&&!FILTER.status&&!FILTER.subject?'on':''}" onclick="clearF()">All</span>`;
  chips+=["method","bio"].map(c=>`<span class="chip ${FILTER.cls===c?'on':''}" onclick="setF('cls','${c}')">${c}</span>`).join("");
  chips+=["unread","reviewed","loved"].map(c=>`<span class="chip ${FILTER.status===c?'on':''}" onclick="setF('status','${c}')">${c}</span>`).join("");
  chips+=subs.map(s=>`<span class="chip ${FILTER.subject===s?'on':''}" onclick="setF('subject','${s}')">${esc(s)}</span>`).join("");
  document.getElementById("chips").innerHTML=chips;

  if(window.__search){h+=shelf(window.__search.label||("Search: "+(window.__search.query||"")),window.__search.results,{keep:true,empty:"No new papers found."});}
  if(!FILTER.q && !FILTER.cls && !FILTER.status && !FILTER.subject){
    h+=heroHTML(d.hero);
    h+=shelf("Picked for you",d.picked);
    h+=shelf("On your reading list",d.reading_list,{empty:"You're all caught up."});
    h+=`<section class="shelf"><h2>Fresh from frontier journals <span class="n" id="frn">loading…</span></h2>
        <div class="row" id="frontier"><div class="loading">fetching Cell / Nature / Science…</div></div></section>`;
  }
  // subject shelves (filtered)
  for(const s of d.subjects){
    if(FILTER.subject && s.name!==FILTER.subject)continue;
    const items=s.papers.filter(p=>matches(p,s.name,s.class));
    h+=shelf(s.name,items,{subject:s.name,cls:s.class});
  }
  if(!h.trim())h=`<div class="empty">No papers match “${esc(FILTER.q)}”. Press Enter to search new literature.</div>`;
  m.innerHTML=h;
  loadFrontier();
}
function loadFrontier(){
  const el=document.getElementById("frontier"); if(!el)return;
  fetch("/api/frontier").then(r=>r.json()).then(f=>{
    const items=(f.items||[]).slice(0,30);
    document.getElementById("frn").textContent=items.length+(f.fetched_at?" · "+f.fetched_at.slice(0,10):"");
    el.innerHTML=items.length?items.map(p=>card({...p,class:"frontier",subject:p.feed||p.source})).join(""):
      `<div class="empty">Frontier feed unavailable right now.</div>`;
  }).catch(()=>{el.innerHTML=`<div class="empty">Frontier feed unavailable.</div>`;});
}
function setF(k,v){FILTER[k]=FILTER[k]===v?null:v;document.getElementById("q").value="";FILTER.q="";render();}
function clearF(){FILTER={q:"",subject:null,cls:null,status:null};document.getElementById("q").value="";render();}
function doSearch(e){e.preventDefault();const q=document.getElementById("q").value.trim();if(!q)return false;
  doSearchQ(q);return false;}
// Fetch any results-shelf endpoint and show it at the top (shared by search / random / title / topic).
function showResults(url,loading){
  const el=document.getElementById("main");
  window.__search={label:"…",results:[]};
  el.insertAdjacentHTML("afterbegin",`<div class="loading">${loading}</div>`);
  fetch(url).then(r=>r.json()).then(d=>{
    window.__search={label:d.label,query:d.query,results:d.results||[]};
    FILTER={q:"",subject:null,cls:null,status:null};render();window.scrollTo(0,0);
  }).catch(e=>{const m=document.getElementById("main");m.innerHTML=`<div class="empty">Request failed: ${esc(""+e)}</div>`;});
}
function doSearchQ(q){
  document.getElementById("q").value=q;
  showResults("/api/literature?q="+encodeURIComponent(q),
    `Live search of arXiv + Europe PMC for “${esc(q)}” (same finder the daily agent uses — can take up to a minute)…`);
}
function doRandom(){
  showResults("/api/random","Pulling a random fresh set from arXiv + Europe PMC…");
}
function doTitle(){
  const q=document.getElementById("q").value.trim();
  if(!q){document.getElementById("q").focus();document.getElementById("q").placeholder="Type (part of) a title, then click “By title”…";return;}
  showResults("/api/title?q="+encodeURIComponent(q),
    `Looking up “${esc(q)}” — typo-tolerant match against Crossref + arXiv…`);
}
// Deep links from the menu-bar app: /?mode=random[&cats=A,B] | title&q= | topic&q= | recommend
function runMode(){
  const p=new URLSearchParams(location.search), mode=p.get("mode"); if(!mode)return;
  if(mode==="recommend"){const b=document.querySelector(".recbar");
    if(b){b.scrollIntoView({behavior:"smooth",block:"center"});const s=document.getElementById("steer");if(s)s.focus();}return;}
  if(mode==="topic"){doSearchQ((p.get("q")||"").trim());return;}
  if(mode==="random"){const cats=(p.get("cats")||"").trim();
    showResults("/api/random"+(cats?"?cats="+encodeURIComponent(cats):""),
      "Pulling a random fresh set from arXiv + Europe PMC…");return;}
  if(mode==="title"){const q=(p.get("q")||"").trim();if(!q)return;
    showResults("/api/title?q="+encodeURIComponent(q),
      `Looking up “${esc(q)}” — typo-tolerant match against Crossref + arXiv…`);return;}
}

function doRecommend(){
  const steer=document.getElementById("steer").value.trim();
  const msg=document.getElementById("recmsg"), btn=document.getElementById("recbtn");
  btn.disabled=true; msg.className="recmsg live";
  msg.textContent="Thinking… the agent is reading your reviews and finding a paper — this can take 1–2 minutes.";
  fetch("/api/recommend",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({steer})})
   .then(r=>r.json()).then(d=>{
     btn.disabled=false; msg.className="recmsg";
     if(d.ok){
       msg.textContent="✓ New pick: "+((d.recommendation||{}).title||"");
       document.getElementById("steer").value="";
       fetch("/api/data").then(r=>r.json()).then(nd=>{DATA=nd;window.__search=null;clearF();
         document.getElementById("stat").textContent=
           `${nd.stats.papers} papers · ${nd.stats.subjects} subjects · ${nd.stats.reviews} reviewed · built ${nd.generated_at}`;});
     } else {
       msg.textContent="Couldn't get one: "+(((d.recommendation||{}).error)||"unknown error");
     }
   }).catch(e=>{btn.disabled=false;msg.className="recmsg";msg.textContent="Error: "+e;});
}

document.getElementById("q").addEventListener("input",e=>{
  FILTER.q=e.target.value.trim();
  if(window.__search && !FILTER.q)window.__search=null;
  render();
});

fetch("/api/data").then(r=>r.json()).then(d=>{
  DATA=d;
  document.getElementById("stat").textContent=
    `${d.stats.papers} papers · ${d.stats.subjects} subjects · ${d.stats.reviews} reviewed · built ${d.generated_at}`;
  document.getElementById("foot").textContent=
    `Paper Agent dashboard · ${d.stats.recommendations} recommendations to date · ${d.stats.daily_runs} daily runs · reviews live from Obsidian · localhost only`;
  render();
  runMode();   // honor a ?mode=… deep link from the menu-bar app
}).catch(e=>{document.getElementById("main").innerHTML=`<div class="empty">Failed to load: ${e}</div>`;});
</script>
</body></html>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--no-open", action="store_true", help="don't auto-open the browser")
    args = ap.parse_args()
    addr = ("127.0.0.1", args.port)           # localhost ONLY — never expose on the network
    httpd = ThreadingHTTPServer(addr, Handler)
    url = f"http://127.0.0.1:{args.port}"
    print(f"Paper Agent dashboard → {url}   (Ctrl-C to stop)")
    if not args.no_open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")
        httpd.shutdown()


if __name__ == "__main__":
    main()
