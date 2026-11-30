# Known-source monitor (Round 2)

The monitor answers one question: for an opportunity we already know about, what changed on its official source since the last check, and does a person need to review that change?

It does **not** publish the directory, approve a revision, or remove a listing. An approved 2026–2027 revision stays as it is until someone approves an exact replacement through the Round 1 workbook. The backend monitoring rules from Contract 2.4.2 remain unchanged by the 2.5.0 frontend amendment. This file is the operating note for the monitor.

Production stays frozen. There is no schedule, no Pages deploy, and no live monitoring in CI.

## What it monitors

Sources already recorded for a known program or offering:

- the program's official page
- the organization's official application page
- a known official PDF or another recorded first-party URL

Each source has a stable id. Checking it again updates the snapshot. It does not create a second source just because the page changed.

Historical 2025–2026 programs stay in the backend and are not shown as 2026–2027 offerings. Their official pages are still worth checking, because that same page may later announce a new cycle. A new cycle is a new offering. The monitor never rewrites the old offering's year.

## What it does not monitor

- Google, Bing, social media, newsletters, or directories
- pages that are not already on the source list
- links discovered while reading a page
- an organization's whole website
- brand-new programs that are not already in the review store

Known-source checks and new-program discovery are separate. This round does not build discovery.

## Layers

1. **Inventory.** The operator names the source id, program, offering, and URL. `--source` or `--all-listed` limits the run to that list.
2. **Fetch.** Record the source id, requested URL, final URL, time, HTTP status, content type, raw hash, ETag, and Last-Modified when the server sends them. The client sends a clear User-Agent, uses a short timeout, and retries only transient failures. It does not send credentials, disable TLS checks, or follow a redirect onto a host outside the source allowlist. A timeout, 403, TLS error, or JavaScript shell is a fetch failure. A 404 or 410 is a missing page. Neither one means the opportunity was cancelled.
3. **Normalize.** Keep two fingerprints: the raw bytes, and the reviewable text after scripts, styles, navigation, and footers are removed. A hash change by itself is not a fact change.
4. **Queue.** If the normalized text changed, write one review row with the added and removed lines, the program name, the official URL, and the time. The same text does not add another row. The monitor does not turn those lines into facts.

The regex extractor under `scripts/monitor/extract.py` is not part of this path.

## What a check does

| Result | What you see | What is written |
| --- | --- | --- |
| Unchanged | Normalized text matches the last good check. | A successful check. No review row. |
| Text changed | Added and removed lines. | One open review row. No factual candidate. |
| Unsupported | A timeout, 403, 404, 410, PDF, empty page, script-only page, or off-host redirect. | One unsupported row for that source. Approved facts stay. A repeat does not add a second row. |

## Operator workbook

`export` writes two sheets. **Source changes** is the queue. The owner fills Action and only the facts the page supports:

- No material change
- Update existing opportunity
- Add new annual cycle or opportunity
- Hold
- Report or replace an unusable source

An update or a new cycle creates a Round 1 candidate. It is not approved yet. **Review** shows the old material facts beside the proposed ones, including mode, location, dates, grades, pay, and fee. Approve on that sheet is the only approval. Empty Action and empty Decision do nothing.

A resolved row stays resolved until the normalized text changes. While a row is still open, a later change keeps the earlier unresolved lines in that same diff and makes the downloaded row stale. A pending candidate from the older text cannot be approved after that. A new cycle does not rewrite the historical offering, and it does not require the historical offering to be approved first. Fields the owner leaves blank stay as they were on an update, and stay unknown on a new cycle. A new city and state replace the old location. The old street, ZIP, and coordinates are cleared and are not used for distance.

## Where state lives

Nothing is written into `data/programs/` or `site/data/catalog.json`.

- Review store: the isolated workspace's `data/review/store.json` (observations, candidates, approved revisions).
- Check history: `--state-root` (`checks.json`, `last_report.txt`).
- Snapshots: `--snapshot-root` (default `<state-root>/snapshots`). One snapshot id per source and content hash. The same bytes are not stored twice. Each check still records its own retrieval time.

The CLI refuses a workspace or output directory inside this repository, so a run cannot land on the production checkout. Tests pass temporary directories.

## Run the fixture tests

```bash
python3 tests/round2/run_acceptance.py
```

The suite does not use the network. Round 1 stays at:

```bash
python3 tests/round1/run_acceptance.py
```

## Optional manual dry run

Use a disposable workspace. This does not touch production records.

```bash
WS=/tmp/dmv-r2-workspace
STATE=/tmp/dmv-r2-state
python3 scripts/monitor_tool.py \
  --workspace "$WS" \
  --state-root "$STATE" \
  --inventory testdata/round2/inventory.json \
  --fixtures testdata/round2/fixtures/manifest.json \
  --source river-official \
  --seed-fixtures \
  --dry-run
```

Drop `--dry-run` to write the isolated review store, snapshots, and a text report. Add `--source harbor-official` or repeat `--source` for a small allowlist. `--all-listed` checks only the inventory file.

`--live` is a manual allowlist fetch. Every URL must be repeated with `--allow-url`. It is not wired to GitHub Actions and it is not a crawl. Do not point `--workspace` at a checkout that contains the live catalog.

Download the workbook with the Round 1 `export` command, fill **Source changes**, and upload with `import`. That creates a candidate and does not approve it. Download again, set Decision to Approve on **Review**, and upload. That is the only approval. An edited fingerprint is rejected. The monitor has no approve command.

Ordinary HTML is the supported source. PDFs, blocked pages, missing pages, and script-only pages are unsuccessful checks. This round does not add PDF text, OCR, a browser, or an AI API.
