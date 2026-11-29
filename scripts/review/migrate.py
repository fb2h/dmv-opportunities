"""Import the private Master Excel into a review store.

The workbook is an import, not a second master. Nothing is approved.
Publishable rows become pending candidates. Historical rows stay in the
store for monitoring and are not given directory membership.

Do not commit the workbook or the resulting store when it contains private rows.
"""
from __future__ import annotations

import json
import os
import re
from copy import deepcopy
from urllib.parse import urlparse

from .stage import stage_observation
from .store import empty_store
from .xlsxutil import MAIN, NS, _read_rels, _read_shared_strings, _read_sheet

import zipfile
from xml.etree import ElementTree as ET


def _sheets(path):
    with zipfile.ZipFile(path) as zf:
        strings = _read_shared_strings(zf.read("xl/sharedStrings.xml")) if "xl/sharedStrings.xml" in zf.namelist() else []
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        rels = _read_rels(zf.read("xl/_rels/workbook.xml.rels"))
        out = {}
        for sheet in wb.findall(f"{{{MAIN}}}sheets/{{{MAIN}}}sheet"):
            name = sheet.attrib.get("name", "Sheet")
            rid = sheet.attrib.get("{%s}id" % NS["r"])
            target = rels.get(rid) or ""
            if target.startswith("/"):
                target = target.lstrip("/")
            elif not target.startswith("xl/"):
                target = "xl/" + target.lstrip("/")
            rows = _read_sheet(zf.read(target), strings)
            out[name] = _records(rows)
        return out


def _records(rows):
    header_at = None
    for i, row in enumerate(rows[:8]):
        cells = [str(c).strip() for c in row]
        if "Program ID" in cells or "Offering ID" in cells or "Metric" in cells:
            header_at = i
            break
    if header_at is None:
        return []
    headers = [str(c).strip() for c in rows[header_at]]
    records = []
    for row in rows[header_at + 1:]:
        rec = {}
        for i, header in enumerate(headers):
            if not header:
                continue
            rec[header] = row[i].strip() if i < len(row) and isinstance(row[i], str) else ("" if i >= len(row) else str(row[i]).strip())
        if any(rec.values()):
            records.append(rec)
    return records


def _github_ids(program_dir):
    if not program_dir or not os.path.isdir(program_dir):
        return set()
    return {name[:-5] for name in os.listdir(program_dir) if name.endswith(".json")}


def _split_list(value):
    if not value:
        return []
    parts = re.split(r"[,;]", value)
    return [part.strip() for part in parts if part.strip()]


def _grades(value):
    values = []
    for part in re.split(r"[, ]+", value or ""):
        if re.fullmatch(r"\d{1,2}", part) and 1 <= int(part) <= 12:
            values.append(str(int(part)))
    return values


def _datefact(value):
    if not value or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value[:10] if len(value) >= 10 else value):
        return None
    iso = value[:10]
    year, month, day = [int(part) for part in iso.split("-")]
    return {"date": iso, "year": year, "month": month, "day": day, "precision": "day", "certainty": "confirmed", "raw": value}


def _pay(status, detail):
    status = (status or "").strip().lower()
    detail = detail or ""
    if status in ("none", "unpaid", "no pay"):
        return {"status": "none", "raw": detail or "unpaid"}
    if status in ("not_mentioned", "not mentioned"):
        return {"status": "not_mentioned", "raw": detail}
    hourly = re.search(r"\$?\s*(\d+(?:\.\d+)?)\s*/\s*hour", detail, re.I)
    if status == "provided" and hourly:
        amount = float(hourly.group(1))
        return {
            "status": "provided",
            "raw": detail,
            "items": [{"kind": "wage", "min": amount, "unit": "hour", "raw": detail}],
        }
    if status == "provided":
        return {"status": "provided", "raw": detail}
    if status:
        return {"status": "unknown", "raw": detail or status}
    return {"status": "unknown"}


