#!/usr/bin/env python3
"""Commit the agent's daily picks. The headless agent selects papers from the
candidate pool, then calls this with a JSON file of its decisions. This keeps
the agent out of the business of hand-writing JSONL / updating state.

Input JSON:
{
  "picks": [                        # the 10 daily corpus additions
     {"subject": "MolecularDynamics", "id": "arxiv:...", "title": "...",
      "abstract": "...", "authors": [...], "year": 2026, "source": "arxiv",
      "url": "...", "doi": null, "categories": [...], "class": "method",
      "reason": "<why chosen: relevance/clarity/validity/excitement/novelty>",
      "scores": {"relevance":4,"clarity":4,"validity":4,"excitement":5,"novelty":4}}
  ],
  "recommendation": {               # the single daily read (NOT added to corpus dirs)
     "title": "...", "authors": [...], "year": 2026, "url": "...", "doi": null,
     "subject": "...", "class": "bio"|"method", "source": "...",
     "abstract": "...",
     "pitch": "<2-4 sentences: why THIS paper today, tuned to recent reviews>",
     "scores": {...}, "replaces": null }
}

Usage: python3 add_papers.py --in decisions.json
"""
import argparse, json, os
from datetime import datetime, timezone
import paperlib as P


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", required=True)
    args = ap.parse_args()
    with open(args.inp) as f:
        dec = json.load(f)

    state = P.load_state()
    today = datetime.now().strftime("%Y-%m-%d")

    # --- commit the 10 corpus additions, grouped by subject -------------------
    by_subject = {}
    for p in dec.get("picks", []):
        by_subject.setdefault(p["subject"], []).append(p)

    total_written, summary_lines = 0, []
    for subject, picks in by_subject.items():
        records = []
        for p in picks:
            rec = P.to_record(p, reason=p.get("reason", "daily pick"),
                              scores=p.get("scores", {}),
                              important=bool(p.get("important", False)))
            records.append(rec)
        n = P.append_records(subject, records, state)
        total_written += n
        for p in picks:
            summary_lines.append(f"  - [{subject}] {p['title']}  ({p.get('url','')})")

    # --- record the daily recommendation -------------------------------------
    rec = dec.get("recommendation")
    rec_block = ""
    if rec:
        state["last_rec_class"] = rec.get("class", state.get("last_rec_class"))
        state.setdefault("rec_history", []).append({
            "date": today, "class": rec.get("class"), "title": rec.get("title"),
            "url": rec.get("url"), "doi": rec.get("doi"), "subject": rec.get("subject"),
            "authors": rec.get("authors", []),
        })
        sc = rec.get("scores", {})
        sc_str = ", ".join(f"{k}:{v}" for k, v in sc.items()) if sc else "n/a"
        rec_block = (
            f"## {today}  —  recommendation ({rec.get('class','?')})\n\n"
            f"**{rec.get('title','?')}**  \n"
            f"{', '.join(rec.get('authors', [])[:6])}"
            f"{' et al.' if len(rec.get('authors', [])) > 6 else ''} "
            f"({rec.get('year','?')}, {rec.get('source','?')})  \n"
            f"Subject area: {rec.get('subject','?')}  \n"
            f"Link: {rec.get('url','?')}"
            + (f"  ·  DOI: {rec['doi']}" if rec.get('doi') else "") + "\n\n"
            f"**Why today:** {rec.get('pitch','')}\n\n"
            f"_Scores (1-5): {sc_str}_\n\n"
            + (f"_Replaces earlier pick: {rec['replaces']}_\n\n" if rec.get("replaces") else "")
            + "---\n\n"
        )

    # --- consume a queued recommendation if this run delivered it -------------
    if rec and state.get("queued_recs"):
        state["queued_recs"] = [e for e in state["queued_recs"]
                                if (e.get("rec") or {}).get("url") != rec.get("url")]

    # --- update state ---------------------------------------------------------
    state["last_daily_run"] = datetime.now(timezone.utc).isoformat()
    state["daily_runs"] = state.get("daily_runs", 0) + 1
    P.save_state(state)

    # --- human-readable logs --------------------------------------------------
    # Recommendation log + review stub live in the Obsidian vault.
    stub_path = None
    if rec_block:
        os.makedirs(os.path.dirname(P.VAULT_REC_FILE), exist_ok=True)
        _prepend(P.VAULT_REC_FILE, rec_block, header="# Daily paper recommendations\n\n"
                 "One paper per day to actually read. Bio/method alternates. "
                 "Newest at top.\n\n")
    if rec:
        try:
            stub_path = P.write_recommendation_stub(rec)
        except Exception as e:  # noqa
            print(f"[warn] could not write review stub: {e!r}")

    # corpus-additions log stays with the system data
    os.makedirs(P.DAILY_DIR, exist_ok=True)
    add_path = os.path.join(P.DAILY_DIR, "corpus_additions.md")
    add_block = (f"## {today}  —  +{total_written} papers added to corpus\n\n"
                 + ("\n".join(summary_lines) if summary_lines else "  (none)") + "\n\n---\n\n")
    _prepend(add_path, add_block, header="# Daily corpus additions log\n\nNewest at top.\n\n")

    print(json.dumps({"written": total_written,
                      "recommendation": rec.get("title") if rec else None,
                      "rec_class": rec.get("class") if rec else None,
                      "review_stub": stub_path,
                      "daily_runs": state["daily_runs"]}, indent=2))


def _prepend(path, block, header):
    old = ""
    if os.path.exists(path):
        with open(path) as f:
            old = f.read()
        if old.startswith(header):
            old = old[len(header):]
    with open(path, "w") as f:
        f.write(header + block + old)


if __name__ == "__main__":
    main()
