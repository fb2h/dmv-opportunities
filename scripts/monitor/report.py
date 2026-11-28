"""Not used by the monitor. The operator report is built in run.py."""
from __future__ import annotations

COUNT_KEYS = (
    "sources_attempted",
    "successful_fetches",
    "unchanged",
    "formatting_only",
    "material_change_candidates",
    "next_cycle_candidates",
    "pending_update",
    "first_party_cancellations",
    "fetch_failures",
    "missing_pages",
    "duplicate_suppressions",
    "unverified_cancellations",
    "unexpected_redirects",
)


def empty_counts():
    return {key: 0 for key in COUNT_KEYS}


def summarize(details):
    counts = empty_counts()
    counts["sources_attempted"] = len(details)
    for item in details:
        if item.get("fetch_kind") == "ok":
            counts["successful_fetches"] += 1
        classification = item.get("classification")
        if classification in counts and classification not in (
            "material_change_candidates", "next_cycle_candidates", "first_party_cancellations",
            "duplicate_suppressions", "sources_attempted", "successful_fetches",
        ):
            if classification in ("unchanged", "formatting_only", "pending_update"):
                counts[classification] += 1
        if classification == "fetch_failed":
            counts["fetch_failures"] += 1
        if classification == "missing_page":
            counts["missing_pages"] += 1
        if classification == "cancellation_report":
            counts["unverified_cancellations"] += 1
        if item.get("unexpected_redirect"):
            counts["unexpected_redirects"] += 1
        if item.get("queued") and classification == "material_change":
            counts["material_change_candidates"] += 1
        if item.get("queued") and classification == "next_cycle":
            counts["next_cycle_candidates"] += 1
        if item.get("queued") and classification == "first_party_cancellation":
            counts["first_party_cancellations"] += 1
        if item.get("duplicate_suppressed"):
            counts["duplicate_suppressions"] += 1
    return counts


def render(report):
    counts = report.get("counts") or {}
    lines = [
        "Known-source monitor",
        f"dry_run: {bool(report.get('dry_run'))}",
        f"sources attempted: {counts.get('sources_attempted', 0)}",
        f"successful fetches: {counts.get('successful_fetches', 0)}",
        f"unchanged: {counts.get('unchanged', 0)}",
        f"formatting / non-material: {counts.get('formatting_only', 0)}",
        f"material-change candidates: {counts.get('material_change_candidates', 0)}",
        f"next-cycle candidates: {counts.get('next_cycle_candidates', 0)}",
        f"pending / ambiguous: {counts.get('pending_update', 0)}",
        f"first-party cancellations: {counts.get('first_party_cancellations', 0)}",
        f"unverified cancellations: {counts.get('unverified_cancellations', 0)}",
        f"fetch failures: {counts.get('fetch_failures', 0)}",
        f"missing pages: {counts.get('missing_pages', 0)}",
        f"unexpected redirects: {counts.get('unexpected_redirects', 0)}",
        f"duplicate / open-candidate suppressions: {counts.get('duplicate_suppressions', 0)}",
        "",
    ]
    for item in report.get("sources") or []:
        lines.append(f"--- {item.get('source_id')}")
        lines.append(f"classification: {item.get('classification')}")
        lines.append(f"requested_url: {item.get('requested_url')}")
        lines.append(f"final_url: {item.get('final_url')}")
        lines.append(f"http_status: {item.get('http_status')}")
        lines.append(f"snapshot_id: {item.get('snapshot_id')}")
        lines.append(f"candidate_id: {item.get('candidate_id')}")
        lines.append(f"queued: {item.get('queued')}")
        lines.append(f"duplicate_suppressed: {item.get('duplicate_suppressed')}")
        if item.get("url_change_flag"):
            lines.append("url_change_flag: true (source identity unchanged)")
        if item.get("unexpected_redirect"):
            lines.append("unexpected_redirect: destination was not used as evidence")
        if item.get("note"):
            lines.append(f"note: {item.get('note')}")
        evidence = item.get("evidence")
        if evidence:
            lines.append(f"detected_at: {evidence.get('detected_at')}")
            for field in evidence.get("affected_fields") or []:
                lines.append(
                    f"field {field.get('field')}: {field.get('prior_approved_value')!r} -> {field.get('proposed_value')!r}"
                )
            for excerpt in evidence.get("supporting_excerpts") or []:
                lines.append(f"excerpt: {excerpt}")
        if item.get("fact_checked") is False:
            lines.append("fact_checked: false")
        lines.append("")
    export = report.get("unresolved_export")
    if export:
        lines.append(export.rstrip())
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def upsert_unresolved(store, item):
    """Keep one open review item per source and content. Repeats only increment rechecks."""
    items = store.setdefault("unresolved_reviews", [])
    for existing in items:
        if existing.get("review_id") == item["review_id"] and existing.get("status") == "open":
            existing["rechecks"] = int(existing.get("rechecks") or 1) + 1
            existing["last_seen_at"] = item.get("detected_at")
            return existing, False
    item = dict(item)
    item["rechecks"] = 1
    item["status"] = "open"
    items.append(item)
    return item, True


def resolve_unresolved(store, source_id, kind, now):
    resolved = []
    for item in store.get("unresolved_reviews") or []:
        if item.get("source_id") == source_id and item.get("kind") == kind and item.get("status") == "open":
            item["status"] = "resolved"
            item["resolved_at"] = now
            resolved.append(item["review_id"])
    return resolved


def render_unresolved_export(store):
    """Plain-text review list. These rows are not approvable factual revisions."""
    lines = [
        "Unresolved source-change review",
        "These items are not approvable factual revisions.",
        "Turn one into supported structured facts before anyone approves a change.",
        "Do not treat this list as a workbook Decision sheet.",
        "",
    ]
    open_items = [item for item in store.get("unresolved_reviews") or [] if item.get("status") == "open"]
    if not open_items:
        lines.append("No unresolved source changes.")
        return "\n".join(lines) + "\n"
    for item in open_items:
        lines.append(f"Review id: {item.get('review_id')}")
        lines.append(f"Kind: {item.get('kind')}")
        lines.append(f"Source: {item.get('source_id')}")
        lines.append(f"Program: {item.get('program_id')}")
        lines.append(f"Offering: {item.get('offering_id')}")
        lines.append(f"Official URL: {item.get('official_url')}")
        lines.append(f"Snapshot: {item.get('snapshot_id')}")
        lines.append(f"Detected: {item.get('detected_at')}")
        lines.append(f"Times seen: {item.get('rechecks')}")
        lines.append(f"Why it is unresolved: {item.get('note')}")
        if item.get("excerpt"):
            lines.append(f"Excerpt: {item.get('excerpt')}")
        lines.append("Status: open. Approving this item does nothing; it is not a candidate revision.")
        lines.append("")
    return "\n".join(lines)
