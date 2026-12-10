#!/usr/bin/env python3
"""PubPeer integrity check — flag papers that have post-publication comments,
expressions of concern, or retractions, so nothing fishy slips into the library
unnoticed.

Design (decided with the user):
  * FLAG, never block. We attach a `pubpeer` field to each record; we never refuse
    to file a paper. The user judges after reading the thread.
  * Structured signal only — NO scraping. We use the same batch endpoint the
    official PubPeer browser extension uses (`POST /v3/publications`), which returns
    per-DOI comment counts AND a structured `updates` list with typed events
    (RETRACTED, Expression of Concern, ...). That is a real severity signal without
    fighting Cloudflare or guessing sentiment from scraped comment text.

What one DOI's response looks like (trimmed)::

    {"status":"good","feedbacks":[{
        "id":"10.1038/nature12968",
        "title":"RETRACTED ARTICLE: Stimulus-triggered fate conversion ...",
        "total_comments":108,
        "last_commented_at":"2014-03-16 00:00:00",
        "url":"https://pubpeer.com/publications/B9BF2D3E83DF32CAEFFDAC159A2A94",
        "updates":[{"type":"RETRACTED","content":{"type":"Retracted",
                    "identifier":{"doi":"10.1038/nature13598"}}}, ...]}]}

A DOI with no PubPeer record is simply omitted from `feedbacks`.

Pure stdlib. Network calls are best-effort and must never raise into a caller:
use `annotate_safe`. Only the backfill CLI imports paperlib (lazily), so this
module stays import-cycle-free for `paperlib.append_records`.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

# The batch endpoint the PubPeer browser extension posts to. `devkey` is required
# but not validated; we send an identifying, non-personal client name.
BATCH_URL = "https://pubpeer.com/v3/publications?devkey=science_library_agent"
TIMEOUT = 25
MAX_BATCH = 50          # DOIs per POST
USER_AGENT = "science_library_agent (paper-agent integrity check)"
MIN_INTERVAL = 1.5      # min seconds between ANY two requests (PubPeer rate-limits)
MAX_RETRIES = 5         # on HTTP 429 / 503, with exponential back-off

# Tier vocabulary, most-severe first. `updates[].type` / `.content.type` strings
# are matched case-insensitively against these sets.
_SERIOUS = {"RETRACTED", "RETRACTION", "WITHDRAWN", "WITHDRAWAL"}
_CONCERN = {"EXPRESSION OF CONCERN", "EXPRESSION_OF_CONCERN", "EXPRESSIONOFCONCERN",
            "CONCERN", "CORRECTION", "CORRECTED", "ERRATUM", "ERRATA"}

TIER_ORDER = {"retracted": 3, "concern": 2, "commented": 1, "clean": 0}
TIER_LABEL = {"retracted": "Retracted", "concern": "Concern raised",
              "commented": "Commented", "clean": "Clean"}
TIER_EMOJI = {"retracted": "\U0001F6D1", "concern": "⚠️",     # 🛑 / ⚠️
              "commented": "\U0001F4AC", "clean": ""}                   # 💬


def _today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


# --------------------------------------------------------------------------- fetch
_last_req = [0.0]        # monotonic timestamp of the last request (process-global throttle)


def _throttle():
    dt = time.monotonic() - _last_req[0]
    if dt < MIN_INTERVAL:
        time.sleep(MIN_INTERVAL - dt)
    _last_req[0] = time.monotonic()


def _post(chunk, timeout):
    """One POST, throttled and retried on 429/503 with back-off (honours Retry-After)."""
    body = json.dumps({"dois": chunk}).encode("utf-8")
    delay = 5
    for attempt in range(MAX_RETRIES):
        _throttle()
        req = urllib.request.Request(
            BATCH_URL, data=body, method="POST",
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt < MAX_RETRIES - 1:
                ra = (e.headers.get("Retry-After") or "").strip()
                wait = int(ra) if ra.isdigit() else delay
                sys.stderr.write(f"[pubpeer] {e.code}; backing off {wait}s\n")
                time.sleep(min(wait, 90))
                delay = min(delay * 2, 90)
                continue
            raise
    raise urllib.error.URLError("pubpeer: retries exhausted")


def check(dois, timeout=TIMEOUT):
    """POST DOIs to PubPeer (batched, throttled). Returns {doi_lower: feedback_dict}
    only for DOIs that HAVE a PubPeer record (others are omitted by the API). Raises
    on network/parse failure — callers that must not fail use annotate_safe."""
    dois = [str(d).strip() for d in dois if d and str(d).strip()]
    if not dois:
        return {}
    out = {}
    for i in range(0, len(dois), MAX_BATCH):
        data = _post(dois[i:i + MAX_BATCH], timeout)
        for fb in (data.get("feedbacks") or []):
            did = (fb.get("id") or "").strip().lower()
            if did:
                out[did] = fb
    return out


# --------------------------------------------------------------------------- scoring
def _update_types(fb):
    """Distinct, upper-cased event types from a feedback's `updates` list."""
    types = []
    for u in (fb.get("updates") or []):
        if not isinstance(u, dict):
            continue
        t = (u.get("type") or "").strip()
        c = u.get("content") or {}
        if isinstance(c, dict):
            t = t or (c.get("type") or "").strip()
        t = t.upper()
        if t and t not in types:
            types.append(t)
    return types


def _tier(fb):
    types = set(_update_types(fb))
    title = (fb.get("title") or "").upper()
    if (types & _SERIOUS) or title.startswith("RETRACTED") or "RETRACTED ARTICLE" in title:
        return "retracted"
    if types & _CONCERN:
        return "concern"
    if (fb.get("total_comments") or 0) > 0:
        return "commented"
    return "clean"


