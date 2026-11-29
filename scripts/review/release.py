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
    catalog["deployment_status"] = "catalog_generated"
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
    store["publication"]["status"] = "catalog_generated"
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


def publish_remote(workspace, public_root, *, remote_url=None, backend_remote=True, deployer=None, deployed_site=None, today=None, repo_root=None):
    """Transfer a catalog, then record a refresh date only after deployment is confirmed.

    deployer=None means no GitHub Pages target is configured. That is
    deployment_pending, not success. A test deployer is not a live Pages deploy.
    """
    from .persist import push_ff_only
    status = "approval_saved_locally"
    _set_status(workspace, status, error=None)
    if backend_remote:
        try:
            push_ff_only(workspace)
            status = "approval_synchronized"
            _set_status(workspace, status, error=None)
        except PersistError as exc:
            _set_status(workspace, status, error=str(exc))
            return _status_result(False, status, f"backend push was rejected; local approvals were kept: {exc}", recoverable=True)
    prepared = release_to_checkout(workspace, public_root, today=today, repo_root=repo_root)
    if not prepared.get("ok"):
        _set_status(workspace, "deployment_failed", error=prepared.get("reason"))
        return _status_result(False, "deployment_failed", prepared.get("reason"), recoverable=True)
    status = "catalog_generated"
    _set_status(workspace, status, error=None)
    if remote_url:
        _ensure_remote(public_root, remote_url)
        try:
            push_ff_only(public_root, remote="origin", branch="site")
        except PersistError as exc:
            _set_status(workspace, status, error=str(exc))
            return _status_result(False, status, f"catalog was generated but the remote rejected the push: {exc}", recoverable=True)
        status = "catalog_transferred"
        _set_status(workspace, status, error=None)
    if deployer is None:
        _set_status(workspace, "deployment_pending", error="GitHub Pages deployment is not confirmed")
        return _status_result(False, "deployment_pending", "catalog was transferred; deployment is not confirmed, so the refresh date was not changed")
    try:
        confirmed = deployer(prepared.get("output"))
    except Exception as exc:
        confirmed = False
        failure = str(exc)
    else:
        failure = None if confirmed else "deployment was not confirmed"
    if not confirmed:
        _set_status(workspace, "deployment_failed", error=failure)
        return _status_result(False, "deployment_failed", failure or "deployment failed", recoverable=True)
    if deployed_site:
        os.makedirs(deployed_site, exist_ok=True)
        target = os.path.join(deployed_site, "catalog.json")
        with open(prepared["output"], "rb") as src, open(target, "wb") as dst:
            dst.write(src.read())
    store = load_store(workspace)
    refreshed = (store.get("publication") or {}).get("last_published_at", "")[:10]
    catalog = json.loads(open(prepared["output"], encoding="utf-8").read())
    refreshed = catalog.get("refreshed_on") or refreshed
    store.setdefault("publication", {})
    store["publication"]["status"] = "deployment_successful"
    store["publication"]["refreshed_on"] = refreshed
    store["publication"]["last_publication_error"] = None
    from .persist import save_store_transaction
    save_store_transaction(workspace, store, "review: deployment confirmed")
    return _status_result(True, "deployment_successful", "deployment confirmed", refreshed_on=refreshed, output=prepared.get("output"))


def _ensure_remote(public_root, remote_url):
    from .persist import run_git
    current = run_git(public_root, "remote", "get-url", "origin", check=False)
    if current.returncode != 0:
        run_git(public_root, "remote", "add", "origin", remote_url)
    else:
        run_git(public_root, "remote", "set-url", "origin", remote_url)


def _set_status(workspace, status, error):
    store = load_store(workspace)
    store.setdefault("publication", {})
    previous = store["publication"].get("refreshed_on")
    store["publication"]["status"] = status
    store["publication"]["last_publication_error"] = error
    store["publication"]["refreshed_on"] = previous
    try:
        from .persist import save_store_transaction
        save_store_transaction(workspace, store, f"review: publication status {status}")
    except PersistError:
        pass


def _status_result(ok, status, reason, recoverable=False, refreshed_on=None, output=None):
    return {
        "ok": ok,
        "published": status == "deployment_successful",
        "simulated_pages": False,
        "status": status,
        "reason": reason,
        "recoverable": recoverable,
        "refreshed_on": refreshed_on,
        "output": output,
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
