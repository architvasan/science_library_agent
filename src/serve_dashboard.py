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
import share_export as SX
import playlists as PL

# ------------------------------------------------------------------ data loading
_norm = lambda s: re.sub(r"[^a-z0-9]", "", (s or "").lower())


def load_corpus():
    """Every stored paper across your subjects, newest-added first per subject."""
    subjects = P.load_subjects()
    out = []
    for name, cfg in subjects.items():
        p = P.metadata_path(name)
        recs = []
        if os.path.exists(p):           # a brand-new category has no file yet — keep it (empty)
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

    # annotate corpus cards with hook + review badge; collect the reviewed ones
    total = 0
    reviewed = []
    for shelf in corpus:
        for r in shelf["papers"]:
            total += 1
            r["hook"] = P.hook_for(r)
            r["_key"] = P.norm_key(r)
            r["review"] = review_of(r.get("title", ""))
            # keep payload lean: drop the big duplicate field
            r.pop("summary", None)
            if r["review"].get("reviewed"):
                rc = dict(r)
                rc["subject"], rc["class"] = shelf["name"], shelf["class"]
                reviewed.append(rc)

    for r in recs:
        r["_key"] = P.norm_key(r)
        r["review"] = review_of(r.get("title", ""))
        if r["review"].get("reviewed"):
            reviewed.append(r)

    hero = recs[0] if recs else None
    picked = recs[1:] if len(recs) > 1 else []
    reading_list = [r for r in recs
                    if (r.get("review", {}).get("status") or "to-read") not in ("read",)
                    and not r.get("review", {}).get("reviewed")]
    reading_list.sort(key=lambda r: r.get("date", ""))     # oldest unreviewed first

    n_reviewed = sum(1 for v in revs.values() if v.get("reviewed"))
    dives = list(reversed(state.get("dives", [])))         # newest first (phone-a-paper reports)
    focus = (state.get("focus_dive") or {}).get("id")      # a just-finished dive to jump to
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "dives": dives,
        "focus_dive": focus,
        "settings": state.get("settings", {}),
        "playlists": PL.summary(),
        "hero": hero,
        "picked": picked,
        "reading_list": reading_list,
        "reviewed": reviewed,
        "subjects": corpus,
        "subject_names": [s["name"] for s in corpus],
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


# ---------------------------------------------- notes / lineage / related / reorganize
def _card_key(d):
    """norm_key from the fields a dashboard card carries."""
    return P.norm_key({"id": d.get("id"), "doi": d.get("doi"),
                       "title": d.get("title"), "url": d.get("url")})


def related_papers(title, text, limit=6):
    """Fast, free keyword-overlap neighbours from the local corpus (feature 4)."""
    toks = set(_sig_tokens((title or "") + " " + (text or "")))
    if not toks:
        return []
    self_k = P._title_key(title)
    scored = []
    for shelf in load_corpus():
        for r in shelf["papers"]:
            if P._title_key(r.get("title", "")) == self_k:
                continue
            hay = set(_sig_tokens(r.get("title", "") + " "
                                  + (r.get("abstract") or r.get("hook") or "")))
            ov = len(toks & hay)
            if ov:
                r2 = dict(r)
                r2["subject"], r2["class"] = shelf["name"], shelf["class"]
                r2["hook"] = P.hook_for(r)
                r2.pop("summary", None)
                r2["_ov"] = ov
                scored.append(r2)
    scored.sort(key=lambda r: (r["_ov"], r.get("year") or 0), reverse=True)
    for r in scored:
        r.pop("_ov", None)
    return scored[:limit]


def suggest_subject(title, text):
    """Best-fit existing subject for a paper (feature 7) — a fast, free classifier:
    score each subject by (a) overlap with its configured search terms and (b) keyword
    similarity to its existing papers. Returns a subject name, or None."""
    toks = set(_sig_tokens((title or "") + " " + (text or "")))
    if not toks:
        return None
    subs = P.load_subjects()
    scores = {name: 0.0 for name in subs}
    for name, cfg in subs.items():                         # (a) configured terms
        for src in (cfg.get("sources") or {}).values():
            for term in src.get("terms", []):
                tt = set(_sig_tokens(term))
                if tt and tt <= toks:
                    scores[name] += 3.0
                elif tt & toks:
                    scores[name] += 0.5 * len(tt & toks)
    for shelf in load_corpus():                            # (b) similarity to its papers
        name = shelf["name"]
        if name not in scores:
            continue
        best = 0
        for r in shelf["papers"]:
            hay = set(_sig_tokens(r.get("title", "") + " "
                                  + (r.get("abstract") or r.get("hook") or "")))
            best = max(best, len(toks & hay))
        scores[name] += 0.5 * best
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    return ranked[0][0] if ranked and ranked[0][1] > 0 else None


def _clean_record(b):
    """Build a corpus metadata record from the fields a dashboard card carries."""
    return {
        "id": b.get("id"), "doi": b.get("doi"),
        "title": (b.get("title") or "").strip(),
        "authors": b.get("authors") or [],
        "year": b.get("year"), "source": b.get("source") or "added",
        "url": b.get("url") or "", "abstract": b.get("abstract") or "",
        "hook": b.get("hook") or b.get("pitch") or "",
        "added_at": datetime.now().strftime("%Y-%m-%d"),
    }


def add_to_library(b):
    """Add a (searched) paper to a subject's corpus (feature 7). Returns {ok, subject}."""
    sub = b.get("subject", "")
    if sub not in P.load_subjects():
        return {"ok": False, "error": "unknown subject"}
    if not (b.get("title") or "").strip():
        return {"ok": False, "error": "no title"}
    rec = _clean_record(b)
    st = P.load_state()
    n = P.append_records(sub, [rec], st)
    P.save_state(st)
    return {"ok": True, "subject": sub, "added": n}       # n==0 => already present


def paper_extra(title, hint):
    """Dynamic detail-panel data: the review note, lineage, related papers, and a
    suggested category for papers not yet in the library."""
    return {"note": P.read_review_note(title),
            "lineage": P.lineage_for(P._title_key(title)),
            "related": related_papers(title, hint),
            "suggest": suggest_subject(title, hint)}


def recommend_similar(paper):
    """Ask the real agent for a paper similar to one already read, and record the
    parent->child lineage (feature 4). Costs tokens + ~1-2 min, like a daily rec."""
    title = (paper.get("title") or "").strip()
    if not title:
        return {"ok": False, "recommendation": {"error": "no title"}}
    hook = (paper.get("hook") or "").strip()
    steer = (f'Recommend a paper SIMILAR to one the user already read and valued: '
             f'"{title}". ' + (f"It is about: {hook} " if hook else "")
             + "Find a methodologically or conceptually adjacent paper they would read "
               "next — not that same paper, and nothing already in rec_history.")
    ok, res = recommend_now.recommend(steer[:600])
    if ok and isinstance(res, dict) and res.get("title"):
        P.record_lineage(P._title_key(title), title,
                         P._title_key(res["title"]), res["title"])
    return {"ok": ok, "recommendation": res}


# ------------------------------------------------------- settings (persisted in state)
_ALLOWED_SETTINGS = {"paper_browser"}


def set_setting(key, value):
    if key not in _ALLOWED_SETTINGS:
        return {"ok": False, "error": "unknown setting"}
    st = P.load_state()
    st.setdefault("settings", {})[key] = str(value)[:120]
    P.save_state(st)
    return {"ok": True, "settings": st["settings"]}


# ------------------------------------------------------- large-scale harvest (fetch + file)
# A free (no-Claude) on-demand version of the daily fetch: pull fresh candidates across EVERY
# subject and append the NEW ones to each subject's corpus (deduped via the seen index). Runs
# on a background thread so the window stays responsive; the page polls /api/harvest_status.
_HARVEST = {"running": False, "done": False, "n": 0, "i": 0, "current": "",
            "added": 0, "per": {}, "error": None, "finished_at": None}


def _harvest_worker(per_source=25):
    try:
        subs = P.load_subjects()
        names = list(subs.keys())
        _HARVEST.update(running=True, done=False, n=len(names), i=0, current="",
                        added=0, per={}, error=None, finished_at=None)
        st = P.load_state()
        for idx, name in enumerate(names, 1):
            _HARVEST.update(i=idx, current=name)
            try:
                pool = P.fetch_subject(name, subs[name], per_source=per_source)
            except Exception:  # noqa — one dead source never kills the sweep
                _HARVEST["per"][name] = 0
                continue
            recs = [{"id": r.get("id"), "doi": r.get("doi"),
                     "title": (r.get("title") or "").strip(),
                     "authors": r.get("authors") or [], "year": r.get("year"),
                     "source": r.get("source") or "harvest", "url": r.get("url") or "",
                     "abstract": r.get("abstract") or "", "hook": r.get("hook") or "",
                     "added_at": datetime.now().strftime("%Y-%m-%d")} for r in pool]
            n = P.append_records(name, recs, st)      # only NEW (deduped) are written
            _HARVEST["per"][name] = n
            _HARVEST["added"] += n
            P.save_state(st)                           # persist the seen index as we go
        _HARVEST.update(running=False, done=True, current="",
                        finished_at=datetime.now().strftime("%H:%M"))
    except Exception as e:  # noqa
        _HARVEST.update(running=False, done=True, error=repr(e))


