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
    args = ap.parse_args()

    subjects = P.load_subjects()
    state = P.load_state()
    seen_global = state.get("seen", {})

    out = {"generated_at": datetime.now(timezone.utc).isoformat(), "subjects": {}}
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
            fresh.append({
                "id": r["id"], "title": r["title"], "abstract": r["abstract"],
                "authors": r.get("authors", []), "year": r.get("year"),
                "date": r.get("date"), "source": r.get("source"), "url": r.get("url"),
                "doi": r.get("doi"), "categories": r.get("categories", []),
                "relevance_pre": r.get("_relevance"),
            })
            if len(fresh) >= args.per_subject:
                break
        out["subjects"][name] = {"class": cfg.get("class", "method"), "candidates": fresh}
        print(f"        {len(fresh)} fresh candidates", file=sys.stderr)

    with open(args.out, "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    total = sum(len(v["candidates"]) for v in out["subjects"].values())
    print(f"[fetch] wrote {total} candidates across {len(out['subjects'])} subjects -> {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