def _fee(status, detail):
    status = (status or "").strip().lower()
    detail = detail or ""
    if status in ("none", "no fee", "free"):
        return {"status": "none", "raw": detail or "no fee"}
    if status in ("not_mentioned", "not mentioned"):
        return {"status": "not_mentioned", "raw": detail}
    amount = re.search(r"\$\s*(\d+(?:\.\d+)?)", detail)
    if status == "required" and amount:
        value = float(amount.group(1))
        return {
            "status": "required",
            "raw": detail,
            "items": [{
                "kind": "other",
                "mandatory": True,
                "raw": detail,
                "amount": {"min": value, "max": value, "unit": "total", "raw": detail},
            }],
        }
    if status:
        return {"status": status if status in ("required", "conditional", "unknown") else "unknown", "raw": detail}
    return {"status": "unknown"}


def _offering(rec, locations):
    oid = rec.get("Offering ID") or ""
    grades = _grades(rec.get("Grades") or "")
    start = _datefact(rec.get("Start") or "")
    end = _datefact(rec.get("End") or "")
    deadline = _datefact(rec.get("Deadline / next action") or "")
    offering = {
        "oid": oid,
        "offering_id": oid,
        "program_id": rec.get("Program ID") or "",
        "cycle_label": rec.get("Cycle label") or "",
        "cycle_kind": rec.get("Cycle kind") or "unknown",
        "ann": "announced" if (rec.get("Announcement state") or "").lower() in ("announced", "ann") else (rec.get("Announcement state") or "unknown"),
        "summary": rec.get("Summary") or rec.get("Offering name") or "",
        "types": _split_list(rec.get("Opportunity types") or ""),
        "subjects": _split_list(rec.get("Subjects") or ""),
        "season": (rec.get("Season") or "unknown").strip() or "unknown",
        "mode": (rec.get("Delivery") or "unknown").strip() or "unknown",
        "housing": (rec.get("Housing") or "unknown").strip() or "unknown",
        "comp": _pay(rec.get("Pay status"), rec.get("Pay detail")),
        "fee": _fee(rec.get("Fee status"), rec.get("Fee detail")),
    }
    if grades:
        offering["grades"] = {"values": grades, "basis": rec.get("Grade basis") or "unknown", "raw": rec.get("Grades")}
    sched = {}
    if start:
        sched["start"] = start
    elif rec.get("Start"):
        sched["start_raw"] = rec.get("Start")
    if end:
        sched["end"] = end
    elif rec.get("End"):
        sched["end_raw"] = rec.get("End")
    if rec.get("Duration"):
        sched["dur_raw"] = rec.get("Duration")
    if rec.get("Hours/week"):
        sched["hpw_raw"] = rec.get("Hours/week")
    if sched:
        offering["sched"] = sched
    app = {"status": (rec.get("Application status") or "unknown").strip() or "unknown"}
    if rec.get("Route"):
        app["route"] = rec.get("Route")
    if deadline:
        app["deadlines"] = [{**deadline, "kind": "final"}]
    elif rec.get("Deadline / next action"):
        app["instructions"] = rec.get("Deadline / next action")
    offering["app"] = app
    locs = []
    for loc in locations.get(oid) or []:
        item = {"kind": "activity_site"}
        if loc.get("Venue"):
            item["venue"] = loc["Venue"]
        if loc.get("City"):
            item["city"] = loc["City"]
        if loc.get("State"):
            item["state"] = loc["State"]
        if loc.get("ZIP"):
            item["zip"] = loc["ZIP"]
        if loc.get("Address"):
            item["addr"] = loc["Address"]
        if loc.get("County/equivalent"):
            item["county"] = loc["County/equivalent"]
        kind = (loc.get("Address kind") or "").strip()
        if kind in ("activity_site", "confirmed_campus_approximation", "organization_reference", "to_be_assigned", "not_published", "unknown"):
            item["kind"] = kind
        locs.append(item)
    if locs:
        offering["loc"] = locs
    return offering