def harvest_start():
    if _HARVEST.get("running"):
        return {"ok": False, "error": "already running", "status": _HARVEST}
    threading.Thread(target=_harvest_worker, daemon=True).start()
    return {"ok": True, "started": True}


# ------------------------------------------------------- reveal an export in Finder (macOS)
def reveal_in_finder(path):
    """Reveal a generated share file in Finder — restricted to the shared/ folder."""
    import subprocess
    import sys
    try:
        real = os.path.realpath(path or "")
        base = os.path.realpath(SX.SHARE_DIR)
        if not (real == base or real.startswith(base + os.sep)) or not os.path.exists(real):
            return {"ok": False, "error": "outside share dir"}
        if sys.platform == "darwin":
            subprocess.run(["open", "-R", real], check=False)
        return {"ok": True, "path": real}
    except Exception as e:  # noqa
        return {"ok": False, "error": repr(e)}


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
            elif u.path == "/api/harvest_status":
                self._send(200, _HARVEST)
            elif u.path == "/api/playlists":
                self._send(200, {"playlists": PL.summary()})
            elif u.path == "/api/paper":
                qs = urllib.parse.parse_qs(u.query)
                self._send(200, paper_extra(qs.get("title", [""])[0],
                                            qs.get("hint", [""])[0]))
            elif u.path.startswith("/shared/"):
                self._serve_shared(u.path[len("/shared/"):])
            else:
                self._send(404, {"error": "not found"})
        except Exception as e:          # noqa  — never let the dev server 500 silently
            self._send(500, {"error": repr(e)})

    def _serve_shared(self, name):
        """Serve a generated export file from the shared/ folder (read-only, no traversal)."""
        if not re.fullmatch(r"[A-Za-z0-9._-]+\.(html|md)", name or ""):
            self._send(404, {"error": "not found"})
            return
        path = os.path.join(SX.SHARE_DIR, name)
        if not os.path.isfile(path):
            self._send(404, {"error": "not found"})
            return
        with open(path, encoding="utf-8") as fh:
            body = fh.read()
        self._send(200, body, "text/html" if name.endswith(".html") else "text/markdown")

    def _json_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode("utf-8") if n else "{}"
        try:
            return json.loads(raw or "{}")
        except Exception:  # noqa
            return {}

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        try:
            if u.path == "/api/recommend":
                steer = (self._json_body().get("steer") or "").strip()[:200]
                ok, res = recommend_now.recommend(steer)
                self._send(200, {"ok": ok, "recommendation": res})
            elif u.path == "/api/recommend_similar":          # feature 4
                self._send(200, recommend_similar(self._json_body()))
            elif u.path == "/api/open_note":                   # feature 1
                b = self._json_body()
                path = P.ensure_review_note(b)
                self._send(200, {"ok": True, "obsidian_url": P.obsidian_uri(path),
                                 "file_url": "file://" + urllib.parse.quote(path),
                                 "note_file": os.path.basename(path)})
            elif u.path == "/api/add_subject":                 # feature 5
                b = self._json_body()
                ok, msg = P.add_subject(
                    b.get("name", ""), b.get("class", "method"),
                    b.get("arxiv_cats") or [], b.get("arxiv_terms") or [],
                    b.get("epmc_terms") or [])
                self._send(200, {"ok": ok, "message": msg})
            elif u.path == "/api/move_paper":                  # feature 6
                b = self._json_body()
                moved = P.move_paper(b.get("from", ""), b.get("to", ""), _card_key(b))
                self._send(200, {"ok": bool(moved), "to": b.get("to", "")})
            elif u.path == "/api/add_to_library":              # feature 7
                self._send(200, add_to_library(self._json_body()))
            elif u.path == "/api/clear_focus":                 # dive jumped-to once; forget it
                st = P.load_state()
                st.pop("focus_dive", None)
                P.save_state(st)
                self._send(200, {"ok": True})
            elif u.path == "/api/set_setting":                 # e.g. paper_browser
                b = self._json_body()
                self._send(200, set_setting(b.get("key", ""), b.get("value", "")))
            elif u.path == "/api/harvest_start":               # large-scale fetch + file
                self._send(200, harvest_start())
            elif u.path == "/api/export":                      # share: dive/category/paper
                b = self._json_body()
                res = SX.export(b.get("kind", ""), b.get("id", ""),
                                b.get("notes", True) is not False)
                if res.get("ok"):
                    html = next((f["name"] for f in res["files"] if f["fmt"] == "html"), "")
                    res["html_url"] = "/shared/" + html if html else ""
                self._send(200, res)
            elif u.path == "/api/reveal":                      # show an export in Finder (macOS)
                self._send(200, reveal_in_finder(self._json_body().get("path", "")))
            elif u.path == "/api/playlist_create":
                b = self._json_body()
                self._send(200, PL.create(b.get("name", ""), b.get("emoji", "")))
            elif u.path == "/api/playlist_rename":
                b = self._json_body()
                self._send(200, PL.rename(b.get("id", ""), b.get("name"), b.get("emoji")))
            elif u.path == "/api/playlist_delete":
                self._send(200, PL.delete(self._json_body().get("id", "")))
            elif u.path == "/api/playlist_add":
                b = self._json_body()
                self._send(200, PL.add(b.get("id", ""), b.get("rec") or {}))
            elif u.path == "/api/playlist_remove":
                b = self._json_body()
                self._send(200, PL.remove(b.get("id", ""), b.get("key", "")))
            elif u.path == "/api/playlist_reorder":
                b = self._json_body()
                self._send(200, PL.reorder(b.get("id", ""), b.get("keys") or []))
            elif u.path == "/api/playlist_set_sort":
                b = self._json_body()
                self._send(200, PL.set_sort(b.get("id", ""), b.get("sort", "")))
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
.stat{color:var(--mut);font-size:12px;flex-basis:100%;margin-top:-4px}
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
.ppline{margin-bottom:1px}
.pppill{display:inline-flex;align-items:center;gap:4px;font-size:10.5px;font-weight:700;padding:2px 8px;border-radius:999px;letter-spacing:.3px}
.pppill.retracted{background:rgba(224,80,107,.18);color:#ff9bad;border:1px solid rgba(224,80,107,.5)}
.pppill.concern{background:rgba(240,180,60,.16);color:#f0c45a;border:1px solid rgba(240,180,60,.5)}
.pppill.commented{background:rgba(120,150,200,.16);color:#a9c0e6;border:1px solid rgba(120,150,200,.45)}
.ppbanner{display:flex;align-items:flex-start;gap:10px;margin:0 0 14px;padding:11px 13px;border-radius:10px;font-size:13px;line-height:1.4}
.ppbanner .ppe{font-size:18px;line-height:1.1;flex:none}
.ppbanner a{margin-left:auto;white-space:nowrap;align-self:center}
.ppbanner .ppsub{color:var(--mut);font-size:11.5px;margin-top:3px;font-weight:400}
.ppbanner.retracted{background:rgba(224,80,107,.14);border:1px solid rgba(224,80,107,.5)}
.ppbanner.concern{background:rgba(240,180,60,.12);border:1px solid rgba(240,180,60,.45)}
.ppbanner.commented{background:rgba(120,150,200,.10);border:1px solid rgba(120,150,200,.35)}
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
.sheet .note{font-size:13.5px;color:#d7dde4;line-height:1.55;background:#111722;border:1px solid var(--line);
  border-radius:10px;padding:12px 14px;white-space:pre-wrap;max-height:26vh;overflow:auto}
.sheet .note .mk{color:var(--mut);font-size:11.5px;margin-top:8px}
.sheet .lin{font-size:13px;color:#cfd6df;line-height:1.5}
.sheet .lin .arrow{color:var(--mut)}
.sheet .mini{display:flex;gap:10px;overflow-x:auto;padding:4px 0 6px}
.sheet .mini .m{flex:0 0 180px;background:#12151b;border:1px solid var(--line);border-radius:9px;padding:9px 11px;cursor:pointer}
.sheet .mini .m:hover{border-color:#3a4252}
.sheet .mini .mt{font-size:12.5px;color:#fff;font-weight:600;max-height:3.6em;overflow:hidden;line-height:1.2}
.sheet .mini .ms{font-size:11px;color:var(--mut);margin-top:4px}
.sheet .mv{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:6px}
.sheet .mv select{background:var(--bg2);border:1px solid var(--line);color:var(--fg);border-radius:7px;padding:7px 10px;font-size:13px}
.sheet .busy{color:#e9c46a;font-size:12.5px}
.sheet .fld{width:100%;background:var(--bg2);border:1px solid var(--line);color:var(--fg);border-radius:8px;padding:9px 12px;font-size:14px}
.hero .herohint{color:var(--mut);font-size:12px;margin-left:10px}
.chip.add{background:transparent;border:1px dashed var(--mut);color:var(--mut)}
.chip.add:hover{color:var(--fg);border-color:var(--fg)}
.chip.flag{border-color:rgba(240,180,60,.55);color:#f0c45a}
.chip.flag.on{background:#f0c45a;color:#0b0d10;border-color:#f0c45a;font-weight:600}
@keyframes spin{to{transform:rotate(360deg)}}
#refreshBtn .ico{display:inline-block}
#refreshBtn.busy .ico{animation:spin .6s linear infinite}
#refreshBtn.busy{opacity:.6}
.tabs{flex-basis:100%;display:flex;align-items:center;gap:2px;margin:10px -32px -14px;padding:0 32px;border-top:1px solid var(--line)}
.tabsp{flex:1}
.hv{background:var(--accent);border:0;color:#fff;border-radius:7px;padding:7px 13px;font-weight:700;font-size:13px;cursor:pointer}
.hv:hover{filter:brightness(1.08)}
.hv:disabled{opacity:.55;cursor:default}
.hvmsg{color:var(--mut);font-size:12px;margin-right:4px;white-space:nowrap}
.gear{background:none;border:0;color:var(--mut);font-size:17px;cursor:pointer;padding:4px 8px;margin-left:2px}
.gear:hover{color:var(--fg)}
.sh{background:transparent;border:1px solid var(--accent);color:var(--accent);border-radius:7px;padding:5px 11px;font-size:12px;font-weight:700;cursor:pointer;margin-left:8px}
.sh:hover{background:var(--accent);color:#fff}
.sh:disabled{opacity:.55;cursor:default}
.catbar{margin:4px 0 14px;color:var(--mut);font-size:14px;display:flex;align-items:center;gap:4px}
.catbar b{color:var(--fg)}
.shf{display:flex;gap:10px;align-items:baseline;margin:8px 0;font-size:13px}
.shf b{color:var(--accent);min-width:70px}
.pth{color:var(--mut);word-break:break-all;font-family:ui-monospace,Menlo,monospace;font-size:12px}
.plhead{display:flex;align-items:center;justify-content:space-between;margin:6px 0 16px}
.plhead h2{margin:0}
.pllist{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:12px}
.plcard{display:flex;align-items:center;gap:12px;background:#141821;border:1px solid var(--line);border-radius:12px;padding:14px 16px;cursor:pointer}
.plcard:hover{border-color:var(--accent)}
.plemoji{font-size:26px;line-height:1;flex:none}
.plname{font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pln{color:var(--mut);font-size:12px;margin-top:2px}
.plbar{display:flex;align-items:center;gap:16px;color:var(--mut);font-size:13px;margin:2px 0 14px;flex-wrap:wrap}
.plsort select{margin-left:4px}
.plhint{color:var(--mut);font-size:12px}
.plrows{display:flex;flex-direction:column;gap:6px}
.plrow{display:flex;align-items:center;gap:10px;background:#141821;border:1px solid var(--line);border-radius:9px;padding:9px 12px}
.plrow.dragging{opacity:.5;border-color:var(--accent)}
.pgrip{cursor:grab;color:var(--mut);font-size:16px;user-select:none;flex:none}
.plbody{flex:1;cursor:pointer;min-width:0}
.plrt{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.plrm{color:var(--mut);font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.plx{background:none;border:0;color:var(--mut);cursor:pointer;font-size:14px;padding:4px 8px;flex:none}
.plx:hover{color:#e0506b}
.tab{background:none;border:0;color:var(--mut);padding:11px 18px;font-weight:700;font-size:14px;
  cursor:pointer;border-bottom:2px solid transparent}
.tab:hover{color:var(--fg)}
.tab.on{color:var(--fg);border-bottom-color:var(--accent)}
.tab .tn{color:var(--mut);font-weight:500;font-size:12px}
.divelist{display:flex;flex-direction:column;gap:12px;padding:22px 0 60px}
.divecard{background:var(--bg2);border:1px solid var(--line);border-radius:12px;padding:15px 20px;cursor:pointer}
.divecard:hover{border-color:#3a4252}
.divecard h3{margin:0 0 3px;font-size:17px}
.divecard .dmeta{color:var(--mut);font-size:12px}
.divecard .dprev{color:var(--mut);font-size:13px;margin-top:7px}
.divereport{padding:18px 0 80px;max-width:900px}
.divereport .rtop{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:4px}
.divereport h2{margin:0;font-size:22px}
.divereport .task{color:var(--mut);font-size:13px;margin:8px 0 2px}
.dsec{margin-top:22px;font-weight:800;font-size:13px;letter-spacing:.4px;color:var(--mut);text-transform:uppercase}
.dpaper{background:var(--bg2);border:1px solid var(--line);border-radius:10px;padding:12px 16px;margin:10px 0}
.dpaper .pt{font-weight:600;cursor:pointer}
.dpaper .pt:hover{color:var(--accent)}
.dpaper .pmeta{color:var(--mut);font-size:12px;margin-top:2px}
.dpaper .pw{font-size:13px;margin-top:6px;line-height:1.5}
.dplan{background:var(--bg2);border:1px solid var(--line);border-radius:10px;padding:12px 18px 12px 38px;margin-top:10px}
.dplan li{margin:7px 0;line-height:1.5}
.bk{background:var(--bg2);border:1px solid var(--line);color:var(--fg);border-radius:8px;padding:6px 12px;cursor:pointer;font-weight:600}
.bk:hover{border-color:#3a4252}
</style></head>
<body>
<header>
  <div class="brand">Paper<b>·</b>Agent</div>
  <form class="search" onsubmit="return doSearch(event)">
    <input id="q" placeholder="Filter your library… (Enter = search new by topic)" autocomplete="off">
    <button type="submit">Search new ↗</button>
    <button type="button" class="alt" onclick="doTitle()" title="Find a paper by title (typos OK)">By title</button>
    <button type="button" class="alt" onclick="doRandom()" title="A random fresh set across all your subjects">🎲 Random</button>
    <button type="button" class="alt" id="refreshBtn" onclick="doRefresh()" title="Reload your library — pick up papers added by the daily job or /phone-a-paper (no relaunch)"><span class="ico">⟳</span> Refresh</button>
  </form>
  <div class="stat" id="stat"></div>
  <div class="tabs" id="tabs">
    <button class="tab on" data-tab="library" onclick="setTab('library')">Library</button>
    <button class="tab" data-tab="dives" onclick="setTab('dives')">📞 Dives <span class="tn" id="tabDiveN"></span></button>
    <button class="tab" data-tab="playlists" onclick="setTab('playlists')">🎵 Playlists <span class="tn" id="tabPlN"></span></button>
    <div class="tabsp"></div>
    <span class="hvmsg" id="hvMsg"></span>
    <button class="hv" id="hvBtn" onclick="doHarvest()" title="Fetch fresh papers across ALL your subjects and file the new ones into the corpus">⬇ Fetch new papers</button>
    <button class="gear" onclick="openSettings()" title="Settings">⚙</button>
  </div>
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
let DATA=null, FILTER={q:"",subject:null,cls:null,status:null,flagged:null};

const esc=s=>(""+(s==null?"":s)).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
// Open a paper's page. In the native PaperAgent.app window (WKWebView) window.open is
// a no-op, so hand the URL to the Python bridge, which opens your default browser.
// In an ordinary browser there's no bridge, so fall back to a normal new tab.
// PAPER_BROWSER: null = setting unset (desktop app uses its env/default); "system" = OS default;
// a bundle id = that browser. Set from the saved setting on boot / in settings.
let PAPER_BROWSER=null;
function openPaper(url){
  if(!url||url==="#")return;
  try{
    if(window.pywebview&&window.pywebview.api&&window.pywebview.api.open_external){
      window.pywebview.api.open_external(url, PAPER_BROWSER);return;
    }
  }catch(e){}
  window.open(url,"_blank");
}
// ---- Settings (gear): which browser opens paper links ----
function openSettings(){
  const opts=[["system","System default"],["com.google.Chrome","Google Chrome"],["com.brave.Browser","Brave"],
    ["org.mozilla.firefox","Firefox"],["com.apple.Safari","Safari"],["com.microsoft.edgemac","Microsoft Edge"],
    ["company.thebrowser.Browser","Arc"]];
  const cur=PAPER_BROWSER==null?"system":PAPER_BROWSER;
  const known=opts.some(o=>o[0]===cur);
  let sel=opts.map(o=>`<option value="${o[0]}" ${o[0]===cur?"selected":""}>${o[1]}</option>`).join("");
  sel+=`<option value="__custom__" ${known?"":"selected"}>Custom bundle id…</option>`;
  document.getElementById("modal").innerHTML=`<div class="sheet"><div class="top" style="background:linear-gradient(135deg,#1d2430,#11141a)">
    <div class="x" onclick="closeDetail()">×</div><div class="cls">Settings</div>
    <h2>Open paper links in</h2><div class="meta">Which browser the app opens paper links in — leaves your system default for everything else. “System default” uses the OS handler. Remembered across launches. (Applies in the desktop app.)</div></div>
    <div class="bd">
      <div class="lab">Browser</div>
      <select id="setBrowser" class="fld" onchange="document.getElementById('setCustomWrap').style.display=this.value==='__custom__'?'':'none'">${sel}</select>
      <div id="setCustomWrap" style="margin-top:12px;display:${known?'none':''}">
        <div class="lab">Custom bundle id</div>
        <input id="setCustom" class="fld" placeholder="e.g. com.vivaldi.Vivaldi" value="${known?'':esc(cur)}" autocomplete="off">
      </div>
      <div class="acts"><button onclick="saveSettings()">Save</button><button class="sec" onclick="closeDetail()">Cancel</button></div>
      <div class="busy" id="setMsg"></div>
    </div></div>`;
  document.getElementById("modal").classList.add("open");
}
function saveSettings(){
  let v=document.getElementById("setBrowser").value;
  if(v==="__custom__")v=(document.getElementById("setCustom").value||"").trim();
  const msg=document.getElementById("setMsg");msg.textContent="Saving…";
  fetch("/api/set_setting",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({key:"paper_browser",value:v})}).then(r=>r.json()).then(d=>{
    if(d.ok){PAPER_BROWSER=v;msg.textContent="Saved ✓ — "+(v==="system"?"system default":v);setTimeout(closeDetail,700);}
    else msg.textContent="Failed: "+(d.error||"");}).catch(e=>{msg.textContent="Error";});
}
// ---- Large-scale harvest: fetch + file fresh papers across all subjects ----
let _hvPoll=null;
function doHarvest(){
  const btn=document.getElementById("hvBtn"),msg=document.getElementById("hvMsg");
  if(btn.disabled)return;
  btn.disabled=true;msg.textContent="starting…";
  fetch("/api/harvest_start",{method:"POST"}).then(r=>r.json()).then(d=>{
    if(!d.ok&&!(d.status&&d.status.running)){btn.disabled=false;msg.textContent="couldn't start: "+(d.error||"");return;}
    if(_hvPoll)clearInterval(_hvPoll);_hvPoll=setInterval(pollHarvest,1500);pollHarvest();
  }).catch(e=>{btn.disabled=false;msg.textContent="error";});
}
function pollHarvest(){
  fetch("/api/harvest_status").then(r=>r.json()).then(s=>{
    const btn=document.getElementById("hvBtn"),msg=document.getElementById("hvMsg");if(!msg)return;
    if(s.running){msg.textContent=`fetching ${s.i}/${s.n} · ${esc(s.current||"")} · +${s.added} new`;}
    else{if(_hvPoll){clearInterval(_hvPoll);_hvPoll=null;}btn.disabled=false;
      if(s.error)msg.textContent="error: "+s.error;
      else{const m=Object.values(s.per||{}).filter(x=>x>0).length;
        msg.textContent=`✓ added ${s.added} new paper${s.added===1?"":"s"} across ${m} subject${m===1?"":"s"}`;
        doRefresh();setTimeout(()=>{if(msg.textContent[0]==="✓")msg.textContent="";},9000);}
    }
  }).catch(()=>{});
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
// --- PubPeer integrity flag (flag, never block) ---
const PP_EMOJI={retracted:"🛑",concern:"⚠️",commented:"💬"};
const PP_LABEL={retracted:"Retracted",concern:"Concern raised",commented:"PubPeer comments"};
function ppInfo(p){const pp=p&&p.pubpeer;if(!pp)return null;const t=pp.tier||"clean";if(t==="clean")return null;
  return {tier:t,emoji:PP_EMOJI[t]||"⚠️",label:PP_LABEL[t]||t,count:pp.count||0,url:pp.url||"",updates:pp.updates||[]};}
function ppBadge(p){const i=ppInfo(p);if(!i)return"";
  const tip=i.label+(i.count?" · "+i.count+" comment"+(i.count!==1?"s":""):"")+" — flagged on PubPeer";
  return `<span class="pppill ${i.tier}" title="${esc(tip)}">${i.emoji} ${esc(i.label)}</span>`;}
function ppTitle(x){return x.toLowerCase().replace(/\b\w/g,c=>c.toUpperCase());}
function ppBanner(p){const i=ppInfo(p);if(!i)return"";
  const extra=i.updates.filter(u=>u!=="RETRACTED").map(ppTitle).join(", ");
  const bits=[i.label,i.count?(i.count+" PubPeer comment"+(i.count!==1?"s":"")):"",extra].filter(Boolean).join(" · ");
  const link=i.url?`<a href="#" onclick="openPaper('${esc(i.url)}');return false;">View PubPeer thread ↗</a>`:"";
  return `<div class="ppbanner ${i.tier}"><span class="ppe">${i.emoji}</span><div><b>${esc(bits)}</b>`+
    `<div class="ppsub">Flagged from PubPeer — read the thread and judge for yourself. The agent flags but never removes a paper.</div></div>${link}</div>`;}

// Registry so a card's full record is reachable by the detail panel. Rebuilt each
// render() so it never grows unbounded.
let CARD_REG={}, CARD_SEQ=0;
function regCard(p){const id="c"+(CARD_SEQ++);CARD_REG[id]=p;return id;}

function card(p,opts={}){
  const subj=p.subject||opts.subject||"", cls=p.class||opts.cls||"";
  const rv=p.review||null;
  const hook=p.pitch||p.hook||"";
  const inc=p.in_corpus?`<span class="src">● in library</span>`:"";
  const id=regCard({...p,_subj:subj,_cls:cls,_corpus:opts.corpus||p.in_corpus||false});
  const pp=ppBadge(p);
  return `<div class="card" onclick="openDetail('${id}')">
    ${cover(cls,subj,p.title)}${badge(rv)}
    <div class="body">
      ${pp?`<div class="ppline">${pp}</div>`:""}
      <div class="auth">${esc(authStr(p.authors))}${p.year?" · "+p.year:""}</div>
      <div class="hook">${esc(hook)}</div>
      <div class="src">${esc(p.source||"")} ${inc}</div>
    </div></div>`;
}

// Detail panel: full blurb + abstract + your notes + lineage + related + actions.
let CUR_DETAIL=null;
function openDetail(id){
  const p=CARD_REG[id]; if(!p)return;
  CUR_DETAIL=id;
  const subj=p.subject||p._subj||"", cls=p.class||p._cls||"";
  const h=hue(subj); const g=`linear-gradient(135deg,hsl(${h} 48% 26%),hsl(${(h+40)%360} 55% 15%))`;
  const blurb=p.pitch||p.hook||"";
  const abs=p.abstract||"";
  const rv=p.review||null; const bg=badge(rv);
  const meta=[authStr(p.authors),p.year,subj,p.source].filter(Boolean).map(esc).join(" · ");
  const sc=Object.entries(p.scores||{}).map(([k,v])=>`<span class="pip">${esc(k)} <b>${v}</b></span>`).join("");
  let pdf="";
  if((p.url||"").includes("arxiv.org/abs/"))pdf=p.url.replace("/abs/","/pdf/");
  const canMove=!!p._corpus;
  const canAdd=!p._corpus&&!p.in_corpus;              // a searched/result paper not yet filed
  const allSubs=((DATA&&DATA.subject_names)||[]);
  const opts=allSubs.filter(s=>s!==subj)
    .map(s=>`<option value="${esc(s)}">${esc(s)}</option>`).join("");
  const addOpts=allSubs.map(s=>`<option value="${esc(s)}">${esc(s)}</option>`).join("");
  const acts=[
    p.url?`<a href="#" onclick="openPaper('${esc(p.url)}');return false;">Open paper ↗</a>`:"",
    pdf?`<a href="#" class="sec" onclick="openPaper('${esc(pdf)}');return false;">PDF ↗</a>`:"",
    `<button class="sec" onclick="doNote('${id}')">📝 Notes</button>`,
    `<button class="sec" onclick="shareItem('paper','${id}',this)" title="Save a shareable HTML + Markdown file of this paper (with your note)">⤴ Share</button>`,
    `<button class="sec" onclick="togglePlay()">🎵 Playlist</button>`,
    `<button class="sec" onclick="doMoreLike('${id}')">✨ More like this</button>`,
    (canAdd&&addOpts)?`<button class="sec" onclick="toggleAdd()">➕ Add to library</button>`:"",
    (canMove&&opts)?`<button class="sec" onclick="toggleMove()">🗂 Move…</button>`:"",
    `<button class="sec" onclick="closeDetail()">Close</button>`,
  ].filter(Boolean).join("");
  const moveCtl=(canMove&&opts)?`<div class="mv" id="dmove" style="display:none">
      <span>Move to</span><select id="dmoveSel">${opts}</select>
      <button class="sec" onclick="doMove('${id}')">Move</button>
      <span class="busy" id="dmoveMsg"></span></div>`:"";
  const addCtl=(canAdd&&addOpts)?`<div class="mv" id="dadd" style="display:none">
      <span>Add to</span><select id="daddSel">${addOpts}</select>
      <button class="sec" onclick="doAdd('${id}')">Add</button>
      <span class="busy" id="daddMsg"></span></div>`:"";
  const plOpts=((DATA&&DATA.playlists)||[]).map(pl=>`<option value="${esc(pl.id)}">${esc((pl.emoji||"🎵")+" "+pl.name)}</option>`).join("");
  const playSubj=canAdd?`<span>file into</span><select id="dplaySubj" class="fld" style="max-width:150px">${addOpts}</select> `:"";
  const playCtl=`<div class="mv" id="dplay" style="display:none">
      ${playSubj}<span>playlist</span><select id="dplaySel" onchange="plSelChange()">${plOpts}<option value="__new__">＋ New…</option></select>
      <input id="dplayNew" class="fld" style="display:none;max-width:160px" placeholder="new playlist name" autocomplete="off">
      <button class="sec" onclick="doPlayAdd('${id}')">Add</button><span class="busy" id="dplayMsg"></span></div>`;
  document.getElementById("modal").innerHTML=`<div class="sheet">
    <div class="top" style="background:${g}">
      <div class="x" onclick="closeDetail()" title="Close">×</div>
      <div class="cls">${esc(cls)}${subj?" · "+esc(subj):""}</div>
      <h2>${esc(p.title)} ${bg}</h2>
      <div class="meta">${meta||""}</div>
      ${sc?`<div class="scores">${sc}</div>`:""}
    </div>
    <div class="bd">
      ${ppBanner(p)}
      <div id="dmore"></div>
      ${blurb?`<div class="lab">Why it's interesting</div><div class="blurb">${esc(blurb)}</div>`:""}
      <div class="lab">Abstract</div>
      ${abs?`<div class="abs">${esc(abs)}</div>`:`<div class="none">No abstract stored for this entry — open the paper to read it.</div>`}
      <div id="dlin"></div>
      <div class="lab" style="margin-top:18px">Your notes &amp; review</div>
      <div id="dnote"><div class="busy">loading…</div></div>
      <div class="lab" style="margin-top:18px">Related in your library</div>
      <div id="drel" class="mini"><div class="busy">loading…</div></div>
      <div class="acts">${acts}</div>
      ${addCtl}
      ${playCtl}
      ${moveCtl}
    </div></div>`;
  document.getElementById("modal").classList.add("open");
  loadPaperExtra(p);
}
function closeDetail(){const m=document.getElementById("modal");m.classList.remove("open");m.innerHTML="";CUR_DETAIL=null;}
function toggleAdd(){const m=document.getElementById("dadd");if(m)m.style.display=m.style.display==="none"?"flex":"none";}
document.addEventListener("keydown",e=>{if(e.key==="Escape")closeDetail();});
function toggleMove(){const m=document.getElementById("dmove");if(m)m.style.display=m.style.display==="none"?"flex":"none";}

// Pull the dynamic parts of the detail panel (review note, lineage, related, suggestion).
function loadPaperExtra(p){
  const hint=(p.hook||p.pitch||"").slice(0,200);
  fetch("/api/paper?"+new URLSearchParams({title:p.title||"",hint}))
    .then(r=>r.json()).then(d=>{renderNote(d.note);renderLineage(d.lineage);renderRelated(d.related);
      const sel=document.getElementById("daddSel");               // pre-pick suggested category
      if(sel&&d.suggest){sel.value=d.suggest;const m=document.getElementById("daddMsg");if(m)m.textContent="suggested: "+d.suggest;}})
    .catch(()=>{});
}
function renderNote(n){
  const el=document.getElementById("dnote"); if(!el)return;
  if(!n||!n.exists){el.innerHTML=`<div class="none">No note yet — click “📝 Notes” to start one.</div>`;return;}
  let body=n.review?esc(n.review):`<span class="none">Stub created; no written review yet.</span>`;
  const bits=[];
  if(n.status)bits.push("status: "+esc(n.status));
  if(n.verdict)bits.push("verdict: "+esc(n.verdict));
  if(n.more)bits.push("More like this: "+esc(n.more));
  if(n.less)bits.push("Less like this: "+esc(n.less));
  let h=`<div class="note">${body}${bits.length?`<div class="mk">${bits.join(" · ")}</div>`:""}</div>`;
  const link=n.obsidian_url||n.file_url;
  const label=n.obsidian_url?"Open note in Obsidian ↗":"Open note file ↗";
  if(link)h+=`<div class="mv"><button class="sec" onclick="openPaper('${esc(link)}')">${label}</button></div>`;
  el.innerHTML=h;
}
function renderLineage(lin){
  const el=document.getElementById("dlin"); if(!el)return;
  if(!lin||(!lin.parents.length&&!lin.children.length)){el.innerHTML="";return;}
  let h=`<div class="lab" style="margin-top:18px">Lineage</div><div class="lin">`;
  lin.parents.forEach(x=>{h+=`<div><span class="arrow">↳ recommended because you read</span> <b>${esc(x.parent_title)}</b></div>`;});
  lin.children.forEach(x=>{h+=`<div><span class="arrow">→ led to recommendation</span> <b>${esc(x.child_title)}</b> <span class="mk">(${esc(x.date||"")})</span></div>`;});
  el.innerHTML=h+`</div>`;
}
function renderRelated(rel){
  const el=document.getElementById("drel"); if(!el)return;
  if(!rel||!rel.length){el.innerHTML=`<div class="none">No close matches in your library.</div>`;return;}
  el.innerHTML=rel.map(r=>{const id=regCard({...r,_subj:r.subject,_cls:r.class,_corpus:true});
    return `<div class="m" onclick="openDetail('${id}')"><div class="mt">${esc(r.title)}</div>
      <div class="ms">${esc(r.subject||"")}${r.year?" · "+r.year:""}</div></div>`;}).join("");
}
function _paperBody(p){return {title:p.title,authors:p.authors,year:p.year,subject:p.subject||p._subj,
  class:p.class||p._cls,url:p.url,doi:p.doi,abstract:p.abstract,hook:p.hook||p.pitch};}
// Feature 1: ensure (create if missing) the review note and open it (Obsidian or file).
function doNote(id){const p=CARD_REG[id];if(!p)return;
  const el=document.getElementById("dnote");if(el)el.insertAdjacentHTML("afterbegin",`<div class="busy">opening note…</div>`);
  fetch("/api/open_note",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(_paperBody(p))})
    .then(r=>r.json()).then(d=>{const link=d.obsidian_url||d.file_url; if(d.ok&&link){openPaper(link);loadPaperExtra(p);}});}
// Feature 6: reorganize into another category.
function doMove(id){const p=CARD_REG[id];if(!p)return;
  const to=document.getElementById("dmoveSel").value, from=p.subject||p._subj||"";
  const msg=document.getElementById("dmoveMsg");if(msg)msg.textContent="moving…";
  fetch("/api/move_paper",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({from,to,title:p.title,url:p.url,doi:p.doi,id:p.id})})
    .then(r=>r.json()).then(d=>{if(d.ok){if(msg)msg.textContent="moved to "+to+" ✓";
      refreshData(()=>{closeDetail();render();});}else if(msg)msg.textContent="move failed";});}
// Feature 7: file a searched paper into the library (category pre-suggested, user can change).
function doAdd(id){const p=CARD_REG[id];if(!p)return;
  const sub=document.getElementById("daddSel").value;
  const msg=document.getElementById("daddMsg");if(msg)msg.textContent="adding…";
  fetch("/api/add_to_library",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({..._paperBody(p),subject:sub,source:p.source})})
    .then(r=>r.json()).then(d=>{if(d.ok){if(msg)msg.textContent=(d.added?"added to ":"already in ")+sub+" ✓";
      refreshData(()=>{closeDetail();render();});}else if(msg)msg.textContent="add failed: "+(d.error||"");});}
// Feature 4: ask the real agent for a similar read (costs tokens, ~1-2 min) + lineage.
function doMoreLike(id){const p=CARD_REG[id];if(!p)return;
  const el=document.getElementById("dmore");
  el.innerHTML=`<div class="busy">Asking the agent for a similar read… (1–2 min, uses the Claude CLI)</div>`;
  fetch("/api/recommend_similar",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({title:p.title,hook:p.hook||p.pitch})})
    .then(r=>r.json()).then(d=>{const rec=d.recommendation||{};
      if(d.ok){el.innerHTML=`<div class="busy">✓ New similar pick: ${esc(rec.title||"")} — see it on the dashboard.</div>`;
        refreshData(()=>loadPaperExtra(p));}
      else el.innerHTML=`<div class="busy">Couldn't get one: ${esc(rec.error||"error")}</div>`;})
    .catch(e=>{el.innerHTML=`<div class="busy">Error: ${esc(""+e)}</div>`;});}
function updateStat(nd){const st=document.getElementById("stat");
  if(st)st.textContent=`${nd.stats.papers} papers · ${nd.stats.subjects} subjects · ${nd.stats.reviews} reviewed · built ${nd.generated_at}`;}
function refreshData(cb){fetch("/api/data").then(r=>r.json()).then(nd=>{DATA=nd;updateStat(nd);if(cb)cb();});}
// Manual refresh (⟳ button): reload the corpus and re-render the current view — picks up
// papers added OUTSIDE this window (the daily job, /phone-a-paper) without a relaunch.
function doRefresh(){const b=document.getElementById("refreshBtn");if(b)b.classList.add("busy");
  fetch("/api/data").then(r=>r.json()).then(nd=>{DATA=nd;updateStat(nd);render();})
    .catch(()=>{}).finally(()=>{if(b)b.classList.remove("busy");});}
// Auto-refresh when the window regains focus / becomes visible: quietly reload, and only
// re-render if the library actually changed, so it never jostles the view for nothing.
function quietRefresh(){fetch("/api/data").then(r=>r.json()).then(nd=>{
  const changed=!DATA||nd.generated_at!==DATA.generated_at||nd.stats.papers!==DATA.stats.papers||nd.stats.subjects!==DATA.stats.subjects;
  DATA=nd;updateStat(nd);if(changed)render();}).catch(()=>{});}
// Feature 5: add a new category (in-page form; WKWebView has no window.prompt).
function addCategory(){
  document.getElementById("modal").innerHTML=`<div class="sheet"><div class="top" style="background:linear-gradient(135deg,#1d2430,#11141a)">
    <div class="x" onclick="closeDetail()">×</div><div class="cls">New category</div>
    <h2>Add a subject</h2><div class="meta">Leave the search terms blank and they're auto-derived from the name, so the daily job grows this category too. Set your own for finer control.</div></div>
    <div class="bd">
      <div class="lab">Name (letters/numbers)</div><input id="ncName" class="fld" placeholder="e.g. SingleCellOmics" autocomplete="off">
      <div class="lab" style="margin-top:12px">Type</div>
      <select id="ncClass" class="fld"><option value="method">method</option><option value="bio">bio</option></select>
      <div class="lab" style="margin-top:12px">arXiv categories (comma-sep, optional)</div><input id="ncCats" class="fld" placeholder="e.g. q-bio.GN, cs.LG" autocomplete="off">
      <div class="lab" style="margin-top:12px">arXiv search terms (comma-sep, optional)</div><input id="ncATerms" class="fld" placeholder="e.g. single cell, scRNA-seq" autocomplete="off">
      <div class="lab" style="margin-top:12px">Europe PMC terms (comma-sep, optional)</div><input id="ncETerms" class="fld" placeholder="e.g. single-cell transcriptomics" autocomplete="off">
      <div class="acts"><button onclick="submitCategory()">Create</button><button class="sec" onclick="closeDetail()">Cancel</button></div>
      <div class="busy" id="ncMsg"></div>
    </div></div>`;
  document.getElementById("modal").classList.add("open");
  const f=document.getElementById("ncName");if(f)f.focus();
}
function submitCategory(){
  const name=document.getElementById("ncName").value.trim();
  const msg=document.getElementById("ncMsg");
  if(!name){msg.textContent="name is required";return;}
  const split=s=>s.split(",").map(x=>x.trim()).filter(Boolean);
  const body={name,class:document.getElementById("ncClass").value,
    arxiv_cats:split(document.getElementById("ncCats").value),
    arxiv_terms:split(document.getElementById("ncATerms").value),
    epmc_terms:split(document.getElementById("ncETerms").value)};
  msg.textContent="creating…";
  fetch("/api/add_subject",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})
    .then(r=>r.json()).then(d=>{if(d.ok){msg.textContent="created ✓";refreshData(()=>{closeDetail();render();});}
      else msg.textContent="failed: "+(d.message||"");});
}
function shelf(title,items,opts={}){
  if(!items||!items.length)return opts.keep?`<section class="shelf"><h2>${esc(title)}</h2>
    <div class="empty">${esc(opts.empty||"Nothing here yet.")}</div></section>`:"";
  return `<section class="shelf"><h2>${esc(title)} <span class="n">${items.length}</span></h2>
    <div class="row">${items.map(p=>card(p,opts)).join("")}</div></section>`;
}
function heroHTML(h){
  if(!h)return"";
  const sc=Object.entries(h.scores||{}).map(([k,v])=>`<span class="pip">${esc(k)} <b>${v}</b></span>`).join("");
  // feature 8: the hero opens the SAME detail popup (notes, lineage, more-like-this) as any card.
  const id=regCard({...h,_subj:h.subject||"",_cls:h.class||"",_corpus:false});
  return `<div class="hero" onclick="openDetail('${id}')" style="cursor:pointer" title="Open details">
    <span class="tag">Today's recommendation · ${esc(h.class||"")}</span>
    <h1>${esc(h.title)}</h1>
    <div class="meta">${esc(h.authors_line||"")} ${h.subject?"· "+esc(h.subject):""} · ${esc(h.date||"")}</div>
    <div class="pitch">${esc(h.pitch||"")}</div>
    <div class="scores">${sc}</div>
    ${h.url?`<a class="read" href="${esc(h.url)}" onclick="event.stopPropagation();openPaper('${esc(h.url)}');return false;">Read it ↗</a>`:""}
    <span class="herohint">· or click anywhere for notes, lineage &amp; more</span>
  </div>`;
}

function matches(p,subj,cls){
  const q=FILTER.q.toLowerCase();
  if(FILTER.flagged){const pp=p.pubpeer;if(!pp||!pp.tier||pp.tier==="clean")return false;}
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

// ---- Tabs: Library | Dives (phone-a-paper reports) ----
let TAB="library", DIVE=null, PLAYLIST=null;
function syncTabBar(){
  document.querySelectorAll(".tab").forEach(b=>b.classList.toggle("on",b.dataset.tab===TAB));
  const chips=document.getElementById("chips"), rb=document.querySelector(".recbar");
  if(chips)chips.style.display=TAB==="library"?"":"none";
  if(rb)rb.style.display=TAB==="library"?"":"none";
  const n=document.getElementById("tabDiveN");
  if(n)n.textContent=(DATA&&DATA.dives&&DATA.dives.length)?("· "+DATA.dives.length):"";
  const pn=document.getElementById("tabPlN");
  if(pn)pn.textContent=(DATA&&DATA.playlists&&DATA.playlists.length)?("· "+DATA.playlists.length):"";
}
function setTab(t){TAB=t;if(t!=="dives")DIVE=null;if(t!=="playlists")PLAYLIST=null;render();window.scrollTo(0,0);}
let LAST_SHARE=null;
function shareItem(kind, ident, btn){
  let id=ident;
  if(kind==="paper"){const p=CARD_REG[ident]; if(!p)return; id=p.title;}
  if(btn){btn.disabled=true; btn.dataset.o=btn.textContent; btn.textContent="saving…";}
  const done=()=>{if(btn){btn.disabled=false; btn.textContent=btn.dataset.o||"⤴ Share";}};
  fetch("/api/export",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({kind:kind,id:id,notes:true})}).then(r=>r.json()).then(d=>{
    done(); if(!d.ok){alert("Share failed: "+(d.error||"unknown"));return;} shareSheet(d);
  }).catch(e=>{done(); alert("Share failed.");});
}
function shareCategory(btn){ if(FILTER.subject) shareItem("category", FILTER.subject, btn); }
function shareSheet(d){
  LAST_SHARE=d;
  const hf=(d.files||[]).find(x=>x.fmt==="html")||{}, mf=(d.files||[]).find(x=>x.fmt==="md")||{};
  const url=location.origin+(d.html_url||"");
  document.getElementById("modal").innerHTML=`<div class="sheet"><div class="top" style="background:linear-gradient(135deg,#1d2a40,#11141a)">
    <div class="x" onclick="closeDetail()">×</div><div class="cls">Share</div>
    <h2>${esc(d.title||"Shared")}</h2>
    <div class="meta">Two self-contained files — anyone can open the .html in a browser, no app or account needed.</div></div>
    <div class="bd">
      <div class="shf"><b>HTML</b><span class="pth">${esc(hf.path||"")}</span></div>
      <div class="shf"><b>Markdown</b><span class="pth">${esc(mf.path||"")}</span></div>
      <div class="acts">
        <button onclick="openPaper('${esc(url)}')">Preview HTML ↗</button>
        <button class="sec" onclick="revealShare()">Reveal in Finder</button>
        <button class="sec" onclick="closeDetail()">Done</button>
      </div>
      <div class="busy" id="shMsg">Email or AirDrop the .html to a colleague; paste the .md into Slack, a doc, or Obsidian.</div>
    </div></div>`;
  document.getElementById("modal").classList.add("open");
}
function revealShare(){
  if(!LAST_SHARE)return; const f=(LAST_SHARE.files||[]).find(x=>x.fmt==="html")||(LAST_SHARE.files||[])[0]; if(!f)return;
  fetch("/api/reveal",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:f.path})})
    .then(r=>r.json()).then(d=>{const m=document.getElementById("shMsg"); if(m)m.textContent=d.ok?"Revealed in Finder.":"Open the folder shown above (reveal works in the desktop app on macOS).";}).catch(()=>{});
}
// ---- Playlists: custom, cross-subject collections ----
function plIndex(){const idx={};(DATA.subjects||[]).forEach(s=>(s.papers||[]).forEach(p=>{if(p._key)idx[p._key]={...p,subject:p.subject||s.name,class:p.class||s.class,in_corpus:true};}));return idx;}
function renderPlaylists(){
  const m=document.getElementById("main"), pls=(DATA.playlists||[]);
  if(PLAYLIST){const p=pls.find(x=>x.id===PLAYLIST); m.innerHTML=p?playlistView(p):`<div class="empty">That playlist is gone.</div>`; if(p)wirePlDrag(); return;}
  let h=`<div class="plhead"><h2>Your playlists</h2><button class="sh" onclick="newPlaylist()">＋ New playlist</button></div>`;
  h+= pls.length ? `<div class="pllist">`+pls.map(plCard).join("")+`</div>`
    : `<div class="empty">No playlists yet. Make one to group papers your own way — a project, a “for fun” list, a re-read queue — across subjects. Add papers from any paper’s popup (🎵 Playlist).</div>`;
  m.innerHTML=h;
}
function plCard(p){return `<div class="plcard" onclick="openPlaylist('${p.id}')"><div class="plemoji">${esc(p.emoji||"🎵")}</div><div style="min-width:0"><div class="plname">${esc(p.name)}</div><div class="pln">${p.count} paper${p.count===1?"":"s"}</div></div></div>`;}
function openPlaylist(id){PLAYLIST=id;TAB="playlists";render();window.scrollTo(0,0);}
function backToPlaylists(){PLAYLIST=null;render();window.scrollTo(0,0);}
const PL_SORTS={added:"Order added",title:"Title A–Z",year:"Year",custom:"Custom (drag)"};
function playlistView(p){
  const idx=plIndex(), sort=p.sort||"added";
  let rows=(p.items||[]).map(it=>({it,r:idx[it.key]}));
  if(sort==="title")rows.sort((a,b)=>(((a.r&&a.r.title)||a.it.title||"").toLowerCase()).localeCompare(((b.r&&b.r.title)||b.it.title||"").toLowerCase()));
  else if(sort==="year")rows.sort((a,b)=>(((b.r&&b.r.year)||0)-((a.r&&a.r.year)||0)));
  else if(sort==="added")rows.sort((a,b)=>((a.it.added_at||"").localeCompare(b.it.added_at||"")));
  const sel=Object.keys(PL_SORTS).map(k=>`<option value="${k}" ${k===sort?"selected":""}>${PL_SORTS[k]}</option>`).join("");
  let h=`<div class="rtop"><button class="bk" onclick="backToPlaylists()">← Playlists</button>`+
    `<button class="sh" onclick="shareItem('playlist','${p.id}',this)" title="Share this playlist as HTML + Markdown">⤴ Share</button>`+
    `<button class="sh" onclick="editPlaylist('${p.id}')">✎ Rename</button>`+
    `<button class="sh" onclick="confirmDeletePlaylist('${p.id}')">🗑 Delete</button>`+
    `<h2>${esc(p.emoji||"🎵")} ${esc(p.name)}</h2></div>`+
    `<div class="plbar"><span>${rows.length} paper${rows.length===1?"":"s"}</span>`+
    `<label class="plsort">Sort <select onchange="setPlSort('${p.id}',this.value)">${sel}</select></label>`+
    `<span class="plhint">drag ⠿ to make a custom order</span></div>`;
  if(!rows.length)return h+`<div class="empty">Empty — add papers from any paper’s popup (🎵 Playlist).</div>`;
  h+=`<div class="plrows" id="plrows" data-pl="${p.id}">`;
  rows.forEach(({it,r})=>{
    const title=(r&&r.title)||it.title||"(removed)";
    const meta=r?`${esc(authStr(r.authors))}${r.year?" · "+r.year:""}${r.subject?" · "+esc(r.subject):""}`:`<i>no longer in your library</i>`;
    const cid=r?regCard({...r,_corpus:true}):"";
    h+=`<div class="plrow" draggable="true" data-key="${esc(it.key)}"><span class="pgrip">⠿</span>`+
       `<div class="plbody" ${r?`onclick="openDetail('${cid}')"`:""}><div class="plrt">${esc(title)}</div><div class="plrm">${meta}</div></div>`+
       `<button class="plx" title="Remove from playlist" onclick="plRemove('${p.id}','${esc(it.key)}',event)">✕</button></div>`;
  });
  return h+`</div>`;
}
function wirePlDrag(){
  const box=document.getElementById("plrows"); if(!box)return; let drag=null;
  box.querySelectorAll(".plrow").forEach(row=>{
    row.addEventListener("dragstart",()=>{drag=row;row.classList.add("dragging");});
    row.addEventListener("dragend",()=>{row.classList.remove("dragging");drag=null;plPersist(box);});
    row.addEventListener("dragover",e=>{e.preventDefault();if(!drag)return;const a=plAfter(box,e.clientY);if(a==null)box.appendChild(drag);else box.insertBefore(drag,a);});
  });
}
function plAfter(box,y){const els=[...box.querySelectorAll(".plrow:not(.dragging)")];let best={o:-Infinity,el:null};els.forEach(c=>{const b=c.getBoundingClientRect();const o=y-b.top-b.height/2;if(o<0&&o>best.o)best={o,el:c};});return best.el;}
function plPersist(box){const keys=[...box.querySelectorAll(".plrow")].map(r=>r.dataset.key);const pid=box.dataset.pl;
  fetch("/api/playlist_reorder",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:pid,keys})}).then(()=>refreshData(()=>{if(TAB==="playlists")render();}));}
function setPlSort(id,sort){fetch("/api/playlist_set_sort",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id,sort})}).then(()=>refreshData(()=>{if(TAB==="playlists")render();}));}
function plRemove(id,key,ev){if(ev)ev.stopPropagation();fetch("/api/playlist_remove",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id,key})}).then(()=>refreshData(()=>{if(TAB==="playlists")render();}));}
function plSheet(title,name,emoji,onsave){
  window.__plSave=onsave;
  document.getElementById("modal").innerHTML=`<div class="sheet"><div class="top" style="background:linear-gradient(135deg,#2a1d40,#141119)">`+
    `<div class="x" onclick="closeDetail()">×</div><div class="cls">Playlist</div><h2>${esc(title)}</h2>`+
    `<div class="meta">Group papers your own way, across subjects. Playlists never fetch and never move a paper’s home subject.</div></div>`+
    `<div class="bd"><div class="lab">Emoji</div><input id="plEmoji" class="fld" style="max-width:90px" value="${esc(emoji||"")}" placeholder="🎵" autocomplete="off">`+
    `<div class="lab" style="margin-top:12px">Name</div><input id="plName" class="fld" value="${esc(name||"")}" placeholder="e.g. Project ALKBH1" autocomplete="off">`+
    `<div class="acts"><button onclick="plSave()">Save</button><button class="sec" onclick="closeDetail()">Cancel</button></div><div class="busy" id="plMsg"></div></div></div>`;
  document.getElementById("modal").classList.add("open");const fn=document.getElementById("plName");if(fn)fn.focus();
}
function plSave(){const name=(document.getElementById("plName").value||"").trim();const emoji=(document.getElementById("plEmoji").value||"").trim();
  if(!name){document.getElementById("plMsg").textContent="Name required.";return;}if(window.__plSave)window.__plSave(name,emoji);}
function newPlaylist(){plSheet("New playlist","","🎵",(name,emoji)=>{
  fetch("/api/playlist_create",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({name,emoji})}).then(r=>r.json()).then(d=>{if(d.ok){closeDetail();refreshData(()=>{PLAYLIST=d.playlist.id;render();});}else document.getElementById("plMsg").textContent=d.error||"failed";});});}
function editPlaylist(id){const p=(DATA.playlists||[]).find(x=>x.id===id);if(!p)return;plSheet("Rename playlist",p.name,p.emoji,(name,emoji)=>{
  fetch("/api/playlist_rename",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id,name,emoji})}).then(()=>{closeDetail();refreshData(()=>render());});});}
function confirmDeletePlaylist(id){const p=(DATA.playlists||[]).find(x=>x.id===id);
  document.getElementById("modal").innerHTML=`<div class="sheet"><div class="top" style="background:linear-gradient(135deg,#40201d,#19110f)">`+
    `<div class="x" onclick="closeDetail()">×</div><div class="cls">Delete playlist</div><h2>Delete “${esc(p?p.name:"")}”?</h2>`+
    `<div class="meta">The playlist is removed. Your papers stay in the library — only this grouping goes away.</div></div>`+
    `<div class="bd"><div class="acts"><button onclick="doDeletePlaylist('${id}')">Delete playlist</button><button class="sec" onclick="closeDetail()">Cancel</button></div></div></div>`;
  document.getElementById("modal").classList.add("open");}
function doDeletePlaylist(id){fetch("/api/playlist_delete",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id})}).then(()=>{closeDetail();PLAYLIST=null;refreshData(()=>render());});}
function togglePlay(){const m=document.getElementById("dplay");if(m)m.style.display=m.style.display==="none"?"flex":"none";}
function plSelChange(){const s=document.getElementById("dplaySel"),n=document.getElementById("dplayNew");if(n)n.style.display=(s.value==="__new__")?"":"none";}
function doPlayAdd(cid){const p=CARD_REG[cid];if(!p)return;const sel=document.getElementById("dplaySel"),msg=document.getElementById("dplayMsg");if(!sel)return;
  const rec={id:p.id,doi:p.doi,title:p.title,url:p.url};
  const addToPl=(pid)=>fetch("/api/playlist_add",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:pid,rec})}).then(r=>r.json()).then(d=>{msg.textContent=d.ok?(d.already?"Already in it ✓":"Added ✓"):("Failed: "+(d.error||""));refreshData();});
  const withPl=(pid)=>{const fresh=(!p._corpus&&!p.in_corpus);
    if(fresh){const ss=document.getElementById("dplaySubj");const subj=ss?ss.value:(p._subj||p.subject||(DATA.subject_names||[])[0]);msg.textContent="filing…";
      fetch("/api/add_to_library",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({...p,subject:subj})}).then(r=>r.json()).then(()=>addToPl(pid));}
    else addToPl(pid);};
  let pid=sel.value;
  if(pid==="__new__"){const nm=(document.getElementById("dplayNew").value||"").trim();if(!nm){msg.textContent="Type a name.";return;}msg.textContent="creating…";
    fetch("/api/playlist_create",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({name:nm,emoji:"🎵"})}).then(r=>r.json()).then(d=>{if(d.ok)withPl(d.playlist.id);else msg.textContent=d.error||"failed";});}
  else withPl(pid);
}
function openDive(id){DIVE=id;TAB="dives";render();window.scrollTo(0,0);}
function backToDives(){DIVE=null;render();window.scrollTo(0,0);}
function diveToCategory(cat){DIVE=null;setTab("library");setF("subject",cat);}
function renderDives(){
  const m=document.getElementById("main"), dives=(DATA.dives||[]);
  if(DIVE){const d=dives.find(x=>x.id===DIVE);m.innerHTML=d?diveReport(d):`<div class="empty">That dive is no longer here.</div>`;return;}
  if(!dives.length){m.innerHTML=`<div class="empty">No dives yet. Run <b>/phone-a-paper &lt;concept&gt;</b> — the literature it finds, why each paper helps, and the plan it drew up all land here.</div>`;return;}
  m.innerHTML=`<div class="divelist">`+dives.map(diveCard).join("")+`</div>`;
}
function diveCard(d){
  const n=(d.papers||[]).length, when=(d.created_at||"").replace("T"," ").slice(0,16);
  const prev=(d.plan&&d.plan.length)?esc(d.plan[0]):esc((d.papers&&d.papers[0]&&d.papers[0].why)||"");
  return `<div class="divecard" onclick="openDive('${d.id}')">
    <h3>${esc(d.concept||"(untitled dive)")}</h3>
    <div class="dmeta">${when} · ${n} paper${n===1?"":"s"} · ${esc(d.category||"—")}${d.category_created?" (new)":""}</div>
    ${prev?`<div class="dprev">▸ ${prev}</div>`:""}</div>`;
}
function diveReport(d){
  const when=(d.created_at||"").replace("T"," ").slice(0,16);
  let h=`<div class="divereport">
    <div class="rtop"><button class="bk" onclick="backToDives()">← All dives</button><button class="sh" onclick="shareItem('dive','${esc(d.id||"")}',this)" title="Save a self-contained HTML + Markdown file to share this dive">⤴ Share</button>
    <h2>${esc(d.concept||"(untitled dive)")}</h2></div>
    <div class="dmeta">${when} · filed into <b style="cursor:pointer;color:var(--accent)" onclick="diveToCategory('${esc(d.category||"")}')">${esc(d.category||"—")}</b>${d.category_created?" (new category)":""}</div>`;
  if(d.task)h+=`<div class="task">Task: ${esc(d.task)}</div>`;
  h+=`<div class="dsec">Papers found &amp; why they help</div>`;
  (d.papers||[]).forEach(p=>{
    const u=esc(p.url||""), meta=[p.year,p.source].filter(Boolean).join(" · ");
    h+=`<div class="dpaper">
      <div class="pt" ${u?`onclick="openPaper('${u}')"`:""}>${esc(p.title||"")}${u?" ↗":""}</div>
      ${meta?`<div class="pmeta">${esc(meta)}</div>`:""}
      ${p.why?`<div class="pw">${esc(p.why)}</div>`:""}</div>`;
  });
  if(d.plan&&d.plan.length)
    h+=`<div class="dsec">Plan — next steps from these papers</div><ol class="dplan">`+
       d.plan.map(s=>`<li>${esc(s)}</li>`).join("")+`</ol>`;
  return h+`</div>`;
}
function render(){
  CARD_REG={};CARD_SEQ=0;                       // fresh card registry for this render
  syncTabBar();
  if(TAB==="dives"){renderDives();return;}
  if(TAB==="playlists"){renderPlaylists();return;}
  const d=DATA; const m=document.getElementById("main"); let h="";
  // chips
  const subs=d.subjects.map(s=>s.name);
  let flaggedN=0;
  d.subjects.forEach(s=>s.papers.forEach(p=>{const pp=p.pubpeer;if(pp&&pp.tier&&pp.tier!=="clean")flaggedN++;}));
  let chips=`<span class="chip ${!FILTER.cls&&!FILTER.status&&!FILTER.subject&&!FILTER.flagged?'on':''}" onclick="clearF()">All</span>`;
  chips+=["method","bio"].map(c=>`<span class="chip ${FILTER.cls===c?'on':''}" onclick="setF('cls','${c}')">${c}</span>`).join("");
  chips+=["unread","reviewed","loved"].map(c=>`<span class="chip ${FILTER.status===c?'on':''}" onclick="setF('status','${c}')">${c}</span>`).join("");
  if(flaggedN)chips+=`<span class="chip flag ${FILTER.flagged?'on':''}" onclick="setF('flagged',true)" title="Papers PubPeer has comments, a concern, or a retraction on">⚠️ Flagged · ${flaggedN}</span>`;
  chips+=subs.map(s=>`<span class="chip ${FILTER.subject===s?'on':''}" onclick="setF('subject','${s}')">${esc(s)}</span>`).join("");
  chips+=`<span class="chip add" onclick="addCategory()">＋ New category</span>`;
  document.getElementById("chips").innerHTML=chips;

  if(window.__search){h+=shelf(window.__search.label||("Search: "+(window.__search.query||"")),window.__search.results,{keep:true,empty:"No new papers found."});}
  if(!FILTER.q && !FILTER.cls && !FILTER.status && !FILTER.subject && !FILTER.flagged){
    h+=heroHTML(d.hero);
    h+=shelf("Picked for you",d.picked);
    h+=shelf("On your reading list",d.reading_list,{empty:"You're all caught up."});
    h+=shelf("Reviewed",d.reviewed,{empty:"No reviews yet — write one from any paper's popup."});
    h+=`<section class="shelf"><h2>Fresh from frontier journals <span class="n" id="frn">loading…</span></h2>
        <div class="row" id="frontier"><div class="loading">fetching Cell / Nature / Science…</div></div></section>`;
  }
  if(FILTER.subject){
    h+=`<div class="catbar">Category <b>${esc(FILTER.subject)}</b> — <button class="sh" onclick="shareCategory(this)" title="Save a shareable HTML + Markdown file of this whole category">⤴ Share category</button></div>`;
  }
  if(FILTER.flagged && !FILTER.subject){
    h+=`<div class="catbar">⚠️ <b>Flagged papers</b> — PubPeer has comments, a concern, or a retraction on these. Open one and click “View PubPeer thread” to judge for yourself; the agent never removes a paper.</div>`;
  }
  // subject shelves (filtered)
  for(const s of d.subjects){
    if(FILTER.subject && s.name!==FILTER.subject)continue;
    const items=s.papers.filter(p=>matches(p,s.name,s.class));
    h+=shelf(s.name,items,{subject:s.name,cls:s.class,corpus:true});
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
function clearF(){FILTER={q:"",subject:null,cls:null,status:null,flagged:null};document.getElementById("q").value="";render();}
function doSearch(e){e.preventDefault();const q=document.getElementById("q").value.trim();if(!q)return false;
  doSearchQ(q);return false;}
// Fetch any results-shelf endpoint and show it at the top (shared by search / random / title / topic).
function showResults(url,loading){
  const el=document.getElementById("main");
  window.__search={label:"…",results:[]};
  el.insertAdjacentHTML("afterbegin",`<div class="loading">${loading}</div>`);
  fetch(url).then(r=>r.json()).then(d=>{
    window.__search={label:d.label,query:d.query,results:d.results||[]};
    FILTER={q:"",subject:null,cls:null,status:null,flagged:null};render();window.scrollTo(0,0);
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
  PAPER_BROWSER=(d.settings&&Object.prototype.hasOwnProperty.call(d.settings,"paper_browser"))
    ? d.settings.paper_browser : null;   // which browser opens paper links (null = app default)
  render();
  runMode();   // honor a ?mode=… deep link from the menu-bar app
  // Jump straight to a dive /phone-a-paper just finished, then forget it so a later
  // relaunch opens normally.
  if(d.focus_dive){openDive(d.focus_dive);fetch("/api/clear_focus",{method:"POST"}).catch(()=>{});}
}).catch(e=>{document.getElementById("main").innerHTML=`<div class="empty">Failed to load: ${e}</div>`;});

// Pick up outside changes when you come back to the window (no polling, no relaunch).
window.addEventListener("focus", quietRefresh);
document.addEventListener("visibilitychange", ()=>{ if(!document.hidden) quietRefresh(); });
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
