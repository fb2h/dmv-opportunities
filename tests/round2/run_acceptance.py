#!/usr/bin/env python3
"""Round 2 MVP acceptance. Offline fixtures only.

Retired in Round 2.2 because the monitor no longer creates factual candidates
from regex extraction. Those checks required the old extractor to invent a
deadline, grade, pay, cancellation, or next cycle. The operator now reads the
text diff and types any facts. The retired ids are R2-02, R2-03, R2-07 through
R2-15, and R2-18 through R2-40. The regex half of R2-POLICY was not restored.
Dry-run, robots, unexpected redirects, and bounded retries are restored below
because they protect retrieval, not fact extraction.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sys
import tempfile
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from monitor.cli import main as monitor_main
from monitor.fetch import FixtureFetcher, LiveFetcher, MAX_RETRIES, USER_AGENT, robots_disallows
from monitor.run import run_monitor
from monitor.snapshots import SnapshotStore
from review.catalog import build_catalog_document, cost_value, pay_value, public_location
from review.fixtures import HARBOR_OID_2526, HARBOR_PID, RIVER_OID, RIVER_PID, seed_store
from review.store import approved_facts, store_path
from review.workbook import export_workbook, import_workbook, set_decisions, set_source_fields
from review.xlsxutil import read_xlsx, write_xlsx

CATALOG = ROOT / "site" / "data" / "catalog.json"
CATALOG_SHA = "ac94514accac4774bf33f109d8e8a80da52f512e78284d626e6591835247f1cb"
RIVER_URL = "https://example.test/river-lab"
HARBOR_URL = "https://example.test/harbor"

RIVER = {
    "source_id": "river-official",
    "program_id": RIVER_PID,
    "offering_id": RIVER_OID,
    "url": RIVER_URL,
    "allowed_hosts": ["example.test"],
    "source_authority": "first_party",
    "title": "River Lab Summer Internship",
}
HARBOR = {
    "source_id": "harbor-official",
    "program_id": HARBOR_PID,
    "offering_id": HARBOR_OID_2526,
    "url": HARBOR_URL,
    "allowed_hosts": ["example.test"],
    "source_authority": "first_party",
    "title": "Harbor Museum Teen Docents",
}


def page(lines, title="River Lab Summer Internship"):
    body = "\n".join(f"<p>{line}</p>" for line in lines)
    return (
        "<html><head><title>%s</title><script>window.__x=1</script></head>"
        "<body><nav>Home</nav><main><h1>%s</h1>%s</main>"
        "<footer>Copyright 2026</footer></body></html>"
    ) % (title, title, body)


RIVER_LINES = [
    "Cycle: Summer 2026",
    "Pay: $15/hour",
    "Applications due March 15, 2026",
    "Program runs June 15, 2026 to August 7, 2026",
    "Eligible grades: rising grades 10-12",
    "Delivery: in person",
    "Fee: no fee",
    "Location: River Lab, Bladensburg, MD",
]
RIVER_CHANGED = [
    "Cycle: Summer 2026",
    "Pay: $18/hour",
    "Applications due April 1, 2026",
    "Program runs June 15, 2026 to August 15, 2026",
    "Eligible grades: rising grades 9-12",
    "Delivery: virtual",
    "Fee: $40",
    "Location: River Lab, Alexandria, VA",
]


def html_page(url, lines, title="River Lab Summer Internship"):
    return {url: {"status": 200, "body": page(lines, title), "content_type": "text/html; charset=utf-8"}}


def one(report):
    return report["sources"][0]


def run(store, source, pages, snaps, now):
    return run_monitor(store, [source], FixtureFetcher(pages), snaps, now=now)


def snap(tmp, name):
    path = Path(tmp) / name
    path.mkdir(parents=True, exist_ok=True)
    return SnapshotStore(str(path))


def open_items(store):
    return [item for item in store.get("source_reviews") or [] if item.get("status") in ("open", "held")]


def revision_record(store, revision_id):
    for rev in store["revisions"]:
        if rev.get("revision_id") == revision_id:
            return rev
    return None


class Runner:
    def __init__(self, tmp):
        self.tmp = tmp
        self.results = []
        self.demo = []

    def check(self, sid, title, cond, detail=""):
        ok = bool(cond)
        self.results.append({"id": sid, "title": title, "ok": ok, "detail": "" if ok else (detail or "failed")})
        print(f"  [{'PASS' if ok else 'FAIL'}] {sid} {title}" + ("" if ok else f" — {detail}"))

    def run_all(self):
        self.mvp_01_unchanged()
        self.mvp_02_text_change()
        self.mvp_03_no_duplicate()
        self.mvp_04_harmless()
        self.mvp_05_update_and_approve()
        self.mvp_06_new_cycle()
        self.mvp_07_unsupported()
        self.mvp_08_diffs_visible()
        self.mvp_09_remains_after_end()
        self.mvp_10_stale_and_repeat()
        self.mvp_11_location()
        self.mvp_12_unapproved_history()
        self.mvp_13_stale_source_row()
        self.mvp_14_dry_run()
        self.mvp_15_robots()
        self.mvp_16_redirect()
        self.mvp_17_retries()
        self.mvp_freeze()
        self.demo = self.demonstrate()
        passed = sum(1 for item in self.results if item["ok"])
        failed = len(self.results) - passed
        print(f"\n{passed} passed / {failed} failed / {len(self.results)} checks")
        out = ROOT / "testdata" / "round2"
        out.mkdir(parents=True, exist_ok=True)
        (out / "acceptance_report.json").write_text(
            json.dumps({"passed": passed, "failed": failed, "results": self.results}, indent=2) + "\n",
            encoding="utf-8",
        )
        return failed == 0

    def mvp_01_unchanged(self):
        store = seed_store()
        snaps = snap(self.tmp, "m1")
        pages = html_page(RIVER_URL, RIVER_LINES)
        before = len(store["candidates"])
        run(store, RIVER, pages, snaps, "2026-06-01T00:00:00Z")
        self._resolve_open(store, "no_material_change", "2026-06-01T01:00:00Z")
        second = run(store, RIVER, pages, snaps, "2026-06-02T00:00:00Z")
        self.check(
            "MVP-01",
            "An unchanged webpage generates no new review work",
            one(second)["classification"] == "unchanged" and not one(second)["queued"] and not open_items(store)
            and len(store["candidates"]) == before,
            one(second)["classification"],
        )

    def mvp_02_text_change(self):
        store = seed_store()
        snaps = snap(self.tmp, "m2")
        run(store, RIVER, html_page(RIVER_URL, RIVER_LINES), snaps, "2026-06-01T00:00:00Z")
        self._resolve_open(store, "no_material_change", "2026-06-01T01:00:00Z")
        changed = run(store, RIVER, html_page(RIVER_URL, RIVER_CHANGED), snaps, "2026-06-03T00:00:00Z")
        detail = one(changed)
        item = open_items(store)[0] if open_items(store) else {}
        ok = (
            detail["classification"] == "text_changed"
            and "April 1, 2026" in detail["added_text"]
            and "March 15, 2026" in detail["removed_text"]
            and item.get("program_name") == "River Lab Summer Internship"
            and item.get("official_url") == RIVER_URL
            and item.get("detected_at") == "2026-06-03T00:00:00Z"
            and not store["candidates"]
        )
        self.check("MVP-02", "A changed webpage shows the added and removed text", ok, detail["added_text"][:180])

    def mvp_03_no_duplicate(self):
        store = seed_store()
        snaps = snap(self.tmp, "m3")
        pages = html_page(RIVER_URL, RIVER_CHANGED)
        run(store, RIVER, pages, snaps, "2026-06-03T00:00:00Z")
        second = run(store, RIVER, pages, snaps, "2026-06-04T00:00:00Z")
        self.check(
            "MVP-03",
            "Repeating the same page does not create a second review item",
            one(second)["classification"] == "unchanged" and len(open_items(store)) == 1 and not store["candidates"],
            f"open={len(open_items(store))} class={one(second)['classification']}",
        )

    def mvp_04_harmless(self):
        store = seed_store()
        snaps = snap(self.tmp, "m4")
        pages = html_page(RIVER_URL, RIVER_CHANGED)
        run(store, RIVER, pages, snaps, "2026-06-03T00:00:00Z")
        before = approved_facts(store, RIVER_OID)[1]
        self._resolve_open(store, "no_material_change", "2026-06-03T02:00:00Z")
        again = run(store, RIVER, pages, snaps, "2026-06-05T00:00:00Z")
        after = approved_facts(store, RIVER_OID)[1]
        self.check(
            "MVP-04",
            "Ryan can resolve a harmless change without touching approved facts",
            not open_items(store) and one(again)["classification"] == "unchanged" and after == before,
            one(again)["classification"],
        )

    def mvp_05_update_and_approve(self):
        store, workbook, review_id = self._changed_river("m5")
        edited = set_source_fields(workbook, {review_id: {
            "Action": "Update existing opportunity",
            "deadline": "2026-04-01",
            "activity_start": "2026-06-15",
            "activity_end": "2026-08-15",
            "grades": "9, 10, 11, 12",
            "pay": "18/hour",
            "fee": "40",
            "location": "Alexandria",
            "state": "VA",
            "mode": "virtual",
            "summary": "Paid summer internship. Applications due April 1, 2026.",
            "Review notes": "Ryan typed the facts shown on the page",
        }})
        store, _notes, results = import_workbook(store, edited, now="2026-06-04T00:00:00Z")
        created = next(item for item in results if item.get("status") == "candidate_created")
        shown = export_workbook(store)[0]
        review = read_xlsx(shown)["Review"][0]
        proposed = review["proposed_material_facts"]
        needed = ["Alexandria", "virtual", "2026-04-01", "2026-08-15", "18", "40", "9"]
        missing = [bit for bit in needed if bit not in proposed]
        approved_book = set_decisions(shown, {created["candidate_id"]: {"Decision": "Approve", "Review notes": "approved"}})
        old_revision = store["approved"][RIVER_OID]["revision_id"]
        store, _notes, approved = import_workbook(store, approved_book, now="2026-06-05T00:00:00Z")
        offering = approved_facts(store, RIVER_OID)[1]
        deadline = offering["app"]["deadlines"][0]["date"]
        loc = (offering.get("loc") or [{}])[0]
        ok = (
            not missing
            and approved[0]["status"] == "accepted"
            and deadline == "2026-04-01"
            and offering.get("mode") == "virtual"
            and loc.get("city") == "Alexandria"
            and loc.get("state") == "VA"
            and "addr" not in loc
            and "zip" not in loc
            and "latitude" not in loc
            and pay_value(offering.get("comp")) == "with_pay"
            and cost_value(offering.get("fee")) == "program_fee"
            and revision_record(store, old_revision)["record"]["offering"]["app"]["deadlines"][0]["date"] == "2026-03-15"
        )
        self.check("MVP-05", "Ryan can enter a factual update and approve that exact revision", ok, f"missing={missing} deadline={deadline}")

    def mvp_06_new_cycle(self):
        store = seed_store()
        snaps = snap(self.tmp, "m6")
        historical = deepcopy(approved_facts(store, HARBOR_OID_2526)[1])
        lines = ["Cycle: 2025-2026 school year", "Unpaid teen docents."]
        run(store, HARBOR, html_page(HARBOR_URL, lines, "Harbor Museum Teen Docents"), snaps, "2026-07-01T00:00:00Z")
        self._resolve_open(store, "no_material_change", "2026-07-01T01:00:00Z")
        new_lines = ["Announcing the 2026-2027 school year.", "Applications due August 1, 2026."]
        run(store, HARBOR, html_page(HARBOR_URL, new_lines, "Harbor Museum Teen Docents"), snaps, "2026-07-02T00:00:00Z")
        review_id = open_items(store)[0]["review_id"]
        book = export_workbook(store)[0]
        edited = set_source_fields(book, {review_id: {
            "Action": "Add new annual cycle or opportunity",
            "cycle_label": "2026-2027 school year",
            "deadline": "2026-08-01",
        }})
        store, _notes, results = import_workbook(store, edited, now="2026-07-03T00:00:00Z")
        created = next(item for item in results if item.get("status") == "candidate_created")
        cand = store["candidates"][created["candidate_id"]]
        proposed = revision_record(store, cand["proposed_revision_id"])["record"]["offering"]
        shown = export_workbook(store)[0]
        approved_book = set_decisions(shown, {cand["candidate_id"]: {"Decision": "Approve", "Review notes": "new cycle"}})
        store, _notes, approved = import_workbook(store, approved_book, now="2026-07-04T00:00:00Z")
        old = approved_facts(store, HARBOR_OID_2526)[1]
        new = approved_facts(store, cand["offering_id"])[1]
        blob = json.dumps(proposed)
        ok = (
            approved[0]["status"] == "accepted"
            and old["cycle_label"] == historical["cycle_label"]
            and old.get("summary") == historical.get("summary")
            and new.get("cycle_label") == "2026-2027 school year"
            and new["app"]["deadlines"][0]["date"] == "2026-08-01"
            and "unpaid" not in blob.lower()
            and cand["offering_id"] != HARBOR_OID_2526
        )
        self.check("MVP-06", "A new annual cycle does not overwrite the historical offering", ok, cand.get("offering_id"))

    def mvp_07_unsupported(self):
        store = seed_store()
        snaps = snap(self.tmp, "m7")
        before = deepcopy(approved_facts(store, RIVER_OID)[1])
        member = deepcopy(store["memberships"][RIVER_OID])
        pdf = {RIVER_URL: {"status": 200, "body": b"%PDF-1.4\n1 0 obj\n<<>>\nstream\nBT (Applications due April 1, 2026) Tj ET\nendstream", "content_type": "application/pdf"}}
        first = run(store, RIVER, pdf, snaps, "2026-06-01T00:00:00Z")
        second = run(store, RIVER, pdf, snaps, "2026-06-02T00:00:00Z")
        failed = run(store, HARBOR, {HARBOR_URL: {"error": "timeout"}}, snaps, "2026-06-03T00:00:00Z")
        again = run(store, HARBOR, {HARBOR_URL: {"error": "timeout"}}, snaps, "2026-06-04T00:00:00Z")
        after = approved_facts(store, RIVER_OID)[1]
        fails = [item for item in store.get("source_reviews") or [] if item.get("kind") == "unsupported"]
        ok = (
            one(first)["classification"] == "unsupported"
            and not one(second)["queued"]
            and one(failed)["classification"] == "unsupported"
            and not one(again)["queued"]
            and len(fails) == 2
            and after == before
            and store["memberships"][RIVER_OID] == member
            and after.get("reported_lifecycle") != "cancelled"
            and not store["candidates"]
        )
        self.check("MVP-07", "PDFs and fetch failures do not change approved facts or duplicate rows", ok, f"fails={len(fails)} queued={one(second)['queued']}")

    def mvp_08_diffs_visible(self):
        store, workbook, review_id = self._changed_river("m8")
        edited = set_source_fields(workbook, {review_id: {
            "Action": "Update existing opportunity",
            "deadline": "2026-04-01",
            "activity_end": "2026-08-15",
            "grades": "9, 10, 11, 12",
            "pay": "18/hour",
            "fee": "40",
            "location": "Alexandria",
            "mode": "virtual",
        }})
        store, _notes, results = import_workbook(store, edited, now="2026-06-04T00:00:00Z")
        created = next(item for item in results if item.get("status") == "candidate_created")
        row = read_xlsx(export_workbook(store)[0])["Review"][0]
        text = row["old_material_facts"] + "\n" + row["proposed_material_facts"]
        needed = ["mode:", "location:", "pay:", "fee:", "schedule:", "application:", "grades:"]
        missing = [bit for bit in needed if bit not in text]
        self.check(
            "MVP-08",
            "The approval sheet shows mode, location, dates, grades, pay, and fee",
            not missing and row["candidate_id"] == created["candidate_id"] and "15" in row["old_material_facts"],
            str(missing),
        )

    def mvp_09_remains_after_end(self):
        store = seed_store()
        catalog, _skipped = build_catalog_document(store, date(2027, 1, 1), "2027-01-01T00:00:00Z", release_id="mvp-end")
        found = None
        for program in catalog["programs"]:
            for offering in program["offerings"]:
                if offering.get("offering_id") == RIVER_OID:
                    found = offering
        self.check(
            "MVP-09",
            "An approved offering stays in the test catalog after its end date",
            found is not None and found.get("lifecycle_status") == "completed" and RIVER_OID in store["memberships"],
            str(None if not found else found.get("lifecycle_status")),
        )

    def mvp_10_stale_and_repeat(self):
        store, workbook, review_id = self._changed_river("m10")
        edited = set_source_fields(workbook, {review_id: {"Action": "Update existing opportunity", "deadline": "2026-04-01"}})
        store, _notes, results = import_workbook(store, edited, now="2026-06-04T00:00:00Z")
        created = next(item for item in results if item.get("status") == "candidate_created")
        shown = export_workbook(store)[0]
        sheets = read_xlsx(shown)
        tampered = deepcopy(sheets["Review"][0])
        tampered["candidate_fingerprint"] = "0" * 64
        tampered["Decision"] = "Approve"
        from review.workbook import rewrite_review_rows
        _store, _notes, stale = import_workbook(store, rewrite_review_rows([tampered]), now="2026-06-04T01:00:00Z")
        good = set_decisions(shown, {created["candidate_id"]: {"Decision": "Approve", "Review notes": "ok"}})
        store, _notes, first = import_workbook(store, good, now="2026-06-05T00:00:00Z")
        store, _notes, second = import_workbook(store, good, now="2026-06-05T01:00:00Z")
        self.check(
            "MVP-10",
            "A stale fingerprint is rejected and a repeated approval does not apply twice",
            stale[0]["status"] == "stale"
            and first[0]["status"] == "accepted"
            and second[0]["status"] == "already_applied"
            and approved_facts(store, RIVER_OID)[1]["app"]["deadlines"][0]["date"] == "2026-04-01",
            f"stale={stale[0]['status']} second={second[0]['status']}",
        )

    def mvp_11_location(self):
        store, workbook, review_id = self._changed_river("m11")
        edited = set_source_fields(workbook, {review_id: {
            "Action": "Update existing opportunity",
            "location": "Alexandria",
            "state": "VA",
        }})
        store, _notes, results = import_workbook(store, edited, now="2026-06-04T00:00:00Z")
        created = next(item for item in results if item.get("status") == "candidate_created")
        row = read_xlsx(export_workbook(store)[0])["Review"][0]
        proposed = revision_record(store, store["candidates"][created["candidate_id"]]["proposed_revision_id"])["record"]["offering"]
        loc = proposed["loc"][0]
        published = public_location(loc)
        old = row["old_material_facts"]
        new = row["proposed_material_facts"]
        ok = (
            loc.get("city") == "Alexandria"
            and loc.get("state") == "VA"
            and "addr" not in loc
            and "zip" not in loc
            and "latitude" not in loc
            and "longitude" not in loc
            and published["distance_eligible"] is False
            and published["latitude"] is None
            and "20710" in old
            and "38.939" in old
            and "Alexandria" in new
            and "VA" in new
            and "20710" not in new
            and "38.939" not in new
        )
        self.check("MVP-11", "A new city and state clear the old street, ZIP, and coordinates", ok, json.dumps(loc))

    def mvp_12_unapproved_history(self):
        store = seed_store()
        historical = deepcopy(store["offerings"][HARBOR_OID_2526])
        del store["approved"][HARBOR_OID_2526]
        snaps = snap(self.tmp, "m12")
        lines = ["Announcing the 2026-2027 school year.", "Applications due August 1, 2026."]
        run(store, HARBOR, html_page(HARBOR_URL, lines, "Harbor Museum Teen Docents"), snaps, "2026-07-02T00:00:00Z")
        review_id = open_items(store)[0]["review_id"]
        edited = set_source_fields(export_workbook(store)[0], {review_id: {
            "Action": "Add new annual cycle or opportunity",
            "cycle_label": "2026-2027 school year",
            "deadline": "2026-08-01",
        }})
        store, _notes, results = import_workbook(store, edited, now="2026-07-03T00:00:00Z")
        created = next(item for item in results if item.get("status") == "candidate_created")
        cand = store["candidates"][created["candidate_id"]]
        proposed = revision_record(store, cand["proposed_revision_id"])["record"]["offering"]
        approved_book = set_decisions(export_workbook(store)[0], {cand["candidate_id"]: {"Decision": "Approve", "Review notes": "new cycle"}})
        store, _notes, approved = import_workbook(store, approved_book, now="2026-07-04T00:00:00Z")
        catalog, _skipped = build_catalog_document(store, date(2026, 9, 1), "2026-09-01T00:00:00Z", release_id="hist")
        listed = []
        for program in catalog["programs"]:
            for offering in program["offerings"]:
                listed.append(offering.get("offering_id"))
        kept = store["offerings"][HARBOR_OID_2526]
        blob = json.dumps(proposed)
        ok = (
            approved[0]["status"] == "accepted"
            and HARBOR_OID_2526 not in store["approved"]
            and HARBOR_OID_2526 not in store["memberships"]
            and HARBOR_OID_2526 not in listed
            and cand["offering_id"] in store["approved"]
            and cand["offering_id"] in store["memberships"]
            and cand["offering_id"] in listed
            and kept.get("cycle_label") == historical.get("cycle_label")
            and "unpaid" not in blob.lower()
            and "Baltimore" not in blob
            and proposed["app"]["deadlines"][0]["date"] == "2026-08-01"
            and cand["program_id"] == HARBOR_PID
            and store["programs"][HARBOR_PID]["name"] == "Harbor Museum Teen Docents"
        )
        self.check("MVP-12", "An unapproved historical program can produce an approved new cycle", ok, cand.get("offering_id"))

    def mvp_13_stale_source_row(self):
        store = seed_store()
        snaps = snap(self.tmp, "m13")
        run(store, RIVER, html_page(RIVER_URL, RIVER_LINES), snaps, "2026-06-01T00:00:00Z")
        run(store, HARBOR, html_page(HARBOR_URL, ["Teen docents."], "Harbor Museum Teen Docents"), snaps, "2026-06-01T00:00:00Z")
        downloaded = export_workbook(store)[0]
        river_id = next(item["review_id"] for item in open_items(store) if item["source_id"] == "river-official")
        harbor_id = next(item["review_id"] for item in open_items(store) if item["source_id"] == "harbor-official")
        later = RIVER_LINES + ["Applications due April 1, 2026."]
        run(store, RIVER, html_page(RIVER_URL, later), snaps, "2026-06-02T00:00:00Z")
        stale_book = set_source_fields(downloaded, {
            river_id: {"Action": "Update existing opportunity", "deadline": "2026-04-01"},
            harbor_id: {"Action": "No material change"},
        })
        before = len(store["candidates"])
        store, _notes, results = import_workbook(store, stale_book, now="2026-06-02T01:00:00Z")
        river_result = next(item for item in results if item.get("review_id") == river_id)
        harbor_result = next(item for item in results if item.get("review_id") == harbor_id)
        accumulated = next(item for item in open_items(store) if item["source_id"] == "river-official")
        # A candidate from the first text must not stay approvable after the later change.
        fresh = set_source_fields(export_workbook(store)[0], {accumulated["review_id"]: {
            "Action": "Update existing opportunity", "deadline": "2026-04-01",
        }})
        store, _notes, created_rows = import_workbook(store, fresh, now="2026-06-02T02:00:00Z")
        created = next(item for item in created_rows if item.get("status") == "candidate_created")
        approval = export_workbook(store)[0]
        run(store, RIVER, html_page(RIVER_URL, later + ["Pay: $18/hour"]), snaps, "2026-06-03T00:00:00Z")
        store, _notes, denied = import_workbook(
            store,
            set_decisions(approval, {created["candidate_id"]: {"Decision": "Approve", "Review notes": "too late"}}),
            now="2026-06-03T01:00:00Z",
        )
        ok = (
            river_result["status"] == "stale"
            and "No candidate was created" in river_result["reason"]
            and harbor_result["status"] == "resolved"
            and len(store["candidates"]) == before + 1
            and "April 1, 2026" in accumulated["added_text"]
            and denied[0]["status"] == "stale"
            and "superseded" in denied[0]["reason"]
            and approved_facts(store, RIVER_OID)[1]["app"]["deadlines"][0]["date"] == "2026-03-15"
        )
        self.check(
            "MVP-13",
            "A stale source-change row creates no candidate, and a superseded candidate cannot be approved",
            ok,
            f"river={river_result['status']} harbor={harbor_result['status']} approve={denied[0]['status']} {denied[0]['reason']}",
        )

    def mvp_14_dry_run(self):
        store = seed_store()
        before = deepcopy(store)
        snaps = snap(self.tmp, "m14")
        report = run_monitor(store, [RIVER], FixtureFetcher(html_page(RIVER_URL, RIVER_LINES)), snaps, now="2026-06-01T00:00:00Z", dry_run=True)
        ws = Path(self.tmp) / "dry-ws"
        state = Path(self.tmp) / "dry-state"
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = monitor_main([
                "--workspace", str(ws),
                "--state-root", str(state),
                "--inventory", str(ROOT / "testdata" / "round2" / "inventory.json"),
                "--fixtures", str(ROOT / "testdata" / "round2" / "fixtures" / "manifest.json"),
                "--source", "river-official",
                "--seed-fixtures",
                "--dry-run",
                "--now", "2026-06-01T00:00:00Z",
                "--repo-root", str(ROOT),
            ])
        written = [p for p in state.rglob("*") if p.is_file()] if state.exists() else []
        ok = (
            report["dry_run"] is True
            and store == before
            and code == 0
            and not os.path.exists(store_path(str(ws)))
            and written == []
        )
        self.check("MVP-14", "A dry run does not persist the review store, snapshots, or check history", ok, f"code={code} files={written}")

    def mvp_15_robots(self):
        robots = "User-agent: *\nDisallow: /private\n\nUser-agent: DMVOpportunitiesMonitor\nDisallow: /secret\n"
        agent = USER_AGENT
        other = robots_disallows(robots, "/private", "SomeOtherBot/1")
        ours_private = robots_disallows(robots, "/private", agent)
        ours_secret = robots_disallows(robots, "/secret", agent)

        class RobotsProbe(LiveFetcher):
            def __init__(self):
                super().__init__()
                self.calls = []

            def _get(self, url, timeout):
                self.calls.append(url)
                if url.endswith("/robots.txt"):
                    return 200, {}, robots.encode(), None
                return 200, {"content-type": "text/html"}, b"<html><body><main><p>secret</p></main></body></html>", None

        probe = RobotsProbe()
        fetched = probe.fetch({"url": "https://example.test/secret", "allowed_hosts": ["example.test"]})
        ok = (
            other is True
            and ours_private is False
            and ours_secret is True
            and fetched["error"] == "robots_disallow"
            and all(url.endswith("/robots.txt") for url in probe.calls)
        )
        self.check("MVP-15", "Robots rules are respected and the disallowed page is not fetched", ok, fetched.get("reason"))

    def mvp_16_redirect(self):
        store = seed_store()
        before = deepcopy(approved_facts(store, RIVER_OID)[1])
        pages = {RIVER_URL: {"status": 302, "location": "https://evil.example/river"}}
        snaps = snap(self.tmp, "m16")
        report = run(store, RIVER, pages, snaps, "2026-06-01T00:00:00Z")
        after = approved_facts(store, RIVER_OID)[1]
        ok = (
            one(report)["classification"] == "unsupported"
            and "redirect" in (one(report).get("note") or "").lower()
            and after == before
            and not store["candidates"]
        )
        self.check("MVP-16", "An unexpected external redirect is not trusted and does not change approved facts", ok, one(report).get("note"))

    def mvp_17_retries(self):
        import http.client
        import socket

        class AllowedRobots:
            status = 200

            def getheaders(self):
                return []

            def read(self, _n):
                return b"User-agent: *\nDisallow:\n"

        class Denied:
            status = 403

            def getheaders(self):
                return []

            def read(self, _n):
                return b""

        def install(make_page):
            page_calls = []

            class Conn:
                def __init__(self, host, port=None, timeout=None):
                    self.path = "/"

                def request(self, method, path, headers=None):
                    self.path = path
                    if not str(path).startswith("/robots.txt"):
                        page_calls.append(path)
                        made = make_page()
                        if isinstance(made, BaseException):
                            raise made

                def getresponse(self):
                    if str(self.path).startswith("/robots.txt"):
                        return AllowedRobots()
                    return Denied()

                def close(self):
                    return None

            return Conn, page_calls

        original = http.client.HTTPSConnection
        timeout_conn, timeouts = install(lambda: socket.timeout("timed out"))
        denied_conn, blocked = install(lambda: None)
        try:
            http.client.HTTPSConnection = timeout_conn
            LiveFetcher().fetch({"url": "https://example.test/river-lab", "allowed_hosts": ["example.test"]})
            http.client.HTTPSConnection = denied_conn
            LiveFetcher().fetch({"url": "https://example.test/blocked", "allowed_hosts": ["example.test"]})
        finally:
            http.client.HTTPSConnection = original
        ok = MAX_RETRIES == 2 and len(timeouts) == MAX_RETRIES + 1 and len(blocked) == 1
        self.check("MVP-17", "Transient failures retry at most twice, and a 403 is not retried", ok, f"timeouts={len(timeouts)} blocked={len(blocked)}")

    def mvp_freeze(self):
        problems = []
        if hashlib.sha256(CATALOG.read_bytes()).hexdigest() != CATALOG_SHA:
            problems.append("catalog hash changed")
        head = (ROOT / "CONTRACT.md").read_text(encoding="utf-8").splitlines()[:8]
        if not any("Contract version: 2.5.0" in line for line in head):
            problems.append("unexpected canonical contract version")
        from review import CONTRACT_VERSION, PUBLICATION_POLICY_VERSION
        if (CONTRACT_VERSION, PUBLICATION_POLICY_VERSION) != ("2.4.2", "2.4.2"):
            problems.append("backend review or publication policy version changed")
        site = "\n".join(line for line in (ROOT / ".github/workflows/site.yml").read_text(encoding="utf-8").splitlines() if not line.strip().startswith("#"))
        if re.search(r"(?m)^\s*schedule\s*:", site) or re.search(r"(?m)^\s*push\s*:", site) or "deploy-pages" in site:
            problems.append("production workflow changed")
        self.check("MVP-FREEZE", "Catalog, backend policy 2.4.2, and schedules remain frozen under contract 2.5.0", not problems, "; ".join(problems))

    def _changed_river(self, name):
        store = seed_store()
        snaps = snap(self.tmp, name)
        run(store, RIVER, html_page(RIVER_URL, RIVER_LINES), snaps, "2026-06-01T00:00:00Z")
        self._resolve_open(store, "no_material_change", "2026-06-01T01:00:00Z")
        run(store, RIVER, html_page(RIVER_URL, RIVER_CHANGED), snaps, "2026-06-03T00:00:00Z")
        review_id = open_items(store)[0]["review_id"]
        return store, export_workbook(store)[0], review_id

    def _resolve_open(self, store, action, now):
        book = export_workbook(store)[0]
        updates = {item["review_id"]: {"Action": "No material change"} for item in open_items(store)}
        edited = set_source_fields(book, updates)
        import_workbook(store, edited, now=now)

    def demonstrate(self):
        """Five acceptance scenarios on isolated fixtures. No network."""
        from review.workspace import init_isolated_workspace
        from review.publish import publish_test_catalog
        from review.source_review import STALE_SOURCE_ROW

        lines = ["Round 2 final acceptance demo. Isolated fixtures. No network."]

        # 1. Coherent location update.
        store, workbook, review_id = self._changed_river("demo-loc")
        filled = set_source_fields(workbook, {review_id: {
            "Action": "Update existing opportunity",
            "location": "Alexandria",
            "state": "VA",
        }})
        store, _notes, uploaded = import_workbook(store, filled, now="2026-06-04T00:00:00Z")
        created = next(item for item in uploaded if item.get("status") == "candidate_created")
        review_book = export_workbook(store)[0]
        review = read_xlsx(review_book)["Review"][0]
        loc = revision_record(store, store["candidates"][created["candidate_id"]]["proposed_revision_id"])["record"]["offering"]["loc"][0]
        lines.append("")
        lines.append("1. Location update")
        lines.append(f"candidate: {created['candidate_id']}")
        lines.append("old location facts:")
        lines.append(review["old_material_facts"])
        lines.append("proposed location facts:")
        lines.append(review["proposed_material_facts"])
        lines.append(f"proposed city/state: {loc.get('city')}, {loc.get('state')}")
        lines.append(f"obsolete street/ZIP/coordinates kept: {any(k in loc for k in ('addr', 'zip', 'latitude', 'longitude'))}")
        lines.append(f"distance_eligible: {public_location(loc)['distance_eligible']}")

        # 2. Unapproved historical program -> new cycle.
        hist = seed_store()
        del hist["approved"][HARBOR_OID_2526]
        snaps = snap(self.tmp, "demo-hist")
        run(hist, HARBOR, html_page(HARBOR_URL, ["Announcing the 2026-2027 school year.", "Applications due August 1, 2026."], "Harbor Museum Teen Docents"), snaps, "2026-07-02T00:00:00Z")
        hid = open_items(hist)[0]["review_id"]
        hist, _notes, hist_rows = import_workbook(hist, set_source_fields(export_workbook(hist)[0], {hid: {
            "Action": "Add new annual cycle or opportunity",
            "cycle_label": "2026-2027 school year",
            "deadline": "2026-08-01",
        }}), now="2026-07-03T00:00:00Z")
        hcand = hist["candidates"][next(item["candidate_id"] for item in hist_rows if item.get("status") == "candidate_created")]
        hist, _notes, happroved = import_workbook(hist, set_decisions(export_workbook(hist)[0], {hcand["candidate_id"]: {"Decision": "Approve", "Review notes": "new cycle"}}), now="2026-07-04T00:00:00Z")
        hcatalog, _skipped = build_catalog_document(hist, date(2026, 9, 1), "2026-09-01T00:00:00Z", release_id="demo-hist")
        hlisted = [off.get("offering_id") for program in hcatalog["programs"] for off in program["offerings"]]
        lines.append("")
        lines.append("2. New cycle from an unapproved historical program")
        lines.append(f"historical offering still approved: {HARBOR_OID_2526 in hist['approved']}")
        lines.append(f"historical offering in the test catalog: {HARBOR_OID_2526 in hlisted}")
        lines.append(f"historical cycle: {hist['offerings'][HARBOR_OID_2526].get('cycle_label')}")
        lines.append(f"new offering: {hcand['offering_id']}")
        lines.append(f"new offering approved and in catalog: {hcand['offering_id'] in hist['approved'] and hcand['offering_id'] in hlisted}")
        lines.append(f"approval: {happroved[0]['status']}")

        # 3. Stale source-change row.
        stale_store = seed_store()
        snaps = snap(self.tmp, "demo-stale")
        run(stale_store, RIVER, html_page(RIVER_URL, RIVER_LINES), snaps, "2026-06-01T00:00:00Z")
        old_book = export_workbook(stale_store)[0]
        old_id = open_items(stale_store)[0]["review_id"]
        run(stale_store, RIVER, html_page(RIVER_URL, RIVER_LINES + ["Applications due April 1, 2026."]), snaps, "2026-06-02T00:00:00Z")
        stale_filled = set_source_fields(old_book, {old_id: {"Action": "Update existing opportunity", "deadline": "2026-04-01"}})
        _store, _notes, stale_results = import_workbook(stale_store, stale_filled, now="2026-06-02T01:00:00Z")
        stale_row = stale_results[0]
        lines.append("")
        lines.append("3. Stale source-change row")
        lines.append(f"status: {stale_row['status']}")
        lines.append(f"message: {stale_row['reason']}")
        lines.append(f"candidates created: {len(stale_store['candidates'])}")

        # 4. Unchanged page.
        repeat = run(stale_store, RIVER, html_page(RIVER_URL, RIVER_LINES + ["Applications due April 1, 2026."]), snaps, "2026-06-03T00:00:00Z")
        lines.append("")
        lines.append("4. Repeat of the same page")
        lines.append(repeat["text"].rstrip())
        lines.append(f"new review items: {repeat['counts']['new_items']}")

        # 5. Round 1 safeguards on the location candidate.
        empty = set_decisions(review_book, {created["candidate_id"]: {"Decision": "", "Review notes": ""}})
        store, _notes, empty_result = import_workbook(store, empty, now="2026-06-04T01:00:00Z")
        tampered = deepcopy(read_xlsx(review_book)["Review"][0])
        tampered["candidate_fingerprint"] = "0" * 64
        tampered["Decision"] = "Approve"
        from review.workbook import rewrite_review_rows
        _store, _notes, tamper_result = import_workbook(store, rewrite_review_rows([tampered]), now="2026-06-04T02:00:00Z")
        good = set_decisions(review_book, {created["candidate_id"]: {"Decision": "Approve", "Review notes": "approved"}})
        store, _notes, approved = import_workbook(store, good, now="2026-06-05T00:00:00Z")
        ws = Path(self.tmp) / "demo-final-ws"
        init_isolated_workspace(str(ws), store, branch="review-final")
        published = publish_test_catalog(str(ws), today="2026-06-20")
        lines.append("")
        lines.append("5. Round 1 approval and publication safeguards")
        lines.append(f"empty Decision: {empty_result[0]['status']} ({empty_result[0]['reason']})")
        lines.append(f"edited fingerprint: {tamper_result[0]['status']} ({tamper_result[0]['reason']})")
        lines.append(f"exact approval: {approved[0]['status']} ({approved[0]['reason']})")
        lines.append(f"approved city: {approved_facts(store, RIVER_OID)[1]['loc'][0].get('city')}")
        lines.append(f"test catalog published: {published.get('ok')} offering_count={published.get('offering_count')}")
        lines.append(f"production catalog sha unchanged: {hashlib.sha256(CATALOG.read_bytes()).hexdigest() == CATALOG_SHA}")

        text = "\n".join(lines).rstrip() + "\n"
        print(text)
        source_rows = read_xlsx(stale_filled).get("Source changes") or []
        artifact_book = write_xlsx([
            ("Review", [list(read_xlsx(review_book)["Review"][0].keys())] + [list(read_xlsx(review_book)["Review"][0].values())]),
            ("Source changes", [list(source_rows[0].keys())] + [list(row.values()) for row in source_rows] if source_rows else [["review_id"]]),
            ("Results", [["check", "message"], ["stale source-change row", stale_row["reason"]], ["expected", STALE_SOURCE_ROW]]),
        ])
        artifacts = Path("/opt/cursor/artifacts")
        if artifacts.is_dir():
            (artifacts / "round2_final_demo.txt").write_text(text, encoding="utf-8")
            (artifacts / "round2_final_sample_review.xlsx").write_bytes(artifact_book)
        if loc.get("city") != "Alexandria" or loc.get("state") != "VA" or any(k in loc for k in ("addr", "zip", "latitude")):
            raise RuntimeError("location update kept obsolete address data")
        if HARBOR_OID_2526 in hist["approved"] or hcand["offering_id"] not in hlisted:
            raise RuntimeError("historical new-cycle demo failed")
        if stale_row["status"] != "stale" or "No candidate was created" not in stale_row["reason"]:
            raise RuntimeError("stale row was not rejected")
        if repeat["counts"]["new_items"] != 0:
            raise RuntimeError("unchanged page created review work")
        if approved[0]["status"] != "accepted" or empty_result[0]["status"] != "no_decision" or tamper_result[0]["status"] != "stale":
            raise RuntimeError("round 1 safeguards failed in the demo")
        return [text]



def main():
    with tempfile.TemporaryDirectory(prefix="dmv-r22-") as tmp:
        ok = Runner(tmp).run_all()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
