import unittest
from datetime import date, datetime

from ledger.config import Config, Notes, Person
from ledger.metrics import (
    histories,
    is_onboarding,
    level_of,
    percentile,
    shared_roster_ids,
    team_actions,
    team_sprint,
    team_sprints,
)
from ledger.render import render_dm, render_person
from ledger.replay import day_end, local_tz, parse_ts, to_us
from tests.fixture import Board

MAYA, IVAN, LENA, PO = (
    "maya@vendor.example",
    "ivan@vendor.example",
    "lena@vendor.example",
    "po@customer.example",
)
S28, S29 = "Proj\\S28", "Proj\\S29"
PEOPLE = [
    Person("Maya Brook", [MAYA], "ALFA", None, None),
    Person("Ivan Holt", [IVAN], "ALFA", None, None),
    Person("Lena Ford", [LENA], "BETA", None, None),
]


def board():
    return Board().sprint("S28", "2026-10-13", "2026-10-24").sprint("S29", "2026-10-27", "2026-11-07")


def config():
    return Config(
        timezone="Europe/Zurich",
        waiting_states=["Ready for QA"],
        hold_states=["On Hold"],
        teams={"ALFA": {"count": "stories"}, "BETA": {"count": "tasks"}},
    )


def run(b, team, name, people=PEOPLE, notes=None, days_off=None, cfg=None):
    data = b.cache()
    sprint = next(s for s in data["iterations"] if s["name"] == name)
    return team_sprint(data, cfg or config(), people, team, sprint, notes or Notes(), days_off or {})


def kinds(t, i):
    """The figure lists that hold item `i`."""
    keys = ("planned", "delivered_planned", "added", "removed", "handed_off", "delivered", "late")
    return [k for k in keys if i in t[k]] + (["carry"] if i in [c["id"] for c in t["carry"]] else [])


