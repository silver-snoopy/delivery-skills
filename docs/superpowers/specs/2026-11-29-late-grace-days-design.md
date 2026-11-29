# Late grace window (`late_grace_days`): design

Status: reviewed with Astra (`gpt-6.2-astra`) and settled (2026-11-29).

## 1. Intent

Today `manager_.html` marks any delivered work item closed at or after sprint end `t1` (end of the sprint's last calendar day in the configured `timezone`) with an amber `Late` chip and includes it in the `Delivered items (N, K late)` count.

Live-data feedback showed a recurring false-positive pattern: when a sprint ends on Friday, items finished before the weekend are routinely moved to `Done`/`Closed` on Monday morning (e.g. during sprint review or standup). Marking those Monday closes `Late` creates noise on executive reports.

Adding an opt-in `late_grace_days` setting (global and overridable per team) extends only the `Late` cutoff by `N` working days (Monday–Friday) after the sprint end date, while keeping default `0` 100% backwards-compatible for existing users and tests.

## 2. Goals, non-goals, anti-goals

- **Goals:**
  - Add top-level `late_grace_days` (default `0`) and per-team override `teams.<TEAM>.late_grace_days` in `config.json`, matching the case-insensitive inheritance model of `show_flow`.
  - Count working days (Mon–Fri) after the sprint end date in the configured `timezone`, DST-safely, via a `late_cutoff(sprint)` helper on `_Team` in `ledger/metrics.py`.
  - Change **only** the `Late` flag check in `_Team.figures()` from `ev_us >= t1` to `ev_us >= late_cutoff(sprint)` (when `until_us is None`).
  - Update the `manager_` footnote when grace is above `0` (including mixed per-team grace values and weekend-accurate wording), while keeping default `0` byte-for-byte identical.
  - Validate `late_grace_days` as a whole number `>= 0` (capped at `MAX_LATE_GRACE_DAYS = 365`) and warn on bad values (falling back cleanly rather than crashing).
  - Document the new key and update the living diagram across `docs/metrics.md`, `docs/diagrams/sprint-metric-pipeline.drawio` (+ `.png`), `docs/design-v3.md`, `README.md`, `AGENTS.md`, and `skills/delivery-report/SKILL.md`.
- **Non-goals:**
  - Public holiday calendars (working days remain Mon–Fri, matching `_workdays_after` and `_working_days` throughout `ledger/metrics.py`).
  - Changing delivery credit (`closed_in` / `owned_delivered`), `planned`, `carry`, `handed_off`, `removed`, `added`, `reopened`, `Origin`, sprint settlement (`_is_settled` / `min_obs_end`), `dm_.html`, or `person_.html`.
  - Adding an interactive prompt to `ledger init`.
  - Modifying any local `.delivery-skills/config.json`.
- **Anti-goals:**
  - Changing the default away from `0` (the feature must be opt-in so existing users and tests see zero behaviour change).
  - Accepting booleans (`true`/`false`), floats (`1.5`), numeric strings (`"1"`), negative integers (`-1`), `null`, or huge integers (`> 365`).
  - Letting a grace window delay sprint settlement (`_is_settled` stays anchored to `t1`; a sprint settles once cached board data reaches `t1`).

## 3. Configuration (`ledger/config.py`)

```json
{
  "late_grace_days": 1,
  "teams": {
    "ALFA": {
      "count": "stories"
    },
    "BETA": {
      "count": "tasks",
      "late_grace_days": 0
    }
  }
}
```

### Schema & defaults
- Append `late_grace_days: int = 0` at the **end** of the `Config` dataclass (so existing positional `Config(...)` call sites never shift).
- Add `late_grace_days: int` (optional) to `TeamConfig`.
- Add `"late_grace_days"` to `_TEAM_KEYS`.
- Define `MAX_LATE_GRACE_DAYS = 365` to bound config input to at most 365 working days (supported sprint dates are normal calendar dates leaving room before `datetime.date.max`).

### Validation in `load_config()`
Per the live-data feedback, `ledger/config.py` validates `late_grace_days` as a whole number of `0` or more and **warns on bad values** rather than raising `ValueError`:

- Define helper `_valid_grace(value: Any) -> bool`:
  `isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_LATE_GRACE_DAYS`
- **Top-level `late_grace_days`:** if not `_valid_grace(cfg.late_grace_days)`:
  emit `warn(f"config.json: late_grace_days must be a whole number from 0 to {MAX_LATE_GRACE_DAYS} (got {cfg.late_grace_days!r}); using 0")`
  and set `cfg.late_grace_days = 0`.
- **Per-team `teams.<TEAM>.late_grace_days`:** if `"late_grace_days" in entry` and not `_valid_grace(entry["late_grace_days"])`:
  emit `warn(f"config.json: team {team} late_grace_days must be a whole number from 0 to {MAX_LATE_GRACE_DAYS} (got {entry['late_grace_days']!r}); ignoring override")`
  and remove `"late_grace_days"` from `entry` so the team falls back to `cfg.late_grace_days` and any subsequent `save_config()` does not persist invalid data.
- **Persistence distinction:** `save_config()` dumps `cfg.__dict__` without validating. Sanitization happens during `load_config()`, so loading bad JSON → saving → reloading produces zero warnings, with top-level persisted as `0`, bad overrides absent, and valid explicit `0` overrides preserved.

### Resolution helper & `init` lifecycle
- Add `late_grace_days_of(cfg: Config, team: str) -> int` in `ledger/config.py` (imported in `ledger/metrics.py` and `ledger/render.py`, matching `show_flow_of`):
  - Looks up `entry = team_value(cfg.teams, team, {})` (case-insensitive team lookup).
  - If `"late_grace_days" in entry` and `_valid_grace(entry["late_grace_days"])`: returns `entry["late_grace_days"]` (explicit `0` overrides a non-zero global setting).
  - Otherwise returns `cfg.late_grace_days` if `_valid_grace(cfg.late_grace_days)` else `0` (defensive fallback for directly constructed `Config` instances without calling `load_config()`).
- `run_init()` in `ledger/setup.py` already reuses `cfg.teams.setdefault(team_key(cfg.teams, team), {})`, so existing `late_grace_days` and `teams.<TEAM>.late_grace_days` survive re-initialization.

## 4. Cutoff Rule & Metrics (`ledger/metrics.py`)

### Working-day advancement helper
Add a pure O(1) helper `_add_workdays(d: date, n: int) -> date`:
- If `n <= 0`: return `d`.
- Advance 1 working day after `d`:
  - `wd = d.weekday()` (`0=Mon ... 6=Sun`)
  - If `wd < 4` (Mon–Thu): `cur = d + timedelta(days=1)`
  - Else (Fri=4, Sat=5, Sun=6): `cur = d + timedelta(days=7 - wd)` (Fri→Mon `+3`, Sat→Mon `+2`, Sun→Mon `+1`).
- Advance the remaining `r = n - 1` working days from Mon–Fri date `cur`:
  - `weeks, rem = divmod(r, 5)`
  - `extra = rem + (2 if cur.weekday() + rem >= 5 else 0)`
  - `return cur + timedelta(days=weeks * 7 + extra)`

Examples:
| Sprint `end` | `late_grace_days` | Last non-late local date | `late_cutoff(sprint)` (exclusive, in `tz`) |
|---|---|---|---|
| Thu `2026-11-05` | `1` | Fri `2026-11-06` | Sat `2026-11-07 00:00` (Saturday close is Late) |
| Thu `2026-11-05` | `2` | Mon `2026-11-09` | Tue `2026-11-10 00:00` |
| Fri `2026-11-06` | `0` | Fri `2026-11-06` | Sat `2026-11-07 00:00` (`== t1`) |
| Fri `2026-11-06` | `1` | Mon `2026-11-09` | Tue `2026-11-10 00:00` |
| Fri `2026-11-06` | `2` | Tue `2026-11-10` | Wed `2026-11-11 00:00` |
| Sat `2026-11-07` | `1` | Mon `2026-11-09` | Tue `2026-11-10 00:00` |
| Sun `2026-11-08` | `1` | Mon `2026-11-09` | Tue `2026-11-10 00:00` |

### `_Team.late_cutoff(sprint)`
- In `_Team.__init__`: store `self.late_grace_days: int = late_grace_days_of(cfg, team)`.
- Add method on `_Team`:
  ```python
  def late_cutoff(self, sprint: dict) -> int:
      end = date.fromisoformat(sprint["end"])
      return to_us(day_end(_add_workdays(end, self.late_grace_days), self.tz))
  ```
- When `self.late_grace_days == 0`, `_add_workdays(end, 0) == end`, so `late_cutoff(sprint) == to_us(day_end(end, self.tz)) == t1` identically.
- Using `day_end(..., self.tz)` preserves exact local-midnight semantics across DST spring-forward and fall-back transitions (consistent with `instants()`).

### `_Team.figures(sprint, until_us=None)`
- Compute:
  ```python
  cutoff = until_us if until_us is not None else self.late_cutoff(sprint)
  ```
- Change only the `Late` check:
  ```python
  if is_deliv:
      f["delivered"].append(i)
      if ev_us is not None and ev_us >= cutoff:
          f["late"].append(i)
  ```
- When `until_us is not None` (used only by `_running()` in `ledger/metrics.py`, where `obs_end == now_us == until_us`), `cutoff` stays clamped to `until_us`.

### Explicit non-interference invariants
- **Delivery credit (`delivered`, `delivered_planned`):** continues to follow the first visible (`ev_us < obs_end`), counted, owned delivery on the sprint path (`closed_in` + `owned_delivered`), even when `ev_us >= late_cutoff(sprint)`. `late_cutoff(sprint)` only classifies whether a credited delivery gets the `Late` flag — it never grants or revokes delivery credit. In particular, a planned, owned item closed during the grace window (`t1 <= ev_us < late_cutoff`) is `delivered_planned` (not `carry`) and has `late = False`.
- **End-state partition (`planned`, `carry`, `handed_off`, `removed`) & `added` witness (`min(t1, ev_us)`):** remain strictly on `s0, t0, t1`.
- **`Origin` column:** unchanged. An unplanned item with no in-sprint open witness closed during the grace window (`t1 <= ev_us < late_cutoff`) keeps `Origin = "Direct / post-sprint close"` with `late = False`.
- **Reopened, build time, first-time pass, throughput, flow, cycle time, P85, operational clocks, DM status/signals/notices, person participation:** unchanged.
- **Sprint settlement (`_is_settled`, `min_obs_end`):** unchanged (remains anchored to `t1`; a Friday-ended sprint settles once cached board data reaches `t1`, without waiting for the grace window to expire).

### Team payload wiring
- `team_sprint()` (`ledger/metrics.py`): include `"late_grace_days": t.late_grace_days` beside `"show_flow"`.
- `run_report()` (`ledger/render.py`): include `"late_grace_days": late_grace_days_of(cfg, team)` in the missing-sprint team dictionary beside `"show_flow"`.

## 5. Rendering & Footnote (`ledger/render.py`)

### Delivered items panel (`_delivered`)
No changes needed: `_delivered()` already computes `late = sum(d["late"] for d in items)`, omits the `Late` column and `, K late` suffix when `late == 0`, and renders amber `Late` chips only when `d["late"]` is true.

### Manager footnote (`_footnote(dm=False, teams=..., theme=...)`)
Compute the `Late` definition sentence from the resolved `late_grace_days` across `teams` (including missing-sprint teams, matching how `show_flow` and `manager_metrics` are collected):

- Extract `(t.get("team", ""), _grace_value(t.get("late_grace_days", 0)))` for `t in teams` when `teams` is non-empty, else `[("", 0)]`. Do **not** use `int(...)` coercion (which would silently accept `True` or `"1"`); only accept valid whole numbers (`isinstance(v, int) and not isinstance(v, bool) and v >= 0`, defaulting to `0`).
- Let `distinct = {g for _, g in graces}`.
- **Case 1 (`distinct == {0}`):**
  `"Late = any delivered work item closed after its sprint end date."`
  *(Byte-for-byte identical to today.)*
- **Case 2 (`len(distinct) == 1` with `n > 0`):**
  `f"Late = closed after the last day of the grace window ({n} working {'day' if n == 1 else 'days'} after its sprint end date)."`
  *(Astra review refinement: avoids the weekend contradiction of "more than 1 working day after" on a Thursday sprint end + grace 1 + Saturday close, where Friday is the last grace day and Saturday is Late.)*
- **Case 3 (mixed per-team values, `len(distinct) > 1`):**
  - If **all** entries have a non-empty `name`:
    - `part(g)`: `"none"` if `g == 0` else `f"{g} working {'day' if g == 1 else 'days'}"`
    - `f"Late = closed after its sprint end date beyond the team's grace window ({'; '.join(f'{escape(name)}: {part(g)}' for name, g in graces)})."`
      *(Uses `html.escape` imported as `escape` at `ledger/render.py:6`, escaping each team name once.)*
  - If **any** entry lacks a name (synthetic/unnamed team dict):
    `"Late = closed after its sprint end date beyond each team's configured working-day grace window."`

### `dm_` and `person_` reports
Unchanged.

## 6. Documentation & Diagram Updates

- **`docs/metrics.md`:**
  - §3.2: define `late_cutoff(S)` in terms of `late_grace_days` / `teams.<TEAM>.late_grace_days` (default `0`, Mon–Fri working days in `timezone`), update `late = { h.id in delivered | ev.t_eff >= late_cutoff(S) }`, Origin #5 parenthetical (`whenever ev.t_eff >= late_cutoff(S)`), and Outcome description. Note that `late_grace_days` changes only the `Late` flag while delivery credit (`obs_end`), `Origin`, scope partition (`t1`), and sprint settlement (`t1 <= settle_bound`) retain their existing boundaries.
  - §3.3 (line 181) and §3.11 (line 342): distinguish *post-sprint* closes (`ev.t_eff >= t1`) from *Late* closes (`ev.t_eff >= late_cutoff(S)`), keeping the underlying `t1` rules intact.
- **`docs/diagrams/sprint-metric-pipeline.drawio` & `.png`:**
  - Update cell `id="15"` from `Late [t1, obs_end)` / `Amber Late chip (all)` to `Post-Sprint [t1, obs_end)` / `Closed still on S` / `Amber Late chip if >= late_cutoff(S)` and re-export PNG via `drawio`.
- **`docs/design-v3.md`:**
  - Add `"late_grace_days": 0` to config example and document top-level and `teams.<TEAM>.late_grace_days` alongside `show_flow`.
  - Update lines 219, 239, and 242 so `Late` chip and footnote descriptions account for `late_grace_days` / `late_cutoff(sprint)`.
- **`README.md`:**
  - Document `late_grace_days` (default `0`, per-team `teams.<TEAM>.late_grace_days`) in `## Manager card` and `## How figures are counted`.
- **`AGENTS.md` and `skills/delivery-report/SKILL.md`:**
  - Document `late_grace_days` / `teams.<TEAM>.late_grace_days` in the Manager card reference next to `show_flow` and `Late` chips, preserving every `tests/test_docs.py` contract string.

## 7. Verification & Test Plan

1. **Config & Setup (`tests/test_config.py`, `tests/test_setup.py`):**
   - Default `late_grace_days == 0`; `Config` positional construction unchanged.
   - Global `late_grace_days`, case-insensitive per-team override (`teams.<TEAM>.late_grace_days`), explicit `0` overriding non-zero global, valid boundary `365`.
   - Invalid values (`-1`, `1.5`, `True`, `False`, `"1"`, `None`, `[]`, `366`) at both top-level and per-team emit warnings, fall back cleanly, and `load → save → reload` produces zero warnings (global persisted as `0`, bad team override removed, valid `0` override preserved).
   - Directly constructed `Config` with invalid `late_grace_days` or team override falls back safely in `late_grace_days_of()` without calling `load_config()`.
   - `run_init()` preserves `late_grace_days` and `teams.<TEAM>.late_grace_days`.
2. **Metrics (`tests/test_metrics.py`):**
   - Grace `0`: Monday close after Friday end is Late.
   - Grace `1`: Friday end → Monday `23:59` local NOT Late, Tuesday `00:00` local IS Late.
   - Grace `1`: Thursday end → Friday `23:59` NOT Late, Saturday `00:00` IS Late.
   - Grace `1`: Saturday end → Sunday and Monday NOT Late, Tuesday `00:00` IS Late; Sunday end → Monday NOT Late, Tuesday IS Late.
   - Grace `2`: Friday end → Tuesday NOT Late, Wednesday Late; Thursday end → Monday NOT Late, Tuesday Late.
   - `obs_end` boundary: same event at `ev.t_eff == cutoff` is invisible at `obs_end == cutoff` and delivered+Late at `obs_end == cutoff + 1`.
   - Timezone & DST (`Europe/Zurich` across standard offset and spring/fall DST weekends).
   - Planned, owned close inside grace → `delivered_planned` (not `carry`), `late=False`.
   - Direct/post-sprint close inside grace → `Origin == "Direct / post-sprint close"`, `late=False`.
   - Per-team override precedence in `team_sprint()`.
   - Paired multi-sprint, shared-roster non-interference test: same dataset with different team graces (e.g. ALFA `1`, BETA `0`) differs ONLY in `late_grace_days`, `late` IDs, and `delivered_items[*].late` (a shared item can have a `Late` chip on BETA and none on ALFA); `trend`, `Origin`, scope, DM actions/status/HTML (fixed timestamp), person rows, and shared-roster notice are identical.
   - All existing tests remain untouched and green.
3. **Render (`tests/test_render.py`):**
   - `_footnote(False)` with `None`, `[]`, and default-`0` team payloads is byte-for-byte identical.
   - Uniform grace `1` → `"Late = closed after the last day of the grace window (1 working day after its sprint end date)."`.
   - Uniform grace `2` → `"Late = closed after the last day of the grace window (2 working days after its sprint end date)."`.
   - Mixed grace (e.g. reporting team `1` + reporting/missing team `0`, plus HTML-special team name) → escaped per-team listing; unnamed mixed entry → generic fallback sentence; all-missing teams handled cleanly.
   - Non-int payload values (e.g. `True`, `"1"`) are not coerced via `int(...)`.
   - `render_manager` hides the `Late` column and `, K late` suffix when all post-`t1` closes fall inside the grace window.
   - `render_dm` is byte-for-byte identical regardless of `late_grace_days`.
4. **Static analysis & repo gates:**
   - `python3 -m unittest discover -s tests` (includes `test_docs.py` and `test_size.py` <= 6600 lines)
   - `ruff check .`, `ruff format --check .`, `mypy ledger/`
