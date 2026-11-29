# Team ownership boundary and metric specification: design

Status: revision 10 (2026-11-29) — implemented in PR #21 and updated for Option A review refinements (proposed non-test Branch 2 exclusion, 4-way scope partition with `handed_off`, expanded rollover-safe `iteration_root`, open-vs-delivery seam disclosure, `On Hold`/`Waiting` test-exit handling, and PR #21 implementation fixes).

## 1. Intent

Delivery Ledger reports on the engineers who report to one delivery manager (DM), grouped into teams in `team.csv`. A team may be 100% of a squad or a small slice (for example, 3 FTEs out of a 30-FTE squad alongside customer FTEs and incumbent vendors).

Stakeholders read `manager_` to understand **what our people own, build, and deliver**, and the DM reads `dm_` to manage **our people's** risks and actions. Under the current codebase rules, external (customer or other-vendor) work leaks into our figures in four ways:

1. **Waiting/review-only ownership:** Assigning a ticket to one of our engineers solely while it is in a waiting state (such as `In Review`) attributes the entire ticket—and its full prior history—to our team. On a low-volume onboarding team, a single inherited ticket parked in `In Review` for 61 days produced `0% building · 100% waiting (In Review)` and a floating-point `-0.0` in `Build time median (days)`.
2. **Inherited clocks and rework:** When one of our engineers rescues a ticket another vendor neglected for 60 days, `Where the time goes`, `cycle_days`, `open_age`, `P85`, and `first-time pass` all inherit the previous owner's delays and QA bounces.
3. **Sticky open handoffs:** When an open ticket our engineer touched is reassigned in `Active` or `Proposed` to an external engineer, it stays in our carry-over list and keeps firing `Waiting`, `Stuck`, `Too much WIP`, and `RED` alerts against our engineer.
4. **External build gaps inside `build_time`:** If a ticket ping-pongs `ours (Active) -> external (Active) -> ours (Active)` before first test handoff, the external `Active` gap is currently counted inside our `build_time`.

At the same time, real multi-vendor boards present failure modes that a naive rule would get wrong:

- **Credit theft:** Our engineer builds a ticket for 3 days; an external engineer grabs it in `Active` right at the end and closes it. Our team must keep delivery credit.
- **Customer QA/PO handoff:** Our engineer builds a ticket, moves it to `In Review` or `Ready for QA` (regardless of ADO state category, and whether on the Story or its child Task), and reassigns it to a customer QA tester or PO. Our team must keep ownership and delivery credit.
- **Sloppy board hygiene:** Our engineer builds work off-board and moves the ticket straight `New -> In Review -> Closed` (or `New -> Closed`) without ever passing through a building state. Delivery still counts, while `build_time` stays unmeasured (`None`, never `0` or `-0.0`).

This specification defines four explicit model objects—the **first delivered event**, **ownership over time (including unknown/unassigned)**, the **frozen sprint-boundary record**, and the **settled report as of one observation bound `obs_end`**—plus **`Input + Rules = Outcome`** definitions for every metric and seven unconditional mathematical invariants.

## 2. Goals, non-goals, anti-goals

- **Goals:**
  - Isolate team ownership, clocks, quality, carry-overs, and DM signals to our roster's work—protecting against both blame-dumping and credit-stealing.
  - Eliminate `-0.0` and zero-build pollution in `build_time` by summing integer-microsecond building intervals on a single unified interval grid, returning `None` when unmeasured and `<0.1 day` for genuinely positive sub-precision medians.
  - Preserve ownership across customer QA/PO reassignments in protected states (`waiting_states`, `hold_states`, `test_states`, `Blocked`), including Proposed-category `test_states` and Story child tasks (while Proposed-category non-test backlog states with no open active/test children follow the current assignee whenever zero build time exists).
  - Enforce strict, exact accounting invariants with zero hidden loopholes (`|planned| == |delivered_planned| + |carry| + |handed_off| + |removed|`, witness-backed `added`, exhaustive `Delivered items` origins, exact integer-microsecond flow partitioning with deterministic Hamilton rounding).
  - Surface external handoffs, cross-team roster transfers, and zero-build deliveries on `dm_` in a **dedicated non-actionable notice channel** that never triggers `↑` worsening, never crashes `reconcile_notes()`, never alters `Answered` or carry-over `Reason`, and never vanishes under a running sprint.
  - Document every metric in `Input + Rules = Outcome` form, paired with visual diagrams (`docs/diagrams/`) and metamorphic regression tests.
- **Non-goals:**
  - Fractional or percentage credit per work item (every work item is whole-counted per team).
  - Splitting a shared User Story into partial story credits; squads where multiple vendors routinely split tasks under shared stories should configure `count: "tasks"`.
  - Git/PR commit attribution or time-tracking integrations.
  - Retroactive dated team-transfer history in `team.csv` (see §4.9 for the explicit roster-snapshot disclosure).
  - Configurable late-close grace window (for example, exempting Monday morning admin closes from the `Late` chip)—deferred to a separate follow-up configuration option.
- **Anti-goals:**
  - Silent discrepancies between `Delivery stats`, the `Scope` line, `Delivered items`, `Planned items carried over`, and CLI `worked on:` highlights.
  - Punishing an engineer's `build_time`, `Where the time goes`, `first-time pass`, or DM status for delays or QA bounces that occurred before our team took ownership or during an external builder's test submission.
  - Allowing a 1-day `In Review` or Proposed-QA closer to inherit a 60-day external or unassigned ticket.
  - Dropping staffed zero-delivery sprints from the throughput capacity denominator.

## 3. Visual diagrams

Editable `.drawio` sources and embedded `.drawio.png` exports live in `docs/diagrams/`:

1. **Work Item State Partition & Ownership State Machine:** [ownership-state-machine.drawio](../../diagrams/ownership-state-machine.drawio)
   ![Work Item State Partition and Ownership State Machine](../../diagrams/ownership-state-machine.drawio.png)
2. **Sprint Timeline (`s0 / t0 / t1 / obs_end`) & Metric Flow (`Input + Rules = Outcome`):** [sprint-metric-pipeline.drawio](../../diagrams/sprint-metric-pipeline.drawio)
   ![Sprint Timeline and Metric Pipeline](../../diagrams/sprint-metric-pipeline.drawio.png)

## 4. Core model objects and primitives

Every metric in Section 5 builds on deterministic primitives derived from `cache/revisions.json`, `config.json`, `team.csv`, and `vacations.xlsx`, evaluated under one single exclusive observation bound `obs_end`.

### 4.1 Canonical event stream, monotonicity-first clamping, and single observation bound (`obs_end`)

- **Step 0 — Canonical timestamp clamping (BEFORE any filtering):**
  - Parse every revision timestamp in the raw cache to integer **UTC microseconds since epoch** (`raw_ts_us: int`), sort each item's revisions by `rev` ascending, and compute canonical monotonic timestamps:
    - `t_eff[0] = raw_ts_us[0]`
    - `t_eff[i] = max(t_eff[i - 1], raw_ts_us[i])` for `i >= 1` (emitting a cache warning if any `raw_ts_us[i] < t_eff[i - 1]`).
  - **Every** filter, snapshot, interval, and comparison in the codebase uses **`t_eff`** exclusively; raw `ts_us` is never consulted after parsing.
- **Semantic revision deduplication (for no-op invariance):**
  - Define the **semantic fields** of a revision row as `(type, state, category, reason, iteration, area, assigned, parent, title, normalized_tags)`.
  - A revision whose semantic fields are identical to its predecessor is a **no-op revision** (e.g., description/comment edit). No-op revisions do not reset `No movement` (`stale`) and do not skew area weights in `rest`.
