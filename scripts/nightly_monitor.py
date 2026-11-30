#!/usr/bin/env python3
"""Unattended check of known HTML sources. Does not publish the website.

Live retrieval runs only for a private backend when PRIVATE_MONITOR=enabled.
The public website repository is refused. State is stored inside the backend,
then committed and pushed without --force.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from monitor.fetch import FixtureFetcher, LiveFetcher, load_fixture_manifest
from monitor.safety import SafetyError
from monitor.snapshots import SnapshotStore
from review.nightly import run_nightly
import json

PUBLIC_REPO = "fb2h/dmv-opportunities"


def _private_backend(workspace):
    catalog = os.path.join(workspace, "site", "data", "catalog.json")
    programs = os.path.join(workspace, "data", "programs")
    if os.path.exists(catalog) and os.path.isdir(programs):
        raise SafetyError("refusing to monitor inside the public website repository")


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Check known sources in the private review workspace. Does not publish.")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--state-root", required=True)
    parser.add_argument("--fixtures")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--private-repo", default="")
    parser.add_argument("--now")
    parser.add_argument("--repo-root")
    args = parser.parse_args(argv)
    repo_root = os.path.abspath(args.repo_root or os.path.join(os.path.dirname(__file__), ".."))
    try:
        if args.live and args.fixtures:
            raise SafetyError("pass either --fixtures or --live, not both")
        if args.live:
            if args.private_repo == PUBLIC_REPO or os.environ.get("PRIVATE_MONITOR") != "enabled":
                raise SafetyError("live nightly monitoring is not activated")
            _private_backend(os.path.abspath(args.workspace))
            state = os.path.realpath(args.state_root)
            root = os.path.realpath(args.workspace)
            if not (state == root or state.startswith(root + os.sep)):
                raise SafetyError("monitoring state must be stored inside the private backend")
            fetcher = LiveFetcher()
        else:
            from monitor.safety import assert_isolated_workspace, assert_output_outside_repo
            assert_isolated_workspace(args.workspace, repo_root)
            assert_output_outside_repo(args.state_root, repo_root, label="monitor state")
            if not args.fixtures:
                raise SafetyError("refusing to fetch: pass --fixtures, or activate live monitoring on the private backend")
            fetcher = FixtureFetcher(load_fixture_manifest(args.fixtures))
        snapshots = SnapshotStore(args.state_root)
        result = run_nightly(
            args.workspace, fetcher, snapshots, now=args.now, state_root=args.state_root, push=args.push,
        )
        print(json.dumps({
            "ok": result.get("ok"),
            "sources": result.get("sources"),
            "reason": result.get("reason"),
            "step": result.get("step"),
            "recoverable": result.get("recoverable", False),
            "force_push": False,
        }, indent=2))
        if result.get("report"):
            sys.stdout.write(result["report"]["text"])
        return 0 if result.get("ok") else 2
    except (SafetyError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc), "force_push": False}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
