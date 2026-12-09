#!/usr/bin/env python3
"""Build portable, self-contained share files for a dive, a category, or a single paper.

Each export writes two files to <library>/shared/: a styled **.html** (inline CSS, no
JavaScript, no external assets — a colleague just double-clicks it in any browser, no app
and no Claude required) and a **.md** (to paste into Slack / email / Obsidian / GitHub).
The user's own review notes are included by default (toggle with include_notes=False).

A dive export leads with the agent's **plan** — the ideas it came up with — then the papers
with why each one helps. Shared as data via the dashboard's Share button; also runnable as a
CLI for testing:  python3 share_export.py dive <id> | category <Name> | paper "<title>"
"""
import html
import json
import os
import re
from datetime import datetime

import paperlib as P
import playlists as PL

SHARE_DIR = os.path.join(P.ROOT, "shared")


# --------------------------------------------------------------------------- helpers
def _slug(s, maxlen=60):
    s = re.sub(r"[^A-Za-z0-9]+", "-", (s or "").strip()).strip("-")
    return (s[:maxlen] or "export").rstrip("-")


def _esc(s):
    return html.escape(str(s or ""))


def _load_records(name):
    p = P.metadata_path(name)
    recs = []
    if os.path.exists(p):
        with open(p) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    recs.append(json.loads(line))
                except Exception:  # noqa
                    continue
    recs.sort(key=lambda r: (r.get("added_at") or "", r.get("year") or 0), reverse=True)
    return recs


def _norm(t):
    return re.sub(r"[^a-z0-9]+", "", (t or "").lower())


def _find_paper(title):
    want = _norm(title)
    for name in P.load_subjects():
        for r in _load_records(name):
            if _norm(r.get("title")) == want:
                return r, name
    return None, None


def _note(title):
    """Reviewed-note content for a paper title, or None if there's no real note."""
    n = P.read_review_note(title)
    if not n or not n.get("exists"):
        return None
    body = (n.get("review") or "").strip()
    if not body and not n.get("verdict") and not n.get("status"):
        return None
    return {"review": body, "verdict": (n.get("verdict") or "").strip(),
            "status": (n.get("status") or "").strip(),
            "more": (n.get("more") or "").strip(), "less": (n.get("less") or "").strip()}


def _authors(r, n=8):
    a = r.get("authors") or []
    if not a:
        return ""
    shown = ", ".join(a[:n])
    return shown + (" et al." if len(a) > n else "")


# --------------------------------------------------------------------------- HTML shell
_CSS = """
:root{--fg:#1a1d24;--mut:#5b6472;--line:#e3e7ee;--accent:#2f6df0;--card:#f7f9fc;--plan:#fff7e6;--planln:#f0d79a}
*{box-sizing:border-box}
body{margin:0;background:#fff;color:var(--fg);font:16px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased}
.wrap{max-width:820px;margin:0 auto;padding:44px 28px 80px}
.kicker{font-size:12px;font-weight:800;letter-spacing:.14em;text-transform:uppercase;color:var(--accent)}
h1{font-size:30px;line-height:1.2;margin:8px 0 6px}
h2{font-size:15px;font-weight:800;letter-spacing:.06em;text-transform:uppercase;color:var(--mut);margin:34px 0 12px}
.task{color:var(--mut);font-size:16px;margin:4px 0 2px}
.meta{color:var(--mut);font-size:13px;margin-top:10px}
.tag{display:inline-block;background:var(--card);border:1px solid var(--line);border-radius:999px;padding:2px 11px;font-size:12px;color:var(--mut);margin-right:6px}
.tag.new{color:var(--accent);border-color:var(--accent)}
.plan{background:var(--plan);border:1px solid var(--planln);border-radius:12px;padding:6px 22px 10px;margin:14px 0}
.plan ol{margin:10px 0;padding-left:22px}.plan li{margin:7px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin:12px 0}
.card .t{font-weight:700;font-size:17px;line-height:1.35}
.card a{color:var(--accent);text-decoration:none}.card a:hover{text-decoration:underline}
.card .sub{color:var(--mut);font-size:13px;margin:4px 0 0}
.why{margin:10px 0 2px}.why b{color:var(--accent)}
.abstract{color:#39414d;font-size:14.5px;margin-top:8px}
.note{border-left:3px solid var(--accent);background:#eef3fe;border-radius:0 8px 8px 0;padding:8px 14px;margin:10px 0 2px;font-size:14.5px}
.note .h{font-size:11px;font-weight:800;letter-spacing:.08em;text-transform:uppercase;color:var(--accent)}
.doi{font-size:12px;color:var(--mut)}
.foot{margin-top:50px;padding-top:16px;border-top:1px solid var(--line);color:var(--mut);font-size:12px}
@media print{body{font-size:12pt}.wrap{max-width:none}.card,.plan{break-inside:avoid}}
"""


