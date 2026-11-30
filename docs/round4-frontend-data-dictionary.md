# Round 4 — Frontend Data Dictionary

**Status:** Display decisions confirmed for Round 4 design; implementation pending. Display-only mapping; no catalog schema change.
**Governing specification:** [Data Schema Contract 2.5.0](../CONTRACT.md), Sections 8–9.
**Requirements:** [Round 4 Frontend Requirements](round4-frontend-requirements.md), Section 5.

## 1. Which catalog this is based on

| Catalog | Where | Notes |
| --- | --- | --- |
| Current production catalog | `site/data/catalog.json` | Legacy `build.py` output, `release-2026-09-18`, 117 programs / 126 offerings. Used here for real values and fill rates. |
| Round 4 target catalog | `scripts/review/catalog.py` (`build_catalog_document`) | Same field names, plus `lifecycle_status`, `directory_school_year` and optional top-level `refreshed_on`. **Emits `uncertainties: []` for every offering.** |

The frontend is designed against the **target generator's** shape. Where the two differ, that is noted below.

Field names differ slightly from the contract's TypeScript in Section 8 (`pay.filter_value` rather than `pay_filter_value`, `cost.filter_value` rather than `cost_filter_value`, and an inline `primary_deadline` object rather than `primary_deadline_id`). The meaning is the same. This document uses the names that actually appear in the catalog. Reconciling the contract text is left to the owner and is not a Round 4 frontend task.

## 2. Fill rates that shape the design

Counted from the production catalog, per offering (126 offerings in total):

| Fact | Present | Design consequence |
| --- | --- | --- |
| `eligibility.grades.values` | 47 (37%) | With a grade filter active, most results will be Potential Matches. The Potential section can be larger than Matching, so it must look like useful results, not leftovers. |
| `eligibility.age` | 89 (71%) | When grades are missing, the card shows the age rule instead (Contract A05: display age, never filter on it). |
| `primary_deadline` | 15 (12%) | Most cards have no deadline. 87 offerings have `application.window = rolling`, so "Rolling" is the most common deadline text. |
| `application_status = unknown` | 33 (26%) | "Status not stated" must look neutral, not like an error. |
| `cost.filter_value = unknown` | 117 (93%) | Showing "Fee not stated" on almost every card would be noise. Owner decision (Contract 2.5.0 P10/§9, A38): unknown fees appear on the detail page only. |
| `pay.filter_value` | no_pay 85, unknown 26 (4 of them conditional or variable), with_pay 15 | — |
| `delivery_mode = virtual` | 2 | The Online group will usually be small or empty. |
| `locations[].address` | 61 of 142 | Distance is approximate. All geocodes are `locality` or `postal_area`, so distance is always shown as "about N mi". |
| Programs with 2 or more offerings | 8 of 117 | "Other sessions" on the detail page is uncommon but must exist. |

## 3. Home page (`index.html`)

| Field | Display |
| --- | --- |
| `refreshed_on`, falling back to `generated_at` | "Directory updated Sep 18, 2026" under the intro sentence. |
| Count of displayed program cards | "42 opportunities". Counts programs, never offerings. |
| `release_id`, `schema_version`, `taxonomy_version`, `publication_policy_version`, `reference_date`, `directory_school_year`, `program_count`, `offering_count` | Internal only. |

## 4. List card

Each card shows **one selected offering**: the offering with the highest match status (Contract §9). Every value on the card comes from that offering, never mixed across offerings. Fields appear in this order.

