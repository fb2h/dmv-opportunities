"""Experimental. The monitor does not call this module.

Turn explicit extracted statements into a proposed revision, or into no proposal.

Same-cycle updates copy the approved offering and change only the fields the
current source stated differently. A new cycle gets a new offering that
contains only what this source stated. Last year's dates, pay, grades, fees,
and locations are not filled in.
"""
from __future__ import annotations

import re
from copy import deepcopy

from review.facts import datefact_to_date

CYCLE_DEPENDENT_KEYS = (
    "summary", "types", "subjects", "season", "mode", "housing",
    "ann", "loc", "grades", "age", "residency", "school", "citizenship", "work_auth",
    "fee", "comp", "aid", "sched", "app", "reqs", "capacity", "capacity_raw",
)


class Change:
    def __init__(self, field, prior, proposed, excerpt, raw=None, index=None):
        self.field = field
        self.prior = prior
        self.proposed = proposed
        self.excerpt = excerpt
        self.raw = raw
        self.index = index

    def as_dict(self):
        return {
            "field": self.field,
            "prior_approved_value": self.prior,
            "proposed_value": self.proposed,
            "excerpt": self.excerpt,
        }


def cycle_key(label):
    """Identity key. Equivalent labels, including a two-digit end year, share a key."""
    if not label:
        return ""
    text = str(label).lower().replace("–", "-").replace("—", "-")
    text = re.sub(r"\s+", " ", text).strip()
    match = re.search(r"\b(20\d{2})\s*-\s*(\d{2,4})\b", text)
    if match:
        start = match.group(1)
        end = match.group(2)
        if len(end) == 2:
            end = start[:2] + end
        if len(end) == 4:
            return f"{start}-{end}"
    season = re.search(r"\b(summer|fall|winter|spring)\s+(20\d{2})\b", text)
    if season:
        return f"{season.group(1)}-{season.group(2)}"
    return ""


def normalize_cycle(label):
    key = cycle_key(label)
    if re.fullmatch(r"20\d{2}-20\d{2}", key):
        return f"{key} school year"
    season = re.fullmatch(r"(summer|fall|winter|spring)-(20\d{2})", key)
    if season:
        return f"{season.group(1).capitalize()} {season.group(2)}"
    return re.sub(r"\s+", " ", str(label or "")).strip()


def different_cycle(approved_label, extracted_label):
    """True only when the canonical cycle keys differ.

    A differently worded label for the same years is not a new cycle.
    A label that merely differs is still not, by itself, an announcement;
    the extractor has to have marked the line as an announcement.
    """
    proposed = cycle_key(extracted_label)
    if not proposed or not re.search(r"20\d{2}", proposed):
        return False
    approved = cycle_key(approved_label)
    if not approved:
        return True
    return proposed != approved


def _iso(value):
    parsed = datefact_to_date(value)
    if not parsed:
        return None
    return parsed.isoformat()


def approved_deadline(offering):
    for item in ((offering or {}).get("app") or {}).get("deadlines") or []:
        if item.get("kind") in ("final", None):
            iso = _iso(item)
            if iso:
                return iso
    return None


def approved_opens(offering):
    return _iso(((offering or {}).get("app") or {}).get("opens"))


def approved_pay(offering):
    comp = (offering or {}).get("comp") or {}
    for item in comp.get("items") or []:
        if item.get("min") is not None and item.get("kind") in ("wage", None):
            return float(item["min"]), "provided"
    return None, comp.get("status")


def approved_grades(offering):
    values = ((offering or {}).get("grades") or {}).get("values") or []
    return [str(value) for value in values]


def approved_city(offering):
    locs = (offering or {}).get("loc") or []
    if not locs:
        return None
    city = locs[0].get("city")
    return city.strip() if isinstance(city, str) and city.strip() else None


def _result(classification, *, changes=None, excerpts=None, note=""):
    return {
        "classification": classification,
        "changes": changes or [],
        "excerpts": [item for item in (excerpts or []) if item],
        "note": note,
    }


_STRUCTURED_LINE = re.compile(
    r"\b(applications?\s+due|application\s+deadline|apply\s+by|deadline|priority\s+deadline|"
    r"pay\b|eligible\s+grades|\bgrades\b|delivery\b|\bfee\b|location\b|program\s+runs|"
    r"cycle\s*:|school year|\bsummer\b|\bfall\b|\bwinter\b|\bspring\b)\b",
    re.I,
)


