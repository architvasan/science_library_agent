#!/usr/bin/env python3
"""Shared library for the science_library_agent.

Pure Python standard library only -- no third-party deps, so the unattended
scheduled job has nothing to break. Sources:
  * arXiv Atom API            (method subjects; keyword + category)
  * Europe PMC REST API       (bio subjects; PubMed + bioRxiv/medRxiv preprints)

Record schema (one JSON object per line in <LibraryDir>/<Subject>/metadata.jsonl):
  id, title, summary(=abstract), abstract, authors, year, source, url, doi,
  categories, subject, class, reason, scores{}, important, added_at,
  full_text_path(null)

All paths are resolved from a config file (config.json at the repo root, or the
path in the SLA_CONFIG env var). See config.example.json.
"""
import json, os, re, sys, time, html, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

# ---------------------------------------------------------------------------- config
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo/
CONFIG_PATH = os.environ.get("SLA_CONFIG") or os.path.join(REPO_ROOT, "config.json")


def _config():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH) as f:
                return json.load(f)
        except Exception:  # noqa
            return {}
    return {}


_CFG = _config()


def _expand(p):
    return os.path.abspath(os.path.expanduser(os.path.expandvars(p))) if p else p


# LIBRARY_DIR holds the corpus (one folder per subject), the state index, and logs.
LIBRARY_DIR = _expand(_CFG.get("library_dir") or os.path.join(REPO_ROOT, "library"))
ROOT = LIBRARY_DIR  # back-compat name used throughout this module
SUBJECTS_PATH = _expand(_CFG.get("subjects_path") or os.path.join(REPO_ROOT, "subjects.json"))
STATE_DIR = os.path.join(LIBRARY_DIR, ".state")
STATE_PATH = os.path.join(STATE_DIR, "state.json")
FRONTIER_CACHE = os.path.join(STATE_DIR, "latest_frontier.json")
DAILY_DIR = os.path.join(LIBRARY_DIR, "_daily")
PYTHON_BIN = _CFG.get("python_bin") or sys.executable or "python3"

# --- Review/recommendation surface ----------------------------------------------
# If "vault_agent_dir" is set (Obsidian users), reviews + recs live there so you
# can write notes in Obsidian; otherwise they live under the library's _daily/.
_vault = _CFG.get("vault_agent_dir")
if _vault:
    VAULT_AGENT_DIR = _expand(_vault)
    VAULT_REVIEWS_RELPATH = _CFG.get("vault_reviews_relpath") or "Reviews"
else:
    VAULT_AGENT_DIR = DAILY_DIR
    VAULT_REVIEWS_RELPATH = "Reviews"
VAULT_REVIEWS_DIR = os.path.join(VAULT_AGENT_DIR, "Reviews")          # watched note folder
VAULT_REVIEWS_FILE = os.path.join(VAULT_AGENT_DIR, "Reviews.md")       # single-file quick jots
VAULT_REC_FILE = os.path.join(VAULT_AGENT_DIR, "Recommendations.md")   # running rec log
# Name of the Obsidian vault as Obsidian knows it, for obsidian:// deep links from the
# dashboard ("Open note in Obsidian"). Unset => no deep link (the note file still opens
# via the OS default .md handler). Only meaningful for Obsidian users.
OBSIDIAN_VAULT_NAME = _CFG.get("obsidian_vault_name") if _vault else None

UA = {"User-Agent": "science-library-agent/1.0 (+https://github.com/architvasan/science_library_agent)"}


# ----------------------------------------------------------------------------- http
def _get(url, timeout=40, retries=3):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa
            last = e
            time.sleep(2 * (i + 1))
    raise last


def _clean(txt):
    if not txt:
        return ""
    txt = re.sub(r"<[^>]+>", "", txt)          # strip html tags (europepmc sup/italic)
    txt = html.unescape(txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


# ----------------------------------------------------------------------------- config / state
def load_subjects():
    with open(SUBJECTS_PATH) as f:
        return json.load(f)["subjects"]


def load_state():
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH) as f:
            return json.load(f)
    return {"seen": {}, "last_corpus_build": None, "last_daily_run": None,
            "last_rec_class": "bio", "rec_history": [], "daily_runs": 0}


def save_state(state):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE_PATH)


def norm_key(rec):
    """Stable dedup key: prefer DOI, else normalized id, else normalized title."""
    if rec.get("doi"):
        return "doi:" + rec["doi"].lower().strip()
    if rec.get("id"):
        return rec["id"].lower().strip()
    return "title:" + re.sub(r"[^a-z0-9]", "", (rec.get("title") or "").lower())[:80]


