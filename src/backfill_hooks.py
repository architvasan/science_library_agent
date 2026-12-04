#!/usr/bin/env python3
"""One-time backfill of the `hook` field (the one-line "why interesting" tagline
the dashboard shows on every card) for papers already in the corpus.

Going forward the daily agent writes a `hook` for each Addition (see
agent_prompt.md). This fills in the papers that predate that. Resumable: it only
touches records whose `hook` is missing or empty, so you can run it in chunks or
re-run it safely.

    python3 _system/backfill_hooks.py --dry-run            # just show what's missing
    python3 _system/backfill_hooks.py                      # LLM pass via the claude CLI
    python3 _system/backfill_hooks.py --generator first-sentence   # zero-cost, offline
    python3 _system/backfill_hooks.py --subject EnzymeDesign --limit 20

The dashboard falls back to the abstract's first sentence when a hook is missing,
so running this is optional — it only improves the taglines.
"""
import argparse, json, os, re, subprocess, sys
import paperlib as P

PROMPT_HEAD = (
    "You write one-line \"why this is an interesting read\" hooks for a paper "
    "dashboard used by a computational biology / ML methods researcher. For EACH "
    "paper below, return a hook: a single specific, enticing phrase, at most 120 "
    "characters, that captures why the paper is worth a look. Do NOT just copy the "
    "abstract's first sentence; surface the novel idea or result. Return ONLY a JSON "
    "array of objects like [{\"i\": 0, \"hook\": \"...\"}], one per paper, no prose.\n\n"
    "Papers (JSON):\n")


def _find_claude():
    for c in ("claude", os.path.expanduser("~/.claude/local/claude"),
              os.path.expanduser("~/.local/bin/claude"), "/opt/homebrew/bin/claude"):
        from shutil import which
        p = which(c) if os.sep not in c else (c if os.path.exists(c) else None)
        if p:
            return p
    return None


def _llm_hooks(batch, claude_bin):
    """batch: list of {i, title, abstract}. Returns {i: hook}."""
    items = [{"i": b["i"], "title": b["title"], "abstract": (b["abstract"] or "")[:500]}
             for b in batch]
    prompt = PROMPT_HEAD + json.dumps(items, ensure_ascii=False)
    try:
        out = subprocess.run([claude_bin, "-p", prompt], capture_output=True,
                             text=True, timeout=180).stdout
    except Exception as e:  # noqa
        print(f"  [warn] claude call failed: {e!r}", file=sys.stderr)
        return {}
    m = re.search(r"\[.*\]", out, re.S)
    if not m:
        print("  [warn] no JSON array in model output", file=sys.stderr)
        return {}
    try:
        arr = json.loads(m.group(0))
    except Exception:  # noqa
        return {}
    return {int(o["i"]): (o.get("hook") or "").strip()[:200]
            for o in arr if "i" in o}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--generator", choices=["claude", "first-sentence"], default="claude")
    ap.add_argument("--batch", type=int, default=20)
    ap.add_argument("--subject", default=None)
    ap.add_argument("--limit", type=int, default=None, help="max papers to fill this run")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    subjects = P.load_subjects()
    names = [args.subject] if args.subject else list(subjects.keys())
    claude_bin = _find_claude() if args.generator == "claude" and not args.dry_run else None
    if args.generator == "claude" and not args.dry_run and not claude_bin:
        print("ERROR: claude CLI not found; use --generator first-sentence.", file=sys.stderr)
        sys.exit(2)

    total_missing, total_filled = 0, 0
    for name in names:
        path = P.metadata_path(name)
        if not os.path.exists(path):
            continue
        recs = []
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line:
                    recs.append(json.loads(line))
        missing = [i for i, r in enumerate(recs) if not (r.get("hook") or "").strip()]
        total_missing += len(missing)
        if args.dry_run or not missing:
            print(f"[{name}] {len(missing)} missing / {len(recs)} papers")
            continue
        if args.limit is not None:
            missing = missing[: max(0, args.limit - total_filled)]
        if not missing:
            continue

        if args.generator == "first-sentence":
            for i in missing:
                recs[i]["hook"] = P.hook_for(recs[i])
                total_filled += 1
        else:
            for s in range(0, len(missing), args.batch):
                idxs = missing[s:s + args.batch]
                batch = [{"i": i, "title": recs[i].get("title", ""),
                          "abstract": recs[i].get("abstract", "")} for i in idxs]
                hooks = _llm_hooks(batch, claude_bin)
                for i in idxs:
                    h = hooks.get(i) or P.hook_for(recs[i])   # fall back if model skipped one
                    recs[i]["hook"] = h
                    total_filled += 1
                print(f"[{name}] filled {min(s + args.batch, len(missing))}/{len(missing)}")

        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            for r in recs:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
        if args.limit is not None and total_filled >= args.limit:
            break

    print(f"\nDone. missing before: {total_missing}; filled this run: {total_filled}"
          + (" (dry run — nothing written)" if args.dry_run else ""))


if __name__ == "__main__":
    main()
