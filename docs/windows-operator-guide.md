# Ryan's review steps (Windows)

You do not need to edit code, run Git, or ask a chatbot to update the directory.

## Start the review program

1. Install Python 3 from python.org if it is not already installed. Check "Add python.exe to PATH".
2. Copy this project to your computer.
3. Double-click `scripts\start_review.bat`.
4. A window stays open. In the browser, open `http://127.0.0.1:8765/`.
5. That page works only on your computer. It does not publish the public website by itself.

The first time, someone who sets up the computer points the launcher at your private review folder:

`scripts\start_review.bat C:\DMVReview D:\DMVPublicCheckout`

The second folder is the isolated copy that receives the public catalog. Leave it out until publication is activated.

## Each review

1. Click **Download review Excel**.
2. Open the file. On the **Review** sheet, set Decision to Approve, Reject, or Hold. You may add a note. Leave Decision blank if you are not deciding that row.
3. On the **Source changes** sheet, use one Action only when the official page changed:
   - No material change
   - Update existing opportunity
   - Add new annual cycle or opportunity
   - Hold
   - Report or replace unusable source
4. Type a city and its state together when the location changed. Leave a fact blank when the page does not state it.
5. Save the Excel file.
6. On the local page, choose that file and click **Upload and apply decisions**.
7. Read the result summary. "Accepted" means that exact revision was saved. It is not on the public website yet.
8. When you are ready to publish the saved approvals, click **Publish or retry**.
9. If publish fails, the previous public file and your approvals stay. Fix the problem, then click **Publish or retry** again. You do not re-enter the decisions.

## What the page is telling you

- **Decision saved** means the review folder has your decisions.
- **Directory refreshed** changes only after a publish succeeds.
- A failed check of a website does not change an approved opportunity.

Close the black window when you are finished. Your decisions remain in the review folder.