- **Single observation contract (`obs_end` for visibility, `trusted_fetched_us` for completeness):**
  - Cache writers stamp `fetched` at the **start** of `ado.fetch()` with microsecond precision (`%Y-%m-%dT%H:%M:%S.%fZ`), giving a safe lower bound for `settle_bound` so edits occurring mid-fetch never create an optimistically late settlement timestamp. Let **`trusted_fetched_us`** be the parsed `fetched` timestamp (never inflated by revision timestamps).
  - Define **`fetch_vis_bound`** purely from the recorded precision of `fetched`:
    - Microsecond-precision `fetched`: **`trusted_fetched_us + 1`** (`+1 μs` exclusive).
    - Legacy whole-second `fetched` (no fractional seconds, e.g., `12:00:00Z`): **`trusted_fetched_us + 1_000_000`** (exclusive end of the recorded second, `12:00:01.000000Z`, preserving sub-second revisions fetched inside that second while strictly blocking rogue future-dated revisions).
  - Any cached revision with `t_eff >= fetch_vis_bound` emits a `warning:` and is excluded from visibility.
  - Every CLI invocation (`report`, `report --sprint S`, `person`) establishes **one** exclusive visibility cutoff `obs_end` passed uniformly to discovery, closed settlement, running view, quality reopens, and `person`:
    - Explicit `--today D` (`args.today is not None`) when `day_start(D) < fetch_vis_bound`: **`obs_end = day_start(D)`** (00:00:00.000000 local on `D` = exclusive end of `D - 1`; guarantees exact historical reproducibility).
    - Otherwise (omitting `--today` for live/latest runs, or `--today D` at/after `fetch_vis_bound`): **`obs_end = fetch_vis_bound`** (matching the report header's `"Board data as of <fetch time>"`).
  - **Visibility filter (strictly exclusive everywhere):** Only events with **`t_eff < obs_end`** exist for the run.
  - **Closed-sprint settlement precondition (`t1 <= settle_bound`):** Define **`settle_bound = min(trusted_fetched_us, obs_end)`**. Every closed-sprint consumer (`report`, `report --sprint S`, and `person`) settles a sprint `S` iff **`S.end < today` AND `t1 <= settle_bound`**.
    - If `--offline` runs on Monday using a Friday-noon cache (`settle_bound < t1` for the sprint that ended Friday): without `--sprint`, pick the latest sprint satisfying `t1 <= settle_bound` and emit a `warning:` that sprint `S` ended after the cached fetch time; with explicit `--sprint S`, fail with a clear error directing the DM to fetch fresh data.
  - **View bounds (separate from `obs_end`):**
    - For a sprint `S` (`start`, `end` in configured `timezone`, validated `1 <= (end - start).days + 1 <= 42`):
      - `s0 = day_start(start)` (00:00:00.000000 local on day 1)
      - `t0 = day_end(start)` (00:00:00.000000 local on day 2 = exclusive end of day 1)
      - `t1 = day_end(end)` (00:00:00.000000 local on day after last day = exclusive end of sprint)
    - For a settled closed sprint, `t1 <= settle_bound <= obs_end` is guaranteed; late events in `[t1, obs_end)` are visible for late-delivery settlement and reopen tracking.
    - For a running sprint (`S.start <= today <= S.end`, selected by view date `today`), let **`now = min(day_start(today), settle_bound)`** and **`running_active = (running is not None and now > s0)`**:
      - If `running is not None` and **`not running_active`** (`now <= s0` — either cached data predates sprint start, or `today == S.start` so `day == 0`): render the explicit note *"No running snapshot yet (sprint starts today / cached board data predates sprint start)."* under `Current sprint`, **and** run `team_actions` with `running_active = False` so the closed sprint's full action list (including `Nothing delivered` and closed `No work`) still renders on Monday morning.
      - Otherwise (`running_active == True`, i.e., `now > s0`): running view uses strictly exclusive `t_eff < now`, preserving the first-day plan clamp `t0_run = min(t0, now)`.
- **State lookup functions (on visible `events(h)` with `t_eff < obs_end`):**
  - `state_before(h, t)` = latest event in `events(h)` with `t_eff < t` (or `None`). Used for **all** boundary snapshots (`s0`, `t0`, `t1`, `now`) and **all** cross-item lookups at a close instant `ev.t_eff`.
  - `state_at(h, t)` = latest event in `events(h)` with `t_eff <= t` (or `None`). Used **only** when sampling the effective state holding on the interior of a half-open interval `[lo, hi)` at its left endpoint `lo` (where same-timestamp revisions at `lo` collapse to the latest revision at `lo`).

### 4.2 Revision state classification and strict precedence

Given a revision row `r` with `r.category in {"Proposed", "InProgress", "Resolved", "Completed", "Removed"}`, `r.state`, `r.reason`, and exact case-insensitive tag set `norm_tags(r) = {str(tag).strip().lower() for tag in (r.tags or ())}`:

| Predicate | Exact rule | Notes |
|---|---|---|
| `is_closed(r)` | `r.category in ("Completed", "Removed")` | **Precedence 1** (terminal). |
| `is_cut(r)` | `r.category == "Removed"` or (`r.category == "Completed"` and `(r.reason or "").strip().lower() in not_delivered_reasons`) | Closed without delivery. |
| `is_delivered_rev(r)` | `r.category == "Completed"` and `not is_cut(r)` | Delivered completion. |
| `is_waiting(r)` | `not is_closed(r)` and (`r.state in waiting_states` or `"blocked" in norm_tags(r)`) | Waiting on someone else or blocked (always `False` once closed). |
| `is_held(r)` | `not is_closed(r)` and (`r.state in hold_states` or `"blocked" in norm_tags(r)`) | On hold or blocked (always `False` once closed). |
| `is_test(r)` | `not is_closed(r)` and `r.state in test_states` | Testing / QA state (always `False` once closed). |
| `is_protected(r)` | `is_waiting(r)` or `is_held(r)` or `is_test(r)` | **Precedence 2.** Holds even if `r.category == "Proposed"` (e.g. Proposed-category `Ready for QA` or `New + Blocked`). Proposed-category **non-test** protected states (`r.category == "Proposed" and not is_test(r)`) do not accumulate `*_prot_us` in Branch 2 (§4.6). |
| `is_active(r)` | `r.category in ("InProgress", "Resolved")` | Active ADO category. |
| `is_building_state(r)` | `is_active(r)` and `not is_protected(r)` | **Precedence 3a.** Strictly disjoint from closed, waiting, hold, Blocked, and test. |
| `is_unprotected_proposed(r)` | `r.category == "Proposed"` and `not is_protected(r)` | **Precedence 3b.** Unstarted, unprotected proposed state. |

Every revision row `r` belongs to **exactly one** of four disjoint phases: **Closed**, **Protected**, **Building**, or **Unprotected Proposed**.

### 4.3 Four-way actor identity

For a given team `T`, every assignee email `a` (lowercased, stripped) maps to one of four mutually exclusive classes:
- **`ours`**: `a in emails(T)`
- **`other_roster`**: `a not in emails(T)` and `a in all_roster_emails` (belongs to another team in `team.csv`)
- **`external`**: `a != ""` and `a not in all_roster_emails` (customer or incumbent vendor)
- **`unassigned`**: `a == ""`

For ownership tie-breaking of team `T`, **`non_ours` = `other_roster ∪ external`** (so two internal teams compete symmetrically), while `notices` preserve the distinction between `other_roster` (internal transfer) and `external` (outside our roster).

### 4.4 First delivered event (`first_delivered_event`) and cross-item close isolation

- **`first_delivered_event(h, obs_end)`:** the earliest event `(rev, t_eff, row)` in `events(h)` (with `t_eff < obs_end`) where `is_delivered_rev(row)` is `True`, or `None`.
- All parent delivery facts (`iteration`, `type`, `parent`, `assigned`, `area`) are read strictly from **`ev.row`**, never re-queried via `state_at(h, ev.t_eff)`.
- **Cross-item close isolation:** All child lookups at delivery (`kids_before(h, ev.t_eff)`, child eligibility, and never-active child fallback assignees) use **`state_before(child, ev.t_eff)`** (strictly `< ev.t_eff`). Because cross-item revisions at identical timestamps have no causal order in ADO, requiring strictly `< ev.t_eff` guarantees that appending a child edit at `ev.t_eff` (or later) can **never** rewrite a delivered Story's ownership or eligibility.
- **`closed_in(h, S.path, obs_end)`:** `ev = first_delivered_event(h, obs_end)` is not `None`, `ev.row["iteration"] == S.path`, and `is_counted_at_event(h, ev)` is `True` (where Bug parent lookup uses `state_before(parent, ev.t_eff)`).

### 4.5 Count eligibility and Story/child authority

- **Count eligibility (`is_counted_at(h, t)` / `is_counted_at_event(h, ev)` / `iv.is_counted`):** Evaluated at the exact instant/event of the question (`t0` for plan freeze, `ev` for delivery, `t1`/`now` for open scope, and `state_at(h, lo)` for each interval `iv` on unified grid `G`, stored as `iv.is_counted`).
- **Counted-descendant exclusion (all modes):** `kids_at(h, lo)` (for intervals) and `kids_before(h, t)` (for boundaries and close) return `[]` when `count == "tasks"`; otherwise return children linked to `h` whose own revision is **not** `is_counted` under the team's count config (preventing nested counted Stories from double-using children).
- **Story child-vs-parent authority (open-children filter):**
  - For `count == "stories"`, the parent Story's own phase (`Closed` / `Protected` / `Building` / `Unprotected Proposed`) governs the Story's workflow phase. In particular, **a protected parent Story with building children accumulates no build time** (the parent's Protected phase takes strict precedence over child building states). *(Boards that keep Stories `Proposed` while executing in Tasks should configure `count: "tasks"`; `dm_` emits a grey notice if active child tasks assigned to our team exist under a `Proposed` Story on the sprint.)*
  - At interval start `lo`, partition linked children cleanly into:
    - `all_kids = [kr for k in kids_at(h, lo) if (kr := state_at(k, lo)) is not None]`
    - `open_kids = [kr for kr in all_kids if not is_closed(kr)]`
    - `delivered_kids = [kr for kr in all_kids if is_delivered_rev(kr)]` *(excludes `is_cut` children)*
  - **`builders_at(h, lo) -> set[{"ours", "other_roster", "external"}]`:**
    1. If `r = state_at(h, lo)` is `None` or `not is_building_state(r)`: return `set()`.
    2. If `open_kids` is **non-empty**: return `{actor_class(kr.assigned) for kr in open_kids if is_building_state(kr) and kr.assigned}`. *(Never falls back to the parent coordinator while open children exist.)*
    3. Else if `delivered_kids` is **non-empty** (all tasks already completed, Story awaiting PO closure): return `set()`. *(Never falls back to the parent coordinator or `unassigned_build_us` after tasks are done.)*
    4. Else (`open_kids` and `delivered_kids` are both empty): return `{actor_class(r.assigned)}` if `r.assigned` else `set()`.
  - **`protected_actors_at(h, lo) -> set[{"ours", "other_roster", "external"}]`:**
    - When `r` is `is_protected(r)`: if `open_kids` is non-empty and any open child satisfies `is_protected(kr)` or `is_active(kr)`, take `{actor_class(kr.assigned) for kr in open_kids if (is_protected(kr) or is_active(kr)) and kr.assigned}` (falling back to `{actor_class(r.assigned)}` if that set is empty and `r.assigned` is set); otherwise fall back to `{actor_class(r.assigned)}` if `r.assigned` else `set()`.
    - When `r` is `is_building_state(r)` with `open_kids` non-empty, zero `is_building_state(kr)`, and at least one `is_protected(kr)`: return `{actor_class(kr.assigned) for kr in open_kids if is_protected(kr) and kr.assigned}`.
- **Fetch & cache coverage note:** In `ledger/ado.py`, `ado.fetch()` expands children (`[System.Parent] IN (ids)`) for `query | assigned_ever | bug_parents` in **one pass** (idempotent across runs, preventing recursive grandchild creep). Unlisted-Bug parent revision fetching also executes after merging `query`, `assigned_ever`, and `known` cached IDs, and before computing `types`/`categories`, so `check_rows` knows the parent's `WorkItemType`. The unified interval grid includes every link, unlink, state, and assignee timestamp of fetched children, plus `parent.t_eff[0]` and every subsequent parent type-change timestamp for unlisted Bugs. Historical children reparented away before the repo's first fetch and never matching the query remain bounded by cache coverage.

### 4.6 Unified per-`(team, item)` interval grid, exact microsecond totals, and derived crossing boundaries

Build **one** canonical interval index per `(team, item)` up to `obs_end`:

1. **Base grid `G_0`:** sorted unique timestamps `< obs_end` from:
   - all `t_eff` of `h` and every child ever linked to `h` (including link, unlink, state, and assignee transitions),
   - plus `parent.t_eff[0]` and all subsequent parent type-change `t_eff` timestamps for any parent ever linked to an unlisted `Bug` `h`,
   - plus `obs_end`.
2. **Exact integer-microsecond totals on each `[lo, hi)` (`dt = hi - lo > 0`, `r = state_at(h, lo)`):**
   - **Case A — Building interval (`r is not None and is_building_state(r)`):**
     - Let `all_kids = [kr for k in kids_at(h, lo) if (kr := state_at(k, lo)) is not None]`, `open_kids = [kr for kr in all_kids if not is_closed(kr)]`, `delivered_kids = [kr for kr in all_kids if is_delivered_rev(kr)]`.
     - If (`open_kids` is empty AND `delivered_kids` is empty) OR any `kr in open_kids` has `is_building_state(kr)`:
       - `b = builders_at(h, lo)`
       - If `"ours" in b`: `our_build_us += dt`
       - If `b & {"other_roster", "external"}`: `non_ours_build_us += dt` (also tracking `other_roster_build_us` and `ext_build_us` separately for notice labeling)
       - If `b == set()`: `unassigned_build_us += dt` (explicit unknown-build bucket)
       - If `b != set()`: `last_builder = b` (so **`last_builder(h, t)`** is the actor-class set from the latest building interval strictly before `t` with `builders_at(h, lo) != set()`, or `set()` if none)
     - Else if `open_kids` is non-empty AND any `kr in open_kids` has `is_protected(kr)` (e.g., Story `Active` while all open children are in `In QA` / `In Review`):
       - Accumulate **protected** totals (not `unassigned_build_us`) from `p = protected_actors_at(h, lo)`: `our_prot_us` / `non_ours_prot_us` / `unassigned_prot_us += dt`.
     - Else (either `open_kids` is empty while `delivered_kids` is non-empty — tasks done, Story awaiting PO closure — OR all `open_kids` are `is_unprotected_proposed`, e.g., Sprint Planning Day 1 `Active` Story with `New` child tasks):
       - Accumulate **no** build or protected time (`dt` adds 0 to both build and protected buckets).
   - **Case B — Protected interval (`r is not None and is_protected(r)`):**
     - **Proposed non-test backlog exclusion:** Proposed-category **non-test** protected states (`r.category == "Proposed" and not is_test(r)`, such as `New + Blocked` or Proposed-category hold/waiting backlog states) do **not** accumulate `our_prot_us`, `non_ours_prot_us`, or `unassigned_prot_us` in Branch 2.
     - **Proposed-category `test_states` (e.g., `Ready for QA`) and all non-Proposed protected states** (`In Review`, `On Hold`, `Active + Blocked`, etc.) accumulate protected time normally from `p = protected_actors_at(h, lo)`:
       - If `"ours" in p`: `our_prot_us += dt`
       - If `p & {"other_roster", "external"}`: `non_ours_prot_us += dt`
       - If `p == set()`: `unassigned_prot_us += dt`
3. **Core builder ownership predicate `builder_owned_at_totals(totals) -> bool | None`:**
   - Let `total_build_us = our_build_us + non_ours_build_us + unassigned_build_us` and `total_prot_us = our_prot_us + non_ours_prot_us + unassigned_prot_us`.
   - **Branch 1 — Any building-state time existed (`total_build_us > 0`):**
     - Always takes precedence whenever build time exists (including if the item later enters a Proposed-category non-test protected state).
     - If `our_build_us == 0`: return **`False`** (external-built or unassigned-built; a review-only touch can never inherit it).
     - Else: return **`("ours" in last_builder) or (our_build_us >= non_ours_build_us)`**.
       *(Plain English: "last identified active builder, OR at least as much attributed wall-clock build time as non-team builders.")*
     - **Open-vs-delivery seam (explicit design choice):** While an item is open in `Active`, `ours_at_tick` follows the current active builder so operational WIP/Stuck alerts stop immediately if an external actor takes the ticket in `Active`. At delivery, however, Branch 1 prioritizes anti-credit-theft: if our engineer built the majority of the item and an external actor briefly held `Active` across a sprint boundary before closing it, `ours_open(h, t1)` is `False` while `owned_delivered(h, obs_end)` reclaims delivery credit (`True`), and `external_handoff_ours` surfaces that reclaimed credit on `dm_`.
   - **Branch 2 — Zero building-state time anywhere (`total_build_us == 0`), positive protected time (`total_prot_us > 0`):**
     - Return **`our_prot_us > 0 and our_prot_us >= non_ours_prot_us + unassigned_prot_us`**.
     - *(Covers sloppy `New -> In Review -> Closed` and Proposed-category `test_states` while excluding Proposed-category non-test backlog time; requires our team to hold at least half of all accumulated protected time so a 1-day closer cannot inherit a 60-day external or unassigned wait.)*
   - **Branch 3 — Neither building nor protected time existed (`total_build_us == 0` and `total_prot_us == 0`):** return **`None`**.
4. **Pointwise tick-level ownership (`ours_at_tick(h, u)`) and exact derived crossing boundaries (`G`):**
   - Ownership is defined mathematically at **every individual integer microsecond tick `u < obs_end`**, independent of how intervals are subdivided. Let `totals(u + 1)` denote the exact cumulative totals over `(-∞, u + 1)` (including tick `u`'s own 1-microsecond contribution), and `r = state_at(h, u)`:
     - **Closed (`r is None` or `is_closed(r)`):** `False`.
     - **Protected (`is_protected(r)` — precedence 2):**
       - If `r.category == "Proposed"` and `not is_test(r)` and no open child is active or in test (`not any(is_active(kr) or is_test(kr) for kr in open_kids)`):
         - If `totals(u + 1).total_build_us > 0`: return `bool(builder_owned_at_totals(totals(u + 1)))` (Branch 1 always takes precedence whenever build time exists).
         - Else (with zero build time, even if earlier protected time existed): follow the current assignee (`"ours"` among open non-closed children assignees, falling back to `r.assigned`).
       - Else (non-Proposed protected state, Proposed-category `test_states`, or Proposed parent with open active/test children): return `bool(builder_owned_at_totals(totals(u + 1)))`.
     - **Building (`is_building_state(r)` — precedence 3a):**
       - Let `all_kids = [kr for k in kids_at(h, u) if (kr := state_at(k, u)) is not None]`, `open_kids = [kr for kr in all_kids if not is_closed(kr)]`, `delivered_kids = [kr for kr in all_kids if is_delivered_rev(kr)]`.
       - If `open_kids` is **non-empty**:
         - If any `kr in open_kids` has `is_building_state(kr)`: let `b = builders_at(h, u)`; if `"ours" in b` -> `True`; else if `b & {"other_roster", "external"}` -> `False`; else -> `bool(builder_owned_at_totals(totals(u + 1)))`.
         - Else if any `kr in open_kids` has `is_protected(kr)` (children moved to QA/waiting): `bool(builder_owned_at_totals(totals(u + 1)))` (never falls through to QA tester or parent coordinator).
         - Else (all `open_kids` are `is_unprotected_proposed`, e.g., Sprint Planning): let `child_actors = {actor_class(kr.assigned) for kr in open_kids if kr.assigned}`; if `"ours" in child_actors` -> `True`; else if `child_actors & {"other_roster", "external"}` -> `False`; else if `(bo := builder_owned_at_totals(totals(u + 1))) is not None` -> `bo`; else -> `actor_class(r.assigned) == "ours"`.
       - Else if `delivered_kids` is **non-empty** (all tasks completed, Story awaiting PO closure):
         - If `(bo := builder_owned_at_totals(totals(u + 1))) is not None`: return `bo`.
         - Else (e.g., all tasks went `New -> Closed` with 0 build/prot time): let `child_actors = {actor_class(kr.assigned) for kr in delivered_kids if kr.assigned}`; return `"ours" in (child_actors or ({actor_class(r.assigned)} if r.assigned else set()))`.
       - Else (`open_kids` and `delivered_kids` are both empty): if `actor_class(r.assigned) == "ours"` -> `True`; else if `actor_class(r.assigned) in ("other_roster", "external")` -> `False`; else (unassigned) -> `bool(builder_owned_at_totals(totals(u + 1)))`.
       - *(Note: on the very first tick `u = lo` of unassigned `Active` after a protected-only history, `totals(lo + 1)` already has `unassigned_build_us == 1 > 0` and `our_build_us == 0`, so `ours_at_tick(h, u)` is immediately `False` on ALL ticks of `[lo, hi)`—completely invariant to arbitrary grid splits.)*
     - **Unprotected Proposed (`is_unprotected_proposed(r)` — precedence 3b):**
       - Let `open_unprot_kids = [kr for k in kids_at(h, u) if (kr := state_at(k, u)) is not None and not is_closed(kr) and not is_protected(kr)]`.
       - Let `child_actors = {actor_class(kr.assigned) for kr in open_unprot_kids if kr.assigned}`.
       - Let `actors = child_actors or ({actor_class(r.assigned)} if r.assigned else set())` *(so unassigned `New` child tasks fall back to parent `r.assigned`)*.
       - If `"ours" in actors` -> `True`; else if `actors & {"other_roster", "external"}` -> `False`; else -> `bool(builder_owned_at_totals(totals(u + 1)))`.
   - **Exact crossing split on `G_0 -> G`:** Because `totals(u + 1)` changes linearly on each base interval `[lo, hi)` of `G_0`, `ours_at_tick(h, u)` can flip at most once inside **any Branch-2 `prot_us`-accumulating interval** (Case B excluding Proposed-category non-test protected states without active/test open children, plus Case A's protected-children subcase, whenever `total_build_us == 0`):
     - **Rising crossing (`False -> True`):** when `"ours"` is the sole protected actor on `[lo, hi)` and before `lo` we had `deficit = (non_ours_prot_us + unassigned_prot_us) - our_prot_us > 0`:
       - At tick `u = lo + k`, `our_prot` reaches `our_prot(lo) + k + 1`, so `our_prot >= non_ours_prot + unassigned_prot` first holds at `k = deficit - 1`, i.e., **`t_cross = lo + deficit - 1`**.
       - If `deficit == 1`: `t_cross == lo`, so EVERY tick in `[lo, hi)` is `True` (no split).
       - If `1 < deficit` and `lo + deficit - 1 < hi`: split `[lo, hi)` at `t_cross = lo + deficit - 1` into `[lo, t_cross)` (every tick `False`) and `[t_cross, hi)` (every tick `True`).
     - **Falling crossing (`True -> False`):** when `"ours"` is NOT a protected actor on `[lo, hi)` and before `lo` we had `surplus = our_prot_us - (non_ours_prot_us + unassigned_prot_us) >= 0`:
       - At tick `u = lo + k`, `non_ours_prot + unassigned_prot` exceeds `our_prot` first at `k = surplus`, i.e., **`t_cross = lo + surplus`**.
       - If `surplus == 0`: `t_cross == lo`, so EVERY tick in `[lo, hi)` is `False` (no split).
       - If `0 < surplus < hi - lo`: split `[lo, hi)` at `t_cross = lo + surplus` into `[lo, t_cross)` (every tick `True`) and `[t_cross, hi)` (every tick `False`).
   - **Grid-refinement theorem:** On the refined unified grid `G`, **`ours_at_tick(h, u) == ours_at_tick(h, lo)` for EVERY `u in [lo, hi)`**, and inserting any extra split point (such as a title-only edit) anywhere in `G` provably leaves `ours_at_tick(h, u)` identical for all `u`.

### 4.7 Interval ownership (`ours_on_interval`), open boundary ownership (`ours_open`), and delivered ownership (`owned_delivered`)

- **Interval ownership `ours_on_interval(h, lo) -> bool`:** Simply `ours_at_tick(h, lo)` (constant across `[lo, hi)` on refined grid `G`).
- **Boundary open ownership `ours_open(h, boundary_ts) -> bool`:** Simply **`ours_at_tick(h, boundary_ts - 1)`** (the ownership of the last microsecond tick strictly before `boundary_ts`, matching `state_before(h, boundary_ts)`).
- **Delivered ownership `owned_delivered(h, obs_end) -> bool`:**
  Requires `ev = first_delivered_event(h, obs_end)` is not `None`.
  1. Evaluate `res = builder_owned_at_totals(totals(ev.t_eff))` (totals over `(-∞, ev.t_eff)`). If `res is not None`: return `res`.
  2. **Never-built, never-protected fallback (`New -> Closed` or created-closed):**
     - Look at linked non-cut children strictly before close (`kids_before(h, ev.t_eff)` via `state_before(k, ev.t_eff)`): let `child_actors = {actor_class(kr.assigned) for kr in kids_before if kr.assigned}`, and `actors = child_actors or ({actor_class(ev.row["assigned"])} if ev.row["assigned"] else set())` *(so unassigned children fall back to parent closing assignee)*.
     - If `actors` is still empty (assignee cleared upon closing) and `ev` has an immediately preceding parent revision `ev_prev`, inspect `ev_prev.row["assigned"]` (1 step back only).
     - Return **`"ours" in actors`**.

### 4.8 Three distinct, total clock starts (and test handoff on the same grid `G`)

All three clocks operate on the **exact same refined grid `G`** (so parent & child transitions, protected states, and derived crossings are consistent everywhere). Define **`has_active_or_prot_work(h, lo)`** as the exact build- or protected-time-accumulating intervals of §4.6 Step 2: `(is_protected(r) and not (r.category == "Proposed" and not is_test(r)))` OR `(is_building_state(r) and ((not open_kids and not delivered_kids) or any(is_building_state(kr) or is_protected(kr) for kr in open_kids)))`. *(Note: `"ours" in builders_at(h, lo)` strictly implies `ours_on_interval(h, lo) and has_active_or_prot_work(h, lo)`, guaranteeing `first_ours_owned_active <= build_start` and Invariant 4 unconditionally.)*

1. **`build_start(h, ev)`** (used **only** by `build_time`):
   - Earliest `lo < ev.t_eff` on `G` where `"ours" in builders_at(h, lo)`, or `None` if `our_build_us(h, ev.t_eff) == 0`.
2. **`first_ours_owned_active(h, ev)`** (monotonically locked, **never starts on unowned review touches, Proposed non-test backlog items, or Sprint Planning `New`-only tasks**; used by delivered `team_cycle_days`, `Where the time goes`, and `first-time pass`):
   - Earliest `lo < ev.t_eff` on `G` where **`ours_on_interval(h, lo)` AND `has_active_or_prot_work(h, lo)`** are both `True`, or `None` if never actively/protectedly owned by us before `ev.t_eff`.
   - *(An external-built ticket briefly touched by our reviewer in `In Review` has `ours_on_interval == False` during that review, and an `Active` Story whose child tasks are all still `New` has `has_active_or_prot_work == False`, so `first_ours_owned_active` starts only when real owned active/protected work begins.)*
3. **`episode_start(h, boundary_ts)`** (used by **operational DM clocks**: `open_age`, `Waiting`, `On Hold`, `No movement`, `oldest`):
   - Requires `ours_open(h, boundary_ts) == True`.
   - Walk backwards across contiguous intervals `[lo, hi)` on `G` ending at `boundary_ts` while `ours_on_interval(h, lo)` stays `True`; let `ep_lo` be the earliest `lo` of this contiguous owned episode (also breaking at `ev_reopen.t_eff` if the item was previously delivered and reopened, so reopened work begins a fresh rework episode).
   - Operational active start within the episode = earliest `lo` in `[ep_lo, boundary_ts)` where **`has_active_or_prot_work(h, lo)`** is `True` (or `None` if no active/protected work started in the episode yet).
   - **`open_age` and `oldest`** convert the clamped active start `max(active_start_us, ep_lo)` to a local date and measure **calendar days** (`(ref_date - start_date).days + 1`, matching `team_cycle_days` and `team_p85`).
   - Operational **`Waiting`, `On Hold`, and `No movement`** entry instants are clamped in UTC microseconds via **`max(entry_ts_us, ep_lo)`** *before* converting to local dates and counting **Mon–Fri working days**.

**Test handoff `handoff(h, ev)` (for `build_time`, on the same grid `G`):**
- Earliest `lo` on `G` with `build_start(h, ev) <= lo < ev.t_eff` where `is_test(state_at(h, lo))` is `True`, or `ev.t_eff` if none.
- **Proof of strict positivity:** At `lo_0 = build_start(h, ev)`, `is_building_state(state_at(h, lo_0))` is `True`, hence `is_test` is `False` on `[lo_0, hi_0)` (`hi_0 > lo_0`). Thus `handoff >= hi_0 > lo_0`, and `[lo_0, hi_0)` contributes `hi_0 - lo_0 > 0` microseconds to `build_us(h)`.

### 4.9 Sprint calendar (`iteration_root`) and person participation

- **Team sprint calendar `team_sprints(obs_end)` (rollover-safe and case-insensitive):**
  - Valid dated iterations satisfy `1 <= (end - start).days + 1 <= 42`. Let **`sprint_at`** be the mapping from each valid sprint iteration path `S.path` to its sprint descriptor (`start`, `end`, `name`, `path`).
  - **Container stripping (`root_of(path)`):** Given a sprint iteration path `P`, strip the sprint leaf and any intermediate **time-period containers** — either dated iterations with duration `> 42` days (Years, Fiscal Years, Half-Years, Quarters, PIs, Releases), OR undated trailing segments matching period container patterns **case-insensitively**:
    - `YYYY` (`^\d{4}$`),
    - `YYYY-YY` / `YYYY_YYYY` / `YYYY/YY` (`^\d{4}[-_/]\d{2,4}$`),
    - `FY26` / `FY2026` (`^FY\d{2,4}$`),
    - `Q1`–`Q4` (`^Q[1-4]$`),
    - `H1`–`H2` (`^H[1-2]$`),
    - `PI-N` (`^PI[-_ ]?\d+$`),
    - `Release N` (`^Release[-_ ]?\d+$`),
    whose descendant sprints are non-overlapping — to reach the stable team/train iteration root (e.g., `Project\TeamA\FY26\Q4\Sprint 26` and `Project\TeamA\FY27\Q1\Sprint 1` both normalize to `Project\TeamA`). *(Known limits: undated compound/dotted labels such as `FY26 Q1`, `2026 Q1`, `CY2026`, or `Release 3.1` are not auto-stripped—pin a 2+ segment `iteration_root` to span them; layouts with the period above the team such as `Project\Release 3\TeamA\Sprint 1` cannot roll over automatically.)*
  - **Case-insensitive `matches_iteration_root(path, cfg_root, derived_root)`:**
    - Optional per-team `"iteration_root"` in `config.json` (inferred during `init` via `root_of(path)` and confirmed by DM). All path comparisons are **case-insensitive**.
    - A **2+ segment** explicit `iteration_root` (e.g., `Project\TeamA`) matches any valid sprint whose path sits beneath it across arbitrary descendant containers (`path` equals `cfg_root` or starts with `cfg_root + "\\"` case-insensitively, or `derived_root` matches `cfg_root` case-insensitively).
    - A **1-segment** project root (e.g., `Project`) matches only sprints whose container-stripped `derived_root` equals `cfg_root` case-insensitively — **excluding sibling sub-teams** (such as `Project\TeamB\Sprint 1`) under the same ADO project.
  - If `"iteration_root"` is omitted, rank candidate normalized roots `root_of(path)` by **`(team_active_or_prot_us, owned_sprint_item_count)`** (requiring at least one coordinate `> 0`, where `team_active_or_prot_us` sums `dt` strictly on valid-sprint counted intervals `< obs_end` where **`ours_on_interval(h, lo)` AND `has_active_or_prot_work(h, lo)`** hold, and `owned_sprint_item_count` counts valid-sprint items with `ours_open` or `owned_delivered` at `t_eff < obs_end`) — so positive owned work strictly dominates (preventing unowned `In Review` touches or stray cross-squad work from widening the root), while `New`-only / `New -> Closed` teams still retain their calendar.
  - Emit a `warning:` if a configured `iteration_root` contains overlapping parallel sprints (`s1.start <= s2.end and s2.start <= s1.end` for distinct sprints).
  - If an iteration root exists: include all valid dated iterations matching `matches_iteration_root` (or `root_of(path) == team_root` case-insensitively when inferred), whose `[start, end]` overlaps any team member's `[joined, left)` employment window, and whose `start <= today`. Closed-sprint selection further filters to `end < today and t1 <= settle_bound`.
  - If a team has no settled sprint available: `team_sprints` returns `[]` (or only unsettled sprints) and renders the corresponding missing-sprint message: `"No work assigned: ..."` (no roster member assigned in history), `"No ended sprint: ..."` (assigned items exist, none on an ended sprint), `"No settled sprint: ..."` (an ended sprint finished after cached board data), or `"No sprints matched: ..."` (for an explicit `iteration_root` matching no sprints).
  - Canonical sprint ordering: `(end, start, path)` used everywhere—including `is_onboarding` and `_with`—so "last N ended sprints" orders strictly by end date. Multi-sprint capacity windows deduplicate working calendar dates across any overlapping sprints.
  - **`same_iteration_root(later, S)`:** When a team has a pinned `iteration_root` in `config.json`, honors that pinned root across arbitrary descendant containers via `matches_iteration_root` (case-insensitively); otherwise compares `root_of(later.path) == root_of(S.path)` case-insensitively (surviving Year, FY, Quarter, Half-Year, PI, and Release rollovers).
- **Roster snapshot disclosure:** `team.csv` holds the current roster; editing team assignments in `team.csv` restates historical team reports.
- **Three explicit person relations:**
  1. **`contributed_delivery(person, h)`** (for `h in team.delivered`, matching the exact winning branch of `owned_delivered`):
     - Branch 1 (`our_build_us > 0`): `person_build_us(h, ev.t_eff) > 0`.
     - Branch 2 (`our_build_us == 0` and `our_prot_us > 0`): `person_prot_us(h, ev.t_eff) > 0`.
     - Branch 3 (never built/protected): person is in §4.7 Step 2 closing fallback assignee set.
     - Used for `Nothing delivered` and `bin/ledger person`. *(Participation counts are per-person and are not summed to equal team deliveries.)*
  2. **`responsible_now(person, h, boundary_ts)`** (for open `h` with `ours_open(h, boundary_ts)`):
     - Unprotected state: currently assigned team member on open building/open children or `h`, falling back to last internal builder, then last internal protected assignee.
     - Protected state: last internal active builder, falling back to current/last internal protected assignee.
     - If no team member can be identified (e.g., unassigned fallback), `owner(h, boundary_ts)` returns `"Unassigned"` (never blank).
     - Used for `owner()`, `oldest`, and running `No work`.
     - **`Too much WIP` / `in_progress`:** restricted strictly to open items with `ours_open(h, boundary_ts)` AND `is_building_state(state_before(h, boundary_ts))` AND (for Stories, `(not open_kids and not delivered_kids) or any(is_building_state(kr) for kr in open_kids)`)—never counting customer QA, `In Review`, `On Hold`, or post-task-completion Stories awaiting PO sign-off against an engineer's WIP.
  3. **`participated_in_sprint(person, h, S, upper=t1)`**: `person_build_us` or `person_prot_us` > 0 on `[s0, upper)`, OR `contributed_delivery(person, h)` for `h in team.delivered` (**including closed-sprint late deliveries with `ev.t_eff >= t1`** on closed sprints, so a late close never fires a contradictory `RED: No work`; on a running sprint `upper=now` has no deliveries beyond `now`), OR `responsible_now(person, h, upper)`.
     - **Closed sprint `No work`:** fires iff member has `not onboarding`, `available > 0`, and zero items with `participated_in_sprint(person, h, S, t1)`.
     - **Running sprint `No work`** (only evaluated when `now > s0`): fires iff member has `not onboarding`, remaining `available > 0`, zero open items with `responsible_now(person, h, now)`, **AND** zero items with `participated_in_sprint(person, h, S_run, now)` (so finishing all sprint work on Thursday never triggers a false `RED: No work` on Friday).
  4. **CLI `worked on:` explicit disposition** (eight dispositions, preventing contradictory executive highlights):
     - `delivered`: delivered in this sprint while owned by our team (`h in team.delivered` and not currently reopened-open at `t1`).
     - `reopened (in progress)`: delivered in this or an earlier sprint, then reopened before sprint end and still open (`ours_open(h, t1)` is `True`).
     - `in progress`: owned by our team and open at sprint end (not delivered, `ours_open(h, t1)` is `True`).
     - `handed off`: had our team's work, then ownership moved to another team or external actor (not delivered, `not ours_open(h, t1)`, not cut, not closed-ours).
     - `cut`: removed / cancelled / closed as not delivered (`is_cut`).
     - `reopened (closed)`: owned by our team and closed at sprint end, after being reopened before sprint end or initially delivered before this sprint.
     - `delivered (other sprint)`: owned by our team and delivered on a different sprint's iteration.
     - `reviewed`: our engineer touched the item only in a protected/review state during the sprint without our team owning it.
     - Agents exclude `handed off`, `cut`, `reopened (closed)`, `delivered (other sprint)`, and `reviewed` items from current-sprint `## Summary` highlights.

---

## 5. Metric-by-metric specification (`Input + Rules = Outcome`)

All metrics are evaluated under the single exclusive observation bound `obs_end`.

### 5.1 Planned (`planned`) — frozen at `t0`
- **Input:** All items `h` in cache (`t_eff < obs_end`); instants `s0`, `t0`.
- **Rules:** `h.id in planned` iff **either**:
  1. **Open at `t0`:** `is_counted_at(h, t0)` is `True`, `row0 = state_before(h, t0)` is on `S.path`, `not is_closed(row0)`, `not (ev and ev.t_eff < t0)` (where `ev = first_delivered_event(h, obs_end)`), and `ours_open(h, t0)` is `True`; **OR**
  2. **Pre-existing sprint item finished on day 1:** `is_counted_at(h, s0)` is `True`, `state_before(h, s0)` was open on `S.path` with `ours_open(h, s0)`, AND `ev = first_delivered_event(h, obs_end)` satisfies `s0 <= ev.t_eff < t0`, `ev.row["iteration"] == S.path`, `is_counted_at_event(h, ev)`, and `owned_delivered(h, obs_end)`.
- **Outcome:** Frozen set `planned`. A later type change (`Story -> Task`) before `t1` on an undelivered planned item moves it to `removed` rather than erasing it from `planned`.

### 5.2 Delivered (`delivered`), Planned delivered (`delivered_planned`), Late (`late`), and Exhaustive Origins
- **Input:** All items `h` with `closed_in(h, S.path, obs_end)` and `owned_delivered(h, obs_end)`.
- **Rules:**
  - `delivered = { h.id | closed_in(h, S.path, obs_end) and owned_delivered(h, obs_end) }`.
  - `delivered_planned = delivered ∩ planned`.
  - `late = { h.id in delivered | first_delivered_event(h, obs_end).t_eff >= t1 }` (orthogonal to origin—applies to **all** delivered items closed at/after `t1`).
  - **Exhaustive, mutually exclusive 5-way origin for every `h.id in delivered`** (evaluated strictly in order using `ev = first_delivered_event(h, obs_end)`):
    1. `Planned` — `h.id in planned`
    2. `Pre-sprint` — `h.id not in planned` and `ev.t_eff < s0`
    3. `Day 1` — `h.id not in planned` and `s0 <= ev.t_eff < t0` (created or moved onto the sprint on day 1 and delivered the same day before plan freeze)
    4. `Added` — `h.id not in planned` and `ev.t_eff >= t0` and `h.id in added` (has a pre-delivery witness in `[t0, min(t1, ev.t_eff))`)
    5. `Direct / post-sprint close` — `h.id not in planned` and `ev.t_eff >= t0` and `h.id not in added` (items with no witnessed in-sprint open entry—covering both in-sprint created-closed and post-sprint items entered/closed after `t1`; carries amber `Late` chip if `ev.t_eff >= t1`)
- **Outcome:** `|delivered_planned| of |planned|` (tile 1), `|delivered|` (tile 2), `Delivered items (N[, K late])` panel with exhaustive `Origin` column and optional `Late` column. When `other_unplanned = |delivered \ (planned ∪ added)| > 0`, the `Scope` line appends `· +<K> other unplanned delivered` so `planned`, `Scope`, and `total delivered` reconcile on sight without expanding `<details>`. Manager footnote updates `Late` to *"any delivered work item closed after its sprint end date"*.

### 5.3 Planned items carried over (`carry`), Handed off (`handed_off`), and Removed (`removed`) — settled as of `obs_end`
- **Input:** Every `id in planned \ delivered_planned`; boundary snapshot `row1 = state_before(h, t1)`; `sprint_at` (defined in §4.9).
- **Rules:**
  - **Late settlement guard:** Late close in `[t1, obs_end)` supersedes `carry` **iff `id in delivered_planned`** (i.e., `id in delivered`, so `owned_delivered` is `True`). If an item carried at `t1` and later closed on `S.path` *without* our delivery credit, it is NOT in `delivered_planned` and remains classified by its `t1` boundary below (with an `external_handoff_away` / `roster_handoff` notice).
  - `later = sprint_at.get(row1["iteration"])` if `row1` else `None`.
  - `eligible_later = later is not None and later["start"] > S["start"] and same_iteration_root(later, S)`.
  - **`still_open_ours(h, t1)`:** `row1 is not None and not is_closed(row1) and is_counted_at(h, t1) and (row1["iteration"] == S.path or eligible_later) and ours_open(h, t1)`.
  - **4-way Scope partition (`planned = delivered_planned ⊔ carry ⊔ handed_off ⊔ removed`):**
    1. If `id in delivered_planned`: `id -> delivered_planned`.
    2. Else if `still_open_ours(h, t1)`: `id -> carry`.
    3. Else if ownership transferred away from our team (still open and counted on any valid sprint at `t1` under a non-ours owner, OR delivered in `[s0, t1)` while counted at the delivery event by a non-ours owner rather than cut/moved to backlog/retyped): `id -> handed_off`.
    4. Else (returned to backlog / moved off-sprint, cut via `is_cut`, or retyped away from the team's counted level before `t1`): `id -> removed`.
- **Outcome:**
  - `Scope` line: `−|removed| removed mid-sprint` alongside `−|handed_off| handed off` (shown whenever `|handed_off| > 0`), and `|carry| planned work item(s) carried over` (or `no planned work items carried over`).
  - `Planned items carried over (C)[ (H On Hold)]` panel (empty: `Planned items carried over (0)` / `No planned items carried over.`).
  - `Times carried` (`sprints`) = **cumulative** count of ended sprints up to and including `S` where `id in g["carry"]`.

### 5.4 Added (`added`) — strict witness-backed mid-sprint additions
- **Input:** Items `h` with `h.id not in planned`; refined grid `G` on `[t0, t1)`.
- **Rules:** For each interval `iv = [lo, hi)` on `G`, define `on_S_and_ours(h, lo) = (state_at(h, lo) is not None and state_at(h, lo)["iteration"] == S.path and iv.is_counted and ours_on_interval(h, lo))`.
  - Let `ev = first_delivered_event(h, obs_end)` (on **any** sprint). Whenever `ev is not None`, set **`witness_upper = min(t1, ev.t_eff)`** (so reopening an item that already delivered in an earlier sprint `S28` has `[t0, ev.t_eff) == ∅` and can **never** inflate `S29`'s `+added`). When `ev is None`: `witness_upper = t1`.
  - `h.id in added` iff `h.id not in planned` AND there exists a **witness instant** `t_w in [t0, witness_upper)` on refined grid `G` where `on_S_and_ours` transitioned `False -> True` (including a derived `t_cross`), AND (`(h.id in delivered and ev.t_eff >= t0)` OR `((ev is None or ev.t_eff >= t1) and still_open_ours(h, t1))`). *(Using `ev is None or ev.t_eff >= t1` ensures a future-sprint delivery in `S30` never retroactively erases `S29.added`, while an earlier `S28` delivery with `ev.t_eff < t0 < t1` stays blocked.)*
- **Outcome:** `+|added| added` on the `Scope` line. Every item in `added` has an exact pre-delivery `[t0, t1)` witness instant; pre-sprint, reopened-prior-delivery, day-1-new, created-closed, and post-sprint items are never mislabeled `Added mid-sprint`.

### 5.5 Capacity (`available` PD) and Throughput (`work items per 10 person-days`)
- **Input:** `team.csv`, `vacations.xlsx`, `team_sprints(obs_end)`, `delivered` counts in `now_window` (`window[-3:]`) and `before_window` (`window[-6:-3]`).
- **Rules:**
  - Member sprint `available = (len(working_days) - leave_days) * allocation`.
  - Multi-sprint window capacity deduplicates working calendar dates across any overlapping sprints.
  - Window throughput = `sum(|delivered(s)|) / window_available * 10` (`None` -> `–` if `window_available == 0`).
  - Staffed zero-delivery sprints remain in `team_sprints(obs_end)`.
  - Delta arrow compares `now_window` vs `before_window` at 1-decimal precision; higher is green.
- **Outcome:** `X.Y` (or `–`) on tile 3 and trend row `Work items per 10 PD`.

### 5.6 Build time (`build_time`, median in days)
- **Input:** Delivered items `h` in `now_window`, `before_window`, and `[s]`.
- **Rules:**
  - If `our_build_us(h, ev.t_eff) == 0`: `build_us(h) = None` (**unmeasured**).
  - Else: `s = build_start(h, ev)`, `e = handoff(h, ev)` on unified grid `G`. `build_us(h)` = integer microsecond sum of `dt` on `[s, e)` where `"ours" in builders_at(h, lo)`. Strictly `> 0`.
  - Item build days = `build_us(h) / 86_400_000_000`.
  - Window median = `median(build_days)` over measured items (`None` -> `–` when 0 measured).
  - **Formatting & safe arrows:**
    - `None` -> `–`; `0 < v < 0.05` days -> plain text **`"<0.1"`** for `_trend_table` and **`"<0.1 day"`** for `_arrow(before_text)` (both of which call `html.escape()` once at the HTML boundary to emit `&lt;0.1`), and raw-HTML **`"&lt;0.1 <small>day</small>"`** strictly for `_fig`'s raw-HTML `n` argument (never unescaped `<0.1`, never double-escaped `&amp;lt;0.1`, never `0 days`, never `-0.0`). `_decimal` normalizes `0.0 if abs(round(v, 1)) == 0 else v` independently.
    - Delta arrows compare explicit **numeric display buckets** (`0.0` for the `<0.1` bucket, `round(v, 1)` for `v >= 0.05`, using Python's round-half-to-even) passed directly into `_arrow()`—never `float()`-parsing rendered HTML—so arrows involving `<0.1 day` always render accurately; lower is green.
  - **Coverage label:** When measured `m < total_delivered` in `now_window`, tile label shows `(last 3 sprints, m of n measured)`.
- **Outcome:** `X.Y days`, `<0.1 day`, or `–` on tile 4 and trend row `Build time median (days)`.

### 5.7 First-time pass (`first_pass`)
- **Input:** Delivered items `h` in `now_window`, `before_window`, and 6-sprint `window`; `test_states`; `obs_end`.
- **Rules:**
  - For each delivered item `h` with `ev = first_delivered_event(h, obs_end)` and `s = first_ours_owned_active(h, ev)`:
    - **Pre-delivery test presence (for `tracked`):** `True` iff there exists an interval `[lo, hi)` on `G` with `s is not None and s <= lo < ev.t_eff` where `is_test(state_at(h, lo))` is `True`. *(Strictly bounded at `ev.t_eff`; post-close edits can never flip `tracked`.)*
    - **Test-episode attribution:** Partition `is_test` intervals on `G` in `[0, ev.t_eff)` into maximal contiguous test episodes `[te_start, te_end)`. Determine **`ours_submitted(te_start) -> bool`**:
      1. If `s is None` or `te_start < s`: **`False`** (occurred before our team ever owned active/protected work on the item).
      2. Else if `last_builder(h, te_start)` is non-empty: **`"ours" in last_builder(h, te_start)`** (the builder immediately responsible for entering test).
      3. Else (zero prior building time before `te_start`): **`ours_open(h, te_start)`** (whether our team actually owned the item at the tick strictly before entering test—**never** inferred from the QA recipient assigned at `te_start`; if `te_start` is the item's first non-proposed state with no prior ownership, `ours_open(h, te_start)` is `False` / submitter unknown).
    - **Return predicate `returned(h, obs_end)`:** `True` iff:
      1. **Our test-episode exit to rework before close:** there exists a test episode `[te_start, te_end)` with `te_end < ev.t_eff` and **`ours_submitted(te_start)` is `True`** that exits `test_states` into a **Building or unprotected Proposed** state (`is_building_state(r)` or `is_unprotected_proposed(r)`), either directly at `te_end` or after passing through one or more non-test protected pause states (`On Hold` / `Waiting`) without first returning to `test_states` or closing. Thus pausing in `On Hold` or `Waiting` and returning to test or closing (`In QA -> On Hold -> In QA -> Closed` or `In QA -> On Hold -> Closed`) is **not** a QA failure, whereas `In QA -> On Hold -> Active` **is** a return. *(Note: forward pre-release states after QA such as `Ready to Deploy` should be listed in `test_states` if not considered returns; `init` proposes Proposed-category test states such as `Ready for QA` and avoids putting code-review waiting states containing `review` into `test_states`.)* **OR**
      2. **Post-close reopen before `obs_end`:** `any(e.rev > ev.rev and e.t_eff < obs_end and not is_closed(e.row) for e in events(h))` (catches both direct `Completed -> Active/Proposed` and indirect `Completed -> Removed -> Active` reopens).
  - **Display precedence:** (1) `scored == 0` -> `–`; (2) `not tracked` (`returned_count_6 == 0` and fewer than half of `window_ids` had pre-delivery test presence) -> `not tracked`; (3) whole-percent `(scored - returned_count) / scored`, capped at `99%` whenever `returned_count > 0`.
  - Delta arrow compares `now_window` vs `before_window` at displayed whole-percent precision; higher is green.
- **Outcome:** `P%` (`R of N returned`), `not tracked`, or `–` on tile 5 and trend row `First-time pass`.

### 5.8 Where the time goes (`flow`, last 6 sprints)
- **Input:** Unique delivered items `window_ids` across 6-sprint `window`; `show_flow` (default `true`).
- **Rules:**
  - Include every `h` in `window_ids` with `ev = first_delivered_event(h, obs_end)` and `s = first_ours_owned_active(h, ev)` where `s is not None and ev.t_eff > s`.
  - On unified grid `G` restricted to `[s, ev.t_eff)`, accumulate exact **integer microseconds**:
    - `T_us(h) = ev.t_eff - s`
    - `B_us(h) = build_us(h) or 0` (from `[build_start, handoff)`, strictly a subset of `[s, ev.t_eff)` since `build_start >= s`)
    - `W_us(h)` = sum of `dt` on `[s, ev.t_eff)` where **`ours_on_interval(h, lo)` AND `is_waiting(state_at(h, lo))`** (strictly excludes closed `"Blocked"` tags and unowned external waits during ping-pongs—putting external waits into `other`)
    - `O_us(h) = T_us(h) - B_us(h) - W_us(h)`
    - Exact identity: `B_us(h) + W_us(h) + O_us(h) == T_us(h)` per item and pooled (`B_all + W_all + O_all == T_all`).
  - If `T_all == 0`: `flow = None` (section omitted).
  - **Deterministic integer Hamilton apportionment:** `q_k, r_k = divmod(100 * k, T_all)` for `k in (B_all, W_all, O_all)`; distribute `100 - sum(q)` to largest `r_k` with tie-break order **`other`, then `waiting`, then `building`**.
  - **Waiting labels `states`:** configured `waiting_states` with positive-duration overlap (`dt > 0`) on `[s, ev.t_eff)` where **`ours_on_interval(h, lo)`** holds, in config order, plus `"Blocked"` (deduplicated) if any owned interval with `dt > 0` on `[s, ev.t_eff)` had exact tag `"blocked"`, `not is_closed`, and `state not in waiting_states`.
  - **Headline typical days:** nearest-rank median of `team_cycle_days(h) = (local(ev.t_eff) - local(s)).days + 1`. Footnote states: *"median calendar days touched from our start to done; percentages are shares of pooled elapsed time; building = our pre-first-test build."*
- **Outcome:** `<D> days typical from start to done: <B>% building · <W>% waiting[ (<states>)] · <O>% other` + 3-segment bar.

### 5.9 PO satisfaction (`po_satisfaction`)
- Unchanged from [2026-11-27-po-satisfaction-design.md](2026-11-27-po-satisfaction-design.md), anchored to `team_sprints(obs_end)`.

### 5.10 DM-only metrics, RAG truth table, and non-actionable notice channel (`dm_`)

- **Team cycle time & team P85:** From `first_ours_owned_active(h, ev)` to `ev.t_eff` on `delivered` / 6-sprint `window_ids`. Copy says **"team's P85"** (including `_action_problem` replacement `", older than the team's P85 of " -> ", team P85 "`).
- **Ours vs. rest of squad (`rest`):** Uses a **common lifetime clock (`lifetime_cycle_days` & `lifetime_waiting_share`, from `first_active` to `ev.t_eff`)** for **BOTH** `"Our engineers"` and `"Rest of squad"` rows in `_dm_team`, with columns explicitly labeled **`Lifetime cycle median`** and **`Lifetime P85`** so they never visually clash with the ownership-scoped `team's P85`. Members' main areas use **time-weighted area** strictly over open `is_building_state` / `is_protected` intervals `< t1` (excluding `Closed` and `Unprotected Proposed` intervals); `rest` reads delivery area and count eligibility from `ev.row` / `is_counted_at_event(h, ev)`.
- **Operational clocks (`open_age`, `Waiting`, `On Hold`, `No movement`, `oldest`, `held_days`):**
  - Evaluated only on open items with `ours_open(h, at)` (plus closed `carry`).
  - `open_age` and `oldest` clamp the operational active start to `episode_start(h, at)` (`max(active_start_us, ep_lo)`) and convert to local dates to measure **calendar days** (matching `team_cycle_days` and `team_p85`).
  - `Waiting`, `On Hold` duration, and `No movement` clamp entry instants in UTC microseconds to `episode_start(h, at)` (`max(entry_ts_us, ep_lo)`) before local **Mon–Fri working-day** conversion.
  - `held_days(h, sprint)` counts Mon–Fri days in `[sprint.start, sprint.end]` overlapping any interval in `[s0, min(t1, obs_end))` where **`is_held(state_at(h, lo))` AND `ours_on_interval(h, lo)`** (excludes closed `"Blocked"` tags and external holds, while preserving our earlier-in-sprint hold days across a brief mid-sprint ping-pong).
  - `No movement` ignores no-op revisions (only semantic changes reset the clock).
- **Historical carry-over vs. running responsibility:**
  - If an item carried at closed sprint `S`'s `t1` and is handed away in running sprint `S+1`: running WIP/Stuck/Waiting alerts stop immediately, while closed `Carry-over` row (`sprint = S.name`) and DM `Reason` provenance stay intact.
  - Running `carried-in` detection checks prior-sprint open items where `ours_open(h, prev_t1)` was `True`.
- **Complete DM RAG Status truth table (`_status`):**
  1. **Manual override (`notes.status`):** wins unconditionally (`manual=True`).
  2. **Long wait -> `RED`:** any open `ours_open(h, t1)` item (not already settled as `delivered` by `obs_end`) with clamped wait `> 10` working days -> **`RED`**.
  3. **Delivery share & carry-over age:**
     - `denom = |planned| - |removed| = |delivered_planned| + |carry| + |handed_off|` (**`handed_off` stays in the denominator**, so a sprint whose planned items were handed off cannot report GREEN `"All planned work items were removed from the sprint"`).
     - Condition 1 (delivery share): `True` if `denom == 0` (reason explicitly states `"All planned work items were removed from the sprint"` or `"There were no planned work items"`); else `|delivered_planned| / denom >= 0.80`.
     - Condition 2 (carry-over age): `True` if `carry` empty; `False` if `team_p85 is None`; else `all(c.age is None or c.age <= team_p85 for c in carry)`.
     - 2 met -> **`GREEN`**; 1 met -> **`AMBER`**; 0 met -> **`RED`**.
- **Dedicated non-actionable notice channel (`notices`, DM only):**
  - Stored separately from actionable `rows` / `kinds`; **never** passed to `reconcile_notes()`, never alters `Answered` or carry-over `Reason`, never emits `↑`, **never carries a `person` field** (no engineer name is stored on notice dicts), and renders in its own `Board hygiene & handoff notices` panel on `dm_` (visible alongside running sprint; keyed by `(team, sprint_path, item_id, notice_kind)` so old notices never recur infinitely):
    1. `no_build_state`: delivered item owned by us with `our_build_us == 0`.
    2. `external_handoff_ours`: delivered item owned by us with `ext_build_us > 0` (`external` non-roster actor built on it; also surfaces C4 reclaimed-credit deliveries).
    3. `external_handoff_away`: actual `ours -> not-ours` transfer event where our team lost ownership during `S` (`[s0, t1)` for open handoffs, or `[s0, ev.t_eff)` for delivered-by-others handoffs so pre-sprint handoffs do not spam later sprints) to an `external` (non-roster) actor, with cumulative `our_build_us > 0` or `id in planned(S)` (not counted for us).
    4. `roster_handoff`: same condition as `external_handoff_away` (requiring an actual `ours -> not-ours` transfer in `[s0, ev.t_eff)` for delivered-by-others notices) when the recipient is another **roster team** (`other_roster`, e.g., `BETA`) — explicitly naming `BETA` (never saying `"outside our roster"`). Fires both when that team counts the item's level (`(counted for BETA)`, picking the first counted winner if multiple roster teams own it) and when the recipient team does not count the item's level (`(<TEAM> does not count this level)`), and also notes handoffs to roster members with no team in `team.csv`.
    5. `shared_roster`: item actually credited (delivered or open) to **2+ roster teams**, detected from credited `(team, item_id, sprint_path)` facts (not raw `count` string equality). When present on a multi-team `manager_` report, the footnote states that team totals should not be summed across teams without deduplicating shared IDs.
    6. `proposed_with_active_kids`: Story-counting team where an open `Proposed` Story on `S.path` has at least one open active child task assigned to `ours`.
    7. `reopened`: existing grey reopened notice.

---

## 6. Mathematical invariants (unconditional audit targets)

For fixed `config.json`, `team.csv`, `vacations.xlsx`, `cache/revisions.json`, and single exclusive observation bound `obs_end`:

1. **Scope conservation (frozen `t0` plan):** `delivered_planned`, `carry`, `handed_off`, and `removed` are pairwise disjoint, their union equals `planned`, and `|planned| == |delivered_planned| + |carry| + |handed_off| + |removed|`.
2. **Witness-backed added & exhaustive disjoint origins:** Every item in `added` has an explicit `[t0, witness_upper)` `False -> True` witness transition of `on_S_and_ours` on unified grid `G` (where `witness_upper = min(t1, ev.t_eff)` whenever `ev = first_delivered_event(h, obs_end)` is not `None`, and `witness_upper = t1` otherwise); and every item in `delivered` belongs to **exactly one** of `{Planned, Pre-sprint, Day 1, Added, Direct / post-sprint close}`.
3. **Strict positive measured build time:** Because `build_start` and `handoff` use the same unified grid `G` and `is_building_state` is disjoint from `is_test`, `our_build_us(h, ev.t_eff) > 0` strictly implies `build_us(h) > 0`. Output never produces `"-0.0"` or `"0 days"` for a measured build (sub-precision positives render `"<0.1 day"`).
4. **Exact integer flow partition & unique 100% sum:** In integer microseconds on unified grid `G`, `B_us(h) + W_us(h) + O_us(h) == T_us(h)` holds per item and pooled (`B_all + W_all + O_all == T_all`). Integer Hamilton apportionment with tie order `(other, waiting, building)` yields unique non-negative integers summing to `100` whenever `T_all > 0` (`flow = None` when `T_all == 0`).
5. **Protected-state QA/PO safety (parent & Story child):** When an identified builder exists (`our_build_us > 0`), reassigning an item (or a Story's building child) to a non-team user while `is_protected(r)` (even if `category == "Proposed"`) never increases `non_ours_build_us`, never changes `last_builder`, and never strips ownership (`owned_delivered` or `ours_open`).
6. **No review-only inheritance:** Whenever `our_build_us == 0` and `(non_ours_build_us + unassigned_build_us) > 0`, `owned_delivered` is `False` and `ours_open` (in any protected state, including Proposed-category QA) is `False`. When zero building time exists anywhere, Proposed-category non-test protected states do not accumulate `*_prot_us`, and across non-Proposed protected states and Proposed-category `test_states` our team must hold `>= 50%` of accumulated protected time (`our_prot_us >= non_ours_prot_us + unassigned_prot_us`).
7. **Delivered event immutability (parent & child):** Once `ev = first_delivered_event(h, obs_end)` occurs, `closed_in`, `owned_delivered`, `build_start`, `first_ours_owned_active`, `handoff`, `build_us`, `team_cycle_days`, `time_split`, and `waiting_states_seen` read strictly from `ev.row`, parent revisions `<= ev.t_eff`, and child revisions **strictly `< ev.t_eff`** (`state_before`). Appending any post-close parent revision (including same-timestamp reopen or type change) OR any child revision at `>= ev.t_eff` cannot alter them. Only `first-time pass` reopen detection observes parent revisions in `(ev.rev, obs_end)`.

---

## 7. Scenario matrix and metamorphic regression oracle

### 7.1 Concrete scenarios

**Common fixture:** `ALFA` = `{maya@v}`, `BETA` = `{lena@v}`, `ext@c` = external, `qa@c` = customer QA; `timezone = "UTC"`; `waiting_states = ["In Review"]`, `test_states = ["Ready for QA", "In QA"]`, `hold_states = ["On Hold"]`; `S29` = `2026-11-02..2026-11-13` (`s0 = Nov 2 00:00Z`, `t0 = Nov 3 00:00Z`, `t1 = Nov 14 00:00Z`, `obs_end = Nov 14 00:00Z`); assume window `tracked = True` unless noted.

| # | Exact history (on `S29` unless noted) | `owned_delivered` / `ours_open(t1)` | `planned` / `added` / `handed_off` / `removed` / `carry` | `build_time` | `Where the time goes` & `team_cycle` | `first-time pass` | `dm_` notice |
|---|---|---|---|---|---|---|---|
| 1 | Normal: Maya `New` Nov 2 09:00 -> `Active` Nov 3 09:00 -> `Closed` Nov 6 09:00 | Ours | Planned -> Delivered (`Planned`) | `3.0 d` | `4d` cal (Nov 3–6), 100% build | Pass | None |
| 2 | Customer QA handoff (Proposed or Resolved cat): Maya `New` Nov 2 -> `Active` Nov 3 09:00 (3d) -> `Ready for QA` (`Proposed` or `Resolved`, `qa@c`) Nov 6 09:00 (4d) -> `Closed` Nov 10 09:00 | **Ours** | Planned -> Delivered (`Planned`) | `3.0 d` | `8d` cal (Nov 3–10), 43% build · 0% wait · 57% other | Pass | None |
| 3 | Credit theft: Maya `New` Nov 2 -> `Active` Nov 3 09:00 (3d) -> `ext@c` `Active` Nov 6 09:00 (2h) -> `Closed` Nov 6 11:00 | **Ours** (`3d >= 2h`) | Planned -> Delivered (`Planned`) | `3.0 d` | `4d` cal (Nov 3–6), 97% build · 3% other | Pass | `external_handoff_ours` |
| 4 | Competent rescue: `ext@c` `Active` Jul 20 (100d) + 2 QA fails -> enters `S29` under Maya `Active` Nov 3 09:00 (8d) -> `In Review` Nov 11 09:00 (2d) -> `Closed` Nov 13 09:00 | **Ours** (last builder) | Added -> Delivered (`Added`) | `8.0 d` | `11d` cal (Nov 3–13), 80% build · 20% wait (`In Review`) | **Pass** (pre-takeover fails ignored) | `external_handoff_ours` |
| 5 | Blame dump in `In Review` (ext built): `ext@c` `Active` Sep 1 (5d) -> `In Review` Sep 6 (56d) -> Maya `In Review` Nov 1 (1d) -> `Closed` Nov 2 | **Not ours** (`our_build = 0`) | None | Excluded | Excluded | Excluded | None |
| 6 | Blame dump in protected state (no build or unassigned build): `New` -> `In Review` or Proposed `Ready for QA` (`ext@c` or unassigned, 60d) -> Maya `In Review` (1d) -> `Closed` Nov 5 | **Not ours** (`1d < 60d`) | None | Excluded | Excluded | Excluded | None |
| 7 | Sloppy hygiene by ours: Maya `New` Nov 2 -> `In Review` Nov 3 09:00 (5d) -> `Closed` Nov 8 09:00 | **Ours** (`5d >= 0`) | Planned -> Delivered (`Planned`) | **`None`** | `6d` cal (Nov 3–8), 0% build · 100% wait (`In Review`) | Pass (if tracked) | `no_build_state` |
| 8 | Straight `New -> Closed`: Maya `New` Nov 2 -> `Closed` (assigned Maya) Nov 5 | **Ours** (closing assignee) | Planned -> Delivered (`Planned`) | **`None`** | Excluded (`first_ours_owned_active is None`) | Pass (if tracked) | `no_build_state` |
| 9 | Brief triage handed away: Maya planned at `t0`, `Active` Nov 3 09:00 (1h) -> `ext@c` `Active` Nov 3 10:00 (8d) -> `Closed` Nov 11 10:00 | **Not ours** | Planned -> **Handed off** | Excluded | Excluded | Excluded | `external_handoff_away` |
| 10a | Ping-pong + ext QA bounce (first test stops build): Maya `New` Nov 2 -> `Active` Nov 3 09:00 (2d) -> `ext@c` `Active` Nov 5 09:00 (3d) -> `In QA` (`ext@c`) Nov 8 09:00 (1d) -> `ext@c` `Active` Nov 9 09:00 (1d) -> Maya `Active` Nov 10 09:00 (1d) -> `Closed` Nov 11 09:00 | **Ours** (last builder) | Planned -> Delivered (`Planned`) | **`2.0 d`** (handoff stops build at Nov 8 test) | `9d` cal (Nov 3–11), **`25% build · 75% other`** | **Pass** (QA episode submitted by `ext@c`) | `external_handoff_ours` |
| 10b | Pure ping-pong (no test; Hamilton tie test): Maya `New` Nov 2 -> `Active` Nov 3 09:00 (2d) -> `ext@c` `Active` Nov 5 09:00 (5d) -> Maya `Active` Nov 10 09:00 (1d) -> `Closed` Nov 11 09:00 | **Ours** (last builder) | Planned -> Delivered (`Planned`) | **`3.0 d`** (`2d + 1d`) | `9d` cal (Nov 3–11), **`37% build · 63% other`** (exact `37.5%/62.5%` Hamilton tie -> `other`) | Pass | `external_handoff_ours` |
| 10c | Pre-takeover reviewer in QA (no prior builder): `ext@c` `In Review` Oct 26 (7d) -> Maya `In QA` Nov 2 (1d) -> `ext@c` `Active` Nov 3 (2d) -> Maya `Active` Nov 5 (3d) -> `Closed` Nov 8 | **Ours** (last & majority: 3d >= 2d) | Added -> Delivered (`Added`) | **`3.0 d`** (starts Nov 5) | `4d` cal (Nov 5–8), 100% build | **Pass** (Nov 2 QA occurred before `s = Nov 5` & `ours_open == False`) | `external_handoff_ours` |
| 11 | Open handoff away: Maya planned at `t0`, `Active` Nov 3 (2d) -> `ext@c` `Active` Nov 5, open at `t1` | **Not ours** at `t1` | Planned -> **Handed off** | — | No WIP/Stuck/RED | — | `external_handoff_away` |
| 12a | Open Waiting (`waiting_states`): Maya planned at `t0`, `Active` Nov 3 (3d) -> `In Review` (`qa@c`) Nov 6, open at `t1` | **Ours** at `t1` | Planned -> **Carry-over** | — | Waiting alert fires (5 wd > 3 wd) | — | None |
| 12b | Open QA (`test_states` only): Maya planned at `t0`, `Active` Nov 3 (3d) -> `Ready for QA` (`qa@c`) Nov 6, open at `t1` | **Ours** at `t1` | Planned -> **Carry-over** | — | QA safety holds (no Waiting alert since not in `waiting_states`) | — | None |
| 13 | Shared Story (`count="stories"`): Story `Active` (`ext@c` coord) Nov 2 09:00; Maya Task #1 `Active` Nov 2 09:00 (4d, planned before `t0`) -> `In QA` (`qa@c`) Nov 6, open at `t1` | **Ours** at `t0` & `t1` (building-child rule -> `builder_owned`) | Planned -> **Carry-over** | — | No coordinator/QA leak | — | None |
| 14 | Cross-team overlap (`ALFA` 5d -> `BETA` 2d & closes) | **Both** (`ALFA` maj, `BETA` last) | Counted for both | `ALFA`: 5d; `BETA`: 2d | Each from own `first_ours_owned_active` | Each from own submitter | `shared_roster` |
| 15 | `Active` + `Blocked` tag: Maya `New` Nov 2 -> `Active` Nov 3 09:00 (2d) -> `Active`+`Blocked` Nov 5 09:00 (3d) -> `Active` Nov 8 09:00 (1d) -> `Closed` Nov 9 09:00 | **Ours** | Planned -> Delivered (`Planned`) | `3.0 d` | `7d` cal (Nov 3–9), 50% build · 50% wait (`Blocked`) | Pass | None |
| 16 | Sub-72m build: Maya `New` Nov 2 -> `Active` Nov 3 09:00 (30m) -> `Closed` Nov 3 09:30 | **Ours** | Planned -> Delivered (`Planned`) | **`<0.1 day`** (never `0` / `-0.0`) | `1d` cal, 100% build | Pass | None |
| 17 | Item created or moved onto sprint & closed on day 1: Maya `Active` Nov 2 09:00 -> `Closed` Nov 2 15:00 | **Ours** | Not Planned, Not Added -> Delivered (**`Day 1`**) | `0.25 d` -> **`0.2 d`** (Python round-half-to-even) | `1d` cal, 100% build | Pass | None |
| 18 | Created-closed mid-sprint (never open): created directly as `Closed` assigned Maya on `S29` Nov 5 10:00 | **Ours** (closing assignee) | Not Planned, Not Added -> Delivered (**`Direct / post-sprint close`**) | **`None`** | Excluded (`first_ours_owned_active is None`) | Pass (if tracked) | `no_build_state` |
| 19 | Normal Sprint Planning (`count="stories"`): Story `Active` (Maya) Nov 2 09:00 + child Task `New` (Maya) Nov 2 09:00 -> Task `Active` Nov 3 09:00 -> `Closed` Nov 6 | **Ours** at `t0` & close (`open_kids` all `New` -> 0 fake `unassigned_build_us`) | **Planned** -> Delivered (`Planned`) | `3.0 d` | `4d` cal (Nov 3–6), 100% build | Pass | None |
| 20 | Indirect post-close reopen: Maya delivers Nov 5 (`Completed`) -> Rev 6 `Removed` Nov 6 -> Rev 7 `Active` Nov 7 | **Ours** | Planned -> Delivered (`Planned`) | Measured | Measured | **Returned** (`any(e.rev > ev.rev and not is_closed)`) | `reopened` |

### 7.2 Metamorphic regression tests (required in §8)

1. **Same-timestamp post-close parent reopen AND child append:**
   - (a) Append parent `rev n+1` at `t_eff == ev.t_eff` reopening on `S30` -> `closed_in(S29)`, `owned_delivered`, `build_us`, `time_split`, and `delivered` MUST NOT change; only `first-time pass` marks returned.
   - (b) On a never-active Story delivered at `ev.t_eff`, append a child revision at `t_eff == ev.t_eff` reassigning the child to `ext@c` -> `owned_delivered` MUST NOT change (`state_before(child, ev.t_eff)` isolates it).
2. **No-op revision invariance:** Insert a semantically identical revision (e.g., comment/description edit) at any timestamp -> ALL metrics, `No movement` stale days, `rest` main area, clocks, and notices MUST remain bit-for-bit identical.
3. **Child reparenting & unlinking:** Link an external child for `[t_a, t_b)` and unlink it between parent revisions -> unified grid `G` contains both `t_a` and `t_b`; unlinking immediately restores attribution.
4. **Protected-state QA/PO swap (prior identified build):** On any history where `our_build_us > 0` before entering a protected state, replace the assignee with `qa@c` on every subsequent `is_protected(r)` revision (including Proposed-category `Ready for QA` and Story child `In QA`) -> `owned_delivered`, `ours_open`, `build_us`, `carry`, `handed_off`, and `removed` MUST NOT change.
5. **Non-actionable notice isolation on answered carry:** Emit `external_handoff_away`, `roster_handoff`, or `no_build_state` alongside an answered carry-over row in `notes.md` -> `reconcile_notes()` MUST NOT raise `KeyError`, MUST NOT emit `↑` worsening, MUST NOT alter `Answered`, and MUST preserve manager `Reason`.
6. **Historical `--today` reproducibility:** Append future revisions (`t_eff >= obs_end`) to a cache and rerun with the older `--today` -> discovery, closed figures, running figures, quality, and `person` output MUST remain bit-for-bit identical.
7. **Type change after `t0` (undelivered vs. delivered):**
   - (a) Change an **undelivered** planned Story to a Task between `t0` and `t1` -> item stays in `planned` (frozen at `t0`) and moves to `removed`, preserving `|planned| == |delivered_planned| + |carry| + |handed_off| + |removed|`.
   - (b) Change an **already-delivered** planned Story to a Task after `ev.t_eff` (before `t1`) -> item MUST remain `delivered_planned` under §6.7.
8. **Zero-delivery staffed sprint:** Add a staffed sprint under the team's `iteration_root` containing only an external-built `In Review` ticket -> sprint stays in `team_sprints(obs_end)` and contributes its available PD to the throughput denominator.
9. **Monotonicity-before-filtering:** Feed a cache containing rev 1 at `12:00` and rev 2 at `11:00` and query at `obs_end = 11:30` -> rev 2's clamped `t_eff` is `12:00`, so neither rev 1 nor rev 2 leaks into `11:30`.
10. **Grid-refinement invariance:** Insert an arbitrary title-only revision at `lo + 1 us` inside any protected interval (including a 1-us deficit crossing) or unassigned-building interval -> `ours_at_tick(h, u)`, `ours_open`, `planned`, `carry`, `episode_start`, and `open_age` MUST remain bit-for-bit identical.
11. **Incomplete-cache, rogue-future revision & day-1 running calendar:** (a) Run `--offline` on Monday (Nov 23) with a Friday-noon cache (Nov 20 12:00Z) containing a rogue future-dated close (Tue Nov 24) on a sprint that ended Nov 13 -> `fetch_vis_bound` caps visibility at the recorded fetch precision (warning & excluding Tue Nov 24), so the Nov 13 sprint's carry, delivery, and first-time pass are unchanged; `settle_bound < t1` refuses to settle the Nov 20 sprint; and the Nov 23 running sprint (`now <= s0`) renders the explicit pre-sprint notice; (b) Run live with `--today == S.start` (`now == s0`, `day == 0`) -> day-0 running view is suppressed (no false `RED: No work`); on day 2 (`today == S.start + 1d`, `now > s0`) running view renders strictly with `t_eff < now`.

### Known open limitations and design disclosures

- **Open-vs-delivery credit-reclaim seam (Branch 1):** While an item is open in `Active`, `ours_open` follows the current active builder so operational WIP/Stuck alerts stop immediately if an external actor takes the ticket in `Active`. At delivery, however, Branch 1 prioritizes anti-credit-theft: if our engineer built the majority of the item and an external actor briefly held `Active` across a sprint boundary before closing it, `ours_open(h, t1)` is `False` while `owned_delivered(h, obs_end)` reclaims delivery credit (`True`). `external_handoff_ours` surfaces this reclaimed credit on `dm_` so the DM has full visibility.
- **Adversarial double-abuse:** If an external engineer sits in `Active` for 100 days, our engineer rescues it in `Active` for 10 days, AND the external engineer grabs it back in `Active` for 1 hour to close it, the external engineer is both `last_builder` and has more attributed build wall-clock time (`100d + 1h > 10d`), so it is not counted in `manager_`—**but** `external_handoff_away` immediately surfaces a non-actionable notice on `dm_` naming the handed-off item and our team's build time (e.g., `10.0 days`, without an engineer name) so the DM can challenge it directly.

---

## 8. Implementation and documentation summary (PR #21 + Option A)

Implemented in PR #21 and refined under Option A:

1. **Code changes (replay, metrics, config, render, setup, performance):**
   - [ledger/replay.py](../../../ledger/replay.py): integer-microsecond `t_eff` with monotonicity-first clamping, semantic-change filter, `first_delivered_event`, `state_before` / `state_at`, strict state precedence (`is_protected`, `is_building_state`, exact tag set).
   - [ledger/metrics.py](../../../ledger/metrics.py): single per-`(team, item)` unified interval grid `G` with derived `t_cross` boundaries and prefix totals (with Proposed-category non-test protected states excluded from Branch 2 accumulation); 4-way actor identity; `owned_delivered`, `ours_open`, `build_start`, `first_ours_owned_active`, `episode_start`; frozen-`t0` `planned` with 4-way partition (`delivered_planned`, `carry`, `handed_off`, `removed`), witness-backed `added`, exhaustive origins, and `late` on all deliveries; integer-microsecond `build_us` and Hamilton flow rounding with `Blocked` label; test-episode-attributed `first-time pass` (counting returns only on exit to Building or unprotected Proposed, allowing `On Hold`/`Waiting` pauses); rollover-safe `team_sprints(obs_end)` with case-insensitive `matches_iteration_root`, `same_iteration_root`, and deduped window PD; common lifetime clock for `rest` with time-weighted area; three person relations (including closed-sprint late deliveries in `participated_in_sprint`) + 8 explicit `worked_items` dispositions (including `reviewed`); dedicated non-actionable `notices` list (`external_handoff_*`, `roster_handoff`, `shared_roster`, `no_build_state`, `proposed_with_active_kids`, `reopened`) without a `person` field and with `[s0, ev.t_eff)` transfer gating on delivered-by-others notices.
   - [ledger/config.py](../../../ledger/config.py): optional per-team `iteration_root` with expanded period container stripping and case-insensitive `matches_iteration_root`; keep `reconcile_notes()` strictly on actionable `kinds` (ignoring `notices`), preserving legacy `never_active` compatibility.
   - [ledger/ado.py](../../../ledger/ado.py): stamp microsecond `fetched` at the **start** of `ado.fetch()`; expand children (`[System.Parent] IN (ids)`) for `query | assigned_ever | bug_parents` in one pass (idempotent, no recursive grandchild creep); run unlisted-Bug parent revision expansion before computing `types`/`categories` so `check_rows` knows the parent's `WorkItemType`.
   - [ledger/render.py](../../../ledger/render.py): raw-HTML `&lt;0.1 <small>day</small>` in `_fig` + plain-text `"<0.1"` / `"<0.1 day"` in `_trend_table` and `_arrow` (single-escaped at HTML boundary, no double-escaping) + explicit numeric display buckets in `_arrow()` + `_decimal` `-0.0` normalization; build coverage label `(m of n measured)`; exhaustive 5-way origin labels (`Planned`, `Pre-sprint`, `Day 1`, `Added`, `Direct / post-sprint close`) + Scope line showing `−|handed_off| handed off` when non-empty alongside `−|removed| removed mid-sprint` and `+K other unplanned delivered`; `Lifetime cycle median` / `Lifetime P85` labels in `_dm_team` (both rows reading lifetime stats); dedicated `dm_` notices section; multi-team cross-team deduplication footnote; accurate 8-disposition CLI `worked on:` output; updated `Late` and `Planned` footnotes; enforce `t1 <= settle_bound` in `run_person`.
   - [ledger/setup.py](../../../ledger/setup.py): infer and print `iteration_root` (container-stripped) per team during `init`; propose Proposed-category test states (e.g., `Ready for QA`) while excluding code-review waiting states (`review`) from `test_states`; document broad assignment discovery in `count_stats`.
   - [tests/test_size.py](../../../tests/test_size.py): maintain size cap alongside a large multi-child Story performance benchmark.
2. **Living visual documentation:**
   - `docs/metrics.md` with a Plain-English DM Guide at the top, consolidating §§4–6 (`Input + Rules = Outcome`) and embedding `docs/diagrams/*.drawio.png`, linked from `README.md`.
   - Updated `docs/design-v3.md`, `README.md`, `AGENTS.md`, and `skills/delivery-report/SKILL.md`.
3. **Tests:**
   - Full unit tests covering all scenario rows in §7.1, all metamorphic regression tests in §7.2, Option A edge cases (C1–C4, `On Hold`/`Waiting` test exit, `reviewed` disposition, `fetched`-at-start, one-pass child expansion), and explicit assertions for all 7 invariants in §6.
   - Verify `pre-commit run --all-files --hook-stage pre-push` (`ruff check`, `ruff format`, `mypy`, `unittest`).
