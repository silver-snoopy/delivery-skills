# Design Spec: State-Name Category Mapping for Retired Historical States

## 1. Problem

`ledger/ado.py` maps each revision's `(System.WorkItemType, System.State)` to an Azure DevOps state category (`Proposed`, `InProgress`, `Resolved`, `Completed`, `Removed`) solely from live `GET /_apis/wit/workitemtypes/{type}/states` responses.

When a work item's revision history contains a state that was later renamed or removed from that work item type (or came from a work item type change or process migration):

1. `_flatten()` produces `category = None`.
2. `check_rows()` immediately aborts on the first unmapped row with `unknown state category 'None' (work item ID)`, hiding the state name, work item type, and any other unmapped states.
3. `init` fails before `config.json` can be created or updated, leaving no way to supply a state-name → category mapping.
4. If a historical revision had a retired work item type itself, `Client.categories(type)` fails with HTTP 404 instead of falling back.

## 2. Goals & Non-Goals

### Goals
- Allow mapping retired/unmapped states by state name to valid ADO categories in `config.json` (`"state_categories"`) and via repeatable `init --state-category "STATE=CATEGORY"`.
- Resolve unambiguous same-project cross-type states automatically (e.g., an item converted from `Bug` to `User Story` whose historical state still exists on `Bug` with one unambiguous category in the same project).
- Report **all** remaining unmapped `(type, state)` pairs (with sample `#ID`s) in one actionable `AdoError` instead of stopping on the first `None`.
- Treat HTTP 404 in `Client.categories(wtype)` as `{}` so retired work item types can still be mapped via `state_categories` or cross-type fallback.
- Stay 100% backwards-compatible with existing single-project and multi-project configs while keeping code clean and idiomatic (avoiding unreadable line-golfing; bump `tests/test_size.py` / `docs/design-v3.md` only if clean formatting exceeds `6,800`).

### Non-Goals
- No hardcoded Agile/Scrum/CMMI state-name guesses (guessing can silently misclassify metrics — e.g., `Committed` is `Proposed` in Scrum).
- No changes to `ledger/metrics.py`, `ledger/replay.py`, `ledger/theme.py`, `ledger/xlsx.py`, or the `cache/revisions.json` schema.
- No interactive state-mapping prompts during `init`; `--state-category` works identically in interactive and `--yes` runs.

## 3. Design

### 3.1 `config.json`: `state_categories`
- Add `state_categories: dict[str, str] = field(default_factory=dict)` to `Config` in `ledger/config.py`.
- Example:
  ```json
  "state_categories": {
    "Legacy Review": "InProgress",
    "Old Done": "Completed"
  }
  ```
- **Shared validation & merge helpers in `ledger/config.py`:**
  - `check_state_categories(items, where)`: accepts an iterable of `(key, value)` pairs (reused for both `config.json` dicts and CLI `--state-category` pairs). Rejects non-string keys/values, whitespace-only state names, values not in `CATEGORIES`, and duplicate keys normalized by `key.strip().lower()`.
  - `merge_state_categories(base, override)`: returns a new dict with `override` replacing any `base` key matching on `key.strip().lower()`.
- **Validation in `_build_config()`:**
  - `state_categories` must be a `dict` (rejects `null`/lists/etc.) passing `check_state_categories(cfg.state_categories.items(), "config.json: state_categories")`.
- **Multi-project merging in `merge_project_dict()`:**
  - `state_categories` is a shared-capable field (allowed at top level and/or per `projects.<KEY>`).
  - Validate top-level and project-level `state_categories` **before** merging (so a project override can never mask invalid categories or within-level duplicates at top level), then merge with `merge_state_categories(top, proj)`.

### 3.2 Category Resolution Priority in `ledger/ado.py`
`Client.categories(wtype)`:
- Catch `AdoError` with `e.code == 404` and return `{}` (preserving 401/403/5xx errors).

