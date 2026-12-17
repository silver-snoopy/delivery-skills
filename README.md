# Delivery Ledger

The Delivery Ledger reads Azure DevOps work item history and writes sprint delivery reports for a delivery manager (DM) who supplies engineers to a customer. It is a command-line tool in standard-library Python, driven in conversation by one agent skill, `delivery-report`. It only reads the board and never sends a report anywhere.

For each sprint it writes two self-contained HTML files, named with the run date: `manager_DATE.html` for executives and `dm_DATE.html` for the DM only. The executive file has one card per team with delivery highlights, stats and foldable delivered, carried-over and trend panels; it has no RAG status, no people tables and no per-person figures. Every `#ID` links to the work item in Azure DevOps. Ticket titles and the DM's own notes appear in it as written, so `report` warns when a roster name or email appears in it; read it before you send it.

## Installation

You need Python 3.12 or later and, for a real board, the `az` CLI signed in with `az login`. The `azure-devops` extension is optional: it supplies the default organisation and project; without it, pass `--org` and `--project` to `init`. There are no packages to install.

```sh
git clone <this repository> && cd delivery-skills
python3 -m unittest discover -s tests
scripts/install-skills.sh
```

`scripts/install-skills.sh --user` installs the skill for every project, and `--project DIR` into another one. Agents without skill support can follow `AGENTS.md`.

## Usage

Ask your agent for "the sprint report", or run the three commands by hand. Working files are in `.delivery-skills/` under the current directory (`--dir` changes it).

```sh
bin/ledger init --query Q --staff staff.txt --vacations vacations.xlsx [--name KEY] [--state-category "STATE=CATEGORY"]  # team and join date per person
bin/ledger report [--project KEY|all] [--sprint S] [--theme PATH|none]               # manager_ and dm_ files
bin/ledger report [--project KEY|all] --offline                                      # same, from the cache: after editing notes.md
bin/ledger person EMAIL [--project KEY] [--theme PATH|none]                          # one engineer, last 6 sprints
```

