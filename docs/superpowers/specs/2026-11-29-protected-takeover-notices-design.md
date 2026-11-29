# Protected-State Takeover Hygiene Notices Specification

Status: accepted v4 (2026-11-29) — signed off by Codex Astra 6.2 (high); implemented.

## 1. Problem & Motivation

In mixed-vendor Azure DevOps boards, a real failure mode occurs when an external engineer sits on a work item for weeks (accumulating external `Active` or protected history), and one of the DM's engineers later takes over the item while it is in a protected state (such as `In Review`), spends multiple days completing it, **forgets to move it back to an active building state (`Active`)**, and closes it directly (`In Review -> Closed`).

Under Delivery Ledger's ownership rules (`docs/superpowers/specs/2026-11-28-ownership-boundary-design.md`):

- Because no building-state time is attributed to our team (`our_build_us == 0`), `owned_delivered` is `False` (delivery is not counted for our team).
- This ownership rule **must stay strict**: from ADO history alone, `Active (EXT 60d) -> In Review (Ours 5d) -> Closed` is indistinguishable from a code review or QA sign-off on an external ticket. Automatically crediting protected-state closes would re-open blame-dumping and credit-theft bugs.
- Manual per-item overrides (`claim_items` / synthetic board corrections) are **explicitly rejected**: `manager_` figures must remain reproducible from the customer's own Azure DevOps board history.

However, the current tool has **two operational blind spots** for this failure mode:

1. **Silent at sprint end:** Because `our_build_us == 0` and the item was typically unplanned, neither `no_build_state` nor `external_handoff_away` fires on `dm_`. In CLI output, `worked on:` prints `(reviewed)`, giving the DM no signal that the item sat with our team in a protected state before close.
2. **No early warning while still open:** Once an item is closed, `first_delivered_event` is locked (reopening and re-closing does not move it). The only window where a DM can check whether the board reflects actual work before close is **while the item is still open during the running sprint**.

## 2. Goals & Non-Goals

### Goals
1. **Closed-sprint notice (`closed_without_credit`):** Surface on `dm_` any uncredited delivered item closed on or after sprint start (`ev.t_eff >= s0`) on `S.path` after at least 24 hours (`_DAY_US`) of continuous team-level protected participation ending at close, with `our_build_us == 0`, not owned by another roster team, and without a closing-revision reassignment to an outsider.
2. **Running-sprint early warning (`protected_without_build`):** Surface on `dm_` any open, not-yet-delivered item on the running sprint with at least 24 hours (`_DAY_US`) of continuous team-level protected participation ending at `now_us`, with `our_build_us == 0` and owned by neither our team nor another roster team.
3. **CLI visibility (private, prefix-parseable, no figures, works without a closed result):**
   - Closed sprint `worked on:`: preserve all existing sprint-end dispositions (`delivered`, `reopened (in progress)`, `in progress`, `cut`, `reopened (closed)`, `delivered (other sprint)`, `handed off`) and emit **`closed (not counted)`** in place of `reviewed` when the item matches `closed_without_credit`.
   - All-teams CLI `TEAM notice:` lines: emit a duration-free, title-free, state-name-free informational `TEAM notice: #ID - <message>` line for both `closed_without_credit` and `protected_without_build` from the all-teams loop so agents can inform the DM without opening HTML, without quoting figures, without raw titles, and even when a team has no closed sprint or when an existing disposition (`in progress`, `reopened (in progress)`, `cut`) masks a closed notice.
4. **Zero noise on quick reviews and peer-team items:** Filter out `< 24h` protected participation, items owned by another roster team (`BETA`), and items reassigned away to a non-team actor on the closing revision.

### Non-Goals
- **No changes** to ownership (`ours_open`, `owned_delivered`), `manager_` figures, Scope, RAG status, build time, flow, first-time pass, or `bin/ledger person` calculations.
- **No changes** to `notes.md` schema or `reconcile_notes()` — both new kinds live strictly in the non-actionable `notices` channel and never enter `Actions`, `Resolved`, or worsening (`↑`) checks.
- **No engineer names or emails** in notice text, badges, or CLI notice lines (including sanitizing any custom board state name that contains a roster name or email).
- **No new config knobs** unless QA-heavy teams later demonstrate a concrete need.

## 3. Shared Primitives & Definitions

