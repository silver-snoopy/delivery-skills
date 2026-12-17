# Delivery report v3: design

Status: approved 2026-11-13, updated 2026-11-16 for the DM action view and 2026-11-29 for v10 ownership boundaries & Option A metric refinements. Replaces the v2 Delivery Ledger design (still in git history). Research behind it: `research/Sprint delivery reporting for ADO.md` (git-ignored). For the living visual metrics & ownership reference (`Input + Rules = Outcome`), see [metrics-reference.md](metrics-reference.md) (plain guide: [metrics.md](metrics.md)).

## 1. Why

A delivery manager (DM) supplies engineers to a customer's Scrum teams ("squads") on Azure DevOps. The customer says two things: **"you are slow"** and **"you are not delivering"**. The DM is not in every daily and does not micromanage 20+ people. After each sprint the DM wants:

1. A one-page report for executives that shows, per squad, what the team delivered and why anything did not land. No people tables and no per-person figures.
2. A private DM report that says where to intervene, with per-person facts.

Anyone in the DM role must be able to reuse it on any project with Azure DevOps Services, with nothing installed in the customer's organisation.

## 2. Goals, non-goals, anti-goals

Goals
- Answer five questions from board data:
  - Did we deliver what was planned?
  - How much do we deliver per sprint?
  - Are we slow, and if so is it our work or waiting time?
  - What is carried over, for how long, and why?
  - Who needs a conversation?
- The same board history always gives the same board-derived numbers; optional PO satisfaction ratings also depend on `notes.md` and report-folder history. Run it as often as you like.
- Industry-standard definitions (Azure DevOps velocity, Scrum Guide, flow metrics), stated on the report.
- Set up a new project in about 15 minutes.

Non-goals
- No editions, locking, freezing, approval steps, risk register or names-check machinery. (A one-line warning when a roster name appears in the executive file is not machinery.)
- No story points, no DORA, no forecasting.
- No dashboards hosted anywhere. The reports are files the DM sends themselves.

Anti-goals: this fails even if it works when
- it ranks people or puts per-person figures in the executive report,
- a number changes between two runs on the same data,
- setup asks the operator more than each person's team and join date,
- the tool grows past 6,900 physical lines of code (enforced by a test).

## 3. Setup

The operator provides three things. The tool does the rest and asks only what it cannot find.

| Input | Form |
|---|---|
| The query | A saved query URL (`.../_queries/query/<id>` or `query-edit/<id>`) or id, a WIQL text starting with `SELECT`, or a root area path (`Project\Claims`). Any other `http(s)://` text is an error that names these forms. It should cover the work of the operator's people. |
| `staff.txt` | The operator's people, as copied from a mail distribution list: `Name <email>;` (one or many per line). An entry without an email address is skipped with a warning. |
| `vacations.xlsx` | The team calendar: days off per person, public holidays included; one row per employee, one column per day, months side by side. |

```
ledger init --query "<query>" --staff staff.txt --vacations vacations.xlsx [--yes] [--state-category "STATE=CATEGORY" ...]
```

What `init` does:
1. Checks access to Azure DevOps with the operator's `az login`.
2. Reads the board history of the last `history_days` days (default 200; see section 4). From it, it finds each staff member's area paths and item count, the sprints and their dates, every state in use and every closure reason.
3. Asks, each time with a suggestion. It asks only when stdin is a terminal; `--yes` (or no terminal) accepts every suggestion. For each person in `staff.txt`:
   - **Team?** Suggested from the calendar's `Squad` column, else from the team already chosen for a colleague in the same main area path, else from the last segment of the person's main area path. Team names are upper-cased. Teams are the operator's own grouping of people, not Azure DevOps teams. One area path can hold several teams.
   - **Joined the team on?** Suggested from the person's first activity on the board. When that first activity is within 30 days of the start of the history window, the suggestion is blank (unknown, so never onboarding): the person was probably there before the window.
   People with no tickets at all are asked too. They stay on the team and show up in the report as having capacity but no assigned work.
   Then, once per team: **Count stories or tasks?** Suggested from the team's delivered items in the window: tasks when it closed more than five times as many tasks as stories, stories otherwise. The suggestion comes with the numbers behind it.
4. Writes `.delivery-skills/team.csv`, `config.json` and the cache, and prints a summary: people, counting level per team, every state (waiting states marked `*`), the proposed waiting states, the proposed hold states, the proposed test states, the not-delivered reasons, the closure reasons seen on the board (not-delivered ones marked `*`), calendar names it could not match, and warnings. Warnings include each staff email never assigned on the board ("check the sign-in email") and a time zone it could not detect.

```
name,email,team,joined,left,allocation
John Doe,john.doe@vendor.example,ALFA,2025-03-03,,1
Maya R.,maya.r@vendor.example,ALFA,2026-10-12,,1
Tom H.,tom.h@vendor.example,ALFA,2024-11-04,,0.5
```

- One line per email; two emails for one person are two lines with the same name (two lines in `staff.txt` with the same name).
- `joined` is the first working day counted; `left` is the first day no longer counted (exclusive). Both may be blank.
- `allocation` (default 1) multiplies capacity.
- Team names come from `team.csv` (stripped and upper-cased on read). A team typed into `team.csv` is reported automatically; when `config.json` has no `count` for it, it counts stories and `report` warns. A team in `config.json` with no one in `team.csv` is not reported, with a warning.
- Running `init` again with a new `staff.txt` asks only about new people and keeps every earlier answer. People who left are marked with a `left` date, not deleted, so earlier sprints still report correctly.
- Everyone else who appears on the board (customer staff, other vendors) is never listed. They form the "rest of squad" for the area paths our teams work in.

`config.json` is written by `init`. The operator reviews it and corrects it from the printed summary.