# ----------------------------------------------------------------------------- frontier journal RSS
# Public, auth-free RSS/Atom feeds (verified reachable). Cross-field by design:
# these feed the daily RECOMMENDATION (frontier/novel/controversial mix), not the
# per-subject keyword corpus. Override via config.json "frontier_feeds".
_DEFAULT_FRONTIER_FEEDS = [
    {"name": "Nature", "url": "https://www.nature.com/nature.rss"},
    {"name": "Science", "url": "https://www.science.org/action/showFeed?type=etoc&feed=rss&jc=science"},
    {"name": "Cell", "url": "https://www.cell.com/action/showFeed?type=etoc&feed=rss&jc=cell"},
    {"name": "Nature Methods", "url": "https://www.nature.com/nmeth.rss"},
    {"name": "Nature Biotechnology", "url": "https://www.nature.com/nbt.rss"},
    {"name": "Nature Structural & Molecular Biology", "url": "https://www.nature.com/nsmb.rss"},
    {"name": "Cell Systems", "url": "https://www.cell.com/action/showFeed?type=etoc&feed=rss&jc=cell-systems"},
    {"name": "Science News", "url": "https://www.science.org/rss/news_current.xml"},
    {"name": "bioRxiv", "url": "https://connect.biorxiv.org/biorxiv_xml.php?subject=all"},
]


def frontier_feeds():
    return _config().get("frontier_feeds", _DEFAULT_FRONTIER_FEEDS)


_ITEM_RE = re.compile(r"<item\b.*?</item>", re.S)


def _rss_tag(block, tag):
    m = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", block, re.S)
    if not m:
        return ""
    v = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", m.group(1), flags=re.S)
    return _clean(v)


def _rss_tags(block, tag):
    out = []
    for m in re.finditer(rf"<{tag}\b[^>]*>(.*?)</{tag}>", block, re.S):
        v = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", m.group(1), flags=re.S)
        v = _clean(v)
        if v:
            out.append(v)
    return out


def fetch_rss(url, name="", max_items=12):
    """Parse an RSS 1.0/2.0 feed into paper records. Returns [] on any failure."""
    try:
        raw = _get(url, timeout=30).decode("utf-8", "replace")
    except Exception:  # noqa
        return []
    recs = []
    for block in _ITEM_RE.findall(raw)[:max_items]:
        title = _rss_tag(block, "title")
        if not title:
            continue
        link = _rss_tag(block, "link")
        if not link:
            m = re.search(r'rdf:about="([^"]+)"', block)
            link = m.group(1) if m else ""
        doi = _rss_tag(block, "prism:doi")
        if not doi:
            md = re.search(r"10\.\d{4,9}/\S+", _rss_tag(block, "dc:identifier"))
            doi = md.group(0) if md else ""
        authors = _rss_tags(block, "dc:creator")
        if len(authors) == 1 and "," in authors[0]:   # Cell: one comma-joined field
            authors = [a.strip() for a in authors[0].split(",") if a.strip()]
        abstract = _rss_tag(block, "description") or _rss_tag(block, "content:encoded")
        if abstract.lower().startswith(("nature, published", "science, published")):
            abstract = ""     # Nature/Science boilerplate, not a real abstract
        date = _rss_tag(block, "dc:date") or _rss_tag(block, "prism:publicationDate")
        pub = _rss_tag(block, "prism:publicationName") or name
        recs.append({
            "id": ("doi:" + doi) if doi else link,
            "title": title, "abstract": abstract, "authors": authors,
            "year": int(date[:4]) if date[:4].isdigit() else None,
            "date": date, "source": pub or name, "feed": name,
            "url": link or (("https://doi.org/" + doi) if doi else ""),
            "doi": doi or None, "categories": [],
        })
    return recs


def fetch_frontier(feeds=None, per_feed=10):
    """Aggregate recent headlines across the frontier feeds, de-duplicated."""
    feeds = feeds or frontier_feeds()
    seen, out = set(), []
    for f in feeds:
        for r in fetch_rss(f["url"], name=f.get("name", ""), max_items=per_feed):
            k = norm_key(r)
            if k in seen:
                continue
            seen.add(k)
            out.append(r)
        time.sleep(1.0)
    return out


