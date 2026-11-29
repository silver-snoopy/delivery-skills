# Delivery Ledger — Metrics & Ownership Reference

This is the living reference for how Delivery Ledger isolates team ownership and computes every figure across `manager_`, `dm_`, and `person_` reports. Every metric is defined in **`Input + Rules = Outcome`** form, backed by deterministic replay of Azure DevOps revision history under one observation bound.

For the full formal design specification and metamorphic test oracle, see [docs/superpowers/specs/2026-11-28-ownership-boundary-design.md](superpowers/specs/2026-11-28-ownership-boundary-design.md).

---

## Plain-English Guide: What Each Metric Means (and Common Surprises)

Before diving into the formal rules below, here is what the numbers mean in plain language — and why a figure sometimes looks surprising at first glance:

- **How ownership protects your team in both directions:** On shared multi-vendor boards, assigning a ticket to one of our engineers solely to review it (`In Review`) does **not** make it ours — so another vendor's 60-day wait or QA bounces never pollute our metrics (**anti-blame-dumping**). Conversely, handing a ticket we built to a customer QA tester or PO in `In Review`, `Ready for QA`, `On Hold`, or `Blocked` keeps it ours, and an external engineer grabbing an `Active` ticket at the last minute to click `Closed` cannot steal our delivery credit (**anti-credit-theft**).
- **`Handed off` vs. `Removed` mid-sprint:** Planned items we did not finish split into three distinct outcomes at sprint end:
  - **Carried over (`carry`)**: still open and ours (on this sprint or moved to a later sprint in our calendar).
  - **Handed off (`handed_off`)**: still on the board or closed, but ownership moved to another team or an external engineer. Shown as `−K handed off` on the `Scope` line when non-zero, and **kept in the DM status denominator** so handing work away never makes a sprint look `GREEN` as *"All planned work items were removed"*.
  - **Removed (`removed`)**: cut (`Removed` / `Won't Fix`), sent back to the backlog, or retyped away from the team's counting level. Removed items leave the DM status denominator.
- **Why rework on an earlier sprint's ticket isn't double-counted:** Every work item has **one** first delivery event. If a ticket delivered in Sprint 28 is reopened in Sprint 29, Delivery Ledger flags the reopen (affecting first-time pass and showing a `dm_` notice) and tracks active rework, but it **never** counts a second delivery and **never** inflates Sprint 29's `+added` scope.
- **Why `Build time` shows `<0.1 day` or `(m of n measured)`:** Build time measures only our engineers' hands-on active building time before the first QA handoff (excluding waiting, holds, `Blocked`, and external gaps). A genuinely positive median shorter than 72 minutes (`< 0.05` days) renders as **`<0.1 day`** (never `0 days` or `-0.0`). If an engineer built work off-board and closed the ticket straight from `New` or `In Review` without ever entering a building state, the delivery still counts, while its build time is unmeasured and excluded from the median — which is why the subtitle shows `(last 3 sprints, m of n measured)`.
- **Why an item can disappear from our open list and still count when closed (credit-reclaim seam):** While a ticket is open in `Active`, live ownership follows whoever is actively building it right now — so if an external engineer takes it in `Active`, our engineer stops getting `WIP` or `Stuck` alerts immediately. If our engineer had already done the majority of the building and that external engineer briefly held `Active` across sprint end before closing it, Delivery Ledger prioritizes anti-credit-theft at close and reclaims delivery credit for our team, flagging the item with an `external_handoff_ours` notice on `dm_` so you can see exactly what happened.

---

## Visual Overview

1. **Work Item State Partition & Team Ownership State Machine** — [editable `.drawio` source](diagrams/ownership-state-machine.drawio)

   ![Work Item State Partition and Team Ownership State Machine](diagrams/ownership-state-machine.drawio.png)

2. **Sprint Timeline (`s0 / t0 / t1 / obs_end`) & Metric Pipeline** — [editable `.drawio` source](diagrams/sprint-metric-pipeline.drawio)

   ![Sprint Timeline and Metric Pipeline](diagrams/sprint-metric-pipeline.drawio.png)

---

## 1. The Multi-Vendor Squad Model

Delivery Ledger reports on the engineers who report to one delivery manager (DM), grouped into teams in `team.csv`. A team may be 100% of a Scrum squad or a small slice — for example, 3 FTEs inside a 30-FTE squad alongside customer engineers and other vendors.

Stakeholders read `manager_` to see **what our people own, build, and deliver**. The DM reads `dm_` to manage **our people's** risks and actions. Naive assignee rules break on shared multi-vendor boards in both directions:

- **Blame dumping & inherited baggage:** Assigning a ticket to one of our engineers solely while it sits in `In Review` (waiting) — or rescuing a ticket another vendor left idle for 60 days — must not dump external wait time, zero/negative build time, or pre-takeover QA bounces onto our metrics. Likewise, open work reassigned away to an external engineer must stop firing `Waiting`, `Stuck`, `Too much WIP`, and `RED` alerts against our team.
- **Credit theft & QA/PO handoffs:** Reassigning a built ticket to a customer QA tester or PO in `In Review`, `Ready for QA`, `On Hold`, or `Blocked` must never strip our team's ownership or delivery credit. Nor should an external engineer grabbing an `Active` ticket right before closing steal credit for work our engineer built.
- **Sloppy board hygiene:** When our engineer builds work off-board and moves a ticket straight `New -> In Review -> Closed` (or `New -> Closed`), delivery still counts for our team while `build_time` stays unmeasured (`None`, never `0` or `-0.0`).

Delivery Ledger solves these cleanly using four explicit model objects:

1. **First delivered event (`first_delivered_event`)** — locks delivery sprint, type eligibility, and historical clocks permanently upon first delivered close.
2. **Tick-level ownership over time (`ours_at_tick`)** — evaluates ownership at every microsecond on one unified parent+child interval grid, distinguishing four actor classes (`ours`, `other_roster`, `external`, `unassigned`).
3. **Frozen day-1 commitment (`planned` at `t0`)** — guarantees exact 4-way scope conservation (`|planned| == |delivered_planned| + |carry| + |handed_off| + |removed|`).
4. **Single exclusive observation bound (`obs_end`)** — every discovery, settlement, quality, running-view, and `person` calculation reads only events strictly before `obs_end`.

---

## 2. Core Primitives & Ownership Rules

### 2.1 Canonical Event Stream & Observation Bounds (`obs_end`, `settle_bound`)

- **Monotonicity-first clamping (before filtering):** Every revision timestamp is parsed to integer UTC microseconds since epoch (`raw_ts_us`), sorted by `rev` ascending, and clamped monotonically: `t_eff[0] = raw_ts_us[0]`, `t_eff[i] = max(t_eff[i - 1], raw_ts_us[i])` (with a cache warning if any raw timestamp moved backward). Every filter, snapshot, and duration uses `t_eff` exclusively.
- **Semantic revision deduplication:** Semantic fields are `(type, state, category, reason, iteration, area, assigned, parent, title, normalized_tags)`. Comment/description edits that change no semantic field are **no-op revisions** — they never reset `No movement` (`stale`) and never skew area weights in `rest`.
- **Single-pass child fetch & start-of-fetch stamp:** `ado.fetch()` stamps `fetched` at the **start** of the fetch (providing a safe lower bound for `settle_bound`) and expands children (`[System.Parent] IN (ids)`) for `query | assigned_ever | bug_parents` in **one pass** (idempotent across runs, with no recursive grandchild creep).
- **Single observation bound (`obs_end`):**
  - Cache files record `fetched` at microsecond precision (`trusted_fetched_us`). `fetch_vis_bound` is `trusted_fetched_us + 1 μs` (or `+ 1_000_000 μs` for legacy whole-second caches). Any cached revision with `t_eff >= fetch_vis_bound` emits a `warning:` and is excluded.
  - When `--today D` is explicitly passed and `day_start(D) < fetch_vis_bound`, **`obs_end = day_start(D)`** (00:00:00 local on `D`, ensuring bit-for-bit historical reproducibility). Otherwise, **`obs_end = fetch_vis_bound`**.
  - Only events with **`t_eff < obs_end`** are visible.
