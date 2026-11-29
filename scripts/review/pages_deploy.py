"""GitHub Pages deployment for one catalog release.

The public production repository is refused. A caller with no token does not
deploy. Tests pass a simulated response. A simulation is not a Pages deployment.
"""
from __future__ import annotations

PUBLIC_REPO = "fb2h/dmv-opportunities"
WORKFLOW_FILE = "pages-deploy.yml"
WORKFLOW_NAME = "Pages deploy"


def validate_destination(repo, branch, environment):
    """Refuse the live site before any catalog is transferred."""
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
    return {
        "ref": branch,
        "inputs": {
            "release_id": release_id,
            "catalog_sha": catalog_sha,
        },
    }


def confirm_run(run, release_id, catalog_sha):
    """An unrelated successful workflow is not confirmation."""
    if not run or run.get("conclusion") != "success":
        return False
    if run.get("name") != WORKFLOW_NAME:
        return False
    inputs = run.get("inputs") or {}
    return inputs.get("release_id") == release_id and inputs.get("catalog_sha") == catalog_sha


class SimulatedGitHub:
    """Records the dispatch and returns a run. This is not GitHub Pages."""

    def __init__(self, succeed=True, release_id=None, catalog_sha=None):
        self.succeed = succeed
        self.release_id = release_id
        self.catalog_sha = catalog_sha
        self.calls = []

    def dispatch(self, repo, workflow, body):
        self.calls.append({"repo": repo, "workflow": workflow, "body": body})
        self.release_id = body["inputs"]["release_id"]
        self.catalog_sha = body["inputs"]["catalog_sha"]
        return {"id": 1, "status": "queued", "html_url": ""}

    def get_run(self, repo, run_id):
        return {
            "id": run_id,
            "name": WORKFLOW_NAME,
            "conclusion": "success" if self.succeed else "failure",
            "inputs": {"release_id": self.release_id, "catalog_sha": self.catalog_sha},
            "simulated": True,
        }


def deploy_release(client, repo, branch, environment, release_id, catalog_sha):
    """Validate, dispatch pages-deploy.yml, and accept only that release."""
    validate_destination(repo, branch, environment)
    body = dispatch_body(branch, release_id, catalog_sha)
    queued = client.dispatch(repo, WORKFLOW_FILE, body)
    run = client.get_run(repo, queued.get("id"))
    if not confirm_run(run, release_id, catalog_sha):
        return {"ok": False, "simulated": bool(run.get("simulated")), "run_id": queued.get("id")}
    return {"ok": True, "simulated": bool(run.get("simulated")), "run_id": queued.get("id"), "release_id": release_id, "catalog_sha": catalog_sha}
