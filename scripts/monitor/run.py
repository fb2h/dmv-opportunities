"""Known-source monitor: fetch, normalize, diff, queue.

The normal path does not interpret facts and does not create an approved
revision. The regex extractor is not used here.
"""
from __future__ import annotations

import json
import os
from copy import deepcopy
from datetime import datetime, timezone

from review.store import approved_facts, atomic_write_json, utcnow

from .normalize import as_bytes, reviewable_text, sha256_bytes, sha256_text
from .queue import record_text_change, record_unsupported
from .snapshots import EphemeralSnapshots, snapshot_id_for


def _stamp(now):
    if now is None:
        return utcnow()
    if isinstance(now, datetime):
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return str(now)


def _program_name(store, source, approved_program):
    if approved_program and approved_program.get("name"):
        return approved_program["name"]
    program = (store.get("programs") or {}).get(source["program_id"]) or {}
    return program.get("name") or source.get("title") or source["program_id"]


def _js_shell(body, reviewable):
    if (reviewable or "").strip():
        return False
    raw = body if isinstance(body, (bytes, bytearray)) else str(body).encode("utf-8")
    return b"<script" in raw.lower()


def _note_check(store, source, outcome, norm_sha, now, note):
    store.setdefault("observations", []).append({
        "observation_id": f"obs-{source['source_id']}-{len(store.get('observations') or []) + 1}-{norm_sha[:8]}",
        "program_id": source["program_id"],
        "offering_id": source["offering_id"],
        "source_id": source["source_id"],
        "observed_at": now,
        "outcome": outcome,
        "content_sha256": norm_sha,
        "note": note,
    })


def _check_one(store, source, fetcher, snapshots, now):
    fetched = fetcher.fetch(source)
    body = as_bytes(fetched.get("body"))
    kind = fetched.get("kind") or "fetch_failed"
    unsupported_reason = None
    reviewable = ""
    if kind == "ok" and body.lstrip().startswith(b"%PDF"):
        unsupported_reason = "PDF is not read in this version. The bytes were saved. No fact was changed."
        kind = "unsupported"
    elif kind == "ok":
        reviewable = reviewable_text(body)
        if _js_shell(body, reviewable) or not reviewable.strip():
            unsupported_reason = "No readable page text. This is an unsuccessful check, not a cancellation."
            kind = "unsupported"
    elif kind == "missing_page":
        unsupported_reason = "The official page returned 404 or 410. The approved opportunity was not changed."
        kind = "unsupported"
    elif kind == "unexpected_redirect":
        unsupported_reason = "The page redirected off the official host. That destination was not used."
        kind = "unsupported"
    else:
        unsupported_reason = fetched.get("reason") or "The page could not be retrieved. The approved opportunity was not changed."
        kind = "unsupported"

    raw_sha = sha256_bytes(body)
    norm_sha = sha256_text(reviewable)
    snap_id = snapshot_id_for(source["source_id"], "ok" if kind == "ok" else "unsupported", fetched.get("status"), raw_sha or norm_sha)
    name = _program_name(store, source, approved_facts(store, source["offering_id"])[0])
    detail = {
        "source_id": source["source_id"],
        "program_id": source["program_id"],
        "offering_id": source["offering_id"],
        "program_name": name,
        "requested_url": fetched.get("requested_url") or source.get("url"),
        "final_url": fetched.get("final_url") or "",
        "http_status": fetched.get("status"),
        "fetched_at": now,
        "snapshot_id": snap_id,
        "normalized_sha256": norm_sha,
        "raw_sha256": raw_sha,
        "candidate_id": None,
        "queued": False,
        "duplicate_suppressed": False,
        "review_id": None,
        "added_text": "",
        "removed_text": "",
        "note": "",
    }

    if kind != "ok":
        item, created = record_unsupported(
            store, source_id=source["source_id"], program_id=source["program_id"],
            offering_id=source["offering_id"], program_name=name,
            official_url=source.get("url") or "", reason=unsupported_reason, now=now,
            source_authority=source.get("source_authority") or "unknown",
        )
        detail.update(classification="unsupported", review_id=item["review_id"], queued=created,
                      duplicate_suppressed=not created, note=unsupported_reason)
        _note_check(store, source, "unsupported", norm_sha, now, unsupported_reason)
    else:
        prior = snapshots.latest_ok(source["source_id"])
        previous_text = (prior or {}).get("reviewable_text") or ""
        if prior and prior.get("normalized_sha256") == norm_sha:
            detail.update(classification="unchanged", note="Normalized text matches the last check. No new review item.")
            _note_check(store, source, "unchanged", norm_sha, now, detail["note"])
        else:
            item, created = record_text_change(
                store, source_id=source["source_id"], program_id=source["program_id"],
                offering_id=source["offering_id"], program_name=name,
                official_url=fetched.get("final_url") or source.get("url") or "",
                normalized_sha=norm_sha, current_text=reviewable, previous_text=previous_text, now=now,
                source_authority=source.get("source_authority") or "unknown",
            )
            detail.update(
                classification="text_changed", review_id=item["review_id"], queued=created,
                duplicate_suppressed=not created, added_text=item.get("added_text") or "",
                removed_text=item.get("removed_text") or "",
                note="Text changed. A review item lists the added and removed lines. No fact was written.",
            )
            _note_check(store, source, "text_changed", norm_sha, now, detail["note"])

    snapshots.save({
        "snapshot_id": snap_id,
        "source_id": source["source_id"],
        "kind": "ok" if kind == "ok" else "unsupported",
        "retrieved_at": now,
        "requested_url": detail["requested_url"],
        "final_url": detail["final_url"],
        "http_status": detail["http_status"],
        "content_type": fetched.get("content_type") or "",
        "raw_sha256": raw_sha,
        "normalized_sha256": norm_sha,
        "reviewable_text": reviewable if kind == "ok" else "",
        "interpreted": False,
        "body": b"" if kind != "ok" else body,
    })
    return detail