- **Closed-sprint settlement precondition (`settle_bound`):**
  - Define `settle_bound = min(trusted_fetched_us, obs_end)`. Every closed-sprint consumer (`report`, `report --sprint S`, `person`) settles a sprint `S` only when **`S.end < today` AND `t1 <= settle_bound`**.
  - **Monday-morning offline cache guard:** If `report --offline` runs on Monday using a Friday-noon cache (`settle_bound < t1` for the sprint that ended Friday), Delivery Ledger picks the latest settled sprint with `t1 <= settle_bound` and emits a `warning:` that the Friday sprint ended after the cached fetch time. Passing explicit `--sprint S` for an unsettled sprint fails with an error directing the DM to fetch fresh data.
- **Sprint boundaries & day-0 running guard:**
  - Each valid sprint satisfies `1 <= (end - start).days + 1 <= 42` days in the configured `timezone`, with `s0 = day_start(start)`, `t0 = day_end(start)` (exclusive end of day 1), and `t1 = day_end(end)` (exclusive end of sprint). Let **`sprint_at`** be the mapping from each valid sprint iteration path `S.path` to its sprint descriptor (`start`, `end`, `name`, `path`).
  - For a running sprint (`S.start <= today <= S.end`), `now = min(day_start(today), settle_bound)` and `running_active = (now > s0)`.
  - On sprint day 1 (`today == S.start`, `day == 0`) or when cached data predates sprint start (`now <= s0`), `Current sprint` displays *"No running snapshot yet (sprint starts today / cached board data predates sprint start)."* and `team_actions` runs with `running_active = False` so closed-sprint actions (including `Nothing delivered` and closed `No work`) remain visible without firing false day-0 `No work` alerts. When `running_active` is true, the running snapshot reads strictly `t_eff < now` with first-day plan clamp `t0_run = min(t0, now)`.
- **Boundary vs. interval lookups:** `state_before(h, t)` (`t_eff < t`) is used for all boundary snapshots (`s0`, `t0`, `t1`, `now`) and cross-item lookups at delivery close (`ev.t_eff`). `state_at(h, t)` (`t_eff <= t`) is used only at the left endpoint `lo` of half-open intervals `[lo, hi)`.

### 2.2 Four-Phase Revision State Partition (Strict Precedence)

Every revision row `r` (with ADO category in `{Proposed, InProgress, Resolved, Completed, Removed}` and exact case-insensitive tag set `norm_tags(r)`) belongs to **exactly one** of four disjoint phases:

| Precedence | Phase | Exact Predicate | Notes |
|---|---|---|---|
| **1** | **Closed** | `r.category in ("Completed", "Removed")` | Terminal. Split into `is_cut` (`Removed`, or `Completed` with `reason` in `not_delivered_reasons`) vs. `is_delivered_rev` (`Completed` and not `is_cut`). Waiting, hold, and test predicates are always `False` once closed. |
| **2** | **Protected** | `not is_closed` and (`is_waiting` or `is_held` or `is_test`) | `is_waiting`: `state in waiting_states` or `"blocked"` tag. `is_held`: `state in hold_states` or `"blocked"` tag. `is_test`: `state in test_states`. **Wins over `Proposed`** (e.g., Proposed-category `Ready for QA` or `New + Blocked` is Protected). Proposed-category **non-test** protected states (`r.category == "Proposed" and not is_test(r)`) do not accumulate `*_prot_us` in Branch 2 (§2.4). |
| **3a** | **Building** | `r.category in ("InProgress", "Resolved")` and `not is_protected` | Active hands-on work. Strictly disjoint from Closed, Waiting, Hold, `Blocked`, and Test. |
| **3b** | **Unprotected Proposed** | `r.category == "Proposed"` and `not is_protected` | Unstarted backlog/sprint-planning state. |

### 2.3 Four-Way Actor Identity

For a team `T`, every lower-cased assignee email maps to one of four mutually exclusive classes:

| Class | Definition | Role in Ownership & Notices |
|---|---|---|
| `ours` | Email is in team `T` (`team.csv`) | Competes for team `T` ownership and credit. |
| `other_roster` | Email is in another team in `team.csv` | Counts in `non_ours` for tie-breaking (teams compete symmetrically); labeled as internal team transfer (`roster_handoff`) in `dm_` notices. |
| `external` | Non-empty email not in `team.csv` | Counts in `non_ours` for tie-breaking (customer / other vendor); labeled as external handoff (`external_handoff_*`) in `dm_` notices. |
| `unassigned` | Blank email | Tracked separately in `unassigned_build_us` / `unassigned_prot_us` so unassigned time never silently turns into our credit or non-ours credit. |

### 2.4 Team Ownership (`owned_delivered` & `ours_open`), QA/PO Safety & Story vs. Task Guidance

Delivery Ledger constructs **one unified interval grid `G`** per `(team, item)` up to `obs_end` combining every timestamp of `h`, every linked child's link/unlink/state/assignee transitions, unlisted-Bug parent type transitions, and derived threshold-crossing points (`t_cross`). Each interval `iv = [lo, hi)` (`dt = hi - lo > 0`) records its count eligibility **`iv.is_counted`** (evaluated at `state_at(h, lo)` and its parent at `lo`).

On each interval `[lo, hi)`:
- **Building intervals** (`is_building_state(r)` with either no open/delivered children or at least one building open child) accumulate integer-microsecond build wall-clock time into `our_build_us`, `non_ours_build_us` (tracking `other_roster` and `external` separately), or `unassigned_build_us`, and update **`last_builder`** whenever at least one identified actor is building (`last_builder(h, t)` is the actor-class set from the latest building interval strictly before `t` with non-empty `builders_at(h, lo)`, or `set()` if none).
- **Protected intervals:**
  - **Protected parent precedence:** A protected parent Story (`is_protected(r)`) with building children accumulates **no** build time — the parent's Protected phase takes precedence. Its protected actors (`protected_actors_at(h, lo)`) come from open children that are `is_protected` or `is_active` (if any are assigned), falling back to the parent's own assignee; on a building parent Story whose open children have zero building children and at least one protected child, `protected_actors_at` takes the protected children's assignees.
  - **Proposed non-test backlog exclusion (Branch 2):** Proposed-category **non-test** protected states (`r.category == "Proposed" and not is_test(r)`, such as `New + Blocked` or Proposed-category hold/waiting backlog states) do **not** accumulate `our_prot_us`, `non_ours_prot_us`, or `unassigned_prot_us`.
  - **Proposed-category `test_states` (e.g., `Ready for QA`) and all non-Proposed protected states** (including `Active` Stories whose open children are all protected) accumulate `our_prot_us`, `non_ours_prot_us`, or `unassigned_prot_us`.
