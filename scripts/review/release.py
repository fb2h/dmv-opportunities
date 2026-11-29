"""Move an approved catalog into an isolated public checkout.

Decision-saved stays in the private workspace. A failed write keeps the
previous public file and does not clear approvals. The production catalog
in this repository is never the target.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone

from .catalog import PRODUCTION_CATALOG_SUFFIX, build_catalog_document, catalog_sha256, validate_catalog, write_catalog_atomic
from .persist import PersistError, assert_not_main, head_sha, save_store_transaction
from .store import load_store


def _stamp():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def release_to_checkout(workspace, public_root, today=None, repo_root=None, expected_head=None):
    """Publish the approved directory into public_root/site/data/catalog.json."""
    assert_not_main(workspace)
    public_root = os.path.abspath(public_root)
    repo_root = os.path.abspath(repo_root or os.path.join(os.path.dirname(__file__), "..", ".."))
    target = os.path.join(public_root, "site", "data", "catalog.json")
    production = os.path.abspath(os.path.join(repo_root, PRODUCTION_CATALOG_SUFFIX))
    if os.path.abspath(target) == production or os.path.abspath(public_root) == repo_root:
        return _fail(workspace, "refusing to publish into the production repository")
    today = today or date.today()
    if isinstance(today, str):
        today = date.fromisoformat(today)
    store = load_store(workspace)
    generated_at = _stamp()
    release_id = f"release-{today.isoformat()}"
    catalog, skipped = build_catalog_document(
        store, today, generated_at, release_id=release_id, refreshed_on=today.isoformat(),
    )
    errors = validate_catalog(catalog)
    if errors:
        return _fail(workspace, "catalog failed validation: " + "; ".join(errors), skipped)
    previous_bytes = None
    if os.path.exists(target):
        with open(target, "rb") as fh:
            previous_bytes = fh.read()
        try:
            previous = json.loads(previous_bytes.decode("utf-8"))
        except json.JSONDecodeError:
            previous = None
        if previous and previous.get("offering_count", 0) > 0 and catalog.get("offering_count", 0) == 0:
            return _fail(workspace, "refusing to replace a public catalog with an empty one", skipped)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    write = write_catalog_atomic(
        target, catalog, previous_path=target if previous_bytes else None,
        repo_root=repo_root, isolated_public=True,
    )
    if not write.get("ok"):
        if previous_bytes is not None and (not os.path.exists(target) or open(target, "rb").read() != previous_bytes):
            with open(target, "wb") as fh:
                fh.write(previous_bytes)
        return _fail(workspace, write.get("reason") or "catalog was not written", skipped)
    try:
        _commit_public(public_root, target, release_id)
    except PersistError as exc:
        if previous_bytes is None:
            if os.path.exists(target):
                os.remove(target)
        else:
            with open(target, "wb") as fh:
                fh.write(previous_bytes)
        return _fail(workspace, f"public checkout commit failed: {exc}", skipped)
    store = load_store(workspace)
    store.setdefault("publication", {})
    store["publication"]["last_published_release_id"] = release_id
    store["publication"]["last_published_at"] = generated_at
    store["publication"]["last_catalog_sha256"] = catalog_sha256(catalog)
    store["publication"]["refreshed_on"] = today.isoformat()
    store["publication"]["last_publication_error"] = None
    store["publication"]["last_decision_commit"] = head_sha(workspace)
    try:
        save_store_transaction(
            workspace, store,
            f"review: record publication {release_id} (approvals unchanged)",
            expected_head=expected_head,
        )
    except PersistError as exc:
        return {
            "ok": False,
            "published": True,
            "retryable": True,
            "reason": f"public catalog written but the backend record was not saved: {exc}",
            "release_id": release_id,
            "output": target,
            "refreshed_on": today.isoformat(),
        }
    return {
        "ok": True,
        "published": True,
        "release_id": release_id,
        "output": target,
        "sha256": write.get("sha256"),
        "refreshed_on": today.isoformat(),
        "program_count": catalog["program_count"],
        "offering_count": catalog["offering_count"],
        "skipped": skipped,
    }


def _fail(workspace, reason, skipped=None):
    store = load_store(workspace)
    store.setdefault("publication", {})
    store["publication"]["last_publication_error"] = reason
    try:
        save_store_transaction(workspace, store, "review: publication failed; approvals kept")
    except PersistError:
        pass
    return {
        "ok": False,
        "published": False,
        "retryable": True,
        "reason": reason,
        "skipped": skipped or [],
        "approvals_preserved": True,
        "refreshed_on": (store.get("publication") or {}).get("refreshed_on"),
    }


def _commit_public(public_root, target, release_id):
    if not os.path.isdir(os.path.join(public_root, ".git")):
        return
    rel = os.path.relpath(target, public_root)
    from .persist import run_git
    run_git(public_root, "add", "--", rel)
    staged = run_git(public_root, "diff", "--cached", "--name-only")
    if not staged.stdout.strip():
        return
    run_git(public_root, "commit", "-m", f"publish catalog {release_id}")