def residual_unexplained(current_text, program_name=""):
    """Reviewable lines that are not the program title and not a supported fact pattern.

    Their presence means the page was not shown to be factually unchanged.
    """
    name = (program_name or "").strip()
    leftover = []
    for line in (current_text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if name and (line == name or line.startswith(name)):
            continue
        if _STRUCTURED_LINE.search(line):
            continue
        leftover.append(line)
    return leftover


def assess(offering, extracted, *, raw_changed, normalized_changed, first_run, current_text="", prior_text="", program_name=""):
    if extracted.ambiguous:
        return _result("pending_update", note="; ".join(extracted.ambiguity_reasons) or "ambiguous source text")
    if offering is None and not (extracted.cycle_label and extracted.cycle_announced):
        return _result("pending_update", note="no approved offering to compare; baseline saved; no invented candidate")
    if extracted.cancelled and extracted.cancellation_excerpt:
        return _result("first_party_cancellation", excerpts=[extracted.cancellation_excerpt])
    if extracted.cancelled:
        return _result("cancellation_report", note="cancellation language had no usable excerpt")
    if extracted.weak_cancellation:
        return _result(
            "cancellation_report",
            excerpts=[extracted.weak_excerpt] if extracted.weak_excerpt else [],
            note="cancellation was not an explicit first-party confirmation",
        )
    announced_new_cycle = (
        extracted.cycle_announced
        and extracted.cycle_label
        and (offering is None or different_cycle(offering.get("cycle_label"), extracted.cycle_label))
    )
    if announced_new_cycle:
        excerpts = [extracted.cycle_excerpt]
        if extracted.deadline_excerpt:
            excerpts.append(extracted.deadline_excerpt)
        excerpts = [item for item in excerpts if item]
        if not excerpts:
            return _result("pending_update", note="possible new cycle without a quotable excerpt")
        return _result("next_cycle", excerpts=excerpts, note="explicit new cycle on the known official source")
    changes, unsafe = diff_material(offering or {}, extracted)
    if unsafe:
        return _result(
            "pending_update",
            note="source text may change a structured fact, but the extractor cannot tell which component: " + "; ".join(unsafe),
        )
    if changes:
        missing = [item for item in changes if not item.excerpt]
        if missing:
            return _result("pending_update", note="a possible fact change had no supporting excerpt")
        return _result("material_change", changes=changes, excerpts=[item.excerpt for item in changes])
    unexplained = residual_unexplained(current_text, program_name)
    if unexplained:
        return _result(
            "pending_update",
            note="reviewable text includes a passage the extractor cannot classify: " + unexplained[0],
        )
    if raw_changed and not normalized_changed:
        return _result("formatting_only", note="raw bytes changed; normalized reviewable text is identical")
    if normalized_changed:
        return _result("unchanged", note="structured facts match the approved revision")
    if first_run and not extracted.any_structured:
        return _result("pending_update", note="baseline saved; structured facts were not extracted; approved revision not changed")
    note = "baseline snapshot saved" if first_run else "same meaningful content"
    return _result("unchanged", note=note)


def _deadline_targets(deadlines, role):
    if role == "priority":
        return [index for index, item in enumerate(deadlines) if item.get("kind") == "priority"]
    finals = [index for index, item in enumerate(deadlines) if item.get("kind") in ("final", None)]
    if role == "final":
        return finals
    if len(deadlines) == 1:
        return [0]
    return finals


def diff_material(offering, extracted):
    changes = []
    unsafe = []
    deadlines = ((offering or {}).get("app") or {}).get("deadlines") or []
    stated = list(extracted.deadlines or [])
    if not stated and extracted.deadline:
        stated = [{
            "role": "final" if extracted.deadline_is_final else "application",
            "iso": extracted.deadline,
            "raw": extracted.deadline_raw,
            "excerpt": extracted.deadline_excerpt,
        }]
    for item in stated:
        targets = _deadline_targets(deadlines, item.get("role") or "application")
        if len(targets) != 1:
            if not deadlines and len(stated) == 1:
                changes.append(Change(
                    "app.deadlines", None, item["iso"], item.get("excerpt"), item.get("raw"), index=None,
                ))
                continue
            unsafe.append(f"cannot tell which {item.get('role') or 'application'} deadline changed")
            continue
        current = _iso(deadlines[targets[0]])
        if current != item["iso"]:
            changes.append(Change(
                "app.deadlines", current, item["iso"], item.get("excerpt"), item.get("raw"), index=targets[0],
            ))
    if extracted.opens and extracted.opens != approved_opens(offering):
        changes.append(Change("app.opens", approved_opens(offering), extracted.opens, extracted.opens_excerpt, extracted.opens_raw))
    pay_min, pay_status = approved_pay(offering)
    wages = [
        item for item in (((offering or {}).get("comp") or {}).get("items") or [])
        if item.get("min") is not None and item.get("kind") in ("wage", None)
    ]
    if extracted.pay_min is not None and (pay_min is None or abs(pay_min - extracted.pay_min) > 0.001):
        if len(wages) > 1:
            unsafe.append("multiple wage amounts; cannot tell which pay figure changed")
        else:
            changes.append(Change("comp", pay_min, extracted.pay_min, extracted.pay_excerpt))
    elif extracted.pay_unpaid and pay_status != "none":
        changes.append(Change("comp", pay_status, "none", extracted.pay_excerpt, "unpaid"))
    if extracted.grades is not None and extracted.grades != approved_grades(offering):
        changes.append(Change("grades", approved_grades(offering), extracted.grades, extracted.grades_excerpt, extracted.grades_raw))
    fee = (offering or {}).get("fee") or {}
    if extracted.fee_amount is not None and fee.get("amount") != extracted.fee_amount:
        changes.append(Change("fee", fee.get("amount"), extracted.fee_amount, extracted.fee_excerpt, extracted.fee_raw))
    elif extracted.fee_status and extracted.fee_amount is None and extracted.fee_status != fee.get("status"):
        changes.append(Change("fee", fee.get("status"), extracted.fee_status, extracted.fee_excerpt, extracted.fee_raw))
    if extracted.mode and extracted.mode != (offering or {}).get("mode"):
        changes.append(Change("mode", (offering or {}).get("mode"), extracted.mode, extracted.mode_excerpt))
    locs = (offering or {}).get("loc") or []
    if extracted.location_city:
        if len(locs) <= 1:
            city = approved_city(offering)
            if extracted.location_city.casefold() != (city or "").casefold():
                changes.append(Change(
                    "loc", city, extracted.location_city, extracted.location_excerpt, extracted.location_raw, index=0 if locs else None,
                ))
        else:
            venue = (extracted.location_venue or "").casefold()
            matches = [
                index for index, loc in enumerate(locs)
                if venue and venue in (loc.get("venue") or "").casefold()
            ]
            if len(matches) == 1:
                current = locs[matches[0]].get("city")
                if extracted.location_city.casefold() != (current or "").casefold():
                    changes.append(Change(
                        "loc", current, extracted.location_city, extracted.location_excerpt, extracted.location_raw, index=matches[0],
                    ))
            elif not any((loc.get("city") or "").casefold() == extracted.location_city.casefold() for loc in locs):
                unsafe.append("multiple locations; the new city cannot be matched to one of them")
    sched = (offering or {}).get("sched") or {}
    if extracted.start and extracted.start != _iso(sched.get("start")):
        changes.append(Change("sched.start", _iso(sched.get("start")), extracted.start, extracted.dates_excerpt, extracted.dates_raw))
    if extracted.end and extracted.end != _iso(sched.get("end")):
        changes.append(Change("sched.end", _iso(sched.get("end")), extracted.end, extracted.dates_excerpt, extracted.dates_raw))
    if unsafe:
        return [], unsafe
    return changes, []


def datefact(iso, raw, kind=None):
    year, month, day = [int(part) for part in iso.split("-")]
    record = {
        "date": iso,
        "year": year,
        "month": month,
        "day": day,
        "precision": "day",
        "certainty": "confirmed",
        "raw": raw or iso,
    }
    if kind:
        record["kind"] = kind
    return record


def _apply_change(offering, change, extracted):
    if change.field == "app.deadlines":
        app = deepcopy(offering.get("app") or {})
        deadlines = deepcopy(app.get("deadlines") or [])
        kind = None
        if change.raw and re.search(r"\bfinal\b", change.raw, re.I):
            kind = "final"
        updated = datefact(change.proposed, change.raw or change.excerpt, kind)
        if change.index is None:
            deadlines.append(updated)
        else:
            previous = deadlines[change.index]
            if previous.get("kind") and "kind" not in updated:
                updated["kind"] = previous["kind"]
            elif previous.get("kind"):
                updated["kind"] = previous["kind"]
            for key, value in previous.items():
                if key not in updated:
                    updated[key] = value
            deadlines[change.index] = updated
        app["deadlines"] = deadlines
        offering["app"] = app
    elif change.field == "app.opens":
        app = deepcopy(offering.get("app") or {})
        app["opens"] = datefact(change.proposed, change.raw or change.excerpt)
        offering["app"] = app
    elif change.field == "comp" and isinstance(change.proposed, float):
        comp = deepcopy(offering.get("comp") or {})
        items = deepcopy(comp.get("items") or [])
        wage_indexes = [
            index for index, item in enumerate(items)
            if item.get("min") is not None and item.get("kind") in ("wage", None)
        ]
        raw = change.excerpt or change.raw
        if len(wage_indexes) == 1:
            items[wage_indexes[0]]["min"] = change.proposed
            if raw:
                items[wage_indexes[0]]["raw"] = raw
        else:
            items.append({"kind": "wage", "min": change.proposed, "unit": "hour", "raw": raw})
        comp["items"] = items
        if comp.get("status") in (None, "none", "not_mentioned"):
            comp["status"] = "provided"
        if extracted.pay_guaranteed:
            comp["guaranteed"] = True
        offering["comp"] = comp
    elif change.field == "comp":
        comp = deepcopy(offering.get("comp") or {})
        comp["status"] = "none"
        comp["raw"] = change.raw or "unpaid"
        offering["comp"] = comp
    elif change.field == "grades":
        grades = deepcopy(offering.get("grades") or {})
        grades["values"] = list(change.proposed)
        if change.raw:
            grades["raw"] = change.raw
            if "rising" in change.raw.lower():
                grades["basis"] = "rising_fall"
            elif "basis" not in grades:
                grades["basis"] = "unknown"
        offering["grades"] = grades
    elif change.field == "fee":
        fee = deepcopy(offering.get("fee") or {})
        if extracted.fee_amount is not None:
            fee["amount"] = extracted.fee_amount
            if fee.get("status") in (None, "none", "not_mentioned"):
                fee["status"] = "required"
        elif extracted.fee_status:
            fee["status"] = extracted.fee_status
        if extracted.fee_raw:
            fee["raw"] = extracted.fee_raw
        offering["fee"] = fee
    elif change.field == "mode":
        offering["mode"] = change.proposed
    elif change.field == "loc":
        locs = deepcopy(offering.get("loc") or [])
        if change.index is None:
            locs.append({
                "city": change.proposed,
                "kind": "activity_site",
                "raw": change.raw or change.excerpt,
            })
            index = len(locs) - 1
        else:
            index = change.index
        loc = locs[index]
        previous_city = loc.get("city")
        loc["city"] = change.proposed
        if extracted.location_state:
            loc["state"] = extracted.location_state
        if extracted.location_zip:
            loc["zip"] = extracted.location_zip
        if change.raw:
            loc["raw"] = change.raw
        if previous_city and previous_city.casefold() != str(change.proposed).casefold():
            loc.pop("latitude", None)
            loc.pop("longitude", None)
        if "kind" not in loc:
            loc["kind"] = "activity_site"
        locs[index] = loc
        offering["loc"] = locs
    elif change.field in ("sched.start", "sched.end"):
        sched = deepcopy(offering.get("sched") or {})
        key = "start" if change.field.endswith("start") else "end"
        sched[key] = datefact(change.proposed, change.raw or change.excerpt)
        offering["sched"] = sched
    return offering


def apply_material_changes(program, offering, changes, extracted):
    proposed_program = deepcopy(program)
    proposed_offering = deepcopy(offering)
    for change in changes:
        _apply_change(proposed_offering, change, extracted)
    return proposed_program, proposed_offering


def next_offering_id(program_id, cycle_label):
    """Stable id for a program and cycle. It does not depend on which source found it."""
    return f"{program_id}--{cycle_key(cycle_label) or 'next'}"


def approved_offerings_for_cycle(store, program_id, cycle_label):
    """Approved offerings of this program whose cycle key matches."""
    from review.store import approved_facts
    wanted = cycle_key(cycle_label)
    if not wanted:
        return []
    found = []
    for oid in store.get("approved", {}):
        program, offering = approved_facts(store, oid)
        if not program or program.get("pid") != program_id or not offering:
            continue
        if cycle_key(offering.get("cycle_label")) == wanted:
            found.append((oid, program, offering))
    return found


def stable_program(program):
    """Carry identity forward. Drop prior-cycle evidence quotes."""
    kept = deepcopy(program)
    kept.pop("evidence", None)
    return kept


def build_next_offering(extracted, new_oid):
    """Only fields with their own excerpt are populated. Qualifiers are not inferred."""
    label = normalize_cycle(extracted.cycle_label) or extracted.cycle_label
    excerpts = {}
    offering = {
        "oid": new_oid,
        "offering_id": new_oid,
        "cycle_label": label,
    }
    if extracted.cycle_excerpt:
        excerpts["cycle_label"] = extracted.cycle_excerpt
        if "school year" in (label or "").lower():
            offering["cycle_kind"] = "academic_year"
        else:
            offering["cycle_kind"] = "annual"
        excerpts["cycle_kind"] = extracted.cycle_excerpt
        if extracted.cycle_announced:
            offering["ann"] = "announced"
            excerpts["ann"] = extracted.cycle_excerpt
    if extracted.deadline and extracted.deadline_excerpt:
        kind = "final" if extracted.deadline_is_final else None
        offering["app"] = {"deadlines": [datefact(
            extracted.deadline, extracted.deadline_raw or extracted.deadline_excerpt, kind,
        )]}
        excerpts["app.deadlines"] = extracted.deadline_excerpt
    if extracted.opens and extracted.opens_excerpt:
        offering.setdefault("app", {})["opens"] = datefact(extracted.opens, extracted.opens_raw or extracted.opens_excerpt)
        excerpts["app.opens"] = extracted.opens_excerpt
    if extracted.pay_min is not None and extracted.pay_excerpt:
        comp = {
            "status": "provided",
            "items": [{"kind": "wage", "min": extracted.pay_min, "unit": "hour", "raw": extracted.pay_excerpt}],
        }
        if extracted.pay_guaranteed:
            comp["guaranteed"] = True
        offering["comp"] = comp
        excerpts["comp"] = extracted.pay_excerpt
    elif extracted.pay_unpaid and extracted.pay_excerpt:
        offering["comp"] = {"status": "none", "raw": "unpaid"}
        excerpts["comp"] = extracted.pay_excerpt
    if extracted.grades and extracted.grades_excerpt:
        raw = extracted.grades_raw or ""
        grades = {"values": list(extracted.grades), "raw": raw}
        grades["basis"] = "rising_fall" if "rising" in raw.lower() else "unknown"
        offering["grades"] = grades
        excerpts["grades"] = extracted.grades_excerpt
    if extracted.fee_excerpt and (extracted.fee_status or extracted.fee_amount is not None):
        fee = {}
        if extracted.fee_status:
            fee["status"] = "required" if extracted.fee_amount is not None and extracted.fee_status == "provided" else extracted.fee_status
        if extracted.fee_amount is not None:
            fee["amount"] = extracted.fee_amount
        if extracted.fee_raw:
            fee["raw"] = extracted.fee_raw
        offering["fee"] = fee
        excerpts["fee"] = extracted.fee_excerpt
    if extracted.mode and extracted.mode_excerpt:
        offering["mode"] = extracted.mode
        excerpts["mode"] = extracted.mode_excerpt
    if extracted.location_city and extracted.location_excerpt:
        loc = {"city": extracted.location_city, "kind": "activity_site", "raw": extracted.location_raw}
        if extracted.location_state:
            loc["state"] = extracted.location_state
        if extracted.location_zip:
            loc["zip"] = extracted.location_zip
        if extracted.location_venue:
            loc["venue"] = extracted.location_venue
        offering["loc"] = [loc]
        excerpts["loc"] = extracted.location_excerpt
    if (extracted.start or extracted.end) and extracted.dates_excerpt:
        sched = {}
        if extracted.start:
            sched["start"] = datefact(extracted.start, extracted.dates_raw or extracted.start)
        if extracted.end:
            sched["end"] = datefact(extracted.end, extracted.dates_raw or extracted.end)
        offering["sched"] = sched
        excerpts["sched"] = extracted.dates_excerpt
    return offering, excerpts


def unstated_cycle_fields(prior_offering, proposed_offering):
    """Fields the new cycle page did not state. They stay off the candidate."""
    rows = []
    for key in CYCLE_DEPENDENT_KEYS:
        if proposed_offering.get(key) not in (None, {}, []):
            continue
        prior = (prior_offering or {}).get(key)
        if prior in (None, {}, [], ""):
            continue
        rows.append({
            "field": key,
            "prior_approved_value": prior,
            "proposed_value": None,
            "note": "not stated on the current source; not copied from the prior cycle",
        })
    return rows
