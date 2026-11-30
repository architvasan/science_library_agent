#!/usr/bin/env python3
"""Scan the Obsidian review notes (the watched Reviews/ folder + Reviews.md) and
emit a compact markdown digest of the human's feedback for the daily agent.

Reads:
  <vault>/PaperNotes/Paper Agent/Reviews/*.md   (agent stubs you filled in + your own notes)
  <vault>/PaperNotes/Paper Agent/Reviews.md     (optional quick jots)

Usage:
  python3 read_reviews.py --out /tmp/review_digest.md
  python3 read_reviews.py            # prints digest to stdout
"""
import argparse, sys
import paperlib as P


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--limit", type=int, default=25)
    args = ap.parse_args()
    digest, meta = P.build_review_digest(limit=args.limit)
    if args.out:
        with open(args.out, "w") as f:
            f.write(digest)
        print(f"[reviews] {meta['n_notes']} reviewed notes; "
              f"{len(meta['couldnt_obtain'])} could-not-obtain -> {args.out}",
              file=sys.stderr)
    else:
        print(digest)


if __name__ == "__main__":
    main()