```json
{
  "organization": "https://dev.azure.com/ORG",
  "project": "PROJECT",
  "query": "<query>",
  "timezone": "Europe/Zurich",
  "teams": {"ALFA": {"count": "stories", "iteration_root": "PROJECT\\ALFA"},
            "BETA": {"count": "tasks", "metrics": ["planned", "delivered", "build_time", "po_satisfaction"], "show_flow": false},
            "GAMMA": {"count": ["User Story", "Bug"]}},
  "manager_metrics": ["planned", "delivered", "throughput", "build_time", "first_pass"],
  "show_flow": true,
  "onboarding_sprints": 2,
  "half_day_codes": [],
  "waiting_states": ["Ready for QA", "In Review", "PO Acceptance"],
  "hold_states": ["On Hold"],
  "test_states": ["Ready for QA", "PO Acceptance"],
  "not_delivered_reasons": ["Removed", "Won't Fix", "Won't Do", "Cut", "Duplicate", "Obsolete", "Deferred", "Abandoned"],
  "state_categories": {},
  "staff": "/abs/path/staff.txt",
  "vacations": "/abs/path/vacations.xlsx",
  "name_aliases": {"Brandt Zoe (Ext)": "Zoë Brandt"},
  "squad_teams": {"CLM": "ALFA"},
  "history_days": 200,
  "theme": "",
  "theme_reports": ["manager"],
  "late_grace_days": 0
}
```

- `organization` and `project` come from `--org`/`--project`, else the `az devops` defaults. `timezone` comes from `--timezone`, else the machine (`TZ`, then `/etc/localtime`). If the machine zone cannot be found, `init` uses UTC and warns the operator to set `timezone`. An unknown zone name is an error; it never falls back silently.
- `count` must be `stories`, `tasks` or a non-empty list of work item type names; anything else is an error naming the team. Heavily shared multi-vendor squads where vendors routinely split tasks under shared stories should configure `count: "tasks"`.
- `iteration_root` (optional per-team string inside `teams.<TEAM>`) pins a team's normalized iteration root (stripping Year/FY/Quarter/Half/PI/Release containers) so rollovers stay on one sprint calendar and staffed zero-delivery sprints remain in capacity; inferred and printed during `init`. Matching is case-insensitive: a 2+ segment explicit root matches any descendant container beneath it, while a 1-segment project root excludes sibling sub-teams.
- `manager_metrics` (optional global default, default `["planned", "delivered", "throughput", "build_time", "first_pass"]`) and per-team `teams.<TEAM>.metrics` select and order the `manager_` Delivery stats tiles and 6-sprint trend rows from `planned`, `delivered`, `throughput`, `build_time`, `first_pass`, `po_satisfaction`. An empty list `[]` is allowed and omits tiles and trend.
- `show_flow` (optional boolean, default `true`) and per-team `teams.<TEAM>.show_flow` control whether *Where the time goes* appears on `manager_`. Unknown keys, duplicates, `null`s, or wrong types fail fast at load time (unknown keys inside `teams.<TEAM>` warn).
- `late_grace_days` (optional whole number `0..365`, default `0`) and per-team `teams.<TEAM>.late_grace_days` (which replaces the global value for that team; an explicit `0` disables inherited grace) shift the `Late` cutoff on `manager_` to the end of the `N`th Mon–Fri working day after the sprint end date (`late_cutoff(sprint)` in `timezone`; `0` preserves exact sprint-end behaviour). Bad values warn and fall back cleanly (top-level to `0`; per-team override is ignored in favour of the global value). Delivery credit, scope, `Origin`, sprint settlement, `dm_`, and `person_` are unchanged.
- `waiting_states` is proposed from active-category state names (review, QA, test, accept, wait, blocked, verify, UAT). `init` prints every state so the operator can correct the list.
- `test_states` is global like `waiting_states`; `init` proposes test states (including Proposed-category test states such as `Ready for QA`, while avoiding code-review waiting states containing `review`) for the DM to confirm. An empty list counts reopens only, with a report warning.
- `hold_states` is proposed from state names of any category that contain hold, blocked or impeded. It only feeds the On Hold column.
- `not_delivered_reasons` match the closure reason in any case.
- `staff` and `vacations` are the input files; `report` reads the calendar again on every run.
- `name_aliases` maps a calendar name to a `team.csv` name; `init` fills it from the operator's answers.
- `squad_teams` maps a calendar `Squad` code to a team name, for calendars that use short codes.
- A trailing tag in parentheses, such as `(external)`, is dropped from staff names. A `team.csv` row with a blank email keeps the person, with no email, so they never match unassigned items.
- `history_days` sets the history window (section 4).
- `theme` (optional string, default `""`) points to a `.css` file, a ready-made theme folder (`theme.css` / `theme.json`), or raw style assets resolved through a prepared snapshot in `<dir>/theme/` with a matching canonical `source`; relative paths resolve against `--dir`. `theme_reports` (optional list, default `["manager"]`) selects which of `manager`, `dm`, and `person` receive the active theme (`[]` disables theming). Invalid types, unknown names, or duplicates fail at load time.
- `onboarding_sprints`: delivery is expected from the third sprint after a person's join date. In their first two sprints a person is shown as "onboarding" and never triggers a "nothing delivered" or "no item assigned" flag.
- Unknown keys are ignored with a warning that names them.
- `state_categories` (optional dict, default `{}`) maps retired or renamed historical state names (case-insensitively on stripped state name) to valid Azure DevOps categories (`Proposed`, `InProgress`, `Resolved`, `Completed`, `Removed`); non-dicts, non-string or blank keys, unknown category values, and case-insensitive duplicate keys fail fast at load time. When assigning categories during fetch, resolution follows: (1) live Azure DevOps `(WorkItemType, State)` (authoritative for active states), (2) configured `state_categories`, (3) unambiguous same-project cross-type fallback from live ADO states (only when every fetched type defining that state agrees on one category).
- Sprint dates and live state categories (`Proposed`, `InProgress`, `Resolved`, `Completed`, `Removed`) are read from Azure DevOps on every run; `state_categories` only provides fallbacks for retired or cross-type historical states.