- **Work-accumulating predicate `has_active_or_prot_work(h, lo)`:** `True` on intervals that accumulate build or protected time above — i.e., `(is_protected(r) and not (r.category == "Proposed" and not is_test(r)))` OR `(is_building_state(r) and ((not open_kids and not delivered_kids) or any(is_building_state(kr) or is_protected(kr) for kr in open_kids)))`.

#### Core Builder Ownership Predicate (`builder_owned_at_totals`)

Let `total_build_us = our_build_us + non_ours_build_us + unassigned_build_us` and `total_prot_us = our_prot_us + non_ours_prot_us + unassigned_prot_us`:

1. **Branch 1 — Any building time existed (`total_build_us > 0`):**
   - Always takes precedence whenever build time exists (even if the item later enters a Proposed-category non-test protected state).
   - If `our_build_us == 0`: **`False`** (external-built or unassigned-built; a review-only touch can never inherit it).
   - Otherwise: **`("ours" in last_builder) or (our_build_us >= non_ours_build_us)`** — *"last identified active builder, OR at least as much attributed build wall-clock time as non-team builders."*
   - **Open-vs-delivery seam:** While open in `Active`, `ours_open` follows the current active builder so operational alerts stop immediately on handoff; at delivery, Branch 1 prioritizes anti-credit-theft even if an external actor briefly held `Active` across a sprint boundary before closing, and `external_handoff_ours` surfaces the reclaimed credit on `dm_`.
2. **Branch 2 — Zero building time anywhere (`total_build_us == 0`), positive protected time (`total_prot_us > 0`):**
   - **`our_prot_us > 0 and our_prot_us >= non_ours_prot_us + unassigned_prot_us`** — covers sloppy `New -> In Review -> Closed` and Proposed-category `test_states` (excluding Proposed-category non-test backlog time) while ensuring a 1-day closer can never inherit a 60-day external or unassigned protected wait.
3. **Branch 3 — Zero building and zero protected time (`total_build_us == 0` and `total_prot_us == 0`):** returns `None`.

#### Delivered Ownership (`owned_delivered`) & Open Ownership (`ours_open`)

- **`owned_delivered(h, obs_end)`** requires `ev = first_delivered_event(h, obs_end)`:
  1. Evaluate `builder_owned_at_totals` over `(-∞, ev.t_eff)`. If non-`None`, return it.
  2. **Never-built, never-protected fallback (`New -> Closed` / created-closed):** inspect linked non-cut children strictly before close (`state_before(child, ev.t_eff)` — isolating against same-timestamp post-close child edits); if none are assigned, fall back to `ev.row["assigned"]`; if cleared on close, inspect one parent revision back. Return `"ours" in actors`.
- **`ours_open(h, boundary_ts)`** evaluates exact tick ownership `ours_at_tick(h, boundary_ts - 1 μs)`:
  - **Closed:** `False`.
  - **Protected:** for a Proposed-category non-test protected state with no open active or test children (such as `New + Blocked`), use `bool(builder_owned_at_totals(totals))` when `total_build_us > 0`, and otherwise (with zero build time, even if earlier protected time existed) follow the current assignee (open non-closed children assignees, falling back to `r.assigned`, returning `False` when unassigned). For all other protected states (non-Proposed protected states, Proposed-category `test_states`, or Proposed parents with open active/test children), evaluate `bool(builder_owned_at_totals(totals))` — preserving ownership across customer QA/PO reassignments.
  - **Building:** active building children (or parent if no children) decide immediately when assigned (`ours -> True`, `non_ours -> False`); unassigned building falls back to `builder_owned_at_totals`. For Stories whose open children are all protected (e.g., QA handoff), ownership follows `builder_owned_at_totals` (never falling through to QA tester or coordinator). For Sprint Planning Stories (`Active` parent with all `New` children) or all-tasks-completed Stories awaiting PO closure, zero fake unassigned build time is accumulated.
  - **Unprotected Proposed:** open unprotected child assignees (falling back to parent assignee), then prior `builder_owned_at_totals` if unassigned.
  - **Derived crossing splits (`t_cross`):** When ownership can flip inside a Branch-2 `prot_us`-accumulating interval (crossing the 50% threshold), `G` splits at the exact microsecond `t_cross`, making tick ownership invariant to arbitrary grid splits (such as title-only edits).

#### Story vs. Task Guidance & Roster Snapshot Disclosure

- **Whole-item counting & nested exclusion:** Every item is whole-counted per team (`count`: `"stories"`, `"tasks"`, or an explicit list of work item types). Children that are themselves counted are excluded from parent attribution so nested counted items are never double-counted.
- **Multi-vendor Story vs. Task guidance:** For `count: "stories"`, the parent Story's own phase governs workflow phase while open children carry building attribution (and a protected parent Story accumulates no build time). **In heavily shared multi-vendor squads where multiple vendors routinely split tasks under shared User Stories — or on boards that leave Stories `Proposed` while executing work in child Tasks — configure `count: "tasks"`.** When a Story-counting team has active child tasks assigned to our team under an open `Proposed` Story, `dm_` emits a `proposed_with_active_kids` notice.
- **Sprint calendar (`iteration_root`, rollover-safe & case-insensitive):**
  - `root_of(path)` strips the sprint leaf and intermediate time-period containers — dated containers `> 42` days OR undated trailing segments matching `YYYY`, `YYYY-YY`/`YYYY_YYYY`/`YYYY/YY`, `FY26`/`FY2026`, `Q1`–`Q4`, `H1`–`H2`, `PI-N`, or `Release N` (case-insensitively) with non-overlapping descendant sprints — so Year/FY/Quarter/Half/PI/Release rollovers stay on one continuous sprint calendar. *(Undated labels like `FY26 Q1`, `2026 Q1`, `CY2026`, or `Release 3.1` require pinning a 2+ segment `iteration_root`; period-above-team layouts like `Proj\Release 3\TeamA\...` cannot roll over automatically.)*
  - Teams can pin `"iteration_root"` in `config.json` (inferred during `init`). **`matches_iteration_root`** compares paths **case-insensitively**: a **2+ segment** explicit `iteration_root` (e.g., `Project\TeamA`) matches any descendant container beneath it, while a **1-segment** project root (e.g., `Project`) matches only sprints whose stripped root is `Project` (excluding sibling sub-teams).
  - **`same_iteration_root(later, S)`** honors a team's pinned `iteration_root` across arbitrary descendant containers (case-insensitively), or compares `root_of(later.path) == root_of(S.path)` case-insensitively when unpinned.
  - If `"iteration_root"` is omitted, Delivery Ledger infers the root ranked by owned active/protected work time and owned sprint item count. Staffed sprints with zero deliveries remain in the team's calendar and throughput denominator.
- **Roster snapshot disclosure:** `team.csv` represents the **current roster snapshot** (there is no retroactive dated team-transfer history). Editing a person's team in `team.csv` restates historical team reports.

---

## 3. Metric-by-Metric Specification (`Input + Rules = Outcome`)

All metrics below are evaluated under the single exclusive observation bound `obs_end`.

### 3.1 Planned Work Items (`planned`)