def _host(url):
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def migrate_master(path, program_dir=None, now="2026-09-08T00:00:00Z"):
    """Return (store, report). The store is not approved and is not written."""
    sheets = _sheets(path)
    programs = sheets.get("Programs") or []
    offerings = sheets.get("Offerings") or []
    sources = sheets.get("Sources") or []
    locations = {}
    for loc in sheets.get("Locations") or []:
        locations.setdefault(loc.get("Offering ID") or "", []).append(loc)
    github_ids = _github_ids(program_dir)
    store = empty_store()
    seen_programs = set()
    duplicate_programs = 0
    excel_ids = set()
    for rec in programs:
        pid = (rec.get("Program ID") or "").strip()
        if not pid:
            continue
        if pid in seen_programs:
            duplicate_programs += 1
            continue
        seen_programs.add(pid)
        excel_ids.add(pid)
        url = (rec.get("Program URL") or "").strip()
        store["programs"][pid] = {
            "pid": pid,
            "name": rec.get("Program name") or pid,
            "org": rec.get("Organization") or "",
            "org_type": rec.get("Org type") or "unknown",
            "host_state": "",
            "program_url": url,
            "status": rec.get("Program status") or "unknown",
            "recurrence": rec.get("Recurrence") or "unknown",
            "scope": rec.get("Scope status") or "unknown",
            "aliases": [],
            "sources": [],
        }
    source_count = 0
    for rec in sources:
        pid = (rec.get("Program ID") or "").strip()
        url = (rec.get("URL") or "").strip()
        if pid not in store["programs"] or not url.startswith("http"):
            continue
        source_count += 1
        store["programs"][pid].setdefault("sources", []).append({
            "sid": rec.get("Source ID") or f"{pid}-src",
            "url": url,
            "title": store["programs"][pid].get("name") or pid,
            "publisher": store["programs"][pid].get("org") or "",
            "auth": (rec.get("Authority") or "unknown").strip() or "unknown",
            "roles": [rec.get("Role") or "program_detail"],
            "offering_id": rec.get("Offering ID") or "",
            "host": _host(url),
        })
        if not store["programs"][pid].get("program_url"):
            store["programs"][pid]["program_url"] = url
    seen_offerings = set()
    duplicate_offerings = 0
    historical = 0
    candidates = 0
    skipped_no_url = 0
    publish_ids = []
    for rec in offerings:
        oid = (rec.get("Offering ID") or "").strip()
        pid = (rec.get("Program ID") or "").strip()
        if not oid or not pid or pid not in store["programs"]:
            continue
        if oid in seen_offerings:
            duplicate_offerings += 1
            continue
        seen_offerings.add(oid)
        offering = _offering(rec, locations)
        store["offerings"][oid] = offering
        decision = (rec.get("Public decision") or "").strip().lower()
        if decision != "publish":
            historical += 1
            continue
        program = store["programs"][pid]
        url = program.get("program_url") or ""
        if not url.startswith("http"):
            skipped_no_url += 1
            continue
        publish_ids.append(oid)
    github_report = _import_github(store, program_dir, set(publish_ids), now)
    queued_ids = set()
    for oid in publish_ids:
        offering = store["offerings"][oid]
        program = store["programs"][offering["program_id"]]
        if _queue(store, program, offering, program.get("program_url") or "", now):
            candidates += 1
            queued_ids.add(oid)
    excel_oids = set(seen_offerings)
    for oid, offering in list(store["offerings"].items()):
        if oid in queued_ids or oid in publish_ids or (oid in excel_oids and oid not in publish_ids):
            continue
        if not _eligible(offering):
            continue
        program = store["programs"].get(offering.get("program_id"))
        if not program:
            continue
        if _queue(store, program, offering, program.get("program_url") or "", now):
            candidates += 1
            github_report["github_candidates"] += 1
    report = {
        "excel_programs": len(excel_ids),
        "excel_offerings": len(seen_offerings),
        "excel_sources_with_url": source_count,
        "github_program_files": len(github_ids),
        "matched_program_ids": len(excel_ids & github_ids),
        "excel_only_programs": len(excel_ids - github_ids),
        "github_only_programs": len(github_ids - excel_ids),
        "duplicate_programs_skipped": duplicate_programs,
        "duplicate_offerings_skipped": duplicate_offerings,
        "historical_or_unpublished_kept": historical,
        "pending_candidates": candidates,
        "publishable_without_url": skipped_no_url,
        "approved_by_migration": len(store.get("approved") or {}),
        "memberships_assigned": len(store.get("memberships") or {}),
        "union_program_ids": len(store.get("programs") or {}),
        "conflicts": len(store.get("conflicts") or []),
        "private_unmapped_programs": len(store.get("private_unmapped") or {}),
        "github_offerings_imported": github_report["github_offerings"],
        "github_candidates": github_report["github_candidates"],
    }
    return store, report