def frontier_cached(ttl_hours=6, per_feed=10, force=False):
    """Frontier headlines with an on-disk cache (latest_frontier.json under the
    library's .state/). Returns (items, fetched_iso). Re-pulls the live feeds only
    when the cache is missing, older than ttl_hours, or force=True -- so a dashboard
    page load is instant and we don't hammer the journal RSS endpoints. A failed
    live pull falls back to whatever is cached (even if stale)."""
    now = datetime.now(timezone.utc)
    cached = None
    if os.path.exists(FRONTIER_CACHE):
        try:
            with open(FRONTIER_CACHE) as f:
                cached = json.load(f)
        except Exception:  # noqa
            cached = None
    if cached and not force:
        try:
            if (now - datetime.fromisoformat(cached["fetched_at"])).total_seconds() < ttl_hours * 3600:
                return cached.get("items", []), cached.get("fetched_at")
        except Exception:  # noqa
            pass
    try:
        items = fetch_frontier(per_feed=per_feed)
    except Exception:  # noqa
        items = []
    if not items and cached:                       # live pull failed -> serve stale
        return cached.get("items", []), cached.get("fetched_at")
    payload = {"fetched_at": now.isoformat(), "items": items}
    try:
        os.makedirs(os.path.dirname(FRONTIER_CACHE), exist_ok=True)
        tmp = FRONTIER_CACHE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, FRONTIER_CACHE)
    except Exception:  # noqa
        pass
    return items, payload["fetched_at"]


# ----------------------------------------------------------------------------- arXiv
def fetch_arxiv(cats, terms, max_results=40, sleep=3.0, match="or"):
    # match="and" requires every term (precise, for keyword SEARCH); "or" is the
    # daily default (broad recall across a subject's many terms).
    joiner = " AND " if match == "and" else " OR "
    cat_q = " OR ".join(f"cat:{c}" for c in cats)
    term_q = joiner.join(f'abs:"{t}"' for t in terms)
    search = f"({cat_q}) AND ({term_q})" if cat_q else f"({term_q})"
    params = urllib.parse.urlencode({
        "search_query": search, "start": 0, "max_results": max_results,
        "sortBy": "submittedDate", "sortOrder": "descending"})
    data = _get("http://export.arxiv.org/api/query?" + params)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    root = ET.fromstring(data)
    out = []
    for e in root.findall("a:entry", ns):
        raw_id = (e.find("a:id", ns).text or "").strip()
        arxiv_id = raw_id.rsplit("/", 1)[-1]
        pub = (e.find("a:published", ns).text or "")[:10]
        year = int(pub[:4]) if pub[:4].isdigit() else None
        authors = [ _clean(a.find("a:name", ns).text) for a in e.findall("a:author", ns) ]
        doi_el = e.find("{http://arxiv.org/schemas/atom}doi")
        cats_el = [c.get("term") for c in e.findall("a:category", ns)]
        out.append({
            "id": "arxiv:" + arxiv_id,
            "title": _clean(e.find("a:title", ns).text),
            "abstract": _clean(e.find("a:summary", ns).text),
            "authors": authors[:12],
            "year": year, "date": pub,
            "source": "arxiv",
            "url": f"https://arxiv.org/abs/{arxiv_id}",
            "doi": _clean(doi_el.text) if doi_el is not None else None,
            "categories": cats_el,
        })
    time.sleep(sleep)  # arXiv politeness
    return out


# ----------------------------------------------------------------------------- Europe PMC
def fetch_europepmc(terms, max_results=40, year_floor=None, sleep=1.0, match="or"):
    joiner = " AND " if match == "and" else " OR "
    term_q = joiner.join(f'"{t}"' for t in terms)
    query = f"({term_q})"
    if year_floor:
        yrs = " OR ".join(f"PUB_YEAR:{y}" for y in range(year_floor, datetime.now().year + 2))
        query += f" AND ({yrs})"
    params = urllib.parse.urlencode({
        "query": query, "format": "json", "pageSize": max_results,
        "resultType": "core", "sort": "P_PDATE_D desc"})
    data = _get("https://www.ebi.ac.uk/europepmc/webservices/rest/search?" + params)
    j = json.loads(data)
    out = []
    for r in j.get("resultList", {}).get("result", []):
        src = r.get("source")
        pmid = r.get("pmid")
        doi = r.get("doi")
        ext = r.get("fullTextIdList", {})
        if r.get("pmcid"):
            url = f"https://europepmc.org/article/PMC/{r['pmcid']}"
        elif doi:
            url = f"https://doi.org/{doi}"
        elif pmid:
            url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
        else:
            url = f"https://europepmc.org/article/{src}/{r.get('id')}"
        yr = r.get("pubYear")
        out.append({
            "id": f"{src}:{r.get('id')}",
            "title": _clean(r.get("title")),
            "abstract": _clean(r.get("abstractText")),
            "authors": [a.strip() for a in (r.get("authorString") or "").split(",") if a.strip()][:12],
            "year": int(yr) if str(yr).isdigit() else None,
            "date": r.get("firstPublicationDate") or "",
            "source": "preprint" if src in ("PPR",) else "pubmed" if src == "MED" else (src or "europepmc"),
            "url": url,
            "doi": doi,
            "categories": [r.get("pubType")] if r.get("pubType") else [],
            "is_preprint": src == "PPR",
        })
    time.sleep(sleep)
    return out