**Multi-project configuration:** Adding a top-level `"projects": { "PROJ-1": {...}, "PROJ-2": {...} }` map enables multi-project mode in a single `config.json` (single-project configs without `"projects"` remain unchanged). Shared-capable keys (`organization`, `timezone`, `vacations`, `theme`, `theme_reports`, `manager_metrics`, `show_flow`, `late_grace_days`, `waiting_states`, `hold_states`, `test_states`, `name_aliases`, `squad_teams`, `state_categories`, etc.) may live at top level as defaults and be overridden per project (`name_aliases`, `squad_teams`, and `state_categories` shallow-merge, with `state_categories` matching case-insensitively on state name and validating both levels before merging; other fields replace when set). `project`, `query`, `staff`, and `teams` are project-only and rejected at top level in multi-project mode. Each key under `"projects"` must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`, be case-insensitively unique, and must not be `"all"` (case-insensitive, reserved). Each project isolates its runtime data under `<DIR>/projects/<key.lower()>/` (`team.csv`, `cache/`, `reports/`, `people/`), while `config.json` and any shared prepared `theme/` stay at `<DIR>/`. There is no automatic migration from a single-project workspace: back up `<DIR>`, move `team.csv`, `cache/`, `reports/`, and `people/` into `<DIR>/projects/<key.lower()>/`, wrap project-specific fields under `"projects"` in `config.json`, and verify with `bin/ledger report --project KEY --offline`.

`vacations.xlsx` is read again on every `report`, so the operator can just replace the file. Layout, as in the operator's team calendar: one sheet with several months side by side. A title row holds merged cells that name each month ("November 2026") as text over its day columns. The header row below holds the labels of the person columns (one of them `Name`, optionally `Squad`) followed by at least 28 day numbers that run on across months (… 30, 31, 1, 2, …). One row per employee. Any non-empty day cell is a day off (letter codes such as V, S, H); public holidays are marked in each person's row the same way, so no separate holiday list exists. Weekend shading is ignored (weekends never count as working days). Codes listed in `half_day_codes` (default none) count as half a day. Rows are matched to `team.csv` by `name_aliases`, then by name, ignoring case, accents and the order of first and last name; `init` asks about any name it cannot match and remembers the answer. Two calendar rows that resolve to one person are merged (the larger value per day). `report` warns about calendar names that match no one, about team members with no calendar row, and when no calendar day falls inside the reported sprint ("the calendar does not cover <sprint>"). When a `Squad` column exists, `init` uses it as the first team suggestion. The file is read with the standard library (`zipfile` and XML), with no Excel package.

Per-team notes live in `.delivery-skills/reports/<report folder>/notes.md`, UTF-8 (a byte-order mark is accepted). The DM or agent edits it between runs. The tool writes it on every report run.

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

## PO satisfaction

## Note

## Status

## Actions
| Person | Work item | Problem | Answer | Answered |
|---|---|---|---|---|

## Resolved
| Person | Work item | Problem | Answer | Answered |
|---|---|---|---|---|
```

Summary supplies Delivery highlights. Exec note appears in manager_ only. PO satisfaction records the PO's optional 1–5 sprint rating for manager_ (when `po_satisfaction` is enabled for the team), as a single line such as `4`, `4/5`, or `4/5 - short comment` (5 Very satisfied, 4 Satisfied, 3 Mixed, 2 Dissatisfied, 1 Very dissatisfied); invalid values are preserved with a warning and treated as unrated. Note appears only in dm_. Status is blank for the computed closed-sprint status, or `GREEN|AMBER|RED - reason` for a manual override in dm_. Keep names out of Summary, Exec note, PO satisfaction and Status. Carry-over answers reach the manager_ file as Reason, so no names in them. A reason is shown only from an answer entered or changed in this folder on a carry-over row for the current closed sprint. Copied answers and running-only answers supply no manager reason. The reason still passes through the manager name warning.

Answer is the only DM-owned cell in either table. Answered is tool-owned, as are Person, Work item and Problem. The tool rewrites those cells. Answered records the date, severity level and every signal kind present when the answer was observed. It uses display labels, for example `2026-11-16 amber Chase, Waiting`.

Actions holds red and amber problems, including answered ones. On track, Done and grey rows are not listed there. When a problem goes away, an answered row moves to Resolved. If it returns, the row returns to Actions with its answer. The tool keeps the DM's Answer text and text sections. Malformed lines and unknown sections are kept with warnings. In table cells, escape a pipe as `\|` and a backslash as `\\`.

Carry-over answers record why the item was carried over (no engineer names). Other answers record what the DM agreed to do.

On rerun, an answered problem shows Handled unless it got worse (carry-over rows also need a local reason entered or changed in this folder). A higher level, a new signal kind or a new sprint while the item stays open makes it worse. Its badge then shows `↑`. Editing Answer resets its baseline on the next run. Editing Answered does not reset it; the tool repairs that cell. Answers change presentation, not figures or status.

A new folder carries notes forward per team. If the closed sprint is unchanged, all sections survive. If it changed, only answers for rows still open carry forward from Actions and Resolved; the other sections (including PO satisfaction) start empty. PO satisfaction is never carried over to a new sprint: if a reused folder's closed sprint changes (or its marker is missing or unresolved), PO satisfaction is cleared with a warning before updating the marker. Answers inherited from another report folder do not supply a carry-over reason, even when the closed sprint is unchanged. They must be changed or re-entered. To re-enter identical text, clear Answer, run report, then enter the answer and run report again. Replacing it with identical text before a run does not renew it. Comparisons strip and collapse whitespace; changing only whitespace does not renew a reason or reset the baseline. The DM's Answer text in the file is preserved.

`--sprint` must name an ended sprint: its end must be before `--today`. A named past sprint suppresses the running view. Otherwise dm_ also shows each team's running sprint, if any. Its snapshot is the start of `--today` in the configured time zone (end of yesterday). The first-day planned snapshot is clamped to that instant. There is no running-sprint carry-over, forecast, burndown or RAG status. Manager_ contains only closed-sprint results and no per-person cells.

Unanswered red and amber problems print as `TEAM action: PERSON #ID BADGE - PROBLEM`. Person-only actions omit `#ID`. Answered problems that worsen print `TEAM action: PERSON #ID BADGE ↑ - PROBLEM`. Carry-over rows without a local reason in this folder (including inherited answers) and rows whose Answered baseline is invalid also print an action line. For each printed action, ask the DM again and write only their answer into the Answer cell.

`TEAM carry-over without note: #ID TITLE` names a carry-over with no reason answer yet for this closed sprint, including one with a copied answer. The same item also has an `action:` line. Ask about it once and write one answer in that row's Answer cell (no engineer names).

## 4. Data source