| # | Field(s) | Card display | When missing |
| --- | --- | --- | --- |
| 1 | `name` | Program name; links to `program.html?id={program_id}&offering={offering_id}` | Always present |
| 2 | `organization.name` | Secondary line | Always present |
| 3 | `opportunity_types[]` | Small tags: Volunteer, Internship, Research, Paid job, Apprenticeship, Shadowing, Trainee / counselor | Always present |
| 4 | `locations[]` + user ZIP | "Bethesda, MD · about 8 mi". With several locations (`location_relation = alternatives`): "3 locations · nearest about 8 mi". When `delivery_mode = virtual`: "Online". | No city: use `location_label`. No coordinates: "Location not confirmed". |
| 5 | `season` | Summer / School year / Year-round / Summer and school year (`both`) | Always present |
| 6 | `pay.filter_value` | Paid / Unpaid / Unknown (see §6.1). The full `pay.label` goes on the detail page only; it may also inform query-time uncertainty reasons (§6.3). | — |
| 7 | `cost.filter_value` | `program_fee`: "Program fee (see details)". `no_program_fee`: "No fee". | `unknown`: no fee line on the card; the detail page shows "Fee not stated". |
| 8 | `eligibility.grades` / `eligibility.age` | "Grades 9–12". Without grades: "Ages 14–20" or "Age 16+". Neither: "Grade eligibility not stated". | — |
| 9 | `application_status` + `primary_deadline` + `application.window` | Status badge followed by deadline text (see §6.2), e.g. "Open · Deadline Mar 19, 2027" or "Open · Rolling" | — |
| 10 | Query-time match reasons | **Potential Matches cards only:** one short line per unknown active condition (see §6.3) | — |
| 11 | Other offerings of the program | "+1 more session" when the program has more than one published offering | — |

**Not shown on the card:** `summary` (cards stay short; it is the first thing on the detail page), subjects, sources, verification date.

## 5. Detail page (`program.html?id=…&offering=…`)

Opens on the offering named by `offering`. If that parameter is missing or invalid, it opens on the first offering. Sections appear in this order. A section with no data is left out entirely; empty headings are never shown. Do not add a separate "Information to confirm" section. Explain missing or conditional information within the relevant field or section; keep internal uncertainty notes private.

| Section | Fields | Display notes |
| --- | --- | --- |
| Header | `name`, `organization.name`, `opportunity_types`, status badge, primary deadline | Same text as the card. |
| Official links | `application.url`, `program_url` | Primary button: "Apply on official site" (`application.url`). Secondary link: "Program website" (`program_url`). When `application.url` is null, show only the program website link. |
| About this opportunity | `summary`, `cycle.label`, `subjects` (as field-of-interest tags) | — |
| How to apply | `application.route`, `application.selection`, `application.window`, `application.opens`, `application.deadlines[]`, `application.instructions`, `application.timing_notes[]` | Show every deadline with its kind (Final, Registration, Nomination, Other). Write `route` and `selection` as sentences, e.g. "Requires school nomination", "Competitive selection". **Label `timing_notes` "Typical timing in past cycles — not confirmed for this cycle."** |
| Eligibility | `eligibility.grades.raw` + `basis`, `age.raw`, `residency.raw`, `school.raw` + `eligible_districts`, `citizenship.raw`, `work_authorization.raw`, `gpa.raw`, `other[]`, `prerequisites` | Show the official wording (`raw`). Turn `basis` into a phrase, e.g. `rising_fall` → "grade in the fall after the program". Split `other` into Required and Preferred. When `logic = complex`: "Eligibility rules are complex — check the official page." |
| Pay and costs | `pay.label`, `cost.label`, `aid` | Official wording, labeled Pay / Fees / Financial assistance. When the fee is unknown: "Fee not stated". |
| Schedule | `schedule.start`/`start_raw`, `end`/`end_raw`, `duration`, `hours_per_week`, `schedule.schedule`, `lifecycle_status` | Prefer the parsed date; otherwise show the raw text. `lifecycle_status`: Scheduled / In progress / Completed / Cancelled; omit the line when unknown. |
| Location | `locations[]` (venue, address, city, state, zip), `delivery_mode`, `housing_mode`, approximate distance | List every location. When `geocode_precision` is not rooftop: "Distance is approximate." Housing: Commuter / Residential. |
| Requirements | `requirements[]` (`kind`, `raw`, `min_count`, `stage`) | e.g. "Interview (selection stage)", "2 recommendation letters" |
| Capacity | `capacity` | Show as written. |
| Other sessions | Other offerings of the same program | One row per offering: `cycle.label`, status, deadline. Each row links to `?id=…&offering=…`. |
| Sources and verification | `public_sources[]` (title, publisher, url), `public_evidence[]` (quote, source_url), `last_verified_at` | "Last verified Sep 8, 2026". Put the quotes under a collapsed heading, "Official wording". |
| Report a problem | `program_id`, `offering_id` | Link to a GitHub Issue with the program name and IDs filled in. |

