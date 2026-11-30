# dmv-opportunities

A directory of work opportunities — paid or unpaid — for high school students in DC, Maryland and Virginia: internships, volunteer positions, paid jobs, apprenticeships, research, job shadowing and counselor roles. Every published fact is quoted from the hosting organization's own page. Nothing is guessed.

**Live site:** https://fb2h.github.io/dmv-opportunities/ (GitHub Pages, published by the workflow below).

## How it is organized

```
CONTRACT.md                 The Data Schema and Contract — the governing specification. It wins over everything else here.
data/programs/<pid>.json    The master database: one file per program, with its offerings, sources and verbatim evidence.
data/imports/               Collector batches exactly as received. Never edited.
data/meta/                  Generated reports: gate_report.json, autocheck_report.json, merge_log.json, coverage_tasks.json
scripts/split_batch.py      Import a collector batch into data/programs/ (merges same-pid submissions, logs the merge).
scripts/autocheck.py        Invariant checks: dates must appear in a quoted source, no pattern-derived years, evidence present, enums valid, links alive.
scripts/build.py            The publication gate (Section 7.1) and the transformation to the public catalog (Section 8.1).
site/                       The website: static HTML + JS, no build tools. Reads site/data/catalog.json and site/data/zips.json.
.github/workflows/site.yml  TEMPORARY PRODUCTION FREEZE (Round 1.2): the legacy 2.3 autocheck does not run nightly, does not run on push to main, and has no Pages deploy job or deploy input. The live site stays as last deployed until an explicit migration/activation round. workflow_dispatch may run a non-publishing frozen autocheck only.
.github/workflows/round1-acceptance.yml  PR check: isolated Round 1 acceptance suite only. No secrets, no Pages deploy, no live-link monitor.
.github/workflows/round2-acceptance.yml  PR check: isolated Round 2 known-source monitor. No schedule, no secrets, no live fetches, no Pages deploy.
```

## Working locally

```bash
pip install -r requirements.txt
python scripts/split_batch.py data/imports/<batch>.json   # only when a new collector batch arrives
python scripts/autocheck.py                                 # add --links to check every source URL (needs open internet)
python scripts/build.py                                     # writes site/data/catalog.json
cd site && python -m http.server 8000                       # open http://localhost:8000
```

`build.py` publishes an offering only when the contract's gate passes: in scope, current cycle announced with evidence, cycle not ended, first-party source present. Its decisions and reasons are in `data/meta/gate_report.json`; the `disagreements_with_collector_flag` list is where a person should look first.

Contract 2.4.2 (Appendix C plus Round 1.1 / 1.2) established the directory membership and approval rules, retained in Contract 2.5.0. Round 1 implements that path against **isolated fixtures and a separate test catalog** only. It does not bulk-approve `data/programs/` or rewrite the live Pages catalog. See `scripts/review/README.md`.

Round 2 checks official sources already tied to known programs, saves a normalized text snapshot, and queues a text diff for a person to review. It does not extract facts, discover new programs, run on a schedule, or publish. The owner types any update in the Round 1 workbook. See `scripts/monitor/README.md`. The PR check is `.github/workflows/round2-acceptance.yml`.

Round 3 connects those pieces. The private review workspace is the backend. Excel is only the review file. A separate checkout receives the public catalog. Nightly checking is prepared and not scheduled. See `docs/windows-operator-guide.md`. The PR check is `.github/workflows/round3-acceptance.yml`.

**Production freeze.** Until an owner-reviewed migration/activation plan, merging this branch must not publish. The legacy builder in `.github/workflows/site.yml` is frozen (no schedule, no push-to-main, no Pages deploy path). The currently deployed GitHub Pages site remains untouched by that freeze. Do not run the Round 1 review tool against production records.

## Rules in one paragraph

Facts come only from the hosting organization's own page, PDF or notice, quoted verbatim. A recurring pattern ("applications usually open November 1") is recorded as a pattern, never as this year's date. Unknown is `null` with an issue recorded. Past cycles are never deleted — they predict the next cycle and drive the refresh schedule — but they are never displayed as if current. Splitting into offerings follows the contract; the frontend shows one card per program. Where the contract is silent, prefer showing more results; where it is explicit, the rule governs.

## Reporting a problem

Use *Report a problem* on any listing, or open an issue here. Please include the official link that shows the correct information.

**Round 4 requirements:** [Frontend requirements](docs/round4-frontend-requirements.md) records the owner-approved three-page structure and matching rules in Contract 2.5.0. This is a specification update; the frontend behavior and live deployment have not changed yet.