### 3.1 Minimum Duration Threshold
Reuse the existing `_DAY_US = 86_400_000_000` constant in `ledger/metrics.py` (`24h` in UTC microseconds). Exact integer comparison `>= _DAY_US`, avoiding floating-point drift. Formatted `dm_` durations reuse `_fmt_build_days(duration_us)` (e.g., `"1 day"`, `"2.0 days"`, `"5.0 days"`).

### 3.2 Continuous Team-Level Trailing Protected Participation: `_trailing_our_prot_us(h, boundary_us) -> int`
Given item `h` and exclusive upper bound `boundary_us` (`<= self.obs_end`), compute the exact wall-clock microseconds of the **continuous trailing run of team-level protected participation** ending at tick `boundary_us - 1`:

1. Let `g = self.grid(h)`. If `not g.ivs or boundary_us <= g.pts[0] or boundary_us > g.pts[-1]`, return `0`.
2. Probe the interval containing tick `boundary_us - 1`: `idx = bisect_right(g.pts, boundary_us - 1) - 1`.
3. If `g.ivs[idx].is_closed` or not `g.ivs[idx].person_p_emails`: return `0`.
4. Let `start = g.ivs[idx].lo` and walk backward `j = idx - 1, idx - 2, ...` while `j >= 0`, `not g.ivs[j].is_closed`, and `bool(g.ivs[j].person_p_emails)`, updating `start = g.ivs[j].lo`.
5. Return `boundary_us - start` (exact telescoping sum across adjacent intervals where `g.ivs[j].hi == g.ivs[j + 1].lo`).

**Semantics & invariants (exact):**
- **What `person_p_emails` captures (from `_Team.grid()` protected-participation attribution):**
  - Standalone `New + Blocked` (Proposed-category non-test protected state with no open active or test children) — as well as a `New + Blocked` parent whose only open child is also a `New + Blocked` non-test child — fails the `_Team.grid()` C1 guard, does **not** populate `person_p_emails`, and therefore never triggers either notice.
  - Under a parent Story, two child-involved cases **do** populate `person_p_emails` in `grid()`: (a) a protected parent (including `New + Blocked`) with at least one open active or test child (so `qual` is evaluated, capturing our open `Active` or protected child task), and (b) an `Active` parent with no open building children and our open protected child task (including a `New + Blocked` child task). Both cases are intentionally kept as qualifying protected participation (they represent active/blocked sprint work under a parent Story, not standalone backlog triage).
- **Continuous team-level run, not single state/person:** Uninterrupted protected participation may span multiple team engineers, multiple child tasks, or consecutive protected states (such as `In Review -> In QA`). The duration is the total continuous protected participation ending at `boundary_us`; the state phrase reports only the **last observed positive-duration state** at `boundary_us - 1`.
- **Last positive-duration state vs. same-timestamp intermediate revisions:** Probing `boundary_us - 1` inspects the last positive-duration grid interval strictly before `boundary_us`. If two revisions share the exact timestamp `ev.t_eff` (e.g., `In Review` for 5 days, then zero-duration `Active` at `ev.t_eff`, then `Closed` at `ev.t_eff`), `ev.t_eff - 1` lands in the 5-day `In Review` interval (zero-duration `Active` adds `0` μs of `our_build_us`). This is intentional and deterministic.
- **Grid-refinement / no-op invariance:** Inserting arbitrary no-op revisions splits intervals into adjacent sub-intervals with identical `person_p_emails` and `is_closed`, producing the exact same integer microsecond sum.

### 3.3 Participation Source & Privacy-Safe Tag-Aware State Phrase: `_protected_source_and_phrase(h, boundary_us) -> tuple[Literal["parent", "child"], str]`
Given item `h` at `boundary_us` (when `_trailing_our_prot_us` returned `>= _DAY_US`), early-return `("parent", "a protected state")` if `r = h.state_before(boundary_us, self.obs_end)` is `None`; otherwise inspect `r` and `open_kids = [kr for _, kr in self.kids_before(h, boundary_us) if not is_closed(kr)]` using `w, ho, te = self._wait_set, self._hold_set, self._test_set`:

Define a privacy-safe, tag-aware state label helper `_state_label(row, *, active_fallback: bool = False)`:
1. **Named/Blocked classification & privacy/blank sanitization:** Compute `named = raw in self._wait_set or raw in self._hold_set or raw in self._test_set` and `blocked = not named and "blocked" in norm_tags(row)` (using `norm_tags(row)` from `ledger/replay.py`). Check whether `raw = row["state"] or ""` mentions any roster member's email (`self.all_roster_emails`, case-insensitive substring) or name (word-bounded case-insensitive match `(?<!\w)term(?!\w)` across `self.people`, matching `run_report()` manager name scan in `ledger/render.py`), or is blank/whitespace (`not raw.strip()`).
   - If leaked or blank/whitespace: use fallback `"an active state"` if `active_fallback and not (named or blocked)` else `"a protected state"`.
   - Otherwise keep `safe = raw`.
2. **Tag-aware suffix:** Return `f"{safe} (Blocked)" if blocked else safe` (ensuring blank/sanitized `Blocked`-tagged rows render cleanly as `"a protected state (Blocked)"` without malformed double spaces).

Determine the exact **source of protected participation** (matching `_Team.grid()` protected-participation branches):

1. **Case `"parent"` (direct parent protected participation):**
   `is_protected(r, w, ho, te)` AND `qual = [kr for kr in open_kids if is_protected(kr, w, ho, te) or is_active(kr)]` is **empty** (so `prot_emails` in `grid()` came directly from `r["assigned"]`).
   - Phrase: `_state_label(r)` (e.g., `"In Review"`, `"Active (Blocked)"`, or `"a protected state"` if sanitized).
2. **Case `"child"` (child-sourced protected participation):**
   - Subcase 2a (protected parent with qualifying open children `qual`): `is_protected(r, w, ho, te)` and `qual` is non-empty (so `prot_emails` came from `qual`, which may contain our `Active` or protected child tasks under a protected parent such as a PO-assigned `In Review` Story).
     - Collect `labels = {self._state_label(kr, active_fallback=True) for kr in qual if _norm_email(kr["assigned"]) in self.emails}`.
     - Phrase: `f"{_state_label(r)} (child: {next(iter(labels))})"` if `len(labels) == 1` else `f"{_state_label(r)} (child tasks)"`.
   - Subcase 2b (building parent with protected open children and no building children): `is_building_state(r, w, ho, te)` and `open_kids` contains our protected child tasks (and no open building children exist).
     - Collect `labels = {self._state_label(kr) for kr in open_kids if is_protected(kr, w, ho, te) and _norm_email(kr["assigned"]) in self.emails}`.
     - Phrase: `f"{next(iter(labels))} (child task)"` if `len(labels) == 1` else `"a protected child state"`.

*(Note: `_state_label` ensures a child protected solely by its `Blocked` tag renders as `"Active (Blocked) (child task)"` rather than `"Active (child task)"`, handles blank/whitespace state strings cleanly, and guarantees no roster name or email can leak via a custom board state name on either parent or child.)*

## 4. Closed-Sprint Notice: `closed_without_credit`

### 4.1 Trigger Conditions
Inside `_Team.notices_for_sprint(sprint, f, open_credited)`, for every item `i in sorted(self.hist)` with `i not in deliv_set`:

Let `ev = h.first_delivered_event(self.obs_end)`. Fire `closed_without_credit` iff **all 5 conditions** hold:

1. **Closed on or after sprint start on `S.path`, counted at close:**
   `ev is not None and ev.t_eff >= s0 and ev.row["iteration"] == path and self.is_counted_at_event(h, ev)`.
   *(Hoisted once as `deliv_ev` matching the `notices_for_sprint()` delivered-handoff gate, not `deliv_set`: pre-sprint closes with `ev.t_eff < s0` on `S.path` are intentionally excluded from `closed_without_credit`, late closes `[t1, obs_end)` on `S.path` are included, and invisible events at `ev.t_eff >= obs_end` are excluded.)*
2. **Not credited to our team & zero building-state time attributed to our team:**
   `not self.owned_delivered(h)` and `self.totals(h, ev.t_eff).our_build_us == 0`.
3. **Continuous trailing team protected participation `>= _DAY_US` ending at `ev.t_eff`:**
   `prot_us = self._trailing_our_prot_us(h, ev.t_eff)` satisfies `prot_us >= _DAY_US` (checked before peer-team grid instantiation inside `_Team.protected_takeover_text()` so untouched external items short-circuit in `O(log K)`).