`fetch(..., state_categories: Mapping[str, str] | None = None)`:
1. Extract `types` guarding `isinstance(t, str) and t.strip()`.
2. Fetch `api_cats = {(t, s): cat for t in types for s, cat in client.categories(t).items() if cat in CATEGORIES}`.
3. Build `by_state: dict[str, str]` across all fetched project types: map `state.strip().lower()` → category **only** when every valid category observed for that state name across `api_cats` agrees (unambiguous single category).
4. Pre-merge `fallback = {**by_state, **{k.strip().lower(): v for k, v in (state_categories or {}).items()}}` once so configured `state_categories` take precedence over `by_state` (and any invalid direct-call values still flow to `check_rows()`).
5. In `_flatten(raw, categories, fallback=None)`:
   - **Priority 1:** Live ADO exact `categories.get((wtype, state))` when `isinstance(wtype, str)` and `isinstance(state, str)`.
   - **Priority 2+3:** `fallback.get(state.strip().lower())` when `fallback` is given and `isinstance(state, str) and state.strip()` (independent of `wtype`).
   - Otherwise `category = None`.

Live ADO metadata stays authoritative for currently active states; `state_categories` resolves any retired state or ambiguous cross-type state; `by_state` resolves unambiguous type-change history automatically.

### 3.3 Actionable Diagnostics in `check_rows()`
- Preserve existing missing-field checks.
- Scan all revisions and collect all rows where `not isinstance(r["category"], str) or r["category"] not in CATEGORIES`, grouped by `(str(r["type"]), str(r["state"]), None if r["category"] is None else str(r["category"]))` (safe against unhashable values in corrupt cache JSON) in first-seen order, retaining up to 3 unique sample `#ID`s per group.
- If any invalid rows exist, raise one `AdoError`:
  - Format each entry branchlessly: `'{state}' ({type}{'' if cat is None else f", category '{cat}'"}, e.g. #1, #4)`.
  - Message: `unmapped work item states: ...` (when all invalid categories are `None`) or `unknown state categories: ...`.
  - `next_step`: `map each state in config.json under "state_categories" or pass --state-category "STATE=CATEGORY" to init (categories: Proposed, InProgress, Resolved, Completed, Removed)`.
- `load_cache()` continues wrapping `check_rows()` errors with `next_step="run without --offline"`.

### 3.4 CLI & Setup (`ledger/cli.py`, `ledger/setup.py`, `ledger/render.py`)
- `ledger/cli.py`: add `--state-category` (`action="append"`, `default=[]`, `metavar="STATE=CATEGORY"`) to `init`.
- `ledger/setup.py`:
  - Read `getattr(args, "state_category", None) or ()` (preserving compatibility with existing `Namespace` test callers).
  - Parse and validate `--state-category` entries **up front** (before `az_defaults()`, `_match_calendar()`, or `fetch()`) via `rsplit("=", 1)` + `check_state_categories()` so typos fail fast.
  - Merge CLI entries on top of `cfg.state_categories` via `merge_state_categories()` (case-insensitive in both single-project and multi-project modes) before calling `fetch(..., state_categories=cfg.state_categories)`.
  - Persist cleanly:
    - Single-project mode: saved on `cfg.state_categories`.
    - Multi-project mode: only newly supplied `--state-category` entries are merged via `merge_state_categories()` into `raw_proj["state_categories"]` (without copying inherited top-level `state_categories` into `raw_proj`, matching `name_aliases` write-back).
- `ledger/render.py`: pass `state_categories=cfg.state_categories` to `fetch()` in `_load()` (and update test doubles in `tests/test_multi_project.py` that patch `ledger.render.fetch`).

## 4. Verification Plan

1. **Red-first regression tests (`tests/test_ado.py`, `tests/test_config.py`, `tests/test_setup.py`, `tests/test_multi_project.py`):**
   - Historical retired state fails with `AdoError` naming **all** unmapped states, types, sample `#ID`s, and `state_categories` / `--state-category` guidance.
   - `state_categories` maps retired state (case-insensitively) so `fetch()` succeeds; active live ADO states remain authoritative.
   - Unambiguous same-project cross-type state resolves automatically; ambiguous cross-type state (different categories on two types) does NOT guess and falls through to `state_categories` or error.
   - HTTP 404 from `Client.categories()` returns `{}` while 401/403/500 still raise `AdoError`.
   - Config validation rejects non-dict, empty state key, invalid category, and case-insensitive duplicate keys; multi-project merge overrides top-level case-insensitively.
   - `init --state-category` parses, validates, succeeds on retired historical states, persists in single-project and multi-project mode without freezing inherited top-level `state_categories`.
   - Live `report` passes `cfg.state_categories` to `fetch()`.
2. **Quality gates:** `python3 -m unittest discover -s tests`, `tests/test_size.py` (`<= 6,900`), `tests/test_docs.py`, and `pre-commit run --all-files --hook-stage pre-push`.