def assess(fb):
    """Turn one PubPeer feedback dict into the compact record we persist."""
    lc = (fb.get("last_commented_at") or "")[:10] or None
    return {
        "tier": _tier(fb),
        "count": int(fb.get("total_comments") or 0),
        "url": fb.get("url"),
        "updates": _update_types(fb),            # e.g. ["RETRACTED"]
        "last_commented_at": lc,
        "checked_at": _today(),
    }


def _clean_mark():
    return {"tier": "clean", "count": 0, "url": None, "updates": [],
            "last_commented_at": None, "checked_at": _today()}


# --------------------------------------------------------------------------- annotate
def annotate(records, timeout=TIMEOUT):
    """Stamp each record dict with a `pubpeer` field (in place). One batched POST.
    Records without a DOI, or whose DOI has no PubPeer entry, get a 'clean' mark so
    we know they were checked. Raises on network failure (see annotate_safe)."""
    recs = [r for r in records if isinstance(r, dict)]
    found = check([(r.get("doi") or "") for r in recs], timeout=timeout)
    for r in recs:
        d = (r.get("doi") or "").strip().lower()
        fb = found.get(d) if d else None
        r["pubpeer"] = assess(fb) if fb else _clean_mark()
    return records


def annotate_safe(records, timeout=TIMEOUT):
    """Best-effort annotate that NEVER raises — on any failure the records are
    returned unchanged (no pubpeer field) so corpus writes/harvest never break."""
    try:
        return annotate(records, timeout=timeout)
    except Exception as e:  # noqa — integrity check must never block a write
        sys.stderr.write(f"[pubpeer] check skipped: {e!r}\n")
        return records


def flag_summary(pp):
    """Short human string for a stored pubpeer dict, or '' for clean/absent."""
    if not pp or pp.get("tier", "clean") == "clean":
        return ""
    tier = pp.get("tier")
    bits = TIER_LABEL.get(tier, tier)
    n = pp.get("count") or 0
    if n:
        bits += f" · {n} comment" + ("s" if n != 1 else "")
    ups = [u.title() for u in (pp.get("updates") or []) if u not in ("RETRACTED",)]
    if ups:
        bits += " · " + ", ".join(ups)
    return bits


# --------------------------------------------------------------------------- backfill CLI
def backfill(subjects=None, recheck_all=False, batch=MAX_BATCH, sleep=1.0, log=print):
    """Sweep the corpus and stamp `pubpeer` on records. By default only records
    missing the field are checked (cheap, resumable); recheck_all=True re-checks
    everything (use on demand to catch newly-posted retractions)."""
    import paperlib as P
    subs = subjects or list(P.load_subjects().keys())
    checked = updated = flagged = 0
    for sub in subs:
        path = P.metadata_path(sub)
        if not os.path.exists(path):
            continue
        with open(path) as f:
            rows = [json.loads(ln) for ln in f if ln.strip()]
        todo = [r for r in rows
                if r.get("doi") and (recheck_all or not r.get("pubpeer"))]
        # records with no DOI and no mark: give a clean mark once so the UI is consistent
        nodoi = [r for r in rows if not r.get("doi") and not r.get("pubpeer")]
        for r in nodoi:
            r["pubpeer"] = _clean_mark()
        if not todo and not nodoi:
            continue
        err = None
        done = 0
        for i in range(0, len(todo), batch):
            chunk = todo[i:i + batch]
            try:
                found = check([r["doi"] for r in chunk])
            except Exception as e:  # noqa — persist progress so far, then stop cleanly
                err = e
                break
            for r in chunk:
                d = (r.get("doi") or "").strip().lower()
                fb = found.get(d)
                r["pubpeer"] = assess(fb) if fb else _clean_mark()
                checked += 1
                done += 1
                if r["pubpeer"]["tier"] != "clean":
                    flagged += 1
                    log(f"  ⚑ [{sub}] {r['pubpeer']['tier']}: {r.get('title','')[:70]}")
        # atomic rewrite — persists completed chunks + nodoi marks even on a mid-subject stop
        if done or nodoi:
            tmp = path + ".tmp"
            with open(tmp, "w") as f:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
            os.replace(tmp, path)
            updated += done + len(nodoi)
        log(f"[{sub}] checked {done}, marked {done + len(nodoi)}"
            + (f"  — STOPPED: {err!r}" if err else ""))
        if err:
            log("[pubpeer] rate-limited or network error — progress saved. "
                "Re-run `pubpeer.py backfill` to resume where it left off.")
            break
    return {"subjects": len(subs), "checked": checked,
            "updated": updated, "flagged": flagged}


def _main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print("usage:\n"
              "  pubpeer.py check <doi> [<doi> ...]\n"
              "  pubpeer.py backfill [--all] [--subject NAME]\n"
              "    --all      re-check every record (default: only un-checked)\n"
              "    --subject  limit to one subject (repeatable)")
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "check":
        if not rest:
            print(json.dumps({"ok": False, "error": "no DOIs"}))
            return 1
        found = check(rest)
        res = {}
        for d in rest:
            fb = found.get(d.strip().lower())
            res[d] = assess(fb) if fb else {"tier": "clean"}
        print(json.dumps({"ok": True, "results": res}, indent=2, ensure_ascii=False))
        return 0
    if cmd == "backfill":
        recheck = "--all" in rest
        subs = [rest[i + 1] for i, a in enumerate(rest) if a == "--subject" and i + 1 < len(rest)]
        out = backfill(subjects=subs or None, recheck_all=recheck)
        print(json.dumps({"ok": True, **out}, indent=2))
        return 0
    print(json.dumps({"ok": False, "error": f"unknown command {cmd!r}"}))
    return 1


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