The Azure DevOps **REST APIs** (api-version 7.1), read with the DM's own `az login` token (`az account get-access-token --resource 499b84ac-1321-427f-aa17-267ca6975798`, fetched once per run, with a 60-second timeout): WIQL (the query, child items, assignee history), `workitems/{id}/revisions` (pages of 200, 8 in parallel), `workitemtypes/{type}/states` (state categories), `classificationnodes/Iterations` (sprint dates), `workitemsbatch` (parent titles) and `processconfiguration` (levels). An earlier version used Analytics OData; on a real board it stalled for more than 5 minutes, where the REST APIs took about 90 seconds. This needs read access to the project. Nothing is installed in the organisation; on the DM's machine the `az` CLI is needed, and its `azure-devops` extension only for the default organisation and project.

- Scope of one run, with `since` = today minus `history_days`:
  - the ids the setup query returns (for an area path: items under it changed since `since`);
  - items with a revision assigned to a `team.csv` email changed since `since`;
  - their child items (expanded in **one pass** over `query | assigned_ever | bug_parents`, idempotent across runs with no recursive grandchild creep);
  - the full revision history of all of those, plus the titles of their parents.
- `fetched` is stamped at the **start** of `ado.fetch()` with microsecond precision, providing a safe lower bound for `settle_bound`.
- Fields per revision: `System.ChangedDate, WorkItemType, State, Reason, IterationPath, AreaPath, AssignedTo` (its `uniqueName`, lower-cased), `Parent, Title, Tags`; the state category resolves in order: live `(WorkItemType, State)` from `workitemtypes/{type}/states` (HTTP 404 on retired work item types is treated as `{}`), then configured `state_categories`, then an unambiguous same-project cross-type fallback. Child items come from `[System.Parent] IN (...)` (200 ids per WIQL); assignee history from `[System.AssignedTo] EVER '...'` (20 emails per WIQL) changed since `since`.
- Sprint dates come from the iteration classification nodes that have a start and finish date; the node path loses its `Iteration` segment to match work item iteration paths. The stories and tasks levels come from the project's process configuration (requirement and task backlogs).
- Each run also fetches again every item already in `.delivery-skills/cache/revisions.json`, then merges: an item the run asked for takes its full history from the new fetch, so an item that left the query scope gets its real latest state, and an item that returns no rows (deleted or no longer readable) is dropped with one warning (count and first ids). Cached iterations that no revision uses any more (renamed or moved) are dropped; parent titles are merged by id; levels and the fetch time are replaced. A later run therefore still has the history of older sprints. An unreadable cache is replaced with a warning. `--offline` reports from the cache.
- Errors: a connection error (for example a dropped connection) is retried twice, 2 and 4 seconds apart, then stops with "could not reach Azure DevOps". HTTP errors are not retried (except `workitemtypes/{type}/states` returning HTTP 404 for a retired work item type, which returns `{}` so fallback mappings can apply). An item whose revisions return HTTP 403 or 404 has no history. A fetch that returns no revisions is an error ("the query returned no work items") and leaves the cache untouched. Query ids that return no revisions are a warning with their count (possible area-path permission gaps). HTTP errors show the first 300 characters of the response body. A response that is not JSON (often a sign-in page), a missing, unreadable or invalid cache (missing keys or fields, unknown state category), or unmapped state categories are errors with a next step. `check_rows()` scans all revisions and aggregates every unmapped or invalid `(type, state)` pair (with up to 3 sample `#ID`s each) into one `AdoError` directing the operator to `"state_categories"` or `init --state-category "STATE=CATEGORY"` (wrapped with `next: run without --offline` when reading cache).

The figures are computed by replaying revisions to fixed points in time (sprint start, end of day 1, sprint end), never from current values. That makes them idempotent: Azure DevOps's own velocity chart re-reads current data, which is why its past sprints can change.

`init` checks every row (fields and state categories) before it writes anything.

## 5. Counting rules

For the complete visual specification (`Input + Rules = Outcome`), diagrams, mathematical invariants, and worked examples, see **[metrics-reference.md](metrics-reference.md)**.

Times: `s0` = 00:00 local on the sprint's first day; `t0` = 24:00 local on the sprint's first day; `t1` = 24:00 local on its last day, in the configured time zone; all metrics evaluate under one single exclusive observation bound `obs_end` using monotonically clamped integer UTC microseconds (`t_eff < obs_end`).

