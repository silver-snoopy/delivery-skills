# Multi-Project Config Specification (Final — YAGNI)

Status: approved by Claude Opus (`Approve with minor adjustments`, all adjustments applied) — ready to implement.

## 1. Goal

Support multiple Azure DevOps projects in a single `config.json` (`"projects": { "PROJ-1": {...}, "PROJ-2": {...} }`) and generate **separate** reports per project (`manager_`, `dm_`, `person_`, `notes.md`) via `--project NAME` or `--project all`, while keeping single-project `config.json` files 100% backwards-compatible and staying comfortably under the existing `6,800`-line cap in `tests/test_size.py`.

### Non-Goals
- No combined cross-project HTML report.
- No automatic migration of existing single-project workspaces.
- No changes to `ledger/metrics.py`, `ledger/ado.py`, `ledger/replay.py`, or `ledger/theme.py`.

## 2. `config.json` Schema & API (`ledger/config.py`)

```json
{
  "organization": "https://dev.azure.com/acme",
  "timezone": "Europe/Zurich",
  "vacations": "/path/to/vacations.xlsx",
  "theme": "brand/",
  "theme_reports": ["manager"],
  "projects": {
    "PROJ-1": {
      "project": "AdoProjectOne",
      "query": "11111111-2222-3333-4444-555555555555",
      "staff": "/path/to/proj1-staff.txt",
      "waiting_states": ["In Review"],
      "hold_states": ["On Hold"],
      "test_states": ["In QA"],
      "teams": { "ALFA": { "count": "stories" } }
    },
    "PROJ-2": {
      "organization": "https://dev.azure.com/other-org",
      "project": "AdoProjectTwo",
      "query": "AdoProjectTwo\\Delivery",
      "staff": "/path/to/proj2-staff.txt",
      "teams": { "BETA": { "count": "tasks" } }
    }
  }
}
```

### Rules & Minimal API
1. **Mode detection:** Multi-project mode iff `"projects"` is present as a top-level key in `config.json`.
2. **Project-only keys (`PROJECT_ONLY_KEYS = {"project", "query", "staff", "teams"}`):** Rejected at top level in multi-project mode (`ValueError`) so no project silently inherits another project's ADO board, query, staff roster, or teams. Company-wide `organization`, `timezone`, `vacations`, `theme`, `theme_reports`, `manager_metrics`, `late_grace_days`, `name_aliases`, `squad_teams`, etc., can be shared at top level.
3. **Key format & folder name:**
   - `"projects"` must be a `dict` (non-empty for `report`/`person`; `{}` allowed on `init --name KEY` for a defaults-only starter config).
   - Every key must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`, must not be `"all"` (case-insensitive), and must be case-insensitively unique.
   - Project runtime directory: `<DIR>/projects/<key.lower()>/` (`project_dir(directory, key)`).
4. **Two simple loader functions:**
   - `project_keys(directory, *, allow_empty=False) -> list[str] | None`: returns `None` in single-project mode; in multi-project mode validates `"projects"` shape, forbidden top-level keys, and key rules (without eagerly validating sibling project bodies), returning canonical keys in definition order.
   - `load_config(directory, warn=..., project: str | None = None) -> Config`:
     - Single-project mode (`"projects"` absent): unchanged when `project is None`; raises `ValueError` if `project` is passed.
     - Multi-project mode (`"projects"` present): raises `ValueError` if `project is None` (so legacy callers never treat shared defaults as a runnable project). Resolves `project` case-insensitively to its canonical key, merges top-level defaults + `projects[key]` (`name_aliases` and `squad_teams` shallow-merged `{**top, **proj}`; all other fields replaced when present in `projects[key]`), validates via the existing validation logic, and catches/re-raises `ValueError` prefixed with `project {key}: ` in one place.
5. **One path rule in both modes:** Stored `staff`/`vacations` paths are used as stored (matching existing single-project behavior; `init` already persists `os.path.abspath`). Prepared themes stay shared at `<DIR>/theme/` (`_resolve_theme` untouched; ready-made packs per project still work via `cfg.theme`).
6. **Atomic `save_config`:** Write `config.json` via same-directory `tempfile` + `os.replace` for both single-project and multi-project modes (~3 lines).

## 3. Isolated Runtime Layout

Single-project mode is unchanged. Multi-project mode isolates per-project runtime data under `<DIR>/projects/<key.lower()>/` while keeping `config.json` and shared prepared `theme/` at `<DIR>/`:

```text
<DIR>/
├── config.json
├── theme/                       # optional shared prepared theme
└── projects/
    ├── proj-1/                  # runtime_dir for PROJ-1
    │   ├── team.csv
    │   ├── cache/revisions.json
    │   ├── reports/<sprint>/    # manager_*.html, dm_*.html, notes.md, .notes-state.json
    │   └── people/
    └── proj-2/
        └── ...
