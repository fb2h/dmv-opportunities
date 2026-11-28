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


def record_text_change(store, *, source_id, program_id, offering_id, program_name, official_url, normalized_sha, added, removed, now, source_authority="unknown"):
    """One open text item per source. The same text does not create another item."""
    items = _items(store)
    for item in items:
        if item.get("source_id") == source_id and item.get("kind") == "text" and item.get("normalized_sha256") == normalized_sha:
            item["rechecks"] = int(item.get("rechecks") or 1) + 1
            item["last_seen_at"] = now
            return item, False
    current = open_text_item(store, source_id)
    if current:
        current.update({
            "normalized_sha256": normalized_sha,
            "added_text": added,
            "removed_text": removed,
            "official_url": official_url,
            "detected_at": now,
            "last_seen_at": now,
            "status": "open",
            "rechecks": int(current.get("rechecks") or 1) + 1,
        })
        return current, False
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
