#!/usr/bin/env python3
"""Round 3 production-integration checks. Offline fixtures. No private workbook."""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
from review.server import ReviewHandler, serve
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


class GitHubFixture(BaseHTTPRequestHandler):
    """HTTP responses shaped like the documented GitHub REST API. No invented run inputs."""

    state = None

    def log_message(self, fmt, *args):
        return

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _json(self, code, payload):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _seen(self):
        state = self.state
        state["requests"].append((self.command, self.path.split("?", 1)[0]))
        state["accept"] = self.headers.get("Accept")
        state["api_version"] = self.headers.get("X-GitHub-Api-Version")
        auth = self.headers.get("Authorization") or ""
        state["auth_bearer"] = auth.startswith("Bearer ") and len(auth) > len("Bearer ")

    def do_GET(self):
        self._seen()
        state = self.state
        path = self.path.split("?", 1)[0]
        repo = state["repo"]
        if path == f"/repos/{repo}":
            return self._json(200, {"id": 1, "full_name": repo, "private": True})
        if path == f"/repos/{repo}/branches/{state['branch']}":
            return self._json(200, {"name": state["branch"]})
        if path == f"/repos/{repo}/pages":
            return self._json(200, {"build_type": state["build_type"], "html_url": "http://127.0.0.1/pages"})
        if path == f"/repos/{repo}/environments/github-pages":
            return self._json(200, {"name": "github-pages"})
        marker = "/actions/runs/"
        if marker in path:
            if state.get("lookup_error"):
                return self._json(503, {"message": "Temporary error"})
            run_id = int(path.rsplit("/", 1)[-1])
            run = state["runs"].get(run_id)
            if not run:
                return self._json(404, {"message": "Not Found"})
            body = dict(run)
            return self._json(200, body)
        return self._json(404, {"message": "Not Found"})

    def do_POST(self):
        raw = self._body()
        self._seen()
        state = self.state
        state["dispatches"].append(json.loads(raw.decode("utf-8")))
        if state.get("dispatch_status") == 204:
            self.send_response(204)
            self.end_headers()
            return
        if state.get("omit_run_id"):
            return self._json(200, {"run_url": "http://127.0.0.1/run", "html_url": "http://127.0.0.1/html"})
        run_id = state["next_id"]
        state["next_id"] += 1
        phase = state["phases"].pop(0) if state["phases"] else "success"
        run = {
            "id": run_id,
            "name": "Pages deploy",
            "path": ".github/workflows/pages-deploy.yml",
            "event": "workflow_dispatch",
            "status": "queued" if phase == "queued" else "completed",
            "conclusion": None if phase == "queued" else phase,
            "head_sha": subprocess.check_output(["git", "-C", state["head_from"], "rev-parse", "HEAD"], text=True).strip(),
            "head_branch": state["branch"],
            "display_title": "Pages deploy",
            "html_url": f"http://127.0.0.1/html/{run_id}",
        }
        state["runs"][run_id] = run
        self._json(200, {
            "workflow_run_id": run_id,
            "run_url": f"http://127.0.0.1/runs/{run_id}",
            "html_url": run["html_url"],
        })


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
        (ids / "demo-river.json").write_text(json.dumps({
            "pid": "demo-river",
            "name": "A different River name",
            "org": "River Lab Alliance",
            "program_url": "https://example.test/river",
            "host_state": "MD",
            "sources": [{"sid": "gh-river", "url": "https://example.test/river-extra", "auth": "first_party"}],
            "offerings": [{
                "oid": "off-river-2627",
                "cycle_label": "2026-2027 school year",
                "summary": "Paid summer internship.",
                "public": True,
                "loc": [{"city": "Bladensburg", "state": "MD", "latitude": 38.94, "longitude": -76.93, "kind": "activity_site"}],
            }],
            "evidence": [{"oid": "off-river-2627", "quote": "Paid summer internship."}],
        }), encoding="utf-8")
        (ids / "github-only.json").write_text(json.dumps({
            "pid": "github-only",
            "name": "GitHub Only Program",
            "program_url": "https://example.test/github-only",
            "sources": [{"sid": "gh-only", "url": "https://example.test/github-only", "auth": "first_party"}],
            "offerings": [{
                "oid": "off-github-current",
                "cycle_label": "Summer 2027",
                "summary": "Imported from the GitHub record.",
                "public": True,
                "mode": "virtual",
            }],
        }), encoding="utf-8")
        store, report = migrate_master(str(book), program_dir=str(ids))
        self.r3_01(store, report)
        self.r3_02(store)
        self.r3_03(store)
        self.r3_04(store)
        self.r3_05()
        self.r3_06_08_09(store)
        self.r3_07()
        self.r3_corrections()
        self.r3_remote_monitor()
        self.r3_remote_publish()
        self.r3_buttons()
        self.r3_10(report)
        passed = sum(1 for item in self.results if item["ok"])
        failed = len(self.results) - passed
        print(f"\n{passed} passed / {failed} failed / {len(self.results)} checks")
        return failed == 0

    def r3_01(self, store, report):
        river_loc = store["offerings"]["off-river-2627"]["loc"][0]
        ok = (
            "demo-river" in store["programs"]
            and "demo-harbor" in store["programs"]
            and store["programs"]["github-only"]["name"] == "GitHub Only Program"
            and store["offerings"]["off-github-current"]["summary"] == "Imported from the GitHub record."
            and "off-harbor-2526" in store["offerings"]
            and store["offerings"]["off-harbor-2526"]["cycle_label"] == "2025-2026 school year"
            and report["duplicate_programs_skipped"] == 1
            and report["approved_by_migration"] == 0
            and report["union_program_ids"] == 3
            and report["conflicts"] >= 1
            and river_loc.get("latitude") == 38.94
            and "demo-river" in store["private_unmapped"]
            and any(src.get("url") == "https://example.test/harbor" for src in store["programs"]["demo-harbor"]["sources"])
            and any(src.get("url") == "https://example.test/river-extra" for src in store["programs"]["demo-river"]["sources"])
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
            cid = next(row["candidate_id"] for row in read_xlsx(book)["Review"] if row["offering_id"] == "off-river-2627")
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
        cid = next(c["candidate_id"] for c in loaded["candidates"].values() if c.get("offering_id") == "off-river-2627" and c.get("status") == "pending")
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
            "A local catalog write does not by itself record a successful refresh",
            catalog.get("deployment_status") == "catalog_generated"
            and not refreshed_after_fail
            and "Directory refreshed:" in (ROOT / "site" / "index.html").read_text(encoding="utf-8"),
            str(refreshed_after_fail),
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

    def r3_corrections(self):
        book = self.tmp / "master.xlsx"
        store, _report = migrate_master(str(book), program_dir=str(self.tmp / "programs"))
        ws, _remote = self._workspace("r3fix", store)
        loaded = load_store(str(ws))
        data = export_workbook(loaded)[0]
        sheets = read_xlsx(data)
        row = next(item for item in sheets["Corrections"] if item["candidate_id"] and "off-river" in json.dumps(loaded["candidates"].get(item["candidate_id"], {})))
        cid = row["candidate_id"]
        row["location"] = "Alexandria"
        row["state"] = "VA"
        row["deadline"] = "2026-05-01"
        from review.xlsxutil import write_xlsx as write_book
        from review.workbook import HEADERS, rewrite_review_rows
        review = sheets["Review"]
        for rec in review:
            if rec["candidate_id"] == cid:
                rec["Decision"] = "Approve"
        corrected = write_book([
            ("Review", [list(review[0].keys())] + [list(item.values()) for item in review]),
            ("Corrections", [list(sheets["Corrections"][0].keys())] + [list(item.values()) for item in sheets["Corrections"]]),
        ])
        from review.workbook import import_workbook
        loaded, _notes, results = import_workbook(loaded, corrected, now="2026-06-05T00:00:00Z")
        created = next(item for item in results if item.get("status") == "candidate_created")
        blocked = next(item for item in results if item.get("candidate_id") == cid and item.get("status") == "not_approved")
        new = loaded["candidates"][created["new_candidate_id"]]
        proposed = next(rev["record"]["offering"] for rev in loaded["revisions"] if rev["revision_id"] == new["proposed_revision_id"])
        loc = proposed["loc"][0]
        stale = dict(row)
        stale["candidate_fingerprint"] = "0" * 64
        stale["deadline"] = "2026-06-01"
        stale_book = write_book([
            ("Review", [HEADERS]),
            ("Corrections", [list(stale.keys()), list(stale.values())]),
        ])
        _again, _notes, stale_results = import_workbook(loaded, stale_book, now="2026-06-05T01:00:00Z")
        self.check(
            "R3-11",
            "A factual correction creates a new candidate and does not approve it",
            blocked and loc.get("city") == "Alexandria" and loc.get("state") == "VA" and "latitude" not in loc and "20710" not in json.dumps(loc)
            and cid not in {item for item in []} and loaded["approved"] == {} and new["status"] == "pending",
            blocked.get("reason"),
        )
        self.check(
            "R3-12",
            "A stale correction row does not create a candidate",
            stale_results[0]["status"] == "stale" and "No revised candidate" in stale_results[0]["reason"],
            stale_results[0]["reason"],
        )

    def r3_remote_monitor(self):
        book = self.tmp / "master.xlsx"
        store, _report = migrate_master(str(book), program_dir=str(self.tmp / "programs"))
        remote = self.tmp / "backend.git"
        subprocess.run(["git", "init", "--bare", "-b", "review-r3", str(remote)], check=True, capture_output=True)
        ws, _ = self._workspace("r3mon", store)
        git(ws, "remote", "add", "origin", str(remote))
        git(ws, "push", "-u", "origin", "review-r3")
        other = self.tmp / "other"
        subprocess.run(["git", "clone", str(remote), str(other)], check=True, capture_output=True)
        git(other, "config", "user.email", "round3@localhost")
        git(other, "config", "user.name", "Round3")
        snaps = SnapshotStore(str(ws / "data" / "review" / "monitor"))
        pages = {"https://example.test/river": {"status": 200, "body": "<html><body><main><p>Due April 1, 2026.</p></main></body></html>", "content_type": "text/html"}}
        first = run_nightly(str(ws), FixtureFetcher(pages), snaps, now="2026-06-08T00:00:00Z", state_root=str(ws / "data" / "review" / "monitor"), push=True)
        git(other, "pull", "--ff-only")
        seen = load_store(str(other))
        later = {"https://example.test/river": {"status": 200, "body": "<html><body><main><p>Due May 1, 2026.</p></main></body></html>", "content_type": "text/html"}}
        run_nightly(str(ws), FixtureFetcher(later), snaps, now="2026-06-10T00:00:00Z", state_root=str(ws / "data" / "review" / "monitor"), push=True)
        remote_sha = subprocess.run(["git", "--git-dir", str(remote), "rev-parse", "review-r3"], check=True, capture_output=True, text=True).stdout.strip()
        git(other, "branch", "--unset-upstream")
        snaps_b = SnapshotStore(str(other / "data" / "review" / "monitor"))
        second = run_nightly(str(other), FixtureFetcher(later), snaps_b, now="2026-06-11T00:00:00Z", state_root=str(other / "data" / "review" / "monitor"), push=True)
        self.check(
            "R3-13",
            "Two checkouts share persisted monitoring state",
            first.get("ok") and first.get("push", {}).get("ok") and any(item.get("source_id") == "src-river" for item in seen.get("source_reviews") or []),
            str(first.get("reason") or first.get("step")),
        )
        self.check(
            "R3-14",
            "A rejected push does not force-overwrite the remote",
            (not second.get("ok")) and second.get("step") == "push" and second.get("force_push") is False and second.get("recoverable")
            and subprocess.run(["git", "--git-dir", str(remote), "rev-parse", "review-r3"], check=True, capture_output=True, text=True).stdout.strip() == remote_sha,
            str(second.get("reason")),
        )

    def r3_remote_publish(self):
        from review.release import publish_remote
        book = self.tmp / "master.xlsx"
        store, _report = migrate_master(str(book), program_dir=str(self.tmp / "programs"))
        ws, _ = self._workspace("r3pub", store)
        loaded = load_store(str(ws))
        cid = next(c["candidate_id"] for c in loaded["candidates"].values() if c.get("offering_id") == "off-river-2627")
        from review.workbook import import_workbook
        loaded, _notes, _results = import_workbook(loaded, set_decisions(export_workbook(loaded)[0], {cid: {"Decision": "Approve", "Review notes": "ok"}}), now="2026-06-10T00:00:00Z")
        from review.persist import save_store_transaction
        save_store_transaction(str(ws), loaded, "approve")
        public = self.tmp / "public-remote-work"
        init_public(public)
        bare = self.tmp / "pages.git"
        subprocess.run(["git", "init", "--bare", "-b", "site", str(bare)], check=True, capture_output=True)
        git(public, "remote", "add", "origin", str(bare))
        git(public, "push", "-u", "origin", "site")
        deployed = self.tmp / "deployed"
        deployed.mkdir()
        (deployed / "catalog.json").write_text('{"program_count":0,"offering_count":0,"programs":[],"refreshed_on":"2026-01-01"}\n', encoding="utf-8")
        before = (deployed / "catalog.json").read_bytes()
        failed = publish_remote(
            str(ws), str(public), remote_url=str(bare), backend_remote=False, deployer=lambda _path: False,
            deployed_site=str(deployed), today="2026-06-20", repo_root=str(ROOT),
        )
        failed_store = load_store(str(ws))
        after_fail = (deployed / "catalog.json").read_bytes()
        succeeded = publish_remote(
            str(ws), str(public), remote_url=str(bare), backend_remote=False, deployer=lambda _path: True,
            deployed_site=str(deployed), today="2026-06-20", repo_root=str(ROOT),
        )
        remote_has_catalog = subprocess.run(["git", "--git-dir", str(bare), "cat-file", "-e", "site:site/data/catalog.json"], capture_output=True).returncode == 0
        self.check(
            "R3-15",
            "Deployment failure and success are different, and the catalog reaches the remote",
            failed.get("status") == "deployment_failed" and failed.get("published") is False and failed.get("simulated_pages") is False
            and succeeded.get("status") == "deployment_successful" and remote_has_catalog
            and b"off-river-2627" in (deployed / "catalog.json").read_bytes(),
            f"{failed.get('status')} {succeeded.get('status')} {failed.get('reason')}",
        )
        self.check(
            "R3-16",
            "A failed deployment keeps approvals and the refresh date, and retry does not need a new decision",
            "off-river-2627" in failed_store["approved"]
            and after_fail == before
            and not failed_store["publication"].get("refreshed_on")
            and load_store(str(ws))["publication"].get("refreshed_on") == "2026-06-20",
            str(failed_store["publication"].get("refreshed_on")),
        )

    def r3_buttons(self):
        from review import BACKEND_BRANCH
        from review.pages_deploy import GitHubClient, classify_run, track_release
        from review.release import publish_remote
        token = "fixture-token-do-not-print"
        book = self.tmp / "master.xlsx"
        store, _report = migrate_master(str(book), program_dir=str(self.tmp / "programs"))
        remote = self.tmp / "button-backend.git"
        subprocess.run(["git", "init", "--bare", "-b", BACKEND_BRANCH, str(remote)], check=True, capture_output=True)
        ws = Path(init_isolated_workspace(str(self.tmp / "r3btn"), store, branch=BACKEND_BRANCH)["workspace"])
        git(ws, "remote", "add", "origin", str(remote))
        git(ws, "push", "-u", "origin", BACKEND_BRANCH)
        public = self.tmp / "button-public"
        init_public(public)
        git(public, "branch", "-M", "pages")
        bare = self.tmp / "button-pages.git"
        subprocess.run(["git", "init", "--bare", "-b", "pages", str(bare)], check=True, capture_output=True)
        git(public, "remote", "add", "origin", str(bare))
        git(public, "push", "-u", "origin", "pages")
        catalog_path = public / "site" / "data" / "catalog.json"
        original_catalog = catalog_path.read_bytes()
        original_head = subprocess.check_output(["git", "-C", str(public), "rev-parse", "HEAD"], text=True).strip()
        state = {
            "repo": "example/nonprod-pages",
            "branch": "pages",
            "build_type": "workflow",
            "requests": [],
            "dispatches": [],
            "runs": {},
            "next_id": 4242,
            "phases": ["queued", "success"],
            "head_from": str(public),
            "dispatch_status": 200,
            "omit_run_id": False,
            "auth_bearer": False,
        }
        GitHubFixture.state = state
        github = ThreadingHTTPServer(("127.0.0.1", 0), GitHubFixture)
        threading.Thread(target=github.serve_forever, daemon=True).start()
        api = f"http://127.0.0.1:{github.server_address[1]}"
        config_path = ws / "data" / "review" / "publication.local.json"

        def write_config(data):
            config_path.write_text(json.dumps(data), encoding="utf-8")

        def posts():
            return [path for method, path in state["requests"] if method == "POST"]

        preview_port, preview_csrf = self._start_app(ws, str(public))
        preview = self._post_form(preview_port, "/publish", preview_csrf)
        write_config({
            "public_root": str(public),
            "public_remote": "https://github.com/fb2h/dmv-opportunities.git",
            "pages_repo": "fb2h/dmv-opportunities",
            "pages_branch": "pages",
            "backend_remote": True,
            "api_base": api,
            "token": token,
        })
        prod_port, prod_csrf = self._start_app(ws, None)
        before_posts = len(posts())
        refused_prod = self._post_form(prod_port, "/publish", prod_csrf)
        write_config({
            "public_root": str(public),
            "public_remote": "https://github.com/other/pages.git",
            "pages_repo": "example/nonprod-pages",
            "pages_branch": "pages",
            "backend_remote": True,
            "api_base": api,
            "token": token,
        })
        mismatch_port, mismatch_csrf = self._start_app(ws, None)
        refused_mismatch = self._post_form(mismatch_port, "/publish", mismatch_csrf)
        state["build_type"] = "legacy"
        write_config({
            "public_root": str(public),
            "public_remote": str(bare),
            "pages_repo": "example/nonprod-pages",
            "pages_branch": "pages",
            "backend_remote": True,
            "api_base": api,
            "token": token,
        })
        legacy_port, legacy_csrf = self._start_app(ws, None)
        refused_legacy = self._post_form(legacy_port, "/publish", legacy_csrf)
        legacy_posts = len(posts())
        head_after_refusal = subprocess.check_output(["git", "-C", str(public), "rev-parse", "HEAD"], text=True).strip()
        catalog_after_refusal = catalog_path.read_bytes()
        state["build_type"] = "workflow"
        port, csrf = self._start_app(ws, None)
        downloaded = urlopen(f"http://127.0.0.1:{port}/download").read()
        sheets = read_xlsx(downloaded)
        river = next(row for row in sheets["Review"] if row["offering_id"] == "off-river-2627")
        self.check(
            "R3-17",
            "The downloaded workbook has readable columns and a conflict flag",
            river.get("pay") and "{" not in river["pay"] and river.get("conflict") and len(sheets["Conflicts"]) >= 1,
            river.get("pay"),
        )
        cid = river["candidate_id"]
        correction_table = [list(sheets["Corrections"][0].keys())]
        for item in sheets["Corrections"]:
            if item["candidate_id"] == cid:
                item["deadline"] = "2026-05-01"
                item["pay"] = "unknown"
            correction_table.append(list(item.values()))
        review_table = [list(sheets["Review"][0].keys())] + [list(item.values()) for item in sheets["Review"]]
        payload = write_xlsx([("Review", review_table), ("Corrections", correction_table)])
        result = self._post_xlsx(port, "/upload", payload, csrf)
        created = next(item for item in result["results"] if item.get("status") == "candidate_created")
        new_id = created["new_candidate_id"]
        again = urlopen(f"http://127.0.0.1:{port}/download").read()
        review = read_xlsx(again)["Review"]
        for item in review:
            item["Decision"] = "Approve" if item["candidate_id"] == new_id else ""
        approved = write_xlsx([
            ("Review", [list(review[0].keys())] + [list(item.values()) for item in review]),
            ("Corrections", [list(read_xlsx(again)["Corrections"][0].keys())]),
        ])
        saved = self._post_xlsx(port, "/upload", approved, csrf)
        pending = self._post_form(port, "/publish", csrf)
        again_pending = self._post_form(port, "/publish", csrf)
        pending_run = (load_store(str(ws)).get("publication") or {}).get("pending_run") or {}
        run_id = pending_run.get("workflow_run_id")
        state["runs"][run_id]["status"] = "completed"
        state["runs"][run_id]["conclusion"] = "failure"
        failed = self._post_form(port, "/publish", csrf)
        retried = self._post_form(port, "/publish", csrf)
        final = load_store(str(ws))
        offering = final["offerings"]["off-river-2627"]
        transferred = json.loads(catalog_path.read_text(encoding="utf-8"))
        file_sha = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
        release = json.loads((public / "site" / "data" / "release.json").read_text(encoding="utf-8"))
        success_run = state["runs"][state["next_id"] - 1]
        matched = {
            "id": 7,
            "name": "Pages deploy",
            "path": ".github/workflows/pages-deploy.yml",
            "event": "workflow_dispatch",
            "status": "completed",
            "conclusion": "success",
            "head_sha": "abc",
            "head_branch": "pages",
            "display_title": "Pages deploy",
            "html_url": "http://127.0.0.1/html/7",
        }
        problems = []
        if result.get("site_published") is not False or saved.get("backend_pushed") is not True:
            problems.append("upload did not stay local and synchronized")
        if "off-river-2627" not in final["approved"]:
            problems.append("approval missing")
        if offering["app"]["deadlines"][0]["date"] != "2026-05-01" or offering["comp"]["status"] != "unknown":
            problems.append("correction was not applied")
        if not offering.get("grades", {}).get("values"):
            problems.append("grades missing")
        if pending.get("status") != "deployment_pending" or again_pending.get("status") != "deployment_pending":
            problems.append(f"pending statuses {pending.get('status')} {again_pending.get('status')}")
        if pending.get("release_id") != again_pending.get("release_id"):
            problems.append("pending retry changed the release")
        if len(state["dispatches"]) != 2:
            problems.append(f"dispatch count {len(state['dispatches'])}")
        elif state["dispatches"][0]["ref"] != "pages" or set(state["dispatches"][0]["inputs"]) != {"release_id", "catalog_sha"}:
            problems.append("dispatch body")
        if failed.get("status") != "deployment_failed" or failed.get("published") is not False:
            problems.append(f"failure status {failed.get('status')}")
        if retried.get("status") != "deployment_successful" or retried.get("published") is not True:
            problems.append(f"success status {retried.get('status')} {retried.get('reason')}")
        if not re.fullmatch(r"release-[0-9a-f]{20}", pending.get("release_id") or ""):
            problems.append(f"release id {pending.get('release_id')}")
        if len(state["dispatches"]) > 1 and state["dispatches"][0]["inputs"]["catalog_sha"] != state["dispatches"][-1]["inputs"]["catalog_sha"]:
            if state["dispatches"][0]["inputs"]["release_id"] == state["dispatches"][-1]["inputs"]["release_id"]:
                problems.append("distinct catalogs shared a release id")
        if "refreshed_on" in transferred:
            problems.append("transferred catalog contains refreshed_on")
        if final["publication"].get("refreshed_on") != "2026-06-20":
            problems.append(f"backend refresh {final['publication'].get('refreshed_on')}")
        if release.get("catalog_sha") != file_sha:
            problems.append("release.json sha is not the file hash")
        if len(state["dispatches"]) > 1 and state["dispatches"][-1]["inputs"]["catalog_sha"] != file_sha:
            problems.append("success dispatch sha is not the file hash")
        if state["dispatches"] and state["dispatches"][0]["inputs"]["catalog_sha"] != pending_run.get("catalog_sha"):
            problems.append("dispatched sha is not the pending catalog sha")
        if success_run.get("inputs") is not None or "inputs" in success_run:
            problems.append("workflow run invented inputs")
        if classify_run(matched, {"workflow_run_id": 7, "head_sha": "abc", "head_branch": "pages"}) != "success":
            problems.append("documented success run was rejected")
        if classify_run(dict(matched, head_sha="other"), {"workflow_run_id": 7, "head_sha": "abc", "head_branch": "pages"}) != "failed":
            problems.append("unrelated head sha was accepted")
        if not (pending.get("simulated_pages") and retried.get("simulated_pages")):
            problems.append("fixture response was not labeled as a test API")
        if GitHubClient(token).simulated:
            problems.append("api.github.com was labeled simulated")
        if token in json.dumps(pending) or token in json.dumps(retried):
            problems.append("token leaked into the response")
        if state.get("accept") != "application/vnd.github+json" or state.get("api_version") != "2026-03-10" or not state.get("auth_bearer"):
            problems.append("github request headers")
        if not str(posts()[0]).endswith("/actions/workflows/pages-deploy.yml/dispatches"):
            problems.append(posts()[0] if posts() else "no dispatch")
        self.check(
            "R3-18",
            "Startup loads config, and /publish tracks one workflow run through pending, failure, and success",
            not problems,
            "; ".join(problems),
        )
        self.check(
            "R3-19",
            "Missing config stays in preview, and an unauthorized destination is refused before transfer",
            preview.get("status") == "preview"
            and preview.get("published") is False
            and refused_prod.get("status") == "refused"
            and "fb2h/dmv-opportunities" in (refused_prod.get("reason") or "")
            and refused_mismatch.get("status") == "refused"
            and refused_legacy.get("status") == "refused"
            and "Actions" in (refused_legacy.get("reason") or "")
            and legacy_posts == before_posts
            and head_after_refusal == original_head
            and catalog_after_refusal == original_catalog
            and token not in json.dumps(refused_prod),
            f"preview={preview.get('status')} prod={refused_prod.get('status')} {refused_prod.get('reason')} legacy={refused_legacy.get('reason')}",
        )
        refreshed = final["publication"].get("refreshed_on")
        confirmed_at = final["publication"].get("deployment_confirmed_at")

        def older(_path):
            current = json.loads((public / "site" / "data" / "release.json").read_text(encoding="utf-8"))
            return {"ok": True, "release_id": current["release_id"], "pending_run": {"release_id": "release-old"}, "workflow_run_id": 1}

        blocked = publish_remote(
            str(ws), str(public), remote_url=str(bare), backend_remote=False, deployer=older,
            deployed_site=str(self.tmp / "unused-deployed"), today="2026-07-01", repo_root=str(ROOT), branch="pages",
        )
        after_block = load_store(str(ws))
        digest = hashlib.sha256(b'{"hello": 1}\n').hexdigest()
        check_dir = self.tmp / "sha-check"
        check_dir.mkdir()
        (check_dir / "catalog.json").write_bytes(b'{"hello": 1}\n')
        (check_dir / "release.json").write_text(
            json.dumps({"release_id": "release-abc", "catalog_sha": digest, "refreshed_on": "2026-06-20"}),
            encoding="utf-8",
        )
        before_bytes = (check_dir / "catalog.json").read_bytes()
        env = os.environ.copy()
        env.update({
            "CATALOG_PATH": str(check_dir / "catalog.json"),
            "RELEASE_PATH": str(check_dir / "release.json"),
            "CATALOG_SHA": "0" * 64,
            "RELEASE_ID": "release-abc",
        })
        bad = subprocess.run([sys.executable, str(ROOT / "scripts" / "review" / "pages_check.py")], env=env, capture_output=True, text=True)
        unchanged = (check_dir / "catalog.json").read_bytes() == before_bytes
        env["CATALOG_SHA"] = digest
        good = subprocess.run([sys.executable, str(ROOT / "scripts" / "review" / "pages_check.py")], env=env, capture_output=True, text=True)
        workflow = (ROOT / ".github" / "workflows" / "pages-deploy.yml").read_text(encoding="utf-8")
        state["dispatch_status"] = 204
        untracked = track_release(
            GitHubClient(token, api), {}, "example/nonprod-pages", "pages", "release-untracked", "ab" * 32, "abc",
        )
        state["dispatch_status"] = 200
        state["omit_run_id"] = True
        missing = track_release(
            GitHubClient(token, api), {}, "example/nonprod-pages", "pages", "release-missing", "cd" * 32, "def",
        )
        self.check(
            "R3-20",
            "A wrong catalog SHA stops before deployment, a 204 is not a tracked run, and an older release cannot replace a newer one",
            bad.returncode != 0 and unchanged and good.returncode == 0
            and (check_dir / "catalog.json").read_bytes() == before_bytes
            and workflow.index("pages_check.py") < workflow.index("refreshed_on")
            and "workflow_dispatch:" in workflow and "schedule:" not in workflow
            and untracked.get("kind") == "untracked" and not untracked.get("workflow_run_id")
            and missing.get("kind") == "untracked" and not missing.get("workflow_run_id")
            and blocked.get("status") == "deployment_failed"
            and "older release" in (blocked.get("reason") or "")
            and after_block["publication"].get("refreshed_on") == refreshed
            and after_block["publication"].get("deployment_confirmed_at") == confirmed_at
            and "off-river-2627" in after_block["approved"],
            f"check={bad.returncode} blocked={blocked.get('status')} {blocked.get('reason')} untracked={untracked.get('kind')}",
        )
        # New approved facts arrive while A is pending. Use the same real endpoint and REST client.
        state["omit_run_id"] = False
        state["dispatch_status"] = 200
        state["phases"] = ["queued", "success"]
        from copy import deepcopy
        from review.stage import stage_observation
        from review.persist import save_store_transaction
        current = load_store(str(ws))
        program, off = approved_facts(current, "off-river-2627")
        changed = deepcopy(off)
        changed["summary"] = "New facts for release A."
        obs = {"observation_id": "r3-21-a", "program_id": program["pid"], "offering_id": off["oid"],
               "source_authority": "first_party", "outcome": "material_update", "official_links": ["https://example.test/river"]}
        candidate = stage_observation(current, obs, program, changed)["candidate_id"]
        save_store_transaction(str(ws), current, "stage test A")
        book = urlopen(f"http://127.0.0.1:{port}/download").read()
        self._post_xlsx(port, "/upload", set_decisions(book, {candidate: {"Decision": "Approve"}}), csrf)
        release_a = self._post_form(port, "/publish", csrf)
        pub_a = load_store(str(ws))["publication"]["pending_run"]
        bytes_a = catalog_path.read_bytes()
        count_a = len(state["dispatches"])
        current = load_store(str(ws))
        program, off = approved_facts(current, "off-river-2627")
        changed = deepcopy(off)
        changed["summary"] = "New facts for release B."
        obs["observation_id"] = "r3-21-b"
        candidate = stage_observation(current, obs, program, changed)["candidate_id"]
        save_store_transaction(str(ws), current, "stage test B")
        book = urlopen(f"http://127.0.0.1:{port}/download").read()
        saved_b = self._post_xlsx(port, "/upload", set_decisions(book, {candidate: {"Decision": "Approve"}}), csrf)
        state["lookup_error"] = True
        temporary = self._post_form(port, "/publish", csrf)
        state["lookup_error"] = False
        waiting = self._post_form(port, "/publish", csrf)
        preserved = catalog_path.read_bytes() == bytes_a and len(state["dispatches"]) == count_a
        state["runs"][pub_a["workflow_run_id"]].update(status="completed", conclusion="success")
        confirmed_a = self._post_form(port, "/publish", csrf)
        remote_store = json.loads(subprocess.check_output(
            ["git", "--git-dir", str(remote), "show", BACKEND_BRANCH + ":data/review/store.json"], text=True))
        synced_a = remote_store["publication"]["confirmed_release_id"] == pub_a["release_id"]
        release_b = self._post_form(port, "/publish", csrf)
        self.check(
            "R3-21", "New approvals cannot displace a pending Pages run; confirmed status is pushed immediately",
            release_a.get("status") == "deployment_pending" and saved_b.get("backend_pushed")
            and temporary.get("status") == waiting.get("status") == "deployment_pending" and preserved
            and confirmed_a.get("release_id") == pub_a["release_id"] and synced_a
            and release_b.get("status") == "deployment_successful" and release_b.get("release_id") != pub_a["release_id"]
            and len(state["dispatches"]) == count_a + 1 and b"New facts for release B." in catalog_path.read_bytes(),
            f"A={release_a} waiting={waiting} confirmed={confirmed_a} B={release_b}",
        )
        # An ambiguous dispatch is persisted across repeated button requests.
        state["dispatch_status"] = 204
        time.sleep(1.1)
        unknown = self._post_form(port, "/publish", csrf)
        count_unknown = len(state["dispatches"])
        unknown_again = self._post_form(port, "/publish", csrf)
        self.check(
            "R3-22", "Untracked dispatch blocks all further dispatches until reconciled",
            unknown.get("status") == unknown_again.get("status") == "deployment_pending"
            and len(state["dispatches"]) == count_unknown
            and not load_store(str(ws))["publication"]["pending_run"].get("workflow_run_id"),
            f"{unknown} / {unknown_again}",
        )
        github.shutdown()

    def _start_app(self, workspace, public_root):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        threading.Thread(
            target=serve,
            kwargs={"workspace": str(workspace), "port": port, "repo_root": str(ROOT), "public_root": public_root},
            daemon=True,
        ).start()
        last = None
        for _ in range(50):
            try:
                html = urlopen(f"http://127.0.0.1:{port}/", timeout=0.5).read().decode("utf-8")
                return port, re.search(r'name="csrf" value="([^"]+)"', html).group(1)
            except Exception as exc:
                last = exc
                time.sleep(0.05)
        raise RuntimeError(f"review app did not start: {last}")

    def _post_xlsx(self, port, path, payload, csrf):
        boundary = "----r3buttons"
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"csrf\"\r\n\r\n{csrf}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"workbook\"; filename=\"review.xlsx\"\r\n"
            "Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n"
        ).encode() + payload + f"\r\n--{boundary}--\r\n".encode()
        req = Request(
            f"http://127.0.0.1:{port}{path}", data=body, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "X-CSRF-Token": csrf},
        )
        return json.loads(urlopen(req).read().decode("utf-8"))

    def _post_form(self, port, path, csrf):
        body = f"csrf={csrf}&today=2026-06-20".encode()
        req = Request(
            f"http://127.0.0.1:{port}{path}", data=body, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded", "X-CSRF-Token": csrf},
        )
        try:
            return json.loads(urlopen(req).read().decode("utf-8"))
        except Exception as exc:
            if hasattr(exc, "read"):
                return json.loads(exc.read().decode("utf-8"))
            raise

    def r3_10(self, report):
        problems = []
        if hashlib.sha256(CATALOG.read_bytes()).hexdigest() != CATALOG_SHA:
            problems.append("production catalog changed")
        if not (ROOT / "CONTRACT.md").read_text(encoding="utf-8").splitlines()[3].startswith("**Contract version: 2.5.0"):
            problems.append("unexpected canonical contract version")
        from review import CONTRACT_VERSION, PUBLICATION_POLICY_VERSION
        if (CONTRACT_VERSION, PUBLICATION_POLICY_VERSION) != ("2.4.2", "2.4.2"):
            problems.append("backend review or publication policy version changed")
        for name in ("site.yml", "nightly-monitor.yml", "pages-deploy.yml", "round3-acceptance.yml", "round1-acceptance.yml", "round2-acceptance.yml"):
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