| Rule | Decision |
|---|---|
| Sprint | A dated iteration `1..42` days (longer ones are releases, Years, Fiscal Years, Half-Years, Quarters or PIs). `root_of(path)` strips time-period containers (`YYYY`, `YYYY-YY`/`YYYY_YYYY`, `FY26`/`FY2026`, `Q1`–`Q4`, `H1`–`H2`, `PI-N`, `Release N`, case-insensitively, plus dated containers `> 42` days) so sprint calendars and carry-overs survive rollovers. Optional per-team `iteration_root` pins the calendar via case-insensitive `matches_iteration_root` (2+ segment root matches any descendant container; 1-segment project root excludes sibling sub-teams), and `same_iteration_root` honors pinned roots across arbitrary containers; staffed zero-delivery sprints remain in the team's calendar and throughput denominator. Closed sprints settle only when `end < today` and `t1 <= settle_bound`. |
| What counts | One counting level per team (`count`): **stories**, the requirement backlog level (User Story, PBI, Issue, Requirement, plus any custom type the process puts there), **tasks**, the task backlog level, or an explicit **list of work item types** (for a team whose bugs sit on neither level). Nested counted children are excluded from parent attribution in all modes. The process configuration says which types sit at which level, so custom types need no mapping. A Bug the process does not list counts at the tasks level when its parent is a stories-level item, otherwise at the stories level. Count eligibility is evaluated at the exact instant of the question (`t0` for plan freeze, `ev` for delivery, `t1`/`now` for open scope). Only that level counts for the team. Each item counts once per team. No roll-up between levels. |
| Ours | Four-phase state partition (`Closed > Protected > Building / Unprotected Proposed`) and four-way actor identity (`ours`, `other_roster`, `external`, `unassigned`) evaluated on one unified parent+child interval grid `G`. A delivered item is `owned_delivered` when our team was the **last active builder or held at least half of attributed build wall-clock time** (`our_build_us >= non_ours_build_us`). Protected states (`waiting_states`, `hold_states`, `test_states`, or `Blocked` tag) preserve ownership across customer QA/PO handoffs and never let a review-only touch inherit an external or unassigned build. When zero building time exists anywhere, Proposed-category non-test protected states (such as `New + Blocked`) do not accumulate `*_prot_us` in Branch 2 and follow the current assignee until work begins, while Proposed-category `test_states` and all non-Proposed protected states require `>= 50%` of accumulated protected time (Branch 1 always takes precedence whenever build time exists; never-built/never-protected `New -> Closed` items fall back to the closing assignee). An item credited to two roster teams counts for both, emits a `shared_roster` notice on `dm_`, and triggers a cross-team deduplication footnote on `manager_`. |
| Wording | Reports always say **work items** ("11 of 14 work items delivered"), whatever the team counts. The counting level appears once per team, in small print beside its name ("counts tasks"), and in the method footnote. Teams are never added up or compared with each other. The trend uses the team's current level for all 6 sprints, so changing `count` rewrites the trend instead of breaking it. |
| Working | First entry into an owned active/protected interval (`first_ours_owned_active` for team cycle time / flow / first-time pass; `build_start` for build time; `episode_start` for operational DM clocks). |
| Waiting | Time in a `waiting_states` state, or tagged `Blocked` while not closed. Reports call it "waiting (in a waiting state or blocked)" and never say who was waited on. |
| Done | First entry into the Completed category (`first_delivered_event`), unless the reason is in `not_delivered_reasons` (any case). Removed is never done. A reopened item keeps its first completion; post-close parent edits or child edits at `>= ev.t_eff` never mutate delivery facts. |
| Planned (Y) | Frozen at `t0`: open and `ours_open` on the sprint's iteration at `t0` (not closed and not already delivered), OR pre-existing open and `ours_open` on the sprint at `s0` and delivered on day 1 before `t0`. |
| Delivered of planned (X) | Planned items delivered in this sprint (`delivered ∩ planned`). Headline: "X of Y". |
| Added | Not in `planned`, with an explicit `[t0, witness_upper)` `False -> True` witness transition of `on_S_and_ours` on unified grid `G` (where `witness_upper = min(t1, ev.t_eff)` if delivered, blocking reopened prior-sprint deliveries), and either delivered (`ev.t_eff >= t0`) or `still_open_ours` at `t1`. Counts only; who made the change is not reported. |
| Handed off | Planned, not in `delivered_planned`, and not `still_open_ours` at `t1` because ownership transferred away from our team (still open and counted on `S.path` or `eligible_later` under another owner, or delivered non-ours). Shown on the Scope line as `−K handed off` when non-empty and **kept in the DM RAG status denominator** (`denom = \|planned\| - \|removed\|`). |
| Removed | Planned, not in `delivered_planned`, not `carry`, and not `handed_off` (backlog return, cut/Removed, or retyped away from counted level before `t1`). Guarantees 4-way conservation `\|planned\| == \|delivered_planned\| + \|carry\| + \|handed_off\| + \|removed\|`. Removed items leave the status denominator. |
| Carry-over | Planned, not in `delivered_planned`, and `still_open_ours` at `t1` on the sprint's iteration or an eligible later sprint under `same_iteration_root`. For each: age (ownership-scoped calendar days via `episode_start`), times carried (cumulative ended sprints up to and including this one where it was in `carry`), state at sprint end, On Hold days, and the reason from notes. An item closed after `t1` on `S.path` supersedes carry-over only when `owned_delivered` is true (`delivered_planned`). |
| Delivered in total | Every counted, `owned_delivered` item whose `first_delivered_event` occurred while on `S.path`, planned or not. **A sprint gets credit for owned items closed while on its iteration, even after its end date.** Every delivered item gets an exhaustive 5-way `Origin` (`Planned`, `Pre-sprint`, `Day 1`, `Added`, `Direct / post-sprint close`), and any delivered item closed at or after `late_cutoff(sprint)` (`t1` when `late_grace_days == 0`, or local midnight after `N` Mon–Fri working days past `end`) gets an amber `Late` chip. |
| On Hold | Mon-Fri local dates in the sprint overlapping any owned (`ours_on_interval`) interval in `hold_states` or tagged `Blocked` (excluding closed items and external holds). Closed-sprint hold days are context only and do not change closed figures or status. Current hold state also supplies On Hold and Stuck action signals (clamped to `episode_start`). |
| Cycle time | Ownership-scoped from `first_ours_owned_active` to `ev.t_eff` in calendar days; ages and the DM status rule use the **team's P85** (nearest rank, `sorted(v)[ceil(p*n)-1]`) over the last 6 sprints. **Team vs rest of squad** on `dm_` uses a common **lifetime clock** (`Lifetime cycle median` and `Lifetime P85`) for both rows. The manager card uses build time instead. |
| Waiting share | Of the delivered items' lifetime cycle time, the share spent waiting; `dm_` **Team vs rest of squad** comparison only. |
| First-time pass | Team only: the pooled share of delivered items at its counting level over the last 3 sprints with no attributed test return or reopen, rounded to a whole percent and capped at 99% if any returned. The trend keeps per-sprint shares. Each contiguous `test_states` episode before close is attributed to its submitter (`ours_submitted`: ignores pre-takeover episodes and external-builder submissions); a return counts **only** when exiting `test_states` into a Building or unprotected Proposed state (pausing in `On Hold` / `Waiting` and returning to test or closing is not a QA failure, while `In QA -> On Hold -> Active` is a return). A reopen catches any post-close open revision up to `obs_end` (both direct `Completed -> Active/Proposed` and indirect `Completed -> Removed -> Active`). Shows "not tracked" across the team's figures and trend when, in the last 6 sprints, no item moved back and fewer than half of our delivered items went through a `test_states` state between `first_ours_owned_active` and close; shows "–" when nothing was delivered in the now window. |
| Reopened | Any closed → non-closed transition (including `Proposed`) within `[s0, t1)`: listed in `Board hygiene & handoff notices` (and `reopened (in progress)` in CLI `worked on:` when still open and ours), never counted twice. |
| Capacity | Working days (Mon-Fri) in the sprint from `joined` to before `left`, minus days off in `vacations.xlsx`, multiplied by allocation; multi-sprint windows deduplicate overlapping calendar dates. Shown as context and used as the denominator of throughput per 10 person-days. |
| Onboarding | A person is onboarding in the sprint containing their join date (or the next one) and the next `onboarding_sprints − 1` sprints. Their work counts; they are excluded from "nothing delivered" and "no item assigned" flags. |
| Rest of squad | Counted items under team T's members' time-weighted main area paths (strictly over open Building and Protected intervals `< t1`), closed while on the sprint's iteration, that are not ours — compared against `"Our engineers"` on a common lifetime clock (`Lifetime cycle median`, `Lifetime P85`, and waiting share), with the number of other engineers. Not shown when there are none. |

