# Late grace window (`late_grace_days`) implementation plan

Spec: [2026-11-29-late-grace-days-design.md](../specs/2026-11-29-late-grace-days-design.md)
Branch / worktree: `feat/late-grace-days` (`.worktrees/late-grace-days`)

## Task 1: Configuration schema, validation, and resolution (`ledger/config.py`)

1. Add `MAX_LATE_GRACE_DAYS = 365` and add `"late_grace_days"` to `_TEAM_KEYS`.
2. Add `late_grace_days: int` to `TeamConfig` and append `late_grace_days: int = 0` at the end of `Config`.
3. Add helper `_valid_grace(value: Any) -> bool` (`isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_LATE_GRACE_DAYS`).
4. In `load_config()`:
   - Validate `cfg.late_grace_days`: if invalid, `warn(...)` and reset `cfg.late_grace_days = 0`.
   - For each team entry, if `"late_grace_days" in entry` and invalid: `warn(...)` and `del entry["late_grace_days"]`.
5. Add `late_grace_days_of(cfg: Config, team: str) -> int`:
   - Case-insensitive lookup via `team_value(cfg.teams, team, {})`.
   - Return valid team override if present (including explicit `0`), else valid `cfg.late_grace_days`, else `0`.

## Task 2: Cutoff helper & `Late` check (`ledger/metrics.py`)

1. Import `late_grace_days_of` from `ledger.config`.
2. Add pure O(1) helper `_add_workdays(d: date, n: int) -> date` using weekday arithmetic.
3. In `_Team.__init__`, store `self.late_grace_days = late_grace_days_of(cfg, team)`.
4. Add `_Team.late_cutoff(self, sprint: dict) -> int` returning `to_us(day_end(_add_workdays(end, self.late_grace_days), self.tz))`.
5. In `_Team.figures(self, sprint: dict, until_us: int | None = None)`:
   - Compute `cutoff = until_us if until_us is not None else self.late_cutoff(sprint)`.
   - Change only `if ev_us is not None and ev_us >= t1:` → `if ev_us is not None and ev_us >= cutoff:`.
6. In `team_sprint()`, include `"late_grace_days": t.late_grace_days` beside `"show_flow"`.

## Task 3: Manager footnote & missing-team payload (`ledger/render.py`)

1. Import `late_grace_days_of` from `ledger.config`.
2. In `run_report()` missing-team dict, include `"late_grace_days": late_grace_days_of(cfg, team)` beside `"show_flow"`.
3. Add small helper `_late_footnote(teams: list[dict] | None) -> str` used by `_footnote(dm=False, ...)`:
   - Strict whole-number extraction (no `int(...)` coercion).
   - Uniform `0` (or empty/`None` `teams`): exact legacy sentence `"Late = any delivered work item closed after its sprint end date."`.
   - Uniform `n > 0`: `f"Late = closed after the last day of the grace window ({n} working {'day' if n == 1 else 'days'} after its sprint end date)."`.
   - Mixed with all non-empty team names: `f"Late = closed after its sprint end date beyond the team's grace window ({'; '.join(...)})."` using `escape(name)`.
   - Mixed with any unnamed entry: `"Late = closed after its sprint end date beyond each team's configured working-day grace window."`.

## Task 4: Documentation & diagram sync

1. Update `docs/metrics.md` (§3.2 cutoff/Late/Origin #5/Outcome; §3.3 line 181 & §3.11 line 342 post-sprint vs Late wording).
2. Update `docs/diagrams/sprint-metric-pipeline.drawio` cell `id="15"` and re-export `docs/diagrams/sprint-metric-pipeline.drawio.png` with `drawio`.
3. Update `docs/design-v3.md` (config example, config key list, lines 219 / 239 / 242).
4. Update `README.md`, `AGENTS.md`, and `skills/delivery-report/SKILL.md`.

## Task 5: Tests & verification

1. Add tests in `tests/test_config.py`, `tests/test_setup.py`, `tests/test_metrics.py`, and `tests/test_render.py` covering every item in §7 of the design spec.
2. Run full verification in `.worktrees/late-grace-days`:
   - `python3 -m unittest discover -s tests`
   - `ruff check .`
   - `ruff format --check .`
   - `mypy ledger/`
3. Commit cleanly on `feat/late-grace-days` with required `Co-Authored-By:` trailer.
