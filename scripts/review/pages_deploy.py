"""GitHub REST client for one Pages release.

Token lookup order: the review workspace file data/review/publication.local.json,
then GITHUB_TOKEN or GH_TOKEN, then `gh auth token`. The token is never printed.
A response is marked simulated only when api_base is not https://api.github.com.
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from urllib.parse import urlparse

PUBLIC_REPO = "fb2h/dmv-opportunities"
WORKFLOW_FILE = "pages-deploy.yml"
WORKFLOW_NAME = "Pages deploy"
API_VERSION = "2026-03-10"
API_BASE = "https://api.github.com"
PENDING_STATUSES = {"queued", "in_progress", "waiting", "pending", "requested"}
FAILED_CONCLUSIONS = {"failure", "cancelled", "timed_out", "startup_failure", "stale", "action_required"}


def publication_path(workspace):
    return os.path.join(workspace, "data", "review", "publication.local.json")


def load_publication_config(workspace):
    """Non-secret settings. The token is removed before this dict is kept."""
    path = publication_path(workspace)
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        return {}
    data.pop("token", None)
    return data


def resolve_token(workspace):
    path = publication_path(workspace)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        token = data.get("token") if isinstance(data, dict) else None
        if token:
            return str(token)
    for key in ("GITHUB_TOKEN", "GH_TOKEN"):
        value = os.environ.get(key)
        if value:
            return value
    try:
        result = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError):
        return None
    token = (result.stdout or "").strip()
    return token or None


def github_repo_from_remote(url):
    text = (url or "").strip()
    if "github.com" not in text and not text.startswith("git@"):
        return None
    return repo_from_remote(text)


def repo_from_remote(url):
    text = (url or "").strip()
    if text.startswith("git@"):
        path = text.split(":", 1)[-1]
    else:
        path = urlparse(text).path
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return path


def validate_destination(repo, branch, environment):
    repo = (repo or "").strip()
    branch = (branch or "").strip()
    environment = (environment or "").strip()
    if not repo or repo == PUBLIC_REPO:
        raise ValueError("refusing to deploy the production repository fb2h/dmv-opportunities")
    if not branch or branch in ("main", "master"):
        raise ValueError("refusing to deploy from the production branch")
    if environment != "github-pages":
        raise ValueError("deployment environment must be github-pages")
    return {"repo": repo, "branch": branch, "environment": environment}


def dispatch_body(branch, release_id, catalog_sha):
    return {"ref": branch, "inputs": {"release_id": release_id, "catalog_sha": catalog_sha}}


class GitHubClient:
    """stdlib HTTPS client. Tests point api_base at a local server."""

    def __init__(self, token, base_url=API_BASE):
        self.token = token or ""
        self.base_url = (base_url or API_BASE).rstrip("/")
        self.simulated = self.base_url != API_BASE

    def request(self, method, path, body=None):
        url = self.base_url + path
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
            "Authorization": "Bearer " + self.token,
            "User-Agent": "dmv-opportunities-review",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
        parsed = {}
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                parsed = {}
        return status, parsed


def validate_live(client, repo, branch, environment, remote_url):
    """Check GitHub before any public catalog is transferred."""
    checked = validate_destination(repo, branch, environment)
    if PUBLIC_REPO in (remote_url or ""):
        raise ValueError("refusing to deploy the production repository fb2h/dmv-opportunities")
    named = github_repo_from_remote(remote_url)
    if named and named != checked["repo"]:
        raise ValueError("the git remote and the Pages repository are not the same target")
    status, repo_body = client.request("GET", f"/repos/{checked['repo']}")
    if status != 200 or repo_body.get("full_name") != checked["repo"]:
        raise ValueError("the Pages repository was not found")
    status, branch_body = client.request("GET", f"/repos/{checked['repo']}/branches/{checked['branch']}")
    if status != 200 or branch_body.get("name") != checked["branch"]:
        raise ValueError("the site branch was not found")
    status, pages = client.request("GET", f"/repos/{checked['repo']}/pages")
    if status != 200 or pages.get("build_type") != "workflow":
        raise ValueError("GitHub Pages is not using the Actions deployment source")
    status, env = client.request("GET", f"/repos/{checked['repo']}/environments/{checked['environment']}")
    if status != 200 or env.get("name") != checked["environment"]:
        raise ValueError("the github-pages environment was not found")
    return checked


def classify_run(run, expected):
    """Use documented workflow-run fields. Do not read inputs."""
    if not _matches_run(run, expected):
        return "failed"
    status = run.get("status")
    conclusion = run.get("conclusion")
    if status in PENDING_STATUSES or (status != "completed" and not conclusion):
        return "pending"
    if status == "completed" and conclusion == "success":
        return "success"
    if conclusion in FAILED_CONCLUSIONS or status == "completed":
        return "failed"
    return "pending"


def _matches_run(run, expected):
    return bool(run and run.get("id") == expected.get("workflow_run_id")
                and str(run.get("path") or "").endswith(WORKFLOW_FILE)
                and run.get("name") == WORKFLOW_NAME
                and run.get("head_sha") == expected.get("head_sha")
                and run.get("head_branch") == expected.get("head_branch"))


def _poll_release(client, repo, record, dispatched):
    """Only a matching completed run is terminal; lookup errors remain pending."""
    run_id = record["workflow_run_id"]
    result = {"kind": "pending", "dispatched": dispatched, "workflow_run_id": run_id,
              "pending": record, "simulated": client.simulated}
    for _ in range(2):
        try:
            status, run = client.request("GET", f"/repos/{repo}/actions/runs/{run_id}")
        except (OSError, TimeoutError):
            result["reason"] = "workflow run lookup unavailable; deployment is unconfirmed"
            return result
        if status != 200 or not _matches_run(run, record):
            result["reason"] = f"workflow run lookup could not be verified ({status})"
            return result
        if run.get("status") == "completed":
            record["conclusion"] = run.get("conclusion") or "failure"
            kind = "success" if record["conclusion"] == "success" else "failed"
            if kind == "failed" and record["conclusion"] not in FAILED_CONCLUSIONS:
                record["conclusion"] = "failure"
            result.update(kind=kind, run=run)
            return result
    return result


def track_release(client, publication, repo, branch, release_id, catalog_sha, head_sha, reserve=None):
    """Dispatch only when no active or unconfirmed run exists."""
    publication = publication or {}
    pending = publication.get("pending_run") or {}
    if pending and pending.get("conclusion") not in FAILED_CONCLUSIONS:
        if (pending.get("catalog_sha") != catalog_sha or pending.get("release_id") != release_id
                or pending.get("head_sha") != head_sha or pending.get("head_branch") != branch
                or pending.get("repo", repo) != repo):
            return {"kind": "pending", "dispatched": False, "pending": pending,
                    "reason": "previous deployment must be reconciled before another release", "simulated": client.simulated}
        if not pending.get("workflow_run_id"):
            return {"kind": "untracked", "dispatched": False, "pending": pending,
                    "reason": "previous dispatch is unconfirmed; administrator must reconcile it", "simulated": client.simulated}
        return _poll_release(client, repo, dict(pending), False)
    if publication.get("confirmed_catalog_sha") == catalog_sha and publication.get("confirmed_release_id") == release_id:
        return {"kind": "success", "dispatched": False, "already": True, "workflow_run_id": publication.get("confirmed_run_id"), "simulated": client.simulated}
    record = {"workflow_run_id": None, "head_sha": head_sha, "head_branch": branch,
              "release_id": release_id, "catalog_sha": catalog_sha, "repo": repo}
    # Persist before the network call: a crash or ambiguous response must not permit a second dispatch.
    if reserve is not None:
        reserve(record)
    try:
        status, body = client.request("POST", f"/repos/{repo}/actions/workflows/{WORKFLOW_FILE}/dispatches",
                                      dispatch_body(branch, release_id, catalog_sha))
    except (OSError, TimeoutError):
        status, body = 0, {}
    if status != 200 or not isinstance(body, dict) or not body.get("workflow_run_id"):
        return {"kind": "untracked", "dispatched": True, "pending": record,
                "reason": "dispatch response did not confirm a workflow_run_id; administrator must reconcile it",
                "simulated": client.simulated}
    record["workflow_run_id"] = body["workflow_run_id"]
    # Save the returned id before querying so it can be recovered after interruption.
    if reserve is not None:
        reserve(record)
    return _poll_release(client, repo, record, True)
