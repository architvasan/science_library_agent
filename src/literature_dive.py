#!/usr/bin/env python3
"""Literature-dive engine for the /phone-a-paper skill.

Deterministic fetch + file-into-corpus, reusing the SAME layer as the dashboard and the
daily finder (no reimplementation): serve_dashboard.literature_search / title_lookup /
suggest_subject / _clean_record, and paperlib. Pure stdlib. The agent (Claude) decides
WHICH papers are worth keeping and WHICH category they go in between `search` and `add`;
this script does the network pulls and the corpus writes.

Subcommands
-----------
search  --concept TEXT [--terms a,b,c] [--max N] [--out FILE]
    Pull candidates for a concept from arXiv + Europe PMC (AND-matched, precise) and from
    the local corpus, flag which are already in the library, suggest a best-fit existing
    category, and write a candidates JSON for the agent to curate. Prints a numbered table.

lookup  --title TEXT [--out FILE]
    Resolve a known (possibly misspelled) paper title to addable records via Crossref +
    arXiv. Output is candidates-shaped so `add --from` can file the chosen one.

add  --from FILE --idx i,j,k --category NAME [--create] [--class method|bio]
    File the chosen candidates (by idx) into a subject's corpus, creating the subject (with
    auto-grown search terms from its name) if --create. Dedups via the seen index. Prints
    what was filed as JSON.

The script lives beside paperlib.py / serve_dashboard.py and is run as a file, so Python
puts that directory on sys.path[0] and the sibling imports resolve from any working dir.
Importing serve_dashboard only builds its page string; it never starts a server (that is
under its own __main__ guard).
"""
import argparse
import json
import os
import sys

import paperlib as P
import serve_dashboard as D


# --------------------------------------------------------------------------- helpers
def _cand_from_result(r, where):
    """Normalize a dashboard/fetch result into a candidate the `add` step understands."""
    return {
        "where": where,
        "in_corpus": bool(r.get("in_corpus")),
        "title": (r.get("title") or "").strip(),
        "abstract": r.get("abstract") or "",
        "authors": r.get("authors") or [],
        "year": r.get("year"),
        "source": r.get("source"),
        "url": r.get("url") or "",
        "doi": r.get("doi"),
        "id": r.get("id"),
        "hook": r.get("hook") or "",
        "relevance": r.get("relevance"),
    }


def _corpus_matches(sig, limit=8):
    """Existing library papers that match the concept — context, so the agent (and the
    user) can see what the library already has and judge whether a NEW category is needed."""
    if not sig:
        return []
    need = max(1, len(sig) - 1)
    hits = []
    for shelf in D.load_corpus():
        for r in shelf["papers"]:
            nt, _ = D._match(r, sig)
            if nt >= need:
                c = _cand_from_result(r, "corpus")
                c["in_corpus"] = True
                c["subject"] = shelf["name"]
                c["_score"] = nt
                if not c["abstract"]:
                    c["abstract"] = c["hook"]
                hits.append(c)
    hits.sort(key=lambda c: c.get("_score", 0), reverse=True)
    for c in hits:
        c.pop("_score", None)
    return hits[:limit]


def do_search(args):
    concept = (args.concept or "").strip()
    if not concept:
        print(json.dumps({"ok": False, "error": "empty --concept"}))
        return 2
    extra = [t.strip() for t in (args.terms or "").split(",") if t.strip()]

    # Primary precise pull on the concept; optional extra terms broaden recall via a
    # second precise pull, merged + deduped. Same fetch layer as the daily finder.
    web = list(D.literature_search(concept).get("results", []))
    if extra:
        seen = {P.norm_key(r) for r in web}
        for r in D.literature_search(" ".join(extra)).get("results", []):
            k = P.norm_key(r)
            if k not in seen:
                seen.add(k)
                web.append(r)
    web = web[: max(1, args.max)]

    sig = D._sig_tokens(concept + " " + " ".join(extra))
    cands = [_cand_from_result(r, "web-have" if r.get("in_corpus") else "web-new")
             for r in web]
    cands += _corpus_matches(sig)
    for i, c in enumerate(cands):
        c["idx"] = i

    # Best-fit existing category, from the concept + the top new results' abstracts.
    probe_title = next((c["title"] for c in cands if c["where"] == "web-new"), concept)
    probe_text = concept + " " + " ".join(c["abstract"] for c in cands[:3])
    suggested = D.suggest_subject(probe_title, probe_text)

    payload = {
        "ok": True,
        "concept": concept,
        "terms": extra,
        "suggested_category": suggested,
        "subject_names": sorted(P.load_subjects().keys()),
        "counts": {
            "web_new": sum(1 for c in cands if c["where"] == "web-new"),
            "web_have": sum(1 for c in cands if c["where"] == "web-have"),
            "corpus": sum(1 for c in cands if c["where"] == "corpus"),
        },
        "candidates": cands,
    }
    _emit(payload, args.out)
    _print_table(payload)
    return 0


def do_lookup(args):
    title = (args.title or "").strip()
    if not title:
        print(json.dumps({"ok": False, "error": "empty --title"}))
        return 2
    res = D.title_lookup(title)
    cands = [_cand_from_result(r, "web-have" if r.get("in_corpus") else "web-new")
             for r in res.get("results", [])]
    for i, c in enumerate(cands):
        c["idx"] = i
    payload = {
        "ok": True,
        "query_title": title,
        "subject_names": sorted(P.load_subjects().keys()),
        "candidates": cands,
    }
    _emit(payload, args.out)
    _print_table(payload)
    return 0