# ----------------------------------------------------------------------------- relevance heuristic
def relevance_score(rec, terms):
    """Cheap 0-1 keyword-overlap score to pre-rank candidates before (optional)
    qualitative LLM scoring. Not the final judgement -- just ordering."""
    text = ((rec.get("title") or "") + " " + (rec.get("abstract") or "")).lower()
    if not text.strip():
        return 0.0
    hits = 0
    for t in terms:
        toks = [w for w in re.split(r"\W+", t.lower()) if len(w) > 2]
        if toks and all(w in text for w in toks):
            hits += 1
        elif any(w in text for w in toks):
            hits += 0.3
    base = min(1.0, hits / max(1, len(terms) * 0.6))
    title_hit = any(all(w in (rec.get("title") or "").lower() for w in re.split(r"\W+", t.lower()) if len(w) > 2) for t in terms)
    return min(1.0, base + (0.15 if title_hit else 0.0))


# ----------------------------------------------------------------------------- fetch per subject
def fetch_subject(name, cfg, per_source=40):
    recs = []
    srcs = cfg.get("sources", {})
    all_terms = []
    for sname, scfg in srcs.items():
        all_terms += scfg.get("terms", [])
        try:
            if sname == "arxiv":
                recs += fetch_arxiv(scfg.get("cats", []), scfg.get("terms", []), per_source)
            elif sname == "europepmc":
                recs += fetch_europepmc(scfg.get("terms", []), per_source, year_floor=2024)
        except Exception as e:  # noqa
            print(f"  [warn] {name}/{sname} fetch failed: {e!r}")
    # dedup within subject
    seen, uniq = set(), []
    for r in recs:
        k = norm_key(r)
        if k in seen:
            continue
        seen.add(k)
        if not r.get("abstract"):
            continue  # need an abstract to judge/store
        r["subject"] = name
        r["class"] = cfg.get("class", "method")
        r["_relevance"] = round(relevance_score(r, all_terms), 3)
        uniq.append(r)
    uniq.sort(key=lambda r: (r["_relevance"], r.get("date") or ""), reverse=True)
    return uniq


# ----------------------------------------------------------------------------- write records
def metadata_path(subject):
    return os.path.join(ROOT, subject, "metadata.jsonl")


def existing_keys(subject):
    keys = set()
    p = metadata_path(subject)
    if os.path.exists(p):
        with open(p) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    keys.add(norm_key(json.loads(line)))
                except Exception:  # noqa
                    pass
    return keys


_STOP_NAME_TOKENS = {"the", "and", "for", "lab", "group", "jr", "sr", "van", "von",
                     "der", "den", "del", "dos", "de", "la", "le"}


def author_signature(name):
    """A surname + first-initial identity key for an author, robust to source format.

    Handles both "James KN" (PubMed: surname first + glued initials) and
    "Kristen N. James" (arXiv: given names first), and keeps common surnames from
    colliding: "Zhang Y" and "Zhang Q" get different keys, while "Zhang Y" (PubMed)
    and "Yong Zhang" (arXiv) collapse to the same key. Returns "surname:initial"
    (lowercase), or "" if no usable name word is present.
    """
    raw = re.findall(r"[A-Za-z]+", name or "")
    words = [w for w in raw if len(w) >= 3 and w.lower() not in _STOP_NAME_TOKENS]
    initials = [w for w in raw if len(w) <= 2 and w.lower() not in _STOP_NAME_TOKENS]
    if not words:
        return ""
    if len(words) == 1:
        surname = words[0].lower()
        initial = initials[0][0].lower() if initials else ""
    else:
        surname = words[-1].lower()  # given names first, surname last (arXiv style)
        initial = words[0][0].lower()
    return f"{surname}:{initial}"


def author_signatures(authors):
    """Set of identity keys for a list of author strings (empty keys dropped)."""
    return {s for s in (author_signature(a) for a in (authors or [])) if s}


def corpus_author_counts():
    """Map every author identity key in the whole corpus -> how many papers it's in.

    Lets the daily agent see which authors/groups already dominate the library so
    it can keep recommendations from collapsing onto the same people early on.
    """
    counts = {}
    for subject in load_subjects().keys():
        p = metadata_path(subject)
        if not os.path.exists(p):
            continue
        with open(p) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:  # noqa
                    continue
                for s in author_signatures(rec.get("authors", [])):
                    counts[s] = counts.get(s, 0) + 1
    return counts


