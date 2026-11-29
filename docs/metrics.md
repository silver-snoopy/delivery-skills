# How Delivery Ledger counts your team's work

This guide is for delivery managers (DMs), team leads and engineers. It explains every figure in the reports in plain words, so you can explain them to your people. The exact rules, formulas and edge cases are in [metrics-reference.md](metrics-reference.md).

## The idea

Your engineers often share a board with customer engineers and other vendors. Delivery Ledger reads the history of every work item in Azure DevOps. For each item it decides one thing: is this the team's work? Then it counts only the team's work.

In this guide, *the team* means one team of the DM's portfolio, as listed in `team.csv`. A *team engineer* is a person on that list. Everyone else is *outside the team*: customer engineers, other vendors, and your other teams.

The rules protect your team in two directions:

- Other people's delays do not land on your team. If someone else left a ticket idle for 60 days and your engineer then finished it, those 60 days are not in your figures.
- Other people cannot take credit for what your team built. If an outside engineer closes a ticket your engineer built, the delivery still counts for your team. The only exception: the outside engineer built for longer than your team and was also the last one building it.

## Board habits for engineers

The tool sees only what the board shows. Three habits keep the figures true:

1. When you start real work on a ticket, move it to Active (or your board's building state). Do this also for a ticket that you take over from someone else.
2. When you give the ticket to review or QA, move it to that state. Review time is not build time, and build time stops for good when the ticket first enters a QA state.
3. When you wait for someone, use the waiting state, On Hold, or the `Blocked` tag. Waiting time is not build time.

A real example: an author held a ticket for 60 days. A team engineer took it over in `In Review`, worked on it for 5 days, and closed it without moving it to Active. The team never built it, and the author held it far longer, so the tool gives the team no credit. If the engineer had moved it to Active before closing it, even for a short time, the engineer would be the last builder. Then the delivery would count for the team. A move after the close does not help.

## Who gets credit for a closed item

![Who gets credit](diagrams/who-gets-credit.drawio.png)

The tool asks these questions in order:

1. Did anyone work on the item in a building state, such as Active?
   - If the team never built any part of it, it does not count. A review never takes credit.
   - If the team built some of it, it counts in two cases. A team engineer was the last one building it, or the team built for at least as long as all outside builders together.
2. Did nobody build it, so it only sat in review, QA, hold or waiting states? Then it counts when the team held it for at least half of that time. Time with nobody assigned counts as time the team did not hold it. The delivery counts, but its build time is not measured.
3. Was it never built and never in those states (for example `New -> Closed`)? Then the people assigned at the close decide. If any of its tasks has an assignee, the tasks decide. Otherwise the item's own assignee decides. It counts when one of those people is a team engineer.

Three more rules:

- If a team engineer built a ticket and gives it to a customer QA tester or a PO in review, QA, hold or `Blocked`, it stays with the team.
- Time in the backlog, for example `New` with the `Blocked` tag, does not count as review time.
- Building time with nobody assigned is not an outside builder in rule 1. But it still makes the item built, so a team that never built gets no credit.
- An open ticket belongs to whoever builds it now. If an outside engineer takes over an Active ticket, the team engineer stops getting work-in-progress and stuck alerts at once. If that outside engineer then closes it, the delivery still counts for the team when the team built for at least as long as all outside builders together.

Each team counts one level of work item, such as stories or tasks (`count` in `config.json`). Each item counts once per team. If a delivered item is reopened later, it never counts as a second delivery.

## A sprint at a glance

![A sprint at a glance](diagrams/sprint-at-a-glance.drawio.png)

The plan freezes at the end of day 1. An item is *planned* when it is on the sprint, open and owned by the team at that moment. An item that was on the sprint at the start and closed on day 1 is also planned.

At sprint end, each planned item is in exactly one of four groups:

| Group | Meaning |
|---|---|
| Delivered | Closed, and it counts for the team. |
| Carried over | Still open and still with the team, on this sprint or a later one. |
| Handed off | Another team or an outside engineer took it over. This includes items they closed. |
| Removed | Cut, sent back to the backlog, moved to a sprint outside the team's calendar, or changed to a type the team does not count. |

The four groups always add up to the planned number.

A ticket that closes on this sprint after the sprint end date still counts for this sprint. It gets an amber `Late` chip. If your team uses grace days (`late_grace_days`), the chip appears only after that many working days. Grace days change only the chip.

## The manager card

The manager card (`manager_` file) shows only closed sprints and no per-person data.

### The five figures

| Figure | What it means | Period |
|---|---|---|
| Planned work items delivered | How many planned items were delivered, as `X of Y`. | This sprint |
| Work items delivered in total | Every delivered item, planned or not. | This sprint |
| Work items per 10 person-days | Delivered items divided by available person-days, times 10. | Last 3 sprints |
| Build time, median | The typical hands-on building time of team engineers per item. | Last 3 sprints |
| First-time pass | The share of delivered items that nobody sent back. | Last 3 sprints |

Person-days are the working days (Monday to Friday) of each engineer in the sprint, minus leave, times their allocation. Only days from the join date up to the day before the leave date in `team.csv` count. A sprint with no deliveries still adds its person-days. If there are no person-days, the figure shows `–`.

Build time starts when a team engineer first builds the item. It stops when the item first enters a QA state (the `test_states` in `config.json`), or when it closes. Review, waiting, hold, `Blocked` and outside engineers' time do not count. Building that happens after a review but before the first QA state does count. An item that never entered a building state has no build time, so the tile says `m of n measured`. A median under 72 minutes shows as `<0.1 day`.

First-time pass counts an item as sent back when the team sent it to QA and it then went back to building or to the backlog. It counts directly or after a pause in hold or waiting. A pause that goes back to QA or to Closed is not a send-back. A reopen after close is also a send-back. QA rounds from before the team took the item over do not count.

The tile shows `R of N returned`, and it shows at most 99% when anything was returned. It shows `not tracked` when, over the last 6 sprints, nothing was sent back and fewer than half of the delivered items went through a QA state. It shows `–` when nothing was delivered.

PO satisfaction is an optional sixth tile. The PO gives a score from 1 to 5, and the DM writes it into `notes.md`.

### Arrows

The arrows compare the last 3 sprints with the 3 sprints before them, at the precision you see. Green means better: more items per 10 person-days, a higher pass rate, a higher PO score, or a shorter build time. Red means worse. No arrow means the value is missing or did not change. The PO arrow compares with the most recent earlier sprint that has a score, within the last 6 sprints.

Compare a team only with its own past. An arrow shows a direction. It is not a verdict.

### The Scope line

The Scope line explains how the sprint changed after the plan froze:

- `+A added`: items that came into the sprint after day 1 and were owned by the team.
- `−R removed mid-sprint`: planned items that were removed.
- `−H handed off`: planned items that went to another owner. This part appears only when it is not zero.
- `C carried over`: planned items still open and with the team at sprint end.
- `+K other unplanned delivered`: delivered items that were neither planned nor added, for example an item created already closed.

### Delivered items and carry-over

The delivered items list gives each item an Origin:

| Origin | Meaning |
|---|---|
| Planned | It was in the frozen plan. |
| Pre-sprint | It closed before the sprint started, on this sprint. |
| Day 1 | It came onto the sprint and closed on day 1, before the plan froze. |
| Added | It came onto the sprint after day 1 and then closed. |
| Direct / post-sprint close | It was created already closed after day 1, or it came onto the sprint and closed after the sprint end. |

The carry-over list shows how many times each item was carried, its state at sprint end, the On Hold days, and the reason that the DM wrote.

### Where the time goes

This line covers the last 6 sprints. It shows the typical number of days from the moment the team took an item on until it was done. Then it splits that time into three parts:

- Building: team engineers' building time before QA.
- Waiting: time in waiting states or with the `Blocked` tag. The line names the states.
- Other: QA, hold, time with people outside the team, rework after QA, and all other time that is not building or waiting.

The clock starts when the team took the item on. Earlier waits by other people are not in it. A team can turn this line off with `show_flow`.

### Trend and shared items

The trend table shows the same figures for each of the last 6 sprints. If one item is credited to more than one of your teams, a footnote warns you not to add the team totals together.

## The DM report

The DM report (`dm_` file) is private. It is for the DM and team leads, not for the customer.

### Status colour

The tool picks the colour in this order:

1. If the DM wrote a colour under `## Status` in `notes.md`, that colour wins. The report shows that a person set it.
2. If any open item of the team waited for more than 10 working days, the status is RED.
3. Otherwise the tool makes two checks:
   - At least 80% of the planned items were delivered. Removed items do not count here, but handed-off items do. So handing work away cannot make a sprint look green.
   - No carried-over item is older than the team's P85.

   Both checks pass: GREEN. One check passes: AMBER. No check passes: RED.

The team's P85 is a number of calendar days. Over the last 6 sprints, 85% of the team's delivered items took that many days or fewer, counted from when the team took them on. If there is no P85 yet, any carry-over fails the second check.

### Other DM views

- Team vs rest of squad compares the team's delivered items with other people's items in the same areas. Both rows use the same clock, from the item's first Active state to close.
- The action table lists problems such as Waiting, On Hold, No movement and Too much WIP. Too much WIP counts only items being built, never items in review, QA or hold. The clocks restart when the team takes an item on, so other people's waits do not count.
- The running sprint view shows the sprint that is in progress, as it was at the end of yesterday.

### Board hygiene and handoff notices

These notices are information only. They never go into `notes.md` and they never become actions.

| Notice | When you see it |
|---|---|
| `no_build_state` | The team delivered the item, but it never entered a building state. Its build time is not measured. |
| `external_handoff_ours` | The team delivered the item, and an outside engineer also built on it. This includes credit that the team kept after an outside engineer closed it. |
| `external_handoff_away` | During the sprint, an outside engineer took over an item that the team had built on or planned. |
| `roster_handoff` | The same, when another team on your roster took it over. It says whether that team counts the item. |
| `shared_roster` | Two or more of your teams get credit for the same item. |
| `proposed_with_active_kids` | A team that counts stories has a story still in `Proposed` while a team engineer works on one of its tasks. Consider `count: "tasks"` for that team. |
| `reopened` | A closed item was opened again during the sprint. |
| Closed without credit | The item closed on this sprint with no team build time. Before the close, the team held it without a break for 24 hours or more, in review, QA, waiting, hold or `Blocked`. It does not count for the team. |
| No team build time | The same pattern on the running sprint, before close. Ask the engineer: if this is real work, move it to Active now. |

Two known false alarms: a review that starts on Friday afternoon and closes on Monday passes the 24-hour limit. QA engineers who hold someone else's ticket in QA for 24 hours or more also appear.

## Examples

These examples use one team engineer (Maya), an outside engineer and a customer QA tester. The sprint runs from 2 to 13 November.

| Case | What happened | Result |
|---|---|---|
| Normal delivery | Maya builds it for 3 days and closes it. | Counts for the team. Build time 3 days. |
| Customer QA | Maya builds it for 3 days and gives it to customer QA. QA closes it 4 days later. | Counts for the team. Build time 3 days, because build time stops at QA. |
| Last-minute grab | Maya builds it for 3 days. An outside engineer takes it in Active for 2 hours and closes it. | Counts for the team, because Maya built for longer. Notice: `external_handoff_ours`. |
| Rescue | An outside engineer built it for 100 days, and QA sent it back twice. Maya takes it in Active, builds for 8 days and closes it. | Counts for the team, because Maya was the last builder. Build time 8 days. The old QA returns do not count. |
| Review only | Someone else built it or held it in review for about 60 days. Maya holds it in review for 1 day and closes it. | Does not count. Notice: Closed without credit. |
| Skipped Active | Maya moves it from New to In Review, holds it 5 days and closes it. | Counts for the team. Build time is not measured. Notice: `no_build_state`. |

## Questions people ask

My engineer worked on it for days. Why does it not count?
The team never built it in a building state. Either someone outside the team built part of it, or someone else held it in review or QA for more than half of the time. See [Board habits for engineers](#board-habits-for-engineers).

Why does the build time say `3 of 5 measured`?
Two delivered items never entered a building state, so they have no build time. They still count as delivered.

Why did an open item leave my engineer's list?
Someone outside the team took it over in Active. If it closes and the team built most of it, the delivery still counts for the team.

Can I change who gets credit?
No. The tool reads the board history. You can change the status colour under `## Status`, and you can explain a case in your notes. To fix credit, fix the board while the item is still open.