def _render(report):
    counts = report["counts"]
    lines = [
        "Known-source monitor",
        f"dry_run: {report['dry_run']}",
        f"sources attempted: {counts['attempted']}",
        f"unchanged: {counts['unchanged']}",
        f"text changes: {counts['text_changed']}",
        f"new review items: {counts['new_items']}",
        f"duplicate checks: {counts['duplicate_suppressed']}",
        f"unsupported: {counts['unsupported']}",
        "",
    ]
    for item in report["sources"]:
        lines.append(f"--- {item['source_id']}")
        lines.append(f"program: {item.get('program_name')}")
        lines.append(f"classification: {item['classification']}")
        lines.append(f"official_url: {item.get('final_url') or item.get('requested_url')}")
        lines.append(f"detected_at: {item.get('fetched_at')}")
        lines.append(f"review_id: {item.get('review_id')}")
        lines.append(f"new_item: {item.get('queued')}")
        if item.get("added_text"):
            lines.append("added:")
            lines.append(item["added_text"])
        if item.get("removed_text"):
            lines.append("removed:")
            lines.append(item["removed_text"])
        if item.get("note"):
            lines.append(f"note: {item['note']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _counts(details):
    counts = {"attempted": len(details), "unchanged": 0, "text_changed": 0, "new_items": 0, "duplicate_suppressed": 0, "unsupported": 0}
    for item in details:
        kind = item.get("classification")
        if kind in counts:
            counts[kind] += 1
        if item.get("queued"):
            counts["new_items"] += 1
        if item.get("duplicate_suppressed"):
            counts["duplicate_suppressed"] += 1
    return counts


def _persist(state_root, report):
    os.makedirs(state_root, exist_ok=True)
    path = os.path.join(state_root, "checks.json")
    existing = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            existing = json.load(fh)
    existing.extend(report["sources"])
    atomic_write_json(path, existing)
    with open(os.path.join(state_root, "last_report.txt"), "w", encoding="utf-8") as fh:
        fh.write(report["text"])


def run_monitor(store, sources, fetcher, snapshots, *, now=None, dry_run=False, state_root=None):
    """Check known sources. Mutates store unless dry_run is set."""
    if dry_run:
        store = deepcopy(store)
        snapshots = EphemeralSnapshots(snapshots)
        state_root = None
    stamp = _stamp(now)
    details = [_check_one(store, source, fetcher, snapshots, stamp) for source in sources]
    report = {"dry_run": bool(dry_run), "checked_at": stamp, "counts": _counts(details), "sources": details}
    report["text"] = _render(report)
    if state_root and not dry_run:
        _persist(state_root, report)
    return report