4. **Not owned by another roster team:**
   `not any(self.peer(o).owned_delivered(h) for o in self._other_teams)`.
   *(Noise-suppression criterion is peer-team **ownership**, even if that peer team uses a different counting level and does not count this item type on its own `manager_` card.)*
5. **Closing assignment consistency (by participation source and revision):**
   Let `source, state_phrase = self._protected_source_and_phrase(h, ev.t_eff)` (tick-based at `ev.t_eff`), and `ev_email = _norm_email(ev.row["assigned"])`:
   - If `source == "parent"`: require `ev_email == "" or ev_email in self.emails`. *(Accepts unchanged/our closing assignment or cleared `AssignedTo` on close; rejects reassignment to a non-team actor on the closing revision.)*
   - If `source == "child"`: compare `ev_email` against the **immediately preceding parent revision** `prev_rev = _prev_parent_row(h, ev.rev)` (`prev_rev_email = _norm_email(prev_rev["assigned"]) if prev_rev is not None else ""`), requiring `ev_email == "" or ev_email in self.emails or ev_email == prev_rev_email`. *(Using `_prev_parent_row(h, ev.rev)` instead of `state_before(ev.t_eff)` correctly detects whether the closing revision itself changed the parent assignee even when an intermediate revision shares timestamp `ev.t_eff`: PO-A -> PO-B -> Close(PO-B) at `ev.t_eff` is unchanged and accepted, whereas PO-A -> PO-B -> Close(PO-A) or PO-A -> Close(PO-B) is rejected as a closing reassignment.)*

**Coexistence with planned handoff notices:**
`closed_without_credit` is evaluated **independently** of the existing `emit_handoff` branch (it uses a distinct `NoticeKind`). If a planned item was built externally and later closed after `>= 24h` of our team's continuous protected participation, both `external_handoff_away` and `closed_without_credit` may coexist cleanly on `dm_` without deduplication conflict.

### 4.2 Notice Text & Badge (`dm_` HTML)
- **`NoticeKind`:** `"closed_without_credit"`
- **`_NOTICE_BADGES` label (`ledger/render.py`):** `"Closed without credit"`
- **Evidence-based text (no claim about who clicked Close, no invented earlier builder):**
  ```python
  f"#{i} was closed with no building-state time attributed to {self.team} after {_fmt_build_days(prot_us)} "
  f"of continuous protected participation (last observed state: {state_phrase}); "
  f"delivery was not counted for {self.team}."
  ```
- **Data contract:** Stored via `_notice("closed_without_credit", i, sprint, text)` — no `"person"` field, never enters `rows` or `reconcile_notes()`.

### 4.3 `team_sprint()` Computation Order, Inlined `obs_end`-Bounded Title Fallback, and `worked_items` Disposition
1. **Compute closed notices once before building `worked_items`:**
   In `team_sprint()`, compute `notices = t.notices_for_sprint(sprint, f, open_credited)` **before** constructing `worked_items` (reusing `notices` in the return dict rather than computing it twice). Let `closed_no_credit_ids = {n["id"] for n in notices if n["kind"] == "closed_without_credit"}`.
2. **Inlined truthy `obs_end`-bounded title fallback (no `>= t.obs_end` leak):**
   - For `delivered_items`, reuse the already-fetched `ev` directly: `ev.row["title"] or ""` (preserving manager Delivered items titles verbatim when renamed between `t1` and credited late close).
   - For `worked_items`, reuse the already-fetched `row1` and `ev` with a **truthy** `obs_end`-bounded fallback chain so blank/`None` titles at `t1` fall through cleanly to later `obs_end`-visible non-empty titles without ever falling back to `h.title` (which can leak revisions `>= t.obs_end`):
     - `ev.row["title"]` if `i in deliv_set and ev is not None`,
     - `or row1["title"]` if `row1 is not None`,
     - `or ev.row["title"]` if `ev is not None`,
     - `or lv["title"]` if `lv := h.state_before(t.obs_end, t.obs_end)` is not `None`,
     - `or ""`.
