# Activation and rollback

Do not turn these on until the owner says to. This branch does not activate them.

## What is already safe to leave as-is

- The public catalog file in this repository is unchanged.
- Round 3 implemented the backend and publication rules of Contract 2.4.2; the 2.5.0 frontend matching amendment does not change them.
- `.github/workflows/site.yml` runs only when someone starts it by hand, and it does not deploy Pages.
- `.github/workflows/nightly-monitor.yml` has no schedule and does not publish.
- The private Master Excel is not in git.

## Activate later, in this order

1. Create the private GitHub repository the owner approves. Put the review workspace there. Do not put it in this public repository.
2. Point `scripts\start_review.bat` at that private folder and at a separate checkout of the public website.
3. The owner reviews pending rows. Do not bulk-approve.
4. Publish once to a non-production checkout and look at the site.
5. Only then allow the public catalog file to be updated by the release step.
6. Only then set `PRIVATE_MONITOR` to enabled on the private repository and give that workflow permission to push. Do not add a schedule to the public repository. A real Pages deployment still needs an owner-approved target and a token stored outside the repository. Until a deployment is confirmed, the refresh date does not move.

## Roll back

1. Turn the nightly schedule off, or delete the schedule.
2. In the public website repository, restore the previous `site/data/catalog.json` from the last good commit.
3. Leave the private review folder as it is. Approvals are still there, so a later retry does not require re-entering decisions.
4. Do not delete the private review history to "undo" a bad public file. The public file and the approvals are separate.