- **Input:** Visible cache items (`t_eff < obs_end`); sprint instants `s0` (day 1 00:00) and `t0` (day 2 00:00).
- **Rules:** An item `h` is in `planned` iff **either**:
  1. **Open and ours at `t0`:** `is_counted_at(h, t0)` is `True`, `state_before(h, t0)` is on `S.path`, not closed, not already delivered before `t0`, and `ours_open(h, t0)` is `True`; **OR**
  2. **Pre-existing sprint item finished on day 1:** `is_counted_at(h, s0)` is `True`, `state_before(h, s0)` was open on `S.path` with `ours_open(h, s0)`, AND `ev = first_delivered_event(h, obs_end)` satisfies `s0 <= ev.t_eff < t0`, `ev.row["iteration"] == S.path`, `is_counted_at_event(h, ev)`, and `owned_delivered(h, obs_end)`.
- **Outcome:** Frozen commitment set `planned`. A later type change (e.g., `Story -> Task`) before `t1` on an undelivered planned item moves it to `removed` rather than erasing it from `planned`.

### 3.2 Delivered, Planned Delivered, Late, and 5-Way Origin

- **Input:** All items `h` with `ev = first_delivered_event(h, obs_end)` where `ev.row["iteration"] == S.path`, `is_counted_at_event(h, ev)`, and `owned_delivered(h, obs_end)`.
- **Rules:**
  - `delivered = { h.id | closed_in(h, S.path, obs_end) and owned_delivered(h, obs_end) }`.
  - `delivered_planned = delivered ∩ planned`.
  - Let `grace = late_grace_days_of(cfg, team)` from top-level `late_grace_days` (default `0`, whole number `0..365`) or per-team override `teams.<TEAM>.late_grace_days`. Define `late_cutoff(S) = day_end(add_workdays(S.end, grace), timezone)` (exclusive local midnight after advancing `grace` Mon–Fri working days from `S.end`; equals `t1` when `grace == 0`).
  - `late = { h.id in delivered | ev.t_eff >= late_cutoff(S) }` — orthogonal to origin; applies to **any** delivered work item closed at or after `late_cutoff(S)`. `late_grace_days` changes **only** the `Late` flag; delivery credit (`obs_end`), `Origin` (`s0`, `t0`, `planned`/`added`), scope partition (`t1`), and sprint settlement (`t1 <= settle_bound`) retain their existing boundaries unchanged.
  - **Exhaustive, mutually exclusive 5-way `Origin`** for every `h.id in delivered` (evaluated in order):
    1. **`Planned`** — `h.id in planned`.
    2. **`Pre-sprint`** — not in `planned` and `ev.t_eff < s0`.
    3. **`Day 1`** — not in `planned` and `s0 <= ev.t_eff < t0` (created or moved onto the sprint on day 1 and delivered the same day before plan freeze).
    4. **`Added`** — not in `planned`, `ev.t_eff >= t0`, and `h.id in added` (has an in-sprint pre-delivery open witness).
    5. **`Direct / post-sprint close`** — not in `planned`, `ev.t_eff >= t0`, and not in `added` (created directly as closed in-sprint, or entered and closed after `t1`; carries an amber `Late` chip whenever `ev.t_eff >= late_cutoff(S)`).
- **Outcome:**
  - Manager tile 1: **`|delivered_planned| of |planned|`** (`planned work items delivered`).
  - Manager tile 2: **`|delivered|`** (`work items delivered in total`).
  - Manager **`Delivered items (N[, K late])`** panel showing `Work item`, `Title`, `Origin`, and an optional `Late` column with amber `Late` chips when any delivered item closed at or after `late_cutoff(S)` (i.e. after `S.end` when `late_grace_days == 0`, or after the last day of the configured working-day grace window).

### 3.3 Planned Items Carried Over (`carry`), Handed Off (`handed_off`), Removed (`removed`), and Times Carried

