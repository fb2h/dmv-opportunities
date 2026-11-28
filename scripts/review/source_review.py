"""Operator actions on a source-change row.

The monitor only queues text. This module turns Ryan's typed facts into one
Round 1 candidate. It does not approve that candidate.
"""
from __future__ import annotations

import re
from copy import deepcopy

from .facts import format_material_facts
from .stage import stage_observation
from .store import approved_facts

SOURCE_HEADERS = [
    "review_id",
    "program_id",
    "offering_id",
    "program_name",
    "official_url",
    "detected_at",
    "added_text",
    "removed_text",
    "existing_facts",
    "Action",
    "cycle_label",
    "deadline",
    "activity_start",
    "activity_end",
    "grades",
    "pay",
    "fee",
    "location",
    "mode",
    "summary",
    "Review notes",
]

OPERATOR_FIELDS = {
    "Action", "cycle_label", "deadline", "activity_start", "activity_end",
    "grades", "pay", "fee", "location", "mode", "summary", "Review notes",
}
ACTIONS = {
    "no material change": "no_material_change",
    "update existing opportunity": "update",
    "add new annual cycle or opportunity": "add",
    "hold": "hold",
    "report or replace unusable source": "unusable_source",
    "report or replace an unusable source": "unusable_source",
}


def source_rows(store):
    """Open and held items only. Resolved items stay off the sheet."""
    rows = []
    for item in store.get("source_reviews") or []:
        if item.get("status") not in ("open", "held"):
            continue
        program, offering = approved_facts(store, item.get("offering_id"))
        existing = format_material_facts(program, offering) if program and offering else "(no approved version)"
        rows.append({
            "review_id": item["review_id"],
            "program_id": item.get("program_id") or "",
            "offering_id": item.get("offering_id") or "",
            "program_name": item.get("program_name") or "",
            "official_url": item.get("official_url") or "",
            "detected_at": item.get("detected_at") or "",
            "added_text": item.get("added_text") or "",
            "removed_text": item.get("removed_text") or "",
            "existing_facts": existing,
            "Action": "",
            "cycle_label": "",
            "deadline": "",
            "activity_start": "",
            "activity_end": "",
            "grades": "",
            "pay": "",
            "fee": "",
            "location": "",
            "mode": "",
            "summary": "",
            "Review notes": "",
        })
    return rows


def apply_source_rows(store, records, now):
    """Apply operator actions. Returns a list of result dicts. Does not approve."""
    results = []
    seen = set()
    for idx, rec in enumerate(records, start=2):
        review_id = (rec.get("review_id") or "").strip()
        if not review_id:
            continue
        if review_id in seen:
            results.append({"row": idx, "review_id": review_id, "status": "error", "reason": "duplicate review_id in the workbook"})
            continue
        seen.add(review_id)
        results.append(_apply_one(store, rec, idx, now))
    return results


