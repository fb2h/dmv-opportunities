# Round 4 — Frontend Requirements

**Status:** Owner-approved product requirements; implementation pending.
**Governing specification:** [Data Schema Contract 2.5.0](../CONTRACT.md).

## 1. Purpose and scope

A free directory of work and practical opportunities for high school students in DC, Maryland, and Virginia. The existing scope, nine interest fields, six filters, and backend approval/publication rules remain unchanged. Online is a participation format, not an opportunity type.

## 2. Exactly three public pages

| Page | Requirements |
| --- | --- |
| `index.html` | Home and Explore are one page. A short sentence explains the directory, with the directory refresh date when available. Show the existing six filters, result count, sorting, and program list. Show all published programs immediately when no filters are selected. |
| `program.html?id=xxx` | Standalone shareable detail page using stable program ID; no modal or side panel. Initially show the offering selected in the matching list, with access to other published offerings. A link must work independently of prior browsing; an optional offering identifier can preserve a specific session. |
| `about.html` | Explain the mission, how data is verified, and the founder. The owner supplies the founder's name and approves public biographical content. Do not expose internal technical operating rules. |

No separate Feedback page. Keep a footer **Report a problem** link using GitHub Issues. Technical documentation refers to the maintainer as **the owner**.

## 3. Home page and responsive behavior

- Desktop: filters remain visible in a sidebar or across the top; choose during visual design.
- Mobile: filters are collapsed by default behind a **Filters** button so results are immediately accessible. Show the number of selected filters when applicable.
- Keep the existing six filters: ZIP/distance, current grade, season, Pay, participation format, and field of interest. Preserve Any/Clear behavior, reset, and deadline/distance/name sorting.
- On returning from a detail page, restore the selected filters, sort order, and scroll position.
- Do not introduce keyword search or a separate program-cost filter in this round.

## 4. Matching behavior

Evaluate all active conditions independently for each published offering, then aggregate once per program. Never combine facts across offerings.

- At least one offering matches all selected conditions: **Matching Opportunities**.
- No confirmed offering, but at least one with no definite mismatch and an unknown active condition: **Potential Matches**.
- Every offering has a definite mismatch: omit the program.
- No active filters: show all published programs. Unknown unselected conditions do not make a result potential.
- Preserve existing online distance exemption and separate online grouping under Contract D05, after applying confirmed-before-potential precedence.
- Potential Matches must include a short explanation (e.g. "These opportunities may fit your filters, but some information needs confirmation.") and concise offering-specific reasons on each card, such as Pay not stated, Grade eligibility not stated, or Location not confirmed. Do not misrepresent conditional compensation as unstated.

| Pay fact | Any | With Pay | No Pay |
| --- | --- | --- | --- |
| Confirmed wage or guaranteed stipend | No restriction | Match | Definite mismatch |
| Explicitly unpaid | No restriction | Definite mismatch | Match |
| Unknown, conditional, variable, or reimbursement only | No restriction | Potential | Potential |

Travel reimbursement alone is not Pay. Pay facts and existing derived values are unchanged; the new behavior affects query matching only. All other active conditions still apply.

## 5. Data interface and display design

Before visual design, inventory the actual `catalog.json` fields and generator output, reconcile them with the contract, and agree on a field-level mapping to list cards, detail pages, or internal-only use. Do not publish private review history or original workbooks. Preserve the contract's required list information, including primary deadline, application status, and known fees (required fee or no fee). Unknown fees appear on the detail page only (Contract 2.5.0, P10 and Section 9). Do not change the catalog schema without a separate reviewed decision.

## 6. Functional status at the start of Round 4

| Status | Functions |
| --- | --- |
| Implemented | Existing public directory and six filters; result count, sorting, reset, current ZIP/grade preference storage; existing modal details, official links and GitHub Issues reporting; basic responsive layout; backend migration, HTML change monitoring, human review, version protection and tested publication workflow. These are existing implementations, not claims of new frontend acceptance. |
| Pending activation | Private backend setup; real non-production Pages deployment test; live monitoring and actual production publication; review/approval of migrated content. |
| Planned in Round 4 | Three-page navigation; standalone details; default-collapsed mobile filters; restore search context on return; revised matching and Pay behavior; uncertainty reasons; About copy update; visual redesign; frontend regression and browser acceptance tests. |

## 7. Explicitly deferred

- Keyword search.
- Changes to expired-opportunity display or existing directory membership/withdrawal rules.
- User accounts, saved programs, reminders, separate Feedback page.
- Production activation, bulk approval, or modification of private data.

## 8. Sequence and acceptance

1. Record the approved requirements and amend the canonical contract.
2. Complete the frontend data dictionary and agree on list/detail display rules.
3. Run an owner-approved, isolated real GitHub Pages deployment test using non-sensitive test data; do not alter the live site or activate a schedule.
4. Compare HTML/CSS visual prototypes for the homepage and details, including mobile.
5. Implement the chosen design in HTML, CSS, and vanilla JavaScript.
6. Verify Contract Section 13, especially A07, A11–A12, A26, and A32–A38; also test direct shareable links, returning to the same result context, mobile filters, all results on initial unfiltered load, navigation, and no duplicate program cards.

The 2.5.0 specification alone does not implement these changes. Keep the production catalog, backend policy version, approval records, and deployment freeze intact. The owner approves the final design before frontend implementation.