class SprintFigureTests(unittest.TestCase):
    def test_planned_delivered_added_removed(self):
        b = board()
        for i in (101, 102, 103):
            b.item(i).at("2026-10-27 09:00", iteration=S29, assigned=MAYA, state="Active").at(
                f"2026-11-0{i - 98} 10:00", state="Closed"
            )
        b.item(104).at("2026-10-27 09:00", iteration=S29, assigned=MAYA, state="Active").at(
            "2026-11-03 10:00", iteration="Proj"
        )
        b.item(105).at("2026-10-27 09:00", iteration=S29, assigned=IVAN, state="Active")
        b.item(106).at("2026-10-29 09:00", iteration=S29, assigned=IVAN, state="Active")
        t = run(b, "ALFA", "S29")
        self.assertEqual(
            (len(t["planned"]), len(t["delivered_planned"]), len(t["added"]), len(t["removed"])), (5, 3, 1, 1)
        )
        self.assertEqual(t["planned"], [101, 102, 103, 104, 105])
        self.assertEqual((t["added"], t["removed"], t["delivered"]), ([106], [104], [101, 102, 103]))
        self.assertEqual([c["id"] for c in t["carry"]], [105])
        self.assertEqual((t["team"], t["count"], t["sprint"]["name"]), ("ALFA", "stories", "S29"))

    def test_child_task_assignee_makes_story_ours(self):
        b = board()
        b.item(201).at("2026-10-27 09:00", iteration=S29, assigned=PO).at(
            "2026-10-28 09:00", state="Active"
        ).at("2026-11-05 09:00", state="Closed")
        b.item(202, "Task", parent=201).at("2026-10-27 09:00", iteration=S29, assigned=MAYA).at(
            "2026-10-28 09:00", state="Active"
        ).at("2026-11-04 09:00", state="Closed")
        b.item(203).at("2026-10-27 09:00", iteration=S29, assigned=PO).at(
            "2026-10-28 09:00", state="Active"
        ).at("2026-11-05 09:00", state="Closed")
        t = run(b, "alfa", "S29")
        self.assertEqual((t["planned"], t["delivered"]), ([201], [201]))

    def test_tasks_team_counts_tasks_only(self):
        b = board()
        b.item(301, title="Claims upload").at(
            "2026-10-27 09:00", iteration=S29, assigned=LENA, state="Active"
        )
        for i in (302, 303, 304):
            b.item(i, "Task", parent=301).at(
                "2026-10-27 09:00", iteration=S29, assigned=LENA, state="Active"
            ).at("2026-11-04 09:00", state="Closed")
        t = run(b, "BETA", "S29")
        self.assertEqual((t["planned"], t["delivered"]), ([302, 303, 304], [302, 303, 304]))
        self.assertEqual(t["worked_on"], [["Claims upload", 3]])

    def test_credit_by_iteration_at_close_and_late(self):
        b = board()
        # closed on S28's path the day after S29 started: S28 gets the credit, flagged late
        b.item(401).at("2026-10-13 09:00", iteration=S28, assigned=MAYA).at(
            "2026-10-15 09:00", state="Active"
        ).at("2026-10-28 09:00", state="Closed")
        # carried over to S29 and closed there: S29 gets it
        b.item(402).at("2026-10-13 09:00", iteration=S28, assigned=MAYA).at(
            "2026-10-15 09:00", state="Active"
        ).at("2026-10-26 09:00", iteration=S29).at("2026-10-28 09:00", state="Closed")
        s28, s29 = run(b, "ALFA", "S28"), run(b, "ALFA", "S29")
        self.assertEqual(
            (s28["planned"], s28["delivered"], s28["delivered_planned"], s28["late"]),
            ([401, 402], [401], [401], [401]),
        )
        self.assertEqual(s28["removed"], [])
        self.assertEqual([c["id"] for c in s28["carry"]], [402])
        self.assertEqual((s29["planned"], s29["delivered"], s29["late"]), ([402], [402], []))
        self.assertEqual(s28["cycle"], {"n": 1, "median": 14, "p85": 14})

    def test_cycle_time_nearest_rank_and_closed_without_active(self):
        self.assertEqual(percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.85), 9)
        self.assertEqual(percentile([4, 1, 3], 0.5), 3)
        self.assertEqual(percentile([7] * 20, 0.85), 7)
        self.assertIsNone(percentile([], 0.85))
        b = board()
        b.item(501).at("2026-10-27 09:00", iteration=S29, assigned=MAYA).at(
            "2026-11-02 09:00", state="Closed"
        )
        b.item(502).at("2026-10-27 09:00", iteration=S29, assigned=MAYA).at(
            "2026-10-28 09:00", state="Active"
        ).at("2026-10-29 09:00", state="Ready for QA").at("2026-10-30 09:00", state="Closed")
        t = run(b, "ALFA", "S29")
        self.assertEqual(t["delivered"], [501, 502])
        self.assertEqual(t["cycle"], {"n": 1, "median": 3, "p85": 3})
        self.assertAlmostEqual(t["waiting_share"], 0.5)

    def test_zero_planned_sprint(self):
        b = board()
        b.item(1, "Task").at("2026-10-27 09:00", iteration=S29, assigned=LENA, state="Active")
        t = run(b, "ALFA", "S29")
        self.assertEqual((t["planned"], t["delivered"], t["carry"], t["worked_on"]), ([], [], [], []))
        self.assertEqual(t["cycle"], {"n": 0, "median": None, "p85": None})
        self.assertIsNone(t["waiting_share"])
        self.assertEqual(t["notes"], {"summary": "", "note": "", "exec_note": ""})

    def test_carry_over_age_and_sprints(self):
        b = board()
        b.item(601, parent=900).at("2026-10-13 09:00", iteration=S28, assigned=MAYA).at(
            "2026-10-15 09:00", state="Active"
        ).at("2026-10-26 09:00", iteration=S29).at("2026-11-04 09:00", state="Ready for QA")
        b.item(602).at("2026-10-27 09:00", iteration=S29, assigned=IVAN)
        notes = Notes(
            items={601: "QA environment down"},
            summary={"Alfa": "Upload work"},
            exec_note={"ALFA": "On track"},
        )
        t = run(b, "ALFA", "S29", notes=notes)
        self.assertEqual(
            t["carry"],
            [
                {
                    "id": 601,
                    "title": "Item 601",
                    "age": 24,
                    "sprints": 2,
                    "state": "Ready for QA",
                    "waiting": True,
                    "reason": "QA environment down",
                    "held": 0,
                },
                {
                    "id": 602,
                    "title": "Item 602",
                    "age": None,
                    "sprints": 1,
                    "state": "New",
                    "waiting": False,
                    "reason": "",
                    "held": 0,
                },
            ],
        )
        self.assertEqual(run(b, "ALFA", "S28")["carry"][0]["age"], 10)
        self.assertEqual(t["notes"], {"summary": "Upload work", "note": "", "exec_note": "On track"})
        self.assertEqual(t["worked_on"], [["Other", 1], ["Parent 900", 1]])
        self.assertEqual([(r["sprint"], r["planned"]) for r in t["trend"]], [("S28", 1), ("S29", 2)])

    def test_capacity_join_date_leave_allocation(self):
        b = board()
        b.item(1).at("2026-10-14 09:00", iteration=S28, assigned=MAYA, state="Active")
        b.item(2).at("2026-10-28 09:00", iteration=S29, assigned=MAYA, state="Active")
        people = [
            Person("Maya Brook", [MAYA], "ALFA", date(2026, 1, 5), None),
            Person("Nadia Kern", ["nadia@vendor.example"], "ALFA", date(2026, 10, 29), None, 0.5),
            Person("Old Timer", ["old@vendor.example"], "ALFA", None, date(2026, 10, 20)),
            Person("Lena Ford", [LENA], "BETA", None, None),
        ]
        off = {
            "Nadia Kern": {date(2026, 11, 3): 1.0, date(2026, 11, 7): 1.0},
            "Maya Brook": {date(2026, 10, 28): 0.5},
        }
        t = run(b, "ALFA", "S29", people=people, days_off=off)
        # S29 has 9 working days (Tue 27 Oct .. Fri 6 Nov); Nadia works 7 of them at 0.5
        self.assertEqual(t["capacity"], {"engineers": 2, "onboarding": 1, "nominal": 12.5, "available": 11.5})

    def test_is_onboarding(self):
        sprints = [
            {"path": f"P\\{i}", "name": str(i), "start": s, "end": e}
            for i, (s, e) in enumerate(
                [("2026-10-13", "2026-10-24"), ("2026-10-27", "2026-11-07"), ("2026-11-10", "2026-11-21")]
            )
        ]
        p = Person("Nadia Kern", [], "ALFA", date(2026, 10, 20), None)
        self.assertEqual([is_onboarding(p, sprints, s, 2) for s in sprints], [True, True, False])
        p.joined = date(2026, 10, 25)  # between sprints: the next sprint is the first
        self.assertEqual([is_onboarding(p, sprints, s, 2) for s in sprints], [False, True, True])
        p.joined = date(2026, 1, 5)  # long before the first known sprint
        self.assertFalse(is_onboarding(p, sprints, sprints[0], 2))
        p.joined = None
        self.assertFalse(is_onboarding(p, sprints, sprints[0], 2))

    def test_reopened_listed_not_credited_twice(self):
        b = board()
        b.item(701).at("2026-10-13 09:00", iteration=S28, assigned=MAYA, state="Active").at(
            "2026-10-20 09:00", state="Closed"
        ).at("2026-10-26 09:00", iteration=S29).at("2026-10-28 09:00", state="Active", reason="Reopened").at(
            "2026-11-02 09:00", state="Closed", reason="Done"
        )
        s28, s29 = run(b, "ALFA", "S28"), run(b, "ALFA", "S29")
        self.assertEqual((s28["delivered"], s28["reopened"]), ([701], []))
        self.assertEqual(
            (s29["delivered"], s29["planned"], s29["added"], s29["reopened"]), ([], [], [], [701])
        )
        self.assertEqual(s28["cycle"]["median"], 8)

    def test_bug_level_rule(self):
        b = board()
        b.item(800).at("2026-10-27 09:00", iteration=S29, assigned=PO)
        b.item(801, "Bug", parent=800).at(
            "2026-10-27 09:00", iteration=S29, assigned=LENA, state="Active"
        ).at("2026-11-02 09:00", state="Closed")
        b.item(802, "Bug").at("2026-10-27 09:00", iteration=S29, assigned=MAYA, state="Active").at(
            "2026-11-02 09:00", state="Closed"
        )
        data = b.cache()
        hist = histories(data, [])
        self.assertEqual(level_of(hist[801], data["levels"], hist), "tasks")
        self.assertEqual(level_of(hist[802], data["levels"], hist), "stories")
        self.assertEqual(level_of(hist[800], data["levels"], hist), "stories")
        self.assertEqual(run(b, "BETA", "S29")["delivered"], [801])
        self.assertEqual(run(b, "ALFA", "S29")["delivered"], [802])

    def test_cut_during_sprint_is_removed(self):
        b = board()
        b.item(901).at("2026-10-27 09:00", iteration=S29, assigned=MAYA, state="Active").at(
            "2026-11-03 10:00", state="Closed", reason="Cut"
        )
        t = run(b, "ALFA", "S29")
        self.assertEqual(
            (t["planned"], t["removed"], t["delivered_planned"], t["carry"]), ([901], [901], [], [])
        )

    def test_moved_to_next_sprint_before_the_end_is_a_carry_over(self):
        def sprint(done):
            b = board().sprint("S30", "2026-11-10", "2026-11-21")
            for i in range(1, 11):
                it = b.item(i).at("2026-10-27 09:00", iteration=S29, assigned=MAYA, state="Active")
                if i <= done:
                    it.at("2026-11-04 09:00", state="Closed")
                else:  # moved to the next sprint the day before the sprint ends
                    it.at("2026-11-06 15:00", iteration="Proj\\S30")
            return run(b, "ALFA", "S29"), run(b, "ALFA", "S30")

        t, nxt = sprint(8)
        self.assertEqual((len(t["planned"]), len(t["delivered_planned"]), t["removed"]), (10, 8, []))
        self.assertEqual([c["id"] for c in t["carry"]], [9, 10])
        self.assertTrue(t["status"]["reason"].startswith("80% of planned work items delivered;"))
        self.assertEqual(t["status"]["colour"], "AMBER")  # the old rule gave 8 of 8, GREEN
        self.assertEqual([c["sprints"] for c in nxt["carry"]], [2, 2])
        t, _ = sprint(7)
        self.assertEqual(t["status"]["colour"], "RED")
        self.assertTrue(t["status"]["reason"].startswith("70% of planned work items delivered;"))

    def test_moved_to_backlog_or_cut_is_removed(self):
        b = board().sprint("PI 4", "2026-10-12", "2026-12-18", path="Proj\\PI 4")
        b.item(1).at("2026-10-27 09:00", iteration=S29, assigned=MAYA, state="Active").at(
            "2026-11-03 09:00", iteration="Proj\\PI 4"
        )
        b.item(2).at("2026-10-27 09:00", iteration=S29, assigned=MAYA, state="Active").at(
            "2026-11-03 09:00", state="Closed", reason="won't fix"
        )
        b.item(3).at("2026-10-27 09:00", iteration=S29, assigned=MAYA, state="Active").at(
            "2026-11-03 09:00", state="Closed", reason="Obsolete"
        )
        b.item(4).at("2026-10-27 09:00", iteration=S29, assigned=MAYA, state="Active").at(
            "2026-11-03 09:00", state="Removed"
        )
        t = run(b, "ALFA", "S29")
        self.assertEqual(
            (t["planned"], t["removed"], t["delivered"], t["carry"]), ([1, 2, 3, 4], [1, 2, 3, 4], [], [])
        )

    def test_long_iterations_are_not_sprints(self):
        b = (
            board()
            .sprint("PI 4", "2026-10-12", "2026-12-18", path="Proj\\PI 4")
            .sprint("Six weeks", "2026-09-01", "2026-10-12", path="Proj\\Six weeks")
        )
        b.item(1).at("2026-10-13 09:00", iteration="Proj\\PI 4", assigned=MAYA).at(
            "2026-10-27 09:00", iteration=S29
        )
        b.item(2).at("2026-09-02 09:00", iteration="Proj\\Six weeks", assigned=MAYA)
        names = [s["name"] for s in team_sprints(b.cache(), config(), PEOPLE, "ALFA")]
        self.assertEqual(names, ["Six weeks", "S28", "S29"])

    def test_team_sprints(self):
        b = board().sprint("S30", "2026-11-10", "2026-11-21")
        b.item(1).at("2026-10-13 09:00", iteration=S28, assigned=PO)
        b.item(2, "Task", parent=1).at("2026-10-13 09:00", iteration=S28, assigned=LENA)
        b.item(3).at("2026-10-27 09:00", iteration=S29, assigned=MAYA)
        b.item(4).at("2026-10-13 09:00", iteration=S28, assigned=PO).at("2026-11-12 09:00", assigned=MAYA)
        data = b.cache()

        def names(team, until=None):
            return [s["name"] for s in team_sprints(data, config(), PEOPLE, team, until)]

        self.assertEqual(names("beta"), ["S28", "S29", "S30"])
        self.assertEqual(names("ALFA"), ["S28", "S29", "S30"])
        self.assertEqual(names("ALFA", parse_ts("2026-11-08T00:00:00Z")), ["S28", "S29"])

    def test_never_active_item_reassigned_away_is_planned_and_handed_off(self):
        b = board()
        b.item(1).at("2026-10-26 09:00", iteration=S29, assigned=MAYA).at("2026-11-02 09:00", assigned=PO)
        self.assertEqual(kinds(run(b, "ALFA", "S29"), 1), ["planned", "handed_off"])

    def test_never_active_item_reassigned_in_is_added_not_planned(self):
        b = board()
        b.item(1).at("2026-10-26 09:00", iteration=S29, assigned=PO).at("2026-11-02 09:00", assigned=MAYA)
        self.assertEqual(kinds(run(b, "ALFA", "S29"), 1), ["added"])

    def test_active_item_reassigned_away_is_planned_and_handed_off(self):
        b = board()
        b.item(1).at("2026-10-26 09:00", iteration=S29, assigned=MAYA, state="Active").at(
            "2026-11-02 09:00", assigned=PO
        )
        t = run(b, "ALFA", "S29")
        self.assertEqual(kinds(t, 1), ["planned", "handed_off"])
        self.assertEqual([(n["id"], n["kind"]) for n in t["notices"]], [(1, "external_handoff_away")])

    def test_reassigned_to_us_mid_sprint_moved_on_is_added_not_planned_or_carry(self):
        # appears on the sprint unassigned, is assigned to us, then moves to the next sprint
        b = board().sprint("S30", "2026-11-10", "2026-11-21")
        b.item(1).at("2026-11-03 09:00", iteration=S29).at("2026-11-04 09:00", assigned=MAYA).at(
            "2026-11-05 09:00", iteration="Proj\\S30"
        )
        b.item(2).at("2026-10-26 09:00", iteration=S29, assigned=PO).at(
            "2026-11-02 09:00", assigned=MAYA, state="Active"
        ).at("2026-11-05 09:00", iteration="Proj\\S30")
        t = run(b, "ALFA", "S29")
        self.assertEqual((kinds(t, 1), kinds(t, 2)), (["added"], ["added"]))

    def test_reassigned_to_us_mid_sprint_delivered_is_added_not_planned_or_delivered_planned(self):
        b = board()
        b.item(1).at("2026-10-26 09:00", iteration=S29, assigned=PO).at(
            "2026-11-02 09:00", assigned=MAYA, state="Active"
        ).at("2026-11-04 09:00", state="Closed")
        self.assertEqual(kinds(run(b, "ALFA", "S29"), 1), ["added", "delivered"])

    def test_unassigned_at_t0_picked_up_mid_sprint_left_open_is_added_not_carry(self):
        b = board()
        b.item(1).at("2026-10-26 09:00", iteration=S29).at("2026-11-02 09:00", assigned=MAYA, state="Active")
        self.assertEqual(kinds(run(b, "ALFA", "S29"), 1), ["added"])

    def test_assigned_to_us_at_t0_open_at_t1_is_planned_and_carry(self):
        b = board()
        b.item(1).at("2026-10-26 09:00", iteration=S29, assigned=MAYA).at("2026-11-02 09:00", state="Active")
        self.assertEqual(kinds(run(b, "ALFA", "S29"), 1), ["planned", "carry"])

    def test_blank_email_member_does_not_claim_unassigned_item(self):
        b = board()
        b.item(1).at("2026-10-26 09:00", iteration=S29)
        people = [*PEOPLE, Person("Ghost", [""], "ALFA", None, None)]
        self.assertEqual(kinds(run(b, "ALFA", "S29", people=people), 1), [])

    def test_count_as_type_list(self):
        b = board()
        b.item(1).at("2026-10-26 09:00", iteration=S29, assigned=PO, state="Active").at(
            "2026-11-04 09:00", state="Closed"
        )
        b.item(2, "Task", parent=1).at("2026-10-26 09:00", iteration=S29, assigned=MAYA, state="Active").at(
            "2026-11-03 09:00", state="Closed"
        )
        b.item(3, "Bug", parent=1).at("2026-10-26 09:00", iteration=S29, assigned=PO, state="Active").at(
            "2026-11-03 09:00", state="Closed"
        )
        b.item(4, "Bug").at("2026-10-26 09:00", iteration=S29, assigned=MAYA, state="Active")
        cfg = config()
        cfg.teams["ALFA"]["count"] = ["User Story", "Bug"]
        t = run(b, "ALFA", "S29", cfg=cfg)
        # the story is ours through its task; the bug under it is counted on its own and
        # does not make the story ours a second time; the PO's bug is not ours
        self.assertEqual((t["planned"], t["delivered"]), ([1, 4], [1]))
        self.assertEqual(t["count"], "User Story, Bug")

    def test_carry_over_held_days(self):
        b = board()
        b.item(1).at("2026-10-26 09:00", iteration=S29, assigned=MAYA, state="Active").at(
            "2026-11-02 09:00", state="On Hold"
        ).at("2026-11-04 09:00", state="Active").at("2026-11-05 18:00", tags=["Blocked"])
        b.item(2).at("2026-10-26 09:00", iteration=S29, assigned=MAYA, state="Active")
        t = run(b, "ALFA", "S29")
        # Mon 2, Tue 3, Wed 4 (On Hold), Thu 5 and Fri 6 (Blocked); Sat 7 is not counted
        self.assertEqual([(c["id"], c["held"]) for c in t["carry"]], [(1, 5), (2, 0)])

    def test_person_held_items(self):
        b = board()
        b.item(1).at("2026-10-26 09:00", iteration=S29, assigned=MAYA, state="Active").at(
            "2026-11-03 09:00", state="On Hold"
        ).at("2026-11-04 09:00", state="Closed")
        b.item(2).at("2026-10-26 09:00", iteration=S29, assigned=MAYA, state="Active")
        maya = next(p for p in run(b, "ALFA", "S29")["people"] if p["name"] == "Maya Brook")
        self.assertEqual(maya["held"], [[1, 2]])

    def test_delivered_and_worked_items(self):
        b = board()
        b.item(1, title="Upload").at("2026-10-26 09:00", iteration=S29, assigned=MAYA, state="Active").at(
            "2026-11-03 09:00", state="Closed"
        )
        b.item(2, title="Retry").at("2026-10-26 09:00", iteration=S29, assigned=IVAN, state="Active")
        b.item(3, title="Export").at("2026-10-29 09:00", iteration=S29, assigned=IVAN, state="Active").at(
            "2026-11-04 09:00", state="Closed"
        )
        t = run(b, "ALFA", "S29")
        self.assertEqual(
            t["delivered_items"],
            [
                {"id": 1, "title": "Upload", "planned": True, "origin": "Planned", "late": False},
                {"id": 3, "title": "Export", "planned": False, "origin": "Added", "late": False},
            ],
        )
        self.assertEqual(
            t["worked_items"],
            [
                {"id": 1, "title": "Upload", "delivered": True, "disposition": "delivered"},
                {"id": 3, "title": "Export", "delivered": True, "disposition": "delivered"},
                {"id": 2, "title": "Retry", "delivered": False, "disposition": "in progress"},
            ],
        )

    def test_rerun_is_identical(self):
        def build(later):
            b = board().sprint("S27", "2026-09-28", "2026-10-09")
            one = (
                b.item(1)
                .at("2026-10-27 09:00", iteration=S29, assigned=MAYA, state="Active")
                .at("2026-11-03 09:00", state="Closed")
            )
            two = (
                b.item(2, area="Proj\\Pay")
                .at("2026-10-13 09:00", iteration=S28, assigned=IVAN, state="Active")
                .at("2026-10-26 09:00", iteration=S29)
            )
            b.item(10).at("2026-10-27 09:00", iteration=S29, assigned=PO).at(
                "2026-10-28 09:00", state="Active"
            ).at("2026-11-05 09:00", state="Closed")
            child = (
                b.item(11, "Task", parent=10)
                .at("2026-10-27 09:00", iteration=S29, assigned=MAYA, state="Active")
                .at("2026-11-04 09:00", state="Closed")
            )
            old = (
                b.item(20)
                .at("2026-09-28 09:00", iteration="Proj\\S27", assigned=PO, state="Active")
                .at("2026-10-08 09:00", state="Closed")
            )
            b.item(21, area="Proj\\Pay").at(
                "2026-10-28 09:00", iteration=S29, assigned=PO, state="Active"
            ).at("2026-10-30 09:00", state="Closed")
            if later:  # all after S29 ended
                one.type = "Task"
                one.at("2026-11-10 09:00")
                child.parent = 12
                child.at("2026-11-10 09:00")
                old.at("2026-11-10 09:00", assigned=MAYA)
                two.at("2026-11-12 09:00", iteration="Proj\\S30")
                one.at("2026-11-11 09:00", assigned="tom.h2@vendor.example")
                for n in range(3):  # would move Ivan's main area and his assignment
                    b.item(30 + n, area="Proj\\Other").at(
                        "2026-11-10 09:00", iteration=S29, assigned=IVAN, state="Active"
                    )
                b.item(40).at("2026-11-09 09:00", iteration="Proj\\S30", assigned=PO, state="Active").at(
                    "2026-11-10 09:00", state="Closed"
                )
            return b

        first = run(build(False), "ALFA", "S29")
        self.assertEqual(first, run(build(False), "ALFA", "S29"))
        self.assertEqual(
            (first["delivered"], [r["sprint"] for r in first["trend"]]), ([1, 10], ["S27", "S28", "S29"])
        )
        self.assertEqual(first["rest"]["delivered"], 1)
        self.assertEqual([p["delivered"] for p in first["people"]], [[], [1, 10]])
        self.assertEqual([a["level"] for a in first["attention"]], ["red"] + ["amber"] * 2)
        self.assertEqual(first["status"]["colour"], "RED")
        # a later close on S29's path would change the figures (credit by iteration at close,
        # see test_credit_by_iteration_at_close_and_late); nothing else after the end does
        self.assertEqual(first, run(build(True), "ALFA", "S29"))

    def test_po_satisfaction_resolution_and_trend(self):
        b = board().sprint("S27", "2026-09-29", "2026-10-10").sprint("S30", "2026-11-10", "2026-11-21")
        for i, it_path, d_start, d_end in [
            (1, "Proj\\S27", "2026-09-30", "2026-10-08"),
            (2, S28, "2026-10-14", "2026-10-22"),
            (3, S29, "2026-10-28", "2026-11-05"),
            (4, "Proj\\S30", "2026-11-11", "2026-11-18"),
        ]:
            b.item(i).at(f"{d_start} 09:00", iteration=it_path, assigned=MAYA, state="Active").at(
                f"{d_end} 10:00", state="Closed"
            )
        notes = Notes(
            po_satisfaction={"alfa": (5, "Great demo")},
            po_history={"ALFA": {"Proj\\S27": 3, S28: None, S29: 2, "Proj\\S30": 1}},
        )
        t = run(b, "ALFA", "S29", notes=notes)
        self.assertEqual(
            t["po_satisfaction"], {"score": 5, "comment": "Great demo", "before": 3, "before_sprint": "S27"}
        )
        self.assertEqual(
            [(r["sprint"], r["po_satisfaction"]) for r in t["trend"]], [("S27", 3), ("S28", None), ("S29", 5)]
        )

        # Current blank overrides duplicate folder score in po_history.
        blank_notes = Notes(po_history={"ALFA": {"Proj\\S27": 3, S28: None, S29: 4}})
        t_blank = run(b, "ALFA", "S29", notes=blank_notes)
        self.assertIsNone(t_blank["po_satisfaction"])
        self.assertEqual(
            [(r["sprint"], r["po_satisfaction"]) for r in t_blank["trend"]],
            [("S27", 3), ("S28", None), ("S29", None)],
        )

        # Rated current sprint with no prior rated sprint in window.
        first_rated = Notes(po_satisfaction={"ALFA": (4, "")})
        t_first = run(b, "ALFA", "S29", notes=first_rated)
        self.assertEqual(
            t_first["po_satisfaction"], {"score": 4, "comment": "", "before": None, "before_sprint": None}
        )