def _apply_one(store, rec, row_number, now):
    review_id = (rec.get("review_id") or "").strip()
    action = ACTIONS.get(re.sub(r"\s+", " ", (rec.get("Action") or "").strip().lower()))
    base = {"row": row_number, "review_id": review_id, "action": action}
    item = _find(store, review_id)
    if not item:
        return {**base, "status": "error", "reason": "unknown review_id"}
    if item.get("status") not in ("open", "held"):
        return {**base, "status": "stale", "reason": f"review item is {item.get('status')}"}
    if not action:
        return {**base, "status": "no_decision", "reason": "empty Action is not a resolution"}
    if action == "hold":
        item["status"] = "held"
        item["resolution"] = "hold"
        return {**base, "status": "held", "reason": "held; approved facts were not changed"}
    if action == "no_material_change":
        item["status"] = "resolved"
        item["resolution"] = "no_material_change"
        item["resolved_at"] = now
        return {**base, "status": "resolved", "reason": "no material change; approved facts were not changed"}
    if action == "unusable_source":
        item["status"] = "resolved"
        item["resolution"] = "unusable_source"
        item["resolved_at"] = now
        return {**base, "status": "resolved", "reason": "source marked unusable; approved facts were not changed"}
    try:
        fields = _fields(rec)
    except ValueError as exc:
        return {**base, "status": "error", "reason": str(exc)}
    if action == "add" and not fields.get("cycle_label"):
        return {**base, "status": "error", "reason": "a new cycle needs a cycle label"}
    if action == "update" and not fields:
        return {**base, "status": "error", "reason": "enter at least one fact, or choose No material change"}
    program, offering = approved_facts(store, item["offering_id"])
    if not program or not offering:
        return {**base, "status": "error", "reason": "no approved offering to update; the monitor did not invent one"}
    if action == "add":
        new_oid = _new_id(program["pid"], fields["cycle_label"])
        proposed_offering = _blank_offering(new_oid, fields)
        outcome = "next_cycle"
        proposed_offering_id = new_oid
    else:
        proposed_offering = _update_offering(offering, fields)
        outcome = None
        proposed_offering_id = None
    proposed_program = deepcopy(program)
    proposed_program.pop("evidence", None)
    observation = {
        "observation_id": f"obs-operator-{review_id}",
        "program_id": item["program_id"],
        "offering_id": item["offering_id"],
        "source_id": item["source_id"],
        "observed_at": now,
        "extracted_text": item.get("added_text") or "",
        "official_links": [item.get("official_url") or ""],
        "excerpts": [item.get("added_text") or fields.get("summary") or "operator entered facts"],
        "source_authority": item.get("source_authority") or "unknown",
    }
    if outcome:
        observation["outcome"] = outcome
    if proposed_offering_id:
        observation["proposed_offering_id"] = proposed_offering_id
    staged = stage_observation(store, observation, proposed_program, proposed_offering, now=now)
    if not staged.get("candidate_id"):
        return {**base, "status": "no_change", "reason": staged.get("reason") or "entered facts match the approved revision"}
    item["status"] = "resolved"
    item["resolution"] = action
    item["resolved_at"] = now
    item["candidate_id"] = staged["candidate_id"]
    return {
        **base,
        "status": "candidate_created",
        "candidate_id": staged["candidate_id"],
        "outcome": staged.get("outcome"),
        "reason": "candidate created; it is not approved until the Review sheet says Approve",
    }


def _find(store, review_id):
    for item in store.get("source_reviews") or []:
        if item.get("review_id") == review_id:
            return item
    return None


def _fields(rec):
    fields = {}
    cycle = (rec.get("cycle_label") or "").strip()
    if cycle:
        if len(cycle) > 80:
            raise ValueError("cycle_label is too long")
        fields["cycle_label"] = cycle
    for key in ("deadline", "activity_start", "activity_end"):
        value = (rec.get(key) or "").strip()
        if not value:
            continue
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError(f"{key} must be YYYY-MM-DD")
        fields[key] = value
    grades = (rec.get("grades") or "").strip()
    if grades:
        values = []
        for part in re.split(r"[, ]+", grades):
            if not part:
                continue
            if not re.fullmatch(r"\d{1,2}", part) or not 1 <= int(part) <= 12:
                raise ValueError("grades must be numbers from 1 to 12")
            values.append(str(int(part)))
        if not values:
            raise ValueError("grades must be numbers from 1 to 12")
        fields["grades"] = values
    pay = (rec.get("pay") or "").strip()
    if pay:
        fields["pay"] = _pay(pay)
    fee = (rec.get("fee") or "").strip()
    if fee:
        fields["fee"] = _fee(fee)
    location = (rec.get("location") or "").strip()
    if location:
        if len(location) > 80:
            raise ValueError("location is too long")
        fields["location"] = location
    mode = (rec.get("mode") or "").strip().lower().replace("-", " ")
    if mode:
        mapped = {"in person": "in_person", "in_person": "in_person", "virtual": "virtual", "online": "virtual", "hybrid": "hybrid"}.get(mode)
        if not mapped:
            raise ValueError("mode must be in person, virtual, or hybrid")
        fields["mode"] = mapped
    summary = (rec.get("summary") or "").strip()
    if summary:
        if len(summary) > 400:
            raise ValueError("summary is too long")
        fields["summary"] = summary
    return fields


def _pay(text):
    lowered = text.lower()
    if lowered in ("unpaid", "none", "no pay"):
        return {"status": "none", "raw": text}
    hourly = re.fullmatch(r"\$?\s*(\d+(?:\.\d+)?)\s*(?:/|per)\s*hour", text, re.I)
    if hourly:
        return {"status": "provided", "min": float(hourly.group(1)), "unit": "hour", "raw": text}
    stipend = re.fullmatch(r"\$?\s*(\d+(?:\.\d+)?)\s*stipend", text, re.I)
    if stipend:
        return {"status": "provided", "amount": float(stipend.group(1)), "kind": "stipend", "raw": text}
    raise ValueError("pay must look like unpaid, 18/hour, or 900 stipend")