def _html_doc(title, inner):
    return (f"<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{_esc(title)}</title><style>{_CSS}</style></head>"
            f"<body><div class=\"wrap\">{inner}"
            f"<div class=\"foot\">Shared from a personal science library · "
            f"generated {datetime.now().strftime('%Y-%m-%d %H:%M')} · "
            f"self-contained — no account or app needed to read it.</div>"
            f"</div></body></html>\n")


def _paper_card_html(r, note=None, why=None, abstract=True):
    url = r.get("url") or ""
    t = _esc(r.get("title") or "Untitled")
    title_html = f'<a href="{_esc(url)}" target="_blank" rel="noopener">{t}</a>' if url else t
    bits = []
    au = _authors(r)
    if au:
        bits.append(_esc(au))
    yr = r.get("year")
    src = r.get("source")
    tail = " · ".join(x for x in [str(yr) if yr else "", _esc(src) if src else ""] if x)
    sub = _esc(au)
    if tail:
        sub = (sub + " — " if sub else "") + tail
    h = [f'<div class="card"><div class="t">{title_html}</div>']
    if sub:
        h.append(f'<div class="sub">{sub}</div>')
    if why:
        h.append(f'<div class="why"><b>Why it helps:</b> {_esc(why)}</div>')
    if abstract:
        ab = (r.get("abstract") or r.get("hook") or "").strip()
        if ab:
            if len(ab) > 700:
                ab = ab[:700].rsplit(" ", 1)[0] + "…"
            h.append(f'<div class="abstract">{_esc(ab)}</div>')
    doi = r.get("doi")
    if doi:
        h.append(f'<div class="doi">doi:{_esc(doi)}</div>')
    if note:
        h.append('<div class="note"><div class="h">My note' +
                 (f" — {_esc(note['verdict'])}" if note.get("verdict") else "") +
                 '</div>')
        if note.get("review"):
            h.append(_esc(note["review"]).replace("\n", "<br>"))
        for k, lbl in (("more", "More like this"), ("less", "Less like this")):
            if note.get(k):
                h.append(f'<div style="margin-top:6px"><i>{lbl}:</i> {_esc(note[k])}</div>')
        h.append("</div>")
    h.append("</div>")
    return "".join(h)


# --------------------------------------------------------------------------- dive
def _get_dive(did):
    for d in P.load_state().get("dives", []):
        if d.get("id") == did:
            return d
    return None


def _dive_html(d, include_notes):
    cat = _esc(d.get("category") or "")
    newtag = ' <span class="tag new">new category</span>' if d.get("category_created") else ""
    inner = [f'<div class="kicker">\U0001F4DE Agent dive</div>',
             f'<h1>{_esc(d.get("concept") or "Literature dive")}</h1>']
    if d.get("task"):
        inner.append(f'<div class="task">{_esc(d["task"])}</div>')
    inner.append(f'<div class="meta"><span class="tag">{cat}{"" if not newtag else ""}</span>'
                 f'{newtag}<span class="tag">{len(d.get("papers", []))} papers</span>'
                 f'<span class="tag">{_esc(d.get("created_at", "")[:10])}</span></div>')
    plan = [s for s in (d.get("plan") or []) if s]
    if plan:
        inner.append('<h2>The plan — what the agent proposes</h2><div class="plan"><ol>')
        inner += [f"<li>{_esc(s)}</li>" for s in plan]
        inner.append("</ol></div>")
    inner.append("<h2>Papers</h2>")
    for p in d.get("papers", []):
        note = _note(p.get("title")) if include_notes else None
        inner.append(_paper_card_html(p, note=note, why=p.get("why"), abstract=False))
    return _html_doc(f"Dive: {d.get('concept') or 'literature'}", "".join(inner))


