#!/usr/bin/env python3
"""Build the INITIAL corpus (~300 papers): for each subject, fetch recent +
relevant papers and write the top N (ranked by relevance then recency) into
<Subject>/metadata.jsonl. Abstract/metadata only (no PDF download).

Idempotent: dedups against anything already present, so re-running tops up
rather than duplicating.

Usage:
  python3 build_corpus.py [--target-total 300] [--per-source 60]
"""
import argparse, math, sys
import paperlib as P


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target-total", type=int, default=300)
    ap.add_argument("--per-source", type=int, default=60)
    ap.add_argument("--subject", default=None)
    args = ap.parse_args()

    subjects = P.load_subjects()
    names = [args.subject] if args.subject else list(subjects.keys())
    per_subject = max(5, math.ceil(args.target_total / len(names)))
    print(f"[corpus] {len(names)} subjects, target ~{per_subject}/subject "
          f"(~{per_subject*len(names)} total)")

    state = P.load_state()
    grand = 0
    for name in names:
        cfg = subjects[name]
        print(f"[corpus] {name} ...")
        pool = P.fetch_subject(name, cfg, per_source=args.per_source)
        chosen = pool[:per_subject]
        records = [P.to_record(r, reason="initial corpus (recent + relevant)",
                               important=(r.get("_relevance", 0) >= 0.7))
                   for r in chosen]
        n = P.append_records(name, records, state)
        grand += n
        print(f"        +{n} written (pool={len(pool)})")

    from datetime import datetime, timezone
    state["last_corpus_build"] = datetime.now(timezone.utc).isoformat()
    P.save_state(state)
    print(f"[corpus] DONE: {grand} papers written across {len(names)} subjects.")
    print(f"[corpus] seen index now holds {len(state.get('seen', {}))} papers.")


if __name__ == "__main__":
    main()