def _fee(text):
    if text.lower() in ("none", "no fee", "free"):
        return {"status": "none", "raw": text}
    amount = re.fullmatch(r"\$?\s*(\d+(?:\.\d+)?)", text)
    if amount:
        return {"status": "required", "amount": float(amount.group(1)), "raw": text}
    raise ValueError("fee must look like none or 40")


def _datefact(iso, raw):
    year, month, day = [int(part) for part in iso.split("-")]
    return {
        "date": iso, "year": year, "month": month, "day": day,
        "precision": "day", "certainty": "confirmed", "raw": raw or iso,
    }


def _blank_offering(oid, fields):
    offering = {"oid": oid, "offering_id": oid, "cycle_label": fields.get("cycle_label")}
    if fields.get("cycle_label"):
        offering["cycle_kind"] = "academic_year" if "school year" in fields["cycle_label"].lower() else "annual"
        offering["ann"] = "announced"
    _apply_common(offering, fields, new=True)
    return offering


def _update_offering(offering, fields):
    updated = deepcopy(offering)
    if fields.get("cycle_label"):
        updated["cycle_label"] = fields["cycle_label"]
    _apply_common(updated, fields, new=False)
    return updated


def _apply_common(offering, fields, new):
    if fields.get("summary"):
        offering["summary"] = fields["summary"]
    if fields.get("mode"):
        offering["mode"] = fields["mode"]
    if fields.get("grades"):
        grades = {} if new else deepcopy(offering.get("grades") or {})
        grades["values"] = fields["grades"]
        grades["raw"] = ", ".join(fields["grades"])
        if "basis" not in grades:
            grades["basis"] = "unknown"
        offering["grades"] = grades
    if fields.get("deadline"):
        app = {} if new else deepcopy(offering.get("app") or {})
        app["deadlines"] = [{**_datefact(fields["deadline"], fields["deadline"]), "kind": "final"}]
        offering["app"] = app
    if fields.get("activity_start") or fields.get("activity_end"):
        sched = {} if new else deepcopy(offering.get("sched") or {})
        if fields.get("activity_start"):
            sched["start"] = _datefact(fields["activity_start"], fields["activity_start"])
        if fields.get("activity_end"):
            sched["end"] = _datefact(fields["activity_end"], fields["activity_end"])
        offering["sched"] = sched
    if fields.get("pay"):
        pay = fields["pay"]
        if pay["status"] == "none":
            offering["comp"] = {"status": "none", "raw": pay["raw"]}
        elif pay.get("unit") == "hour":
            offering["comp"] = {
                "status": "provided",
                "items": [{"kind": "wage", "min": pay["min"], "unit": "hour", "raw": pay["raw"]}],
            }
        else:
            offering["comp"] = {
                "status": "provided",
                "items": [{"kind": "stipend", "amount": pay["amount"], "raw": pay["raw"]}],
            }
    if fields.get("fee"):
        fee = {} if new else deepcopy(offering.get("fee") or {})
        fee["status"] = fields["fee"]["status"]
        fee["raw"] = fields["fee"]["raw"]
        if "amount" in fields["fee"]:
            fee["amount"] = fields["fee"]["amount"]
        elif new:
            fee.pop("amount", None)
        offering["fee"] = fee
    if fields.get("location"):
        if new or not offering.get("loc"):
            offering["loc"] = [{"city": fields["location"], "kind": "activity_site"}]
        else:
            loc = deepcopy(offering["loc"])
            loc[0]["city"] = fields["location"]
            offering["loc"] = loc


def _new_id(program_id, cycle_label):
    slug = re.sub(r"[^a-z0-9]+", "-", cycle_label.lower()).strip("-") or "cycle"
    return f"{program_id}--{slug}"[:80]


def mark_source_review_approved(store, candidate_id, now):
    for item in store.get("source_reviews") or []:
        if item.get("candidate_id") == candidate_id and item.get("status") != "resolved":
            item["status"] = "resolved"
            item["resolution"] = "approved"
            item["resolved_at"] = now