def _load_github(program_dir):
    records = {}
    if not program_dir or not os.path.isdir(program_dir):
        return records
    for name in sorted(os.listdir(program_dir)):
        if not name.endswith(".json"):
            continue
        with open(os.path.join(program_dir, name), encoding="utf-8") as fh:
            records[name[:-5]] = json.load(fh)
    return records


def _conflict(store, program_id, offering_id, field, excel_value, github_value):
    store.setdefault("conflicts", []).append({
        "program_id": program_id,
        "offering_id": offering_id or "",
        "field": field,
        "excel": excel_value if isinstance(excel_value, str) else json.dumps(excel_value, ensure_ascii=False, sort_keys=True)[:180],
        "github": github_value if isinstance(github_value, str) else json.dumps(github_value, ensure_ascii=False, sort_keys=True)[:180],
    })


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _keep(store, program_id, offering_id, field, excel_value, github_value):
    """Keep one value and flag a real disagreement. Empty does not erase the other."""
    excel_text = _text(excel_value)
    github_text = _text(github_value)
    if not excel_text:
        return github_value
    if not github_text or excel_text == github_text:
        return excel_value
    _conflict(store, program_id, offering_id, field, excel_text, github_text)
    return excel_value


def _from_github_offering(off, pid):
    oid = off.get("oid") or ""
    offering = {
        "oid": oid,
        "offering_id": oid,
        "program_id": pid,
        "cycle_label": off.get("cycle_label") or "",
        "cycle_kind": off.get("cycle_kind") or "unknown",
        "ann": off.get("ann") or "unknown",
        "summary": off.get("summary") or "",
        "types": list(off.get("types") or []),
        "subjects": list(off.get("subjects") or []),
        "season": off.get("season") or "unknown",
        "mode": off.get("mode") or "unknown",
        "housing": off.get("housing") or "unknown",
        "comp": deepcopy(off.get("comp") or {"status": "unknown"}),
        "fee": deepcopy(off.get("fee") or {"status": "unknown"}),
        "public": bool(off.get("public")),
    }
    for key in ("grades", "sched", "app", "age", "loc"):
        if off.get(key):
            offering[key] = deepcopy(off[key])
    return offering


def _eligible(offering):
    label = offering.get("cycle_label") or ""
    if re.search(r"2026\s*[-–]\s*2027|Summer 2027|Fall 2026|Spring 2027", label):
        return True
    return bool(offering.get("public")) and "2025-2026" not in label and "2025–2026" not in label


def _queue(store, program, offering, url, now):
    if not url.startswith("http"):
        return False
    observation = {
        "observation_id": f"obs-import-{offering['oid']}",
        "program_id": program["pid"],
        "offering_id": offering["oid"],
        "source_id": f"{program['pid']}-import",
        "observed_at": now,
        "outcome": "new_assignment",
        "source_authority": "unknown",
        "extracted_text": offering.get("summary") or program.get("name") or "",
        "official_links": [url],
        "excerpts": [offering.get("summary") or "Stored facts from the program record."],
    }
    staged = stage_observation(store, observation, deepcopy(program), deepcopy(offering), now=now)
    return bool(staged.get("candidate_id"))


def _merge_locations(store, pid, oid, excel_locs, github_locs):
    if not github_locs:
        return excel_locs
    if not excel_locs:
        return deepcopy(github_locs)
    excel_city = _text((excel_locs[0] or {}).get("city")).casefold()
    github_city = _text((github_locs[0] or {}).get("city")).casefold()
    if excel_city and github_city and excel_city != github_city:
        _conflict(store, pid, oid, "location.city", excel_locs[0].get("city"), github_locs[0].get("city"))
        cleaned = deepcopy(excel_locs)
        for loc in cleaned:
            for key in ("latitude", "longitude", "geocode", "geocode_precision"):
                loc.pop(key, None)
        return cleaned
    merged = deepcopy(excel_locs)
    github = github_locs[0]
    current = merged[0]
    for key in ("latitude", "longitude", "venue", "addr", "zip", "county", "state"):
        if current.get(key) in (None, "") and github.get(key) not in (None, ""):
            current[key] = github[key]
    return merged


