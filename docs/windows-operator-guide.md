# Review steps for the owner (Windows)

Ordinary work does not use Git, Python edits, or a chatbot.

## Each time

1. Start the review application by double-clicking `scripts\start_review.bat`.
2. Open `http://127.0.0.1:8765/` and click **Download review Excel**.
3. Review each row. Use Approve, Reject, or Hold only for the facts already in that row.
4. To fix a fact, use the **Corrections** sheet. A blank cell leaves that fact as it is. Type the replacement when it is wrong. Type `unknown` to clear a fact the page does not state. A city and its state go together.
5. Save the file and click **Upload and apply decisions**.
6. If you corrected a fact, download the workbook again. Approve that new row. A correction is not itself an approval.
7. Click **Publish or retry**.
8. Read the publication status. Only "Deployment successful" refreshes the public directory. "Preview" means the Pages target is not configured. A failure keeps your approvals and the last working site. Click **Publish or retry** again. Do not re-enter the decisions.

## One-time setup

Someone else does this once. It is not part of a normal review.

1. Install Python 3 from python.org and check "Add python.exe to PATH".
2. Keep the private review folder outside the public website folder.
3. Point the launcher at both folders: `scripts\start_review.bat C:\DMVReview D:\DMVPublicCheckout`
4. The private folder's Git remote is the private backend. The public folder's remote is the website repository.
5. The GitHub token belongs in the private publication file, an environment variable, or an existing gh login. It does not belong in the workbook or the browser page.
6. Live nightly checking stays off until the owner sets `PRIVATE_MONITOR` on the private repository. The public repository has no nightly schedule.
7. The private backend and the nightly check both use the branch `review-backend`. Do not force-push it.
8. Publication settings live in the private review folder at `data\review\publication.local.json`. That file is gitignored. It names the public checkout, the Git remote, the Pages repository, and the site branch. Do not put `fb2h/dmv-opportunities` there.
9. The token is read from that local file, or from `GITHUB_TOKEN` / `GH_TOKEN`, or from an existing `gh auth` login. It is not written into the workbook, the website, or this repository.
10. The Pages repository must be a different repository, with the Actions deployment source, a `github-pages` environment, and the site branch named in the config (the default name is `site`). The same branch is what gets pushed and what the workflow runs on.
11. A real Pages smoke test needs that owner-provided repository and token. It is not part of this change. Until it has been run, a missing config stays in preview and must not be described as published.