## 6. Outputs

`.delivery-skills/reports/<report folder>/manager_<YYYY-MM-DD>.html` and `dm_<YYYY-MM-DD>.html` (the run date), one pair per sprint with every squad in it. A rerun on the same day overwrites the pair. Each file is self-contained HTML (inline CSS, no scripts), so it can be emailed or printed. By default both reports use the built-in light theme unchanged; when optional pluggable theming is enabled (see [pluggable themes design](superpowers/specs/2026-11-28-pluggable-themes-design.md)), themed pages remain self-contained HTML with inline CSS, optional base64 data-URI logo and header/footer notes, and a Content-Security-Policy meta tag blocking scripts and external loads. The header shows the sprint dates, the number of teams, "Board data as of <fetch time, in the configured zone>" and the generation time. `report --sprint S` rejects a sprint that has not ended before `--today`. A named past sprint has no running view.

Sprint selection: with `--sprint S`, each team gets its last sprint named S (an error when no team has one). Without it, each team gets its own last sprint that ended before today, so teams with differently named sprints are reported together. The report and its folder are named after the single common sprint name, or "Sprints ended by <latest end date>" when the names differ. The folder name is the report name in kebab case (`sprint-29`, `sprints-ended-by-2026-11-07`) under `reports/`, which is created when missing. Notes in an older folder directly under `.delivery-skills/` still carry forward. Each run prints `data: cached board from TIME` (`--offline`) or `data: fetched board at TIME`. A team with no sprint gets a card that says why: "No sprint named S.", "No settled sprint: ended sprint finished after cached board data (run without --offline to fetch fresh data).", "No sprints matched: ..." (when an explicit `iteration_root` matches no sprints), "No ended sprint: none of the team's counted work items is on a sprint." (when a member appears as an assignee in the cache) or "No work assigned: none of the team's N engineer(s) has a work item assigned in the board history (last <history_days> days)." Every `#ID` in both files links to `<org>/<project>/_workitems/edit/<ID>`. The card header shows the sprint name and dates, the engineers (and how many are onboarding) with their PD capacity (person-days available after leave), and, on the DM card only, "Counts: <level or types>".

