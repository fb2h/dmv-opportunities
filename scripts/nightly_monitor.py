#!/usr/bin/env python3
"""Manual nightly check. There is no schedule in this repository.

The authoritative store is the private review workspace, not this public
checkout. Pass that workspace explicitly. This script does not publish.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from monitor.fetch import FixtureFetcher, load_fixture_manifest
from monitor.snapshots import SnapshotStore
from monitor.safety import SafetyError, assert_isolated_workspace, assert_output_outside_repo
from review.nightly import run_nightly
import json


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Check known sources in the private review workspace. Does not publish.")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--state-root", required=True)
    parser.add_argument("--fixtures")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--now")
    parser.add_argument("--repo-root")
    args = parser.parse_args(argv)
    repo_root = os.path.abspath(args.repo_root or os.path.join(os.path.dirname(__file__), ".."))
    try:
        assert_isolated_workspace(args.workspace, repo_root)
        assert_output_outside_repo(args.state_root, repo_root, label="monitor state")
        if args.live and args.fixtures:
            raise SafetyError("pass either --fixtures or --live, not both")
        if args.live:
            raise SafetyError("live nightly monitoring is not activated")
        if not args.fixtures:
            raise SafetyError("refusing to fetch: pass --fixtures. Live nightly monitoring is not activated.")
        fetcher = FixtureFetcher(load_fixture_manifest(args.fixtures))
        snapshots = SnapshotStore(os.path.join(args.state_root, "snapshots"))
        result = run_nightly(args.workspace, fetcher, snapshots, now=args.now, state_root=args.state_root)
        print(json.dumps({"ok": result.get("ok"), "sources": result.get("sources"), "reason": result.get("reason"), "step": result.get("step")}, indent=2))
        if result.get("report"):
            sys.stdout.write(result["report"]["text"])
        return 0 if result.get("ok") else 2
    except (SafetyError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