class LateGraceDaysTests(unittest.TestCase):
    def _cfg(self, grace=0, teams=None, tz="Europe/Zurich"):
        return Config(
            timezone=tz,
            waiting_states=["Ready for QA"],
            hold_states=["On Hold"],
            teams=teams if teams is not None else {"ALFA": {"count": "stories"}, "BETA": {"count": "tasks"}},
            late_grace_days=grace,
        )

    def test_grace_zero_monday_after_friday_is_late(self):
        b = Board().sprint("S1", "2026-10-26", "2026-11-06")  # Mon .. Fri
        b.item(1).at("2026-10-26 09:00", iteration="Proj\\S1", assigned=MAYA, state="Active").at(
            "2026-11-09 09:00", state="Closed"
        )
        t = run(b, "ALFA", "S1", cfg=self._cfg(grace=0))
        self.assertEqual(t["late_grace_days"], 0)
        self.assertEqual(t["late"], [1])
        self.assertTrue(t["delivered_items"][0]["late"])

    def test_grace_one_friday_thursday_saturday_sunday_boundaries(self):
        # Friday end (2026-11-06) + grace 1 -> Mon 23:59 NOT Late, Tue 00:00 IS Late
        bf = Board().sprint("SF", "2026-10-26", "2026-11-06")
        bf.item(1).at("2026-10-26 09:00", iteration="Proj\\SF", assigned=MAYA, state="Active").at(
            "2026-11-09 23:59", state="Closed"
        )
        bf.item(2).at("2026-10-26 09:00", iteration="Proj\\SF", assigned=MAYA, state="Active").at(
            "2026-11-10 00:00", state="Closed"
        )
        tf = run(bf, "ALFA", "SF", cfg=self._cfg(grace=1))
        self.assertEqual(tf["delivered"], [1, 2])
        self.assertEqual(tf["late"], [2])

        # Thursday end (2026-11-05) + grace 1 -> Fri 23:59 NOT Late, Sat 00:00 IS Late
        bth = Board().sprint("STh", "2026-10-26", "2026-11-05")
        bth.item(1).at("2026-10-26 09:00", iteration="Proj\\STh", assigned=MAYA, state="Active").at(
            "2026-11-06 23:59", state="Closed"
        )
        bth.item(2).at("2026-10-26 09:00", iteration="Proj\\STh", assigned=MAYA, state="Active").at(
            "2026-11-07 00:00", state="Closed"
        )
        tth = run(bth, "ALFA", "STh", cfg=self._cfg(grace=1))
        self.assertEqual(tth["delivered"], [1, 2])
        self.assertEqual(tth["late"], [2])

        # Saturday end (2026-11-07) + grace 1 -> Sun & Mon NOT Late, Tue 00:00 IS Late
        bsa = Board().sprint("SSa", "2026-10-26", "2026-11-07")
        bsa.item(1).at("2026-10-26 09:00", iteration="Proj\\SSa", assigned=MAYA, state="Active").at(
            "2026-11-08 15:00", state="Closed"
        )
        bsa.item(2).at("2026-10-26 09:00", iteration="Proj\\SSa", assigned=MAYA, state="Active").at(
            "2026-11-09 23:59", state="Closed"
        )
        bsa.item(3).at("2026-10-26 09:00", iteration="Proj\\SSa", assigned=MAYA, state="Active").at(
            "2026-11-10 00:00", state="Closed"
        )
        tsa = run(bsa, "ALFA", "SSa", cfg=self._cfg(grace=1))
        self.assertEqual(tsa["delivered"], [1, 2, 3])
        self.assertEqual(tsa["late"], [3])

        # Sunday end (2026-11-08) + grace 1 -> Mon 23:59 NOT Late, Tue 00:00 IS Late
        bsu = Board().sprint("SSu", "2026-10-26", "2026-11-08")
        bsu.item(1).at("2026-10-26 09:00", iteration="Proj\\SSu", assigned=MAYA, state="Active").at(
            "2026-11-09 23:59", state="Closed"
        )
        bsu.item(2).at("2026-10-26 09:00", iteration="Proj\\SSu", assigned=MAYA, state="Active").at(
            "2026-11-10 00:00", state="Closed"
        )
        tsu = run(bsu, "ALFA", "SSu", cfg=self._cfg(grace=1))
        self.assertEqual(tsu["delivered"], [1, 2])
        self.assertEqual(tsu["late"], [2])

    def test_grace_two_friday_and_thursday_ends(self):
        # Friday end (2026-11-06) + grace 2 -> Tue 23:59 NOT Late, Wed 00:00 IS Late
        bf = Board().sprint("SF", "2026-10-26", "2026-11-06")
        bf.item(1).at("2026-10-26 09:00", iteration="Proj\\SF", assigned=MAYA, state="Active").at(
            "2026-11-10 23:59", state="Closed"
        )
        bf.item(2).at("2026-10-26 09:00", iteration="Proj\\SF", assigned=MAYA, state="Active").at(
            "2026-11-11 00:00", state="Closed"
        )
        tf = run(bf, "ALFA", "SF", cfg=self._cfg(grace=2))
        self.assertEqual(tf["late"], [2])

        # Thursday end (2026-11-05) + grace 2 -> Mon 23:59 NOT Late, Tue 00:00 IS Late
        bth = Board().sprint("STh", "2026-10-26", "2026-11-05")
        bth.item(1).at("2026-10-26 09:00", iteration="Proj\\STh", assigned=MAYA, state="Active").at(
            "2026-11-09 23:59", state="Closed"
        )
        bth.item(2).at("2026-10-26 09:00", iteration="Proj\\STh", assigned=MAYA, state="Active").at(
            "2026-11-10 00:00", state="Closed"
        )
        tth = run(bth, "ALFA", "STh", cfg=self._cfg(grace=2))
        self.assertEqual(tth["late"], [2])

        # Full-week span: Friday end (2026-11-06) + grace 6 -> Mon 2026-11-16 23:59 NOT Late,
        # Tue 2026-11-17 00:00 IS Late (exercises weeks * 7 arithmetic in _add_workdays).
        bw = Board().sprint("SW", "2026-10-26", "2026-11-06")
        bw.item(1).at("2026-10-26 09:00", iteration="Proj\\SW", assigned=MAYA, state="Active").at(
            "2026-11-16 23:59", state="Closed"
        )
        bw.item(2).at("2026-10-26 09:00", iteration="Proj\\SW", assigned=MAYA, state="Active").at(
            "2026-11-17 00:00", state="Closed"
        )
        tw = run(bw, "ALFA", "SW", cfg=self._cfg(grace=6))
        self.assertEqual(tw["delivered"], [1, 2])
        self.assertEqual(tw["late"], [2])

    def test_obs_end_boundary_at_exact_cutoff(self):
        b = Board("Europe/Zurich").sprint("SF", "2026-10-26", "2026-11-06")
        b.item(1).at("2026-10-26 09:00", iteration="Proj\\SF", assigned=MAYA, state="Active").at(
            "2026-11-10 00:00", state="Closed"
        )
        data = b.cache()
        sprint = data["iterations"][0]
        cfg = self._cfg(grace=1)
        cutoff = to_us(day_end(date(2026, 11, 9), local_tz("Europe/Zurich")))
        at_cut = team_sprint(data, cfg, PEOPLE, "ALFA", sprint, Notes(), {}, obs_end=cutoff)
        self.assertEqual(at_cut["delivered"], [])
        self.assertEqual(at_cut["late"], [])
        after_cut = team_sprint(data, cfg, PEOPLE, "ALFA", sprint, Notes(), {}, obs_end=cutoff + 1)
        self.assertEqual(after_cut["delivered"], [1])
        self.assertEqual(after_cut["late"], [1])

    def test_timezone_and_zurich_dst_transitions(self):
        # Spring forward: Sun 2026-03-29 (CET +01 -> CEST +02).
        # Fri 2026-03-27 + grace 1 -> Mon 2026-03-30 23:59 CEST (21:59Z) NOT Late,
        # Tue 2026-03-31 00:00 CEST (22:00Z) IS Late.
        bs = Board("Europe/Zurich").sprint("Spring", "2026-03-16", "2026-03-27")
        bs.item(1).at("2026-03-16 09:00", iteration="Proj\\Spring", assigned=MAYA, state="Active").at(
            "2026-03-30 23:59", state="Closed"
        )
        bs.item(2).at("2026-03-16 09:00", iteration="Proj\\Spring", assigned=MAYA, state="Active").at(
            "2026-03-31 00:00", state="Closed"
        )
        ts = run(bs, "ALFA", "Spring", cfg=self._cfg(grace=1))
        self.assertEqual(ts["delivered"], [1, 2])
        self.assertEqual(ts["late"], [2])

        # Fall back: Sun 2026-10-25 (CEST +02 -> CET +01).
        # Fri 2026-10-23 + grace 1 -> Mon 2026-10-26 23:59 CET (22:59Z) NOT Late,
        # Tue 2026-10-27 00:00 CET (23:00Z) IS Late.
        bf = Board("Europe/Zurich").sprint("Fall", "2026-10-12", "2026-10-23")
        bf.item(1).at("2026-10-12 09:00", iteration="Proj\\Fall", assigned=MAYA, state="Active").at(
            "2026-10-26 23:59", state="Closed"
        )
        bf.item(2).at("2026-10-12 09:00", iteration="Proj\\Fall", assigned=MAYA, state="Active").at(
            "2026-10-27 00:00", state="Closed"
        )
        tf = run(bf, "ALFA", "Fall", cfg=self._cfg(grace=1))
        self.assertEqual(tf["delivered"], [1, 2])
        self.assertEqual(tf["late"], [2])

    def test_grace_preserves_planned_delivery_and_direct_post_sprint_origin(self):
        b = Board().sprint("SF", "2026-10-26", "2026-11-06")
        b.item(1, title="Planned grace close").at(
            "2026-10-26 09:00", iteration="Proj\\SF", assigned=MAYA, state="Active"
        ).at("2026-11-09 10:00", state="Closed")
        b.item(2, title="Direct post-sprint close").at(
            "2026-11-09 11:00", iteration="Proj\\SF", assigned=IVAN, state="Closed"
        )
        t = run(b, "ALFA", "SF", cfg=self._cfg(grace=1))
        self.assertEqual(t["planned"], [1])
        self.assertEqual(t["delivered_planned"], [1])
        self.assertEqual(t["carry"], [])
        self.assertEqual(t["added"], [])
        self.assertEqual(t["delivered"], [1, 2])
        self.assertEqual(t["late"], [])
        self.assertEqual(
            t["delivered_items"],
            [
                {
                    "id": 1,
                    "title": "Planned grace close",
                    "planned": True,
                    "origin": "Planned",
                    "late": False,
                },
                {
                    "id": 2,
                    "title": "Direct post-sprint close",
                    "planned": False,
                    "origin": "Direct / post-sprint close",
                    "late": False,
                },
            ],
        )

    def test_per_team_override_precedence_in_team_sprint(self):
        people = [*PEOPLE, Person("Nadia Kern", ["nadia@vendor.example"], "GAMMA", None, None)]
        b = Board().sprint("SF", "2026-10-26", "2026-11-06")
        # Mon close (day 1 after Fri): Late for grace=0, NOT Late for grace=1 or 2
        # Tue close (day 2 after Fri): Late for grace=0 and 1, NOT Late for grace=2
        for base, who, typ in (
            (10, MAYA, "User Story"),
            (20, LENA, "Task"),
            (30, "nadia@vendor.example", "User Story"),
        ):
            b.item(base + 1, typ).at(
                "2026-10-26 09:00", iteration="Proj\\SF", assigned=who, state="Active"
            ).at("2026-11-09 10:00", state="Closed")
            b.item(base + 2, typ).at(
                "2026-10-26 09:00", iteration="Proj\\SF", assigned=who, state="Active"
            ).at("2026-11-10 10:00", state="Closed")
        cfg = self._cfg(
            grace=1,
            teams={
                "alfa": {"count": "stories"},
                "BETA": {"count": "tasks", "late_grace_days": 0},
                "GAMMA": {"count": "stories", "late_grace_days": 2},
            },
        )
        ta = run(b, "ALFA", "SF", people=people, cfg=cfg)
        tb = run(b, "BETA", "SF", people=people, cfg=cfg)
        tg = run(b, "GAMMA", "SF", people=people, cfg=cfg)
        self.assertEqual((ta["late_grace_days"], ta["late"]), (1, [12]))
        self.assertEqual((tb["late_grace_days"], tb["late"]), (0, [21, 22]))
        self.assertEqual((tg["late_grace_days"], tg["late"]), (2, []))

    def test_paired_multi_sprint_shared_roster_non_interference(self):
        b = (
            Board()
            .sprint("S28", "2026-10-12", "2026-10-23")
            .sprint("S29", "2026-10-26", "2026-11-06")
            .sprint("S30", "2026-11-09", "2026-11-20")
        )
        # Prior sprint deliveries for trend/build/throughput
        b.item(10).at("2026-10-12 09:00", iteration="Proj\\S28", assigned=MAYA, state="Active").at(
            "2026-10-16 12:00", state="Closed"
        )
        b.item(11).at("2026-10-12 09:00", iteration="Proj\\S28", assigned=LENA, state="Active").at(
            "2026-10-16 12:00", state="Closed"
        )
        # Shared roster item 101: Maya builds majority (Oct 26..Nov 8), Lena is last builder (Nov 8..Nov 9)
        # -> owned by BOTH ALFA and BETA. Closes Mon 2026-11-09 10:00 (inside grace=1, after t1).
        b.item(101, title="Shared checkout").at(
            "2026-10-26 09:00", iteration="Proj\\S29", assigned=MAYA, state="Active"
        ).at("2026-11-08 09:00", assigned=LENA, state="Active").at("2026-11-09 10:00", state="Closed")
        # ALFA-only item 102 closed Tue 2026-11-10 10:00 (Late even with grace=1)
        b.item(102, title="Late tax rule").at(
            "2026-10-26 09:00", iteration="Proj\\S29", assigned=IVAN, state="Active"
        ).at("2026-11-10 10:00", state="Closed")
        b.item(103, title="Open retry").at(
            "2026-10-26 09:00", iteration="Proj\\S29", assigned=IVAN, state="Active"
        )
        b.item(104, title="Running work").at(
            "2026-11-09 09:00", iteration="Proj\\S30", assigned=MAYA, state="Active"
        )

        data = b.cache()
        s29 = next(s for s in data["iterations"] if s["name"] == "S29")
        s30 = next(s for s in data["iterations"] if s["name"] == "S30")
        today = date(2026, 11, 13)
        gen = datetime(2026, 11, 13, 9, 0)

        cfg_base = self._cfg(grace=0, teams={"ALFA": {"count": "stories"}, "BETA": {"count": "stories"}})
        cfg_mixed = self._cfg(
            grace=0,
            teams={
                "ALFA": {"count": "stories", "late_grace_days": 1},
                "BETA": {"count": "stories", "late_grace_days": 0},
            },
        )

        def eval_all(cfg):
            s28 = next(s for s in data["iterations"] if s["name"] == "S28")
            res = [
                team_sprint(data, cfg, PEOPLE, tm, s29, Notes(), {}, today=today) for tm in ("ALFA", "BETA")
            ]
            for r in res:
                r["actions"] = team_actions(data, cfg, PEOPLE, r["team"], r, s30, today, {})
            dm_html = render_dm("S29", res, gen, "2026-11-13 08:00 CET")
            person_pages = {}
            for p in PEOPLE:
                rows = []
                for sp in (s28, s29):
                    sr = team_sprint(data, cfg, PEOPLE, p.team, sp, Notes(), {}, today=today)
                    pr = next(x for x in sr["people"] if x["name"] == p.name)
                    rows.append(
                        {
                            "sprint": sp["name"],
                            "available": pr["available"],
                            "nominal": pr["nominal"],
                            "delivered": len(pr["delivered"]),
                            "in_progress": len(pr["in_progress"]),
                            "median": pr["median"],
                            "items": pr["items"],
                        }
                    )
                person_pages[p.name] = (rows, render_person(p, rows, gen))
            return res, dm_html, person_pages

        res_a, dm_a, ph_a = eval_all(cfg_base)
        res_b, dm_b, ph_b = eval_all(cfg_mixed)

        # Shared item 101 is Late on BETA (grace=0) and NOT Late on ALFA (grace=1) in mixed run.
        alfa_b, beta_b = res_b
        self.assertEqual(alfa_b["late_grace_days"], 1)
        self.assertEqual(beta_b["late_grace_days"], 0)
        self.assertEqual(alfa_b["late"], [102])
        self.assertEqual(beta_b["late"], [101])
        self.assertFalse(next(d["late"] for d in alfa_b["delivered_items"] if d["id"] == 101))
        self.assertTrue(next(d["late"] for d in beta_b["delivered_items"] if d["id"] == 101))

        # Everything on ALFA except late_grace_days, late, and delivered_items[*].late is identical.
        def strip_late(r):
            clean = {k: v for k, v in r.items() if k not in ("late_grace_days", "late", "delivered_items")}
            clean["delivered_items"] = [
                {k: v for k, v in d.items() if k != "late"} for d in r["delivered_items"]
            ]
            return clean

        self.assertEqual(strip_late(res_a[0]), strip_late(res_b[0]))
        self.assertEqual(res_a[1], res_b[1])
        self.assertEqual(shared_roster_ids(res_a), shared_roster_ids(res_b))
        self.assertEqual(shared_roster_ids(res_b), {101: ["ALFA", "BETA"]})
        self.assertEqual(dm_a, dm_b)
        self.assertEqual(ph_a, ph_b)

    def test_scope_and_added_witness_stay_frozen_at_t1_during_grace(self):
        b = Board().sprint("SF", "2026-10-26", "2026-11-06")
        # Planned item moved to Backlog during grace stays carry-over (row1 uses t1, not late_cutoff).
        b.item(1, title="Backlogged in grace").at(
            "2026-10-26 09:00", iteration="Proj\\SF", assigned=MAYA, state="Active"
        ).at("2026-11-09 09:00", iteration="Proj\\Backlog")
        # Unplanned item first opened and closed on SF during grace stays Direct/post-sprint (witness uses t1).
        b.item(2, title="Opened and closed in grace").at(
            "2026-11-09 09:00", iteration="Proj\\SF", assigned=MAYA, state="Active"
        ).at("2026-11-09 10:00", state="Closed")
        t = run(b, "ALFA", "SF", cfg=self._cfg(grace=1))
        self.assertEqual([c["id"] for c in t["carry"]], [1])
        self.assertEqual(t["removed"], [])
        self.assertEqual(t["delivered"], [2])
        self.assertEqual(t["added"], [])
        self.assertEqual(t["late"], [])
        self.assertEqual(t["delivered_items"][0]["origin"], "Direct / post-sprint close")

    def test_shared_roster_ids_skips_empty_metadata_and_rejects_unnamed_items(self):
        # Metadata-only unnamed entries (no work items) are skipped safely without false collision.
        self.assertEqual(
            shared_roster_ids([{"team": "ALFA", "delivered": [101]}, {"late_grace_days": 1}]),
            {},
        )
        # Unnamed payload carrying work items fails fast instead of counting "" as a team.
        with self.assertRaises(ValueError):
            shared_roster_ids([{"team": "ALFA", "delivered": [101]}, {"delivered": [101]}])


if __name__ == "__main__":
    unittest.main()
