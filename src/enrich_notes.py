#!/usr/bin/env python3
"""Make free-form review notes Bases-ready: for every note in the vault's
Reviews/ folder, add (or fill in missing) frontmatter properties so it shows up
properly in `Paper Agent.base` — WITHOUT touching the prose you wrote.

What it infers (only for fields you haven't set):
  type=paper-review, status=read, subject (keyword-matched to the 14 subjects),
  class (from the subject), title (first heading, else filename sans date),
  year (first 20xx found in the text), date_added (file mtime), tags.
It never overwrites a field you already filled (e.g. your own verdict/subject).

Usage:
  python3 enrich_notes.py              # enrich all notes in Reviews/
  python3 enrich_notes.py --dry-run    # show what would change, write nothing
  python3 enrich_notes.py --file "<path.md>"   # one note
"""
import argparse, os, re
from datetime import datetime
import paperlib as P

KEY_ORDER = ["type", "status", "verdict", "date_recommended", "date_added",
             "class", "subject", "title", "authors", "year", "source", "url",
             "doi", "tags"]


def _title_from(body, path):
    m = re.search(r"^#{1,6}\s+(.+)$", body, re.MULTILINE)
    if m:
        return m.group(1).strip()
    base = os.path.splitext(os.path.basename(path))[0]
    return re.sub(r"^\d{4}-\d{2}-\d{2}\s*[-–]?\s*", "", base).strip() or base


def _serialize(fm):
    lines = ["---"]
    for k in KEY_ORDER + [k for k in fm if k not in KEY_ORDER]:
        if k not in fm:
            continue
        v = fm[k]
        if isinstance(v, list):
            lines.append(f"{k}: [{', '.join(str(x) for x in v)}]")
        elif v is None:
            lines.append(f"{k}: ")
        elif isinstance(v, str) and (":" in v or v.strip() != v) and not v.startswith('"'):
            lines.append(f'{k}: "{v}"')
        else:
            lines.append(f"{k}: {v}")
    lines.append("---")
    return "\n".join(lines)


def enrich_one(path, dry=False):
    with open(path) as f:
        raw = f.read()
    fm, body = P.parse_note(raw)
    before = dict(fm)

    fm.setdefault("type", "paper-review")
    fm.setdefault("status", "read")
    if not fm.get("verdict"):
        fm["verdict"] = ""                       # left for you to set in Properties
    if not fm.get("subject"):
        subj, cls, score = P.guess_subject(body or raw)
        if subj and score > 0:
            fm["subject"] = subj
            fm.setdefault("class", cls)
    if not fm.get("class") and fm.get("subject"):
        subs = P.load_subjects()
        fm["class"] = subs.get(fm["subject"], {}).get("class", "method")
    if not fm.get("title"):
        fm["title"] = _title_from(body, path)
    # NOTE: no year inference from prose — a stray date in the text (e.g. a
    # training-data cutoff) is not the paper's year. Leave year for you to set.
    if "date_recommended" not in fm and "date_added" not in fm:
        fm["date_added"] = datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d")
    tags = fm.get("tags") or []
    if isinstance(tags, str):
        tags = [tags]
    for t in ["paper", "paper-agent"] + ([fm["class"]] if fm.get("class") else []):
        if t not in tags:
            tags.append(t)
    fm["tags"] = tags

    if fm == before and raw.lstrip().startswith("---"):
        return False, "unchanged"
    new = _serialize(fm) + "\n\n" + body.strip() + "\n"
    if dry:
        return True, "would enrich -> subject=%s class=%s title=%r" % (
            fm.get("subject"), fm.get("class"), fm.get("title"))
    with open(path, "w") as f:
        f.write(new)
    return True, "enriched -> subject=%s class=%s" % (fm.get("subject"), fm.get("class"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--file", default=None)
    args = ap.parse_args()

    if args.file:
        paths = [args.file]
    else:
        d = P.VAULT_REVIEWS_DIR
        paths = [os.path.join(d, fn) for fn in sorted(os.listdir(d))
                 if fn.endswith(".md")] if os.path.isdir(d) else []
    n = 0
    for p in paths:
        changed, msg = enrich_one(p, dry=args.dry_run)
        print(f"{'[dry] ' if args.dry_run else ''}{os.path.basename(p)}: {msg}")
        n += int(changed)
    print(f"{'would change' if args.dry_run else 'changed'} {n}/{len(paths)} notes")


if __name__ == "__main__":
    main()