def do_add(args):
    try:
        with open(args.src) as f:
            data = json.load(f)
    except Exception as e:  # noqa
        print(json.dumps({"ok": False, "error": f"cannot read --from file: {e!r}"}))
        return 2
    by_idx = {c.get("idx"): c for c in data.get("candidates", [])}
    try:
        idxs = [int(x) for x in str(args.idx).split(",") if x.strip() != ""]
    except ValueError:
        print(json.dumps({"ok": False, "error": "--idx must be comma-separated integers"}))
        return 2
    chosen = [by_idx[i] for i in idxs if i in by_idx]
    missing = [i for i in idxs if i not in by_idx]
    if not chosen:
        print(json.dumps({"ok": False, "error": "no valid candidates at those idx",
                          "missing": missing}))
        return 2

    cat = args.category
    subs = P.load_subjects()
    created = False
    if cat not in subs:
        existing_ci = next((k for k in subs if k.lower() == cat.lower()), None)
        if existing_ci:
            cat = existing_ci                      # case-insensitive match to an existing one
        elif args.create:
            ok, msg = P.add_subject(cat, cls=args.cls)
            if not ok:
                print(json.dumps({"ok": False, "error": f"could not create category: {msg}"}))
                return 2
            cat, created = msg, True
        else:
            print(json.dumps({"ok": False,
                              "error": f"category '{cat}' does not exist (pass --create)"}))
            return 2

    recs = [D._clean_record(c) for c in chosen]
    st = P.load_state()
    n = P.append_records(cat, recs, st)
    P.save_state(st)
    print(json.dumps({
        "ok": True, "category": cat, "created": created,
        "requested": len(chosen), "added": n,
        "duplicates_skipped": len(chosen) - n,
        "titles": [r["title"] for r in recs],
    }, ensure_ascii=False))
    return 0


def do_report(args):
    """Record a dive report (concept, task, the filed papers + why each helps, and the plan)
    so the dashboard's Dives tab can show it. Sets a focus marker so the app, on its next
    launch, jumps straight to this dive."""
    try:
        with open(args.src) as f:
            dv = json.load(f)
    except Exception as e:  # noqa
        print(json.dumps({"ok": False, "error": f"cannot read --from file: {e!r}"}))
        return 2
    from datetime import datetime
    st = P.load_state()
    dives = st.setdefault("dives", [])
    did = "dive-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    rec = {
        "id": did,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "concept": dv.get("concept", ""),
        "task": dv.get("task", ""),
        "category": dv.get("category", ""),
        "category_created": bool(dv.get("category_created")),
        "papers": [{"title": p.get("title", ""), "why": p.get("why", ""),
                    "url": p.get("url", ""), "doi": p.get("doi"),
                    "year": p.get("year"), "source": p.get("source")}
                   for p in dv.get("papers", [])],
        "plan": [s for s in dv.get("plan", []) if s],
    }
    dives.append(rec)
    st["focus_dive"] = {"id": did, "at": rec["created_at"]}
    P.save_state(st)
    print(json.dumps({"ok": True, "id": did, "papers": len(rec["papers"]),
                      "plan_steps": len(rec["plan"]), "dives_total": len(dives)}))
    return 0


# --------------------------------------------------------------------------- output
def _emit(payload, out):
    if out:
        with open(out, "w") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f"[wrote candidates -> {out}]", file=sys.stderr)


def _print_table(payload):
    cs = payload.get("candidates", [])
    if payload.get("suggested_category"):
        print(f"suggested category: {payload['suggested_category']}", file=sys.stderr)
    if payload.get("counts"):
        print("counts: " + ", ".join(f"{k}={v}" for k, v in payload["counts"].items()),
              file=sys.stderr)
    for c in cs:
        tag = {"web-new": "NEW ", "web-have": "have", "corpus": "lib "}.get(c["where"], "?")
        where = f"[{tag}]" + (f"({c.get('subject')})" if c.get("subject") else "")
        yr = c.get("year") or ""
        print(f"  {c['idx']:>2} {where:<22} {str(yr):<5} {c['title'][:84]}", file=sys.stderr)
    if not cs:
        print("  (no candidates)", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description="Literature-dive engine for /phone-a-paper")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("search", help="pull candidates for a concept")
    s.add_argument("--concept", required=True)
    s.add_argument("--terms", default="", help="optional extra search terms, comma-separated")
    s.add_argument("--max", type=int, default=15, help="max web candidates to keep")
    s.add_argument("--out", default="", help="write candidates JSON here")
    s.set_defaults(fn=do_search)

    l = sub.add_parser("lookup", help="resolve a known paper title to addable records")
    l.add_argument("--title", required=True)
    l.add_argument("--out", default="")
    l.set_defaults(fn=do_lookup)

    a = sub.add_parser("add", help="file chosen candidates into a category")
    a.add_argument("--from", dest="src", required=True, help="a candidates JSON from search/lookup")
    a.add_argument("--idx", required=True, help="comma-separated candidate idx to file")
    a.add_argument("--category", required=True)
    a.add_argument("--create", action="store_true", help="create the category if missing")
    a.add_argument("--class", dest="cls", default="method", choices=["method", "bio"],
                   help="class for a newly created category")
    a.set_defaults(fn=do_add)

    r = sub.add_parser("report", help="record a dive report for the dashboard's Dives tab")
    r.add_argument("--from", dest="src", required=True,
                   help="a dive JSON: {concept, task, category, category_created, papers:[{title,why,url,doi,year,source}], plan:[...]}")
    r.set_defaults(fn=do_report)

    args = ap.parse_args()
    sys.exit(args.fn(args))


if __name__ == "__main__":
    main()