- **Input:** Every `id in planned \ delivered_planned`; sprint-end snapshot `row1 = state_before(h, t1)`; `sprint_at` (§2.1).
- **Rules:**
  - **Post-sprint settlement guard:** A post-sprint close in `[t1, obs_end)` (whether inside a `late_grace_days` window or flagged `Late` at `>= late_cutoff(S)`) supersedes `carry` **only if `id in delivered_planned`** (meaning `owned_delivered` is `True`). If a planned item was open at `t1` and closed later on `S.path` *without* our delivery credit, it is not in `delivered_planned` and is classified strictly by its `t1` state (with an `external_handoff_away` or `roster_handoff` notice on `dm_`).
  - Let `later = sprint_at.get(row1["iteration"])` if `row1` else `None`, and let `eligible_later` be `True` when `later` is a valid sprint starting after `S.start` under `same_iteration_root(later, S)` (honoring pinned `iteration_root` and surviving Year/FY/Quarter/Half/PI/Release rollovers).
  - **`still_open_ours(h, t1)`** `= row1 is not None and not is_closed(row1) and is_counted_at(h, t1) and (row1["iteration"] == S.path or eligible_later) and ours_open(h, t1)`.
  - **4-way Scope partition (`planned = delivered_planned ⊔ carry ⊔ handed_off ⊔ removed`):**
    - If `still_open_ours(h, t1)` -> **`carry`**.
    - Else if ownership transferred away from our team (still open and counted on any valid sprint at `t1` under a non-ours owner, OR delivered in `[s0, t1)` while counted at the delivery event by a non-ours owner) -> **`handed_off`**.
    - Else (returned to backlog / moved off-sprint, cut via `is_cut`, or retyped away from the team's counted level before `t1`) -> **`removed`**.
  - **`Times carried`** = cumulative count of ended sprints up to and including `S` where `id in carry`.
  - **`On Hold`** = count of Mon–Fri dates in `[S.start, S.end]` overlapping any interval in `[s0, min(t1, obs_end))` where `is_held` AND `ours_on_interval` hold (context only; never alters figures or status).
- **Outcome:**
  - `Scope` line reports `−|removed| removed mid-sprint`, `−|handed_off| handed off` (shown when `|handed_off| > 0`), and `|carry| planned work item(s) carried over` (or `no planned work items carried over`).
  - **`Planned items carried over (C)[ (H On Hold)]`** panel showing `Work item`, `Title`, `Times carried`, `At sprint end`, `On Hold`, and `Reason` (from local `notes.md` carry-over answer).

### 3.4 Added Mid-Sprint (`added`) & Scope Line

- **Input:** Items `h` with `h.id not in planned`; unified grid `G` over `[t0, t1)`.
- **Rules:**
  - For each interval `iv = [lo, hi)` on `G`, define `on_S_and_ours(h, lo) = (state_at(h, lo) is not None and state_at(h, lo)["iteration"] == S.path and iv.is_counted and ours_on_interval(h, lo))`.
  - Let `ev = first_delivered_event(h, obs_end)` (on any sprint). When `ev` exists, set `witness_upper = min(t1, ev.t_eff)` (blocking items already delivered in an earlier sprint and reopened during `S` from inflating `+added`); otherwise `witness_upper = t1`.
  - `h.id in added` iff `h.id not in planned` AND there exists a **witness instant** `t_w in [t0, witness_upper)` on `G` where `on_S_and_ours` transitions `False -> True` (including a derived `t_cross`), AND either:
    - `h.id in delivered and ev.t_eff >= t0`, **OR**
    - `(ev is None or ev.t_eff >= t1)` and `still_open_ours(h, t1)` (so a future-sprint delivery never retroactively erases `S.added`).
  - Define `other_unplanned = |delivered \ (planned ∪ added)|` (the sum of `Pre-sprint`, `Day 1`, and `Direct / post-sprint close` deliveries).
- **Outcome:** Single `Scope` line below Delivery stats: `+|added| added / −|removed| removed mid-sprint` (plus `· −|handed_off| handed off` whenever `|handed_off| > 0`) `· |carry| planned work item(s) carried over` — appending `· +<K> other unplanned delivered` whenever `other_unplanned > 0` so `planned`, `Scope`, and `total delivered` reconcile on sight.

### 3.5 Capacity (`available` PD) & Throughput (`work items per 10 person-days`)

- **Input:** `team.csv` (`joined`, `left`, `allocation`), `vacations.xlsx` (plus `half_day_codes`), `team_sprints(obs_end)`, and `delivered` counts across `now_window` (last 3 sprints) and `before_window` (preceding 3 sprints).
- **Rules:**
  - Per-member sprint capacity: `available = (len(working_days) - leave_days) * allocation`, counting Mon–Fri days in `[S.start, S.end]` within `[joined, left)`.
  - Multi-sprint window capacity deduplicates working calendar dates across any overlapping sprints.
  - Staffed sprints with zero deliveries remain in `team_sprints(obs_end)` and contribute their available PD to the denominator.
  - Window throughput = `sum(|delivered(s)|) / window_available * 10` (`None` -> `–` when `window_available == 0`).
  - Delta arrow compares `now_window` vs. `before_window` at 1-decimal displayed precision; higher is green, lower is red.
- **Outcome:** `X.Y` (or `–`) on Manager tile 3 (`work items per 10 person-days`) and trend row `Work items per 10 PD`.

### 3.6 Build Time Median (`build_time`)

- **Input:** Delivered items `h` in `now_window` (last 3 sprints), `before_window` (preceding 3 sprints), and single sprint `s`.
- **Rules:**
  - If `our_build_us(h, ev.t_eff) == 0`: `build_us(h) = None` (**unmeasured** — excluded from the median rather than counted as `0` or `-0.0`).
  - Otherwise:
    - `build_start(h, ev)` = earliest `lo < ev.t_eff` on `G` where `"ours" in builders_at(h, lo)`.
    - `handoff(h, ev)` = earliest `lo` on `G` with `build_start <= lo < ev.t_eff` where `is_test(state_at(h, lo))`, else `ev.t_eff`.
    - `build_us(h)` = integer microsecond sum of `dt` on `[build_start, handoff)` where `"ours" in builders_at(h, lo)`. Because `is_building_state` and `is_test` are disjoint on the same grid `G`, `build_us(h)` is strictly `> 0`.
    - Excludes waiting, hold, `Blocked`, test, and external active gaps automatically.
  - Item build days = `build_us(h) / 86_400_000_000`; window metric = median over measured items (`None` -> `–` when 0 measured).
  - **Formatting & arrows:**
    - `None` -> `–`.
    - `0 < v < 0.05` days -> **`<0.1 day`** on the tile (`<0.1` in the trend table); never `0 days` or `-0.0`.
    - `v >= 0.05` days -> `1 day` (singular, no `.0`) when rounded to `1.0`, otherwise 1-decimal days (`X.Y days`) using Python round-half-to-even (e.g., `0.25` days -> `0.2 days`).
    - Delta arrows compare explicit numeric display buckets (`0.0` for `<0.1`, `round(v, 1)` otherwise); lower is green, higher is red.
  - **Coverage label:** When measured count `m < total_delivered` (`n`) in `now_window`, the tile subtitle shows `(last 3 sprints, m of n measured)`.
- **Outcome:** `X.Y days`, `<0.1 day`, or `–` on Manager tile 4 (`build time, median`) and trend row `Build time median (days)`.

### 3.7 First-Time Pass (`first_pass`)

- **Input:** Delivered items `h` in `now_window` (last 3 sprints), `before_window` (preceding 3 sprints), and 6-sprint `window`; `test_states`; `obs_end`.
- **Rules:**
  - Define `s = first_ours_owned_active(h, ev)` = earliest `lo < ev.t_eff` on `G` where `ours_on_interval(h, lo)` AND `has_active_or_prot_work(h, lo)` are both `True` (or `None` if never actively/protectedly owned by us before close).
  - **Pre-delivery test presence (for `tracked`):** `True` iff there exists an interval `[lo, hi)` on `G` with `s is not None and s <= lo < ev.t_eff` where `is_test(state_at(h, lo))`. (Bounded at `ev.t_eff`; post-close edits cannot flip `tracked`.)
  - **Test-episode attribution:** Partition `is_test` intervals in `[0, ev.t_eff)` into maximal contiguous test episodes `[te_start, te_end)`. Determine `ours_submitted(te_start)`:
    1. If `s is None` or `te_start < s`: **`False`** (occurred before our team owned active/protected work on the item).
    2. Else if `last_builder(h, te_start)` is non-empty: **`"ours" in last_builder(h, te_start)`** (the builder who submitted the item to test).
    3. Else (zero prior building time before `te_start`): **`ours_open(h, te_start)`** (ownership at the tick strictly before entering test — never inferred from the QA recipient assigned upon entry).
  - **Return predicate `returned(h, obs_end)`:** `True` iff **either**:
    1. A test episode `[te_start, te_end)` with `te_end < ev.t_eff` and `ours_submitted(te_start) == True` exits `test_states` into a **Building or unprotected Proposed** state — either directly at `te_end` or after pausing in `On Hold` / `Waiting` (so `In QA -> On Hold -> Active` **is** a return, whereas pausing in `On Hold` / `Waiting` and returning to test or closing — `In QA -> On Hold -> In QA -> Closed` or `In QA -> On Hold -> Closed` — is **not** a QA failure). *(Forward post-QA release states like `Ready to Deploy` should be listed in `test_states` if they are not returns; `init` proposes Proposed-category test states such as `Ready for QA` and avoids putting code-review waiting states containing `review` into `test_states`.)* **OR**
    2. **Post-close reopen before `obs_end`:** any revision `e` with `e.rev > ev.rev`, `e.t_eff < obs_end`, and `not is_closed(e.row)` — catching both direct (`Completed -> Active/Proposed`) and indirect (`Completed -> Removed -> Active`) reopens.
  - **Display precedence:** (1) 0 delivered in window -> `–`; (2) `not tracked` when 0 items returned across the 6-sprint window AND fewer than half of the 6-sprint delivered items had pre-delivery test presence; (3) whole percent `round((N - R) / N * 100)`, capped at `99%` whenever `R > 0`.
  - Delta arrow compares `now_window` vs. `before_window` at displayed whole-percent precision; higher is green.
- **Outcome:** `P%` (`last 3 sprints, R of N returned`), `not tracked`, or `–` on Manager tile 5 and trend row `First-time pass`.

### 3.8 Where the Time Goes (`flow`, last 6 sprints)

- **Input:** Unique delivered items `window_ids` across the team's 6-sprint window; `show_flow` (default `true`).
- **Rules:**
  - Include every `h` in `window_ids` with `s = first_ours_owned_active(h, ev)` where `s is not None and ev.t_eff > s`.
  - On unified grid `G` restricted to `[s, ev.t_eff)`, accumulate exact **integer microseconds**:
    - `T_us(h) = ev.t_eff - s`
    - `B_us(h) = build_us(h) or 0` (pre-first-test owned build; strictly a subset of `[s, ev.t_eff)` since `build_start >= s`)
    - `W_us(h)` = sum of `dt` on `[s, ev.t_eff)` where **`ours_on_interval(h, lo)` AND `is_waiting(state_at(h, lo))`** (excludes closed `"Blocked"` tags and unowned external waits during ping-pongs)
    - `O_us(h) = T_us(h) - B_us(h) - W_us(h)` (QA/test, unowned external gaps, post-test rework, and non-waiting overhead)
  - Pool across included items (`B_all + W_all + O_all == T_all`). If `T_all == 0`, omit the section.
  - **Deterministic integer Hamilton apportionment:** compute `q_k, r_k = divmod(100 * k, T_all)` for `k in (B_all, W_all, O_all)` and assign the remaining `100 - sum(q)` percentage points to the largest remainders with fixed tie-break order **`other`, then `waiting`, then `building`**.
  - **Observed waiting labels:** configured `waiting_states` with positive-duration owned overlap (`dt > 0`) on `[s, ev.t_eff)` in config order, plus `"Blocked"` (once) if any owned interval with `dt > 0` had exact `"blocked"` tag outside `waiting_states`.
  - **Typical days:** nearest-rank median of `team_cycle_days(h) = (local(ev.t_eff) - local(s)).days + 1`.
- **Outcome:** `<D> days typical from start to done: <B>% building · <W>% waiting[ (<states>)] · <O>% other` plus a 3-segment decorative bar.

### 3.9 PO Satisfaction (`po_satisfaction`)

- **Input:** Optional `## PO satisfaction` line in `notes.md` for teams with `po_satisfaction` enabled in `manager_metrics` / `teams.<TEAM>.metrics`, plus prior rated folders across the team's 6-sprint window.
- **Rules:**
  - Accepts a single line `1`–`5`, `N/5`, or `N/5 - short comment` (bands: `5` Very satisfied, `4` Satisfied, `3` Mixed, `2` Dissatisfied, `1` Very dissatisfied). Invalid values are preserved with a warning and treated as unrated (`–`).
  - Delta arrow compares the sprint score against the most recent prior rated sprint in the 6-sprint window; higher is green.
  - Never carries over to a new sprint (cleared with a warning if a reused folder's closed sprint changes). No engineer names allowed.
- **Outcome:** `X / 5` tile with band chip and delta arrow (or `–` when unrated), optional `PO feedback:` line below `Scope`, and `PO satisfaction` trend row.

### 3.10 Delivery Stats Per Sprint (6-Sprint Trend)

- **Input:** Team's last 6 settled sprints ordered by `(end, start, path)`; `manager_metrics` / `teams.<TEAM>.metrics`.
- **Rules:**
  - Renders one row per configured metric in configured order (default: `planned`, `delivered`, `throughput`, `build_time`, `first_pass`; optional `po_satisfaction`; omitted when configured list is `[]`).
  - Per-sprint values follow the exact rules above (e.g., `<0.1` for sub-precision build time, `not tracked` when first-time pass is untracked across the 6-sprint window).
  - Dynamic manager footnote includes definitions only for metrics (and `show_flow`) enabled on at least one team, plus a **cross-team deduplication footnote** on multi-team reports whenever a work item is credited to two or more roster teams (`shared_roster`).
- **Outcome:** Folded `Delivery stats per sprint (last N sprints)` table on `manager_`.

### 3.11 Private DM Metrics, Operational Clocks, RAG Truth Table, Notices & Person Participation

#### Team Cycle Time & Team P85 (`dm_`)
- **Input:** Delivered items in `S` and the 6-sprint `window_ids` with `s = first_ours_owned_active(h, ev)`.
- **Rules:** `team_cycle_days(h) = (local(ev.t_eff) - local(s)).days + 1`. `team_p85` is the nearest-rank 85th percentile (`sorted(v)[ceil(0.85 * n) - 1]`) over the 6-sprint window (`None` when no measured items exist). Copy explicitly says **"team's P85"**.
- **Outcome:** Drives carry-over age thresholds (`older than the team's P85`) and DM RAG status.

#### Ours vs. Rest of Squad (`rest`, `dm_` only)
- **Input:** Delivered items for `"Our engineers"` and non-ours counted items closed on `S.path` under team members' main area paths.
- **Rules:**
  - Uses a **common lifetime clock** (`lifetime_cycle_days` from item's first active state to `ev.t_eff`, and `lifetime_waiting_share`) for **BOTH** `"Our engineers"` and `"Rest of squad"` rows so the comparison is apples-to-apples and never clashes with the ownership-scoped `team's P85`.
  - Members' main areas use **time-weighted area** strictly over open Building and Protected intervals `< t1` (excluding `Closed` and `Unprotected Proposed`; time-weighting makes weights invariant to no-op revisions).
  - `rest` reads delivery area and count eligibility from `ev.row` / `is_counted_at_event(h, ev)`.
- **Outcome:** Comparison table under `Last sprint` with columns explicitly labeled **`Lifetime cycle median`** and **`Lifetime P85`** (plus `Work items delivered` and `Waiting share`). Omitted when no rest-of-squad items exist.

#### Operational Clocks & WIP (`episode_start`, `dm_`)
- **Input:** Open items with `ours_open(h, boundary_ts) == True` (closed `t1` or running `now`), plus closed `carry`.
- **Rules:**
  - **`episode_start(h, boundary_ts)`:** Walk backward across contiguous intervals on `G` ending at `boundary_ts` where `ours_on_interval` stays `True` (also breaking at any post-delivery reopen instant so reopened work starts a fresh episode).
  - **`open_age` and `oldest`** clamp the operational active start to `episode_start` (`max(active_start_us, ep_lo)`) and convert to local dates to measure **calendar days** (matching `team_cycle_days` and `team_p85`).
  - **`Waiting`, `On Hold`, and `No movement`** clamp entry timestamps in UTC microseconds via `max(entry_ts_us, ep_lo)` *before* local **Mon–Fri working-day** conversion.
  - **`No movement`** ignores no-op revisions (only semantic changes reset the clock).
  - **`Too much WIP` / `in_progress`** counts strictly open items with `ours_open(h, boundary_ts)` AND `is_building_state` (and for Stories, no open/delivered children OR at least one building open child) — never counting customer QA, `In Review`, `On Hold`, or post-task Stories awaiting PO sign-off against an engineer's WIP.
  - **Historical carry-over vs. running handoff:** If an item carried at closed sprint `S`'s `t1` and is handed away during running sprint `S+1`, running WIP/Stuck/Waiting alerts stop immediately while the closed `Carry-over` row (`sprint = S.name`) and DM `Reason` stay intact.
- **Outcome:** Accurate, unpolluted `Action table` rows on `dm_`.

#### Complete DM RAG Status Truth Table (`_status`, `dm_` only)

| Priority | Condition | Computed Status | Notes |
|---|---|---|---|
| **1** | `## Status` override in `notes.md` (`GREEN\|AMBER\|RED - reason`) | **Manual colour** | Wins unconditionally; report shows it was set by hand. |
| **2** | Any open `ours_open(h, t1)` item (not already settled as `delivered` by `obs_end`) with clamped wait `> 10` working days | **`RED`** | Long-wait rule overrides delivery share. |
| **3** | Evaluate two conditions with `denom = \|planned\| - \|removed\| = \|delivered_planned\| + \|carry\| + \|handed_off\|`:<br>• **C1 (Delivery share):** `True` if `denom == 0` (states *"All planned work items were removed"* or *"no planned work items"*), else `\|delivered_planned\| / denom >= 0.80`.<br>• **C2 (Carry-over age):** `True` if `carry` is empty; `False` if `team_p85 is None`; else every `c in carry` has `c.age is None or c.age <= team_p85`. | **2 met -> `GREEN`**<br>**1 met -> `AMBER`**<br>**0 met -> `RED`** | `handed_off` stays in `denom`, so a handed-off sprint cannot falsely report GREEN *"All planned work items were removed"*. Thresholds (80%, P85, 10 wd) are fixed local conventions, stated in the DM footnote. |

#### Dedicated Non-Actionable `Board hygiene & handoff notices` Channel (`dm_` only)
- **Input:** Ownership, handoff, build-state, and Story-child facts detected during sprint evaluation.
- **Rules:** Stored separately from actionable `Actions` rows, keyed by `(team, sprint_path, item_id, notice_kind)`. **Never** passed to `reconcile_notes()`, never written to `notes.md`, never alters `Answered` or carry-over `Reason`, never triggers `↑` worsening, **never carries a `person` field** (no engineer name is stored on notice dicts), and stays visible even when a running sprint is active.

| Notice Kind | When It Fires |
|---|---|
| `no_build_state` | Delivered item owned by us had `our_build_us == 0` (e.g., `New -> In Review -> Closed` or `New -> Closed`). |
| `external_handoff_ours` | Delivered item owned by us also had `ext_build_us > 0` (an external actor built on it; also surfaces C4 reclaimed-credit deliveries). |
| `external_handoff_away` | Our team lost ownership via an actual `ours -> not-ours` transfer during `S` (`[s0, t1)` for open handoffs, or `[s0, ev.t_eff)` for delivered-by-others handoffs so pre-sprint handoffs do not spam later sprints) to an `external` actor, with `our_build_us > 0` or `id in planned(S)`. |
| `roster_handoff` | Same as `external_handoff_away` (requiring an actual `ours -> not-ours` transfer in `[s0, ev.t_eff)` for delivered-by-others notices), when handed over to another roster team (`other_roster`, named explicitly): reports `(counted for <OTHER>)` when that team counts the item's level (picking the first counted winner if multiple roster teams own it), `(<TEAM> does not count this level)` when the recipient team does not count the item's level, and also notes handoffs to roster members with no team in `team.csv`. |
| `shared_roster` | Item credited (delivered or open) to 2+ roster teams. *(Separately, the cross-team deduplication footnote on `manager_` is driven by `shared_roster_ids()` across reported teams' closed-sprint `delivered`, `added`, and `carry` sets, independent of `dm_` notices.)* |
| `proposed_with_active_kids` | Story-counting team has an open `Proposed` Story on `S.path` with at least one open active child task assigned to `ours`. |
| `reopened` | Any closed → non-closed transition (including `Proposed`) within `[s0, t1)`. |
| `closed_without_credit` (`Closed without credit`) | Uncredited delivered item closed on or after `s0` on `S.path` (counted at close, `our_build_us == 0`, not owned by another roster team, and no closing-revision reassignment to an outsider) after `>= 24h` of continuous team-level protected participation ending at close. |
| `protected_without_build` (`No team build time`) | Running-sprint early warning (`now_us > s0`) for an open, not-yet-delivered item on the running sprint (counted at `now_us`, `our_build_us == 0`, owned by neither our team nor another roster team) with `>= 24h` of continuous team-level protected participation ending at `now_us`. |

*(Known accepted noise for `closed_without_credit` / `protected_without_build`: a Friday-afternoon review closed Monday morning spans ~3 wall-clock days and passes the 24-hour threshold; supplied QA engineers holding externally built tickets in `In QA` for `>= 24h` before closing also appear in this folded non-actionable panel.)*

- **Outcome:** Dedicated `Board hygiene & handoff notices` panel on `dm_`.

#### Person Participation (`bin/ledger person`) & CLI `worked on:` Dispositions
- **Input:** `team.csv`, `vacations.xlsx`, team's last 6 settled sprints (`t1 <= settle_bound`), and unified grid `G`.
- **Rules:** Three explicit person relations govern per-person metrics and signals:
  1. **`contributed_delivery(person, h)`** (for `h in team.delivered`): matches the winning branch of `owned_delivered` — Branch 1 (`person_build_us > 0`), Branch 2 (`our_build_us == 0` and `person_prot_us > 0`), or Branch 3 (closing fallback assignee set). Drives `Nothing delivered` and `bin/ledger person`. *(Per-person participation counts are not summed to equal team deliveries.)*
  2. **`responsible_now(person, h, boundary_ts)`** (for `ours_open` items): current team assignee on open building/open children or parent in unprotected states, or last internal builder (falling back to current/last internal protected assignee) in protected states; falls back to `"Unassigned"` if none. Drives `owner()`, `oldest`, and running `No work`.
  3. **`participated_in_sprint(person, h, S, upper)`**: positive `person_build_us` or `person_prot_us` in `[s0, upper)`, OR `contributed_delivery` (**including closed-sprint post-sprint deliveries with `ev.t_eff >= t1`, regardless of `late_grace_days`** on closed sprints so post-sprint or late closes never fire contradictory `RED: No work`), OR `responsible_now`. Closed `No work` requires zero participation; running `No work` (only when `now > s0`) requires zero open `responsible_now` **and** zero participation so far — so finishing all sprint work on Thursday never fires a false `RED: No work` on Friday.
- **CLI `worked on:` explicit dispositions:** Each `TEAM worked on: #ID TITLE (<disposition>)` line uses one of nine exact dispositions:
  - `delivered` — delivered in this sprint while owned by our team (and not reopened-open at `t1`).
  - `reopened (in progress)` — delivered in this or an earlier sprint, reopened before sprint end, and still open and ours at `t1`.
  - `in progress` — owned by our team and open at sprint end (not delivered).
  - `handed off` — had our team's work, then ownership moved to another team or external actor.
  - `cut` — removed / cancelled / closed as not delivered.
  - `reopened (closed)` — owned by our team and closed at sprint end, after being reopened before sprint end or initially delivered before this sprint.
  - `delivered (other sprint)` — owned by our team and delivered on a different sprint's iteration.
  - `closed (not counted)` — non-owned fallback for an item matching `closed_without_credit` (closed on `S.path` after `>= 24h` of continuous team-level protected participation with zero team build time, when not already classified under an earlier sprint-end disposition).
  - `reviewed` — our engineer touched the item only in a protected/review state during the sprint without our team owning it (and without triggering `closed_without_credit`).
  *(Agents must exclude `handed off`, `cut`, `reopened (closed)`, `delivered (other sprint)`, `closed (not counted)`, and `reviewed` items from current-sprint `## Summary` highlights.)*
- **CLI informational `TEAM notice:` lines:** For every team (including teams without a closed sprint), `report` also prints a duration-free, title-free, state-name-free informational `TEAM notice: #ID - <message>` line for each `closed_without_credit` and `protected_without_build` notice. These lines are strictly informational: agents surface them to the DM without quoting figures, opening HTML, writing them into `notes.md`, or treating them as `TEAM action:` prompts.
- **Outcome:** Private `people/person_NAME_DATE.html` (DM only) and unambiguous CLI prompts for `notes.md`.

---

## 4. The Seven Mathematical Invariants

Every report generated under fixed inputs and a single `obs_end` unconditionally satisfies:

1. **Scope conservation (frozen `t0` plan):** `delivered_planned`, `carry`, `handed_off`, and `removed` are pairwise disjoint, their union equals `planned`, and `|planned| == |delivered_planned| + |carry| + |handed_off| + |removed|`.
2. **Witness-backed added & exhaustive disjoint origins:** Every item in `added` has an explicit `[t0, witness_upper)` `False -> True` witness transition of `on_S_and_ours` on `G`; every item in `delivered` belongs to **exactly one** of `{Planned, Pre-sprint, Day 1, Added, Direct / post-sprint close}`.
3. **Strict positive measured build time:** Because `build_start` and `handoff` share unified grid `G` and `is_building_state` is disjoint from `is_test`, `our_build_us > 0` implies `build_us > 0`. Output never produces `-0.0` or `0 days` for a measured build (sub-precision positives render `<0.1 day`).
4. **Exact integer flow partition & unique 100% sum:** `B_us + W_us + O_us == T_us` holds in integer microseconds per item and pooled; Hamilton apportionment with tie order `(other, waiting, building)` yields unique non-negative integers summing to `100` whenever `T_all > 0`.
5. **Protected-state QA/PO safety (parent & Story child):** Once `our_build_us > 0`, reassigning an item (or a Story's building child) to a non-team actor in any `is_protected` state (even if `category == "Proposed"`) never adds to `non_ours_build_us`, never changes `last_builder`, and never strips ownership.
6. **No review-only inheritance:** Whenever `our_build_us == 0` and `(non_ours_build_us + unassigned_build_us) > 0`, `owned_delivered` and protected-state `ours_open` are `False`. With zero building time anywhere, Proposed-category non-test protected states do not accumulate `*_prot_us`, and across non-Proposed protected states and Proposed-category `test_states` our team must hold `>= 50%` of accumulated protected time (`our_prot_us >= non_ours_prot_us + unassigned_prot_us`).
7. **Delivered event immutability (parent & child):** Delivery facts (`closed_in`, `owned_delivered`, `build_start`, `first_ours_owned_active`, `handoff`, `build_us`, `team_cycle_days`, `time_split`, `waiting_states_seen`) read strictly from `ev.row`, parent revisions `<= ev.t_eff`, and child revisions strictly `< ev.t_eff`. Post-close parent edits or child edits at `>= ev.t_eff` cannot alter them (only `first-time pass` reopen detection inspects parent revisions in `(ev.rev, obs_end)`).

---

## 5. Worked Real-World Examples

Assume `ALFA = {Maya}`, external engineer `ext@c`, customer QA `qa@c`, `waiting_states = ["In Review"]`, `test_states = ["Ready for QA", "In QA"]`, `hold_states = ["On Hold"]`, sprint `S29` = `Nov 2..Nov 13` (`t0 = Nov 3 00:00`, `t1 = Nov 14 00:00`).

| Scenario | History on `S29` | Ownership & Scope | Build Time | Where the Time Goes | First-Time Pass | `dm_` Notice |
|---|---|---|---|---|---|---|
| **1. Normal delivery** | Maya `New` Nov 2 -> `Active` Nov 3 (3d) -> `Closed` Nov 6 | **Ours**; `Planned` -> `Delivered (Planned)` | `3.0 days` | `4d` cal, `100% build` | Pass | None |
| **2. Customer QA / PO handoff** | Maya `New` Nov 2 -> `Active` Nov 3 (3d) -> `Ready for QA` (`qa@c`, even if ADO `Proposed`) Nov 6 (4d) -> `Closed` Nov 10 | **Ours** (protected QA safety); `Planned` -> `Delivered (Planned)` | `3.0 days` (stops at QA handoff) | `8d` cal, `43% build · 0% wait · 57% other` | Pass | None |
| **3. Credit-theft guard** | Maya `New` Nov 2 -> `Active` Nov 3 (3d) -> `ext@c` `Active` Nov 6 (2h) -> `Closed` Nov 6 | **Ours** (`3d >= 2h` majority build); `Planned` -> `Delivered (Planned)` | `3.0 days` (external 2h excluded) | `4d` cal, `97% build · 3% other` | Pass | `external_handoff_ours` |
| **4. Rescue (`100d -> 8d`)** | `ext@c` `Active` Jul 20 (100d) + 2 QA fails -> enters `S29` under Maya `Active` Nov 3 (8d) -> `In Review` Nov 11 (2d) -> `Closed` Nov 13 | **Ours** (last builder); `Added` -> `Delivered (Added)` | `8.0 days` (only Maya's build) | `11d` cal (Nov 3–13), `80% build · 20% wait (In Review)` | **Pass** (pre-takeover QA fails ignored) | `external_handoff_ours` |
| **5. `In Review` blame-dump exclusion** | (a) `ext@c` `Active` 5d -> `In Review` 56d -> Maya `In Review` 1d -> `Closed`; or (b) unassigned/ext `In Review` 60d (0 build) -> Maya `In Review` 1d -> `Closed` | **Not ours** (`our_build = 0`, or `1d < 60d` protected) | Excluded | Excluded | Excluded | `closed_without_credit` (`>= 24h`; `None` if `< 24h`) |
| **6. Sloppy hygiene (`New -> In Review -> Closed`)** | Maya `New` Nov 2 -> `In Review` Nov 3 (5d) -> `Closed` Nov 8 | **Ours** (`5d >= 0` protected); `Planned` -> `Delivered (Planned)` | **`None`** (unmeasured; excluded from median, `(m of n measured)` shown) | `6d` cal, `0% build · 100% wait (In Review)` | Pass (if tracked) | `no_build_state` |

> **Known limitations & design disclosures:**
> - **Open-vs-delivery credit-reclaim seam (Branch 1):** While open in `Active`, `ours_open` follows the current active builder so operational WIP/Stuck alerts stop immediately if an external actor takes the ticket in `Active`. At delivery, Branch 1 prioritizes anti-credit-theft: if our engineer built the majority of the item and an external actor briefly held `Active` across a sprint boundary before closing it, `ours_open(h, t1)` is `False` while `owned_delivered(h, obs_end)` reclaims delivery credit (`True`), surfaced via `external_handoff_ours` on `dm_`.
> - **Adversarial double-abuse:** If an external engineer sits in `Active` for 100 days, our engineer rescues it in `Active` for 10 days, and the external engineer grabs it back in `Active` for 1 hour to close it, the external engineer is both `last_builder` and holds more total build wall-clock time (`100d + 1h > 10d`), so the item is excluded from `manager_`. However, `external_handoff_away` immediately surfaces a notice on `dm_` naming the handed-off item and our team's build time (e.g., `10.0 days`, without an engineer name) so the DM can address it directly.