```

`load_report_notes(runtime_dir, folder, ...)` needs no signature change: inside `projects/<key.lower()>/`, none of `cache/`, `reports/`, or `people/` has a root `notes.md`, and scanning the project folder root automatically discovers migrated legacy sprint folders too.

## 4. CLI Semantics (`ledger/cli.py`, `ledger/setup.py`, `ledger/render.py`)

### 4.1 `bin/ledger init`
- Add optional `--name KEY` (keeping `--project` as the Azure DevOps project name). Use `getattr(args, "name", None)` for test `Namespace` compatibility.
- Make `--staff` and `--vacations` optional in argparse and validate in `run_init()`:
  - Single-project mode: both required when missing.
  - Multi-project mode: `--staff` required when `projects[KEY]` has no `"staff"` yet; `--vacations` inherits top-level/project default when omitted.
- **Guards:**
  - `init` without `--name` on a multi-project `config.json` -> `ValueError` (if `args.project` matches an existing config key, hint to use `--name` instead of `--project`).
  - `init --name KEY` on an existing single-project `config.json` (no `"projects"` key) -> `ValueError` (no silent rewrite).
  - `init --name KEY` when `config.json` does not exist yet -> creates `{"organization": ..., "timezone": ..., "vacations": ..., "projects": {KEY: {...}}}`.
- **Clean write-back rule (never freezing shared defaults):**
  - Preserve untouched top-level defaults, unknown keys, and all sibling `projects[other]` entries verbatim.
  - Always write project-only fields (`project`, `query`, `staff`, and `teams` when any team count was set) into `projects[KEY]`.
  - Write `organization`, `timezone`, and `vacations` into `projects[KEY]` **only when they differ from the inherited top-level value** (or are already explicitly set on `projects[KEY]`).
  - Write `waiting_states`, `hold_states`, and `test_states` into `projects[KEY]` **only when absent from both `projects[KEY]` and top level and the suggested list is non-empty** (preserving any explicit `[]` already on `projects[KEY]`).
  - For `name_aliases`, merge **only newly learned** aliases from `_match_calendar` into `projects[KEY].name_aliases`.
- Print `project: <canonical_key>` at the top of output and list the actual written paths.

### 4.2 `bin/ledger report`
- Add optional `--project NAME` (`NAME` or `all`).
- **Single-project `config.json`:** `--project` omitted runs unchanged (no `project:` header); `--project` passed raises `ValueError`.
- **Multi-project `config.json`:**
  - `--project all` with `--sprint` (`args.sprint is not None`) raises `ValueError` immediately.
  - `--project` omitted: auto-selects when `len(keys) == 1` (printing `project: <KEY>`); raises `ValueError` listing keys when `2+`.
  - `--project NAME`: resolves canonical key (case-insensitive), prints `project: <KEY>`, passes `runtime_dir = project_dir(args.dir, key)` into `_load` (keeping `args.dir` as the config/theme folder).
  - `--project all`: iterates over `keys` in config order, prints `project: <KEY>`, calls `load_config(..., project=key)` and renders inside `try ... except (AdoError, ValueError) as e:` (printing `error: [KEY] ...` and `next:` for `AdoError`), continues to remaining projects, and returns `1` if any failed else `0`.
  - Convert missing/malformed `team.csv` (`OSError`/`KeyError`) in `read_team` and corrupt `.xlsx` (`BadZipFile`) in `read_vacations` into `ValueError` so they are caught cleanly per project (and improve single-project diagnostics too).
- Keep `_TOP_GUIDE` generic (`bin/ledger report --offline`); update the missing-count warning to reference `projects.<KEY>.teams` in multi-project mode.
- No test-only client-dict branching in production code: test batch runs via `--offline` pre-filled caches and/or a fake client routing by query.

### 4.3 `bin/ledger person EMAIL`
- Add optional `--project NAME` with the exact same selection rule as `report` (auto-select when 1 project, require `--project NAME` when `2+`, reject `--project all`, reject `--project` on single-project `config.json`).
- Prints `project: <KEY>` in multi-project mode and writes `<runtime_dir>/people/person_<Name>_<DATE>.html`.

## 5. Docs & Agent Instructions

Update `AGENTS.md`, `skills/delivery-report/SKILL.md`, `README.md`, and `docs/design-v3.md` concisely (preserving all existing `tests/test_docs.py` contracts):
- Document `"projects"` in `config.json`, `init --name KEY` vs `report --project KEY|all` (**calling out in bold** that `--project` means the ADO project on `init` and the config key on `report`/`person`), and `person EMAIL --project KEY`.
- Instruct agents that in multi-project mode, steps 3–5 (team notes, actions, summary bullets) are asked **per project** under each `project: KEY` header (since the same team name can appear in two projects), roster edits go to `<DIR>/projects/<key.lower()>/team.csv`, and partial `--project all` failures should refresh only succeeded projects with `--project KEY --offline`.
- Include a short manual migration note (back up `<DIR>`, move `team.csv`/`cache/`/`reports/`/`people/` into `projects/<key.lower()>/`, wrap project-specific fields under `"projects"` in `config.json`, verify with `--offline`).

## 6. Size Budget & Tests

- Baseline: **6,635 / 6,800 lines** (`165` lines headroom in `tests/test_size.py`).
- Size cap: the implementation fits within the existing `6,800`-line cap in `tests/test_size.py` without raising it (changes span `ledger/config.py`, `ledger/setup.py`, `ledger/render.py`, `ledger/cli.py`, and `ledger/xlsx.py`).
- New test file `tests/test_multi_project.py` covering:
  - Config key validation, forbidden top-level keys (`project`, `query`, `staff`, `teams`), inheritance & merge (`name_aliases`/`squad_teams` merged, other fields replaced), legacy `load_config()` error on multi-project config.
  - `init --name` (fresh config creation, adding 2nd project inheriting defaults, re-init preserving inherited defaults + learned `name_aliases` + explicit `[]` states, guard errors including `--project` matching existing key).
  - `report --project NAME|all` (case-insensitive targeting, isolated `team.csv`/`cache`/`reports`/`notes.md` with same team/sprint/ID collision fixture, `--project all` good/bad/good partial failure isolation for bad config, missing `team.csv`, corrupt `.xlsx`, missing offline cache with `next:`, `--sprint` + `--project all` rejection, 1-project auto-select, 2+-project missing `--project` error).
  - `person` (`--project NAME`, 1-project auto-select, 2+-project error, `--project all` rejection).
  - Single-project backwards compatibility (all existing 502 tests pass unchanged, including `tests/test_size.py <= 6800`).