3. **Preserve existing sprint-end dispositions in `worked_items`:**
   Include `closed_no_credit_ids` in the `worked_items` ID union (`{i for p in persons for i in p["items"]} | deliv_set | closed_no_credit_ids`) so late-only uncredited closes appear in `worked_items`.
   Keep the existing disposition ladder intact (`delivered`, `reopened (in progress)`, `in progress`, `cut`, `reopened (closed)`, `delivered (other sprint)`, `handed off`) and add **`closed (not counted)`** only in the final non-owned fallback slot (replacing `reviewed` when `i in closed_no_credit_ids`):
   ```python
   elif i in closed_no_credit_ids:
       disp = "closed (not counted)"
   else:
       disp = "reviewed"
   ```
   *(If an item was genuinely `in progress`, `reopened (in progress)`, or `cut` at `t1` and also triggered `closed_without_credit`, its sprint-end disposition is preserved without erasure, and the separate CLI `TEAM notice:` line still surfaces the uncredited close to the DM.)*

## 5. Running-Sprint Early Warning: `protected_without_build`

### 5.1 Trigger Conditions
Inside `_running(t, sprint, ...)` (which executes **only** when `running is not None` and `running_active`, i.e., `now_us > s0`, where `now_us = min(day_start(today, tz), settle_bound)` — never on day 0 or `--sprint` past-sprint reports):

For every item `i in sorted(t.hist)` with `row = h.state_before(now_us, now_us)` where `row is not None and not is_closed(row)` — evaluated **before** the `if not (t.is_counted_at(h, now_us) and t.ours_open(h, now_us)): continue` skip, and **without** adding the item to `opened` or `signals`:

Fire `protected_without_build` iff **all 6 conditions** hold:

1. **On the running sprint & counted at `now_us`:**
   `row["iteration"] == sprint["path"]` and `t.is_counted_at(h, now_us)`.
2. **Not owned by our team & zero building-state time attributed to our team:**
   `not t.ours_open(h, now_us)` and `t.totals(h, now_us).our_build_us == 0`.
3. **Not already delivered earlier:**
   `h.first_delivered_event(now_us) is None`. *(Once an item has already delivered earlier, moving it to `Active` cannot alter `first_delivered_event`.)*
4. **Continuous trailing team protected participation `>= _DAY_US` ending at `now_us`:**
   `prot_us = t._trailing_our_prot_us(h, now_us)` satisfies `prot_us >= _DAY_US` (evaluated inside `t.protected_takeover_text(h, now_us)` before peer-team grid instantiation).