def author_overlap(authors, corpus_counts):
    """How much a candidate's author list is already represented in the corpus.

    Returns (n_authors_in_corpus, n_authors_total, max_paper_count) where
    max_paper_count is the highest corpus frequency among this paper's authors.
    """
    sigs = [s for s in (author_signature(a) for a in (authors or [])) if s]
    total = len(sigs)
    in_corpus = sum(1 for s in sigs if corpus_counts.get(s, 0) > 0)
    max_count = max((corpus_counts.get(s, 0) for s in sigs), default=0)
    return in_corpus, total, max_count


def to_record(rec, reason="", scores=None, important=False):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    return {
        "id": rec["id"],
        "title": rec["title"],
        "summary": rec.get("abstract", ""),
        "abstract": rec.get("abstract", ""),
        "authors": rec.get("authors", []),
        "year": rec.get("year"),
        "source": rec.get("source"),
        "url": rec.get("url"),
        "doi": rec.get("doi"),
        "categories": rec.get("categories", []),
        "subject": rec.get("subject"),
        "class": rec.get("class"),
        "reason": reason or "corpus fetch",
        "hook": (rec.get("hook") or "").strip(),   # one-line "why interesting" tagline
        "scores": scores or {},
        "relevance_pre": rec.get("_relevance"),
        "important": important,
        "full_text_path": None,
        "added_at": now,
    }


def hook_for(rec):
    """The one-line 'why interesting' tagline for a dashboard card. Prefers the
    agent-written `hook`; falls back to the first sentence of the abstract so every
    card still says something even before the hooks are backfilled."""
    h = (rec.get("hook") or "").strip()
    if h:
        return h
    abs = (rec.get("abstract") or rec.get("summary") or "").strip()
    if not abs:
        return ""
    m = re.match(r"(.+?[.!?])(\s|$)", abs)
    s = (m.group(1) if m else abs).strip()
    return (s[:197] + "…") if len(s) > 200 else s


# ----------------------------------------------------------------------------- subject guessing
def guess_subject(text):
    """Best-match subject for a free-form note, by keyword overlap against each
    subject's search terms. Returns (subject_name, class, score 0-1)."""
    subjects = load_subjects()
    best, best_score = None, 0.0
    for name, cfg in subjects.items():
        terms = []
        for scfg in cfg.get("sources", {}).values():
            terms += scfg.get("terms", [])
        s = relevance_score({"title": "", "abstract": text}, terms)
        if s > best_score:
            best, best_score = name, s
    if not best:
        return None, None, 0.0
    return best, subjects[best].get("class", "method"), round(best_score, 3)


# ----------------------------------------------------------------------------- Obsidian notes
_FM_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)


def parse_note(text):
    """Tolerant parser for an Obsidian markdown note. Returns (frontmatter dict, body).
    Handles simple `key: value`, `tags: [a, b]`, and inline/`- ` lists. Notes with
    no frontmatter (free-form user notes) return ({}, whole text)."""
    m = _FM_RE.match(text)
    if not m:
        return {}, text.strip()
    fm_raw, body = m.group(1), m.group(2)
    fm, key = {}, None
    for line in fm_raw.splitlines():
        if not line.strip():
            continue
        if re.match(r"^\s*-\s+", line) and key:  # list item continuation
            fm.setdefault(key, [])
            if isinstance(fm[key], list):
                fm[key].append(line.strip()[1:].strip().strip('"\''))
            continue
        mm = re.match(r"^([A-Za-z0-9_\-]+)\s*:\s*(.*)$", line)
        if not mm:
            continue
        key, val = mm.group(1).strip(), mm.group(2).strip()
        if val == "":
            fm[key] = ""  # may become a list via following "- " items
        elif val.startswith("[") and val.endswith("]"):
            fm[key] = [x.strip().strip('"\'') for x in val[1:-1].split(",") if x.strip()]
        else:
            fm[key] = val.strip('"\'')
    return fm, body.strip()


_SECTION_PATTERNS = {
    "Review": r"(?:my\s+)?review",
    "More like this": r"more\s+like\s+this",
    "Less like this": r"less\s+like\s+this",
}


def _clean_segment(seg):
    return "\n".join(l for l in seg.splitlines()
                     if not l.strip().startswith("<!--")).strip()


