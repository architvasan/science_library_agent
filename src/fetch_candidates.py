#!/usr/bin/env python3
"""Fetch a fresh candidate pool for the daily run, EXCLUDING anything already in
the corpus (global seen index + per-subject metadata). Writes a single JSON
file the headless agent reads to make its qualitative picks.

Usage:
  python3 fetch_candidates.py --out /path/pool.json [--per-subject 8] [--per-source 40]

Output JSON: {"generated_at":..., "subjects": {name: {class, candidates:[...]}}}
Each candidate carries id/title/abstract/authors/year/source/url/doi/_relevance.
"""
import argparse, json, sys, os
from datetime import datetime, timezone
import paperlib as P


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--per-subject", type=int, default=8,
                    help="max fresh candidates kept per subject after dedup")
    ap.add_argument("--per-source", type=int, default=40,
                    help="raw results pulled per source before filtering")
    ap.add_argument("--subject", default=None, help="limit to one subject (debug)")
    ap.add_argument("--frontier", dest="frontier", action="store_true", default=True,
                    help="also pull frontier journal RSS headlines (default on)")
    ap.add_argument("--no-frontier", dest="frontier", action="store_false")
    ap.add_argument("--frontier-per-feed", type=int, default=10)
    args = ap.parse_args()

    subjects = P.load_subjects()
    state = P.load_state()
    seen_global = state.get("seen", {})

    # Diversity signal: who already dominates the corpus, so the agent can avoid
    # recommending more of the same authors/groups (esp. early on).
    author_counts = P.corpus_author_counts()
    rec_authors = set()
    for rec in state.get("rec_history", []):
        if isinstance(rec, dict):
            rec_authors |= P.author_signatures(rec.get("authors", []))
    top_authors = sorted(author_counts.items(), key=lambda kv: -kv[1])[:20]

    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "corpus_profile": {
            "note": "author keys are surname:first-initial; common surnames may "
                    "still collide across unrelated people -- check the real names.",
            "total_distinct_authors": len(author_counts),
            "top_authors": [{"author": n, "papers": c} for n, c in top_authors],
            "already_recommended_authors": sorted(rec_authors),
        },
        "subjects": {},
    }
    names = [args.subject] if args.subject else list(subjects.keys())
    for name in names:
        cfg = subjects[name]
        print(f"[fetch] {name} ...", file=sys.stderr)
        pool = P.fetch_subject(name, cfg, per_source=args.per_source)
        seen_subject = P.existing_keys(name)
        fresh = []
        for r in pool:
            k = P.norm_key(r)
            if k in seen_global or k in seen_subject:
                continue
            authors = r.get("authors", [])
            in_corpus, n_auth, max_count = P.author_overlap(authors, author_counts)
            recd = len(P.author_signatures(authors) & rec_authors)
            fresh.append({
                "id": r["id"], "title": r["title"], "abstract": r["abstract"],
                "authors": authors, "year": r.get("year"),
                "date": r.get("date"), "source": r.get("source"), "url": r.get("url"),
                "doi": r.get("doi"), "categories": r.get("categories", []),
                "relevance_pre": r.get("_relevance"),
                # diversity signal (higher = more redundant with what you already have)
                "authors_in_corpus": in_corpus,
                "authors_total": n_auth,
                "top_author_corpus_papers": max_count,
                "authors_already_recommended": recd,
            })
            if len(fresh) >= args.per_subject:
                break
        out["subjects"][name] = {"class": cfg.get("class", "method"), "candidates": fresh}
        print(f"        {len(fresh)} fresh candidates", file=sys.stderr)

    # Frontier journal feeds (cross-field; prime material for the daily rec).
    if args.frontier and not args.subject:
        print("[fetch] frontier journal feeds ...", file=sys.stderr)
        fr = P.fetch_frontier(per_feed=args.frontier_per_feed)
        out["frontier"] = [{
            "title": r["title"], "abstract": r["abstract"], "authors": r["authors"],
            "year": r.get("year"), "date": r.get("date"), "source": r.get("source"),
            "feed": r.get("feed"), "url": r.get("url"), "doi": r.get("doi"),
        } for r in fr if P.norm_key(r) not in seen_global]
        print(f"        {len(out['frontier'])} fresh frontier items", file=sys.stderr)

    with open(args.out, "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    total = sum(len(v["candidates"]) for v in out["subjects"].values())
    print(f"[fetch] wrote {total} candidates across {len(out['subjects'])} subjects -> {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