def _import_github(store, program_dir, publish_ids, now):
    del now
    added = 0
    for pid, rec in _load_github(program_dir).items():
        unmapped = {}
        for key in ("lane", "imported_from", "aliases"):
            if rec.get(key) not in (None, "", []):
                unmapped[key] = rec.get(key)
        evidence = rec.get("evidence") or []
        if evidence:
            unmapped["evidence"] = evidence
        if unmapped:
            store.setdefault("private_unmapped", {})[pid] = unmapped
        github_program = {
            "pid": rec.get("pid") or pid,
            "name": rec.get("name") or pid,
            "org": rec.get("org") or "",
            "org_type": rec.get("org_type") or "unknown",
            "host_state": rec.get("host_state") or "",
            "program_url": rec.get("program_url") or "",
            "status": rec.get("status") or "unknown",
            "recurrence": rec.get("recurrence") or "unknown",
            "scope": rec.get("scope") or "unknown",
            "aliases": list(rec.get("aliases") or []),
            "sources": [],
        }
        for src in rec.get("sources") or []:
            url = src.get("url") or ""
            if not url.startswith("http"):
                continue
            github_program["sources"].append({
                "sid": src.get("sid") or f"{pid}-src",
                "url": url,
                "title": src.get("title") or github_program["name"],
                "publisher": src.get("publisher") or github_program["org"],
                "auth": src.get("auth") or "unknown",
                "roles": list(src.get("roles") or ["program_detail"]),
                "host": _host(url),
            })
        offerings = [_from_github_offering(off, pid) for off in rec.get("offerings") or [] if off.get("oid")]
        if pid not in store["programs"]:
            store["programs"][pid] = github_program
            for offering in offerings:
                store["offerings"][offering["oid"]] = offering
                added += 1
            continue
        current = store["programs"][pid]
        for field in ("name", "org", "org_type", "program_url", "status", "recurrence", "scope"):
            current[field] = _keep(store, pid, "", field, current.get(field), github_program.get(field))
        if not current.get("host_state"):
            current["host_state"] = github_program.get("host_state") or ""
        known_urls = {src.get("url") for src in current.get("sources") or []}
        for src in github_program["sources"]:
            if src["url"] not in known_urls:
                current.setdefault("sources", []).append(src)
                known_urls.add(src["url"])
        for offering in offerings:
            oid = offering["oid"]
            if oid not in store["offerings"]:
                store["offerings"][oid] = offering
                added += 1
                continue
            existing = store["offerings"][oid]
            excel_decision_unpublished = oid not in publish_ids
            if offering.get("public") and excel_decision_unpublished and existing.get("cycle_label"):
                _conflict(store, pid, oid, "public_decision", "not published from Excel", "github public true")
            for field in ("summary", "cycle_label", "mode", "season"):
                existing[field] = _keep(store, pid, oid, field, existing.get(field), offering.get(field))
            existing["loc"] = _merge_locations(store, pid, oid, existing.get("loc") or [], offering.get("loc") or [])
            for field in ("grades", "comp", "fee", "sched", "app", "age"):
                if not existing.get(field) and offering.get(field):
                    existing[field] = deepcopy(offering[field])
    return {"github_offerings": added, "github_candidates": 0}


def inventory_from_store(store):
    """Known official sources already stored on programs. Not a discovery list."""
    inventory = []
    seen = set()
    for pid, program in (store.get("programs") or {}).items():
        offering_ids = [oid for oid, off in (store.get("offerings") or {}).items() if off.get("program_id") == pid]
        fallback = offering_ids[0] if offering_ids else pid
        for src in program.get("sources") or []:
            url = src.get("url") or ""
            if not url.startswith("http"):
                continue
            sid = src.get("sid") or f"{pid}-src"
            if sid in seen:
                continue
            seen.add(sid)
            host = src.get("host") or _host(url)
            inventory.append({
                "source_id": sid,
                "program_id": pid,
                "offering_id": src.get("offering_id") or fallback,
                "url": url,
                "allowed_hosts": [host] if host else [],
                "source_authority": src.get("auth") or "unknown",
                "title": program.get("name") or pid,
            })
    return inventory
