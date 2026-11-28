"""Deduplicated text-change queue. The monitor does not interpret the words."""
from __future__ import annotations


def text_diff(previous, current, limit=2000):
    """Added and removed lines. Order follows the page. Long diffs are clipped."""
    old_lines = [line for line in (previous or "").splitlines() if line.strip()]
    new_lines = [line for line in (current or "").splitlines() if line.strip()]
    old_set = set(old_lines)
    new_set = set(new_lines)
    added = [line for line in new_lines if line not in old_set]
    removed = [line for line in old_lines if line not in new_set]
    return _clip(added, limit), _clip(removed, limit)


def _clip(lines, limit):
    text = "\n".join(lines)
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n…"


def _items(store):
    return store.setdefault("source_reviews", [])


def open_text_item(store, source_id):
    for item in _items(store):
        if item.get("source_id") == source_id and item.get("kind") == "text" and item.get("status") in ("open", "held"):
            return item
    return None


def record_text_change(store, *, source_id, program_id, offering_id, program_name, official_url, normalized_sha, current_text, previous_text, now, source_authority="unknown"):
    """One open text item per source. The same text does not create another item.

    A later change while that item is still open keeps the diff against the
    text from when the item opened, so the earlier unresolved lines stay
    visible. The content version changes, which makes an already downloaded
    row stale. A pending candidate from an older row is superseded.
    """
    items = _items(store)
    for item in items:
        if item.get("source_id") == source_id and item.get("kind") == "text" and item.get("normalized_sha256") == normalized_sha:
            item["rechecks"] = int(item.get("rechecks") or 1) + 1
            item["last_seen_at"] = now
            return item, False
    _supersede_pending_candidates(store, source_id, now)
    current = open_text_item(store, source_id)
    if current:
        added, removed = text_diff(current.get("baseline_text") or "", current_text)
        current["content_version"] = int(current.get("content_version") or 1) + 1
        current["normalized_sha256"] = normalized_sha
        current["added_text"] = added
        current["removed_text"] = removed
        current["official_url"] = official_url
        current["detected_at"] = now
        current["last_seen_at"] = now
        current["rechecks"] = int(current.get("rechecks") or 1) + 1
        return current, False
    added, removed = text_diff(previous_text, current_text)
    item = {
        "review_id": f"text-{source_id}-{normalized_sha[:12]}",
        "kind": "text",
        "status": "open",
        "source_id": source_id,
        "program_id": program_id,
        "offering_id": offering_id,
        "program_name": program_name,
        "official_url": official_url,
        "source_authority": source_authority or "unknown",
        "normalized_sha256": normalized_sha,
        "baseline_text": previous_text or "",
        "content_version": 1,
        "added_text": added,
        "removed_text": removed,
        "detected_at": now,
        "last_seen_at": now,
        "rechecks": 1,
        "resolution": None,
        "candidate_id": None,
    }
    items.append(item)
    return item, True


def _supersede_pending_candidates(store, source_id, now):
    """A later page change closes an unapproved candidate from the older text."""
    for item in store.get("source_reviews") or []:
        if item.get("source_id") != source_id:
            continue
        cid = item.get("candidate_id")
        if not cid:
            continue
        cand = (store.get("candidates") or {}).get(cid)
        if cand and cand.get("status") in ("pending", "held"):
            cand["status"] = "superseded"
            cand["superseded_at"] = now
            cand["note"] = "superseded by a later source change"


def record_unsupported(store, *, source_id, program_id, offering_id, program_name, official_url, reason, now, source_authority="unknown"):
    """One unsupported item per source. Repeats do not add another row."""
    items = _items(store)
    for item in items:
        if item.get("source_id") == source_id and item.get("kind") == "unsupported":
            item["rechecks"] = int(item.get("rechecks") or 1) + 1
            item["last_seen_at"] = now
            item["reason"] = reason
            return item, False
    item = {
        "review_id": f"fail-{source_id}",
        "kind": "unsupported",
        "status": "open",
        "source_id": source_id,
        "program_id": program_id,
        "offering_id": offering_id,
        "program_name": program_name,
        "official_url": official_url,
        "source_authority": source_authority or "unknown",
        "normalized_sha256": "",
        "added_text": "",
        "removed_text": "",
        "reason": reason,
        "detected_at": now,
        "last_seen_at": now,
        "rechecks": 1,
        "resolution": None,
        "candidate_id": None,
    }
    items.append(item)
    return item, True
