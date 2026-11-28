"""Run one known-source check and stage the result through Round 1.

Monitoring records a snapshot and, when the source supports a structured
change, a review candidate. It does not approve, unpublish, or edit the
approved revision.
"""
from __future__ import annotations

import json
import os
from copy import deepcopy
from datetime import datetime, timezone

from review.facts import material_fingerprint
from review.stage import stage_observation
from review.store import approved_facts, atomic_write_json, bump_lock, utcnow

from .normalize import as_bytes, reviewable_text, sha256_bytes, sha256_text
from .propose import (
    apply_material_changes,
    approved_offerings_for_cycle,
    assess,
    build_next_offering,
    next_offering_id,
    stable_program,
    unstated_cycle_fields,
)
from .report import render, render_unresolved_export, resolve_unresolved, summarize, upsert_unresolved
from .snapshots import EphemeralSnapshots, snapshot_id_for


def _stamp(now):
    if now is None:
        return utcnow()
    if isinstance(now, datetime):
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return str(now)


def _js_shell(body, reviewable):
    if reviewable.strip():
        return False
    raw = body.lower() if isinstance(body, (bytes, bytearray)) else str(body).lower().encode("utf-8")
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return b"<script" in raw


def _supersede(store, *, target_oid, source_oid, source_id, classification, fingerprint, now):
    """Supersede an older proposal from this same source only.

    A later check from a different official source must not invalidate a
    candidate just because it was processed afterward.
    """
    superseded = []
    for cand in store.get("candidates", {}).values():
        if cand.get("status") not in ("pending", "held"):
            continue
        origin = cand.get("monitor_source_id")
        if origin and origin != source_id:
            continue
        same_target = cand.get("offering_id") == target_oid
        same_next = (
            classification == "next_cycle"
            and cand.get("review_reason") == "next_cycle"
            and cand.get("source_offering_id") == source_oid
            and (not origin or origin == source_id)
        )
        if not same_target and not same_next:
            continue
        if cand.get("material_facts_fingerprint") == fingerprint:
            continue
        cand["status"] = "superseded"
        cand["superseded_at"] = now
        notes = list(cand.get("monitor_notes") or [])
        notes.append(
            "A later check of the same source recorded a different fact. "
            "This candidate's proposed facts were not changed."
        )
        cand["monitor_notes"] = notes
        superseded.append(cand["candidate_id"])
    return superseded


def _changed_fields(candidate):
    fields = []
    for row in (candidate.get("monitor_evidence") or {}).get("affected_fields") or []:
        field = row.get("field")
        if field and field not in fields:
            fields.append(field)
    return fields


def _explicitly_restates_approved(extracted, offering, fields):
    """True only when every changed field is stated again as the approved value.

    Silence is not a contradiction. A page that omits the proposed fact does
    not restore the approved value.
    """
    from .propose import approved_deadline, approved_grades, approved_pay
    if not extracted or not offering or not fields:
        return False
    for field in fields:
        if field == "app.deadlines":
            if not extracted.deadline or extracted.deadline != approved_deadline(offering):
                return False
        elif field == "comp":
            pay_min, pay_status = approved_pay(offering)
            if extracted.pay_min is not None:
                if pay_min is None or abs(float(pay_min) - float(extracted.pay_min)) > 0.001:
                    return False
            elif extracted.pay_unpaid:
                if pay_status != "none":
                    return False
            else:
                return False
        elif field == "grades":
            if not extracted.grades or extracted.grades != approved_grades(offering):
                return False
        else:
            return False
    return True