def _dive_md(d, include_notes):
    L = [f"# \U0001F4DE Agent dive: {d.get('concept') or 'literature dive'}", ""]
    if d.get("task"):
        L += [f"**Task:** {d['task']}", ""]
    cat = d.get("category") or ""
    L += [f"**Category:** {cat}" + (" _(new)_" if d.get("category_created") else "") +
          f"  ·  {len(d.get('papers', []))} papers  ·  {d.get('created_at','')[:10]}", ""]
    plan = [s for s in (d.get("plan") or []) if s]
    if plan:
        L += ["## The plan — what the agent proposes", ""]
        L += [f"{i}. {s}" for i, s in enumerate(plan, 1)]
        L += [""]
    L += ["## Papers", ""]
    for p in d.get("papers", []):
        url = p.get("url") or ""
        head = f"[{p.get('title','Untitled')}]({url})" if url else p.get("title", "Untitled")
        yr = f" ({p['year']})" if p.get("year") else ""
        L.append(f"- **{head}**{yr}")
        if p.get("why"):
            L.append(f"  - _Why it helps:_ {p['why']}")
        if p.get("doi"):
            L.append(f"  - doi:{p['doi']}")
        if include_notes:
            n = _note(p.get("title"))
            if n and n.get("review"):
                L.append(f"  - _My note{(' — ' + n['verdict']) if n.get('verdict') else ''}:_ "
                         + n["review"].replace("\n", " "))
    L += ["", "---", "_Shared from a personal science library._"]
    return "\n".join(L)


# --------------------------------------------------------------------------- category
def _cat_html(name, cls, recs, include_notes):
    inner = [f'<div class="kicker">Category</div><h1>{_esc(name)}</h1>',
             f'<div class="meta"><span class="tag">{_esc(cls)}</span>'
             f'<span class="tag">{len(recs)} papers</span></div>', "<h2>Papers</h2>"]
    for r in recs:
        note = _note(r.get("title")) if include_notes else None
        inner.append(_paper_card_html(r, note=note, abstract=True))
    return _html_doc(f"Category: {name}", "".join(inner))


def _cat_md(name, cls, recs, include_notes):
    L = [f"# {name}", "", f"_{cls} · {len(recs)} papers_", "", "## Papers", ""]
    for r in recs:
        url = r.get("url") or ""
        head = f"[{r.get('title','Untitled')}]({url})" if url else r.get("title", "Untitled")
        yr = f" ({r['year']})" if r.get("year") else ""
        L.append(f"- **{head}**{yr}" + (f" — {_authors(r)}" if _authors(r) else ""))
        if r.get("doi"):
            L.append(f"  - doi:{r['doi']}")
        if include_notes:
            n = _note(r.get("title"))
            if n and n.get("review"):
                L.append(f"  - _My note:_ {n['review'].replace(chr(10), ' ')}")
    L += ["", "---", "_Shared from a personal science library._"]
    return "\n".join(L)


# --------------------------------------------------------------------------- paper
def _paper_html(r, subject, include_notes):
    note = _note(r.get("title")) if include_notes else None
    inner = [f'<div class="kicker">Paper · {_esc(subject or "")}</div>',
             _paper_card_html(r, note=note, abstract=True)]
    return _html_doc(r.get("title") or "Paper", "".join(inner))


def _paper_md(r, subject, include_notes):
    url = r.get("url") or ""
    L = [f"# {r.get('title','Untitled')}", ""]
    meta = " · ".join(x for x in [_authors(r), str(r.get("year") or ""),
                                       r.get("source") or "", subject or ""] if x)
    if meta:
        L += [f"_{meta}_", ""]
    if url:
        L += [f"<{url}>", ""]
    if r.get("doi"):
        L += [f"doi:{r['doi']}", ""]
    ab = (r.get("abstract") or r.get("hook") or "").strip()
    if ab:
        L += [ab, ""]
    if include_notes:
        n = _note(r.get("title"))
        if n and n.get("review"):
            L += [f"## My note{(' — ' + n['verdict']) if n.get('verdict') else ''}", "", n["review"], ""]
    L += ["---", "_Shared from a personal science library._"]
    return "\n".join(L)


# --------------------------------------------------------------------------- public API
def _write(stem, html_text, md_text):
    os.makedirs(SHARE_DIR, exist_ok=True)
    hp = os.path.join(SHARE_DIR, stem + ".html")
    mp = os.path.join(SHARE_DIR, stem + ".md")
    with open(hp, "w", encoding="utf-8") as f:
        f.write(html_text)
    with open(mp, "w", encoding="utf-8") as f:
        f.write(md_text)
    return {"ok": True, "dir": SHARE_DIR,
            "files": [{"fmt": "html", "name": os.path.basename(hp), "path": hp},
                      {"fmt": "md", "name": os.path.basename(mp), "path": mp}]}


def export_dive(did, include_notes=True):
    d = _get_dive(did)
    if not d:
        return {"ok": False, "error": "dive not found: " + str(did)}
    res = _write("dive_" + _slug(d.get("concept") or did),
                 _dive_html(d, include_notes), _dive_md(d, include_notes))
    res["title"] = "Dive: " + (d.get("concept") or did)
    return res


