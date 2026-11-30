"""Move an approved catalog into an isolated public checkout.

Decision-saved stays in the private workspace. A failed write keeps the
previous public file and does not clear approvals. The production catalog
in this repository is never the target.
"""
from __future__ import annotations

import hashlib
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
    catalog, skipped = build_catalog_document(store, today, generated_at, release_id="pending")
    catalog.pop("refreshed_on", None)
    catalog.pop("release_id", None)
    preimage = catalog_sha256(catalog)
    release_id = "release-" + preimage[:20]
    catalog["release_id"] = release_id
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
    file_sha = hashlib.sha256(open(target, "rb").read()).hexdigest()
    release_meta = {
        "release_id": release_id,
        "catalog_sha": file_sha,
        "refreshed_on": today.isoformat(),
    }
    release_path = os.path.join(os.path.dirname(target), "release.json")
    with open(release_path, "w", encoding="utf-8") as fh:
        json.dump(release_meta, fh, indent=2)
        fh.write("\n")
    try:
        _commit_public(public_root, [target, release_path], release_id)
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
    store["publication"]["last_catalog_sha256"] = file_sha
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
            "sha256": file_sha,
        }
    return {
        "ok": True,
        "published": False,
        "status": "catalog_generated",
        "release_id": release_id,
        "output": target,
        "sha256": file_sha,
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


def publish_remote(workspace, public_root, *, remote_url=None, backend_remote=True, deployer=None, deployed_site=None, today=None, repo_root=None, branch="site"):
    """Transfer a catalog, then record a refresh date only after deployment is confirmed.

    deployer=None means no GitHub Pages target is configured. That is
    deployment_pending, not success. A test deployer is not a live Pages deploy.
    """
    from .persist import push_ff_only, sync_from_authoritative
    if backend_remote:
        sync = sync_from_authoritative(workspace)
        if not sync.get("ok"):
            return _status_result(False, "approval_saved_locally", sync.get("reason"), recoverable=True)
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
    pending = (load_store(workspace).get("publication") or {}).get("pending_run") or {}
    from .pages_deploy import FAILED_CONCLUSIONS
    active = bool(pending) and pending.get("conclusion") not in FAILED_CONCLUSIONS
    prepared = _reusable_release(workspace, public_root)
    if active and prepared is None:
        return _status_result(False, "deployment_pending",
                              "Previous deployment is unconfirmed; reconcile its run and artifact before publishing again.",
                              recoverable=True, release_id=pending.get("release_id"))
    if prepared is None:
        prepared = release_to_checkout(workspace, public_root, today=today, repo_root=repo_root)
        if not prepared.get("ok"):
            _set_status(workspace, "deployment_failed", error=prepared.get("reason"))
            return _status_result(False, "deployment_failed", prepared.get("reason"), recoverable=True)
        status = "catalog_generated"
        _set_status(workspace, status, error=None)
        if remote_url:
            _ensure_remote(public_root, remote_url)
            try:
                push_ff_only(public_root, remote="origin", branch=branch)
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
        active_record = (load_store(workspace).get("publication") or {}).get("pending_run") or {}
        if active_record and active_record.get("conclusion") not in FAILED_CONCLUSIONS:
            result = _status_result(False, "deployment_pending",
                                    "Deployment status is unconfirmed; reconcile before retrying: " + str(exc),
                                    recoverable=True, release_id=active_record.get("release_id"))
            return _sync_publication_state(workspace, result, backend_remote)
        confirmed = False
        outcome = None
        failure = str(exc)
    else:
        outcome = confirmed if isinstance(confirmed, dict) else None
        failure = None
    if isinstance(confirmed, dict) and confirmed.get("pending") is True:
        _remember_pending(workspace, confirmed, prepared.get("release_id"))
        result = _status_result(
            False, "deployment_pending",
            confirmed.get("reason") or "deployment is still running for this release",
            release_id=prepared.get("release_id"),
        )
        return _sync_publication_state(workspace, result, backend_remote)
    if isinstance(confirmed, dict):
        if confirmed.get("release_id") not in (None, prepared.get("release_id")) or not confirmed.get("ok"):
            failure = failure or confirmed.get("reason") or "deployment was not confirmed for this release"
            confirmed = False
    if not confirmed:
        if outcome and outcome.get("pending_run"):
            _keep_pending(workspace, outcome.get("pending_run"), prepared.get("release_id"))
        _set_status(workspace, "deployment_failed", error=failure or "deployment was not confirmed")
        result = _status_result(False, "deployment_failed", failure or "deployment failed", recoverable=True, release_id=prepared.get("release_id"))
        return _sync_publication_state(workspace, result, backend_remote)
    confirmed_id = prepared.get("release_id")
    pending_id = None
    run_id = None
    if isinstance(confirmed, dict):
        pending_id = (confirmed.get("pending_run") or {}).get("release_id")
        run_id = confirmed.get("workflow_run_id")
    if pending_id and pending_id != confirmed_id:
        return _status_result(False, "deployment_failed", "an older release cannot replace a newer successful deployment", release_id=confirmed_id)
    release_path = os.path.join(os.path.dirname(prepared["output"]), "release.json")
    refreshed = json.load(open(release_path, encoding="utf-8"))["refreshed_on"]
    catalog = json.loads(open(prepared["output"], encoding="utf-8").read())
    catalog["refreshed_on"] = refreshed
    if deployed_site:
        os.makedirs(deployed_site, exist_ok=True)
        with open(os.path.join(deployed_site, "catalog.json"), "w", encoding="utf-8") as fh:
            json.dump(catalog, fh, indent=2)
            fh.write("\n")
    store = load_store(workspace)
    store.setdefault("publication", {})
    store["publication"]["status"] = "deployment_successful"
    store["publication"]["refreshed_on"] = refreshed
    store["publication"]["deployment_confirmed_at"] = _stamp()
    store["publication"]["confirmed_release_id"] = confirmed_id
    store["publication"]["confirmed_catalog_sha"] = prepared.get("sha256")
    store["publication"]["confirmed_run_id"] = run_id
    store["publication"]["pending_run"] = None
    store["publication"]["last_publication_error"] = None
    from .persist import save_store_transaction
    save_store_transaction(workspace, store, "review: deployment confirmed")
    result = _status_result(True, "deployment_successful", "deployment confirmed", refreshed_on=refreshed, output=prepared.get("output"), release_id=prepared.get("release_id"))
    return _sync_publication_state(workspace, result, backend_remote)


def _sync_publication_state(workspace, result, backend_remote):
    """A remote sync failure must not change an actual deployment outcome."""
    from .persist import push_ff_only
    if backend_remote:
        try:
            push_ff_only(workspace)
            result["backend_pushed"] = True
        except PersistError as exc:
            result["backend_pushed"] = False
            result["backend_sync_error"] = str(exc)
            result["recoverable"] = True
            result["reason"] = (result.get("reason") or "") + "; backend status saved locally, synchronization outstanding"
    return result


def _ensure_remote(public_root, remote_url):
    from .persist import run_git
    current = run_git(public_root, "remote", "get-url", "origin", check=False)
    if current.returncode != 0:
        run_git(public_root, "remote", "add", "origin", remote_url)
    else:
        run_git(public_root, "remote", "set-url", "origin", remote_url)


def _decision_sha(store):
    payload = {
        "approved": store.get("approved") or {},
        "memberships": store.get("memberships") or {},
        "candidates": {key: (value or {}).get("status") for key, value in (store.get("candidates") or {}).items()},
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _reusable_release(workspace, public_root):
    """Poll the active release even if newer approvals have arrived."""
    from .pages_deploy import FAILED_CONCLUSIONS
    store = load_store(workspace)
    pending = (store.get("publication") or {}).get("pending_run") or {}
    if not pending or pending.get("conclusion") in FAILED_CONCLUSIONS:
        return None
    catalog = os.path.join(public_root, "site", "data", "catalog.json")
    release_path = os.path.join(public_root, "site", "data", "release.json")
    if not (os.path.exists(catalog) and os.path.exists(release_path)):
        return None
    release = json.load(open(release_path, encoding="utf-8"))
    if release.get("release_id") != pending.get("release_id") or release.get("catalog_sha") != pending.get("catalog_sha"):
        return None
    with open(catalog, "rb") as fh:
        if hashlib.sha256(fh.read()).hexdigest() != pending.get("catalog_sha"):
            return None
    if pending.get("head_sha") and head_sha(public_root) != pending["head_sha"]:
        return None
    return {"ok": True, "release_id": release["release_id"], "output": catalog, "sha256": release["catalog_sha"], "reused": True}


def _keep_pending(workspace, pending, release_id):
    store = load_store(workspace)
    store.setdefault("publication", {})
    pending = dict(pending or {})
    pending["release_id"] = pending.get("release_id") or release_id
    pending["decision_sha"] = _decision_sha(store)
    previous = store["publication"].get("refreshed_on")
    store["publication"]["pending_run"] = pending
    store["publication"]["refreshed_on"] = previous
    save_store_transaction(workspace, store, "review: remember deployment run")


def _remember_pending(workspace, confirmed, release_id):
    _keep_pending(workspace, confirmed.get("pending_run") or {}, release_id)
    store = load_store(workspace)
    store.setdefault("publication", {})
    previous = store["publication"].get("refreshed_on")
    store["publication"]["status"] = "deployment_pending"
    store["publication"]["refreshed_on"] = previous
    store["publication"]["last_publication_error"] = None
    save_store_transaction(workspace, store, "review: deployment pending")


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


def _status_result(ok, status, reason, recoverable=False, refreshed_on=None, output=None, release_id=None):
    return {
        "ok": ok,
        "published": status == "deployment_successful",
        "simulated_pages": False,
        "status": status,
        "reason": reason,
        "recoverable": recoverable,
        "refreshed_on": refreshed_on,
        "output": output,
        "release_id": release_id,
    }


def _commit_public(public_root, targets, release_id):
    if not os.path.isdir(os.path.join(public_root, ".git")):
        return
    rels = [os.path.relpath(target, public_root) for target in targets]
    from .persist import run_git
    run_git(public_root, "add", "--", *rels)
    staged = run_git(public_root, "diff", "--cached", "--name-only")
    if not staged.stdout.strip():
        return
    run_git(public_root, "commit", "-m", f"publish catalog {release_id}")