def _contradict_restored(store, source_id, offering_id, approved_offering, extracted, now, source_authority):
    """Block approval only when this same first-party source explicitly restores the approved fact."""
    contradicted = []
    if source_authority != "first_party":
        return contradicted
    for cand in store.get("candidates", {}).values():
        if cand.get("status") not in ("pending", "held"):
            continue
        if cand.get("monitor_source_id") != source_id:
            continue
        if cand.get("offering_id") != offering_id and cand.get("source_offering_id") != offering_id:
            continue
        if not _explicitly_restates_approved(extracted, approved_offering, _changed_fields(cand)):
            continue
        cand["status"] = "contradicted"
        cand["contradicted_at"] = now
        notes = list(cand.get("monitor_notes") or [])
        notes.append(
            "A later check of the same source matches the approved revision again. "
            "This candidate can no longer be approved. The approved revision was not changed."
        )
        cand["monitor_notes"] = notes
        contradicted.append(cand["candidate_id"])
    return contradicted


def _other_source_conflicts(store, target_oid, source_id, fingerprint):
    conflicts = []
    for cand in store.get("candidates", {}).values():
        if cand.get("status") not in ("pending", "held"):
            continue
        if cand.get("offering_id") != target_oid:
            continue
        origin = cand.get("monitor_source_id")
        if not origin or origin == source_id:
            continue
        if cand.get("material_facts_fingerprint") != fingerprint:
            conflicts.append(cand)
    return conflicts


def _annotate_observation(store, observation_id, extra):
    for rec in reversed(store.get("observations") or []):
        if rec.get("observation_id") == observation_id:
            rec.update(extra)
            return rec
    return None


def _attach_evidence(store, candidate_id, evidence, now):
    cand = store.get("candidates", {}).get(candidate_id)
    if not cand:
        return
    if "monitor_source_id" not in cand:
        cand["monitor_source_id"] = evidence.get("source_id")
    if "monitor_evidence" not in cand:
        cand["monitor_evidence"] = evidence
    else:
        cand.setdefault("monitor_rechecks", []).append(now)


def _evidence(source, *, final_url, snapshot_id, now, classification, excerpts, changes, extracted, approved_offering, proposed_offering):
    fields = []
    if classification == "material_change":
        fields = [change.as_dict() for change in changes]
    elif classification == "next_cycle":
        fields.append({
            "field": "cycle_label",
            "prior_approved_value": (approved_offering or {}).get("cycle_label"),
            "proposed_value": extracted.cycle_label if extracted else None,
            "excerpt": extracted.cycle_excerpt if extracted else None,
        })
        if extracted and extracted.deadline:
            fields.append({
                "field": "app.deadlines",
                "prior_approved_value": None,
                "proposed_value": extracted.deadline,
                "excerpt": extracted.deadline_excerpt,
                "note": "stated on the new-cycle source; other cycle-dependent facts were not copied",
            })
        fields.extend(unstated_cycle_fields(approved_offering, proposed_offering or {}))
    elif classification == "first_party_cancellation":
        fields.append({
            "field": "reported_lifecycle",
            "prior_approved_value": (approved_offering or {}).get("reported_lifecycle"),
            "proposed_value": "cancelled",
            "excerpt": excerpts[0] if excerpts else None,
        })
    return {
        "source_id": source["source_id"],
        "official_url": final_url,
        "snapshot_id": snapshot_id,
        "supporting_excerpts": list(excerpts or []),
        "affected_fields": fields,
        "detected_at": now,
        "monitored_offering_id": source["offering_id"],
    }


def _persist_state(state_root, report):
    os.makedirs(state_root, exist_ok=True)
    checks_path = os.path.join(state_root, "checks.json")
    existing = []
    if os.path.exists(checks_path):
        with open(checks_path, encoding="utf-8") as fh:
            existing = json.load(fh)
    existing.extend(report.get("sources") or [])
    atomic_write_json(checks_path, existing)
    atomic_write_json(os.path.join(state_root, "last_report.json"), {
        "counts": report.get("counts"),
        "dry_run": report.get("dry_run"),
        "source_ids": [item.get("source_id") for item in report.get("sources") or []],
    })
    with open(os.path.join(state_root, "last_report.txt"), "w", encoding="utf-8") as fh:
        fh.write(report.get("text") or "")
    with open(os.path.join(state_root, "unresolved-review.txt"), "w", encoding="utf-8") as fh:
        fh.write(report.get("unresolved_export") or "")


