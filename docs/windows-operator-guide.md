# Ryan's review steps (Windows)

Ordinary work does not use Git, Python edits, or a chatbot.

## Each time

1. Start the review application by double-clicking `scripts\start_review.bat`.
2. Open `http://127.0.0.1:8765/` and click **Download review Excel**.
3. Review each row. Use Approve, Reject, or Hold only for the facts already in that row.
4. To fix a fact, use the **Corrections** sheet. Fill only the wrong fields. A city and its state go together. Leave unknown facts blank.
5. Save the file and click **Upload and apply decisions**.
6. If you corrected a fact, download the workbook again. Approve that new row. A correction is not itself an approval.
7. Click **Publish or retry**.
8. Read the publication status. "Deployment successful" is the only status that refreshes the public directory. A failure keeps your approvals and the last working site. Click **Publish or retry** again. Do not re-enter the decisions.

## One-time setup

Someone else does this once. It is not part of a normal review.

1. Install Python 3 from python.org and check "Add python.exe to PATH".
2. Keep the private review folder outside the public website folder.
3. Point the launcher at both folders: `scripts\start_review.bat C:\DMVReview D:\DMVPublicCheckout`
4. The private folder's Git remote is the private backend. The public folder's remote is the website repository.
5. Authentication belongs in Git or GitHub Actions on that private repository, not in the workbook and not in the browser page.
6. Live nightly checking stays off until the owner sets `PRIVATE_MONITOR` on the private repository. The public repository has no nightly schedule.
7. A real GitHub Pages deployment needs an owner-approved non-production target and a token stored outside this repository. Until that exists, the page can transfer a catalog but it will not say the deployment succeeded.