def extract_sections(body):
    """Find the user's 'Review'/'My Review', 'More like this', 'Less like this'
    sections at ANY heading level (## or ### both work). Returns {canon: text}."""
    out = {}
    for canon, pat in _SECTION_PATTERNS.items():
        m = re.search(rf"^#{{1,6}}\s+{pat}\s*$\n(.*?)(?=^#{{1,6}}\s|\Z)", body,
                      re.DOTALL | re.MULTILINE | re.IGNORECASE)
        if m:
            seg = _clean_segment(m.group(1))
            if seg:
                out[canon] = seg
    return out


def strip_boilerplate(body):
    """Body minus agent-generated callouts (> [!tip]/[!abstract] ...), html
    comments, and markdown heading lines — leaving the human's prose."""
    keep = []
    for l in body.splitlines():
        s = l.strip()
        if s.startswith(">") or s.startswith("<!--") or re.match(r"^#{1,6}\s", s):
            continue
        keep.append(l)
    return "\n".join(keep).strip()


def review_text(fm, body):
    """The human's opinion text for a note: the explicit Review section if there
    is one, else the whole body with agent boilerplate stripped."""
    sec = extract_sections(body)
    if sec.get("Review"):
        return sec["Review"]
    return strip_boilerplate(body)


def note_is_reviewed(fm, body):
    """A note counts as feedback if the human engaged with it."""
    if (fm.get("status") or "").lower() in ("read", "couldnt-obtain", "couldn't-obtain"):
        return True
    if (fm.get("verdict") or "").strip():
        return True
    if extract_sections(body):
        return True
    if strip_boilerplate(body).strip():   # any real prose = a note the user wrote
        return True
    return False


def iter_review_notes():
    """Yield (path, frontmatter, body) for every .md in the watched Reviews folder."""
    if not os.path.isdir(VAULT_REVIEWS_DIR):
        return
    for fn in sorted(os.listdir(VAULT_REVIEWS_DIR)):
        if not fn.endswith(".md"):
            continue
        p = os.path.join(VAULT_REVIEWS_DIR, fn)
        try:
            with open(p) as f:
                fm, body = parse_note(f.read())
            yield p, fm, body
        except Exception:  # noqa
            continue


def build_review_digest(limit=25):
    """Collect human feedback from (a) the Reviews/ note folder and (b) the
    single Reviews.md file, newest first, as a compact markdown digest the daily
    agent reads. Also surfaces any 'couldn't obtain' requests explicitly."""
    items, couldnt = [], []
    for path, fm, body in iter_review_notes():
        if not note_is_reviewed(fm, body):
            continue
        title = fm.get("title") or os.path.splitext(os.path.basename(path))[0]
        mtime = os.path.getmtime(path)
        sections = extract_sections(body)
        review_txt = review_text(fm, body)
        status = (fm.get("status") or "").lower()
        entry = {
            "title": title, "verdict": fm.get("verdict", ""), "status": status,
            "subject": fm.get("subject", ""), "url": fm.get("url", ""),
            "review": review_txt.strip()[:2500],
            "more": sections.get("More like this", ""),
            "less": sections.get("Less like this", ""),
            "mtime": mtime, "source_note": os.path.basename(path),
        }
        items.append(entry)
        if status in ("couldnt-obtain", "couldn't-obtain"):
            couldnt.append(title)
    items.sort(key=lambda e: e["mtime"], reverse=True)
    items = items[:limit]

    # single-file quick jots
    quick = ""
    if os.path.exists(VAULT_REVIEWS_FILE):
        with open(VAULT_REVIEWS_FILE) as f:
            raw = f.read()
        after = raw.split("newest first. -->", 1)
        quick = (after[1] if len(after) > 1 else raw).strip()
        if quick.startswith("<!--"):
            quick = ""

    lines = ["# Review digest (human feedback — the primary steering signal)\n"]
    if couldnt:
        lines.append("## ⚠ Could-not-obtain — make today's recommendation replace one of these:")
        for t in couldnt:
            lines.append(f"- {t}")
        lines.append("")
    if items:
        lines.append("## Recent paper notes (newest first)")
        for e in items:
            head = f"### {e['title']}"
            meta = " · ".join(x for x in [e['verdict'], e['status'], e['subject']] if x)
            if meta:
                head += f"  ({meta})"
            lines.append(head)
            if e["review"]:
                lines.append(e["review"])
            if e["more"]:
                lines.append(f"**More like this:** {e['more']}")
            if e["less"]:
                lines.append(f"**Less like this:** {e['less']}")
            lines.append("")
    if quick:
        lines.append("## Quick jots (Reviews.md)")
        lines.append(quick)
    if len(lines) == 1:
        lines.append("_No human feedback yet — select on relevance + known priorities._")
    return "\n".join(lines), {"n_notes": len(items), "couldnt_obtain": couldnt}


