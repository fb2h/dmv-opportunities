"""One unattended check of sources already stored on programs.

Syncs from the private remote first. If that remote has diverged, the run
stops and does not write. A later push is fast-forward only. It does not
approve anything.
"""
from __future__ import annotations

import os

from .migrate import inventory_from_store
from .persist import PersistError, commit_paths, head_sha, push_ff_only, sync_from_authoritative
from .store import load_store, save_store, store_path


def run_nightly(workspace, fetcher, snapshots, *, now=None, state_root=None, push=False):
    sync = sync_from_authoritative(workspace)
    if not sync.get("ok"):
        return {"ok": False, "step": "sync", "recoverable": True, "sync": sync, "report": None}
    store = load_store(workspace)
    expected = head_sha(workspace)
    sources = inventory_from_store(store)
    from monitor.run import run_monitor
    report = run_monitor(store, sources, fetcher, snapshots, now=now, state_root=state_root)
    try:
        commit = _commit_state(workspace, store, state_root, expected)
    except PersistError as exc:
        return {"ok": False, "step": "save", "reason": str(exc), "concurrent": exc.concurrent, "recoverable": True, "report": report, "sync": sync}
    pushed = None
    if push:
        try:
            pushed = push_ff_only(workspace)
        except PersistError as exc:
            return {
                "ok": False,
                "step": "push",
                "reason": str(exc),
                "recoverable": True,
                "force_push": False,
                "commit": commit,
                "report": report,
                "sync": sync,
            }
    return {"ok": True, "sync": sync, "commit": commit, "push": pushed, "sources": len(sources), "report": report, "state_root": state_root}


def _commit_state(workspace, store, state_root, expected):
    save_store(workspace, store)
    paths = [store_path(workspace)]
    root = os.path.realpath(workspace) + os.sep
    if state_root and os.path.isdir(state_root):
        for dirpath, _dirs, files in os.walk(state_root):
            for name in files:
                full = os.path.realpath(os.path.join(dirpath, name))
                if full.startswith(root):
                    paths.append(full)
    return commit_paths(workspace, paths, "monitor: check known sources (no approvals)", expected_head=expected)
