"""Operator actions on a source-change row.

The monitor only queues text. This module turns Ryan's typed facts into one
Round 1 candidate. It does not approve that candidate.
"""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy

from .facts import format_material_facts, material_fingerprint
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
    "state",
    "mode",
    "summary",
    "Review notes",
    "item_fingerprint",
]

STALE_SOURCE_ROW = (
    "stale source-change row: the page or the approved facts changed after this workbook was downloaded. "
    "No candidate was created."
)

OPERATOR_FIELDS = {
    "Action", "cycle_label", "deadline", "activity_start", "activity_end",
    "grades", "pay", "fee", "location", "state", "mode", "summary", "Review notes",
}

_OBSOLETE_LOCATION_KEYS = (
    "addr", "address_line1", "address_line2", "zip", "county",
    "latitude", "longitude", "geocode", "geocode_precision",
)
_STATE_NAMES = {
    "maryland": "MD",
    "virginia": "VA",
    "district of columbia": "DC",
    "washington dc": "DC",
    "washington, dc": "DC",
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
            "state": "",
            "mode": "",
            "item_fingerprint": source_item_token(store, item),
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
    exported = (rec.get("item_fingerprint") or "").strip()
    if not exported or exported != source_item_token(store, item):
        return {**base, "status": "stale", "reason": STALE_SOURCE_ROW}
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
    if action == "add":
        program = _known_program(store, item)
        if not program:
            return {**base, "status": "error", "reason": "no program record for this source; the monitor did not invent one"}
        new_oid = _new_id(program["pid"], fields["cycle_label"])
        proposed_offering = _blank_offering(new_oid, fields)
        outcome = "next_cycle"
        proposed_offering_id = new_oid
    else:
        program, offering = approved_facts(store, item["offering_id"])
        if not program or not offering:
            return {**base, "status": "error", "reason": "no approved offering to update; the monitor did not invent one"}
        proposed_offering = _update_offering(offering, fields)
        outcome = None
        proposed_offering_id = None
    proposed_program = deepcopy(program)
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


def source_item_token(store, item):
    """Fingerprint of this queue row and the approved facts it was compared with."""
    program, offering = approved_facts(store, item.get("offering_id"))
    baseline = material_fingerprint(program, offering) if program and offering else ""
    payload = {
        "review_id": item.get("review_id") or "",
        "sha": item.get("normalized_sha256") or "",
        "version": int(item.get("content_version") or 1),
        "status": item.get("status") or "",
        "baseline": baseline,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _known_program(store, item):
    program = (store.get("programs") or {}).get(item.get("program_id"))
    if program:
        return deepcopy(program)
    approved_program, _offering = approved_facts(store, item.get("offering_id"))
    return deepcopy(approved_program) if approved_program else None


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
    state = (rec.get("state") or "").strip()
    if location and not state and "," in location:
        city, maybe = [part.strip() for part in location.rsplit(",", 1)]
        if re.fullmatch(r"[A-Za-z]{2}", maybe):
            location, state = city, maybe
    if location:
        if len(location) > 80:
            raise ValueError("location is too long")
        fields["location"] = location
    if state:
        fields["state"] = _state(state)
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


def _state(text):
    name = re.sub(r"\s+", " ", text.strip().lower())
    if name in _STATE_NAMES:
        return _STATE_NAMES[name]
    if re.fullmatch(r"[A-Za-z]{2}", text.strip()):
        return text.strip().upper()
    raise ValueError("state must be a 2-letter code, entered with the city")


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
        offering["comp"] = _comp_record(fields["pay"])
    if fields.get("fee"):
        offering["fee"] = _fee_record(fields["fee"])
    if fields.get("location") or fields.get("state"):
        _apply_location(offering, fields, new)


def _comp_record(pay):
    """One coherent pay record. An explicit wage or stipend replaces the old pay block."""
    if pay["status"] == "none":
        return {"status": "none", "raw": pay["raw"]}
    if pay.get("unit") == "hour":
        amount = {"min": pay["min"], "max": pay["min"], "unit": "hour", "raw": pay["raw"]}
        return {
            "status": "provided",
            "items": [{"kind": "wage", "amount": amount, "min": pay["min"], "unit": "hour", "raw": pay["raw"]}],
        }
    amount = {"min": pay["amount"], "max": pay["amount"], "unit": "total", "raw": pay["raw"]}
    return {
        "status": "provided",
        "guaranteed": True,
        "items": [{"kind": "stipend", "amount": amount, "guaranteed": True, "raw": pay["raw"]}],
    }


def _fee_record(fee):
    """One coherent fee record. none and required do not keep the other shape."""
    if fee["status"] == "none":
        return {"status": "none", "raw": fee["raw"]}
    amount = {"min": fee["amount"], "max": fee["amount"], "unit": "total", "raw": fee["raw"]}
    return {
        "status": "required",
        "raw": fee["raw"],
        "items": [{"kind": "other", "mandatory": True, "amount": amount, "raw": fee["raw"]}],
    }


def _apply_location(offering, fields, new):
    city = fields.get("location")
    state = fields.get("state")
    if new or not offering.get("loc"):
        loc = {"kind": "activity_site"}
        if city:
            loc["city"] = city
        if state:
            loc["state"] = state
        offering["loc"] = [loc]
        return
    current = deepcopy(offering["loc"][0])
    city_changed = bool(city) and city.casefold() != (current.get("city") or "").casefold()
    state_changed = bool(state) and state.casefold() != (current.get("state") or "").casefold()
    state_now_unknown = bool(city_changed and not state and current.get("state"))
    if city_changed or state_changed or state_now_unknown:
        for key in _OBSOLETE_LOCATION_KEYS:
            current.pop(key, None)
        if state_now_unknown:
            current.pop("state", None)
    if city:
        current["city"] = city
    if state:
        current["state"] = state
    current["kind"] = current.get("kind") or "activity_site"
    rest = deepcopy(offering["loc"][1:])
    offering["loc"] = [current] + rest


def _new_id(program_id, cycle_label):
    slug = re.sub(r"[^a-z0-9]+", "-", cycle_label.lower()).strip("-") or "cycle"
    return f"{program_id}--{slug}"[:80]


CORRECTION_HEADERS = [
    "candidate_id",
    "program_name",
    "cycle_label",
    "current_deadline",
    "current_grades",
    "current_pay",
    "current_fee",
    "current_city",
    "current_state",
    "current_mode",
    "current_summary",
    "current_official_url",
    "candidate_fingerprint",
    "deadline",
    "activity_start",
    "activity_end",
    "grades",
    "pay",
    "fee",
    "location",
    "state",
    "mode",
    "summary",
    "official_url",
]
CLEAR_WORDS = {"unknown", "remove", "removed", "clear"}

CORRECTION_FIELDS = {
    "deadline", "activity_start", "activity_end", "grades", "pay", "fee",
    "location", "state", "mode", "summary", "official_url",
}


def _current_bits(program, offering):
    locs = (offering or {}).get("loc") or [{}]
    loc = locs[0] if locs else {}
    deadlines = ((offering or {}).get("app") or {}).get("deadlines") or []
    grades = ((offering or {}).get("grades") or {}).get("values") or []
    return {
        "program_name": (program or {}).get("name") or "",
        "cycle_label": (offering or {}).get("cycle_label") or "",
        "current_deadline": (deadlines[0].get("date") if deadlines else "") or "",
        "current_grades": ", ".join(grades),
        "current_pay": ((offering or {}).get("comp") or {}).get("raw") or ((offering or {}).get("comp") or {}).get("status") or "",
        "current_fee": ((offering or {}).get("fee") or {}).get("raw") or ((offering or {}).get("fee") or {}).get("status") or "",
        "current_city": loc.get("city") or "",
        "current_state": loc.get("state") or "",
        "current_mode": (offering or {}).get("mode") or "",
        "current_summary": (offering or {}).get("summary") or "",
        "current_official_url": (program or {}).get("program_url") or "",
    }


def correction_rows(store):
    """Blank correction inputs beside the current values. Filling them is not approval."""
    rows = []
    for cand in store.get("candidates", {}).values():
        if cand.get("status") not in ("pending", "held"):
            continue
        record = _proposed_record(store, cand) or {}
        bits = _current_bits(record.get("program"), record.get("offering"))
        row = {
            "candidate_id": cand["candidate_id"],
            "candidate_fingerprint": cand.get("material_facts_fingerprint") or "",
            "deadline": "",
            "activity_start": "",
            "activity_end": "",
            "grades": "",
            "pay": "",
            "fee": "",
            "location": "",
            "state": "",
            "mode": "",
            "summary": "",
            "official_url": "",
        }
        row.update(bits)
        rows.append(row)
    return rows


def apply_correction_rows(store, records, now):
    """A filled correction creates one new candidate. It does not approve anything."""
    results = []
    corrected = set()
    for idx, rec in enumerate(records, start=2):
        cid = (rec.get("candidate_id") or "").strip()
        if not cid or not any((rec.get(field) or "").strip() for field in CORRECTION_FIELDS):
            continue
        cand = (store.get("candidates") or {}).get(cid)
        if not cand:
            results.append({"row": idx, "candidate_id": cid, "status": "error", "reason": "unknown candidate_id"})
            continue
        if cand.get("status") not in ("pending", "held"):
            results.append({"row": idx, "candidate_id": cid, "status": "stale", "reason": f"candidate is {cand.get('status')}, not outstanding"})
            continue
        exported = (rec.get("candidate_fingerprint") or "").strip()
        if not exported or exported != (cand.get("material_facts_fingerprint") or ""):
            results.append({
                "row": idx,
                "candidate_id": cid,
                "status": "stale",
                "reason": "stale correction row: this candidate changed after the workbook was downloaded. No revised candidate was created.",
            })
            continue
        clears = []
        usable = dict(rec)
        for key in CORRECTION_FIELDS:
            value = (rec.get(key) or "").strip()
            if value.lower() in CLEAR_WORDS:
                clears.append(key)
                usable[key] = ""
        try:
            fields = _fields(usable)
        except ValueError as exc:
            results.append({"row": idx, "candidate_id": cid, "status": "error", "reason": str(exc)})
            continue
        official = (rec.get("official_url") or "").strip()
        if official and official.lower() not in CLEAR_WORDS and not official.startswith("http"):
            results.append({"row": idx, "candidate_id": cid, "status": "error", "reason": "official_url must start with http"})
            continue
        if not fields and not clears:
            continue
        proposed = _proposed_record(store, cand)
        if not proposed:
            results.append({"row": idx, "candidate_id": cid, "status": "error", "reason": "proposed revision missing"})
            continue
        program = deepcopy(proposed["program"])
        offering = _update_offering(proposed["offering"], fields)
        _apply_clears(program, offering, clears)
        if official and official.lower() not in CLEAR_WORDS:
            program["program_url"] = official
        outcome = "material_change" if cand["offering_id"] in store.get("approved", {}) else "new_assignment"
        observation = {
            "observation_id": f"obs-correct-{cid}",
            "program_id": cand["program_id"],
            "offering_id": cand["offering_id"],
            "source_id": "operator-correction",
            "observed_at": now,
            "outcome": outcome,
            "source_authority": "unknown",
            "extracted_text": fields.get("summary") or offering.get("summary") or "",
            "official_links": [official or program.get("program_url") or ""],
            "excerpts": [fields.get("summary") or "Operator corrected stored facts."],
        }
        staged = stage_observation(store, observation, program, offering, now=now)
        if not staged.get("candidate_id"):
            results.append({"row": idx, "candidate_id": cid, "status": "no_change", "reason": staged.get("reason") or "correction matches the stored revision"})
            continue
        corrected.add(cid)
        results.append({
            "row": idx,
            "candidate_id": cid,
            "status": "candidate_created",
            "new_candidate_id": staged["candidate_id"],
            "reason": "corrected candidate created; it is not approved until that new row is approved",
        })
    return results, corrected


def _apply_clears(program, offering, clears):
    for key in clears:
        if key == "deadline":
            app = offering.setdefault("app", {})
            app["deadlines"] = []
        elif key in ("activity_start", "activity_end"):
            sched = offering.setdefault("sched", {})
            sched.pop("start" if key == "activity_start" else "end", None)
        elif key == "grades":
            offering.pop("grades", None)
        elif key == "pay":
            offering["comp"] = {"status": "unknown"}
        elif key == "fee":
            offering["fee"] = {"status": "unknown"}
        elif key in ("location", "state"):
            offering.pop("loc", None)
        elif key == "mode":
            offering["mode"] = "unknown"
        elif key == "summary":
            offering["summary"] = ""
        elif key == "official_url":
            program["program_url"] = ""


def _proposed_record(store, cand):
    for rev in store.get("revisions") or []:
        if rev.get("revision_id") == cand.get("proposed_revision_id"):
            return rev.get("record")
    return None


def mark_source_review_approved(store, candidate_id, now):
    for item in store.get("source_reviews") or []:
        if item.get("candidate_id") == candidate_id and item.get("status") != "resolved":
            item["status"] = "resolved"
            item["resolution"] = "approved"
            item["resolved_at"] = now