def run_monitor(store, sources, fetcher, snapshots, *, now=None, dry_run=False, state_root=None):
    """Check each known source once. Mutates `store` unless dry_run is set."""
    if dry_run:
        store = deepcopy(store)
        snapshots = EphemeralSnapshots(snapshots)
        state_root = None
    stamp = _stamp(now)
    details = []
    for source in sources:
        details.append(_check_one(store, source, fetcher, snapshots, stamp))
    report = {
        "dry_run": bool(dry_run),
        "checked_at": stamp,
        "counts": summarize(details),
        "sources": details,
        "unresolved_export": render_unresolved_export(store),
    }
    report["text"] = render(report)
    if state_root and not dry_run:
        _persist_state(state_root, report)
    return report


def _check_one(store, source, fetcher, snapshots, now):
    fetched = fetcher.fetch(source)
    body = as_bytes(fetched.get("body"))
    raw_sha = sha256_bytes(body)
    reviewable = ""
    if fetched.get("kind") == "ok" and body.lstrip().startswith(b"%PDF"):
        fetched = dict(fetched)
        fetched["kind"] = "fetch_failed"
        fetched["ok"] = False
        fetched["error"] = "unsupported_pdf"
        fetched["reason"] = "binary PDF was snapshotted without text extraction; not a cancellation or a fact change"
        body = as_bytes(fetched.get("body"))
    elif fetched.get("kind") == "ok":
        reviewable = reviewable_text(body)
        if _js_shell(body, reviewable) or not reviewable.strip():
            fetched = dict(fetched)
            fetched["kind"] = "fetch_failed"
            fetched["ok"] = False
            fetched["error"] = "javascript_only" if b"<script" in body.lower() else "empty_body"
            fetched["reason"] = "page had no reviewable text; treated as a fetch failure, not a disappearance"
            reviewable = ""

    norm_sha = sha256_text(reviewable)
    snap_id = snapshot_id_for(source["source_id"], fetched.get("kind") or "fetch_failed", fetched.get("status"), raw_sha)
    prior_obs = [item for item in store.get("observations") or [] if item.get("source_id") == source["source_id"]]
    seq = len(prior_obs) + 1
    observation_id = f"obs-{source['source_id']}-{seq}-{raw_sha[:8]}"
    detail = {
        "check_id": f"check-{source['source_id']}-{seq}",
        "source_id": source["source_id"],
        "program_id": source["program_id"],
        "offering_id": source["offering_id"],
        "requested_url": fetched.get("requested_url") or source.get("url"),
        "final_url": fetched.get("final_url") or "",
        "http_status": fetched.get("status"),
        "content_type": fetched.get("content_type") or "",
        "fetched_at": now,
        "etag": fetched.get("etag"),
        "last_modified": fetched.get("last_modified"),
        "raw_sha256": raw_sha,
        "normalized_sha256": norm_sha,
        "snapshot_id": snap_id,
        "user_agent": fetched.get("user_agent"),
        "redirect_chain": list(fetched.get("redirect_chain") or []),
        "url_change_flag": False,
        "unexpected_redirect": fetched.get("kind") == "unexpected_redirect",
        "fetch_kind": fetched.get("kind"),
        "candidate_id": None,
        "queued": False,
        "duplicate_suppressed": False,
        "superseded_candidate_ids": [],
        "note": fetched.get("reason") or "",
        "evidence": None,
    }

    approved_program, approved_offering = approved_facts(store, source["offering_id"])
    comparison_program, comparison_offering = approved_program, approved_offering
    comparison_oid = source["offering_id"]
    field_excerpts = {}
    classification = None
    excerpts = []
    changes = []
    proposed_program = None
    proposed_offering = None
    proposed_oid = None
    extracted = None
    stage_outcome = None

    if fetched.get("kind") == "missing_page":
        classification = "missing_page"
        stage_outcome = "missing_page"
        detail["note"] = "HTTP missing page recorded; not treated as a cancellation or a removal"
    elif fetched.get("kind") == "unexpected_redirect":
        classification = "pending_update"
        stage_outcome = "pending_update"
        detail["note"] = fetched.get("reason") or "unexpected redirect"
    elif fetched.get("kind") != "ok":
        classification = "fetch_failed"
        stage_outcome = "fetch_failed"
        detail["note"] = fetched.get("reason") or "fetch failed"
    else:
        prior = snapshots.latest_ok(source["source_id"])
        raw_changed = bool(prior and prior.get("raw_sha256") != raw_sha)
        normalized_changed = bool(prior and prior.get("normalized_sha256") != norm_sha)
        first_run = prior is None
        from .extract import extract
        program_name = (approved_program or {}).get("name")
        extracted = extract(reviewable, program_name=program_name)
        if extracted.cycle_label and extracted.cycle_announced:
            matches = approved_offerings_for_cycle(store, source["program_id"], extracted.cycle_label)
            if len(matches) > 1:
                extracted.ambiguous = True
                extracted.ambiguity_reasons.append(
                    "more than one approved offering already uses this cycle; not choosing one"
                )
            elif len(matches) == 1:
                comparison_oid, comparison_program, comparison_offering = matches[0]
        decision = assess(
            comparison_offering, extracted,
            raw_changed=raw_changed, normalized_changed=normalized_changed, first_run=first_run,
            current_text=reviewable, prior_text=(prior or {}).get("reviewable_text") or "",
            program_name=(comparison_program or approved_program or {}).get("name") or "",
        )
        classification = decision["classification"]
        excerpts = list(decision["excerpts"])
        changes = list(decision["changes"])
        detail["note"] = decision["note"]
        if fetched.get("final_url") and fetched.get("final_url") != source.get("url"):
            detail["url_change_flag"] = True
            detail["note"] = (detail["note"] + "; " if detail["note"] else "") + (
                "final URL differs from the recorded source URL; source identity was not changed"
            )
        authority = source.get("source_authority") or "unknown"
        if classification == "first_party_cancellation" and authority != "first_party":
            classification = "cancellation_report"
            stage_outcome = "cancellation_report"
            changes = []
            detail["note"] = "cancellation was not from a first-party source; observation only"
        elif classification in ("material_change", "next_cycle") and authority != "first_party":
            classification = "pending_update"
            stage_outcome = "pending_update"
            changes = []
            detail["note"] = "source is not first-party; change was not staged as a factual candidate"
        elif classification == "first_party_cancellation" and not (excerpts and fetched.get("final_url")):
            classification = "cancellation_report"
            stage_outcome = "cancellation_report"
            detail["note"] = "cancellation was missing an official link or excerpt"
        elif classification == "material_change":
            proposed_program, proposed_offering = apply_material_changes(
                comparison_program, comparison_offering, changes, extracted,
            )
        elif classification == "next_cycle":
            proposed_oid = next_offering_id(source["program_id"], extracted.cycle_label)
            proposed_program = stable_program(comparison_program or approved_program or store.get("programs", {}).get(source["program_id"]) or {"pid": source["program_id"]})
            proposed_offering, field_excerpts = build_next_offering(extracted, proposed_oid)
            detail["field_excerpts"] = field_excerpts
        elif classification in ("unchanged", "formatting_only"):
            stage_outcome = classification
            if comparison_program is not None:
                proposed_program = deepcopy(comparison_program)
                proposed_offering = deepcopy(comparison_offering)
        else:
            stage_outcome = classification

    fingerprint = None
    target_oid = proposed_oid or source["offering_id"]
    if classification == "material_change" and proposed_program is not None:
        fingerprint = material_fingerprint(proposed_program, proposed_offering)
        target_oid = comparison_oid
    elif classification == "next_cycle" and proposed_program is not None:
        fingerprint = material_fingerprint(proposed_program, proposed_offering)
        target_oid = proposed_oid
    elif classification == "first_party_cancellation" and comparison_program is not None and comparison_offering is not None:
        preview = deepcopy(comparison_offering)
        preview["reported_lifecycle"] = "cancelled"
        proposed_program = deepcopy(comparison_program)
        proposed_offering = preview
        fingerprint = material_fingerprint(proposed_program, proposed_offering)
        target_oid = comparison_oid

    if fingerprint and classification in ("material_change", "next_cycle", "first_party_cancellation"):
        conflicts = _other_source_conflicts(store, target_oid, source["source_id"], fingerprint)
        if conflicts:
            detail["conflict_with"] = [cand["candidate_id"] for cand in conflicts]
            detail["note"] = (detail["note"] + "; " if detail["note"] else "") + (
                "another official source has a different open proposal; neither candidate was invalidated for processing order"
            )
        superseded = _supersede(
            store, target_oid=target_oid, source_oid=source["offering_id"],
            source_id=source["source_id"], classification=classification,
            fingerprint=fingerprint, now=now,
        )
        detail["superseded_candidate_ids"] = superseded
        if superseded and classification != "next_cycle":
            bump_lock(store, target_oid, now)

    links = []
    if fetched.get("final_url") and not detail["unexpected_redirect"] and fetched.get("kind") == "ok":
        links = [fetched["final_url"]]
    staged_offering_id = comparison_oid if classification in ("material_change", "first_party_cancellation") else source["offering_id"]
    observation = {
        "observation_id": observation_id,
        "program_id": source["program_id"],
        "offering_id": staged_offering_id,
        "source_id": source["source_id"],
        "observed_at": now,
        "extracted_text": reviewable if fetched.get("kind") == "ok" else "",
        "official_links": links,
        "excerpts": excerpts if classification in ("material_change", "next_cycle", "first_party_cancellation") else [],
        "source_authority": source.get("source_authority") or "unknown",
    }
    if stage_outcome:
        observation["outcome"] = stage_outcome
    if classification == "first_party_cancellation":
        observation["outcome"] = "first_party_cancellation"
    if proposed_oid:
        observation["proposed_offering_id"] = proposed_oid

    staged = stage_observation(store, observation, proposed_program, proposed_offering, now=now)
    classification = staged.get("outcome") or classification
    detail["classification"] = classification
    detail["candidate_id"] = staged.get("candidate_id")
    detail["queued"] = bool(staged.get("queued"))
    detail["reason"] = staged.get("reason")
    detail["duplicate_suppressed"] = bool(
        staged.get("candidate_id") and not staged.get("queued")
        and classification in ("material_change", "next_cycle", "first_party_cancellation")
    )
    if detail["duplicate_suppressed"]:
        detail["note"] = (detail["note"] + "; " if detail["note"] else "") + staged.get("reason", "")

    evidence = None
    if staged.get("candidate_id"):
        baseline_offering = comparison_offering if classification in ("material_change", "first_party_cancellation") else approved_offering
        evidence = _evidence(
            source, final_url=links[0] if links else fetched.get("final_url") or source.get("url"),
            snapshot_id=snap_id, now=now, classification=classification, excerpts=observation["excerpts"],
            changes=changes, extracted=extracted, approved_offering=baseline_offering,
            proposed_offering=proposed_offering,
        )
        _attach_evidence(store, staged["candidate_id"], evidence, now)
        detail["evidence"] = evidence
        if detail.get("conflict_with"):
            for cid in [staged["candidate_id"], *detail["conflict_with"]]:
                other = store.get("candidates", {}).get(cid)
                if other:
                    other["monitor_conflict"] = detail["note"]
        if field_excerpts and classification == "next_cycle":
            evidence["field_excerpts"] = field_excerpts
            for field, excerpt in field_excerpts.items():
                if not any(row.get("field") == field and row.get("excerpt") for row in evidence["affected_fields"]):
                    evidence["affected_fields"].append({
                        "field": field,
                        "prior_approved_value": (approved_offering or {}).get(field) if field != "app.deadlines" else None,
                        "proposed_value": proposed_offering.get(field) if field != "app.deadlines" else extracted.deadline,
                        "excerpt": excerpt,
                    })

    if classification == "pending_update":
        excerpt = ""
        if reviewable:
            from .propose import residual_unexplained
            leftover = residual_unexplained(reviewable, (approved_program or {}).get("name") or "")
            excerpt = leftover[0] if leftover else reviewable[:400]
        item, created = upsert_unresolved(store, {
            "review_id": f"unres-{source['source_id']}-{(norm_sha or 'none')[:12]}",
            "kind": "pending_update",
            "source_id": source["source_id"],
            "program_id": source["program_id"],
            "offering_id": source["offering_id"],
            "official_url": detail["final_url"] or source.get("url"),
            "snapshot_id": snap_id,
            "detected_at": now,
            "note": detail["note"],
            "excerpt": excerpt,
            "normalized_sha256": norm_sha,
        })
        detail["unresolved_review_id"] = item["review_id"]
        detail["unresolved_created"] = created
    elif classification in ("material_change", "next_cycle", "first_party_cancellation") and reviewable:
        from .propose import residual_unexplained
        leftover = residual_unexplained(reviewable, (comparison_program or approved_program or {}).get("name") or "")
        if leftover:
            item, created = upsert_unresolved(store, {
                "review_id": f"unres-{source['source_id']}-{(norm_sha or 'none')[:12]}",
                "kind": "pending_update",
                "source_id": source["source_id"],
                "program_id": source["program_id"],
                "offering_id": staged_offering_id,
                "official_url": detail["final_url"] or source.get("url"),
                "snapshot_id": snap_id,
                "detected_at": now,
                "note": "A supported fact was staged, but this passage was not interpreted: " + leftover[0],
                "excerpt": leftover[0],
                "normalized_sha256": norm_sha,
            })
            detail["unresolved_review_id"] = item["review_id"]
            detail["unresolved_created"] = created
    elif classification in ("unchanged", "formatting_only") and fetched.get("kind") == "ok":
        resolve_unresolved(store, source["source_id"], "pending_update", now)
        detail["contradicted_candidate_ids"] = _contradict_restored(
            store, source["source_id"], comparison_oid, comparison_offering, extracted, now,
            source.get("source_authority") or "unknown",
        )
    if detail.get("conflict_with"):
        upsert_unresolved(store, {
            "review_id": f"conflict-{comparison_oid}",
            "kind": "conflict",
            "source_id": source["source_id"],
            "program_id": source["program_id"],
            "offering_id": comparison_oid,
            "official_url": detail["final_url"] or source.get("url"),
            "snapshot_id": snap_id,
            "detected_at": now,
            "note": detail.get("note") or "official sources disagree",
            "excerpt": "; ".join(detail.get("conflict_with") or []),
            "normalized_sha256": norm_sha,
        })

    detail["fact_checked"] = classification in (
        "unchanged", "formatting_only", "material_change", "next_cycle",
        "first_party_cancellation", "cancellation_report",
    )
    _annotate_observation(store, observation_id, {
        "snapshot_id": snap_id,
        "requested_url": detail["requested_url"],
        "final_url": detail["final_url"],
        "http_status": detail["http_status"],
        "note": detail["note"],
        "monitor_classification": classification,
    })
    snapshots.save({
        "snapshot_id": snap_id,
        "source_id": source["source_id"],
        "kind": "ok" if fetched.get("kind") == "ok" else fetched.get("kind"),
        "retrieved_at": now,
        "requested_url": detail["requested_url"],
        "final_url": detail["final_url"],
        "http_status": detail["http_status"],
        "content_type": detail["content_type"],
        "raw_sha256": raw_sha,
        "normalized_sha256": norm_sha,
        "etag": detail["etag"],
        "last_modified": detail["last_modified"],
        "reviewable_text": reviewable if fetched.get("kind") == "ok" else "",
        "interpreted": fetched.get("kind") == "ok",
        "body": body if fetched.get("kind") != "unexpected_redirect" else b"",
    })
    return detail