def write_recommendation_stub(rec):
    """Create a review stub note in the vault for today's recommendation so the
    user can just fill in '## My Review'. Returns the note path."""
    os.makedirs(VAULT_REVIEWS_DIR, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    safe = re.sub(r"[^\w\s\-]", "", rec.get("title", "untitled"))[:80].strip()
    path = os.path.join(VAULT_REVIEWS_DIR, f"{today} - {safe}.md")
    if os.path.exists(path):
        return path  # don't clobber a note already being edited
    authors = rec.get("authors", [])
    fm = [
        "---", "type: paper-review", "status: to-read", "verdict: ",
        f"date_recommended: {today}", f"class: {rec.get('class','')}",
        f"subject: {rec.get('subject','')}",
        f"title: \"{rec.get('title','').replace(chr(34), chr(39))}\"",
        f"authors: [{', '.join(a.replace(',', '') for a in authors[:10])}]",
        f"year: {rec.get('year','')}", f"source: {rec.get('source','')}",
        f"url: {rec.get('url','')}", f"doi: {rec.get('doi') or ''}",
        f"tags: [paper, paper-agent, {rec.get('class','')}]", "---", "",
    ]
    body = [
        f"# {rec.get('title','')}",
        "",
        f"> [!tip] Why recommended ({today}, {rec.get('class','')} day)",
        f"> {rec.get('pitch','').strip()}",
        "",
        "> [!abstract] Abstract",
        "> " + (rec.get("abstract", "") or "(not available)").replace("\n", " "),
        "",
        "## My Review",
        "<!-- Write your notes here. Set `status` (read / couldnt-obtain) and "
        "`verdict` (loved / liked / meh / disliked) in the properties panel above. -->",
        "",
        "## More like this",
        "",
        "## Less like this",
        "",
    ]
    with open(path, "w") as f:
        f.write("\n".join(fm) + "\n".join(body))
    return path


def append_records(subject, records, state):
    """Append a list of final records to the subject's metadata.jsonl and update
    the global seen index. Returns count actually written (after dedup)."""
    os.makedirs(os.path.join(ROOT, subject), exist_ok=True)
    # PubPeer integrity check — flag (never block) retractions / concerns / comments
    # before a paper lands in the corpus. Best-effort: any failure leaves records
    # un-annotated and the write proceeds. Toggle with settings.pubpeer_check.
    if records and state.get("settings", {}).get("pubpeer_check", True):
        try:
            import pubpeer as _pp
            _pp.annotate_safe(records)
        except Exception:  # noqa — integrity check must never block a corpus write
            pass
    seen_global = state.setdefault("seen", {})
    seen_subject = existing_keys(subject)
    written = 0
    with open(metadata_path(subject), "a") as f:
        for rec in records:
            k = norm_key(rec)
            if k in seen_global or k in seen_subject:
                continue
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            seen_global[k] = {"subject": subject, "added_at": rec.get("added_at")}
            seen_subject.add(k)
            written += 1
    return written


# ---------------------------------------------------------------- dashboard write-back
# Powers the read-WRITE dashboard features (review notes, lineage, reorganizing papers,
# new subjects). The unattended daily job does not use any of these. All are Obsidian-
# optional: with no vault configured, notes still live under the library's _daily/Reviews
# and open via the OS default .md handler (obsidian_uri just returns None).

def obsidian_uri(note_path):
    """obsidian://open URI for a note, or None if no obsidian_vault_name is configured."""
    if not OBSIDIAN_VAULT_NAME:
        return None
    base = os.path.splitext(os.path.basename(note_path))[0]
    rel = VAULT_REVIEWS_RELPATH.strip("/")
    return ("obsidian://open?vault=" + urllib.parse.quote(OBSIDIAN_VAULT_NAME)
            + "&file=" + urllib.parse.quote(f"{rel}/{base}"))


def _title_key(title):
    return re.sub(r"[^a-z0-9]", "", (title or "").lower())


def review_note_for(title):
    """Path of the existing review note whose frontmatter title matches, else None."""
    key = _title_key(title)
    if not key:
        return None
    for path, fm, _body in iter_review_notes():
        if _title_key(fm.get("title") or "") == key:
            return path
    return None


def ensure_review_note(paper):
    """Path of a review note for this paper, creating a stub if absent. Works for ANY
    paper, not just a daily recommendation (the hook becomes the 'why' line)."""
    existing = review_note_for(paper.get("title", ""))
    if existing:
        return existing
    p = dict(paper)
    if not p.get("pitch"):
        p["pitch"] = paper.get("hook", "") or "(added from the dashboard)"
    return write_recommendation_stub(p)


def read_review_note(title):
    """Structured review-note content for the detail panel (None-safe). file_url lets the
    UI open the note even when there is no Obsidian deep link."""
    path = review_note_for(title)
    if not path:
        return {"exists": False}
    try:
        with open(path) as f:
            fm, body = parse_note(f.read())
    except Exception:  # noqa
        return {"exists": False}
    secs = extract_sections(body)
    return {
        "exists": True,
        "status": (fm.get("status") or "").strip(),
        "verdict": (fm.get("verdict") or "").strip(),
        "reviewed": bool(note_is_reviewed(fm, body)),
        "review": review_text(fm, body).strip()[:4000],
        "more": (secs.get("More like this", "") or "").strip(),
        "less": (secs.get("Less like this", "") or "").strip(),
        "obsidian_url": obsidian_uri(path),
        "file_url": "file://" + urllib.parse.quote(path),
        "note_file": os.path.basename(path),
    }


def move_paper(from_subject, to_subject, key):
    """Move the record with norm_key==key between subjects' metadata.jsonl (feature 6).
    Returns the moved record, or None if not found. Never deletes."""
    src = metadata_path(from_subject)
    if not os.path.exists(src) or from_subject == to_subject:
        return None
    kept, moved = [], None
    with open(src) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:  # noqa
                continue
            if moved is None and norm_key(rec) == key:
                moved = rec
            else:
                kept.append(rec)
    if moved is None:
        return None
    os.makedirs(os.path.join(ROOT, to_subject), exist_ok=True)
    if key not in existing_keys(to_subject):
        with open(metadata_path(to_subject), "a") as f:
            f.write(json.dumps(moved, ensure_ascii=False) + "\n")
    tmp = src + ".tmp"                                  # rewrite source without the record
    with open(tmp, "w") as f:
        for rec in kept:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    os.replace(tmp, src)
    st = load_state()                                  # repoint the seen index
    seen = st.setdefault("seen", {})
    if key in seen and isinstance(seen[key], dict):
        seen[key]["subject"] = to_subject
    save_state(st)
    return moved


def _name_to_terms(name):
    """A search phrase from a CamelCase/alphanumeric subject name, e.g.
    'IntrinsicallyDisorderedProteins' -> ['intrinsically disordered proteins']."""
    words = re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+", name or "")
    phrase = " ".join(words).strip().lower()
    return [phrase] if phrase else ([name.lower()] if name else [])


def add_subject(name, cls="method", arxiv_cats=None, arxiv_terms=None, epmc_terms=None):
    """Create a new subject in subjects.json + its corpus dir (feature 5). New categories
    AUTO-GROW: if no search terms are given, a phrase is derived from the name and added to
    both sources so the daily job fetches for it too. Returns (ok, message)."""
    name = re.sub(r"[^A-Za-z0-9]", "", (name or "").strip())
    if not name:
        return False, "name must be alphanumeric"
    with open(SUBJECTS_PATH) as f:
        data = json.load(f)
    subs = data.setdefault("subjects", {})
    if any(name.lower() == k.lower() for k in subs):       # case-insensitive: no near-dupes
        return False, "a subject with that name already exists"
    arxiv_cats = list(arxiv_cats or [])
    arxiv_terms = list(arxiv_terms or [])
    epmc_terms = list(epmc_terms or [])
    if not (arxiv_terms or epmc_terms):                    # auto-grow: derive from the name
        derived = _name_to_terms(name)
        arxiv_terms, epmc_terms = list(derived), list(derived)
    sources = {}
    if arxiv_cats or arxiv_terms:
        sources["arxiv"] = {"cats": arxiv_cats, "terms": arxiv_terms}
    if epmc_terms:
        sources["europepmc"] = {"terms": epmc_terms}
    subs[name] = {"class": "bio" if cls == "bio" else "method", "sources": sources}
    tmp = SUBJECTS_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, SUBJECTS_PATH)
    os.makedirs(os.path.join(ROOT, name), exist_ok=True)
    return True, name


def record_lineage(parent_key, parent_title, child_key, child_title):
    """Note that child was recommended because of parent (feature 4 lineage)."""
    st = load_state()
    lin = st.setdefault("lineage", [])
    lin.append({"parent_key": parent_key, "parent_title": parent_title,
                "child_key": child_key, "child_title": child_title,
                "date": datetime.now().strftime("%Y-%m-%d")})
    save_state(st)


def lineage_for(key):
    """{'parents': [...], 'children': [...]} lineage entries touching this paper."""
    lin = load_state().get("lineage", [])
    return {"parents": [l for l in lin if l.get("child_key") == key],
            "children": [l for l in lin if l.get("parent_key") == key]}