`staff.txt` lists your people as `Name <email>;`. `vacations.xlsx` is your team calendar and is read again on every `report`. `init` asks, for each person, the team and the join date, and prints the counting levels, proposed per-team `iteration_root` (optional in `config.json` to pin a team's sprint calendar across Year/FY/Quarter/Half/PI/Release rollovers), waiting states and closure reasons it chose so you can correct `config.json`. `team.csv` can be edited afterwards; a new team name there is picked up by `report`, which warns until the team has a `count` in `config.json`. A trailing tag such as `(external)` is dropped from staff names; `squad_teams` in `config.json` maps the calendar's squad codes to team names. If revision history contains retired or renamed states that Azure DevOps no longer lists, map them case-insensitively to `Proposed`, `InProgress`, `Resolved`, `Completed`, or `Removed` under `"state_categories"` in `config.json` or via repeatable `--state-category "STATE=CATEGORY"` on `init`.

Without `--sprint`, `report` takes each team's own last ended sprint. When the teams' sprints have different names, the report is called `Sprints ended by DATE`. Reports go to `.delivery-skills/reports/<name>/`, with the name in kebab case (`sprint-29`, `sprints-ended-by-2026-11-07`). After editing `notes.md`, run `report --offline`: it re-renders from the cache in seconds, so only your notes change. Each run prints `data: cached board from TIME` or `data: fetched board at TIME`. A team with no sprint gets a card that says why. The private dm_ file is for the DM and team leads, never the customer. It shows the closed-sprint status and team-vs-rest comparison, then running-sprint actions.

Report prints the notes path and action prompts. Ask about each action and put the DM's answer in its Answer cell. For a carry-over, ask why it was carried over. Ask for optional notes per team. Add an executive note only if the DM asks for it. Propose summary bullets from the printed worked-on titles and have the DM confirm them. Rerun report, show every warning, and give the DM the two HTML paths. The DM reads manager_ before sending it.

Optional branding can be configured in `config.json` with `"theme"` (a `.css` file, ready-made theme folder, or raw style-assets path prepared into `<dir>/theme/` by the agent) and `"theme_reports"` (default `["manager"]`; opt in `"dm"` and/or `"person"`). Pass `--theme PATH` on `report` or `person` to override `"theme"` for one run, or `--theme none` to disable theming. Themed reports remain self-contained single-file HTML.

### Multi-project workspaces

A single `config.json` can hold multiple Azure DevOps projects under `"projects": { "PROJ-1": { ... }, "PROJ-2": { ... } }` while sharing company-wide top-level defaults (`organization`, `timezone`, `vacations`, `theme`, `theme_reports`, `manager_metrics`, `late_grace_days`, `name_aliases`, `squad_teams`, `state_categories`, etc.; `name_aliases`, `squad_teams`, and `state_categories` shallow-merge with per-project entries — `state_categories` case-insensitively on state name — while other fields are overridden when set on a project). `project`, `query`, `staff`, and `teams` are **project-only** and are rejected at top level when `"projects"` is present.

- **Project keys:** each key under `"projects"` must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`, be case-insensitively unique, and must not be `"all"` (case-insensitive, reserved).
- **Isolated layout:** each project stores its own `team.csv`, `cache/`, `reports/`, and `people/` under `<DIR>/projects/<key.lower()>/`, while `config.json` and any shared prepared `theme/` stay at `<DIR>/`.
- **CLI flags:** **`--project NAME` sets the Azure DevOps project name on `init` (use `--name KEY` for the config key), whereas `--project KEY|all` selects the config key on `report` and `--project KEY` selects it on `person`** (`--project all` applies to `report` only and cannot be combined with `--sprint` or used on `person`). A single-entry `"projects"` map is auto-selected on `report` and `person` only (`init` always requires `--name KEY` when `"projects"` is present); when two or more projects are configured, pass `--project KEY` on `report`/`person` or `--project all` on `report`.
- **Manual migration from a single-project workspace:** back up `<DIR>`, move `team.csv`, `cache/`, `reports/`, and `people/` into `<DIR>/projects/<key.lower()>/`, wrap project-specific fields (`project`, `query`, `staff`, `teams`, and any per-project overrides) under `"projects": { "<KEY>": { ... } }` in `config.json`, and verify with `bin/ledger report --project KEY --offline`.

## Working with notes.md

`notes.txt` is no longer read. There is no automatic migration. Copy needed text into the matching sections only after the DM confirms it.
Keep `notes.md` and `.notes-state.json` together when copying a report folder to another machine. The hidden sidecar records the last observed answer and its sprint scope. Without it, the tool imports Answered metadata conservatively and answered rows may need review again.

The first line is a tool-owned marker:
`<!-- ledger notes: TEAM=closed-sprint-path; ... -->`.
It records each team's closed sprint. Do not edit it.
Lines starting `<!-- guide:` are tool-owned hints: a short how-to block after the marker and one line under each section heading saying where the text goes, with an example. The tool rewrites them on every run and ignores them when reading; they never reach a report.
Each team has a `# TEAM` heading and these sections, in this order:

```markdown
## Summary
- Delivered upload validation.
- In progress: retry handling.

## Exec note

## Note

## Status

## Actions
| Person | Work item | Problem | Answer | Answered |
|---|---|---|---|---|

## Resolved
| Person | Work item | Problem | Answer | Answered |
|---|---|---|---|---|
```

Summary supplies Delivery highlights. Exec note appears in manager_ only. Note appears only in dm_. Status is blank for the computed closed-sprint status, or `GREEN|AMBER|RED - reason` for a manual override in dm_. Keep names out of Summary, Exec note and Status. Carry-over answers reach the manager_ file as Reason, so no names in them. A reason is shown only from an answer entered or changed in this folder on a carry-over row for the current closed sprint. Copied answers and running-only answers supply no manager reason. The reason still passes through the manager name warning.

Answer is the only DM-owned cell in either table. Answered is tool-owned, as are Person, Work item and Problem. The tool rewrites those cells. Answered records the date, severity level and every signal kind present when the answer was observed. It uses display labels, for example `2026-11-16 amber Chase, Waiting`.

Actions holds red and amber problems, including answered ones. On track, Done and grey rows are not listed there. When a problem goes away, an answered row moves to Resolved. If it returns, the row returns to Actions with its answer. The tool keeps the DM's Answer text and text sections. Malformed lines and unknown sections are kept with warnings. In table cells, escape a pipe as `\|` and a backslash as `\\`.

Carry-over answers record why the item was carried over (no engineer names). Other answers record what the DM agreed to do.

On rerun, an answered problem shows Handled unless it got worse (carry-over rows also need a local reason entered or changed in this folder). A higher level, a new signal kind or a new sprint while the item stays open makes it worse. Its badge then shows `↑`. Editing Answer resets its baseline on the next run. Editing Answered does not reset it; the tool repairs that cell. Answers change presentation, not figures or status.

A new folder carries notes forward per team. If the closed sprint is unchanged, all sections survive. If it changed, only answers for rows still open carry forward from Actions and Resolved; the other sections start empty. Answers inherited from another report folder do not supply a carry-over reason, even when the closed sprint is unchanged. They must be changed or re-entered. To re-enter identical text, clear Answer, run report, then enter the answer and run report again. Replacing it with identical text before a run does not renew it. Comparisons strip and collapse whitespace; changing only whitespace does not renew a reason or reset the baseline. The DM's Answer text in the file is preserved.

`--sprint` must name an ended sprint: its end must be before `--today`. A named past sprint suppresses the running view. Otherwise dm_ also shows each team's running sprint, if any. Its snapshot is the start of `--today` in the configured time zone (end of yesterday). The first-day planned snapshot is clamped to that instant. There is no running-sprint carry-over, forecast, burndown or RAG status. Manager_ contains only closed-sprint results and no per-person cells.

Unanswered red and amber problems print as `TEAM action: PERSON #ID BADGE - PROBLEM`. Person-only actions omit `#ID`. Answered problems that worsen print `TEAM action: PERSON #ID BADGE ↑ - PROBLEM`. Carry-over rows without a local reason in this folder (including inherited answers) and rows whose Answered baseline is invalid also print an action line. For each printed action, ask the DM again and write only their answer into the Answer cell.

`TEAM carry-over without note: #ID TITLE` names a carry-over with no reason answer yet for this closed sprint, including one with a copied answer. The same item also has an `action:` line. Ask about it once and write one answer in that row's Answer cell (no engineer names).

## Manager card

The manager_ card shows five Delivery stats figures in order: planned work items delivered; work items delivered in total; work items per 10 person-days (last 3 sprints); build time, median (last 3 sprints); first-time pass (last 3 sprints, R of N returned). When some delivered items had no build-state time, the build-time label shows `(last 3 sprints, m of n measured)`, and genuinely positive medians under 0.05 days render as `<0.1 day`. The last three compare with the preceding three sprints at displayed precision: triangles follow the number, green means better (higher throughput or pass, lower build time), and red means worse. Missing or unchanged values have no arrow. Compare a team only with its own past; arrows are a direction, not a verdict. First-time pass shows – with nothing delivered, and "not tracked" when, in the last 6 sprints, no item moved back and fewer than half of the delivered items went through a `test_states` state.

Scope changes and carry-over appear in one Scope line below the figures (showing `−K handed off` when non-empty alongside `−R removed mid-sprint`, and appending `+K other unplanned delivered` when unplanned deliveries occurred outside mid-sprint additions). Where the time goes (last 6 sprints) gives the typical start-to-done time in days and splits it into whole percentages building, waiting (with observed waiting-state names and `Blocked` when applicable) and other, with a decorative bar; it is absent without cycle-time data. Delivered items shows a late count, an exhaustive `Origin` column (`Planned`, `Pre-sprint`, `Day 1`, `Added`, `Direct / post-sprint close`), and amber `Late` chips for delivered items past the cutoff (with default `late_grace_days: 0`, any close after the sprint end date; when `late_grace_days` or per-team `teams.<TEAM>.late_grace_days` is above `0`, only closes after the last day of that working-day grace window), with an extra `Late` column only when needed. Planned items carried over shows Work item, Title, Times carried, At sprint end, On Hold, and Reason. The trend shows planned delivered, total delivered, work items per 10 PD, build time median (days), and first-time pass. On multi-team reports where a work item is credited to more than one roster team, the footnote notes not to sum team totals without deduplicating shared IDs. Cycle time and waiting share remain in dm_ only. See [docs/metrics.md](docs/metrics.md) for a plain guide and [docs/metrics-reference.md](docs/metrics-reference.md) for the exact rules (`Input + Rules = Outcome`).

## How figures are counted

To explain the figures to your team, read the plain guide with diagrams, **[docs/metrics.md](docs/metrics.md)**. The exact ownership rules, invariants and worked examples are in **[docs/metrics-reference.md](docs/metrics-reference.md)**.

- Everything is counted in work items, at the level each team chose: stories, tasks, or an explicit list of work item types. Heavily shared multi-vendor squads where vendors routinely split tasks under shared stories should configure `count: "tasks"`.
- Team ownership isolates the team's work on shared boards. A team is one team of the DM's portfolio, as listed in `team.csv`. A delivered item counts for the team when a team engineer was the last active builder or the team held at least half of attributed build wall-clock time. Reassigning a built item to customer QA/PO in a protected state (`waiting_states`, `hold_states`, `test_states`, or `Blocked`) keeps it with the team; a review-only touch on an external build never inherits it. With zero building time, Proposed-category non-test backlog states (such as `New + Blocked`) follow the current assignee, while Proposed-category `test_states` and non-Proposed protected states require `>= 50%` protected time. Optional per-team `iteration_root` in `config.json` pins a team's sprint calendar case-insensitively across Year/FY/Quarter/Half/PI/Release rollovers.
- Planned is frozen at the end of day 1 (`t0`) for items open and owned by the team on the sprint (or pre-existing team items finished on day 1). Work that the team takes on mid-sprint with a witnessed open entry counts as added, not planned.
- A sprint gets credit for the owned work items closed while on its iteration, even after its end date; with default `late_grace_days: 0`, any delivered item closed after the sprint end gets an amber `Late` chip in Delivered items alongside its `Origin` (`Planned`, `Pre-sprint`, `Day 1`, `Added`, `Direct / post-sprint close`), whereas setting `late_grace_days` or per-team `teams.<TEAM>.late_grace_days` above `0` marks only closes after the last day of that Mon–Fri working-day grace window as `Late`. Delivery credit, scope, `Origin`, sprint settlement, `dm_`, and `person_` are unchanged by `late_grace_days`.
- A sprint figure is "delivered X of Y planned", partitioning planned items into four disjoint outcomes (`|planned| == |delivered_planned| + |carry| + |handed_off| + |removed|`). An unfinished planned item that is still open and owned by the team on this sprint or moved to a later sprint under the same iteration root is a carry-over; it is **handed off** (`−K handed off` on Scope, kept in the DM status denominator) when ownership moved to another team or external engineer; it is **removed** (leaving the status denominator) when it went back to the backlog or was cut/retyped before sprint end.
- Cycle time on `dm_` uses two clear clocks: the team's ownership-scoped cycle time and **team's P85** (nearest rank over the last 6 sprints) for carry-over age and status, and a common lifetime clock (`Lifetime cycle median` and `Lifetime P85`) for both rows of **Team vs rest of squad**. Operational clocks clamp to the team's current owned episode (`open_age` / `oldest` in calendar days; `Waiting`, `On Hold`, `No movement` in working days).
- First-time pass is the whole-percent share of delivered work items never sent back from the team's `test_states` submissions into a Building or unprotected Proposed state (pausing in `On Hold` or `Waiting` and returning to test or closing is not a QA failure, while `In QA -> On Hold -> Active` is a return) or reopened (directly or indirectly), pooled across the last 3 sprints per team. Pre-takeover or external-builder QA bounces are excluded. A return caps the display at 99%. It shows "not tracked" when, in the last 6 sprints, no item moved back and fewer than half of the team's delivered items went through a `test_states` state between `first_ours_owned_active` and close, or "–" when nothing was delivered in the now window. The trend keeps per-sprint shares.
- Build time sums only the team's active building intervals between the team's first build start and the first test handoff or delivered close (excluding waiting, hold, `Blocked`, and external active gaps). The figure pools measured items from the last 3 sprints and shows their median to one decimal day (`<0.1 day` when positive and under 0.05 days, with `(m of n measured)` when partial); items with zero build-state time are unmeasured (`None`) and excluded.
- Work items per 10 person-days pools delivered items and available capacity after leave (deduplicating overlapping sprint dates and keeping staffed zero-delivery sprints) over the last 3 sprints, divides delivered by capacity and multiplies by 10, shown to one decimal. Zero capacity shows "–".
- Where the time goes uses the last 6 sprints over the team's owned active/protected timeline: exact integer-microsecond shares split elapsed time into building, owned waiting (with observed waiting-state names and `Blocked` when applicable), and other, rounded to whole percentages summing to 100 via deterministic Hamilton apportionment (`other`, `waiting`, `building`).
- Waiting is time in states you mark as waiting (or with the `Blocked` tag, excluding closed items). More than 3 working days is a DM flag; more than 10 makes the status RED.
- On Hold is the number of working days an item spent in a hold state (`hold_states`) or with the `Blocked` tag while owned by the team during the sprint. It is shown for context and never changes a figure.
- `dm_` surfaces external/roster handoffs, zero-build deliveries, shared roster items, `Proposed` Stories with active child tasks, and reopened items in a dedicated non-actionable **`Board hygiene & handoff notices`** panel that never enters `notes.md` or triggers `↑`.
- Board history covers the last `history_days` days (default 200) and is kept in the cache. Every run fetches the cached items again, so an item that left the query keeps its real latest state; an item that is deleted or no longer readable is dropped, with a warning.
- Status (DM file only) is GREEN at 80% delivered or more of `|planned| - |removed|` (so handed-off items remain in the denominator) with no carry-over older than the team's P85 (when P85 is unavailable, the second condition requires no carry-over); AMBER if one condition is missed; RED if both are, or on a long wait. You can override it in the `## Status` section of `notes.md`.
- Thresholds are fixed local conventions, not industry standards, and the footnote says so. Every figure depends on the board being kept up to date.

## Development

Running `bin/ledger` requires only the Python 3.12+ standard library. Contributors who modify the codebase can install the optional `pre-push` static analysis hook (requires `pre-commit` and initial network access to build hook environments; works offline afterwards):

```sh
pre-commit install --install-hooks
pre-commit run --all-files --hook-stage pre-push
```

This runs Ruff linting and formatting (`ruff`, `ruff-format --check`), `mypy` (`ledger/`), and `unittest`.

Per-person reporting on employees may be subject to local law, data protection rules and works-council agreements; the operator is responsible for checking what is allowed. A licence has not been chosen yet; until one is added, this project must not be redistributed.
