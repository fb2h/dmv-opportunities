"""Review workbook export/import.

Each row is one candidate offering revision. Ryan may edit Decision and
Review notes only. Empty decision is not approval. Edited fact cells are
ignored. The importer never replaces the master with the workbook.
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy

from . import DIRECTORY_SCHOOL_YEAR
from .facts import format_material_facts, material_fingerprint
from .store import (
    add_revision,
    approved_facts,
    assign_membership,
    load_notes,
    save_notes,
    set_approved,
    utcnow,
    validate_store,
)
from .source_review import (
    CORRECTION_HEADERS,
    SOURCE_HEADERS,
    apply_correction_rows,
    apply_source_rows,
    correction_rows,
    mark_source_review_approved,
    source_rows,
)
from .xlsxutil import read_xlsx, write_xlsx

HEADERS = [
    "program_name",
    "organization",
    "cycle_label",
    "opportunity_type",
    "application_status",
    "deadline",
    "activity_start",
    "activity_end",
    "grades",
    "age",
    "pay",
    "fee",
    "city",
    "state",
    "mode",
    "summary",
    "official_url",
    "changes",
    "conflict",
    "why_review",
    "Decision",
    "Review notes",
    "candidate_id",
    "program_id",
    "offering_id",
    "official_links",
    "excerpts",
    "old_material_facts",
    "proposed_material_facts",
    "proposed_record_version",
    "approved_baseline_record_version",
    "candidate_fingerprint",
    "approved_baseline_fingerprint",
    "store_seq",
    "export_row_sha256",
]

EDITABLE = {"Decision", "Review notes"}
DECISIONS = {"approve", "reject", "hold"}


def _row_integrity(row):
    payload = {k: row.get(k, "") for k in HEADERS if k not in EDITABLE and k != "export_row_sha256"}
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def export_workbook(store, path=None):
    outstanding = sorted(store["candidates"].values(), key=lambda c: c["candidate_id"])
    outstanding = [c for c in outstanding if c.get("status") in ("pending", "held")]
    rows = [HEADERS]
    for cand in outstanding:
        pid = cand["program_id"]
        oid = cand["offering_id"]
        proposed = None
        for rev in store["revisions"]:
            if rev.get("revision_id") == cand.get("proposed_revision_id"):
                proposed = rev
                break
        if not proposed:
            continue
        proposed_program = proposed["record"]["program"]
        proposed_offering = proposed["record"]["offering"]
        old_program, old_offering = approved_facts(store, cand.get("source_offering_id") or oid)
        if old_program is None:
            old_program, old_offering = approved_facts(store, oid)
        old_text = format_material_facts(old_program, old_offering) if old_program else "(no approved version)"
        why = {
            "material_change": "Material facts differ from the approved revision.",
            "next_cycle": "A new cycle was announced. The previous cycle must stay intact.",
            "new_assignment": "Proposed directory-year membership needs review.",
            "first_party_cancellation": "A first-party official source, with an official link and supporting excerpt, reports this offering was cancelled. Approval updates lifecycle to cancelled; directory membership remains.",
            "other": "Review required.",
        }.get(cand.get("review_reason"), cand.get("review_reason") or "Review required.")
        if cand.get("status") == "held":
            why = "Previously held. " + why
        if cand.get("monitor_conflict"):
            why = "Official sources conflict; do not treat either statement as the only one. " + why
        plain = _plain(proposed_program, proposed_offering)
        previous = _plain(old_program, old_offering) if old_program else {}
        conflict = _conflict_text(store, pid, oid)
        if conflict:
            why = "Conflict needs review. " + why
        rec = {
            "candidate_id": cand["candidate_id"],
            "program_id": pid,
            "offering_id": oid,
            "program_name": plain.get("program_name") or "",
            "organization": plain.get("organization") or "",
            "cycle_label": plain.get("cycle_label") or "",
            "opportunity_type": plain.get("opportunity_type") or "",
            "application_status": plain.get("application_status") or "",
            "deadline": plain.get("deadline") or "",
            "activity_start": plain.get("activity_start") or "",
            "activity_end": plain.get("activity_end") or "",
            "grades": plain.get("grades") or "",
            "age": plain.get("age") or "",
            "pay": plain.get("pay") or "",
            "fee": plain.get("fee") or "",
            "city": plain.get("city") or "",
            "state": plain.get("state") or "",
            "mode": plain.get("mode") or "",
            "summary": plain.get("summary") or "",
            "official_url": plain.get("official_url") or "",
            "changes": _changes(previous, plain),
            "conflict": conflict,
            "why_review": why,
            "official_links": "\n".join(cand.get("official_links") or []),
            "excerpts": "\n".join(cand.get("excerpts") or []),
            "old_material_facts": old_text,
            "proposed_material_facts": format_material_facts(proposed_program, proposed_offering),
            "proposed_record_version": str(cand.get("proposed_record_version") or ""),
            "approved_baseline_record_version": "" if cand.get("approved_baseline_record_version") is None else str(cand["approved_baseline_record_version"]),
            "candidate_fingerprint": cand.get("material_facts_fingerprint") or "",
            "approved_baseline_fingerprint": cand.get("approved_baseline_fingerprint") or "",
            "store_seq": str(cand.get("store_seq_at_create") if cand.get("store_seq_at_create") is not None else 0),
            "Decision": "",
            "Review notes": "",
        }
        rec["export_row_sha256"] = _row_integrity(rec)
        rows.append([rec.get(h, "") for h in HEADERS])

    instructions = [
        ["Review sheet"],
        ["Read the columns from Program name through Review notes."],
        ["Decision values: Approve, Reject, Hold. An empty Decision is not approval."],
        ["Do not edit the fact columns on this sheet. A changed fact belongs on Corrections."],
        ["Columns after Review notes are technical. Leave them unchanged. A mismatched fingerprint is rejected."],
        ["A conflict note means Excel and GitHub disagreed. It does not verify either value."],
        ["Corrections sheet"],
        ["The current columns show the stored fact. Type a replacement only where it is wrong."],
        ["A blank correction leaves that fact unchanged."],
        ["Type unknown, remove, or clear to remove that fact where the system supports it."],
        ["A correction creates a new candidate. It does not approve it. Download again and approve that new row."],
        ["Enter a corrected city and its state together."],
        ["Source changes sheet"],
        ["Use it when a monitored page changed. Actions: No material change; Update existing opportunity; Add new annual cycle or opportunity; Hold; Report or replace unusable source."],
        ["An update creates a candidate. It is not approved until the Review sheet says Approve."],
        ["If the page changes after you download this file, that row is stale and creates no candidate."],
    ]
    source = [SOURCE_HEADERS]
    for rec in source_rows(store):
        source.append([rec.get(header, "") for header in SOURCE_HEADERS])
    corrections = [CORRECTION_HEADERS]
    for rec in correction_rows(store):
        corrections.append([rec.get(header, "") for header in CORRECTION_HEADERS])
    conflicts = [[
        "program_id", "program_name", "offering_id", "field", "excel_value", "github_value",
        "source", "evidence", "candidate_id", "resolution",
    ]]
    for item in store.get("conflicts") or []:
        conflicts.append([
            item.get("program_id") or "",
            (store.get("programs") or {}).get(item.get("program_id") or {}, {}).get("name") or "",
            item.get("offering_id") or "",
            item.get("field") or "",
            item.get("excel") or "",
            item.get("github") or "",
            _conflict_source(store, item.get("program_id")),
            _conflict_evidence(store, item.get("program_id")),
            _conflict_candidate(store, item.get("program_id"), item.get("offering_id")),
            "unresolved",
        ])
    data = write_xlsx([
        ("Review", rows),
        ("Source changes", source),
        ("Corrections", corrections),
        ("Conflicts", conflicts),
        ("Instructions", instructions),
    ], path=path)
    return data, len(rows) - 1


def _plain(program, offering):
    if not program:
        return {}
    offering = offering or {}
    loc = (offering.get("loc") or [{}])[0]
    deadlines = (offering.get("app") or {}).get("deadlines") or []
    sched = offering.get("sched") or {}
    grades = (offering.get("grades") or {}).get("values") or []
    age = offering.get("age") or {}
    age_text = ""
    if age.get("min") or age.get("max"):
        age_text = f"{age.get('min') or ''}-{age.get('max') or ''}".strip("-")
    elif age.get("raw"):
        age_text = age.get("raw")
    return {
        "program_name": program.get("name") or "",
        "organization": program.get("org") or "",
        "cycle_label": offering.get("cycle_label") or "",
        "opportunity_type": ", ".join(offering.get("types") or []),
        "application_status": (offering.get("app") or {}).get("status") or "",
        "deadline": (deadlines[0].get("date") or deadlines[0].get("raw") or "") if deadlines else "",
        "activity_start": (sched.get("start") or {}).get("date") or sched.get("start_raw") or "",
        "activity_end": (sched.get("end") or {}).get("date") or sched.get("end_raw") or "",
        "grades": ", ".join(grades),
        "age": age_text,
        "pay": _money(offering.get("comp"), "Unpaid"),
        "fee": _money(offering.get("fee"), "No fee"),
        "city": loc.get("city") or "",
        "state": loc.get("state") or "",
        "mode": offering.get("mode") or "",
        "summary": offering.get("summary") or "",
        "official_url": program.get("program_url") or "",
    }


def _money(block, none_label):
    block = block or {}
    if block.get("status") == "none":
        return none_label
    if block.get("status") in ("unknown", "not_mentioned", None, ""):
        return "Not stated" if block.get("status") != "unknown" else "Unknown"
    items = block.get("items") or []
    if items:
        raw = items[0].get("raw")
        if raw:
            return raw
        if items[0].get("min") is not None:
            return str(items[0].get("min"))
    return block.get("raw") or block.get("status") or ""


def _changes(old, new):
    if not old:
        return "No approved version yet. The columns show the stored facts."
    lines = []
    for key in ("deadline", "activity_start", "activity_end", "grades", "pay", "fee", "city", "state", "mode", "summary"):
        if (old.get(key) or "") != (new.get(key) or ""):
            lines.append(f"{key}: {old.get(key) or 'blank'} → {new.get(key) or 'blank'}")
    return "\n".join(lines)


def _conflict_text(store, program_id, offering_id):
    fields = []
    for item in store.get("conflicts") or []:
        if item.get("program_id") != program_id:
            continue
        if item.get("offering_id") and item.get("offering_id") != offering_id:
            continue
        fields.append(item.get("field") or "field")
    if not fields:
        return ""
    return "Excel and GitHub differ: " + ", ".join(fields)


def _conflict_source(store, program_id):
    program = (store.get("programs") or {}).get(program_id) or {}
    urls = [src.get("url") for src in program.get("sources") or [] if src.get("url")]
    return urls[0] if urls else program.get("program_url") or ""


def _conflict_evidence(store, program_id):
    saved = ((store.get("private_unmapped") or {}).get(program_id) or {}).get("evidence") or []
    if not saved:
        return ""
    quote = (saved[0] or {}).get("quote") or ""
    return quote[:180]


def _conflict_candidate(store, program_id, offering_id):
    for cand in (store.get("candidates") or {}).values():
        if cand.get("program_id") == program_id and (not offering_id or cand.get("offering_id") == offering_id):
            if cand.get("status") in ("pending", "held"):
                return cand.get("candidate_id") or ""
    return ""


def _norm_decision(value):
    text = (value or "").strip().lower()
    if not text:
        return ""
    return text


def import_workbook(store, data, notes=None, now=None, assign_directory_year=True):
    """Apply decisions about known store versions. Returns (store, notes, results)."""
    now = now or utcnow()
    notes = notes or {"by_candidate_id": {}}
    sheets = read_xlsx(data)
    records = sheets.get("Review") or []
    seen = {}
    working = store
    correction_results, corrected = apply_correction_rows(working, sheets.get("Corrections") or [], now)
    results = list(correction_results)
    results.extend(apply_source_rows(working, sheets.get("Source changes") or [], now))

    for idx, rec in enumerate(records, start=2):
        cid = (rec.get("candidate_id") or "").strip()
        if cid and cid in seen:
            results.append({
                "row": idx,
                "candidate_id": cid,
                "status": "error",
                "reason": "competing rows for the same candidate in one workbook",
            })
            continue
        if cid:
            seen[cid] = True
        if cid and cid in corrected:
            results.append({
                "row": idx,
                "candidate_id": cid,
                "status": "not_approved",
                "reason": "a factual correction created a new candidate. That revision is not approved. Download the workbook and approve the new row.",
            })
            continue
        result = _apply_row(working, rec, row_number=idx, now=now, assign_directory_year=assign_directory_year)
        if rec.get("Review notes") and cid and result["status"] in ("accepted", "held", "rejected", "already_applied", "no_decision"):
            notes.setdefault("by_candidate_id", {})[cid] = rec.get("Review notes")
        results.append(result)

    errors = validate_store(working)
    if errors:
        raise ValueError("store invalid after import: " + "; ".join(errors))
    working["publication"]["decision_saved_at"] = now
    return working, notes, results


def _apply_row(store, rec, row_number, now, assign_directory_year):
    cid = (rec.get("candidate_id") or "").strip()
    decision = _norm_decision(rec.get("Decision"))
    base = {"row": row_number, "candidate_id": cid, "decision": decision or None}

    if not cid:
        return {**base, "status": "error", "reason": "missing candidate_id"}
    cand = store["candidates"].get(cid)
    if not cand:
        return {**base, "status": "error", "reason": "unknown candidate_id; workbook cannot create master records"}

    fact_cells_edited = False
    expected_sha = (rec.get("export_row_sha256") or "").strip()
    if expected_sha and expected_sha != _row_integrity(rec):
        fact_cells_edited = True

    if not decision:
        return {**base, "status": "no_decision", "reason": "empty Decision is not approval", "fact_cells_edited_ignored": fact_cells_edited}

    if decision not in DECISIONS:
        return {**base, "status": "error", "reason": f"invalid Decision {rec.get('Decision')!r}"}

    if (rec.get("program_id") or "").strip() and rec.get("program_id").strip() != cand["program_id"]:
        return {**base, "status": "error", "reason": "program_id does not match the known candidate"}
    if (rec.get("offering_id") or "").strip() and rec.get("offering_id").strip() != cand["offering_id"]:
        return {**base, "status": "error", "reason": "offering_id does not match the known candidate"}

    if cand.get("status") == "approved" and cand.get("material_facts_fingerprint") == (rec.get("candidate_fingerprint") or cand.get("material_facts_fingerprint")):
        if decision == "approve":
            return {**base, "status": "already_applied", "reason": "candidate already approved; idempotent re-upload", "fact_cells_edited_ignored": fact_cells_edited}
    if cand.get("status") == "rejected" and decision == "reject":
        return {**base, "status": "already_applied", "reason": "candidate already rejected; idempotent re-upload", "fact_cells_edited_ignored": fact_cells_edited}
    if cand.get("status") == "held" and decision == "hold":
        return {**base, "status": "already_applied", "reason": "candidate already held; idempotent re-upload", "fact_cells_edited_ignored": fact_cells_edited}

    if cand.get("status") == "superseded":
        return {
            **base,
            "status": "stale",
            "reason": "stale review row: a later source change superseded this candidate. It was not approved.",
        }
    if cand.get("status") not in ("pending", "held"):
        return {**base, "status": "stale", "reason": f"candidate is {cand.get('status')}, not outstanding"}

    if rec.get("candidate_fingerprint") and rec.get("candidate_fingerprint") != cand.get("material_facts_fingerprint"):
        return {**base, "status": "stale", "reason": "candidate fingerprint does not match the current proposed revision"}
    if str(rec.get("proposed_record_version") or "") and str(rec.get("proposed_record_version")) != str(cand.get("proposed_record_version")):
        return {**base, "status": "stale", "reason": "proposed_record_version does not match the current candidate"}

    oid = cand["offering_id"]
    source_oid = cand.get("source_offering_id") or oid
    if cand.get("review_reason") != "next_cycle":
        current = store["approved"].get(source_oid)
        live_seq = int((store["locks"].get(source_oid) or {}).get("store_seq") or 0)
        created_seq = int(cand.get("store_seq_at_create") or 0)
        if current and cand.get("approved_baseline_fingerprint") and current.get("facts_fingerprint") != cand.get("approved_baseline_fingerprint"):
            return {**base, "status": "error", "reason": "competing baseline: approved facts changed since this candidate was created"}
        if rec.get("approved_baseline_fingerprint") and current and rec.get("approved_baseline_fingerprint") != current.get("facts_fingerprint"):
            return {**base, "status": "error", "reason": "competing baseline: workbook baseline does not match the live approved revision"}
        if current and created_seq != live_seq:
            return {**base, "status": "error", "reason": "concurrent same-record change detected (store_seq)"}

    proposed = None
    for rev in store["revisions"]:
        if rev.get("revision_id") == cand.get("proposed_revision_id"):
            proposed = rev
            break
    if not proposed:
        return {**base, "status": "error", "reason": "proposed revision missing from the store"}

    snapshot = deepcopy(store)
    try:
        if decision == "hold":
            cand["status"] = "held"
            cand["decided_at"] = now
            return {**base, "status": "held", "reason": "held; existing approved version intact", "fact_cells_edited_ignored": fact_cells_edited}
        if decision == "reject":
            cand["status"] = "rejected"
            cand["decided_at"] = now
            return {**base, "status": "rejected", "reason": "rejected; existing approved version intact", "fact_cells_edited_ignored": fact_cells_edited}

        # Approve the exact proposed revision already in the store — never workbook facts.
        program = proposed["record"]["program"]
        offering = proposed["record"]["offering"]
        live_fp = material_fingerprint(program, offering)
        if live_fp != cand.get("material_facts_fingerprint"):
            raise ValueError("store candidate fingerprint drifted from its proposed revision")
        approved_rev = add_revision(
            store,
            entity_id=oid,
            record_version=cand["proposed_record_version"],
            actor_kind="human",
            change_reason=f"approved {cid}",
            program=program,
            offering=offering,
            role="approved",
            when=now,
        )
        set_approved(store, oid, approved_rev, when=now)
        # Approval never auto-removes directory membership, including when the
        # approved factual revision is a first-party confirmed cancellation.
        if oid in store.get("memberships", {}):
            assign_membership(store, oid, store["memberships"][oid]["school_year"], when=now, candidate_id=cid)
        elif cand.get("review_reason") == "first_party_cancellation":
            pass
        elif assign_directory_year and cand.get("review_reason") in ("next_cycle", "new_assignment"):
            # Approving a reviewed next-cycle or explicit-assignment candidate is the membership decision.
            assign_membership(store, oid, DIRECTORY_SCHOOL_YEAR, when=now, candidate_id=cid)
        cand["status"] = "approved"
        cand["decided_at"] = now
        cand["approved_revision_id"] = approved_rev["revision_id"]
        mark_source_review_approved(store, cid, now)
        return {
            **base,
            "status": "accepted",
            "reason": "approved exact stored revision",
            "approved_revision_id": approved_rev["revision_id"],
            "approved_fingerprint": live_fp,
            "fact_cells_edited_ignored": fact_cells_edited,
        }
    except Exception as exc:
        store.clear()
        store.update(snapshot)
        return {**base, "status": "error", "reason": f"row rolled back: {exc}"}


def rewrite_review_rows(records):
    rows = [HEADERS]
    for rec in records:
        rows.append([rec.get(h, "") for h in HEADERS])
    return write_xlsx([("Review", rows), ("Instructions", [["Review instructions"]])] )


def set_source_fields(data, updates):
    """Fill Action and fact cells on the Source changes sheet. Used by tests and the demo."""
    sheets = read_xlsx(data)
    review = sheets.get("Review") or []
    source = sheets.get("Source changes") or []
    for rec in source:
        review_id = (rec.get("review_id") or "").strip()
        if review_id in updates:
            rec.update(updates[review_id])
    review_rows = [HEADERS] + [[rec.get(header, "") for header in HEADERS] for rec in review]
    source_rows_out = [SOURCE_HEADERS] + [[rec.get(header, "") for header in SOURCE_HEADERS] for rec in source]
    instructions = [
        ["Review instructions"],
        ["Source changes: fill Action and only the facts the source supports."],
        ["Review: Approve, Reject, or Hold. An empty Decision is not approval."],
    ]
    return write_xlsx([
        ("Review", review_rows),
        ("Source changes", source_rows_out),
        ("Instructions", instructions),
    ])


def set_decisions(data, decisions):
    """Set Decision / Review notes by candidate_id. Used by tests and the demo."""
    sheets = read_xlsx(data)
    records = sheets.get("Review") or []
    for rec in records:
        cid = (rec.get("candidate_id") or "").strip()
        if cid in decisions:
            rec["Decision"] = decisions[cid].get("Decision", rec.get("Decision", ""))
            rec["Review notes"] = decisions[cid].get("Review notes", rec.get("Review notes", ""))
    return rewrite_review_rows(records)


def persist_notes_only(workspace, notes):
    save_notes(workspace, notes)


def summarize_results(results):
    counts = {}
    for item in results:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return counts
