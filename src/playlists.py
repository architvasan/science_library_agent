#!/usr/bin/env python3
"""Custom, cross-cutting playlists (Spotify-style) over the corpus.

A playlist is a named, emoji-tagged, ordered list of paper keys that can span ANY subjects —
for organizing reading the way subjects (which drive the daily fetch) can't: a project list, a
"for fun" queue, a re-read pile. A paper can be in many playlists; playlists never fetch and
never move a paper's home subject. Persisted in state["playlists"]. Pure stdlib.

Membership is stored as norm_key (the same dedup key the corpus uses), so the dashboard resolves
each item against the cards it already holds. Order within a playlist is the items[] order
(custom drag); the `sort` field is the view preference (added / title / year / custom).
"""
import re
from datetime import datetime

import paperlib as P

SORTS = ("added", "title", "year", "custom")


def _lists(st):
    return st.setdefault("playlists", [])


def _find(lists, pid):
    for p in lists:
        if p.get("id") == pid:
            return p
    return None


def _new_id():
    return "pl-" + datetime.now().strftime("%Y%m%d-%H%M%S-") + re.sub(
        r"\D", "", datetime.now().strftime("%f"))[:3]


def _meta(p):
    return {"id": p["id"], "name": p.get("name", ""), "emoji": p.get("emoji", ""),
            "count": len(p.get("items", [])), "sort": p.get("sort", "added"),
            "created_at": p.get("created_at", "")}


def summary():
    """Full playlist list for the payload (meta + items, so the client can resolve + order)."""
    out = []
    for p in _lists(P.load_state()):
        out.append({**_meta(p), "items": p.get("items", [])})
    return out


def create(name, emoji=""):
    name = (name or "").strip()[:80]
    if not name:
        return {"ok": False, "error": "name required"}
    st = P.load_state()
    p = {"id": _new_id(), "name": name, "emoji": (emoji or "").strip()[:4],
         "created_at": datetime.now().isoformat(timespec="seconds"),
         "sort": "added", "items": []}
    _lists(st).append(p)
    P.save_state(st)
    return {"ok": True, "playlist": _meta(p)}


def rename(pid, name=None, emoji=None):
    st = P.load_state()
    p = _find(_lists(st), pid)
    if not p:
        return {"ok": False, "error": "not found"}
    if name is not None and name.strip():
        p["name"] = name.strip()[:80]
    if emoji is not None:
        p["emoji"] = emoji.strip()[:4]
    P.save_state(st)
    return {"ok": True, "playlist": _meta(p)}


def delete(pid):
    st = P.load_state()
    lists = _lists(st)
    p = _find(lists, pid)
    if not p:
        return {"ok": False, "error": "not found"}
    lists.remove(p)
    P.save_state(st)
    return {"ok": True}


def add(pid, rec):
    """Add a paper (any record carrying id/doi/title/url) to a playlist, deduped by key."""
    st = P.load_state()
    p = _find(_lists(st), pid)
    if not p:
        return {"ok": False, "error": "not found"}
    key = P.norm_key(rec or {})
    if any(it.get("key") == key for it in p["items"]):
        return {"ok": True, "already": True, "count": len(p["items"])}
    p["items"].append({"key": key, "title": (rec.get("title") or "").strip(),
                       "added_at": datetime.now().isoformat(timespec="seconds")})
    P.save_state(st)
    return {"ok": True, "count": len(p["items"])}


def remove(pid, key):
    st = P.load_state()
    p = _find(_lists(st), pid)
    if not p:
        return {"ok": False, "error": "not found"}
    before = len(p["items"])
    p["items"] = [it for it in p["items"] if it.get("key") != key]
    P.save_state(st)
    return {"ok": True, "count": len(p["items"]), "removed": before - len(p["items"])}


def reorder(pid, keys):
    """Set custom order from a full list of keys (drag-to-reorder); switches sort to custom."""
    st = P.load_state()
    p = _find(_lists(st), pid)
    if not p:
        return {"ok": False, "error": "not found"}
    rank = {k: i for i, k in enumerate(keys or [])}
    p["items"].sort(key=lambda it: rank.get(it.get("key"), 10 ** 9))
    p["sort"] = "custom"
    P.save_state(st)
    return {"ok": True}


def set_sort(pid, sort):
    if sort not in SORTS:
        return {"ok": False, "error": "bad sort"}
    st = P.load_state()
    p = _find(_lists(st), pid)
    if not p:
        return {"ok": False, "error": "not found"}
    p["sort"] = sort
    P.save_state(st)
    return {"ok": True, "sort": sort}


def get(pid):
    """Raw playlist (id, name, emoji, sort, items) — used by share_export."""
    return _find(_lists(P.load_state()), pid)
