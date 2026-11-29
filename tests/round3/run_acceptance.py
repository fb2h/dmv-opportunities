#!/usr/bin/env python3
"""Round 3 production-integration checks. Offline fixtures. No private workbook."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from monitor.fetch import FixtureFetcher
from monitor.snapshots import SnapshotStore
from review.catalog import build_catalog_document
from review.migrate import inventory_from_store, migrate_master
from review.nightly import run_nightly
from review.release import release_to_checkout
from review.server import ReviewHandler
from review.store import approved_facts, load_store
from review.workbook import export_workbook, set_decisions
from review.workspace import init_isolated_workspace
from review.xlsxutil import read_xlsx, write_xlsx

CATALOG = ROOT / "site" / "data" / "catalog.json"
CATALOG_SHA = "ac94514accac4774bf33f109d8e8a80da52f512e78284d626e6591835247f1cb"


def git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True)


def init_public(path):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "site", str(path)], check=True, capture_output=True, text=True)
    git(path, "config", "user.email", "round3@localhost")
    git(path, "config", "user.name", "Round3")
    (path / "README.md").write_text("# Isolated public checkout\n", encoding="utf-8")
    data = path / "site" / "data"
    data.mkdir(parents=True)
    (data / "catalog.json").write_text('{"program_count":0,"offering_count":0,"programs":[]}\n', encoding="utf-8")
    git(path, "add", "README.md", "site/data/catalog.json")
    git(path, "commit", "-m", "empty public catalog")


def fixture_book():
    programs = [
        ["Program ID", "Program name", "Organization", "Org type", "Program status", "Recurrence", "Program URL", "Scope status"],
        ["demo-river", "River Lab Summer Internship", "River Lab Alliance", "nonprofit", "active", "annual", "https://example.test/river", "in_scope"],
        ["demo-river", "duplicate row", "River Lab Alliance", "nonprofit", "active", "annual", "https://example.test/river", "in_scope"],
        ["demo-harbor", "Harbor Museum Teen Docents", "Harbor Museum", "museum", "active", "annual", "https://example.test/harbor", "in_scope"],
    ]
    offerings = [
        ["Offering ID", "Program ID", "Offering name", "Cycle label", "Cycle kind", "Season", "Opportunity types", "Subjects", "Delivery", "Summary", "Grades", "Pay status", "Pay detail", "Fee status", "Application status", "Deadline / next action", "Public decision"],
        ["off-river-2627", "demo-river", "River Lab 2026-2027", "2026-2027 school year", "annual", "summer", "internship", "science_research", "in_person", "Paid summer internship.", "10, 11, 12", "provided", "$18/hour", "none", "open", "2026-04-01", "publish"],
        ["off-harbor-2526", "demo-harbor", "Harbor 2025-2026", "2025-2026 school year", "academic_year", "school_year", "volunteer", "arts_media_humanities", "in_person", "Historical docents.", "9, 10, 11, 12", "none", "unpaid", "none", "closed", "", "do_not_publish"],
    ]
    sources = [
        ["Source ID", "Program ID", "Offering ID", "Role", "URL", "Authority", "Medium", "Access", "Last verified"],
        ["src-river", "demo-river", "off-river-2627", "program_detail", "https://example.test/river", "first_party", "webpage", "public", "2026-09-08"],
        ["src-harbor", "demo-harbor", "off-harbor-2526", "program_detail", "https://example.test/harbor", "first_party", "webpage", "public", "2026-09-08"],
    ]
    locations = [
        ["Offering ID", "Venue", "Address", "City", "County/equivalent", "State", "ZIP", "Address kind"],
        ["off-river-2627", "River Lab", "100 River Road", "Bladensburg", "Prince George's", "MD", "20710", "activity_site"],
    ]
    return write_xlsx([
        ("Programs", programs),
        ("Offerings", offerings),
        ("Sources", sources),
        ("Locations", locations),
    ])


def page(text):
    return f"<html><body><main><h1>River Lab</h1><p>{text}</p></main></body></html>"


class Runner:
    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.results = []

    def check(self, sid, title, cond, detail=""):
        ok = bool(cond)
        self.results.append({"id": sid, "title": title, "ok": ok, "detail": "" if ok else detail})
        print(f"  [{'PASS' if ok else 'FAIL'}] {sid} {title}" + ("" if ok else f" — {detail}"))

    def run_all(self):
        book = self.tmp / "master.xlsx"
        book.write_bytes(fixture_book())
        ids = self.tmp / "programs"
        ids.mkdir()
        (ids / "demo-river.json").write_text("{}\n", encoding="utf-8")
        (ids / "github-only.json").write_text("{}\n", encoding="utf-8")
        store, report = migrate_master(str(book), program_dir=str(ids))
        self.r3_01(store, report)
        self.r3_02(store)
        self.r3_03(store)
        self.r3_04(store)
        self.r3_05()
        self.r3_06_08_09(store)
        self.r3_07()
        self.r3_10(report)
        passed = sum(1 for item in self.results if item["ok"])
        failed = len(self.results) - passed
        print(f"\n{passed} passed / {failed} failed / {len(self.results)} checks")
        return failed == 0

    def r3_01(self, store, report):
        ok = (
            "demo-river" in store["programs"]
            and "off-harbor-2526" in store["offerings"]
            and "off-river-2627" in store["offerings"]
            and store["offerings"]["off-harbor-2526"]["cycle_label"] == "2025-2026 school year"
            and report["duplicate_programs_skipped"] == 1
            and report["approved_by_migration"] == 0
            and report["memberships_assigned"] == 0
            and report["pending_candidates"] == 1
            and report["matched_program_ids"] == 1
            and report["github_only_programs"] == 1
            and any(src.get("url") == "https://example.test/harbor" for src in store["programs"]["demo-harbor"]["sources"])
        )
        self.check("R3-01", "Migration keeps identities, history, and sources, and approves nothing", ok, json.dumps(report))

    def r3_02(self, store):
        catalog, _skipped = build_catalog_document(store, date(2026, 6, 1), "2026-06-01T00:00:00Z", release_id="r3")
        ids = [off.get("offering_id") for program in catalog["programs"] for off in program["offerings"]]
        self.check(
            "R3-02",
            "A migrated current-year opportunity stays unpublished until approved",
            catalog["offering_count"] == 0 and "off-river-2627" not in ids and store["candidates"],
            str(ids),
        )

    def r3_03(self, store):
        ws, _remote = self._workspace("r303", store)
        first = load_store(str(ws))
        pending = [c for c in first["candidates"].values() if c.get("status") == "pending"]
        again = load_store(str(ws))
        snaps = SnapshotStore(str(self.tmp / "r303-snaps"))
        pages = {"https://example.test/river": {"status": 200, "body": page("Applications due April 1, 2026."), "content_type": "text/html"}}
        run_nightly(str(ws), FixtureFetcher(pages), snaps, now="2026-06-02T00:00:00Z", state_root=str(self.tmp / "r303-state"))
        run_nightly(str(ws), FixtureFetcher(pages), snaps, now="2026-06-03T00:00:00Z", state_root=str(self.tmp / "r303-state"))
        survived = load_store(str(ws))
        still = [c for c in survived["candidates"].values() if c.get("status") == "pending"]
        self.check(
            "R3-03",
            "Approvals and pending items survive a restart and a later monitor run",
            pending and len(still) == len(pending) and again["programs"].keys() == first["programs"].keys(),
            f"pending {len(pending)} -> {len(still)}",
        )

    def r3_04(self, store):
        ws, _remote = self._workspace("r304", store)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), ReviewHandler)
        httpd.workspace = str(ws)
        httpd.repo_root = str(ROOT)
        httpd.public_root = None
        httpd.csrf = "csrf-test-token"
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        port = httpd.server_address[1]
        try:
            page_html = urlopen(f"http://127.0.0.1:{port}/").read().decode("utf-8")
            book = urlopen(f"http://127.0.0.1:{port}/download").read()
            cid = read_xlsx(book)["Review"][0]["candidate_id"]
            approved = set_decisions(book, {cid: {"Decision": "Approve", "Review notes": "Ryan approved the stored facts"}})
            boundary = "----r3boundary"
            body = (
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="csrf"\r\n\r\n'
                "csrf-test-token\r\n"
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="workbook"; filename="review.xlsx"\r\n'
                "Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n"
            ).encode() + approved + f"\r\n--{boundary}--\r\n".encode()
            req = Request(
                f"http://127.0.0.1:{port}/upload",
                data=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "X-CSRF-Token": "csrf-test-token"},
                method="POST",
            )
            result = json.loads(urlopen(req).read().decode("utf-8"))
            saved = load_store(str(ws))
            ok = (
                "Download review Excel" in page_html
                and result.get("ok")
                and result.get("site_published") is False
                and "off-river-2627" in saved["approved"]
                and "git " not in page_html.lower()
            )
            self.check("R3-04", "Ryan can download and upload Excel without Git or code edits", ok, str(result.get("reason") or result.get("counts")))
            artifacts = Path("/opt/cursor/artifacts")
            if artifacts.is_dir():
                (artifacts / "round3_initial_review.xlsx").write_bytes(book)
        finally:
            httpd.shutdown()

    def r3_05(self):
        book = self.tmp / "master.xlsx"
        store, _report = migrate_master(str(book), program_dir=str(self.tmp / "programs"))
        ws, _remote = self._workspace("r305", store)
        snaps = SnapshotStore(str(self.tmp / "r305-snaps"))
        state = str(self.tmp / "r305-state")
        first_pages = {
            "https://example.test/river": {"status": 200, "body": page("Applications due March 15, 2026."), "content_type": "text/html"},
            "https://example.test/harbor": {"status": 200, "body": page("Historical docents."), "content_type": "text/html"},
        }
        run_nightly(str(ws), FixtureFetcher(first_pages), snaps, now="2026-06-01T00:00:00Z", state_root=state)
        loaded = load_store(str(ws))
        for item in loaded.get("source_reviews") or []:
            if item.get("status") == "open":
                item["status"] = "resolved"
                item["resolution"] = "no_material_change"
        from review.persist import save_store_transaction
        save_store_transaction(str(ws), loaded, "operator resolved the first check")
        same = run_nightly(str(ws), FixtureFetcher(first_pages), snaps, now="2026-06-02T00:00:00Z", state_root=state)
        changed_pages = {
            "https://example.test/river": {"status": 200, "body": page("Applications due April 1, 2026."), "content_type": "text/html"},
            "https://example.test/harbor": {"status": 200, "body": page("Historical docents."), "content_type": "text/html"},
        }
        changed = run_nightly(str(ws), FixtureFetcher(changed_pages), snaps, now="2026-06-03T00:00:00Z", state_root=state)
        final = load_store(str(ws))
        open_items = [item for item in final.get("source_reviews") or [] if item.get("status") == "open"]
        data, _n = export_workbook(final)
        text = json.dumps(read_xlsx(data).get("Source changes") or [])
        unchanged = same["report"]["counts"]["new_items"] == 0
        self.check(
            "R3-05",
            "Unchanged sources add no review work, and a change appears in the workbook",
            unchanged and open_items and "April 1, 2026" in text and "src-harbor" in {item["source_id"] for item in inventory_from_store(final)},
            f"new={same['report']['counts']['new_items']} open={len(open_items)}",
        )

    def r3_06_08_09(self, store):
        ws, _remote = self._workspace("r306", store)
        public = self.tmp / "public"
        init_public(public)
        loaded = load_store(str(ws))
        cid = next(c["candidate_id"] for c in loaded["candidates"].values() if c.get("status") == "pending")
        book = export_workbook(loaded)[0]
        from review.workbook import import_workbook
        loaded, _notes, results = import_workbook(loaded, set_decisions(book, {cid: {"Decision": "Approve", "Review notes": "ok"}}), now="2026-06-04T00:00:00Z")
        from review.persist import save_store_transaction
        save_store_transaction(str(ws), loaded, "approve stored facts")
        released = release_to_checkout(str(ws), str(public), today="2026-06-20", repo_root=str(ROOT))
        catalog = json.loads((public / "site" / "data" / "catalog.json").read_text(encoding="utf-8"))
        offering = catalog["programs"][0]["offerings"][0]
        good = (public / "site" / "data" / "catalog.json").read_bytes()
        approved_before = load_store(str(ws))["approved"]["off-river-2627"]["revision_id"]
        data_dir = public / "site" / "data"
        os.chmod(data_dir, 0o555)
        failed = release_to_checkout(str(ws), str(public), today="2026-07-01", repo_root=str(ROOT))
        after_fail = (public / "site" / "data" / "catalog.json").read_bytes()
        still = load_store(str(ws))["approved"]["off-river-2627"]["revision_id"]
        refreshed_after_fail = load_store(str(ws))["publication"].get("refreshed_on")
        os.chmod(data_dir, 0o755)
        retried = release_to_checkout(str(ws), str(public), today="2026-06-20", repo_root=str(ROOT))
        self.check(
            "R3-06",
            "An approved revision becomes the public catalog entry",
            released.get("ok") and offering.get("offering_id") == "off-river-2627" and offering.get("pay", {}).get("filter_value") == "with_pay",
            released.get("reason"),
        )
        self.check(
            "R3-08",
            "A failed publication keeps the approval and the previous catalog",
            (not failed.get("ok")) and after_fail == good and still == approved_before and retried.get("ok"),
            failed.get("reason"),
        )
        self.check(
            "R3-09",
            "The refresh date is the successful release date",
            catalog.get("refreshed_on") == "2026-06-20"
            and refreshed_after_fail == "2026-06-20"
            and "Directory refreshed:" in (ROOT / "site" / "index.html").read_text(encoding="utf-8"),
            refreshed_after_fail,
        )
        self.preview_catalog = public / "site" / "data" / "catalog.json"

    def r3_07(self):
        preview = getattr(self, "preview_catalog", None)
        if preview is None or not preview.is_file():
            self.check("R3-07", "The generated catalog works with the existing six filters", False, "preview catalog missing")
            return
        catalog = json.loads(preview.read_text(encoding="utf-8"))
        offering = catalog["programs"][0]["offerings"][0]
        html = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
        controls = ["id=\"zip\"", "id=\"grade\"", "id=\"season\"", "id=\"pay\"", "id=\"mode\"", "id=\"subjects\""]
        ok = (
            all(token in html for token in controls)
            and offering.get("pay", {}).get("filter_value")
            and offering.get("delivery_mode")
            and offering.get("season")
            and "grades" in (offering.get("eligibility") or {})
            and "locations" in offering
            and "subjects" in offering
        )
        self.check("R3-07", "The generated catalog works with the existing six filters", ok, offering.get("offering_id"))

    def r3_10(self, report):
        problems = []
        if hashlib.sha256(CATALOG.read_bytes()).hexdigest() != CATALOG_SHA:
            problems.append("production catalog changed")
        if not (ROOT / "CONTRACT.md").read_text(encoding="utf-8").splitlines()[3].startswith("**Contract version: 2.4.2"):
            problems.append("contract changed")
        for name in ("site.yml", "nightly-monitor.yml", "round3-acceptance.yml", "round1-acceptance.yml", "round2-acceptance.yml"):
            text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
            active = "\n".join(line for line in text.splitlines() if not line.strip().startswith("#"))
            if re.search(r"(?m)^\s*schedule\s*:", active):
                problems.append(f"{name} has a schedule")
            if re.search(r"(?m)^\s*push\s*:", active):
                problems.append(f"{name} has a push trigger")
        if "workflow_dispatch:" not in (ROOT / ".github/workflows/nightly-monitor.yml").read_text(encoding="utf-8"):
            problems.append("nightly path missing")
        if report["approved_by_migration"] != 0:
            problems.append("migration approved records")
        self.check("R3-10", "Merging this branch does not activate monitoring or publish unreviewed data", not problems, "; ".join(problems))

    def _workspace(self, name, store):
        from review.workspace import init_isolated_workspace
        return Path(init_isolated_workspace(str(self.tmp / name), store, branch="review-r3")["workspace"]), None


def main():
    with tempfile.TemporaryDirectory(prefix="dmv-r3-") as tmp:
        ok = Runner(tmp).run_all()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
