#!/usr/bin/env python3
"""Round 2 MVP acceptance. Offline fixtures only.

Retired in Round 2.2 because the monitor no longer creates factual candidates
from regex extraction. Those checks required the old extractor to invent a
deadline, grade, pay, cancellation, or next cycle. The operator now reads the
text diff and types any facts. The retired ids are R2-02, R2-03, R2-07 through
R2-15, and R2-18 through R2-40, plus the old R2-POLICY extractor/robots cases.
Safety that still matters is covered below: no duplicate queue rows, no
overwrite from a failed fetch, historical offerings stay put, the approval
sheet shows every material field, stale fingerprints are rejected, and an
approved offering stays in the test catalog after its end date.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import tempfile
from copy import deepcopy
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from monitor.fetch import FixtureFetcher
from monitor.run import run_monitor
from monitor.snapshots import SnapshotStore
from review.catalog import build_catalog_document
from review.fixtures import HARBOR_OID_2526, HARBOR_PID, RIVER_OID, RIVER_PID, seed_store
from review.store import approved_facts
from review.workbook import export_workbook, import_workbook, set_decisions, set_source_fields
from review.xlsxutil import read_xlsx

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
        artifacts = Path("/opt/cursor/artifacts")
        if artifacts.is_dir():
            (artifacts / "round2_2_demo.txt").write_text("\n".join(self.demo).rstrip() + "\n", encoding="utf-8")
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
        ok = (
            not missing
            and approved[0]["status"] == "accepted"
            and deadline == "2026-04-01"
            and offering.get("mode") == "virtual"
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

    def mvp_freeze(self):
        problems = []
        if hashlib.sha256(CATALOG.read_bytes()).hexdigest() != CATALOG_SHA:
            problems.append("catalog hash changed")
        head = (ROOT / "CONTRACT.md").read_text(encoding="utf-8").splitlines()[:8]
        if not any("Contract version: 2.4.2" in line for line in head):
            problems.append("contract version changed")
        site = "\n".join(line for line in (ROOT / ".github/workflows/site.yml").read_text(encoding="utf-8").splitlines() if not line.strip().startswith("#"))
        if re.search(r"(?m)^\s*schedule\s*:", site) or re.search(r"(?m)^\s*push\s*:", site) or "deploy-pages" in site:
            problems.append("production workflow changed")
        self.check("MVP-FREEZE", "Catalog, contract 2.4.2, and schedules are unchanged", not problems, "; ".join(problems))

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
        """Offline stand-in for a small pilot subset plus the River Lab fixture."""
        from review.workspace import init_isolated_workspace
        from review.publish import publish_test_catalog

        nist = {
            "source_id": "nist-ship", "program_id": "nist-ship", "offering_id": "nist-ship-2026",
            "url": "https://example.test/nist-ship", "allowed_hosts": ["example.test"],
            "source_authority": "first_party", "title": "NIST Summer High School Intern Program",
        }
        aquarium = {
            "source_id": "national-aquarium", "program_id": "national-aquarium", "offering_id": "aquarium-2026",
            "url": "https://example.test/aquarium", "allowed_hosts": ["example.test"],
            "source_authority": "first_party", "title": "National Aquarium Youth Exhibit Guide",
        }
        pdf_source = {
            "source_id": "frederick-work-ready", "program_id": "frederick-work-ready", "offering_id": "frederick-work-ready-pdf",
            "url": "https://example.test/frederick-work-ready.pdf", "allowed_hosts": ["example.test"],
            "source_authority": "first_party", "title": "Frederick Work Ready",
        }
        # These three use example.test on purpose. They stand in for pilot sources
        # and are not live fetches. River Lab is the approved fixture Ryan edits.
        sources = [RIVER, nist, aquarium, pdf_source]
        pages_a = {}
        pages_a.update(html_page(RIVER_URL, RIVER_LINES))
        pages_a.update(html_page(nist["url"], ["Summer High School Intern Program.", "Applications are closed for this season."], nist["title"]))
        pages_a.update(html_page(aquarium["url"], ["Youth exhibit guides.", "Applications due March 1, 2026."], aquarium["title"]))
        pages_a[pdf_source["url"]] = {"status": 200, "body": b"%PDF-1.4\nFrederick Work Ready\n", "content_type": "application/pdf"}
        pages_b = {}
        pages_b.update(html_page(RIVER_URL, RIVER_CHANGED))
        pages_b.update(html_page(nist["url"], ["Summer High School Intern Program.", "Applications are closed for this season."], nist["title"]))
        pages_b.update(html_page(aquarium["url"], ["Youth exhibit guides.", "Applications due March 1, 2027."], aquarium["title"]))
        pages_b[pdf_source["url"]] = pages_a[pdf_source["url"]]

        store = seed_store()
        snaps = snap(self.tmp, "demo")
        lines = ["Round 2.2 operator demo. Isolated fixtures. No network."]
        lines.append("Subset: River Lab fixture, NIST SHIP HTML, National Aquarium HTML, Frederick Work Ready PDF.")
        first = run_monitor(store, sources, FixtureFetcher(pages_a), snaps, now="2026-06-01T00:00:00Z")
        lines.append("")
        lines.append("First check (baseline pages):")
        lines.append(first["text"].rstrip())
        book = export_workbook(store)[0]
        updates = {item["review_id"]: {"Action": "No material change"} for item in open_items(store) if item.get("kind") == "text"}
        import_workbook(store, set_source_fields(book, updates), now="2026-06-01T01:00:00Z")

        second = run_monitor(store, sources, FixtureFetcher(pages_b), snaps, now="2026-06-03T00:00:00Z")
        river = next(item for item in second["sources"] if item["source_id"] == "river-official")
        lines.append("")
        lines.append("Second check, after the River Lab and Aquarium sentences changed:")
        lines.append(second["text"].rstrip())
        downloaded = export_workbook(store)[0]
        river_row = next(item for item in open_items(store) if item["source_id"] == "river-official")
        filled = set_source_fields(downloaded, {river_row["review_id"]: {
            "Action": "Update existing opportunity",
            "deadline": "2026-04-01",
            "activity_end": "2026-08-15",
            "grades": "9, 10, 11, 12",
            "pay": "18/hour",
            "fee": "40",
            "location": "Alexandria",
            "mode": "virtual",
            "summary": "Paid summer internship. Applications due April 1, 2026.",
            "Review notes": "Ryan typed only the facts on the page",
        }})
        store, _notes, uploaded = import_workbook(store, filled, now="2026-06-04T00:00:00Z")
        created = next(item for item in uploaded if item.get("status") == "candidate_created")
        review = read_xlsx(export_workbook(store)[0])["Review"][0]
        lines.append("")
        lines.append("Workbook uploaded. Candidate is not approved yet.")
        lines.append(f"upload status: {created['status']}")
        lines.append(f"candidate: {created['candidate_id']}")
        lines.append("old material facts:")
        lines.append(review["old_material_facts"])
        lines.append("proposed material facts:")
        lines.append(review["proposed_material_facts"])
        approved_book = set_decisions(export_workbook(store)[0], {created["candidate_id"]: {"Decision": "Approve", "Review notes": "approved"}})
        store, _notes, approved = import_workbook(store, approved_book, now="2026-06-05T00:00:00Z")
        deadline = approved_facts(store, RIVER_OID)[1]["app"]["deadlines"][0]["date"]
        lines.append("")
        lines.append(f"Review sheet approval: {approved[0]['status']} ({approved[0]['reason']})")
        lines.append(f"approved deadline: {deadline}")

        ws = Path(self.tmp) / "demo-ws"
        init_isolated_workspace(str(ws), store, branch="review-r22")
        published = publish_test_catalog(str(ws), today="2026-06-20")
        catalog = json.loads(Path(published["output"]).read_text(encoding="utf-8"))
        listed = None
        for program in catalog["programs"]:
            for offering in program["offerings"]:
                if offering.get("offering_id") == RIVER_OID:
                    listed = offering
        lines.append("")
        lines.append(f"test catalog published: {published.get('ok')} release={published.get('release_id')}")
        lines.append(f"catalog offering: {None if not listed else listed.get('offering_id')}")
        lines.append(f"catalog primary deadline: {None if not listed else listed.get('primary_deadline')}")
        lines.append(f"catalog path: {published.get('output')}")

        repeat = run_monitor(store, sources, FixtureFetcher(pages_b), snaps, now="2026-06-06T00:00:00Z")
        lines.append("")
        lines.append("Repeat check of the same pages. No new review work:")
        lines.append(repeat["text"].rstrip())
        lines.append(f"open review items after repeat: {len(open_items(store))} (the Aquarium change Ryan has not decided, and the unread PDF; neither was duplicated)")
        lines.append(f"river classification: {next(item['classification'] for item in repeat['sources'] if item['source_id'] == 'river-official')}")
        lines.append(f"new review items this run: {repeat['counts']['new_items']}")
        text = "\n".join(lines).rstrip() + "\n"
        print(text)
        artifacts = Path("/opt/cursor/artifacts")
        if artifacts.is_dir():
            (artifacts / "round2_2_sample_review.xlsx").write_bytes(filled)
            (artifacts / "round2_2_demo.txt").write_text(text, encoding="utf-8")
        if river["classification"] != "text_changed" or "April 1, 2026" not in river["added_text"]:
            raise RuntimeError("demo did not record the River Lab text change")
        if not published.get("ok") or not listed or "2026-04-01" not in json.dumps(listed):
            raise RuntimeError("demo did not publish the approved deadline")
        if repeat["counts"]["new_items"] != 0:
            raise RuntimeError("repeat monitor created review work")
        return [text]


def main():
    with tempfile.TemporaryDirectory(prefix="dmv-r22-") as tmp:
        ok = Runner(tmp).run_all()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