## 6. Display text rules

### 6.1 Pay (card)

| `pay.filter_value` | Card text |
| --- | --- |
| `with_pay` | Paid |
| `no_pay` | Unpaid |
| `unknown` | Unknown |

Use exactly these three compensation labels. Unknown includes unstated, conditional, variable, and other unconfirmed compensation. Preserve the full official wording, including amounts and conditions, in the detail page. Potential Matches cards still show the specific query-time reasons in §6.3 (for example, "Pay not stated" or "Pay not guaranteed"), consistent with Contract §9. The short label does not change matching or compensation classification.

### 6.2 Application status and deadline

| `application_status` | Badge |
| --- | --- |
| `open` | Open |
| `not_yet_open` | Not yet open (adds "Opens {application.opens}" when known) |
| `closed` | Closed |
| `no_application` | No application needed |
| `unknown` | Status not stated |

Deadline text: `primary_deadline.label` with its kind when the kind is not final (e.g. "Nomination deadline Oct 2"). With no `primary_deadline`: "Rolling" when `window = rolling`, otherwise "Deadline not published".

- **Formatting:** labels such as "July 12, 23:45:00" and "March 19, 2027, 17:00:00" are written as "July 12, 11:45 PM" and "March 19, 2027, 5:00 PM".
- **Missing year:** a label without a year ("May 1") is shown as written. A year is never added.
- **Recalculation (Contract §8.1):** `application_status` and `primary_deadline.expired` are calculated when the catalog is built. The frontend recalculates them against today's date. It never makes an offering *more* open than the catalog says.
- **Sorting by deadline (Contract §9):** day-precision dates first, sorted exactly; then month-only dates; then offerings without a deadline. Each group is labeled.

### 6.3 Potential Match reasons

Reasons are generated **at query time** from the active filters whose result is `unknown` for the selected offering. They are not read from `uncertainties`; the target generator leaves that field empty.

| Active filter returns unknown | Reason text |
| --- | --- |
| Pay, label "Pay: not stated" | Pay not stated |
| Pay, any other label | Pay not guaranteed |
| Grade, no grade values | Grade eligibility not stated |
| Grade, grade basis cannot be converted with confidence | Grade eligibility unclear |
| Distance, no usable coordinates | Location not confirmed |
| Participation format unknown | Format not confirmed |
| `eligibility.logic = complex` | Eligibility rules need checking |

The Potential Matches heading carries the explanation from Requirements §4: "These opportunities may fit your filters, but some information needs confirmation."

## 7. Internal-only fields (never displayed)

`aliases` (all empty; possible use for future keyword search), `organization.type`, `organization.host_state`, `recurrence`, `location_relation` (used only for logic), `pay.filter_value` and `cost.filter_value` (used only for logic and label choice), `locations[].latitude` / `longitude` / `distance_eligible` / `geocode_precision` / `address_kind`, `eligibility.grades.values` and `basis` (matching; basis also feeds the eligibility phrase), `eligibility.logic` (logic), `uncertainties[].field_path` / `reason`, `public_evidence[].field_paths` / `locator`, `published_at`, `directory_school_year`.

## 8. Confirmed display decisions

1. **Short Pay label (§6.1).** Use exactly Paid / Unpaid / Unknown on cards. Keep official compensation details on the detail page and specific query-time reasons on Potential Matches cards.
2. **Fee amount on the card (§4 row 7).** Use "Program fee (see details)" for a confirmed required fee and "No fee" for a confirmed absence of fees. Show actual fee amounts and official wording in details only. Omit unknown fees on cards; show "Fee not stated" in details.
3. **Detail page uncertainty.** Do not create a separate "Information to confirm" section in Round 4. Explain missing or conditional facts inline in their relevant sections. Potential Matches cards retain their query-time reasons. Do not expose internal `uncertainties` notes or change the generator.

These decisions concern presentation only. Matching rules, catalog data, backend code, and version constants are unchanged.
