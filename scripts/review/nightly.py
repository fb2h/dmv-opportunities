"""One unattended check of sources already stored on programs.

Syncs from the private remote first. If that remote has diverged, the run
stops and does not write. It does not approve anything.
"""
from __future__ import annotations

from .migrate import inventory_from_store
from .persist import PersistError, head_sha, save_store_transaction, sync_from_authoritative
from .store import load_store


def run_nightly(workspace, fetcher, snapshots, *, now=None, state_root=None):
    sync = sync_from_authoritative(workspace)
    if not sync.get("ok"):
        return {"ok": False, "step": "sync", "sync": sync, "report": None}
    store = load_store(workspace)
    expected = head_sha(workspace)
    sources = inventory_from_store(store)
    from monitor.run import run_monitor
    report = run_monitor(store, sources, fetcher, snapshots, now=now, state_root=state_root)
    try:
        commit = save_store_transaction(
            workspace, store, "monitor: check known sources (no approvals)", expected_head=expected,
        )
    except PersistError as exc:
        return {"ok": False, "step": "save", "reason": str(exc), "concurrent": exc.concurrent, "report": report, "sync": sync}
    return {"ok": True, "sync": sync, "commit": commit, "sources": len(sources), "report": report, "state_root": state_root}