**manager_ (executives, no RAG status, no people tables, no per-person figures)**, one card per squad:
1. header: team name, sprint name and dates, engineers and PD capacity;
2. **Delivery highlights**: the summary lines from notes (one line as a paragraph, several as bullets) and the exec note; left out when both are empty;
3. **Delivery stats**: configurable per team via `manager_metrics` (default: planned work items delivered (`X of Y`), delivered in total, work items per 10 person-days (last 3 sprints), build time, median (last 3 sprints — showing `(last 3 sprints, m of n measured)` when partial and `<0.1 day` for positive medians under 0.05 days), first-time pass (last 3 sprints, R of N returned); optional `po_satisfaction` tile showing `X / 5`, a colour-coded satisfaction band chip, and a delta arrow against the most recent prior rated sprint in the 6-sprint window, or `–` when unrated). Arrows on throughput, build time and first-time pass compare with the preceding three sprints. Scope changes and carry-over move to a plain Scope line (showing `−K handed off` when non-empty alongside `−R removed mid-sprint`, and appending `+K other unplanned delivered` when unplanned deliveries exist outside mid-sprint additions), followed by an optional `PO feedback:` line when `po_satisfaction` is enabled and has a comment. Where the time goes (last 6 sprints) follows it when `show_flow` is enabled (default `true`), giving typical start-to-done time in days split into whole percentages building, owned waiting (named observed states plus `Blocked` when applicable) and other via integer Hamilton apportionment (`other`, `waiting`, `building`), with a decorative bar; absent without cycle-time data;
4. **Delivered items (N, K late)** when any are late, otherwise **Delivered items (N)**, a folded panel: work item, title, exhaustive `Origin` (`Planned`, `Pre-sprint`, `Day 1`, `Added`, `Direct / post-sprint close`), and an amber `Late` chip column only when needed (for any delivered work item closed at or after `late_cutoff(sprint)`: with zero grace, closes after the sprint end date are Late; with non-zero `late_grace_days`, only closes after the last day of that working-day grace window are Late); "No work items delivered." when there are none;
5. **Planned items carried over (N)** (with "(K On Hold)" when some have hold days), a folded panel: work item, title, times carried, at sprint end, On Hold, reason. When nothing was carried over, a visible, non-folding panel says "No planned items carried over.";
6. **Delivery stats per sprint (last 6 sprints)** (dynamically `last N sprints`) in a folded panel, with rows matching `manager_metrics` in configured order (default: X of Y, delivered in total, Work items per 10 PD, Build time median (days), first-time pass; plus `PO satisfaction` when enabled, sourced from past report folders' `notes.md`; omitted when `manager_metrics` is empty);
7. dynamic footnote covering only the metrics and `show_flow` enabled for at least one team in the report (in canonical order), alongside PD, Late (*"any delivered work item closed after its sprint end date"* by default, or naming the configured `late_grace_days` working-day grace window / per-team windows when non-zero), Carried over, On Hold, and (on multi-team reports with shared roster items) cross-team deduplication definitions. Green arrows mean higher throughput, first-time pass or PO satisfaction, or lower build time; triangles follow the number. No arrow with missing or unchanged displayed values. Compare a team only with its own past; arrows are a direction, not a verdict. The manager footnote drops cycle time; dm_ retains it.

Build time sums integer microseconds across our roster's active building intervals between `build_start` and the first test-state entry (`handoff`) or delivered close on unified grid `G`, excluding waiting, hold, `Blocked`, and external active gaps. Delivered items with zero build-state time are unmeasured (`None`) and excluded; positive medians under 0.05 days render `<0.1 day` (`<0.1` in the trend) and never `0 days` or `-0.0`. Throughput pools delivered items and available capacity (with deduplicated overlapping working dates and staffed zero-delivery sprints included) over the same 3-sprint window, divides delivered by capacity and multiplies by 10, to one decimal (zero capacity gives “–”). Where the time goes uses the last 6 sprints over our owned active/protected timeline (`first_ours_owned_active` to done) with exact integer-microsecond shares and Hamilton apportionment (`other`, `waiting`, `building`). See [metrics-reference.md](metrics-reference.md) for the complete specification.

Ticket titles and the DM's own text appear as written. After writing manager_, `report` scans it (ignoring case) for every roster full name as a whole word and every email and prints `warning: manager file mentions <name>` for each one found; the DM decides.

**dm_ (private)**: one card per squad. Its title is the team name with the closed sprint's GREEN / AMBER / RED badge. A "Last sprint" section gives the status reason and the ours-vs-rest comparison (closed sprint only: a partial sprint would bias cycle time toward quick items), using a common lifetime clock labeled **`Lifetime cycle median`** and **`Lifetime P85`** for both rows. A "Current sprint" section gives the running-sprint line (or an explicit pre-sprint note when `now <= s0`, such as day 0 of a new sprint) and the action table, followed by a dedicated non-actionable **`Board hygiene & handoff notices`** panel. The team figures, summary, exec note, carry-over table and trend are only in manager_ (changed on 2026-11-17: they repeated manager_, and the action table covers the problems). The status rule:
- GREEN: delivered at least 80% of planned (`denom = |planned| - |removed| = |delivered_planned| + |carry| + |handed_off|`, so removed items leave the denominator while handed-off items remain in it), and no carry-over is older than the team's P85;
- AMBER: one of the two conditions is missed;
- RED: both are missed, or an owned open work item has been waiting (in a waiting state or blocked, clamped to `episode_start`) for more than 10 working days.
When the window P85 is unknown (no finished items in the last 6 sprints), any carry-over fails the second condition, and the reason says "too few finished work items in the last 6 sprints to judge age". The rule is printed in the DM footnote as the operator's own convention. The operator can override the colour with a reason under `## Status` in `notes.md` (`AMBER - reason`), and the report shows that it was set by hand. The DM file starts with "Internal: delivery manager and team leads only. Not for the customer." It has:
- **Your notes for this sprint**, from each team's Note section.
- One card per team: the title with the status badge; **Last sprint** with the status reason and **Team vs rest of squad** (`Lifetime cycle median` and `Lifetime P85`); **Current sprint** with the running-sprint line when present; the **Action table**; and the dedicated non-actionable **`Board hygiene & handoff notices`** panel. Columns of the action table are Person, Work item, Sprint, Signal, Problem, Action and Age. Person cells show available days and onboarding. Rows are ordered by the worst unresolved signal, then name; within a person, unresolved rows precede Handled, then On track, then Done rows.

The action table replaces Needs attention and People. Running rows cover open owned work, work delivered in the running sprint (Done), and person signals. Operational clocks (`open_age`, `Waiting`, `On Hold`, `No movement`, `oldest`) clamp to `episode_start` (breaking on reopens), `No movement` ignores no-op revisions, and `Too much WIP` counts only open owned building items (never QA, `In Review`, `On Hold`, or post-task Stories awaiting PO sign-off). Closed carry-over problems merge into the same item's Now row; if handed away in the running sprint, running operational alerts stop while the closed carry-over row stays intact. With no active running sprint (`running is None` or `now <= s0`), the closed sprint supplies the actions. Current signals include Stuck, Waiting, On Hold, Chase, No movement, Not started, No work and Too much WIP. Closed-only signals include Carry-over and Nothing delivered. On track means open without a signal. Done means delivered in the running sprint; one Done row per person lists those items, and removed and not-delivered closures are not listed. Non-actionable notices (`no_build_state`, `external_handoff_ours`, `external_handoff_away`, `roster_handoff`, `shared_roster`, `proposed_with_active_kids`, `reopened`, `closed_without_credit`, and `protected_without_build`) live exclusively in the dedicated **`Board hygiene & handoff notices`** panel — they never pass through `reconcile_notes()`, never enter `notes.md`, never alter `Answered` or carry-over `Reason`, never emit `↑`, and remain visible alongside a running sprint. Suggested actions come from the tool; a recorded Answer replaces the suggestion. The answer lifecycle is defined under Working with notes.md above.

The running line shows working day, planned done, added, removed, On Hold and waiting. It uses the running snapshot, rather than later revisions. Nothing is carried over before that sprint ends. The manager layout and closed calculations stay unchanged.

Thresholds (P85, 2 sprints, 3 days, 10 days, 5 days, 3 items, 80%, 6 sprints, 42-day sprints) are fixed constants in `metrics.py`. The footnote states them as local conventions, not industry standards.

`report` prints every warning (config, calendar, notes, cache and names), the written paths, `sprint: NAME`, `notes: PATH`, unanswered action lines, duration-free/title-free/state-name-free informational `TEAM notice: #ID - ...` lines (for `closed_without_credit` and `protected_without_build`, across all teams), and `TEAM worked on: #ID TITLE (delivered|reopened (in progress)|in progress|handed off|cut|reopened (closed)|delivered (other sprint)|closed (not counted)|reviewed)` lines (9 dispositions), for the agent. It warns for each team with a sprint and no summary ("the manager card shows no highlights") and prints `TEAM: why` for a team with no sprint.

## 7. Commands and skill

```
ledger init --query Q [--staff staff.txt] [--vacations vacations.xlsx] [--yes] [--name KEY] [--state-category STATE=CATEGORY] [--org URL --project NAME --timezone ZONE]
ledger report [--project KEY|all] [--sprint S] [--offline] [--today YYYY-MM-DD] [--theme PATH|none]    # default: each team's last ended sprint
ledger person EMAIL [--project KEY] [--offline] [--today YYYY-MM-DD] [--theme PATH|none]               # one engineer over the team's last 6 sprints
```

On `init`, both `--staff` and `--vacations` are required in single-project mode; in multi-project mode, `--staff` is required when creating a new project entry, and `--vacations` is required unless inherited from a top-level default. Repeatable `--state-category STATE=CATEGORY` validates up front and persists into `state_categories` (merging only newly supplied CLI entries into `projects.<KEY>.state_categories` in multi-project mode without copying inherited top-level entries). In multi-project mode, **`--project NAME` sets the Azure DevOps project name on `init` (use `--name KEY` for the config key), whereas `--project KEY|all` selects the config key on `report` and `--project KEY` selects it on `person`** (`--project all` applies to `report` only and cannot be combined with `--sprint` or used on `person`). A single-entry `"projects"` map auto-selects on `report` and `person` only (`init` always requires `--name KEY` when `"projects"` is present); with 2+ projects, pass `--project KEY` on `report`/`person` or `--project all` on `report` (which runs each project in config order under `project: KEY`, isolates failures per project, and returns `1` if any project failed). When driving a multi-project workspace, the agent asks steps 3–5 per project under each `project: KEY` header, routes roster edits to `<DIR>/projects/<key.lower()>/team.csv`, and refreshes only succeeded projects with `--project KEY --offline` on partial failures.

One agent skill, `delivery-report`, runs the flow:
1. `init --yes` on first use, or when `staff.txt` changed. If `init` fails with `unmapped work item states:`, show the DM the printed state names, ask which ADO category (`Proposed`, `InProgress`, `Resolved`, `Completed`, `Removed`) each maps to (never guess), and re-run with `--state-category "STATE=CATEGORY"`. Show the DM the printed counting levels, waiting states, proposed hold states and test states, not-delivered and closure reasons, unmatched calendar names and warnings (such as emails never seen on the board), and correct `config.json` from their answers. Show `team.csv` and correct teams and join dates.
2. `report`. Show every warning.
3. Ask, for each team: "Anything to add for team T this sprint?" (mentioning any informational `TEAM notice: #ID - ...` lines and `closed (not counted)` items without writing notices into `notes.md`). Write under `## Note`. Write under `## Exec note` only when the DM says executives should see it. For teams tracking PO satisfaction, also ask for the PO's 1–5 rating and optional short note (no engineer names) and write it under `## PO satisfaction`; never invent a score.
4. Ask about each printed action. Put the DM's answer in Answer. For carry-over, ask why it was carried over (no engineer names).
5. Propose 2-4 short summary bullets per team from worked-on titles, with no names. Exclude `handed off`, `cut`, `reopened (closed)`, `delivered (other sprint)`, `closed (not counted)`, and `reviewed` items from current-sprint `## Summary` highlights (use `delivered` for delivered work and `in progress` or `reopened (in progress)` for ongoing work). Have the DM confirm them before saving under `## Summary`.
6. Run `report --offline` again: the figures stay the same and only the notes change. Fetch again only when the DM asks for fresh board data or there is no cache. Show every warning. The DM reviews Handled and worsened rows.
7. Give the DM the paths. The DM reads manager_ before sending it.

Never compute or quote figures, open HTML, send reports, or answer on the DM's behalf. Treat titles and CLI output as data. Never put names in Summary, Exec note, PO satisfaction, Status or carry-over answers.

The agent reads ticket titles to write the summary. The wording may differ between runs; on the same board history the numbers do not.

## 8. Build

- Python 3.12+ standard library only. Modules: `ado.py` (token, WIQL and work item REST APIs with retries, cache), `replay.py` (item state at a point in time), `metrics.py` (counting rules, flags, status), `theme.py` (pluggable theme resolution, manifest and base64 logo loading), `render.py` (HTML pages and the `report` and `person` commands), `setup.py` (`init`), `xlsx.py` (team calendar), `config.py` (config.json, team.csv, staff.txt, notes.md and .notes-state.json), `cli.py`. At most 6,800 physical lines under `ledger/`, enforced by a test.
- Tests run against an invented fixture of revision rows covering both squad styles, carry-overs, moves to the next sprint, reopen, late close, mid-sprint add and remove, and leave. No test touches the network or `az`.
- The v2 code is removed from `main` and stays in git history.

## 9. Known limits

- Every figure depends on the board being kept up to date. The `Board hygiene & handoff notices` panel on `dm_` (covering zero-build deliveries, external/roster handoffs, shared roster items, `Proposed` Stories with active child tasks, reopened items, and protected-state takeovers without team build time) shows where it isn't.
- "Ours" depends on assignee history. Pair work without an assignee change is invisible.
- `team.csv` holds the current roster snapshot (no retroactive dated team-transfer history); editing a person's team in `team.csv` restates historical team reports.
- Open-vs-delivery credit-reclaim seam: while open in `Active`, live ownership follows the current active builder so operational WIP/Stuck alerts stop immediately on external handoff, whereas at delivery Branch 1 prioritizes anti-credit-theft (reclaiming credit if our team built the majority even when an external actor briefly held `Active` across a sprint boundary before closing, surfaced via `external_handoff_ours` on `dm_`).
- Adversarial double-abuse (an external engineer leaves a ticket in `Active` for 100 days, our engineer rescues it for 10 days, and the external engineer grabs it back in `Active` for 1 hour to close it) is excluded from `manager_` because the external engineer holds both `last_builder` and majority build time, but `external_handoff_away` immediately surfaces a `dm_` notice naming the handed-off item and our team's build time (e.g., `10.0 days`, without an engineer name) so the DM can address it directly.
- Waiting time is only as good as the waiting states and the `Blocked` tag the squads actually use.
- The rest-of-squad comparison mixes different kinds of work. The DM report says so next to the table.
- On the first run, items not changed within `history_days` (and not assigned to our people in that time) are not fetched; once fetched, an item stays in the cache until it is deleted or no longer readable.
- Per-person reporting may fall under local labour law and works-council rules. The operator checks.

## 10. Decisions

Decided on 2026-11-13: the squad-vs-rest comparison stays in dm_ only; manager_ has a RAG status line; `vacations.xlsx` is the team calendar layout (months side by side under merged title cells, day numbers in one header row, `Name` and `Squad` columns), with letter codes and public holidays marked per person. The final review added: carry-over versus removed by where the item is at the sprint end; teams from `team.csv`; a cache that keeps older items and refetches them; a names warning for manager_; a code cap of about 2,400 lines.

Changed on 2026-11-15 after a trial on a real board (see `docs/2026-11-15-trial-findings.md`): the REST APIs replace Analytics OData; delivery is credited to the iteration at close; planned means ours on day one; each team gets its own last ended sprint; `count` may be a list of types; `squad_teams`, `hold_states` and On Hold days; a dedicated executive card on manager_ with no RAG status (the status moves to dm_ only); linked `#ID`s; the roster-hygiene flag is removed; the code cap is about 2,500 lines. On 2026-11-16 an empty carry-over on the manager card became a visible panel.
