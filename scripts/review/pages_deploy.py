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
    if not run or run.get("id") != expected.get("workflow_run_id"):
        return "failed"
    path = str(run.get("path") or "")
    if not path.endswith(WORKFLOW_FILE) or run.get("name") != WORKFLOW_NAME:
        return "failed"
    if run.get("head_sha") != expected.get("head_sha") or run.get("head_branch") != expected.get("head_branch"):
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


def track_release(client, publication, repo, branch, release_id, catalog_sha, head_sha):
    """Dispatch once, then poll that workflow_run_id. Pending is not failure."""
    publication = publication or {}
    pending = publication.get("pending_run") or {}
    same = (
        pending.get("catalog_sha") == catalog_sha
        and pending.get("release_id") == release_id
        and pending.get("workflow_run_id")
    )
    if publication.get("confirmed_catalog_sha") == catalog_sha and publication.get("confirmed_release_id") == release_id:
        return {"kind": "success", "dispatched": False, "already": True, "workflow_run_id": publication.get("confirmed_run_id"), "simulated": client.simulated}
    if same and pending.get("conclusion") not in FAILED_CONCLUSIONS:
        record = dict(pending)
        run = {}
        status = 0
        for _ in range(2):
            status, run = client.request("GET", f"/repos/{repo}/actions/runs/{pending['workflow_run_id']}")
            if status != 200:
                break
            record["conclusion"] = run.get("conclusion")
            if classify_run(run, record) != "pending":
                break
        if status != 200:
            return {"kind": "failed", "dispatched": False, "reason": f"workflow run lookup returned {status}", "workflow_run_id": pending["workflow_run_id"], "simulated": client.simulated}
        kind = classify_run(run, record)
        return {"kind": kind, "dispatched": False, "workflow_run_id": pending["workflow_run_id"], "pending": record, "simulated": client.simulated, "run": run}
    status, body = client.request(
        "POST",
        f"/repos/{repo}/actions/workflows/{WORKFLOW_FILE}/dispatches",
        dispatch_body(branch, release_id, catalog_sha),
    )
    if status == 204 or not isinstance(body, dict) or not body.get("workflow_run_id"):
        return {
            "kind": "untracked",
            "dispatched": True,
            "reason": "dispatch response did not include workflow_run_id; the run was not tracked",
            "simulated": client.simulated,
        }
    run_id = body["workflow_run_id"]
    record = {
        "workflow_run_id": run_id,
        "head_sha": head_sha,
        "head_branch": branch,
        "release_id": release_id,
        "catalog_sha": catalog_sha,
    }
    status, run = client.request("GET", f"/repos/{repo}/actions/runs/{run_id}")
    if status != 200:
        return {"kind": "pending", "dispatched": True, "workflow_run_id": run_id, "pending": record, "simulated": client.simulated, "reason": f"run lookup returned {status}"}
    record["conclusion"] = run.get("conclusion")
    if classify_run(run, record) == "pending":
        status, run = client.request("GET", f"/repos/{repo}/actions/runs/{run_id}")
        if status == 200:
            record["conclusion"] = run.get("conclusion")
    return {"kind": classify_run(run, record), "dispatched": True, "workflow_run_id": run_id, "pending": record, "simulated": client.simulated, "run": run}