def export_category(name, include_notes=True):
    subs = P.load_subjects()
    if name not in subs:
        return {"ok": False, "error": "category not found: " + str(name)}
    cls = subs[name].get("class", "method")
    recs = _load_records(name)
    res = _write("category_" + _slug(name), _cat_html(name, cls, recs, include_notes),
                 _cat_md(name, cls, recs, include_notes))
    res["title"] = "Category: " + name
    return res


def _corpus_by_key():
    idx = {}
    for name in P.load_subjects():
        for r in _load_records(name):
            r["_subj"] = name
            idx[P.norm_key(r)] = r
    return idx


def _playlist_rows(p):
    """Resolve a playlist's items to corpus records, in the playlist's sort order."""
    idx = _corpus_by_key()
    rows = [{"it": it, "r": idx.get(it.get("key"))} for it in p.get("items", [])]
    sort = p.get("sort", "added")
    if sort == "title":
        rows.sort(key=lambda x: ((x["r"] or {}).get("title") or x["it"].get("title") or "").lower())
    elif sort == "year":
        rows.sort(key=lambda x: (x["r"] or {}).get("year") or 0, reverse=True)
    elif sort == "added":
        rows.sort(key=lambda x: x["it"].get("added_at") or "")
    # custom = items order (already)
    return rows


def _pl_html(p, rows, include_notes):
    emoji = _esc(p.get("emoji") or "\U0001F3B5")
    inner = [f'<div class="kicker">\U0001F3B5 Playlist</div><h1>{emoji} {_esc(p.get("name") or "")}</h1>',
             f'<div class="meta"><span class="tag">{len(rows)} papers</span></div>', "<h2>Papers</h2>"]
    for x in rows:
        r = x["r"] or {"title": x["it"].get("title", "(removed paper)")}
        note = _note(r.get("title")) if (include_notes and x["r"]) else None
        inner.append(_paper_card_html(r, note=note, abstract=bool(x["r"])))
    return _html_doc(f"Playlist: {p.get('name') or ''}", "".join(inner))


def _pl_md(p, rows, include_notes):
    L = [f"# \U0001F3B5 {p.get('emoji') or ''} {p.get('name') or ''}".strip(), "",
         f"_{len(rows)} papers_", "", "## Papers", ""]
    for x in rows:
        r = x["r"] or {"title": x["it"].get("title", "(removed paper)")}
        url = r.get("url") or ""
        head = f"[{r.get('title','Untitled')}]({url})" if url else r.get("title", "Untitled")
        yr = f" ({r['year']})" if r.get("year") else ""
        L.append(f"- **{head}**{yr}" + (f" — {_authors(r)}" if _authors(r) else ""))
        if r.get("doi"):
            L.append(f"  - doi:{r['doi']}")
        if include_notes and x["r"]:
            n = _note(r.get("title"))
            if n and n.get("review"):
                L.append(f"  - _My note:_ {n['review'].replace(chr(10), ' ')}")
    L += ["", "---", "_Shared from a personal science library._"]
    return "\n".join(L)


def export_playlist(pid, include_notes=True):
    p = PL.get(pid)
    if not p:
        return {"ok": False, "error": "playlist not found: " + str(pid)}
    rows = _playlist_rows(p)
    res = _write("playlist_" + _slug(p.get("name") or pid),
                 _pl_html(p, rows, include_notes), _pl_md(p, rows, include_notes))
    res["title"] = "Playlist: " + (p.get("name") or pid)
    return res


def export_paper(title, include_notes=True):
    r, subject = _find_paper(title)
    if not r:
        return {"ok": False, "error": "paper not found: " + str(title)}
    res = _write("paper_" + _slug(r.get("title")), _paper_html(r, subject, include_notes),
                 _paper_md(r, subject, include_notes))
    res["title"] = r.get("title") or "Paper"
    return res


def export(kind, ident, include_notes=True):
    if kind == "dive":
        return export_dive(ident, include_notes)
    if kind == "category":
        return export_category(ident, include_notes)
    if kind == "paper":
        return export_paper(ident, include_notes)
    if kind == "playlist":
        return export_playlist(ident, include_notes)
    return {"ok": False, "error": "unknown kind: " + str(kind)}


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 3:
        print("usage: share_export.py dive <id> | category <Name> | paper <title> [--no-notes]")
        raise SystemExit(2)
    notes = "--no-notes" not in sys.argv
    print(json.dumps(export(sys.argv[1], sys.argv[2], notes), indent=2))