5. **Not owned by another roster team:**
   `not any(t.peer(o).ours_open(h, now_us) for o in t._other_teams)`.
   *(Same ownership-based noise suppression rule as closed notices, regardless of the peer team's counting level.)*
6. **Non-actionable notice isolation:**
   Appended to `running_notices` via `_notice("protected_without_build", i, sprint, text)` and merged into `team_actions()["notices"]` with existing `(sprint_path, id, kind)` deduplication — never enters `rows` or `reconcile_notes()`.

### 5.2 Notice Text & Badge (`dm_` HTML)
- **`NoticeKind`:** `"protected_without_build"`
- **`_NOTICE_BADGES` label (`ledger/render.py`):** `"No team build time"` *(factually accurate even when an `Active` parent or `Active` child is involved under a Story)*
- **Evidence-based text (uses `t.team`, no promise of credit, describes snapshot):**
  ```python
  f"#{i} has {_fmt_build_days(prot_us)} of continuous protected participation "
  f"(last observed state: {state_phrase}) with no building-state time attributed to {t.team}; "
  "check whether the board state reflects actual work."
  ```

## 6. CLI Informational Notice Channel (`TEAM notice:`)

To make both notices reach the DM in agent conversations (agents never open HTML files) while remaining private, prefix-parseable, duration-free (respecting `AGENTS.md`'s *"Never compute, round or restate a figure. Never quote numbers from the reports."*), and usable even when a team has no closed sprint:

- In `run_report()` (`ledger/render.py`), iterate over **all teams** (`for t in sorted(teams, key=lambda t: t["team"]):`) — **not** the closed-only `worked on:` loop — and for every notice `n` in `t["actions"]["notices"]` whose `n["kind"]` is `"closed_without_credit"` or `"protected_without_build"`:
  - Print a single-ID, title-free, duration-free, state-name-free line:
    - For `"closed_without_credit"`:
      ```text
      TEAM notice: #ID - closed with no building-state time attributed to TEAM after continuous protected participation; delivery was not counted for TEAM.
      ```
    - For `"protected_without_build"`:
      ```text
      TEAM notice: #ID - continuous protected participation with no building-state time attributed to TEAM; check whether the board state reflects actual work.
      ```
- **CLI parsing scope:** `TEAM notice: #ID - ...` lines themselves contain no raw title, no duration figure, no custom state name, and no duplicated `#ID`. Because `TEAM worked on:` lines continue printing ticket titles (which can contain arbitrary text including `" action: "`), CLI record classification must match the known-team record prefix (`f"{team} action: "`, `f"{team} notice: "`, `f"{team} worked on: "`) rather than searching for `" action: "` anywhere in a line.
- **Agent instructions (`AGENTS.md` and `skills/delivery-report/SKILL.md`):**
  - Update the CLI `worked on:` list to 9 dispositions (adding `closed (not counted)`, excluded from `## Summary` highlights alongside `handed off`, `cut`, `reopened (closed)`, `delivered (other sprint)`, and `reviewed`).
  - Document `TEAM notice: #ID - ...` lines as **informational notices**: show them to the DM when asking *"Anything to add for team T this sprint?"*; **never** write them into `notes.md`, **never** treat them as `TEAM action:` prompts (no Answer cell), **never** add them automatically to `## Summary` (and if an item appears as `in progress` / `reopened (in progress)` alongside a `closed_without_credit` notice, confirm with the DM before including it in `## Summary`), and **never** edit ADO on the DM's behalf. If an independently actionable `TEAM action:` row exists for the same `#ID`, still ask the DM the normal action prompt.

## 7. Invariants, Determinism, & Regression Criteria

1. **Deterministic notice & CLI data:** For fixed cache inputs, config, roster, **report date (`today`)**, bounds (`obs_end`, `settle_bound`, `now_us = min(day_start(today, tz), settle_bound)`), **selected sprint, and report mode (`--sprint` vs default running-enabled)**, notice dicts (`team_sprint()["notices"]`, `team_actions()["notices"]`), `worked_items`, and CLI `TEAM notice:` lines are completely deterministic. *(Note: `today` independently determines which running sprint is active in `run_report()`'s running-sprint selector in `ledger/render.py` even when `now_us` is clamped by an older `settle_bound`. HTML files still include the current generation timestamp by design.)*
2. **Unchanged metrics & notes isolation:** Adding these notices leaves all `manager_` metrics, `person` metrics, `actions["rows"]`, and `notes.md` Answer/Answered baselines unchanged. *(Note: an item that triggers an informational notice may still independently have an actionable row if another rule applies to it — e.g., an item in `planned` that was handed off — and that actionable row behaves identically to before.)*
3. **Existing Scenarios 5 & 6 (`ScenarioMatrixTests` in `tests/test_ownership_boundary.py`):**
   - Both existing fixtures place `MAYA` in `In Review` for **exactly 1.0 day (`_DAY_US`)** right before `Closed` with zero team build time (`our_build_us == 0`).
   - Update both tests explicitly:
     - **Scenario 5:** preserve `owned_delivered == False`, `(planned, added, removed, delivered) == ([], [], [], [])`, `carry == []`, `res["build"]["median"] is None`, `res["flow"] is None`; update `[(n["id"], n["kind"]) for n in res["notices"]]` to `[(1, "closed_without_credit")]`, and `worked_items` to `[(1, "closed (not counted)")]`.
     - **Scenario 6:** preserve `owned_delivered == False`, `delivered == []`, `planned == []`; update `[(n["id"], n["kind"]) for n in res["notices"]]` to `[(1, "closed_without_credit")]`.
   - Keep explicit `< 1 day` negative tests verifying that `24h - 1 μs` (`_DAY_US - 1`) still produces `notices == []` and `worked_items == [(1, "reviewed")]`.
4. **Known accepted noise (documented in `docs/metrics.md`):**
   - A Friday afternoon review closed Monday morning (~3 wall-clock days) passes the 24-hour threshold.
   - Supplied QA engineers holding externally built tickets in `In QA` for `>= 24h` before closing appear in the folded `Board hygiene & handoff notices` panel (accurate wording, non-actionable).

## 8. Size Budget & Files to Modify

- Baseline `ledger/**/*.py` size on `main`: **6,411 / 6,600 lines** (189 lines headroom).
- Final `ledger/**/*.py` size after implementation & review refactor: **6,549 / 6,600 lines** (+138 net lines across `ledger/metrics.py` and `ledger/render.py`, 51 lines headroom under the cap).
- Files:
  - `ledger/metrics.py`: `NoticeKind` +2 literals, `_Team._state_label()`, `_Team._trailing_our_prot_us()`, `_Team._protected_source_and_phrase()`, unified `_Team.protected_takeover_text()`, hoisted `deliv_ev` & `closed_without_credit` in `notices_for_sprint()`, compute `notices` once before `worked_items`, inlined truthy `obs_end`-bounded title fallback, `closed (not counted)` in `worked_items`, `protected_without_build` in `_running()`.
  - `ledger/render.py`: typed `_NOTICE_BADGES: dict[NoticeKind, str]` +2 entries (`"Closed without credit"`, `"No team build time"`), `_CLI_NOTICE_TEXT: dict[NoticeKind, str]` dict-driven all-teams `TEAM notice:` CLI output, updated DM HTML footnote.
  - `docs/metrics.md`, `docs/design-v3.md`, `AGENTS.md`, `skills/delivery-report/SKILL.md`.
  - `tests/test_ownership_boundary.py` (update Scenarios 5 & 6 + comprehensive T1–T7 test suite).

## 9. Test Matrix

1. **T1 (Closed primary & Branch 2):**
   - Branch 1: `EXT` Active 60d → `MAYA` `In Review` 5d → `Closed` (`MAYA`): `owned_delivered == False`, `closed_without_credit` fires with `"5.0 days"` and `"last observed state: In Review"`, `worked_items` is `"closed (not counted)"`, CLI prints duration-free `ALFA notice: #1 - ...`, `manager_` & `notes.md` unchanged.
   - Branch 2 (zero build): `EXT` `In Review` 60d → `MAYA` `In Review` 5d → `Closed` (`MAYA`) and unassigned protected 60d → `MAYA` `In Review` 5d → `Closed` (`MAYA`): fires with evidence-based wording (never claims "earlier builder").
   - Pre-sprint close (`ev.t_eff < s0` on `S.path`) → excluded from `closed_without_credit`.
2. **T2 (Exact threshold & continuous-run invariance):**
   - `24h - 1 μs` (`_DAY_US - 1`) → does NOT fire, CLI stays `"reviewed"`.
   - Exactly `24h` (`_DAY_US`) → fires with `"1 day"`.
   - Uninterrupted run spanning assignee change (`MAYA -> ADA`) and state change (`In Review -> In QA`) → sums full run, reports `last observed state: In QA`.
   - No-op revision inserted inside the run → identical notice & duration.
   - Same-timestamp `In Review (5d) -> Active (at ev.t_eff) -> Closed (at ev.t_eff)` → still fires with `"last observed state: In Review"`.
   - Earlier 2-day `In Review` by `MAYA`, then `EXT` Active 5d, then `MAYA` 1h `In Review` → `Closed` → trailing run is 1h (`< _DAY_US`) → does NOT fire.
   - `MAYA` `In Review` 5d → `EXT` `Active` 1h → `Closed` (`MAYA`) → not closed from protected state → does NOT fire.
3. **T3 (Story children, `Blocked` tag, privacy sanitization, and revision-based closing assignment):**
   - **Seeded positive Story cases** (each seeded with an earlier external `Active` build so `owned_delivered == False` / `ours_open == False`):
     - PO-assigned `In Review` Story with our `Active` child Task (2d), closed with unchanged PO on parent → **fires** (`"In Review (child: Active)"`) for both running & closed.
     - Same-timestamp parent revision check (both directions): (a) PO-A before `ev.t_eff`, intermediate rev assigns PO-B at `ev.t_eff`, Close retains PO-B at `ev.t_eff` → **unchanged closing revision, fires**; (b) PO-A before `ev.t_eff`, Close reassigns parent to PO-B → **closing reassignment, does NOT fire**; (c) PO-A before `ev.t_eff`, intermediate rev assigns PO-B at `ev.t_eff`, Close reassigns back to PO-A at `ev.t_eff` → **closing reassignment, does NOT fire**.
     - `Active` Story with our `Active + Blocked` child Task (2d), closed with unchanged PO → **fires** with `"Active (Blocked) (child task)"`; if parent is newly reassigned to a different outsider on closing click → **does NOT fire**.
     - `New + Blocked` Story with our `Active` child Task (2d) → **fires**; `Active` Story with our `New + Blocked` child Task (2d) → **fires**.
   - **Negative Story / child controls:**
     - Unseeded PO-assigned `In Review` Story with *only* our `Active` child Task (2d) (zero external build/protected history) → `owned_delivered == True`, emits `no_build_state` (NOT `closed_without_credit` / `protected_without_build`).
     - `Active` Story with our `In Review` child Task AND an active external building sibling Task → `person_p_emails` is empty → does NOT fire.
     - Last protected child closes **just before** parent close (`t_child < ev.t_eff`) → **does NOT fire**; last protected child closes **at** parent close (`t_child == ev.t_eff`) → **fires**.
     - Standalone `New + Blocked` and `New + Blocked` Story with only a `New + Blocked` non-test child → does NOT fire.
   - **Flat item closing assignment:** clearing `AssignedTo` (`""`) on close → fires; reassigning to `EXT` → does NOT fire.
   - **State-name privacy sanitization:** custom state name containing a roster name or email (e.g., `"Waiting for Maya Brook"` / `"Review maya@v"`) on both parent and child → sanitized to `"a protected state"` in `dm_` notice text (no name/email leaked).
4. **T4 (Late closes, reopens, cuts, & `title_at` `obs_end` isolation):**
   - `ev.t_eff == t1` (exact late boundary) → fires & appears in `worked_items`.
   - `ev.t_eff == obs_end` (invisible) → does NOT fire.
   - Credited late delivery renamed between `t1` and `ev.t_eff` → `delivered_items` and `worked_items` preserve `ev.row["title"]` (unchanged behavior).
   - Uncredited late-only item with a later invisible title revision (`>= obs_end`) → `worked_items` uses visible `ev.row["title"]`, never future `h.title`.
   - Item owned in `New` at `t1`, built externally after `t1`, then held by `MAYA` in `In Review` 2d and closed late on `S.path` → `worked_items` preserves `"in progress"`, AND `TEAM notice:` still surfaces the closed notice.
   - Uncredited close followed by owned reopen before `t1` → `worked_items` preserves `"reopened (in progress)"`, AND `TEAM notice:` still surfaces the closed notice.
   - Item `Removed` (`cut`) at `t1`, later held by `MAYA` in `In Review` 2d and delivered (`first_delivered_event`) on `S.path` → `worked_items` preserves `"cut"` **and** `closed_without_credit` + CLI `TEAM notice:` still fire.
5. **T5 (Peer suppression & planned dual-notice coexistence):**
   - Peer team `BETA` (same counting level AND mixed counting level: task-counting `BETA` owning an ALFA-counted Story) → suppressed for both closed and running.
   - Planned item (`New` `MAYA` at `t0`) → `EXT` `Active` 2d → `MAYA` `In Review` 2d → `Closed` (`MAYA`) → **both** `external_handoff_away` and `closed_without_credit` coexist on `dm_`.
6. **T6 (Running early warning, stale cache both sides, CLI all-teams loop, & privacy):**
   - Running sprint (`now_us > s0`), `EXT` Active 10d → `MAYA` `In Review` 2d (open) → `protected_without_build` fires in `dm_` HTML (`No team build time` chip) and CLI prints duration-free, title-free `ALFA notice: #ID - ...`; does NOT enter `opened`, `rows`, or `notes.md`.
   - Moving to `Active` (positive duration) clears `protected_without_build`.
   - **Stale offline cache (both sides):** clamped `now_us = min(day_start(today, tz), settle_bound)` **fires** when the 24h threshold was already reached by `now_us` (with `now_us > s0`), and **does NOT fire** when the threshold would only be reached past `now_us` (or when `now_us <= s0`).
   - Day 0 (`now_us == s0`), named `--sprint`, and already-delivered reopened item (`first_delivered_event(now_us) is not None`) → does NOT fire.
   - Team missing its closed sprint alongside a reportable team still prints running `TEAM notice:` from the all-teams loop.
   - Complete CLI output test with a ticket title containing `" action: "` and an engineer name (`"Maya Brook action: foo"`) plus an independent actionable row on the same `#ID`: `TEAM notice:` contains neither title nor name; `TEAM worked on:` is not classified as an action by known-team prefix (`f"{team} action: "`); and the genuine `TEAM action:` row is still recognized.
