"""Comprehensive v9 Ownership Boundary & Metric Specification test suite (§§6, 7.1, 7.2, 8.3)."""

import io
import json
import random
import re
import tempfile
import time
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import get_args

from ledger import cli
from ledger.ado import CACHE_FILE, AdoError, Client, fetch
from ledger.config import (
    _KIND_LABELS,
    Config,
    Notes,
    Person,
    parse_notes,
    reconcile_notes,
    save_config,
    write_team,
)
from ledger.metrics import (
    _BADGES,
    _DAY_US,
    NoticeKind,
    _Team,
    shared_roster_ids,
    team_actions,
    team_sprint,
    team_sprints,
)
from ledger.render import _NOTICE_BADGES, _no_sprint, _observation_bounds, render_dm, render_manager
from ledger.replay import History, day_end, day_start, from_us, local_tz, to_us
from tests.fixture import Board
from tests.test_xlsx import build_workbook, calendar_rows

MAYA = "maya@v"
LENA = "lena@v"
EXT = "ext@c"
QA = "qa@c"
S29_PATH = "Proj\\S29"
S30_PATH = "Proj\\S30"
PEOPLE = [
    Person("Maya Brook", [MAYA], "ALFA", None, None),
    Person("Lena Ford", [LENA], "BETA", None, None),
]
OBS_END_S29 = to_us(datetime(2026, 11, 14, 0, 0, 0, tzinfo=UTC))


def spec_config(alfa_count="stories", beta_count="stories") -> Config:
    return Config(
        timezone="UTC",
        waiting_states=["In Review"],
        test_states=["Ready for QA", "In QA"],
        hold_states=["On Hold"],
        teams={"ALFA": {"count": alfa_count}, "BETA": {"count": beta_count}},
    )


def spec_board() -> Board:
    return Board("UTC").sprint("S29", "2026-11-02", "2026-11-13", path=S29_PATH)


def add_tracked_anchor(board: Board, item_id: int = 999, team_email: str = MAYA) -> None:
    """Add a tested prior-sprint item so `first_pass['tracked']` is True without affecting S29."""
    if not any(s["path"] == "Proj\\S28" for s in board.sprints):
        board.sprint("S28", "2026-10-19", "2026-10-30", path="Proj\\S28")
    (
        board.item(item_id)
        .at("2026-10-19 09:00", iteration="Proj\\S28", assigned=team_email, state="Active")
        .at("2026-10-20 09:00", state="Ready for QA")
        .at("2026-10-21 09:00", state="Closed")
    )


def run_s29(
    board: Board,
    team: str = "ALFA",
    cfg: Config | None = None,
    people: list[Person] | None = None,
    obs_end: int = OBS_END_S29,
    notes: Notes | None = None,
) -> tuple[dict, _Team]:
    c = cfg or spec_config()
    p = people if people is not None else PEOPLE
    data = board.cache()
    sprint = next(s for s in data["iterations"] if s["path"] == S29_PATH)
    t_obj = _Team(data, c, p, team, obs_end=obs_end)
    res = team_sprint(data, c, p, team, sprint, notes or Notes(), {}, obs_end=obs_end)
    return res, t_obj


class ScenarioMatrixTests(unittest.TestCase):
    """All 23 concrete scenarios from Spec §7.1 (Scenarios 1-20 including 10a-c, 12a-b)."""

    def test_scenario_01_normal(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="Active")
            .at("2026-11-06 09:00", state="Closed")
        )
        res, t = run_s29(b)
        self.assertTrue(t.owned_delivered(t.hist[1]))
        self.assertEqual((res["planned"], res["delivered_planned"], res["delivered"]), ([1], [1], [1]))
        self.assertEqual(res["delivered_items"][0]["origin"], "Planned")
        self.assertAlmostEqual(res["build"]["median"], 3.0)
        self.assertEqual(res["cycle"]["median"], 4)
        self.assertEqual(res["flow"], {"total": 4, "building": 100, "waiting": 0, "other": 0, "states": []})
        self.assertEqual(res["first_pass"]["returned"], [])
        self.assertEqual(res["notices"], [])

    def test_scenario_02_customer_qa_handoff_proposed_and_resolved(self):
        for cat in ("Proposed", "Resolved"):
            with self.subTest(category=cat):
                b = spec_board()
                (
                    b.item(1)
                    .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
                    .at("2026-11-03 09:00", state="Active")
                    .at("2026-11-06 09:00", state="Ready for QA", category=cat, assigned=QA)
                    .at("2026-11-10 09:00", state="Closed")
                )
                res, t = run_s29(b)
                self.assertTrue(t.owned_delivered(t.hist[1]))
                self.assertEqual((res["planned"], res["delivered_planned"]), ([1], [1]))
                self.assertEqual(res["delivered_items"][0]["origin"], "Planned")
                self.assertAlmostEqual(res["build"]["median"], 3.0)
                self.assertEqual(res["cycle"]["median"], 8)
                self.assertEqual(
                    res["flow"], {"total": 8, "building": 43, "waiting": 0, "other": 57, "states": []}
                )
                self.assertTrue(res["first_pass"]["tracked"])
                self.assertEqual(res["first_pass"]["returned"], [])
                self.assertEqual(res["notices"], [])

    def test_scenario_03_credit_theft(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="Active")
            .at("2026-11-06 09:00", assigned=EXT)
            .at("2026-11-06 11:00", state="Closed")
        )
        res, t = run_s29(b)
        self.assertTrue(t.owned_delivered(t.hist[1]))
        self.assertEqual((res["planned"], res["delivered_planned"]), ([1], [1]))
        self.assertAlmostEqual(res["build"]["median"], 3.0)
        self.assertEqual(res["cycle"]["median"], 4)
        self.assertEqual(res["flow"], {"total": 4, "building": 97, "waiting": 0, "other": 3, "states": []})
        self.assertEqual(res["first_pass"]["returned"], [])
        self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "external_handoff_ours")])

    def test_scenario_04_competent_rescue(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-07-20 09:00", iteration="Proj\\Old", assigned=EXT, state="Active")
            .at("2026-08-10 09:00", state="In QA", category="InProgress")
            .at("2026-08-12 09:00", state="Active")
            .at("2026-09-10 09:00", state="In QA", category="InProgress")
            .at("2026-09-12 09:00", state="Active")
            .at("2026-11-03 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-11 09:00", state="In Review")
            .at("2026-11-13 09:00", state="Closed")
        )
        res, t = run_s29(b)
        self.assertTrue(t.owned_delivered(t.hist[1]))
        self.assertEqual((res["planned"], res["added"], res["delivered"]), ([], [1], [1]))
        self.assertEqual(res["delivered_items"][0]["origin"], "Added")
        self.assertAlmostEqual(res["build"]["median"], 8.0)
        self.assertEqual(res["cycle"]["median"], 11)
        self.assertEqual(
            res["flow"], {"total": 11, "building": 80, "waiting": 20, "other": 0, "states": ["In Review"]}
        )
        self.assertEqual(res["first_pass"]["returned"], [])
        self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "external_handoff_ours")])

    def test_scenario_05_blame_dump_in_review_ext_built(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-09-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-09-06 09:00", state="In Review")
            .at("2026-11-01 09:00", assigned=MAYA)
            .at("2026-11-02 09:00", state="Closed")
        )
        res, t = run_s29(b)
        self.assertFalse(t.owned_delivered(t.hist[1]))
        self.assertEqual((res["planned"], res["added"], res["removed"], res["delivered"]), ([], [], [], []))
        self.assertEqual(res["carry"], [])
        self.assertIsNone(res["build"]["median"])
        self.assertIsNone(res["flow"])
        self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "closed_without_credit")])
        self.assertEqual(
            [(w["id"], w["disposition"]) for w in res["worked_items"]], [(1, "closed (not counted)")]
        )

    def test_scenario_06_blame_dump_in_protected_state_no_build_or_unassigned(self):
        cases = [
            ("ext_review", EXT, "In Review", "InProgress"),
            ("unassigned_proposed_qa", None, "Ready for QA", "Proposed"),
            ("unassigned_build", None, "Active", "InProgress"),
        ]
        for name, first_who, first_state, first_cat in cases:
            with self.subTest(case=name):
                b = spec_board()
                (
                    b.item(1)
                    .at("2026-09-04 09:00", iteration=S29_PATH, assigned=first_who, state="New")
                    .at("2026-09-05 09:00", state=first_state, category=first_cat)
                    .at("2026-11-04 09:00", state="In Review", category="InProgress", assigned=MAYA)
                    .at("2026-11-05 09:00", state="Closed")
                )
                res, t = run_s29(b)
                self.assertFalse(t.owned_delivered(t.hist[1]))
                self.assertEqual(res["delivered"], [])
                self.assertEqual(res["planned"], [])
                self.assertEqual(
                    [(n["id"], n["kind"]) for n in res["notices"]], [(1, "closed_without_credit")]
                )

    def test_scenario_07_sloppy_hygiene_by_ours(self):
        b = spec_board()
        add_tracked_anchor(b)
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="In Review")
            .at("2026-11-08 09:00", state="Closed")
        )
        res, t = run_s29(b)
        self.assertTrue(t.owned_delivered(t.hist[1]))
        self.assertEqual((res["planned"], res["delivered_planned"]), ([1], [1]))
        self.assertIsNone(t.build_us(t.hist[1]))
        self.assertEqual(t.team_cycle_days(t.hist[1]), 6)
        fp = t.flow_parts(t.hist[1])
        self.assertIsNotNone(fp)
        assert fp is not None
        self.assertEqual((fp[0], fp[2], fp[3]), (0, 0, {"In Review"}))
        self.assertGreater(fp[1], 0)
        self.assertTrue(res["first_pass"]["tracked"])
        self.assertEqual(res["first_pass"]["returned"], [])
        self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "no_build_state")])

    def test_scenario_08_straight_new_to_closed(self):
        b = spec_board()
        add_tracked_anchor(b)
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-05 09:00", state="Closed")
        )
        res, t = run_s29(b)
        self.assertTrue(t.owned_delivered(t.hist[1]))
        self.assertEqual((res["planned"], res["delivered_planned"]), ([1], [1]))
        self.assertIsNone(t.build_us(t.hist[1]))
        ev = t.hist[1].first_delivered_event(t.obs_end)
        assert ev is not None
        self.assertIsNone(t.first_ours_owned_active(t.hist[1], ev))
        self.assertIsNone(t.flow_parts(t.hist[1]))
        self.assertEqual(res["first_pass"]["returned"], [])
        self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "no_build_state")])

    def test_scenario_09_brief_triage_handed_away(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="Active")
            .at("2026-11-03 10:00", assigned=EXT)
            .at("2026-11-11 10:00", state="Closed")
        )
        res, t = run_s29(b)
        self.assertFalse(t.owned_delivered(t.hist[1]))
        self.assertEqual(
            (res["planned"], res["removed"], res["handed_off"], res["delivered"], res["carry"]),
            ([1], [], [1], [], []),
        )
        self.assertIsNone(res["build"]["median"])
        self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "external_handoff_away")])

    def test_scenario_10a_ping_pong_with_ext_qa_bounce(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="Active")
            .at("2026-11-05 09:00", assigned=EXT)
            .at("2026-11-08 09:00", state="In QA", category="InProgress", assigned=EXT)
            .at("2026-11-09 09:00", state="Active", assigned=EXT)
            .at("2026-11-10 09:00", assigned=MAYA)
            .at("2026-11-11 09:00", state="Closed")
        )
        res, t = run_s29(b)
        self.assertTrue(t.owned_delivered(t.hist[1]))
        self.assertEqual((res["planned"], res["delivered_planned"]), ([1], [1]))
        self.assertAlmostEqual(res["build"]["median"], 2.0)
        self.assertEqual(res["cycle"]["median"], 9)
        self.assertEqual(res["flow"], {"total": 9, "building": 25, "waiting": 0, "other": 75, "states": []})
        self.assertEqual(res["first_pass"]["returned"], [])
        self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "external_handoff_ours")])

    def test_scenario_10b_pure_ping_pong_hamilton_tie(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="Active")
            .at("2026-11-05 09:00", assigned=EXT)
            .at("2026-11-10 09:00", assigned=MAYA)
            .at("2026-11-11 09:00", state="Closed")
        )
        res, t = run_s29(b)
        self.assertTrue(t.owned_delivered(t.hist[1]))
        self.assertEqual((res["planned"], res["delivered_planned"]), ([1], [1]))
        self.assertAlmostEqual(res["build"]["median"], 3.0)
        self.assertEqual(res["cycle"]["median"], 9)
        # 3/8 = 37.5% building vs 5/8 = 62.5% other -> tie breaks to other (37 / 63).
        self.assertEqual(res["flow"], {"total": 9, "building": 37, "waiting": 0, "other": 63, "states": []})
        self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "external_handoff_ours")])

    def test_scenario_10c_pre_takeover_reviewer_in_qa(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-10-26 09:00", iteration=S29_PATH, assigned=EXT, state="In Review")
            .at("2026-11-02 09:00", state="In QA", category="InProgress", assigned=MAYA)
            .at("2026-11-03 09:00", state="Active", assigned=EXT)
            .at("2026-11-05 09:00", assigned=MAYA)
            .at("2026-11-08 09:00", state="Closed")
        )
        res, t = run_s29(b)
        self.assertTrue(t.owned_delivered(t.hist[1]))
        self.assertEqual((res["planned"], res["added"], res["delivered"]), ([], [1], [1]))
        self.assertEqual(res["delivered_items"][0]["origin"], "Added")
        self.assertAlmostEqual(res["build"]["median"], 3.0)
        self.assertEqual(res["cycle"]["median"], 4)
        self.assertEqual(res["flow"], {"total": 4, "building": 100, "waiting": 0, "other": 0, "states": []})
        self.assertEqual(res["first_pass"]["returned"], [])
        self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "external_handoff_ours")])

    def test_scenario_11_open_handoff_away(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="Active")
            .at("2026-11-05 09:00", assigned=EXT)
        )
        res, t = run_s29(b)
        self.assertFalse(t.ours_open(t.hist[1], t.instants(b.sprints[0])[2]))
        self.assertEqual(
            (res["planned"], res["removed"], res["handed_off"], res["carry"]), ([1], [], [1], [])
        )
        self.assertEqual(res["people"][0]["in_progress"], [])
        self.assertEqual(res["status"]["colour"], "AMBER")
        self.assertIn("0% of planned work items delivered", res["status"]["reason"])
        self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "external_handoff_away")])

    def test_scenario_12a_open_waiting(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="Active")
            .at("2026-11-06 09:00", state="In Review", assigned=QA)
        )
        res, t = run_s29(b)
        self.assertTrue(t.ours_open(t.hist[1], t.instants(b.sprints[0])[2]))
        self.assertEqual((res["planned"], [c["id"] for c in res["carry"]]), ([1], [1]))
        waiting_flags = [a for a in res["attention"] if a["kind"] == "waiting"]
        self.assertEqual(len(waiting_flags), 1)
        self.assertIn("5 working days", waiting_flags[0]["text"])
        self.assertEqual(res["notices"], [])

    def test_scenario_12b_open_qa_test_states_only(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="Active")
            .at("2026-11-06 09:00", state="Ready for QA", assigned=QA)
        )
        res, t = run_s29(b)
        self.assertTrue(t.ours_open(t.hist[1], t.instants(b.sprints[0])[2]))
        self.assertEqual((res["planned"], [c["id"] for c in res["carry"]]), ([1], [1]))
        self.assertEqual([a for a in res["attention"] if a["kind"] == "waiting"], [])
        self.assertEqual(res["notices"], [])

    def test_scenario_13_shared_story_child_qa_handoff(self):
        b = spec_board()
        b.item(1).at("2026-11-02 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
        (
            b.item(2, "Task", parent=1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-06 09:00", state="In QA", category="InProgress", assigned=QA)
        )
        res, t = run_s29(b)
        _, t0, t1 = t.instants(b.sprints[0])
        self.assertTrue(t.ours_open(t.hist[1], t0))
        self.assertTrue(t.ours_open(t.hist[1], t1))
        self.assertEqual((res["planned"], [c["id"] for c in res["carry"]]), ([1], [1]))
        self.assertEqual(t.owner(t.hist[1], t1), "Maya Brook")
        self.assertEqual(res["notices"], [])

    def test_scenario_14_cross_team_overlap_and_manager_footnote(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-07 09:00", assigned=LENA)
            .at("2026-11-09 09:00", state="Closed")
        )
        alfa, ta = run_s29(b, "ALFA")
        beta, tb = run_s29(b, "BETA")
        self.assertTrue(ta.owned_delivered(ta.hist[1]))
        self.assertTrue(tb.owned_delivered(tb.hist[1]))
        self.assertEqual((alfa["delivered"], beta["delivered"]), ([1], [1]))
        self.assertAlmostEqual(alfa["build"]["median"], 5.0)
        self.assertAlmostEqual(beta["build"]["median"], 2.0)
        self.assertEqual((alfa["cycle"]["median"], beta["cycle"]["median"]), (8, 3))
        for res in (alfa, beta):
            self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "shared_roster")])
        page = render_manager("S29", [alfa, beta], datetime(2026, 11, 14, 9, 0, tzinfo=UTC))
        self.assertIn("credited to more than one team", page)

    def test_scenario_15_active_plus_blocked_tag(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="Active")
            .at("2026-11-05 09:00", tags=["Blocked"])
            .at("2026-11-08 09:00", tags=[])
            .at("2026-11-09 09:00", state="Closed")
        )
        res, t = run_s29(b)
        self.assertTrue(t.owned_delivered(t.hist[1]))
        self.assertAlmostEqual(res["build"]["median"], 3.0)
        self.assertEqual(res["cycle"]["median"], 7)
        self.assertEqual(
            res["flow"], {"total": 7, "building": 50, "waiting": 50, "other": 0, "states": ["Blocked"]}
        )
        self.assertEqual(res["notices"], [])

    def test_scenario_16_sub_72_minute_build(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="Active")
            .at("2026-11-03 09:30", state="Closed")
        )
        res, _ = run_s29(b)
        self.assertGreater(res["build"]["median"], 0.0)
        self.assertLess(res["build"]["median"], 0.05)
        self.assertEqual(res["flow"], {"total": 1, "building": 100, "waiting": 0, "other": 0, "states": []})
        page = render_manager("S29", [res], datetime(2026, 11, 14, 9, 0, tzinfo=UTC))
        self.assertIn("&lt;0.1 <small>day</small>", page)
        self.assertIn("<td>&lt;0.1</td>", page)
        self.assertNotIn("-0.0", page)
        self.assertNotIn("&amp;lt;0.1", page)

    def test_scenario_17_day_1_created_and_closed(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-02 15:00", state="Closed")
        )
        res, _ = run_s29(b)
        self.assertEqual((res["planned"], res["added"], res["delivered"]), ([], [], [1]))
        self.assertEqual(res["other_unplanned"], [1])
        self.assertEqual(res["delivered_items"][0]["origin"], "Day 1")
        self.assertAlmostEqual(res["build"]["median"], 0.25)
        self.assertEqual(res["flow"], {"total": 1, "building": 100, "waiting": 0, "other": 0, "states": []})
        self.assertEqual(res["notices"], [])

    def test_scenario_18_created_closed_mid_sprint(self):
        b = spec_board()
        add_tracked_anchor(b)
        b.item(1).at("2026-11-05 10:00", iteration=S29_PATH, assigned=MAYA, state="Closed")
        res, t = run_s29(b)
        self.assertTrue(t.owned_delivered(t.hist[1]))
        self.assertEqual((res["planned"], res["added"], res["delivered"]), ([], [], [1]))
        self.assertEqual(res["other_unplanned"], [1])
        self.assertEqual(res["delivered_items"][0]["origin"], "Direct / post-sprint close")
        self.assertIsNone(t.build_us(t.hist[1]))
        self.assertIsNone(t.flow_parts(t.hist[1]))
        self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "no_build_state")])

    def test_scenario_19_normal_sprint_planning_active_story_new_task(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-06 09:00", state="Closed")
        )
        (
            b.item(2, "Task", parent=1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="Active")
            .at("2026-11-06 09:00", state="Closed")
        )
        res, t = run_s29(b)
        _, t0, _ = t.instants(b.sprints[0])
        self.assertTrue(t.ours_open(t.hist[1], t0))
        self.assertEqual(t.totals(t.hist[1], t0).unassigned_build_us, 0)
        self.assertEqual((res["planned"], res["delivered_planned"]), ([1], [1]))
        self.assertAlmostEqual(res["build"]["median"], 3.0)
        self.assertEqual(res["cycle"]["median"], 4)
        self.assertEqual(res["flow"], {"total": 4, "building": 100, "waiting": 0, "other": 0, "states": []})
        self.assertEqual(res["notices"], [])

    def test_scenario_20_indirect_post_close_reopen(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-05 09:00", state="Closed")
            .at("2026-11-06 09:00", state="Removed")
            .at("2026-11-07 09:00", state="Active")
        )
        res, t = run_s29(b)
        self.assertTrue(t.owned_delivered(t.hist[1]))
        self.assertEqual((res["planned"], res["delivered_planned"]), ([1], [1]))
        self.assertAlmostEqual(res["build"]["median"], 3.0)
        self.assertEqual(res["first_pass"]["returned"], [1])
        self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "reopened")])
        self.assertEqual(res["worked_items"][0]["disposition"], "reopened (in progress)")


class MetamorphicRegressionTests(unittest.TestCase):
    """All 11 metamorphic regression tests from Spec §7.2 (1a, 1b, 2, 3, 4, 5, 6, 7a, 7b, 8, 9, 10, 11a, 11b)."""

    def test_m01a_same_timestamp_post_close_parent_reopen(self):
        b1 = spec_board().sprint("S30", "2026-11-16", "2026-11-27", path=S30_PATH)
        (
            b1.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-05 09:00", state="Closed")
        )
        b2 = spec_board().sprint("S30", "2026-11-16", "2026-11-27", path=S30_PATH)
        (
            b2.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-05 09:00", state="Closed")
            .at("2026-11-05 09:00", state="Active", iteration=S30_PATH)
        )
        r1, t1 = run_s29(b1)
        r2, t2 = run_s29(b2)
        self.assertEqual(t1.closed_in(t1.hist[1], S29_PATH), t2.closed_in(t2.hist[1], S29_PATH))
        self.assertEqual(t1.owned_delivered(t1.hist[1]), t2.owned_delivered(t2.hist[1]))
        self.assertEqual(t1.build_us(t1.hist[1]), t2.build_us(t2.hist[1]))
        self.assertEqual(t1.flow_parts(t1.hist[1]), t2.flow_parts(t2.hist[1]))
        self.assertEqual(r1["delivered"], r2["delivered"])
        self.assertEqual((r1["first_pass"]["returned"], r2["first_pass"]["returned"]), ([], [1]))

    def test_m01b_same_timestamp_child_append_isolated(self):
        b1 = spec_board()
        (
            b1.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-05 09:00", state="Closed")
        )
        b1.item(2, "Task", parent=1).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")

        b2 = spec_board()
        (
            b2.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-05 09:00", state="Closed")
        )
        (
            b2.item(2, "Task", parent=1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-05 09:00", assigned=EXT)
        )
        _, t1 = run_s29(b1)
        _, t2 = run_s29(b2)
        self.assertTrue(t1.owned_delivered(t1.hist[1]))
        self.assertTrue(t2.owned_delivered(t2.hist[1]))

    def test_m02_noop_revision_invariance(self):
        def make(with_noops: bool) -> Board:
            b = spec_board()
            it1 = (
                b.item(1, area="Proj\\Core")
                .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
                .at("2026-11-05 09:00", state="In Review")
            )
            if with_noops:
                it1.at("2026-11-06 12:00")
            it1.at("2026-11-08 09:00", state="Closed")
            it2 = b.item(2, area="Proj\\Core").at(
                "2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active"
            )
            if with_noops:
                for day in ("04", "06", "09", "11", "12"):
                    it2.at(f"2026-11-{day} 10:00")
            b.item(3, area="Proj\\Core").at(
                "2026-11-02 09:00", iteration=S29_PATH, assigned=EXT, state="Active"
            ).at("2026-11-06 09:00", state="Closed")
            return b

        r1, _ = run_s29(make(False))
        r2, _ = run_s29(make(True))
        self.assertEqual(r1, r2)

    def test_m03_child_reparenting_and_unlinking_between_parent_revisions(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-08 09:00", state="Closed")
        )
        # External child linked Nov 4..Nov 6 between parent revisions Nov 2 and Nov 8.
        child = b.item(2, "Task").at("2026-11-02 09:00", assigned=EXT, state="Active")
        child.parent = 1
        child.at("2026-11-04 09:00")
        child.parent = None
        child.at("2026-11-06 09:00")
        res, t = run_s29(b)
        g = t.grid(t.hist[1])
        ta = to_us(datetime(2026, 11, 4, 9, 0, tzinfo=UTC))
        tb = to_us(datetime(2026, 11, 6, 9, 0, tzinfo=UTC))
        self.assertIn(ta, g.pts)
        self.assertIn(tb, g.pts)
        self.assertFalse(g.ours_at_tick(ta))
        self.assertTrue(g.ours_at_tick(tb))
        # Maya builds Nov 2..4 (2d) + Nov 6..8 (2d) = 4d; external child took Nov 4..6 (2d).
        self.assertAlmostEqual(res["build"]["median"], 4.0)

    def test_m04_protected_state_qa_po_swap_invariance(self):
        def make(swap_to_qa: bool) -> Board:
            b = spec_board()
            who = QA if swap_to_qa else MAYA
            # Delivered item with Proposed-category Ready for QA + In Review.
            (
                b.item(1)
                .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
                .at("2026-11-04 09:00", state="Ready for QA", category="Proposed", assigned=who)
                .at("2026-11-06 09:00", state="In Review", category="InProgress", assigned=who)
                .at("2026-11-08 09:00", state="Closed")
            )
            # Open Story with child moving to In QA.
            b.item(2).at("2026-11-02 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            (
                b.item(20, "Task", parent=2)
                .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
                .at("2026-11-06 09:00", state="In QA", category="InProgress", assigned=who)
            )
            return b

        r1, t1 = run_s29(make(False))
        r2, t2 = run_s29(make(True))
        t1_end = t1.instants(make(False).sprints[0])[2]
        self.assertEqual(t1.owned_delivered(t1.hist[1]), t2.owned_delivered(t2.hist[1]))
        self.assertEqual(t1.ours_open(t1.hist[2], t1_end), t2.ours_open(t2.hist[2], t1_end))
        self.assertEqual(t1.build_us(t1.hist[1]), t2.build_us(t2.hist[1]))
        self.assertEqual([c["id"] for c in r1["carry"]], [c["id"] for c in r2["carry"]])
        self.assertEqual(r1["removed"], r2["removed"])

    def test_m05_non_actionable_notice_isolation_on_answered_carry(self):
        b = spec_board()
        # Carry-over item #10
        b.item(10, title="Carry story").at(
            "2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active"
        )
        # External handoff away (#11), roster handoff to BETA (#12), no_build_state (#13)
        (
            b.item(11)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-05 09:00", assigned=EXT)
        )
        (
            b.item(12)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-05 09:00", assigned=LENA)
            .at("2026-11-10 09:00", state="Closed")
        )
        (
            b.item(13)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-05 09:00", state="Closed")
        )
        cfg = spec_config()
        data = b.cache()
        closed = team_sprint(data, cfg, PEOPLE, "ALFA", b.sprints[0], Notes(), {}, obs_end=OBS_END_S29)
        kinds = {n["kind"] for n in closed["notices"]}
        self.assertEqual(kinds, {"external_handoff_away", "roster_handoff", "no_build_state"})
        act = team_actions(
            data, cfg, PEOPLE, "ALFA", closed, None, date(2026, 11, 14), {}, obs_end=OBS_END_S29
        )
        notes = parse_notes(
            f"<!-- ledger notes: ALFA={S29_PATH} -->\n"
            "# ALFA\n## Actions\n"
            "| Maya Brook | #10 Carry story | carried over | awaiting vendor API | |\n"
        )
        reconcile_notes(notes, {"ALFA": act}, {"ALFA": b.sprints[0]}, date(2026, 11, 14))
        row10 = next(r for r in act["rows"] if r["id"] == 10)
        self.assertTrue(row10["handled"])
        self.assertFalse(row10["worse"])
        baseline = next(r for r in notes.teams["ALFA"]["Actions"] if r["id"] == 10)["answered"]
        # Rerun reconciliation: baseline unchanged, no KeyError, no worsening, reason preserved.
        reconcile_notes(notes, {"ALFA": act}, {"ALFA": b.sprints[0]}, date(2026, 11, 14))
        self.assertEqual(
            next(r for r in notes.teams["ALFA"]["Actions"] if r["id"] == 10)["answered"], baseline
        )
        self.assertFalse(row10["worse"])
        self.assertEqual(notes.state["ALFA"]["i:10"]["answer"], "awaiting vendor API")

    def test_m06_historical_today_reproducibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vac = root / "vac.xlsx"
            rows = calendar_rows()
            rows[4] = {4: "Maya Brook", 3: "Alfa"}
            del rows[5]
            build_workbook(str(vac), rows, ["G2:AJ2", "AK2:BO2"])
            cfg = spec_config()
            cfg.vacations = str(vac)
            save_config(tmp, cfg)
            write_team(str(root / "team.csv"), [PEOPLE[0]])
            b = spec_board().sprint("S30", "2026-11-16", "2026-11-27", path=S30_PATH)
            it1 = (
                b.item(1, title="Auth")
                .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
                .at("2026-11-06 09:00", state="Ready for QA")
                .at("2026-11-10 09:00", state="Closed")
            )
            it2 = b.item(2, title="Sync").at(
                "2026-11-16 09:00", iteration=S30_PATH, assigned=MAYA, state="Active"
            )
            (root / "cache").mkdir()
            (root / CACHE_FILE).write_text(
                json.dumps(b.cache(fetched="2026-11-30T00:00:00Z")), encoding="utf-8"
            )

            def run_both() -> tuple[str, str, str]:
                out = io.StringIO()
                code = cli.main(["--dir", tmp, "report", "--offline", "--today", "2026-11-18"], out=out)
                self.assertEqual(code, 0, out.getvalue())
                pout = io.StringIO()
                pcode = cli.main(
                    ["--dir", tmp, "person", MAYA, "--offline", "--today", "2026-11-18"], out=pout
                )
                self.assertEqual(pcode, 0, pout.getvalue())

                def strip_gen(s: str) -> str:
                    return re.sub(r".*generated .*\n", "", s)

                return (
                    strip_gen((root / "reports" / "s29" / "manager_2026-11-18.html").read_text()),
                    strip_gen((root / "reports" / "s29" / "dm_2026-11-18.html").read_text()),
                    strip_gen((root / "people" / "person_Maya_Brook_2026-11-18.html").read_text()),
                )

            before = run_both()
            # Append future revisions >= 2026-11-18 00:00Z (reopen #1, close #2, add #3).
            it1.at("2026-11-18 00:00", state="Active")
            it2.at("2026-11-18 10:00", state="Closed")
            b.item(3).at("2026-11-19 09:00", iteration=S30_PATH, assigned=MAYA, state="Active")
            (root / CACHE_FILE).write_text(
                json.dumps(b.cache(fetched="2026-11-30T00:00:00Z")), encoding="utf-8"
            )
            after = run_both()
            self.assertEqual(before, after)

    def test_m07a_and_m07b_type_change_after_t0_undelivered_vs_delivered(self):
        b = spec_board()
        # 7a: undelivered planned Story changed to Task between t0 and t1 -> stays planned, moves to removed.
        undeliv = b.item(1).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
        undeliv.type = "Task"
        undeliv.at("2026-11-06 09:00")
        # 7b: already-delivered planned Story changed to Task after ev.t_eff (before t1) -> stays delivered_planned.
        deliv = (
            b.item(2)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-05 09:00", state="Closed")
        )
        deliv.type = "Task"
        deliv.at("2026-11-08 09:00")
        res, _ = run_s29(b)
        self.assertEqual(res["planned"], [1, 2])
        self.assertEqual(res["removed"], [1])
        self.assertEqual(res["delivered_planned"], [2])
        self.assertEqual(res["carry"], [])
        self.assertEqual(
            len(res["planned"]), len(res["delivered_planned"]) + len(res["removed"]) + len(res["carry"])
        )

    def test_m08_zero_delivery_staffed_sprint_kept_in_denominator(self):
        b = (
            Board("UTC")
            .sprint("S28", "2026-10-19", "2026-10-30", path="Proj\\TeamA\\S28")
            .sprint("S29", "2026-11-02", "2026-11-13", path="Proj\\TeamA\\S29")
        )
        # S28: 1 delivery (10 PD available).
        (
            b.item(1)
            .at("2026-10-19 09:00", iteration="Proj\\TeamA\\S28", assigned=MAYA, state="Active")
            .at("2026-10-23 09:00", state="Closed")
        )
        # S29: only external-built In Review ticket -> 0 deliveries, still 10 PD available.
        (
            b.item(2)
            .at("2026-10-20 09:00", iteration="Proj\\TeamA\\S29", assigned=EXT, state="Active")
            .at("2026-11-03 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-05 09:00", state="Closed")
        )
        cfg = spec_config()
        cfg.teams["ALFA"]["iteration_root"] = "Proj\\TeamA"
        data = b.cache()
        sprints = team_sprints(data, cfg, PEOPLE, "ALFA", obs_end=OBS_END_S29)
        self.assertEqual([s["name"] for s in sprints], ["S28", "S29"])
        res = team_sprint(data, cfg, PEOPLE, "ALFA", b.sprints[1], Notes(), {}, obs_end=OBS_END_S29)
        # 1 delivery across 20 PD = 0.5 per 10 PD (NOT 1.0 per 10 PD!).
        self.assertAlmostEqual(res["throughput"]["per10"], 0.5)

    def test_m09_monotonicity_before_filtering(self):
        b = spec_board()
        b.item(1).at("2026-11-02 12:00", iteration=S29_PATH, assigned=MAYA, state="Active").at(
            "2026-11-02 11:00", state="Closed"
        )
        obs = to_us(datetime(2026, 11, 2, 11, 30, tzinfo=UTC))
        t = _Team(b.cache(), spec_config(), PEOPLE, "ALFA", obs_end=obs)
        h = t.hist[1]
        self.assertTrue(h.monotonic_warnings)
        self.assertEqual(h.visible_events(obs), [])
        self.assertIsNone(h.state_before(obs, obs))

    def test_m10_grid_refinement_invariance(self):
        # Protected deficit crossing (1-us crossing!) AND unassigned-building interval.
        def build(extra_split: bool) -> Board:
            b = spec_board()
            # Item 1: 1d ext In Review -> Maya In Review (crosses at exactly +1d - 1us).
            it1 = (
                b.item(1, title="Initial")
                .at("2026-11-02 09:00", iteration=S29_PATH, assigned=EXT, state="In Review")
                .at("2026-11-03 09:00", assigned=MAYA)
            )
            if extra_split:
                row = dict(it1.rows[-1])
                row.update(rev=3, changed="2026-11-03T09:00:00.000001Z", title="Tweak")
                it1.rows.append(row)
            # Item 2: Maya In Review -> unassigned Active.
            it2 = (
                b.item(2, title="Initial")
                .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="In Review")
                .at("2026-11-03 09:00", state="Active", assigned=None)
            )
            if extra_split:
                row = dict(it2.rows[-1])
                row.update(rev=3, changed="2026-11-03T09:00:00.000001Z", title="Tweak")
                it2.rows.append(row)
            return b

        r1, t1 = run_s29(build(False))
        r2, t2 = run_s29(build(True))
        _, _, t1_end = t1.instants(build(False).sprints[0])
        cross_1 = to_us(datetime(2026, 11, 4, 8, 59, 59, 999999, tzinfo=UTC))
        unass_2 = to_us(datetime(2026, 11, 3, 9, 0, tzinfo=UTC))
        for item_id in (1, 2):
            g1, g2 = t1.grid(t1.hist[item_id]), t2.grid(t2.hist[item_id])
            for probe in (
                to_us(datetime(2026, 11, 3, 8, 59, 59, 999999, tzinfo=UTC)),
                to_us(datetime(2026, 11, 3, 9, 0, tzinfo=UTC)),
                to_us(datetime(2026, 11, 3, 9, 0, 0, 1, tzinfo=UTC)),
                to_us(datetime(2026, 11, 4, 8, 59, 59, 999998, tzinfo=UTC)),
                cross_1,
                to_us(datetime(2026, 11, 4, 9, 0, tzinfo=UTC)),
                t1_end - 1,
            ):
                self.assertEqual(g1.ours_at_tick(probe), g2.ours_at_tick(probe), f"id={item_id} u={probe}")
            self.assertEqual(t1.ours_open(t1.hist[item_id], t1_end), t2.ours_open(t2.hist[item_id], t1_end))
            self.assertEqual(
                t1.episode_start(t1.hist[item_id], t1_end), t2.episode_start(t2.hist[item_id], t1_end)
            )
            self.assertEqual(
                t1.open_age(t1.hist[item_id], t1_end, date(2026, 11, 13)),
                t2.open_age(t2.hist[item_id], t1_end, date(2026, 11, 13)),
            )
        # Ground-truth crossing assertions on BOTH coarse and refined grids.
        for t_obj in (t1, t2):
            g_item1 = t_obj.grid(t_obj.hist[1])
            self.assertFalse(g_item1.ours_at_tick(cross_1 - 1))
            self.assertTrue(g_item1.ours_at_tick(cross_1))
            self.assertTrue(t_obj.ours_open(t_obj.hist[1], t1_end))
            self.assertEqual(t_obj.episode_start(t_obj.hist[1], t1_end), (cross_1, cross_1))

            g_item2 = t_obj.grid(t_obj.hist[2])
            self.assertTrue(g_item2.ours_at_tick(unass_2 - 1))
            self.assertFalse(g_item2.ours_at_tick(unass_2))
            self.assertFalse(t_obj.ours_open(t_obj.hist[2], t1_end))
            self.assertIsNone(t_obj.episode_start(t_obj.hist[2], t1_end))
        self.assertEqual(r1["planned"], r2["planned"])
        self.assertEqual([c["id"] for c in r1["carry"]], [c["id"] for c in r2["carry"]])

    def test_m11a_incomplete_cache_rogue_future_and_pre_sprint_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vac = root / "vac.xlsx"
            rows = calendar_rows()
            rows[4] = {4: "Maya Brook", 3: "Alfa"}
            del rows[5]
            build_workbook(str(vac), rows, ["G2:AJ2", "AK2:BO2"])
            cfg = spec_config()
            cfg.vacations = str(vac)
            save_config(tmp, cfg)
            write_team(str(root / "team.csv"), [PEOPLE[0]])
            b = (
                Board("UTC")
                .sprint("S29", "2026-11-02", "2026-11-13", path=S29_PATH)
                .sprint("S30", "2026-11-16", "2026-11-20", path=S30_PATH)
                .sprint("S31", "2026-11-23", "2026-12-04", path="Proj\\S31")
            )
            # Item 1 carried on S29, has a ROGUE future close on Tue Nov 24 (after Friday noon cache Nov 20 12:00Z).
            (
                b.item(1, title="Carry item")
                .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
                .at("2026-11-24 09:00", state="Closed")
            )
            (root / "cache").mkdir()
            (root / CACHE_FILE).write_text(
                json.dumps(b.cache(fetched="2026-11-20T12:00:00Z")), encoding="utf-8"
            )
            # Default run on Monday Nov 23: excludes rogue Nov 24, refuses to settle S30, picks S29, shows pre-sprint notice.
            out = io.StringIO()
            code = cli.main(["--dir", tmp, "report", "--offline", "--today", "2026-11-23"], out=out)
            self.assertEqual(code, 0, out.getvalue())
            self.assertIn("work item #1 has 1 revision after cached fetch time; excluded", out.getvalue())
            self.assertIn("S30 ended after cached board data", out.getvalue())
            self.assertIn("sprint: S29", out.getvalue())
            self.assertIn("ALFA carry-over without note: #1", out.getvalue())
            dm_html = (root / "reports" / "s29" / "dm_2026-11-23.html").read_text(encoding="utf-8")
            self.assertIn("No running snapshot yet", dm_html)
            # Explicit --sprint S30 must fail cleanly.
            err = io.StringIO()
            code_err = cli.main(
                ["--dir", tmp, "report", "--offline", "--today", "2026-11-23", "--sprint", "S30"], out=err
            )
            self.assertEqual(code_err, 1)
            self.assertIn("cached board data ends before sprint S30 finished", err.getvalue())

    def test_m11b_day0_suppressed_and_preserves_closed_actions_day2_active(self):
        b = spec_board().sprint("S30", "2026-11-16", "2026-11-27", path=S30_PATH)
        # Closed sprint S29: Maya had an open item (delivered nothing -> Nothing delivered); Lena had No work.
        b.item(1).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
        cfg = spec_config()
        people = [PEOPLE[0], Person("Ivan Holt", ["ivan@v"], "ALFA", None, None)]
        data = b.cache(fetched="2026-11-20T00:00:00Z")
        obs_mon = to_us(day_start(date(2026, 11, 16), local_tz("UTC")))
        closed = team_sprint(data, cfg, people, "ALFA", b.sprints[0], Notes(), {}, obs_end=obs_mon)
        # Monday Nov 16 (today == S30.start -> now == s0 -> running_active == False)
        act_mon = team_actions(
            data, cfg, people, "ALFA", closed, b.sprints[1], date(2026, 11, 16), {}, obs_end=obs_mon
        )
        self.assertIsNone(act_mon["current"])
        self.assertIn("No running snapshot yet", act_mon["running_pending_note"])
        badges_mon = {(r["person"], r["badge"]) for r in act_mon["rows"] if r["id"] is None}
        self.assertEqual(badges_mon, {("Maya Brook", "Nothing delivered"), ("Ivan Holt", "No work")})
        dm_mon = render_dm("S29", [dict(closed, actions=act_mon)], datetime(2026, 11, 16, 9, 0, tzinfo=UTC))
        self.assertIn("No running snapshot yet", dm_mon)
        self.assertIn("Nothing delivered", dm_mon)
        self.assertIn("No work", dm_mon)
        # Tuesday Nov 17 (today == S30.start + 1d -> now > s0 -> running_active == True)
        b.item(2).at("2026-11-16 10:00", iteration=S30_PATH, assigned=MAYA, state="Active")
        b.item(3).at("2026-11-17 09:00", iteration=S30_PATH, assigned=MAYA, state="Active")  # at/after now
        data2 = b.cache(fetched="2026-11-20T00:00:00Z")
        obs_tue = to_us(day_start(date(2026, 11, 17), local_tz("UTC")))
        act_tue = team_actions(
            data2, cfg, people, "ALFA", closed, b.sprints[1], date(2026, 11, 17), {}, obs_end=obs_tue
        )
        self.assertIsNotNone(act_tue["current"])
        self.assertEqual(act_tue["current"]["day"], 1)
        self.assertEqual(act_tue["current"]["planned"], [2])
        self.assertNotIn(3, [r["id"] for r in act_tue["rows"]])


    def test_proposed_story_with_active_child_notice_names_team_in_closed_and_running_sprint(self):
        b = spec_board().sprint("S30", "2026-11-16", "2026-11-27", path=S30_PATH)
        b.item(1).at("2026-11-02 09:00", iteration=S29_PATH, assigned=EXT, state="New")
        b.item(2, "Task", parent=1).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
        b.item(3).at("2026-11-16 09:00", iteration=S30_PATH, assigned=EXT, state="New")
        b.item(4, "Task", parent=3).at("2026-11-16 09:00", iteration=S30_PATH, assigned=MAYA, state="Active")
        cfg = spec_config()
        data = b.cache(fetched="2026-11-20T00:00:00Z")
        obs = to_us(day_start(date(2026, 11, 18), local_tz("UTC")))
        closed = team_sprint(data, cfg, PEOPLE, "ALFA", b.sprints[0], Notes(), {}, obs_end=obs)
        texts = {n["id"]: n["text"] for n in closed["notices"] if n["kind"] == "proposed_with_active_kids"}
        self.assertIn("while ALFA has active child tasks under it", texts[1])
        act = team_actions(
            data, cfg, PEOPLE, "ALFA", closed, b.sprints[1], date(2026, 11, 18), {}, obs_end=obs
        )
        run = {n["id"]: n["text"] for n in act["notices"] if n["kind"] == "proposed_with_active_kids"}
        self.assertIn("while ALFA has active child tasks under it", run[3])
        for text in [*texts.values(), *run.values()]:
            self.assertNotRegex(text, r"(?i)\bours?\b")


class MathematicalInvariantsTests(unittest.TestCase):
    """Explicit verification of all 7 mathematical invariants from Spec §6 across randomized fixtures."""

    def test_all_seven_invariants_across_randomized_multi_vendor_board(self):
        rng = random.Random(42)  # noqa: S311
        b = (
            Board("UTC")
            .sprint("S28", "2026-10-19", "2026-10-30", path="Proj\\S28")
            .sprint("S29", "2026-11-02", "2026-11-13", path=S29_PATH)
            .sprint("S30", "2026-11-16", "2026-11-27", path=S30_PATH)
        )
        actors = [MAYA, LENA, EXT, QA, None]
        states = [
            ("New", "Proposed"),
            ("Active", "InProgress"),
            ("In Review", "InProgress"),
            ("Ready for QA", "Proposed"),
            ("In QA", "InProgress"),
            ("On Hold", "InProgress"),
            ("Closed", "Completed"),
            ("Removed", "Removed"),
        ]
        iters = ["Proj\\S28", S29_PATH, S30_PATH, "Proj"]
        base = datetime(2026, 10, 18, 9, 0, tzinfo=UTC)

        for idx in range(1, 36):
            wtype = "User Story" if idx <= 25 else "Task"
            parent = rng.randint(1, 15) if wtype == "Task" else None
            it = b.item(idx, type=wtype, parent=parent)
            cur_t = base + timedelta(hours=rng.randint(0, 400))
            for _step in range(rng.randint(2, 7)):
                st, cat = rng.choice(states)
                tags = ["Blocked"] if rng.random() < 0.15 else []
                reason = "Cut" if st == "Closed" and rng.random() < 0.1 else ""
                it.at(
                    cur_t.strftime("%Y-%m-%d %H:%M"),
                    state=st,
                    category=cat,
                    iteration=rng.choice(iters),
                    assigned=rng.choice(actors),
                    reason=reason,
                    tags=tags,
                )
                cur_t += timedelta(hours=rng.randint(1, 72))

        cfg = spec_config(alfa_count="stories", beta_count="tasks")
        data = b.cache(fetched="2026-12-10T00:00:00Z")
        obs = to_us(datetime(2026, 11, 28, 0, 0, tzinfo=UTC))

        for team_name in ("ALFA", "BETA"):
            t = _Team(data, cfg, PEOPLE, team_name, obs_end=obs)
            for sprint in b.sprints[:2]:
                res = team_sprint(data, cfg, PEOPLE, team_name, sprint, Notes(), {}, obs_end=obs)
                _s0, t0, t1 = t.instants(sprint)
                planned = set(res["planned"])
                dp = set(res["delivered_planned"])
                removed = set(res["removed"])
                handed_off = set(res["handed_off"])
                carry = {c["id"] for c in res["carry"]}

                # Invariant 1: 4-way Scope conservation.
                for a, b_set in (
                    (dp, removed),
                    (dp, handed_off),
                    (dp, carry),
                    (removed, handed_off),
                    (removed, carry),
                    (handed_off, carry),
                ):
                    self.assertEqual(a & b_set, set())
                self.assertEqual(dp | removed | handed_off | carry, planned)
                self.assertEqual(len(planned), len(dp) + len(removed) + len(handed_off) + len(carry))

                # Invariant 2: Witness-backed added & exhaustive disjoint 5-way origins.
                for item_id in res["added"]:
                    self.assertNotIn(item_id, planned)
                    h = t.hist[item_id]
                    ev = h.first_delivered_event(obs)
                    upper = min(t1, ev[1]) if ev is not None else t1
                    self.assertTrue(t._on_s_and_ours_witness(h, sprint["path"], t0, upper))
                valid_origins = {"Planned", "Pre-sprint", "Day 1", "Added", "Direct / post-sprint close"}
                self.assertEqual([d["id"] for d in res["delivered_items"]], res["delivered"])
                for d in res["delivered_items"]:
                    self.assertIn(d["origin"], valid_origins)

                # Invariant 3: Strict positive measured build time.
                for item_id in res["delivered"]:
                    h = t.hist[item_id]
                    ev = h.first_delivered_event(obs)
                    assert ev is not None
                    if t.totals(h, ev[1]).our_build_us > 0:
                        bus = t.build_us(h)
                        self.assertIsNotNone(bus)
                        assert bus is not None
                        self.assertGreater(bus, 0)
                    else:
                        self.assertIsNone(t.build_us(h))

                # Invariant 4: Exact integer flow partition & unique 100% sum.
                for item_id in res["delivered"]:
                    h = t.hist[item_id]
                    ev = h.first_delivered_event(obs)
                    assert ev is not None
                    fp = t.flow_parts(h)
                    s_own = t.first_ours_owned_active(h, ev)
                    if s_own is not None and ev[1] > s_own:
                        self.assertIsNotNone(fp)
                        assert fp is not None
                        self.assertEqual(fp[0] + fp[1] + fp[2], ev[1] - s_own)
                        self.assertTrue(all(x >= 0 for x in fp[:3]))
                    else:
                        self.assertIsNone(fp)
                if res["flow"] is not None:
                    self.assertEqual(
                        res["flow"]["building"] + res["flow"]["waiting"] + res["flow"]["other"], 100
                    )
                    self.assertTrue(all(res["flow"][k] >= 0 for k in ("building", "waiting", "other")))

                # Invariant 5 & 6: Protected QA safety & no review-only inheritance on every grid interval.
                for h in t.hist.values():
                    g = t.grid(h)
                    for idx, iv in enumerate(g.ivs):
                        tot_after = g.prefix[idx].add(1, iv.rates, iv.active_builders)
                        if tot_after.total_build_us > 0 and tot_after.our_build_us == 0:
                            r = h.state_at_us(iv.lo, obs)
                            if r is not None and (iv.is_test or iv.is_waiting or iv.is_held):
                                self.assertFalse(iv.ours)
                    ev = h.first_delivered_event(obs)
                    if ev is not None:
                        tot_ev = t.totals(h, ev[1])
                        if tot_ev.total_build_us > 0 and tot_ev.our_build_us == 0:
                            self.assertFalse(t.owned_delivered(h))
                        if tot_ev.total_build_us == 0 and tot_ev.total_prot_us > 0:
                            expected_b2 = (
                                tot_ev.our_prot_us > 0
                                and tot_ev.our_prot_us >= tot_ev.non_ours_prot_us + tot_ev.unassigned_prot_us
                            )
                            self.assertEqual(t.owned_delivered(h), expected_b2)

                # Invariant 7: Delivered event immutability under appended post-close parent + child revisions.
                for item_id in res["delivered"][:5]:
                    h = t.hist[item_id]
                    ev = h.first_delivered_event(obs)
                    assert ev is not None
                    snap = (
                        t.closed_in(h, sprint["path"]),
                        t.owned_delivered(h),
                        t.build_us(h),
                        t.team_cycle_days(h),
                        t.flow_parts(h),
                    )
                    mut_data = json.loads(json.dumps(data))
                    child_ids = sorted(t.children.get(item_id, ()))
                    all_times = [
                        *h.times_us,
                        *(ts for cid in child_ids if cid in t.hist for ts in t.hist[cid].times_us),
                    ]
                    post_parent_us = max(all_times) + 3_600_000_000  # +1h after latest parent/child rev
                    post_child_us = post_parent_us + 3_600_000_000  # +2h after latest parent/child rev
                    self.assertLess(post_child_us, obs)
                    extra_parent = dict(ev[2])
                    extra_parent.update(
                        rev=max(r["rev"] for r in mut_data["revisions"] if r["id"] == item_id) + 1,
                        changed=from_us(post_parent_us).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        state="Active",
                        category="InProgress",
                        assigned=EXT,
                        type="Task",
                    )
                    mut_data["revisions"].append(extra_parent)
                    if child_ids:
                        cid = child_ids[0]
                        last_child = [r for r in mut_data["revisions"] if r["id"] == cid][-1]
                        extra_child = dict(last_child)
                        extra_child.update(
                            rev=last_child["rev"] + 1,
                            changed=from_us(post_child_us).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            state="Active",
                            category="InProgress",
                            assigned=EXT,
                            parent=item_id,
                        )
                        mut_data["revisions"].append(extra_child)
                    new_child_id = max(r["id"] for r in mut_data["revisions"]) + 1
                    mut_data["revisions"].append(
                        {
                            "id": new_child_id,
                            "rev": 1,
                            "changed": from_us(post_child_us).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "type": "Task",
                            "state": "Active",
                            "category": "InProgress",
                            "reason": "",
                            "iteration": sprint["path"],
                            "area": ev[2]["area"],
                            "assigned": EXT,
                            "parent": item_id,
                            "title": f"Post-close child {new_child_id}",
                            "tags": [],
                        }
                    )
                    t_mut = _Team(mut_data, cfg, PEOPLE, team_name, obs_end=obs)
                    hm = t_mut.hist[item_id]
                    self.assertEqual(
                        (
                            t_mut.closed_in(hm, sprint["path"]),
                            t_mut.owned_delivered(hm),
                            t_mut.build_us(hm),
                            t_mut.team_cycle_days(hm),
                            t_mut.flow_parts(hm),
                        ),
                        snap,
                    )


class ExtraV9CoverageTests(unittest.TestCase):
    """Rollover, HTML escaping/arrows, closed Blocked tag, WIP exclusions, Branch-2 delivery, ado.py, perf."""

    def test_year_quarter_and_safe_pi_rollover_preserve_carryovers(self):
        rollover_cases = [
            ("year", "Proj\\TeamA\\2026\\Sprint 26", "Proj\\TeamA\\2027\\Sprint 1"),
            ("quarter", "Proj\\TeamA\\Q4\\Sprint 12", "Proj\\TeamA\\Q1\\Sprint 1"),
            ("pi", "Proj\\Train\\PI-4\\Sprint 4", "Proj\\Train\\PI-5\\Sprint 1"),
        ]
        for label, p1, p2 in rollover_cases:
            with self.subTest(rollover=label):
                b = (
                    Board("UTC")
                    .sprint("S1", "2026-12-14", "2026-12-25", path=p1)
                    .sprint("S2", "2026-12-28", "2027-01-08", path=p2)
                )
                (
                    b.item(1)
                    .at("2026-12-14 09:00", iteration=p1, assigned=MAYA, state="Active")
                    .at("2026-12-23 15:00", iteration=p2)
                )
                cfg = spec_config()
                data = b.cache()
                obs = to_us(day_end(date(2027, 1, 9), local_tz("UTC")))
                r1 = team_sprint(data, cfg, PEOPLE, "ALFA", b.sprints[0], Notes(), {}, obs_end=obs)
                r2 = team_sprint(data, cfg, PEOPLE, "ALFA", b.sprints[1], Notes(), {}, obs_end=obs)
                self.assertEqual([(c["id"], c["sprints"]) for c in r1["carry"]], [(1, 1)])
                self.assertEqual([(c["id"], c["sprints"]) for c in r2["carry"]], [(1, 2)])
                self.assertEqual(r1["removed"], [])

    def test_sub_precision_html_escaping_and_delta_arrows(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-02 09:20", state="Closed")
        )
        base, _ = run_s29(b)
        base["windows"] = {"now": ["S27", "S28", "S29"], "before": ["S24", "S25", "S26"]}

        # 2.5 days -> <0.1 day (green down arrow!)
        t1 = dict(base, build={"median": 0.02, "n": 1, "scored": 1, "before": 2.5})
        t1["trend"] = [dict(base["trend"][0], build=0.02)]
        page1 = render_manager("S29", [t1], datetime(2026, 11, 14, 9, 0, tzinfo=UTC))
        self.assertIn('<span class="n">&lt;0.1 <small>day</small></span>', page1)
        self.assertIn('<span class="d up">▼ from 2.5 days vs sprints S24–S26</span>', page1)
        self.assertIn("<td>Build time median (days)</td><td>&lt;0.1</td>", page1)
        self.assertNotIn("&amp;lt;0.1", page1)

        # <0.1 day -> 0.1 days (red up arrow, single-escaped before_text!)
        t2 = dict(base, build={"median": 0.1, "n": 1, "scored": 1, "before": 0.02})
        page2 = render_manager("S29", [t2], datetime(2026, 11, 14, 9, 0, tzinfo=UTC))
        self.assertIn('<span class="d down">▲ from &lt;0.1 day vs sprints S24–S26</span>', page2)
        self.assertNotIn("&amp;lt;0.1", page2)

        # <0.1 day -> <0.1 day (no arrow!)
        t3 = dict(base, build={"median": 0.01, "n": 1, "scored": 1, "before": 0.03})
        page3 = render_manager("S29", [t3], datetime(2026, 11, 14, 9, 0, tzinfo=UTC))
        self.assertNotIn('class="d ', page3)

    def test_closed_item_retaining_blocked_tag_never_inflates_wait_or_hold(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-04 09:00", state="Closed", tags=["Blocked"])
        )
        res, t = run_s29(b)
        self.assertEqual(t.held_days(t.hist[1], b.sprints[0]), 0)
        self.assertEqual(res["flow"], {"total": 3, "building": 100, "waiting": 0, "other": 0, "states": []})
        self.assertEqual(res["people"][0]["held"], [])

    def test_too_much_wip_excludes_protected_and_post_task_stories(self):
        b = spec_board()
        # 3 genuine building items (#1..#3) -> NOT over WIP_FLAG (3).
        for i in (1, 2, 3):
            b.item(i).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
        # Protected items that MUST NOT count toward WIP: QA (#4), In Review (#5), On Hold (#6), Blocked (#7).
        b.item(4).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active").at(
            "2026-11-03 09:00", state="Ready for QA", assigned=QA
        )
        b.item(5).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active").at(
            "2026-11-03 09:00", state="In Review"
        )
        b.item(6).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active").at(
            "2026-11-03 09:00", state="On Hold"
        )
        b.item(7).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active").at(
            "2026-11-03 09:00", tags=["Blocked"]
        )
        # Post-task-completion Story (#8): Active Story whose only child Task is Closed -> MUST NOT count toward WIP!
        b.item(8).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
        (
            b.item(80, "Task", parent=8)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-04 09:00", state="Closed")
        )
        res, _ = run_s29(b)
        maya = next(p for p in res["people"] if p["name"] == "Maya Brook")
        self.assertEqual(maya["in_progress"], [1, 2, 3])
        self.assertEqual([a for a in res["attention"] if a["kind"] == "wip"], [])

    def test_branch2_qa_closed_delivery_never_fires_nothing_delivered(self):
        b = spec_board()
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="In Review")
            .at("2026-11-06 09:00", state="Closed")
        )
        res, _ = run_s29(b)
        maya = next(p for p in res["people"] if p["name"] == "Maya Brook")
        self.assertEqual(maya["delivered"], [1])
        self.assertEqual([a for a in res["attention"] if a["kind"] in ("nothing", "none")], [])

    def test_ado_fetch_expands_children_and_unlisted_bug_parents_after_ever_and_known(self):
        wiql_queries: list[str] = []
        rev_calls: list[int] = []

        def fake_http(method: str, url: str, body: dict | None = None) -> dict:
            if "wit/wiql" in url:
                q = (body or {}).get("query", "")
                wiql_queries.append(q)
                if "AreaPath" in q:
                    return {"workItems": [{"id": 10}]}
                if "AssignedTo] EVER" in q:
                    return {"workItems": [{"id": 20}]}
                if "[System.Parent] IN" in q:
                    # Expand query (10) | EVER (20) first, then unlisted-Bug parent (40), NOT known (30)!
                    if "10,20" in q and "30" not in q:
                        return {"workItems": [{"id": 11}]}
                    if "IN (40)" in q:
                        return {"workItems": [{"id": 41}]}
                    return {"workItems": []}
            if "/revisions?" in url:
                wid = int(re.search(r"workitems/(\d+)/revisions", url).group(1))
                rev_calls.append(wid)
                fixtures = {
                    10: ("User Story", "Active", None),
                    11: ("Task", "Active", 10),
                    20: ("Bug", "Active", 40),  # Unlisted Bug whose parent #40 is outside query/EVER/known!
                    30: ("User Story", "Active", None),
                    40: ("User Story", "Active", None),
                    41: ("Task", "Active", 40),  # Sibling task under unlisted-Bug parent #40!
                }
                wt, st, par = fixtures[wid]
                return {
                    "value": [
                        {
                            "id": wid,
                            "rev": 1,
                            "fields": {
                                "System.ChangedDate": "2026-11-03T09:00:00Z",
                                "System.WorkItemType": wt,
                                "System.State": st,
                                "System.Reason": "New",
                                "System.IterationPath": S29_PATH,
                                "System.AreaPath": "Proj\\Core",
                                "System.AssignedTo": {"uniqueName": EXT if wid in (11, 41) else MAYA},
                                "System.Parent": par,
                                "System.Title": f"Item {wid}",
                            },
                        }
                    ]
                }
            if "processconfiguration" in url:
                return {
                    "requirementBacklog": {"workItemTypes": [{"name": "User Story"}]},
                    "taskBacklog": {"workItemTypes": [{"name": "Task"}]},
                }
            if "/states" in url:
                return {"value": [{"name": "Active", "category": "InProgress"}]}
            if "classificationnodes/Iterations" in url:
                return {
                    "name": "Proj",
                    "path": "\\Proj\\Iteration",
                    "children": [
                        {
                            "name": "S29",
                            "path": "\\Proj\\Iteration\\S29",
                            "attributes": {"startDate": "2026-11-02", "finishDate": "2026-11-13"},
                        }
                    ],
                }
            if "workitemsbatch" in url:
                return {
                    "value": [
                        {"id": i, "fields": {"System.Title": f"T{i}"}} for i in (body or {}).get("ids", [])
                    ]
                }
            raise AssertionError(f"unexpected call: {method} {url}")

        client = Client("https://dev.azure.com/acme", "Proj", http=fake_http)
        data = fetch(client, "Proj\\Core", [MAYA], date(2026, 11, 14), known=[30])
        # Verify microsecond fetched timestamp format.
        self.assertRegex(data["fetched"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$")
        # Verify child expansion ran over query|EVER and unlisted-Bug parents (not known), and known #30 refreshed!
        parent_wiql = [q for q in wiql_queries if "[System.Parent] IN" in q]
        self.assertEqual(len(parent_wiql), 2)
        self.assertIn("10,20", parent_wiql[0])
        self.assertNotIn("30", parent_wiql[0])
        self.assertIn("IN (40)", parent_wiql[1])
        self.assertEqual(sorted(set(rev_calls)), [10, 11, 20, 30, 40, 41])
        self.assertEqual(sorted({r["id"] for r in data["revisions"]}), [10, 11, 20, 30, 40, 41])

    def test_large_multi_child_story_performance(self):
        b = spec_board()
        base = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
        story = b.item(1).at("2026-11-02 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
        for c in range(1, 51):
            child = b.item(100 + c, "Task", parent=1)
            for rev in range(10):
                ts = (base + timedelta(minutes=c * 5 + rev * 60)).strftime("%Y-%m-%d %H:%M")
                st = "Closed" if rev == 9 else ("In QA" if rev == 7 else "Active")
                who = MAYA if (c + rev) % 2 == 0 else EXT
                child.at(
                    ts,
                    iteration=S29_PATH,
                    assigned=who,
                    state=st,
                    category="Completed" if st == "Closed" else "InProgress",
                )
        story.at("2026-11-12 15:00", state="Closed")
        data = b.cache()
        cfg = spec_config()
        t0 = time.perf_counter()
        res = team_sprint(data, cfg, PEOPLE, "ALFA", b.sprints[0], Notes(), {}, obs_end=OBS_END_S29)
        elapsed = time.perf_counter() - t0
        self.assertEqual(res["delivered"], [1])
        self.assertLess(elapsed, 0.5, f"50-child / 500-rev Story took {elapsed:.3f}s")


class CodeReviewRegressionTests(unittest.TestCase):
    """Targeted regression tests for code review findings."""

    def test_concurrent_other_roster_and_external_children_not_double_counted(self):
        b = spec_board()
        b.item(1).at("2026-11-02 09:00", iteration=S29_PATH, assigned=EXT, state="Active").at(
            "2026-11-08 09:00", state="Closed"
        )
        # Ours: 3 days (Nov 2 09:00 -> Nov 5 09:00).
        b.item(10, "Task", parent=1).at(
            "2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active"
        ).at("2026-11-05 09:00", state="Closed")
        # Concurrent other_roster (2d) + external (2d) from Nov 5 09:00 -> Nov 7 09:00.
        b.item(11, "Task", parent=1).at(
            "2026-11-05 09:00", iteration=S29_PATH, assigned=LENA, state="Active"
        ).at("2026-11-07 09:00", state="Closed")
        b.item(12, "Task", parent=1).at(
            "2026-11-05 09:00", iteration=S29_PATH, assigned=EXT, state="Active"
        ).at("2026-11-07 09:00", state="Closed")
        res, t = run_s29(b)
        ev = t.hist[1].first_delivered_event(OBS_END_S29)
        assert ev is not None
        tot = t.totals(t.hist[1], ev[1])
        day_us = 86_400_000_000
        self.assertEqual(tot.our_build_us, 3 * day_us)
        self.assertEqual(tot.non_ours_build_us, 2 * day_us)
        self.assertEqual(tot.other_roster_build_us, 2 * day_us)
        self.assertEqual(tot.ext_build_us, 2 * day_us)
        self.assertEqual(tot.total_build_us, 5 * day_us)
        self.assertTrue(t.owned_delivered(t.hist[1]))
        self.assertEqual(res["delivered"], [1])

    def test_closed_sprint_late_delivery_counts_as_participation_without_no_work(self):
        b = spec_board()
        # Work happens after S29 end (t1 = 2026-11-14 00:00Z), closing late on S29.
        (
            b.item(1)
            .at("2026-11-14 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-15 09:00", state="Closed")
        )
        obs = to_us(datetime(2026, 11, 16, 0, 0, tzinfo=UTC))
        res, _ = run_s29(b, obs_end=obs)
        self.assertEqual(res["delivered"], [1])
        self.assertEqual(res["late"], [1])
        maya = next(p for p in res["people"] if p["name"] == "Maya Brook")
        self.assertEqual(maya["items"], [1])
        self.assertEqual(maya["delivered"], [1])
        self.assertFalse(
            any(a["kind"] == "none" for a in res["attention"]),
            f"unexpected no-work alert: {res['attention']}",
        )

    def test_open_child_task_handoff_no_spurious_notice_and_last_flip_wins(self):
        b = spec_board()
        # Story #1 with child Task #10 handed off from MAYA to EXT while open.
        b.item(1).at("2026-11-02 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
        b.item(10, "Task", parent=1).at(
            "2026-11-03 09:00", iteration=S29_PATH, assigned=MAYA, state="Active"
        ).at("2026-11-05 09:00", assigned=EXT)
        # Story #2 planned by ALFA, flips MAYA -> EXT -> MAYA -> LENA (last flip is to BETA).
        (
            b.item(2)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-04 09:00", assigned=EXT)
            .at("2026-11-06 09:00", assigned=MAYA)
            .at("2026-11-09 09:00", assigned=LENA)
        )
        res, _ = run_s29(b)
        self.assertFalse(any(n["id"] == 10 for n in res["notices"]), res["notices"])
        n2 = [n for n in res["notices"] if n["id"] == 2]
        self.assertEqual([n["kind"] for n in n2], ["roster_handoff"])
        self.assertIn("(counted for BETA)", n2[0]["text"])

    def test_explicit_iteration_root_excludes_sibling_subteams(self):
        b = (
            Board("UTC")
            .sprint("S28", "2026-10-19", "2026-10-30", path="Proj\\S28")
            .sprint("S29", "2026-11-02", "2026-11-13", path="Proj\\2026\\S29")
            .sprint("S1", "2027-01-04", "2027-01-15", path="Proj\\2027\\S1")
            .sprint("TeamB S28", "2026-10-19", "2026-10-30", path="Proj\\TeamB\\S28")
        )
        for root_cfg in ("Proj", "Proj\\"):
            with self.subTest(iteration_root=root_cfg):
                cfg = spec_config()
                cfg.teams["ALFA"]["iteration_root"] = root_cfg
                sprints = team_sprints(b.cache(), cfg, PEOPLE, "ALFA", obs_end=OBS_END_S29)
                self.assertEqual(
                    [s["path"] for s in sprints],
                    ["Proj\\S28", "Proj\\2026\\S29", "Proj\\2027\\S1"],
                )

    def test_no_sprint_respects_obs_end_and_observation_bounds_without_fetched(self):
        b = spec_board()
        # Revision for GAMMA engineer appears ONLY after obs_end (2026-11-14 00:00Z).
        b.item(99).at("2026-11-20 09:00", iteration="Proj", assigned="nadia@v", state="New")
        people = [*PEOPLE, Person("Nadia Kern", ["nadia@v"], "GAMMA", None, None)]
        cfg = spec_config()
        data = b.cache()
        self.assertIn("No work assigned:", _no_sprint(data, cfg, people, "GAMMA", obs_end=OBS_END_S29))
        self.assertIn("No ended sprint:", _no_sprint(data, cfg, people, "GAMMA", obs_end=None))

        data_no_fetched = dict(data, fetched="")
        buf = io.StringIO()
        with self.assertRaises(AdoError) as ctx:
            _observation_bounds(data_no_fetched, cfg, date(2026, 11, 14), True, buf)
        self.assertEqual(ctx.exception.next_step, "run without --offline")

    def test_shared_roster_added_roster_handoff_uncounted_and_worked_disposition(self):
        # 1. shared_roster_ids includes shared open added items.
        self.assertEqual(
            shared_roster_ids(
                [
                    {"team": "ALFA", "delivered": [], "added": [5], "carry": []},
                    {"team": "BETA", "delivered": [], "added": [5], "carry": []},
                ]
            ),
            {5: ["ALFA", "BETA"]},
        )

        # 2. Roster handoff to a tasks-counting team says (not counted for ALFA) when Story is not counted by BETA.
        b = (
            Board("UTC")
            .sprint("S28", "2026-10-19", "2026-10-30", path="Proj\\S28")
            .sprint("S29", "2026-11-02", "2026-11-13", path=S29_PATH)
        )
        (
            b.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-04 09:00", assigned=LENA)
            .at("2026-11-10 09:00", state="Closed")
        )
        # 3. Item #2 delivered in S28, reopened & re-closed in S29 -> worked_items disposition "reopened (closed)".
        (
            b.item(2)
            .at("2026-10-20 09:00", iteration="Proj\\S28", assigned=MAYA, state="Active")
            .at("2026-10-25 09:00", state="Closed")
            .at("2026-11-04 09:00", iteration=S29_PATH, state="Active")
            .at("2026-11-06 09:00", state="Closed")
        )
        # 4. Item #3 worked during S29 but delivered late on S28 -> "delivered (other sprint)".
        (
            b.item(3)
            .at("2026-11-03 09:00", iteration="Proj\\S28", assigned=MAYA, state="Active")
            .at("2026-11-05 09:00", state="Closed")
        )
        res, _ = run_s29(b, cfg=spec_config(alfa_count="stories", beta_count="tasks"))
        n1 = [n for n in res["notices"] if n["id"] == 1 and n["kind"] == "roster_handoff"]
        self.assertEqual(len(n1), 1)
        self.assertIn("(BETA does not count this level)", n1[0]["text"])
        by_id = {w["id"]: w["disposition"] for w in res["worked_items"]}
        self.assertEqual(by_id[2], "reopened (closed)")
        self.assertEqual(by_id[3], "delivered (other sprint)")

    def test_reopen_floor_and_ownership_episode_clamping_on_open_signals(self):
        # Part 1: _reopen_floor clamps open_age, waiting, stale, and hold_since to the LATEST reopen.
        b = (
            Board("UTC")
            .sprint("S28", "2026-10-19", "2026-10-30", path="Proj\\S28")
            .sprint("S29", "2026-11-02", "2026-11-13", path=S29_PATH)
        )
        # Item 1: closed in S28, reopened mid-S29 into In Review (waiting).
        (
            b.item(1)
            .at("2026-10-19 09:00", iteration="Proj\\S28", assigned=MAYA, state="Active")
            .at("2026-10-23 09:00", state="Closed")
            .at("2026-11-11 09:00", iteration=S29_PATH, state="In Review")
        )
        # Item 2: closed -> reopened -> closed -> reopened into Active (stale check).
        (
            b.item(2)
            .at("2026-10-19 09:00", iteration="Proj\\S28", assigned=MAYA, state="Active")
            .at("2026-10-21 09:00", state="Closed")
            .at("2026-11-02 09:00", iteration=S29_PATH, state="Active")
            .at("2026-11-04 09:00", state="Closed")
            .at("2026-11-11 09:00", state="Active")
        )
        # Item 3: closed -> reopened -> closed -> reopened into On Hold.
        (
            b.item(3)
            .at("2026-10-19 09:00", iteration="Proj\\S28", assigned=MAYA, state="Active")
            .at("2026-10-21 09:00", state="Closed")
            .at("2026-11-02 09:00", iteration=S29_PATH, state="On Hold", category="InProgress")
            .at("2026-11-04 09:00", state="Closed")
            .at("2026-11-11 09:00", state="On Hold", category="InProgress")
        )
        res, t = run_s29(b)
        _, _, t1 = t.instants(b.sprints[1])
        end = date(2026, 11, 13)
        self.assertEqual(t.open_age(t.hist[1], t1, end), 3)
        self.assertEqual(t.since(t.hist[1], t1, waiting=True), date(2026, 11, 11))
        self.assertEqual(t.open_age(t.hist[2], t1, end), 3)
        self.assertEqual(t.since(t.hist[2], t1, waiting=False), date(2026, 11, 11))
        self.assertEqual(t.open_age(t.hist[3], t1, end), 3)
        self.assertEqual(t.hold_since(t.hist[3], t1), date(2026, 11, 11))
        self.assertFalse(any(a["kind"] in ("waiting", "stale") for a in res["attention"]))

        # Part 2: EXT holds In Review / On Hold / stale Active for 10+ working days before takeover 1d before end.
        b2 = spec_board()
        # Item 11: EXT In Review 11d (Oct 21..Nov 1), then MAYA In Review -> crosses Nov 12 08:59:59.999999Z.
        (
            b2.item(11)
            .at("2026-10-21 09:00", iteration=S29_PATH, assigned=EXT, state="In Review")
            .at("2026-11-01 09:00", assigned=MAYA)
        )
        # Item 12: EXT On Hold 11d (Oct 21..Nov 1), then MAYA On Hold -> crosses Nov 12 08:59:59.999999Z.
        (
            b2.item(12)
            .at("2026-10-21 09:00", iteration=S29_PATH, assigned=EXT, state="On Hold", category="InProgress")
            .at("2026-11-01 09:00", assigned=MAYA)
        )
        # Item 13: EXT Active 17 working days (Oct 21..Nov 12), then MAYA takes over Active on Nov 12.
        (
            b2.item(13)
            .at("2026-10-21 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-12 09:00", assigned=MAYA)
        )
        res2, t2 = run_s29(b2)
        _, _, t2_end = t2.instants(b2.sprints[0])
        for iid in (11, 12, 13):
            self.assertTrue(t2.ours_open(t2.hist[iid], t2_end), f"item #{iid}")
            self.assertEqual(t2.open_age(t2.hist[iid], t2_end, end), 2, f"item #{iid}")
        self.assertEqual(t2.since(t2.hist[11], t2_end, waiting=True), date(2026, 11, 12))
        self.assertEqual(t2.hold_since(t2.hist[12], t2_end), date(2026, 11, 12))
        self.assertEqual(t2.since(t2.hist[13], t2_end, waiting=False), date(2026, 11, 12))
        self.assertFalse(any(a["kind"] in ("waiting", "stale") for a in res2["attention"]), res2["attention"])
        # Running-sprint check on Nov 14 (yesterday = Nov 13): no Waiting (>3d), Stuck (>10d), or No movement (>=5d).
        act = team_actions(
            b2.cache(),
            spec_config(),
            PEOPLE,
            "ALFA",
            None,
            b2.sprints[0],
            date(2026, 11, 14),
            {},
            obs_end=t2_end,
        )
        by_row = {r["id"]: r for r in act["rows"] if r["id"] in (11, 12, 13)}
        self.assertNotIn("waiting", by_row[11]["kinds"])
        self.assertNotEqual(by_row[11]["badge"], "Stuck")
        self.assertEqual(by_row[12]["badge"], "On Hold")
        self.assertIn("1 working day", by_row[12]["problem"])
        self.assertNotIn("stale", by_row[13]["kinds"])

    def test_observation_bounds_precision_rogue_future_and_non_utc_today(self):
        cfg_utc = spec_config()

        def make_rev(wid: int, changed: str) -> dict:
            return {
                "id": wid,
                "rev": 1,
                "changed": changed,
                "type": "User Story",
                "state": "Active",
                "category": "InProgress",
                "reason": "",
                "iteration": S29_PATH,
                "area": "Proj\\Claims",
                "assigned": MAYA,
                "parent": None,
                "title": f"Item {wid}",
                "tags": [],
            }

        # has_frac=False: .999999Z visible & no warning; +1.000000s excluded & warned as rogue future.
        data_whole = {
            "fetched": "2026-11-20T12:00:00Z",
            "levels": {"stories": ["User Story"], "tasks": ["Task"]},
            "iterations": [{"path": S29_PATH, "name": "S29", "start": "2026-11-02", "end": "2026-11-13"}],
            "revisions": [
                make_rev(1, "2026-11-20T12:00:00.999999Z"),
                make_rev(2, "2026-11-20T12:00:01.000000Z"),
            ],
            "parents": {},
        }
        buf = io.StringIO()
        obs_w, _ = _observation_bounds(data_whole, cfg_utc, date(2026, 11, 21), False, buf)
        self.assertNotIn("#1", buf.getvalue())
        self.assertIn("work item #2 has 1 revision after cached fetch time; excluded", buf.getvalue())
        t_w = _Team(data_whole, cfg_utc, PEOPLE, "ALFA", obs_end=obs_w)
        self.assertEqual(len(t_w.hist[1].visible_events(obs_w)), 1)
        self.assertEqual(len(t_w.hist[2].visible_events(obs_w)), 0)

        # has_frac=True: .123456Z visible & no warning; .123457Z excluded & warned as rogue future.
        data_frac = dict(
            data_whole,
            fetched="2026-11-20T12:00:00.123456Z",
            revisions=[
                make_rev(1, "2026-11-20T12:00:00.123456Z"),
                make_rev(2, "2026-11-20T12:00:00.123457Z"),
            ],
        )
        buf2 = io.StringIO()
        obs_f, _ = _observation_bounds(data_frac, cfg_utc, date(2026, 11, 21), False, buf2)
        self.assertNotIn("#1", buf2.getvalue())
        self.assertIn("work item #2 has 1 revision after cached fetch time; excluded", buf2.getvalue())
        t_f = _Team(data_frac, cfg_utc, PEOPLE, "ALFA", obs_end=obs_f)
        self.assertEqual(len(t_f.hist[1].visible_events(obs_f)), 1)
        self.assertEqual(len(t_f.hist[2].visible_events(obs_f)), 0)

        # Europe/Zurich explicit_today=False vs True when day_start(today, tz) < vis.
        cfg_zh = spec_config()
        cfg_zh.timezone = "Europe/Zurich"
        data_zh = dict(
            data_whole,
            fetched="2026-11-20T10:00:00.000000Z",
            revisions=[make_rev(1, "2026-11-20T08:00:00Z")],
        )
        obs_imp, _ = _observation_bounds(data_zh, cfg_zh, date(2026, 11, 20), False, io.StringIO())
        obs_exp, _ = _observation_bounds(data_zh, cfg_zh, date(2026, 11, 20), True, io.StringIO())
        self.assertEqual(obs_imp, to_us(datetime(2026, 11, 20, 10, 0, 0, 1, tzinfo=UTC)))
        self.assertEqual(obs_exp, to_us(day_start(date(2026, 11, 20), local_tz("Europe/Zurich"))))
        self.assertEqual(
            len(_Team(data_zh, cfg_zh, PEOPLE, "ALFA", obs_end=obs_imp).hist[1].visible_events(obs_imp)), 1
        )
        self.assertEqual(
            len(_Team(data_zh, cfg_zh, PEOPLE, "ALFA", obs_end=obs_exp).hist[1].visible_events(obs_exp)), 0
        )

    def test_protected_state_surplus_crossing_split_and_zero_surplus_boundary(self):
        day_us = 86_400_000_000
        lo = to_us(datetime(2026, 11, 3, 9, 0, tzinfo=UTC))
        for second_actor in (EXT, None):
            with self.subTest(second_actor=second_actor):

                def make(extra_split: bool, _actor=second_actor) -> Board:
                    b = spec_board()
                    it = (
                        b.item(1, title="Initial")
                        .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="In Review")
                        .at("2026-11-03 09:00", assigned=_actor)
                    )
                    if extra_split:
                        row = dict(it.rows[-1])
                        row.update(rev=3, changed="2026-11-03T15:00:00Z", title="Tweak")
                        it.rows.append(row)
                    it.at("2026-11-05 09:00", state="Closed")
                    return b

                _, t1 = run_s29(make(False))
                _, t2 = run_s29(make(True))
                g1, g2 = t1.grid(t1.hist[1]), t2.grid(t2.hist[1])
                cross = lo + day_us
                self.assertTrue(g1.ours_at_tick(cross - 1))
                self.assertFalse(g1.ours_at_tick(cross))
                for probe in (lo, lo + 1, cross - 1, cross, cross + 1, lo + 2 * day_us - 1):
                    self.assertEqual(g1.ours_at_tick(probe), g2.ours_at_tick(probe), f"u={probe}")

        # Boundary case surplus == 0: exact tie before external/unassigned protected interval starts -> False at lo.
        for first_other, second_other in ((EXT, None), (None, EXT)):
            with self.subTest(tie_pair=(first_other, second_other)):
                b = spec_board()
                (
                    b.item(1)
                    .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="In Review")
                    .at("2026-11-03 09:00", assigned=first_other)
                    .at("2026-11-04 09:00", assigned=second_other)
                )
                _, t_tie = run_s29(b)
                g_tie = t_tie.grid(t_tie.hist[1])
                lo_tie = to_us(datetime(2026, 11, 4, 9, 0, tzinfo=UTC))
                self.assertTrue(g_tie.ours_at_tick(lo_tie - 1))
                self.assertFalse(g_tie.ours_at_tick(lo_tie))

    def test_html_render_notices_ours_lifetime_partial_build_and_other_unplanned_origins(self):
        # 1. render_dm: all _NOTICE_BADGES kinds, HTML escaping, and omission when empty.
        b_empty = spec_board()
        b_empty.item(1).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active").at(
            "2026-11-05 09:00", state="Closed"
        )
        res_clean, _ = run_s29(b_empty)
        gen = datetime(2026, 11, 14, 9, 0, tzinfo=UTC)
        dm_clean = render_dm("S29", [res_clean], gen)
        self.assertNotIn("Board hygiene &amp; handoff notices", dm_clean)

        all_notices = [
            {
                "kind": kind,
                "id": idx,
                "sprint": "S29 <alpha>",
                "sprint_path": S29_PATH,
                "text": f'#{idx} detail <script>&"quote" ({kind})',
            }
            for idx, kind in enumerate(_NOTICE_BADGES, start=1)
        ]
        dm_notices = render_dm("S29", [dict(res_clean, notices=all_notices)], gen)
        self.assertIn(
            f"<details><summary>Board hygiene &amp; handoff notices ({len(all_notices)})</summary>",
            dm_notices,
        )
        for kind, label in _NOTICE_BADGES.items():
            self.assertIn(f'<span class="chip grey">{label}</span>', dm_notices, kind)
        self.assertIn("&lt;script&gt;&amp;&quot;quote&quot;", dm_notices)
        self.assertNotIn("<script>", dm_notices)

        # 2. render_dm: rescued item where ours_lifetime differs from cycle -> Team vs rest of squad uses ours_lifetime.
        b_rescue = spec_board()
        (
            b_rescue.item(1, area="Proj\\Core")
            .at("2026-10-20 09:00", iteration="Proj\\Old", assigned=EXT, state="Active")
            .at("2026-11-09 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-11 09:00", state="Closed")
        )
        (
            b_rescue.item(2, area="Proj\\Core")
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-06 09:00", state="Closed")
        )
        res_rescue, _ = run_s29(b_rescue)
        self.assertEqual(res_rescue["cycle"]["median"], 3)
        self.assertEqual(res_rescue["ours_lifetime"]["median"], 23)
        dm_rescue = render_dm("S29", [res_rescue], gen)
        self.assertIn("<th>Lifetime cycle median</th><th>Lifetime P85</th>", dm_rescue)
        self.assertIn(
            "<td><b>Team engineers</b></td><td>1</td><td>1</td><td>23 d</td><td>23 d</td>", dm_rescue
        )

        # 3. render_manager: partial measured build count + other_unplanned Scope suffix + 3 unplanned origins.
        b_mgr = spec_board()
        # Pre-sprint close (before Nov 2 00:00Z, measured build)
        (
            b_mgr.item(1, title="Pre")
            .at("2026-10-31 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-01 10:00", state="Closed")
        )
        # Day 1 create & close (measured build)
        (
            b_mgr.item(2, title="DayOne")
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-02 15:00", state="Closed")
        )
        # Direct mid-sprint close (unmeasured build -> n=2 < scored=3)
        b_mgr.item(3, title="Direct").at(
            "2026-11-05 10:00", iteration=S29_PATH, assigned=MAYA, state="Closed"
        )
        res_mgr, _ = run_s29(b_mgr)
        self.assertEqual((res_mgr["build"]["n"], res_mgr["build"]["scored"]), (2, 3))
        self.assertEqual(res_mgr["other_unplanned"], [1, 2, 3])
        mgr_html = render_manager("S29", [res_mgr], gen)
        self.assertIn("build time, median (last 3 sprints, 2 of 3 measured)", mgr_html)
        self.assertIn("+3 other unplanned delivered", mgr_html)
        self.assertIn("<td>Pre-sprint</td>", mgr_html)
        self.assertIn("<td>Day 1</td>", mgr_html)
        self.assertIn("<td>Direct / post-sprint close</td>", mgr_html)

    def test_unsettled_sprints_report_fallback_person_exclusion_and_named_error(self):
        def setup_dir(tmp: str, board: Board, fetched: str) -> Path:
            root = Path(tmp)
            vac = root / "vac.xlsx"
            rows = calendar_rows()
            rows[4] = {4: "Maya Brook", 3: "Alfa"}
            del rows[5]
            build_workbook(str(vac), rows, ["G2:AJ2", "AK2:BO2"])
            cfg = spec_config()
            cfg.vacations = str(vac)
            save_config(tmp, cfg)
            write_team(str(root / "team.csv"), [PEOPLE[0]])
            (root / "cache").mkdir()
            (root / CACHE_FILE).write_text(json.dumps(board.cache(fetched=fetched)), encoding="utf-8")
            return root

        # 1. All-teams-unsettled report --offline: exits 0, warns, prints No settled sprint, does not crash.
        with tempfile.TemporaryDirectory() as tmp:
            b = Board("UTC").sprint("S30", "2026-11-16", "2026-11-20", path=S30_PATH)
            b.item(1).at("2026-11-16 09:00", iteration=S30_PATH, assigned=MAYA, state="Active")
            setup_dir(tmp, b, fetched="2026-11-20T12:00:00Z")
            out = io.StringIO()
            code = cli.main(["--dir", tmp, "report", "--offline", "--today", "2026-11-23"], out=out)
            text = out.getvalue()
            self.assertEqual(code, 0, text)
            self.assertIn("no earlier settled sprint available", text)
            self.assertIn("ALFA: No settled sprint:", text)

        # 2. person --offline excludes unsettled S30 and keeps settled S29; named --sprint S30 fails with error + next.
        with tempfile.TemporaryDirectory() as tmp:
            b = (
                Board("UTC")
                .sprint("S29", "2026-11-02", "2026-11-13", path=S29_PATH)
                .sprint("S30", "2026-11-16", "2026-11-20", path=S30_PATH)
            )
            (
                b.item(1)
                .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
                .at("2026-11-06 09:00", state="Closed")
            )
            (
                b.item(2)
                .at("2026-11-16 09:00", iteration=S30_PATH, assigned=MAYA, state="Active")
                .at("2026-11-18 09:00", state="Closed")
            )
            root = setup_dir(tmp, b, fetched="2026-11-20T12:00:00Z")
            pout = io.StringIO()
            pcode = cli.main(["--dir", tmp, "person", MAYA, "--offline", "--today", "2026-11-23"], out=pout)
            self.assertEqual(pcode, 0, pout.getvalue())
            self.assertIn("S30 ended after cached board data", pout.getvalue())
            person_html = (root / "people" / "person_Maya_Brook_2026-11-23.html").read_text(encoding="utf-8")
            self.assertIn("<td>S29</td>", person_html)
            self.assertNotIn("S30", person_html)

            err_out = io.StringIO()
            ecode = cli.main(
                ["--dir", tmp, "report", "--offline", "--today", "2026-11-23", "--sprint", "S30"],
                out=err_out,
            )
            self.assertEqual(ecode, 1)
            self.assertIn("error: cached board data ends before sprint S30 finished", err_out.getvalue())
            self.assertIn("next: run without --offline after the sprint ends", err_out.getvalue())

    def test_sprints_overlap_warnings_filtering_container_root_and_multi_root_tiebreak(self):
        # 1. Explicit iteration_root with overlapping sprints emits warning.
        b_ov = (
            Board("UTC")
            .sprint("S29-A", "2026-11-02", "2026-11-13", path="Proj\\TeamA\\S29-A")
            .sprint("S29-B", "2026-11-09", "2026-11-20", path="Proj\\TeamA\\S29-B")
        )
        cfg_ov = spec_config()
        cfg_ov.teams["ALFA"]["iteration_root"] = "Proj\\TeamA"
        warns: list[str] = []
        team_sprints(b_ov.cache(), cfg_ov, PEOPLE, "ALFA", obs_end=OBS_END_S29, warnings_out=warns)
        self.assertTrue(any("contains overlapping sprints" in w for w in warns), warns)

        # 2. Explicit iteration_root matching 0 sprints: warns, _no_sprint explains, run_report flushes on _pick raise.
        cfg_zero = spec_config()
        cfg_zero.teams["ALFA"]["iteration_root"] = "Proj\\Ghost"
        w_zero: list[str] = []
        self.assertEqual(
            team_sprints(b_ov.cache(), cfg_zero, PEOPLE, "ALFA", obs_end=OBS_END_S29, warnings_out=w_zero),
            [],
        )
        self.assertTrue(any("matched no valid sprints" in w for w in w_zero), w_zero)
        self.assertIn("No sprints matched:", _no_sprint(b_ov.cache(), cfg_zero, PEOPLE, "ALFA", OBS_END_S29))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vac = root / "vac.xlsx"
            rows = calendar_rows()
            rows[4] = {4: "Maya Brook", 3: "Alfa"}
            del rows[5]
            build_workbook(str(vac), rows, ["G2:AJ2", "AK2:BO2"])
            cfg_zero.vacations = str(vac)
            save_config(tmp, cfg_zero)
            write_team(str(root / "team.csv"), [PEOPLE[0]])
            (root / "cache").mkdir()
            (root / CACHE_FILE).write_text(
                json.dumps(b_ov.cache(fetched="2026-11-30T00:00:00Z")), encoding="utf-8"
            )
            out = io.StringIO()
            code = cli.main(["--dir", tmp, "report", "--offline", "--today", "2026-11-25"], out=out)
            self.assertEqual(code, 1)
            self.assertIn(
                "warning: team ALFA iteration_root 'Proj\\Ghost' matched no valid sprints", out.getvalue()
            )
            self.assertIn("error: no sprint ended before 2026-11-25", out.getvalue())

        # 3. Explicit container-qualified iteration_root (Proj\TeamA\2026) vs project root (Proj).
        b_cont = (
            Board("UTC")
            .sprint("S29", "2026-11-02", "2026-11-13", path="Proj\\TeamA\\2026\\S29")
            .sprint("S1", "2027-01-04", "2027-01-15", path="Proj\\TeamA\\2027\\S1")
            .sprint("RootS29", "2026-11-02", "2026-11-13", path="Proj\\RootS29")
            .sprint("TeamBS28", "2026-10-19", "2026-10-30", path="Proj\\TeamB\\S28")
        )
        cfg_cont = spec_config()
        cfg_cont.teams["ALFA"]["iteration_root"] = "Proj\\TeamA\\2026"
        self.assertEqual(
            [s["path"] for s in team_sprints(b_cont.cache(), cfg_cont, PEOPLE, "ALFA")],
            ["Proj\\TeamA\\2026\\S29"],
        )
        cfg_proj = spec_config()
        cfg_proj.teams["ALFA"]["iteration_root"] = "Proj"
        self.assertEqual(
            [s["path"] for s in team_sprints(b_cont.cache(), cfg_proj, PEOPLE, "ALFA")],
            ["Proj\\RootS29"],
        )

        # 4. Inferred iteration_root with overlapping sprints: warns to pin, keeps seen + non-overlapping, drops unseen parallel.
        b_inf = (
            Board("UTC")
            .sprint("S28", "2026-10-19", "2026-10-30", path="Proj\\S28")
            .sprint("S29-Seen", "2026-11-02", "2026-11-13", path="Proj\\S29-Seen")
            .sprint("S29-Other", "2026-11-02", "2026-11-13", path="Proj\\S29-Other")
        )
        b_inf.item(1).at("2026-11-02 09:00", iteration="Proj\\S29-Seen", assigned=MAYA, state="Active")
        w_inf: list[str] = []
        inf_sprints = team_sprints(
            b_inf.cache(), spec_config(), PEOPLE, "ALFA", obs_end=OBS_END_S29, warnings_out=w_inf
        )
        self.assertEqual([s["path"] for s in inf_sprints], ["Proj\\S28", "Proj\\S29-Seen"])
        self.assertTrue(any('set "iteration_root" for ALFA' in w for w in w_inf), w_inf)

        # 5. Multi-root auto-inference tie-breaking: active_us > owned_items > lexicographic.
        # 5a: Higher active_us on TrackB beats 3 proposed-only items on TrackA.
        b_t1 = (
            Board("UTC")
            .sprint("A1", "2026-11-02", "2026-11-13", path="Proj\\TrackA\\A1")
            .sprint("B1", "2026-11-02", "2026-11-13", path="Proj\\TrackB\\B1")
        )
        for iid in (1, 2, 3):
            b_t1.item(iid).at("2026-11-02 09:00", iteration="Proj\\TrackA\\A1", assigned=MAYA, state="New")
        b_t1.item(4).at("2026-11-02 09:00", iteration="Proj\\TrackB\\B1", assigned=MAYA, state="Active").at(
            "2026-11-03 09:00", state="Closed"
        )
        self.assertEqual(
            [
                s["path"]
                for s in team_sprints(b_t1.cache(), spec_config(), PEOPLE, "ALFA", obs_end=OBS_END_S29)
            ],
            ["Proj\\TrackB\\B1"],
        )

        # 5b: Equal active_us (both 0) breaks by owned_items count (TrackB has 2 vs TrackA has 1).
        b_t2 = (
            Board("UTC")
            .sprint("A1", "2026-11-02", "2026-11-13", path="Proj\\TrackA\\A1")
            .sprint("B1", "2026-11-02", "2026-11-13", path="Proj\\TrackB\\B1")
        )
        b_t2.item(1).at("2026-11-02 09:00", iteration="Proj\\TrackA\\A1", assigned=MAYA, state="New")
        b_t2.item(2).at("2026-11-02 09:00", iteration="Proj\\TrackB\\B1", assigned=MAYA, state="New")
        b_t2.item(3).at("2026-11-02 09:00", iteration="Proj\\TrackB\\B1", assigned=MAYA, state="New")
        self.assertEqual(
            [
                s["path"]
                for s in team_sprints(b_t2.cache(), spec_config(), PEOPLE, "ALFA", obs_end=OBS_END_S29)
            ],
            ["Proj\\TrackB\\B1"],
        )

        # 5c: Equal active_us and equal owned_items breaks lexicographically (TrackA < TrackB).
        b_t3 = (
            Board("UTC")
            .sprint("A1", "2026-11-02", "2026-11-13", path="Proj\\TrackA\\A1")
            .sprint("B1", "2026-11-02", "2026-11-13", path="Proj\\TrackB\\B1")
        )
        b_t3.item(1).at("2026-11-02 09:00", iteration="Proj\\TrackA\\A1", assigned=MAYA, state="New")
        b_t3.item(2).at("2026-11-02 09:00", iteration="Proj\\TrackB\\B1", assigned=MAYA, state="New")
        self.assertEqual(
            [
                s["path"]
                for s in team_sprints(b_t3.cache(), spec_config(), PEOPLE, "ALFA", obs_end=OBS_END_S29)
            ],
            ["Proj\\TrackA\\A1"],
        )

    def test_open_handoff_recipient_in_protected_and_unassigned_states(self):
        for label, reviewer in (("our_engineer", MAYA), ("unassigned", None), ("peer_reviewer", LENA)):
            with self.subTest(reviewer=label):
                b = spec_board()
                (
                    b.item(1)
                    .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
                    .at("2026-11-03 09:00", assigned=EXT)
                    .at("2026-11-06 09:00", state="In Review", assigned=reviewer)
                )
                res, t = run_s29(b)
                _, _, t1 = t.instants(b.sprints[0])
                self.assertFalse(t.ours_open(t.hist[1], t1))
                self.assertEqual(
                    [(n["id"], n["kind"]) for n in res["notices"]], [(1, "external_handoff_away")]
                )
                text = res["notices"][0]["text"]
                self.assertIn("(ALFA built 1 day)", text)
                for forbidden in ("Maya", "Lena", MAYA, LENA, EXT):
                    self.assertNotIn(forbidden, text)

        # When our_build_us == 0 (planned in New, then EXT builds and moves to In Review assigned to MAYA).
        b0 = spec_board()
        (
            b0.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="Active", assigned=EXT)
            .at("2026-11-06 09:00", state="In Review", assigned=MAYA)
        )
        res0, _ = run_s29(b0)
        self.assertEqual([(n["id"], n["kind"]) for n in res0["notices"]], [(1, "external_handoff_away")])
        self.assertNotIn("ALFA built", res0["notices"][0]["text"])

    def test_blank_team_roster_recipient_emits_roster_handoff_notice(self):
        sam = "sam@v"
        people = [*PEOPLE, Person("Sam Roe", [sam], "", None, None)]
        for label, close_item in (("open", False), ("delivered", True)):
            with self.subTest(mode=label):
                b = spec_board()
                it = (
                    b.item(1)
                    .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
                    .at("2026-11-03 09:00", assigned=sam)
                )
                if close_item:
                    it.at("2026-11-06 09:00", state="Closed")
                res, _ = run_s29(b, people=people)
                self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "roster_handoff")])
                self.assertIn("no team in team.csv", res["notices"][0]["text"])

    def test_strict_fetched_validation_and_empty_history_guard(self):
        base = spec_board().cache()
        cfg = spec_config()
        invalid_cases: list[tuple[str, dict]] = [
            ("missing", {k: v for k, v in base.items() if k != "fetched"}),
            ("empty", dict(base, fetched="")),
            ("none", dict(base, fetched=None)),
            ("int", dict(base, fetched=123)),
            ("bad_iso", dict(base, fetched="not-a-date")),
        ]
        for label, bad_data in invalid_cases:
            with self.subTest(fetched_case=label):
                with self.assertRaises(AdoError) as ctx:
                    _observation_bounds(bad_data, cfg, date(2026, 11, 14), True, io.StringIO())
                self.assertEqual(ctx.exception.next_step, "run without --offline")
        with self.assertRaises(ValueError):
            History([], [])

    def test_every_actionable_badge_kind_is_registered_in_kind_labels(self):
        self.assertLessEqual(set(_BADGES.keys()), set(_KIND_LABELS.keys()))


class OptionARefinementTests(unittest.TestCase):
    def test_c1_proposed_non_test_blocked_backlog_does_not_steal_ownership(self):
        # (a) 40+ days unassigned New + Blocked, assigned to Maya before/at planning:
        #     IS in planned, stays ours, fires Waiting > 10d -> RED!
        b = spec_board()
        (
            b.item(1)
            .at("2026-09-15 09:00", iteration="Proj\\Backlog", assigned=None, state="New", tags=["Blocked"])
            .at("2026-10-29 09:00", iteration=S29_PATH, assigned=MAYA)
        )
        res, t = run_s29(b)
        self.assertEqual(res["planned"], [1])
        self.assertEqual([c["id"] for c in res["carry"]], [1])
        self.assertTrue(t.ours_open(t.hist[1], t.instants(b.sprints[0])[2]))
        self.assertEqual(res["status"]["colour"], "RED")
        self.assertIn("waiting (in a waiting state or blocked) for 11 working days", res["status"]["reason"])

        # (a2) Same 40-day unassigned New + Blocked closed via New + Blocked -> In Review -> Closed -> owned_delivered!
        b_deliv = spec_board()
        (
            b_deliv.item(1)
            .at("2026-09-15 09:00", iteration="Proj\\Backlog", assigned=None, state="New", tags=["Blocked"])
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA)
            .at("2026-11-05 09:00", state="In Review", tags=[])
            .at("2026-11-08 09:00", state="Closed")
        )
        res_d, t_d = run_s29(b_deliv)
        self.assertTrue(t_d.owned_delivered(t_d.hist[1]))
        self.assertEqual((res_d["planned"], res_d["delivered_planned"]), ([1], [1]))

        # (b) 40-day PO-assigned New + Blocked assigned to Maya at planning -> IS in planned!
        b_po = spec_board()
        (
            b_po.item(1)
            .at("2026-09-15 09:00", iteration="Proj\\Backlog", assigned=EXT, state="New", tags=["Blocked"])
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA)
        )
        res_po, _ = run_s29(b_po)
        self.assertEqual(res_po["planned"], [1])

        # (c) 40-day unassigned New + Blocked NEVER assigned to Maya -> NOT ours!
        b_none = spec_board()
        b_none.item(1).at(
            "2026-09-15 09:00", iteration=S29_PATH, assigned=None, state="New", tags=["Blocked"]
        )
        res_none, t_none = run_s29(b_none)
        self.assertEqual(res_none["planned"], [])
        self.assertFalse(t_none.ours_open(t_none.hist[1], t_none.instants(b_none.sprints[0])[2]))

    def test_c2_handed_off_split_from_removed_in_scope_and_status(self):
        # (a) 100% handed-off planned sprint: NOT GREEN, never "All planned work items were removed".
        b_all = spec_board()
        for i in range(1, 6):
            (
                b_all.item(i)
                .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
                .at("2026-11-04 09:00", assigned=EXT)
                .at("2026-11-10 09:00", state="Closed")
            )
        res_all, _ = run_s29(b_all)
        self.assertEqual(res_all["planned"], [1, 2, 3, 4, 5])
        self.assertEqual(res_all["handed_off"], [1, 2, 3, 4, 5])
        self.assertEqual(res_all["removed"], [])
        self.assertNotEqual(res_all["status"]["colour"], "GREEN")
        self.assertIn("0% of planned work items delivered", res_all["status"]["reason"])
        self.assertNotIn("All planned work items were removed", res_all["status"]["reason"])

        # (b) 3/5 handed off + 2/5 delivered -> 40% (NOT 100% GREEN); with old carry-over -> RED.
        b_mix = spec_board()
        for i in (1, 2):
            (
                b_mix.item(i)
                .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
                .at("2026-11-06 09:00", state="Closed")
            )
        for i in (3, 4, 5):
            (
                b_mix.item(i)
                .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
                .at("2026-11-04 09:00", assigned=EXT)
            )
        res_mix, _ = run_s29(b_mix)
        self.assertEqual(res_mix["planned"], [1, 2, 3, 4, 5])
        self.assertEqual(res_mix["delivered_planned"], [1, 2])
        self.assertEqual(res_mix["handed_off"], [3, 4, 5])
        self.assertEqual(res_mix["removed"], [])
        self.assertEqual(res_mix["status"]["colour"], "AMBER")
        self.assertIn("40% of planned work items delivered", res_mix["status"]["reason"])

        # With an additional carry-over (age > P85), 2/6 delivered + old carry -> RED!
        b_mix.item(6).at("2026-10-20 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
        res_red, _ = run_s29(b_mix)
        self.assertEqual(res_red["status"]["colour"], "RED")

        # (c) Genuine scope cuts stay in removed; 4-way partition + _scope HTML shows −N handed off.
        b_cut = spec_board()
        # 1: delivered_planned
        b_cut.item(1).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active").at(
            "2026-11-06 09:00", state="Closed"
        )
        # 2: carry
        b_cut.item(2).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
        # 3: handed_off (open with BETA)
        b_cut.item(3).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active").at(
            "2026-11-04 09:00", assigned=LENA
        )
        # 4: removed (cut)
        b_cut.item(4).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active").at(
            "2026-11-04 09:00", state="Closed", reason="Cut"
        )
        # 5: removed (backlog return)
        b_cut.item(5).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active").at(
            "2026-11-04 09:00", iteration="Proj\\Backlog", assigned=None
        )
        # 6: removed (retyped Story -> Task)
        retyped = b_cut.item(6).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
        retyped.type = "Task"
        retyped.at("2026-11-04 09:00")
        res_cut, _ = run_s29(b_cut)
        self.assertEqual(res_cut["planned"], [1, 2, 3, 4, 5, 6])
        self.assertEqual(res_cut["delivered_planned"], [1])
        self.assertEqual([c["id"] for c in res_cut["carry"]], [2])
        self.assertEqual(res_cut["handed_off"], [3])
        self.assertEqual(res_cut["removed"], [4, 5, 6])
        html = render_manager("S29", [res_cut], datetime(2026, 11, 14, 9, 0, tzinfo=UTC))
        self.assertIn("+0 added / −3 removed mid-sprint · −1 handed off", html)

    def test_c3_rollover_safe_period_containers_and_case_insensitive_iteration_root(self):
        # 1. FY26 -> FY27 carry-over without config, plus H1/H2, 2026-27, Release 1.
        b_fy = (
            Board("UTC")
            .sprint("S26", "2026-12-14", "2026-12-25", path="Proj\\TeamA\\FY26\\S26")
            .sprint("S1", "2026-12-28", "2027-01-08", path="Proj\\TeamA\\FY27\\S1")
            .sprint("S2", "2027-01-11", "2027-01-22", path="Proj\\TeamA\\2026-27\\H1\\Release 1\\S2")
        )
        (
            b_fy.item(1)
            .at("2026-12-14 09:00", iteration="Proj\\TeamA\\FY26\\S26", assigned=MAYA, state="Active")
            .at("2026-12-24 09:00", iteration="Proj\\TeamA\\FY27\\S1")
            .at("2027-01-07 09:00", iteration="Proj\\TeamA\\2026-27\\H1\\Release 1\\S2")
        )
        obs = to_us(datetime(2027, 1, 25, 0, 0, tzinfo=UTC))
        cfg = spec_config()
        sprints = team_sprints(b_fy.cache(), cfg, PEOPLE, "ALFA", obs_end=obs)
        self.assertEqual(
            [s["path"] for s in sprints],
            [
                "Proj\\TeamA\\FY26\\S26",
                "Proj\\TeamA\\FY27\\S1",
                "Proj\\TeamA\\2026-27\\H1\\Release 1\\S2",
            ],
        )
        r_s26 = team_sprint(b_fy.cache(), cfg, PEOPLE, "ALFA", b_fy.sprints[0], Notes(), {}, obs_end=obs)
        self.assertEqual([c["id"] for c in r_s26["carry"]], [1])

        # 2. Wave1 -> Wave2 carry-over with pinned case-insensitive iteration_root "proj\\teama".
        b_wave = (
            Board("UTC")
            .sprint("W1S1", "2026-10-19", "2026-10-30", path="Proj\\TeamA\\Wave1\\S1")
            .sprint("W2S1", "2026-11-02", "2026-11-13", path="Proj\\TeamA\\Wave2\\S1")
            .sprint("TeamB S1", "2026-10-19", "2026-10-30", path="Proj\\TeamB\\S1")
        )
        (
            b_wave.item(1)
            .at("2026-10-19 09:00", iteration="Proj\\TeamA\\Wave1\\S1", assigned=MAYA, state="Active")
            .at("2026-10-29 09:00", iteration="Proj\\TeamA\\Wave2\\S1")
        )
        cfg_wave = spec_config()
        cfg_wave.teams["ALFA"]["iteration_root"] = "proj\\teama"
        wave_sprints = team_sprints(b_wave.cache(), cfg_wave, PEOPLE, "ALFA", obs_end=OBS_END_S29)
        self.assertEqual(
            [s["path"] for s in wave_sprints],
            ["Proj\\TeamA\\Wave1\\S1", "Proj\\TeamA\\Wave2\\S1"],
        )
        r_w1 = team_sprint(
            b_wave.cache(), cfg_wave, PEOPLE, "ALFA", b_wave.sprints[0], Notes(), {}, obs_end=OBS_END_S29
        )
        self.assertEqual([c["id"] for c in r_w1["carry"]], [1])

    def test_c4_credit_reclaimed_seam_emits_external_handoff_ours_notice(self):
        b = (
            Board("UTC")
            .sprint("S28", "2026-10-19", "2026-10-30", path="Proj\\S28")
            .sprint("S29", "2026-11-02", "2026-11-13", path=S29_PATH)
        )
        # Maya builds 5d in S28 (Oct 25..Oct 30), Ext takes Active Oct 30 09:00, moves to S29, closes Nov 2 12:00.
        # Maya 5d > Ext 3.125d -> ours_open False at t1_S28 and throughout [s0_S29, ev), owned_delivered True in S29!
        (
            b.item(1)
            .at("2026-10-19 09:00", iteration="Proj\\S28", assigned=MAYA, state="New")
            .at("2026-10-25 09:00", state="Active")
            .at("2026-10-30 09:00", iteration=S29_PATH, assigned=EXT)
            .at("2026-11-02 12:00", state="Closed")
        )
        cfg = spec_config()
        data = b.cache()
        r28 = team_sprint(data, cfg, PEOPLE, "ALFA", b.sprints[0], Notes(), {}, obs_end=OBS_END_S29)
        self.assertEqual(r28["handed_off"], [1])
        self.assertEqual([(n["id"], n["kind"]) for n in r28["notices"]], [(1, "external_handoff_away")])
        r29 = team_sprint(data, cfg, PEOPLE, "ALFA", b.sprints[1], Notes(), {}, obs_end=OBS_END_S29)
        self.assertEqual(r29["delivered"], [1])
        self.assertEqual([(n["id"], n["kind"]) for n in r29["notices"]], [(1, "external_handoff_ours")])
        self.assertIn("build-time majority", r29["notices"][0]["text"])
        self.assertIn("closed outside ALFA, but delivery credit returned to ALFA", r29["notices"][0]["text"])
        self.assertNotIn("person", r29["notices"][0])

    def test_pr3_pre_sprint_handoff_does_not_spam_later_sprint_notice(self):
        b = (
            Board("UTC")
            .sprint("S27", "2026-10-05", "2026-10-16", path="Proj\\S27")
            .sprint("S28", "2026-10-19", "2026-10-30", path="Proj\\S28")
            .sprint("S29", "2026-11-02", "2026-11-13", path=S29_PATH)
        )
        (
            b.item(1)
            .at("2026-10-06 09:00", iteration="Proj\\S27", assigned=MAYA, state="Active")
            .at("2026-10-07 09:00", assigned=EXT)
            .at("2026-11-05 09:00", iteration=S29_PATH, state="Closed")
        )
        cfg = spec_config()
        data = b.cache()
        r27 = team_sprint(data, cfg, PEOPLE, "ALFA", b.sprints[0], Notes(), {}, obs_end=OBS_END_S29)
        r29 = team_sprint(data, cfg, PEOPLE, "ALFA", b.sprints[2], Notes(), {}, obs_end=OBS_END_S29)
        self.assertEqual([(n["id"], n["kind"]) for n in r27["notices"]], [(1, "external_handoff_away")])
        self.assertEqual(r29["notices"], [])

    def test_minor_fixes_dm_missing_reason_and_closed_story_active_child_stale(self):
        # 1. render_dm shows actual t["missing"] reason alongside running sprint.
        t_miss = {
            "team": "BETA",
            "missing": "No settled sprint: S29 ends after cached board data.",
            "actions": {"people": [], "rows": [], "current": None, "running_pending_note": "Pending."},
        }
        html = render_dm("S29", [t_miss], datetime(2026, 11, 14, 9, 0, tzinfo=UTC))
        self.assertIn("No settled sprint: S29 ends after cached board data.", html)
        self.assertNotIn("No closed sprint available for comparison.", html)

        # 2. Closed-sprint No movement fires on Proposed Story with stale Active child task (aligned with _running).
        b = spec_board()
        b.item(1).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
        b.item(10, "Task", parent=1).at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
        res, _ = run_s29(b)
        stale_flags = [a for a in res["attention"] if a["kind"] == "stale" and a["id"] == 1]
        self.assertEqual(len(stale_flags), 1)
        for n in res["notices"]:
            self.assertNotIn("person", n)

    def test_property_noop_revision_insertion_invariance(self):
        rng = random.Random(20261129)  # noqa: S311
        cfg = spec_config()
        states = [
            ("New", "Proposed", []),
            ("Active", "InProgress", []),
            ("In Review", "InProgress", []),
            ("In QA", "InProgress", []),
            ("On Hold", "InProgress", []),
            ("Active", "InProgress", ["Blocked"]),
            ("Closed", "Completed", []),
        ]
        actors = [MAYA, EXT, LENA, QA, None]
        iters = ["Proj\\S28", S29_PATH, "Proj\\Backlog"]
        for trial in range(15):
            b = (
                Board("UTC")
                .sprint("S28", "2026-10-19", "2026-10-30", path="Proj\\S28")
                .sprint("S29", "2026-11-02", "2026-11-13", path=S29_PATH)
            )
            for item_id in range(1, 5):
                wtype = "Task" if item_id == 4 else "User Story"
                parent = 1 if item_id == 4 else None
                it = b.item(item_id, wtype, parent=parent)
                cur = datetime(2026, 10, 20, 9, 0, tzinfo=UTC) + timedelta(hours=rng.randint(0, 48))
                for _ in range(rng.randint(2, 6)):
                    st, cat, tags = rng.choice(states)
                    it.at(
                        cur.strftime("%Y-%m-%d %H:%M"),
                        iteration=rng.choice(iters),
                        assigned=rng.choice(actors),
                        state=st,
                        category=cat,
                        tags=tags,
                    )
                    cur += timedelta(hours=rng.randint(4, 60))
                    if cur >= datetime(2026, 11, 13, 20, 0, tzinfo=UTC):
                        break
            base_data = b.cache(fetched="2026-11-14T00:00:00Z")
            mut_revs = []
            by_id: dict[int, list[dict]] = {}
            for r in base_data["revisions"]:
                by_id.setdefault(r["id"], []).append(dict(r))
            for item_id in sorted(by_id):
                rows = by_id[item_id]
                out_rows = []
                rev_no = 1
                for idx, row in enumerate(rows):
                    r_copy = dict(row, rev=rev_no)
                    out_rows.append(r_copy)
                    rev_no += 1
                    t_cur = to_us(datetime.fromisoformat(row["changed"].replace("Z", "+00:00")))
                    t_nxt = (
                        to_us(datetime.fromisoformat(rows[idx + 1]["changed"].replace("Z", "+00:00")))
                        if idx + 1 < len(rows)
                        else OBS_END_S29
                    )
                    if t_cur + 1 < t_nxt and rng.random() < 0.7:
                        noop = dict(
                            row, rev=rev_no, changed=from_us(t_cur + 1).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                        )
                        out_rows.append(noop)
                        rev_no += 1
                mut_revs.extend(out_rows)
            mut_data = dict(base_data, revisions=mut_revs)
            base_res = team_sprint(
                base_data, cfg, PEOPLE, "ALFA", b.sprints[1], Notes(), {}, obs_end=OBS_END_S29
            )
            mut_res = team_sprint(
                mut_data, cfg, PEOPLE, "ALFA", b.sprints[1], Notes(), {}, obs_end=OBS_END_S29
            )
            self.assertEqual(mut_res, base_res, f"trial {trial}")

    def test_property_protected_state_qa_po_swap_invariance(self):
        rng = random.Random(20261130)  # noqa: S311
        cfg = spec_config()
        prot_states = [
            ("In Review", "InProgress", []),
            ("In QA", "InProgress", []),
            ("On Hold", "InProgress", []),
            ("Active", "InProgress", ["Blocked"]),
        ]
        swap_actors = (MAYA, QA, EXT, LENA, None)
        keys = (
            "planned",
            "delivered_planned",
            "added",
            "removed",
            "handed_off",
            "delivered",
            "carry",
            "build",
            "flow",
            "cycle",
            "first_pass",
            "status",
        )
        for trial in range(15):
            prot_steps = [
                (
                    rng.choice(prot_states),
                    rng.randint(6, 48),
                )
                for _ in range(rng.randint(1, 3))
            ]
            build_hrs = rng.randint(4, 24)
            close_it = rng.choice([True, False])
            baseline = None
            for who in swap_actors:
                b = spec_board()
                cur = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
                it = b.item(1).at(
                    cur.strftime("%Y-%m-%d %H:%M"), iteration=S29_PATH, assigned=MAYA, state="Active"
                )
                cur += timedelta(hours=build_hrs)
                for (st, cat, tags), hrs in prot_steps:
                    it.at(
                        cur.strftime("%Y-%m-%d %H:%M"),
                        iteration=S29_PATH,
                        assigned=who,
                        state=st,
                        category=cat,
                        tags=tags,
                    )
                    cur += timedelta(hours=hrs)
                if close_it and cur < datetime(2026, 11, 13, 22, 0, tzinfo=UTC):
                    it.at(cur.strftime("%Y-%m-%d %H:%M"), state="Closed", category="Completed", tags=[])
                res, _ = run_s29(b, cfg=cfg)
                proj = {k: res[k] for k in keys}
                if baseline is None:
                    baseline = proj
                else:
                    self.assertEqual(proj, baseline, f"trial {trial} swap {who}")

    def test_n1_short_earlier_review_does_not_outweigh_external_blocked_backlog(self):
        # Maya 1h In Review on Sep 1 -> New + Blocked assigned to EXT on S29 for 70+ days.
        b = spec_board()
        (
            b.item(1)
            .at(
                "2026-09-01 09:00",
                iteration=S29_PATH,
                assigned=MAYA,
                state="In Review",
                category="InProgress",
            )
            .at(
                "2026-09-01 10:00",
                iteration=S29_PATH,
                assigned=EXT,
                state="New",
                category="Proposed",
                tags=["Blocked"],
            )
        )
        res, t = run_s29(b)
        _, _, t1 = t.instants(b.sprints[0])
        self.assertFalse(t.ours_open(t.hist[1], t1))
        self.assertEqual(res["planned"], [])
        self.assertEqual(res["carry"], [])
        self.assertNotEqual(res["status"]["colour"], "red")

        # Contrasting check: with actual Active build time before New + Blocked, Branch 1 still protects it.
        b2 = spec_board()
        (
            b2.item(1)
            .at("2026-11-01 09:00", iteration=S29_PATH, assigned=MAYA, state="Active", category="InProgress")
            .at(
                "2026-11-02 09:00",
                iteration=S29_PATH,
                assigned=EXT,
                state="New",
                category="Proposed",
                tags=["Blocked"],
            )
        )
        res2, t2 = run_s29(b2)
        _, _, t1_2 = t2.instants(b2.sprints[0])
        self.assertTrue(t2.ours_open(t2.hist[1], t1_2))
        self.assertEqual(res2["planned"], [1])

    def test_n3_retyped_item_delivered_by_external_stays_removed_not_handed_off(self):
        b = spec_board()
        (
            b.item(1, "User Story")
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-04 09:00", assigned=EXT)
            .at("2026-11-06 09:00", state="Closed")
        )
        data = b.cache()
        for rev in data["revisions"]:
            if rev["id"] == 1 and rev["rev"] >= 2:
                rev["type"] = "Task"
        cfg = spec_config()
        res = team_sprint(data, cfg, PEOPLE, "ALFA", b.sprints[0], Notes(), {}, obs_end=OBS_END_S29)
        self.assertEqual(res["planned"], [1])
        self.assertEqual(res["handed_off"], [])
        self.assertEqual(res["removed"], [1])

    def test_n4_running_sprint_line_and_status_reason_surface_handed_off(self):
        # Closed sprint status text includes handed_off count.
        b_closed = spec_board()
        (
            b_closed.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-03 09:00", assigned=EXT)
            .at("2026-11-06 09:00", state="Closed")
        )
        res_closed, _ = run_s29(b_closed)
        self.assertEqual(res_closed["handed_off"], [1])
        self.assertIn("1 handed off", res_closed["status"]["reason"])

        # Running sprint summary line renders handed_off count.
        b_run = spec_board().sprint("S30", "2026-11-16", "2026-11-27")
        s30_path = "Proj\\S30"
        (
            b_run.item(1)
            .at("2026-11-16 09:00", iteration=s30_path, assigned=MAYA, state="Active")
            .at("2026-11-18 09:00", assigned=EXT)
        )
        data = b_run.cache(fetched="2026-11-20T09:00:00Z")
        cfg = spec_config()
        t_res, _ = run_s29(b_run)
        act = team_actions(
            data,
            cfg,
            PEOPLE,
            "ALFA",
            t_res,
            b_run.sprints[1],
            date(2026, 11, 20),
            {},
            obs_end=to_us(datetime(2026, 11, 20, 0, 0, tzinfo=UTC)),
        )
        self.assertEqual(act["current"]["handed_off"], [1])
        t_res["actions"] = act
        dm_html = render_dm("S29", [t_res], datetime(2026, 11, 20, 9, 0, tzinfo=UTC))
        self.assertIn("−1 handed off", dm_html)


class ProtectedTakeoverNoticesTests(unittest.TestCase):
    """Comprehensive T1-T6 tests for closed_without_credit & protected_without_build notices."""

    def _run_cli(
        self,
        board: Board,
        *,
        fetched: str,
        today: str,
        people: list[Person] | None = None,
        cfg: Config | None = None,
        extra_args: list[str] | None = None,
    ) -> tuple[int, str, str, str, str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vac = root / "vac.xlsx"
            rows = calendar_rows()
            rows[4] = {4: "Maya Brook", 3: "Alfa"}
            del rows[5]
            build_workbook(str(vac), rows, ["G2:AJ2", "AK2:BO2"])
            c = cfg or spec_config()
            c.vacations = str(vac)
            save_config(tmp, c)
            write_team(str(root / "team.csv"), people if people is not None else [PEOPLE[0]])
            (root / "cache").mkdir()
            (root / CACHE_FILE).write_text(json.dumps(board.cache(fetched=fetched)), encoding="utf-8")
            out = io.StringIO()
            args = ["--dir", tmp, "report", "--offline", "--today", today, *(extra_args or [])]
            code = cli.main(args, out=out)
            text = out.getvalue()
            rep_dirs = list((root / "reports").glob("*"))
            mgr = dm = notes_txt = ""
            if rep_dirs:
                rf = rep_dirs[0]
                m_path = rf / f"manager_{today}.html"
                d_path = rf / f"dm_{today}.html"
                n_path = rf / "notes.md"
                if m_path.exists():
                    mgr = m_path.read_text(encoding="utf-8")
                if d_path.exists():
                    dm = d_path.read_text(encoding="utf-8")
                if n_path.exists():
                    notes_txt = n_path.read_text(encoding="utf-8")
            return code, text, mgr, dm, notes_txt

    def test_t1_closed_primary_branch2_and_presprint_exclusion(self):
        # 1. Branch 1 primary: EXT Active 60d -> MAYA In Review 5d -> Closed (MAYA).
        b = spec_board()
        (
            b.item(1, title="External takeover item")
            .at("2026-09-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-01 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-06 09:00", state="Closed")
        )
        res, t = run_s29(b)
        self.assertFalse(t.owned_delivered(t.hist[1]))
        self.assertEqual(res["delivered"], [])
        self.assertEqual([(n["id"], n["kind"]) for n in res["notices"]], [(1, "closed_without_credit")])
        self.assertIn("5.0 days", res["notices"][0]["text"])
        self.assertIn("last observed state: In Review", res["notices"][0]["text"])
        self.assertEqual(
            [(w["id"], w["disposition"]) for w in res["worked_items"]], [(1, "closed (not counted)")]
        )

        # CLI & rendered outputs: duration-free CLI notice, manager_ & notes.md unaffected.
        b_cli = spec_board()
        (
            b_cli.item(99, title="Anchor delivered")
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-03 09:00", state="Closed")
        )
        (
            b_cli.item(1, title="External takeover item")
            .at("2026-09-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-01 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-06 09:00", state="Closed")
        )
        code, cli_out, mgr_html, dm_html, notes_md = self._run_cli(
            b_cli, fetched="2026-11-15T00:00:00Z", today="2026-11-15"
        )
        self.assertEqual(code, 0, cli_out)
        expected_notice = (
            "ALFA notice: #1 - closed with no building-state time attributed to ALFA "
            "after continuous protected participation; delivery was not counted for ALFA."
        )
        notice_lines = [ln for ln in cli_out.splitlines() if ln.startswith("ALFA notice: ")]
        self.assertEqual(notice_lines, [expected_notice])
        self.assertNotIn("5.0 days", notice_lines[0])
        self.assertIn("ALFA worked on: #1 External takeover item (closed (not counted))", cli_out)
        self.assertNotIn("Closed without credit", mgr_html)
        mgr_body = mgr_html.split("</style>", 1)[1]
        self.assertNotIn("#1", mgr_body)
        self.assertNotIn("External takeover item", mgr_body)
        self.assertIn("Closed without credit", dm_html)
        self.assertIn("5.0 days", dm_html)
        self.assertIn("protected-state takeovers without team building-state time", dm_html)
        self.assertNotIn("#1", notes_md)

        # 2. Branch 2 (zero build): EXT protected 60d or unassigned protected 60d -> MAYA In Review 5d -> Closed.
        for label, init_who, init_state, init_cat in (
            ("ext_protected", EXT, "In Review", "InProgress"),
            ("unassigned_protected", None, "Ready for QA", "Proposed"),
        ):
            with self.subTest(branch2=label):
                b2 = spec_board()
                (
                    b2.item(1)
                    .at(
                        "2026-09-01 09:00",
                        iteration=S29_PATH,
                        assigned=init_who,
                        state=init_state,
                        category=init_cat,
                    )
                    .at("2026-11-01 09:00", state="In Review", category="InProgress", assigned=MAYA)
                    .at("2026-11-06 09:00", state="Closed")
                )
                r2, t2 = run_s29(b2)
                self.assertFalse(t2.owned_delivered(t2.hist[1]))
                self.assertEqual(
                    [(n["id"], n["kind"]) for n in r2["notices"]], [(1, "closed_without_credit")]
                )
                self.assertIn("5.0 days", r2["notices"][0]["text"])
                self.assertIn("last observed state: In Review", r2["notices"][0]["text"])
                self.assertNotIn("earlier builder", r2["notices"][0]["text"].lower())

        # 3. Pre-sprint close (ev.t_eff < s0 on S.path) -> excluded.
        b_pre = spec_board()
        (
            b_pre.item(1)
            .at("2026-09-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-10-25 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-01 23:00", state="Closed")
        )
        r_pre, _ = run_s29(b_pre)
        self.assertEqual(r_pre["notices"], [])

    def test_t2_exact_threshold_continuous_run_and_invariance(self):
        # 1. Exact threshold: _DAY_US - 1 does NOT fire; _DAY_US fires with "1 day".
        t_start_us = to_us(datetime(2026, 11, 5, 9, 0, tzinfo=UTC))
        for delta_us, should_fire in ((_DAY_US - 1, False), (_DAY_US, True)):
            with self.subTest(delta_us=delta_us):
                b = spec_board()
                (
                    b.item(1)
                    .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
                    .at("2026-11-05 09:00", state="In Review", assigned=MAYA)
                    .at("2026-11-06 09:00", state="Closed")
                )
                data = b.cache()
                data["revisions"][-1]["changed"] = from_us(t_start_us + delta_us).strftime(
                    "%Y-%m-%dT%H:%M:%S.%fZ"
                )
                res = team_sprint(
                    data, spec_config(), PEOPLE, "ALFA", b.sprints[0], Notes(), {}, obs_end=OBS_END_S29
                )
                if should_fire:
                    self.assertEqual(
                        [(n["id"], n["kind"]) for n in res["notices"]], [(1, "closed_without_credit")]
                    )
                    self.assertIn("after 1 day of continuous", res["notices"][0]["text"])
                    self.assertEqual(
                        [(w["id"], w["disposition"]) for w in res["worked_items"]],
                        [(1, "closed (not counted)")],
                    )
                else:
                    self.assertEqual(res["notices"], [])
                    self.assertEqual(
                        [(w["id"], w["disposition"]) for w in res["worked_items"]], [(1, "reviewed")]
                    )

        # 2. Uninterrupted run spanning assignee change (MAYA -> ADA) and state change (In Review -> In QA).
        ada = "ada@v"
        two_alfa = [
            Person("Maya Brook", [MAYA], "ALFA", None, None),
            Person("Ada Stone", [ada], "ALFA", None, None),
        ]
        b_cont = spec_board()
        (
            b_cont.item(1)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-05 08:00", state="In Review", assigned=MAYA)
            .at("2026-11-05 22:00", state="In QA", category="InProgress", assigned=ada)
            .at("2026-11-06 12:00", state="Closed")
        )
        res_cont, _ = run_s29(b_cont, people=two_alfa)
        self.assertEqual([(n["id"], n["kind"]) for n in res_cont["notices"]], [(1, "closed_without_credit")])
        self.assertIn("1.2 days", res_cont["notices"][0]["text"])
        self.assertIn("last observed state: In QA", res_cont["notices"][0]["text"])

        # 3. No-op revision inserted inside the run -> identical notice & duration.
        data_noop = b_cont.cache()
        revs = data_noop["revisions"]
        noop_rev = dict(revs[2], rev=4, changed="2026-11-06T03:00:00Z")
        revs[3]["rev"] = 5
        data_noop["revisions"] = [revs[0], revs[1], revs[2], noop_rev, revs[3]]
        res_noop = team_sprint(
            data_noop, spec_config(), two_alfa, "ALFA", b_cont.sprints[0], Notes(), {}, obs_end=OBS_END_S29
        )
        self.assertEqual(res_noop["notices"], res_cont["notices"])

        # 4. Same-timestamp In Review (5d) -> Active (at ev.t_eff) -> Closed (at ev.t_eff).
        b_same = spec_board()
        (
            b_same.item(1)
            .at("2026-09-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-01 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-06 09:00", state="Active", assigned=MAYA)
            .at("2026-11-06 09:00", state="Closed", assigned=MAYA)
        )
        res_same, _ = run_s29(b_same)
        self.assertEqual([(n["id"], n["kind"]) for n in res_same["notices"]], [(1, "closed_without_credit")])
        self.assertIn("5.0 days", res_same["notices"][0]["text"])
        self.assertIn("last observed state: In Review", res_same["notices"][0]["text"])

        # 5. Earlier 2d In Review -> EXT Active 5d -> MAYA 1h In Review -> Closed -> trailing 1h < 24h -> no notice.
        b_gap = spec_board()
        (
            b_gap.item(1)
            .at("2026-10-20 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-10-25 09:00", state="In Review", assigned=MAYA)
            .at("2026-10-27 09:00", state="Active", assigned=EXT)
            .at("2026-11-05 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-05 10:00", state="Closed")
        )
        res_gap, _ = run_s29(b_gap)
        self.assertEqual(res_gap["notices"], [])

        # 6. MAYA In Review 5d -> EXT Active 1h -> Closed (MAYA) -> not closed from protected state -> no notice.
        b_ext_end = spec_board()
        (
            b_ext_end.item(1)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-01 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-06 09:00", state="Active", assigned=EXT)
            .at("2026-11-06 10:00", state="Closed", assigned=MAYA)
        )
        res_ext_end, _ = run_s29(b_ext_end)
        self.assertEqual(res_ext_end["notices"], [])

    def test_t3_story_children_blocked_tag_closing_assignment_and_privacy(self):
        po_a, po_b = "po-a@c", "po-b@c"

        # 1. Seeded PO-assigned In Review Story with our Active child Task (2d): running & closed.
        b_po = spec_board().sprint("S30", "2026-11-16", "2026-11-27", path=S30_PATH)
        (
            b_po.item(1)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-04 09:00", state="In Review", assigned=po_a)
            .at("2026-11-06 09:00", state="Closed", assigned=po_a)
        )
        (
            b_po.item(2, "Task", parent=1)
            .at("2026-11-04 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-06 09:00", state="Closed")
        )
        # Running Story (#10) open in S30
        (
            b_po.item(10)
            .at("2026-10-01 09:00", iteration=S30_PATH, assigned=EXT, state="Active")
            .at("2026-11-16 09:00", state="In Review", assigned=po_a)
        )
        b_po.item(11, "Task", parent=10).at(
            "2026-11-16 09:00", iteration=S30_PATH, assigned=MAYA, state="Active"
        )
        res_po, _ = run_s29(b_po)
        self.assertEqual([(n["id"], n["kind"]) for n in res_po["notices"]], [(1, "closed_without_credit")])
        self.assertIn("last observed state: In Review (child: Active)", res_po["notices"][0]["text"])
        act_po = team_actions(
            b_po.cache(fetched="2026-11-19T12:00:00Z"),
            spec_config(),
            PEOPLE,
            "ALFA",
            res_po,
            b_po.sprints[1],
            date(2026, 11, 19),
            {},
            obs_end=to_us(datetime(2026, 11, 19, 12, 0, tzinfo=UTC)),
        )
        run_pwb = [n for n in act_po["notices"] if n["kind"] == "protected_without_build"]
        self.assertEqual([n["id"] for n in run_pwb], [10])
        self.assertIn("last observed state: In Review (child: Active)", run_pwb[0]["text"])

        # 2. Same-timestamp parent revision check (all 3 directions).
        # (a) PO-A -> PO-B at ev.t_eff -> Close(PO-B) at ev.t_eff -> unchanged closing rev -> fires.
        # (b) PO-A -> Close(PO-B) -> closing reassignment -> does NOT fire.
        # (c) PO-A -> PO-B at ev.t_eff -> Close(PO-A) at ev.t_eff -> closing reassignment -> does NOT fire.
        for case_name, mid_po, close_po, expect_fire in (
            ("same_ts_retain_pob", po_b, po_b, True),
            ("direct_reassign_pob", None, po_b, False),
            ("same_ts_reassign_back_poa", po_b, po_a, False),
        ):
            with self.subTest(case=case_name):
                b_ts = spec_board()
                it = (
                    b_ts.item(1)
                    .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
                    .at("2026-11-04 09:00", state="In Review", assigned=po_a)
                )
                if mid_po is not None:
                    it.at("2026-11-06 09:00", assigned=mid_po)
                it.at("2026-11-06 09:00", state="Closed", assigned=close_po)
                (
                    b_ts.item(2, "Task", parent=1)
                    .at("2026-11-04 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
                    .at("2026-11-06 09:00", state="Closed")
                )
                r_ts, _ = run_s29(b_ts)
                if expect_fire:
                    self.assertEqual(
                        [(n["id"], n["kind"]) for n in r_ts["notices"]], [(1, "closed_without_credit")]
                    )
                else:
                    self.assertEqual(r_ts["notices"], [])

        # 3. Active Story with our Active + Blocked child Task (2d), unchanged PO vs reassigned PO-B.
        for close_who, expect_fire in ((po_a, True), (po_b, False)):
            with self.subTest(active_blocked_child_close=close_who):
                b_ab = spec_board()
                (
                    b_ab.item(1)
                    .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
                    .at("2026-11-04 09:00", state="Active", assigned=po_a)
                    .at("2026-11-06 09:00", state="Closed", assigned=close_who)
                )
                (
                    b_ab.item(2, "Task", parent=1)
                    .at(
                        "2026-11-04 09:00",
                        iteration=S29_PATH,
                        assigned=MAYA,
                        state="Active",
                        tags=["Blocked"],
                    )
                    .at("2026-11-06 09:00", state="Closed", tags=[])
                )
                r_ab, _ = run_s29(b_ab)
                if expect_fire:
                    self.assertEqual(
                        [(n["id"], n["kind"]) for n in r_ab["notices"]], [(1, "closed_without_credit")]
                    )
                    self.assertIn(
                        "last observed state: Active (Blocked) (child task)", r_ab["notices"][0]["text"]
                    )
                else:
                    self.assertEqual(r_ab["notices"], [])

        # 4. New + Blocked Story with our Active child (2d) AND Active Story with our New + Blocked child (2d).
        b_nb1 = spec_board()
        (
            b_nb1.item(1)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-04 09:00", state="New", category="Proposed", tags=["Blocked"], assigned=po_a)
            .at("2026-11-06 09:00", state="Closed", tags=[], assigned=po_a)
        )
        (
            b_nb1.item(2, "Task", parent=1)
            .at("2026-11-04 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-06 09:00", state="Closed")
        )
        r_nb1, _ = run_s29(b_nb1)
        self.assertEqual([(n["id"], n["kind"]) for n in r_nb1["notices"]], [(1, "closed_without_credit")])
        self.assertIn("last observed state: New (Blocked) (child: Active)", r_nb1["notices"][0]["text"])

        b_nb2 = spec_board()
        (
            b_nb2.item(1)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-04 09:00", state="Active", assigned=po_a)
            .at("2026-11-06 09:00", state="Closed", assigned=po_a)
        )
        (
            b_nb2.item(2, "Task", parent=1)
            .at(
                "2026-11-04 09:00",
                iteration=S29_PATH,
                assigned=MAYA,
                state="New",
                category="Proposed",
                tags=["Blocked"],
            )
            .at("2026-11-06 09:00", state="Closed", tags=[])
        )
        r_nb2, _ = run_s29(b_nb2)
        self.assertEqual([(n["id"], n["kind"]) for n in r_nb2["notices"]], [(1, "closed_without_credit")])
        self.assertIn("last observed state: New (Blocked) (child task)", r_nb2["notices"][0]["text"])

        # 5. Unseeded PO-assigned In Review Story with ONLY our Active child Task (2d) -> owned, no_build_state.
        b_uns = spec_board().sprint("S30", "2026-11-16", "2026-11-27", path=S30_PATH)
        (
            b_uns.item(1)
            .at("2026-11-04 09:00", iteration=S29_PATH, assigned=po_a, state="In Review")
            .at("2026-11-06 09:00", state="Closed", assigned=po_a)
        )
        (
            b_uns.item(2, "Task", parent=1)
            .at("2026-11-04 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-06 09:00", state="Closed")
        )
        b_uns.item(10).at("2026-11-16 09:00", iteration=S30_PATH, assigned=po_a, state="In Review")
        b_uns.item(11, "Task", parent=10).at(
            "2026-11-16 09:00", iteration=S30_PATH, assigned=MAYA, state="Active"
        )
        r_uns, t_uns = run_s29(b_uns)
        self.assertTrue(t_uns.owned_delivered(t_uns.hist[1]))
        self.assertEqual([(n["id"], n["kind"]) for n in r_uns["notices"]], [(1, "no_build_state")])
        act_uns = team_actions(
            b_uns.cache(fetched="2026-11-19T12:00:00Z"),
            spec_config(),
            PEOPLE,
            "ALFA",
            r_uns,
            b_uns.sprints[1],
            date(2026, 11, 19),
            {},
            obs_end=to_us(datetime(2026, 11, 19, 12, 0, tzinfo=UTC)),
        )
        self.assertEqual([n for n in act_uns["notices"] if n["kind"] == "protected_without_build"], [])

        # 6. Active Story with our In Review child AND active external building sibling -> no notice.
        b_sib = spec_board()
        (
            b_sib.item(1)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-06 09:00", state="Closed", assigned=EXT)
        )
        (
            b_sib.item(2, "Task", parent=1)
            .at("2026-11-04 09:00", iteration=S29_PATH, assigned=MAYA, state="In Review")
            .at("2026-11-06 09:00", state="Closed")
        )
        (
            b_sib.item(3, "Task", parent=1)
            .at("2026-11-04 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-06 09:00", state="Closed")
        )
        r_sib, _ = run_s29(b_sib)
        self.assertEqual(r_sib["notices"], [])

        # 7. Last protected child closes just before parent close (<) vs at parent close (==).
        for child_close, expect_fire in (("2026-11-06 08:59", False), ("2026-11-06 09:00", True)):
            with self.subTest(child_close=child_close):
                b_cc = spec_board()
                (
                    b_cc.item(1)
                    .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
                    .at("2026-11-04 09:00", state="Active", assigned=po_a)
                    .at("2026-11-06 09:00", state="Closed", assigned=po_a)
                )
                (
                    b_cc.item(2, "Task", parent=1)
                    .at("2026-11-04 09:00", iteration=S29_PATH, assigned=MAYA, state="In Review")
                    .at(child_close, state="Closed")
                )
                r_cc, _ = run_s29(b_cc)
                if expect_fire:
                    self.assertEqual(
                        [(n["id"], n["kind"]) for n in r_cc["notices"]], [(1, "closed_without_credit")]
                    )
                else:
                    self.assertEqual(r_cc["notices"], [])

        # 8. Standalone New + Blocked and New + Blocked Story with only New + Blocked non-test child -> no notice.
        b_snb = spec_board()
        (
            b_snb.item(1)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-04 09:00", state="New", category="Proposed", tags=["Blocked"], assigned=MAYA)
            .at("2026-11-06 09:00", state="Closed", tags=[])
        )
        (
            b_snb.item(2)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-04 09:00", state="New", category="Proposed", tags=["Blocked"], assigned=po_a)
            .at("2026-11-06 09:00", state="Closed", tags=[])
        )
        (
            b_snb.item(3, "Task", parent=2)
            .at(
                "2026-11-04 09:00",
                iteration=S29_PATH,
                assigned=MAYA,
                state="New",
                category="Proposed",
                tags=["Blocked"],
            )
            .at("2026-11-06 09:00", state="Closed", tags=[])
        )
        r_snb, _ = run_s29(b_snb)
        self.assertEqual(r_snb["notices"], [])

        # 9. Flat item closing assignment: clearing AssignedTo -> fires; reassigning to EXT -> does NOT fire.
        for close_who, expect_fire in (("", True), (EXT, False)):
            with self.subTest(flat_close_who=close_who):
                b_flat = spec_board()
                (
                    b_flat.item(1)
                    .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
                    .at("2026-11-04 09:00", state="In Review", assigned=MAYA)
                    .at("2026-11-06 09:00", state="Closed", assigned=close_who)
                )
                r_flat, _ = run_s29(b_flat)
                if expect_fire:
                    self.assertEqual(
                        [(n["id"], n["kind"]) for n in r_flat["notices"]], [(1, "closed_without_credit")]
                    )
                else:
                    self.assertEqual(r_flat["notices"], [])

        # 10. State-name privacy sanitization on both parent and child (roster name & email).
        priv_cfg = Config(
            timezone="UTC",
            waiting_states=["In Review", "Waiting for Maya Brook", "Review maya@v"],
            test_states=["Ready for QA", "In QA"],
            hold_states=["On Hold"],
            teams={"ALFA": {"count": "stories"}, "BETA": {"count": "stories"}},
        )
        b_priv = spec_board()
        # Parent with name in state
        (
            b_priv.item(1)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-04 09:00", state="Waiting for Maya Brook", category="InProgress", assigned=MAYA)
            .at("2026-11-06 09:00", state="Closed")
        )
        # Parent with email in state
        (
            b_priv.item(2)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-04 09:00", state="Review maya@v", category="InProgress", assigned=MAYA)
            .at("2026-11-06 09:00", state="Closed")
        )
        # Child with email in protected state under Active parent
        (
            b_priv.item(3)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-04 09:00", state="Active", assigned=po_a)
            .at("2026-11-06 09:00", state="Closed", assigned=po_a)
        )
        (
            b_priv.item(4, "Task", parent=3)
            .at(
                "2026-11-04 09:00",
                iteration=S29_PATH,
                assigned=MAYA,
                state="Review maya@v",
                category="InProgress",
            )
            .at("2026-11-06 09:00", state="Closed")
        )
        # Child with name in active state under In Review parent + Blocked-tagged custom state with name
        (
            b_priv.item(5)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-04 09:00", state="In Review", assigned=po_a)
            .at("2026-11-06 09:00", state="Closed", assigned=po_a)
        )
        (
            b_priv.item(6, "Task", parent=5)
            .at(
                "2026-11-04 09:00",
                iteration=S29_PATH,
                assigned=MAYA,
                state="Build Maya Brook",
                category="InProgress",
            )
            .at("2026-11-06 09:00", state="Closed")
        )
        (
            b_priv.item(7)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at(
                "2026-11-04 09:00",
                state="Work for Maya Brook",
                category="InProgress",
                tags=["Blocked"],
                assigned=MAYA,
            )
            .at("2026-11-06 09:00", state="Closed", tags=[])
        )
        r_priv, _ = run_s29(b_priv, cfg=priv_cfg)
        by_id = {n["id"]: n["text"] for n in r_priv["notices"] if n["kind"] == "closed_without_credit"}
        self.assertEqual(set(by_id), {1, 2, 3, 5, 7})
        for nid, txt in by_id.items():
            self.assertNotIn("Maya Brook", txt, f"name leaked in #{nid}: {txt}")
            self.assertNotIn("maya@v", txt, f"email leaked in #{nid}: {txt}")
        self.assertIn("last observed state: a protected state)", by_id[1])
        self.assertIn("last observed state: a protected state)", by_id[2])
        self.assertIn("last observed state: a protected state (child task))", by_id[3])
        self.assertIn("last observed state: In Review (child: an active state))", by_id[5])
        self.assertIn("last observed state: a protected state (Blocked))", by_id[7])

    def test_t4_late_closes_reopens_cuts_and_title_obs_end_isolation(self):
        t1_us = to_us(datetime(2026, 11, 14, 0, 0, tzinfo=UTC))
        obs_late = to_us(datetime(2026, 11, 20, 0, 0, tzinfo=UTC))

        # 1. ev.t_eff == t1 -> fires when obs_end > t1; ev.t_eff == obs_end -> invisible, does NOT fire.
        b_bound = spec_board()
        (
            b_bound.item(1, title="Exact t1 close")
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-11 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-14 00:00", state="Closed")
        )
        r_vis, _ = run_s29(b_bound, obs_end=obs_late)
        self.assertEqual([(n["id"], n["kind"]) for n in r_vis["notices"]], [(1, "closed_without_credit")])
        self.assertEqual(
            [(w["id"], w["disposition"]) for w in r_vis["worked_items"]], [(1, "closed (not counted)")]
        )
        r_inv, _ = run_s29(b_bound, obs_end=t1_us)
        self.assertEqual(r_inv["notices"], [])

        # 2. Credited late delivery renamed between t1 and ev.t_eff -> preserves ev.row["title"].
        # 3. Uncredited late-only item with invisible future title revision (>= obs_end) -> uses visible ev.row["title"].
        b_titles = spec_board()
        (
            b_titles.item(1, title="Title at t1")
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-15 09:00", state="Closed")
        )
        (
            b_titles.item(2, title="Visible Late Title")
            .at("2026-11-14 01:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-15 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-17 09:00", state="Closed")
            .at("2026-11-22 09:00", state="Closed")
        )
        data_t = b_titles.cache(fetched="2026-11-25T00:00:00Z")
        for r in data_t["revisions"]:
            if r["id"] == 1 and r["rev"] == 2:
                r["title"] = "Renamed Late Credited"
            if r["id"] == 2 and r["rev"] == 4:
                r["title"] = "Future Secret Title"
        res_t = team_sprint(
            data_t, spec_config(), PEOPLE, "ALFA", b_titles.sprints[0], Notes(), {}, obs_end=obs_late
        )
        self.assertEqual(res_t["delivered_items"][0]["title"], "Renamed Late Credited")
        by_wid = {w["id"]: (w["title"], w["disposition"]) for w in res_t["worked_items"]}
        self.assertEqual(by_wid[1], ("Renamed Late Credited", "delivered"))
        self.assertEqual(by_wid[2], ("Visible Late Title", "closed (not counted)"))

        # 4. Disposition preservation + CLI notice coexistence:
        #    #10: owned in New at t1 -> EXT Active after t1 -> MAYA In Review 2d -> Closed late -> "in progress" + notice.
        #    #11: uncredited close -> owned reopen before t1 -> "reopened (in progress)" + notice.
        #    #12: Removed (cut) at t1 -> later EXT Active -> MAYA In Review 2d -> Closed on S29 -> "cut" + notice.
        b_disp = spec_board()
        (
            b_disp.item(10, title="Owned New at t1")
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-14 09:00", state="Active", assigned=EXT)
            .at("2026-11-15 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-17 09:00", state="Closed")
        )
        (
            b_disp.item(11, title="Reopened after uncredited")
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-03 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-05 09:00", state="Closed")
            .at("2026-11-08 09:00", state="Active", assigned=MAYA)
        )
        (
            b_disp.item(12, title="Cut at t1 then delivered late")
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-05 09:00", state="Removed", category="Removed")
            .at("2026-11-14 09:00", state="Active", category="InProgress", assigned=EXT)
            .at("2026-11-15 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-17 09:00", state="Closed")
        )
        r_disp, _ = run_s29(b_disp, obs_end=obs_late)
        disp_map = {w["id"]: w["disposition"] for w in r_disp["worked_items"]}
        self.assertEqual(disp_map[10], "in progress")
        self.assertEqual(disp_map[11], "reopened (in progress)")
        self.assertEqual(disp_map[12], "cut")
        cwc_ids = {n["id"] for n in r_disp["notices"] if n["kind"] == "closed_without_credit"}
        self.assertEqual(cwc_ids, {10, 11, 12})
        code, cli_out, _, _, _ = self._run_cli(b_disp, fetched="2026-11-19T00:00:00Z", today="2026-11-19")
        self.assertEqual(code, 0, cli_out)
        for nid in (10, 11, 12):
            self.assertIn(f"ALFA notice: #{nid} - closed with no building-state time", cli_out)

    def test_t5_peer_suppression_and_planned_dual_notice_coexistence(self):
        # 1. Peer team BETA suppression (both same counting level and mixed counting level).
        for beta_level in ("stories", "tasks"):
            with self.subTest(beta_count=beta_level):
                cfg = spec_config(alfa_count="stories", beta_count=beta_level)
                b = spec_board().sprint("S30", "2026-11-16", "2026-11-27", path=S30_PATH)
                # Closed Story built by BETA (LENA), held in In Review by ALFA (MAYA) 2d -> Closed.
                (
                    b.item(1)
                    .at("2026-10-01 09:00", iteration=S29_PATH, assigned=LENA, state="Active")
                    .at("2026-11-04 09:00", state="In Review", assigned=MAYA)
                    .at("2026-11-06 09:00", state="Closed")
                )
                # Running Story built by BETA (LENA), held in In Review by ALFA (MAYA) 2d (open).
                (
                    b.item(2)
                    .at("2026-10-01 09:00", iteration=S30_PATH, assigned=LENA, state="Active")
                    .at("2026-11-16 09:00", state="In Review", assigned=MAYA)
                )
                res_alfa, _ = run_s29(b, team="ALFA", cfg=cfg)
                self.assertEqual([n for n in res_alfa["notices"] if n["kind"] == "closed_without_credit"], [])
                act_alfa = team_actions(
                    b.cache(fetched="2026-11-19T12:00:00Z"),
                    cfg,
                    PEOPLE,
                    "ALFA",
                    res_alfa,
                    b.sprints[1],
                    date(2026, 11, 19),
                    {},
                    obs_end=to_us(datetime(2026, 11, 19, 12, 0, tzinfo=UTC)),
                )
                self.assertEqual(
                    [n for n in act_alfa["notices"] if n["kind"] == "protected_without_build"], []
                )

        # 2. Planned dual-notice coexistence: external_handoff_away + closed_without_credit.
        b_dual = spec_board()
        (
            b_dual.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-03 09:00", state="Active", assigned=EXT)
            .at("2026-11-05 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-07 09:00", state="Closed")
        )
        r_dual, _ = run_s29(b_dual)
        self.assertEqual(
            [(n["id"], n["kind"]) for n in r_dual["notices"]],
            [(1, "closed_without_credit"), (1, "external_handoff_away")],
        )
        self.assertEqual([(w["id"], w["disposition"]) for w in r_dual["worked_items"]], [(1, "handed off")])
        r_dual["actions"] = {"people": [], "rows": [], "current": None, "notices": r_dual["notices"]}
        dm_html = render_dm("S29", [r_dual], datetime(2026, 11, 15, 9, 0, tzinfo=UTC))
        self.assertIn("Handed off", dm_html)
        self.assertIn("Closed without credit", dm_html)

    def test_t6_running_early_warning_stale_cache_cli_all_teams_and_privacy(self):
        # 1. Running sprint early warning + clearing on positive-duration Active + CLI/HTML/notes isolation.
        b_run = spec_board().sprint("S30", "2026-11-16", "2026-11-27", path=S30_PATH)
        (
            b_run.item(1, title="S29 anchor")
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-05 09:00", state="Closed")
        )
        (
            b_run.item(2, title="Running takeover")
            .at("2026-11-01 09:00", iteration=S30_PATH, assigned=EXT, state="Active")
            .at("2026-11-16 09:00", state="In Review", assigned=MAYA)
        )
        code, cli_out, mgr_html, dm_html, notes_md = self._run_cli(
            b_run, fetched="2026-11-19T12:00:00Z", today="2026-11-19"
        )
        self.assertEqual(code, 0, cli_out)
        expected_run_notice = (
            "ALFA notice: #2 - continuous protected participation with no building-state time "
            "attributed to ALFA; check whether the board state reflects actual work."
        )
        run_notice_lines = [ln for ln in cli_out.splitlines() if ln.startswith("ALFA notice: ")]
        self.assertEqual(run_notice_lines, [expected_run_notice])
        self.assertNotIn("Running takeover", run_notice_lines[0])
        self.assertNotIn("2.6 days", run_notice_lines[0])
        self.assertIn("No team build time", dm_html)
        self.assertIn(
            "has 2.6 days of continuous protected participation (last observed state: In Review) "
            "with no building-state time attributed to ALFA; check whether the board state reflects actual work.",
            dm_html,
        )
        self.assertNotIn("No team build time", mgr_html)
        mgr_body = mgr_html.split("</style>", 1)[1]
        self.assertNotIn("#2", mgr_body)
        self.assertNotIn("Running takeover", mgr_body)
        self.assertNotIn("#2", notes_md)
        # Direct team_actions() isolation: #2 must not enter rows or current["waiting"].
        closed_run, _ = run_s29(b_run)
        act_run = team_actions(
            b_run.cache(fetched="2026-11-19T12:00:00Z"),
            spec_config(),
            PEOPLE,
            "ALFA",
            closed_run,
            b_run.sprints[1],
            date(2026, 11, 19),
            {},
            obs_end=to_us(datetime(2026, 11, 19, 12, 0, tzinfo=UTC)),
        )
        self.assertNotIn(2, [r["id"] for r in act_run["rows"]])
        self.assertNotIn(2, act_run["current"]["waiting"])
        self.assertEqual([(n["id"], n["kind"]) for n in act_run["notices"]], [(2, "protected_without_build")])

        # Moving #2 to Active (positive duration) clears protected_without_build.
        b_run.items[1].at("2026-11-18 09:00", state="Active", assigned=MAYA)
        code2, cli_out2, _, dm_html2, _ = self._run_cli(
            b_run, fetched="2026-11-19T12:00:00Z", today="2026-11-19"
        )
        self.assertEqual(code2, 0, cli_out2)
        self.assertEqual([ln for ln in cli_out2.splitlines() if ln.startswith("ALFA notice: ")], [])
        self.assertNotIn("No team build time", dm_html2)

        # 2. Stale offline cache (both sides of clamped now_us = min(day_start(today, tz), settle_bound)).
        b_stale = spec_board().sprint("S30", "2026-11-16", "2026-11-27", path=S30_PATH)
        (
            b_stale.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-05 09:00", state="Closed")
        )
        # #2 reaches 24h BEFORE stale fetch (2026-11-18T12:00:00Z) -> fires.
        (
            b_stale.item(2)
            .at("2026-11-01 09:00", iteration=S30_PATH, assigned=EXT, state="Active")
            .at("2026-11-17 09:00", state="In Review", assigned=MAYA)
        )
        # #3 only reaches 24h AFTER stale fetch (12h by fetch, 7d by today=Nov 25) -> does NOT fire.
        (
            b_stale.item(3)
            .at("2026-11-01 09:00", iteration=S30_PATH, assigned=EXT, state="Active")
            .at("2026-11-18 00:00", state="In Review", assigned=MAYA)
        )
        code_s1, out_s1, _, _, _ = self._run_cli(b_stale, fetched="2026-11-18T12:00:00Z", today="2026-11-25")
        self.assertEqual(code_s1, 0, out_s1)
        self.assertEqual(
            [ln for ln in out_s1.splitlines() if ln.startswith("ALFA notice: ")], [expected_run_notice]
        )
        # Stale fetch predating S30 start (now_us <= s0) -> neither fires.
        code_s2, out_s2, _, _, _ = self._run_cli(b_stale, fetched="2026-11-15T12:00:00Z", today="2026-11-25")
        self.assertEqual(code_s2, 0, out_s2)
        self.assertEqual([ln for ln in out_s2.splitlines() if ln.startswith("ALFA notice: ")], [])

        # 3. Day 0 (now_us == s0), named --sprint, and already-delivered reopened item -> none fires.
        b_neg = spec_board().sprint("S30", "2026-11-16", "2026-11-27", path=S30_PATH)
        (
            b_neg.item(1)
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-05 09:00", state="Closed")
        )
        (
            b_neg.item(2)
            .at("2026-11-01 09:00", iteration=S30_PATH, assigned=EXT, state="Active")
            .at("2026-11-14 09:00", state="In Review", assigned=MAYA)
        )
        # #3 already delivered earlier, then reopened and held in In Review 2d -> does NOT fire.
        (
            b_neg.item(3)
            .at("2026-11-01 09:00", iteration="Proj\\Old", assigned=EXT, state="Active")
            .at("2026-11-10 09:00", state="Closed")
            .at(
                "2026-11-16 09:00",
                iteration=S30_PATH,
                state="In Review",
                category="InProgress",
                assigned=MAYA,
            )
        )
        # Day 0: today == S30 start
        c_d0, out_d0, _, _, _ = self._run_cli(b_neg, fetched="2026-11-19T12:00:00Z", today="2026-11-16")
        self.assertEqual(c_d0, 0, out_d0)
        self.assertEqual([ln for ln in out_d0.splitlines() if ln.startswith("ALFA notice: ")], [])
        # Named --sprint S29 suppresses running sprint
        c_sp, out_sp, _, _, _ = self._run_cli(
            b_neg, fetched="2026-11-19T12:00:00Z", today="2026-11-19", extra_args=["--sprint", "S29"]
        )
        self.assertEqual(c_sp, 0, out_sp)
        self.assertEqual([ln for ln in out_sp.splitlines() if ln.startswith("ALFA notice: ")], [])
        # Normal running day: #2 fires, already-delivered #3 does NOT fire.
        c_ok, out_ok, _, _, _ = self._run_cli(b_neg, fetched="2026-11-19T12:00:00Z", today="2026-11-19")
        self.assertEqual(c_ok, 0, out_ok)
        self.assertEqual(
            [ln for ln in out_ok.splitlines() if ln.startswith("ALFA notice: ")], [expected_run_notice]
        )

        # 4. Team missing its closed sprint alongside reportable ALFA still prints running BETA notice.
        b_miss = (
            Board("UTC")
            .sprint("S29", "2026-11-02", "2026-11-13", path="Proj\\Alfa\\S29")
            .sprint("S30", "2026-11-16", "2026-11-27", path="Proj\\Beta\\S30")
        )
        (
            b_miss.item(1)
            .at("2026-11-02 09:00", iteration="Proj\\Alfa\\S29", assigned=MAYA, state="Active")
            .at("2026-11-05 09:00", state="Closed")
        )
        (b_miss.item(2).at("2026-11-16 09:00", iteration="Proj\\Beta\\S30", assigned=LENA, state="Active"))
        (
            b_miss.item(3)
            .at("2026-11-01 09:00", iteration="Proj\\Beta\\S30", assigned=EXT, state="Active")
            .at("2026-11-16 09:00", state="In Review", assigned=LENA)
        )
        c_miss, out_miss, _, dm_miss, _ = self._run_cli(
            b_miss, fetched="2026-11-19T12:00:00Z", today="2026-11-19", people=PEOPLE
        )
        self.assertEqual(c_miss, 0, out_miss)
        self.assertIn("BETA: ", out_miss)
        self.assertEqual(
            [ln for ln in out_miss.splitlines() if ln.startswith("BETA notice: ")],
            [
                "BETA notice: #3 - continuous protected participation with no building-state time "
                "attributed to BETA; check whether the board state reflects actual work."
            ],
        )
        self.assertIn("No team build time", dm_miss)

        # 5. Complete CLI test: title containing " action: " + engineer name ("Maya Brook action: foo")
        #    with BOTH an independent genuine ALFA action row and an ALFA notice on the same #ID.
        b_adv = spec_board()
        (
            b_adv.item(1, title="Maya Brook action: foo")
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-14 09:00", state="Active", assigned=EXT)
            .at("2026-11-15 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-17 09:00", state="Closed")
        )
        c_adv, out_adv, _, _, _ = self._run_cli(b_adv, fetched="2026-11-19T00:00:00Z", today="2026-11-19")
        self.assertEqual(c_adv, 0, out_adv)
        lines = out_adv.splitlines()
        notice_lines = [ln for ln in lines if ln.startswith("ALFA notice: ")]
        action_lines = [ln for ln in lines if ln.startswith("ALFA action: ")]
        worked_lines = [ln for ln in lines if ln.startswith("ALFA worked on: ")]
        self.assertEqual(len(notice_lines), 1)
        self.assertNotIn("Maya Brook", notice_lines[0])
        self.assertNotIn("foo", notice_lines[0])
        self.assertNotIn("action:", notice_lines[0])
        self.assertEqual(len(worked_lines), 1)
        self.assertIn("Maya Brook action: foo (in progress)", worked_lines[0])
        self.assertFalse(worked_lines[0].startswith("ALFA action: "))
        self.assertTrue(any("#1" in ln and "Carry-over" in ln for ln in action_lines), action_lines)

    def test_t7_guards_exhaustiveness_and_edge_cases(self):
        po_a = "po-a@c"

        # 1. Exhaustiveness check: every NoticeKind has a badge in _NOTICE_BADGES.
        self.assertEqual(set(_NOTICE_BADGES), set(get_args(NoticeKind)))

        # 2. our_build_us == 0 guard isolation (closed & running):
        #    MAYA Active 1d -> EXT Active 5d (EXT owns) -> MAYA In Review 2d -> Closed / open on S30.
        b_build = spec_board().sprint("S30", "2026-11-16", "2026-11-27", path=S30_PATH)
        (
            b_build.item(1)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-10-02 09:00", assigned=EXT, state="Active")
            .at("2026-10-07 09:00", state="In Review", assigned=EXT)
            .at("2026-11-04 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-06 09:00", state="Closed")
        )
        (
            b_build.item(2)
            .at("2026-10-01 09:00", iteration=S30_PATH, assigned=MAYA, state="Active")
            .at("2026-10-02 09:00", assigned=EXT, state="Active")
            .at("2026-10-07 09:00", state="In Review", assigned=EXT)
            .at("2026-11-16 09:00", state="In Review", assigned=MAYA)
        )
        res_b, t_b = run_s29(b_build)
        ev1 = t_b.hist[1].first_delivered_event(OBS_END_S29)
        self.assertIsNotNone(ev1)
        assert ev1 is not None
        self.assertFalse(t_b.owned_delivered(t_b.hist[1]))
        self.assertGreater(t_b.totals(t_b.hist[1], ev1.t_eff).our_build_us, 0)
        self.assertEqual([n for n in res_b["notices"] if n["kind"] == "closed_without_credit"], [])
        now_s30 = to_us(datetime(2026, 11, 19, 0, 0, tzinfo=UTC))
        act_b = team_actions(
            b_build.cache(fetched="2026-11-19T12:00:00Z"),
            spec_config(),
            PEOPLE,
            "ALFA",
            res_b,
            b_build.sprints[1],
            date(2026, 11, 19),
            {},
            obs_end=to_us(datetime(2026, 11, 19, 12, 0, tzinfo=UTC)),
        )
        t_b_run = _Team(
            b_build.cache(fetched="2026-11-19T12:00:00Z"), spec_config(), PEOPLE, "ALFA", obs_end=now_s30
        )
        self.assertFalse(t_b_run.ours_open(t_b_run.hist[2], now_s30))
        self.assertGreater(t_b_run.totals(t_b_run.hist[2], now_s30).our_build_us, 0)
        self.assertEqual([n for n in act_b["notices"] if n["kind"] == "protected_without_build"], [])

        # 3. Uncounted item type (standalone Task on stories-counting ALFA) & wrong sprint path negative guards.
        b_neg = spec_board().sprint("S30", "2026-11-16", "2026-11-27", path=S30_PATH)
        # Standalone Tasks (uncounted by ALFA stories)
        (
            b_neg.item(1, "Task")
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-04 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-06 09:00", state="Closed")
        )
        (
            b_neg.item(2, "Task")
            .at("2026-10-01 09:00", iteration=S30_PATH, assigned=EXT, state="Active")
            .at("2026-11-16 09:00", state="In Review", assigned=MAYA)
        )
        # Wrong sprint path: S30 Story closed during S29; Backlog Story open during running S30.
        (
            b_neg.item(3)
            .at("2026-10-01 09:00", iteration=S30_PATH, assigned=EXT, state="Active")
            .at("2026-11-04 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-06 09:00", state="Closed")
        )
        (
            b_neg.item(4)
            .at("2026-10-01 09:00", iteration="Proj\\Backlog", assigned=EXT, state="Active")
            .at("2026-11-16 09:00", state="In Review", assigned=MAYA)
        )
        r_neg, _ = run_s29(b_neg)
        self.assertEqual([n for n in r_neg["notices"] if n["kind"] == "closed_without_credit"], [])
        act_neg = team_actions(
            b_neg.cache(fetched="2026-11-19T12:00:00Z"),
            spec_config(),
            PEOPLE,
            "ALFA",
            r_neg,
            b_neg.sprints[1],
            date(2026, 11, 19),
            {},
            obs_end=to_us(datetime(2026, 11, 19, 12, 0, tzinfo=UTC)),
        )
        self.assertEqual([n for n in act_neg["notices"] if n["kind"] == "protected_without_build"], [])

        # 4. tasks-counting team positive check (both closed & running).
        task_cfg = spec_config(alfa_count="tasks")
        r_task, _ = run_s29(b_neg, cfg=task_cfg)
        self.assertEqual([(n["id"], n["kind"]) for n in r_task["notices"]], [(1, "closed_without_credit")])
        act_task = team_actions(
            b_neg.cache(fetched="2026-11-19T12:00:00Z"),
            task_cfg,
            PEOPLE,
            "ALFA",
            r_task,
            b_neg.sprints[1],
            date(2026, 11, 19),
            {},
            obs_end=to_us(datetime(2026, 11, 19, 12, 0, tzinfo=UTC)),
        )
        self.assertEqual(
            [n["id"] for n in act_task["notices"] if n["kind"] == "protected_without_build"], [2]
        )

        # 5. Blank/whitespace state + Blocked tag -> falls back cleanly to "a protected state (Blocked)".
        for blank_state in ("", "   "):
            with self.subTest(blank_state=repr(blank_state)):
                b_blk = spec_board()
                (
                    b_blk.item(1)
                    .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
                    .at(
                        "2026-11-04 09:00",
                        state=blank_state,
                        category="InProgress",
                        tags=["Blocked"],
                        assigned=MAYA,
                    )
                    .at("2026-11-06 09:00", state="Closed", tags=[])
                )
                r_blk, _ = run_s29(b_blk)
                self.assertEqual(
                    [(n["id"], n["kind"]) for n in r_blk["notices"]], [(1, "closed_without_credit")]
                )
                self.assertIn(
                    "last observed state: a protected state (Blocked))", r_blk["notices"][0]["text"]
                )
                self.assertNotIn("  ", r_blk["notices"][0]["text"])

        # 6. Blank title at t1 falls through to obs_end-visible non-empty title without leaking >= obs_end.
        obs_late = to_us(datetime(2026, 11, 20, 0, 0, tzinfo=UTC))
        b_blank_t = spec_board()
        # #1: blank title at t1, visible title at ev.t_eff (< obs_end), future invisible title (>= obs_end).
        (
            b_blank_t.item(1, title="")
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-15 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-17 09:00", state="Closed")
            .at("2026-11-22 09:00", state="Closed")
        )
        # #2: blank title at t1, no delivery, visible title before obs_end, future invisible title (>= obs_end).
        (
            b_blank_t.item(2, title="")
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-16 09:00", state="Active")
            .at("2026-11-22 09:00", state="Active")
        )
        data_bt = b_blank_t.cache(fetched="2026-11-25T00:00:00Z")
        for r in data_bt["revisions"]:
            if r["id"] == 1 and r["rev"] == 3:
                r["title"] = "Visible Close Title"
            if r["id"] == 1 and r["rev"] == 4:
                r["title"] = "Invisible Future Close"
            if r["id"] == 2 and r["rev"] == 2:
                r["title"] = "Visible Before Obs"
            if r["id"] == 2 and r["rev"] == 3:
                r["title"] = "Invisible Future Open"
        res_bt = team_sprint(
            data_bt, spec_config(), PEOPLE, "ALFA", b_blank_t.sprints[0], Notes(), {}, obs_end=obs_late
        )
        by_w = {w["id"]: w["title"] for w in res_bt["worked_items"]}
        self.assertEqual(by_w[1], "Visible Close Title")
        self.assertEqual(by_w[2], "Visible Before Obs")

        # 7. Multi-child labels (Subcase 2a & 2b) + source == "child" cleared ("") & reassigned-to-ours (MAYA).
        b_mc = spec_board()
        # Subcase 2a: In Review Story with two open our children in different states (Active & In QA).
        (
            b_mc.item(1)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-04 09:00", state="In Review", assigned=po_a)
            .at("2026-11-06 09:00", state="Closed", assigned=po_a)
        )
        (
            b_mc.item(2, "Task", parent=1)
            .at("2026-11-04 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
            .at("2026-11-06 09:00", state="Closed")
        )
        (
            b_mc.item(3, "Task", parent=1)
            .at("2026-11-04 09:00", iteration=S29_PATH, assigned=MAYA, state="In QA")
            .at("2026-11-06 09:00", state="Closed")
        )
        # Subcase 2b: Active Story with two open our protected children in different states (In Review & In QA).
        (
            b_mc.item(4)
            .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
            .at("2026-11-04 09:00", state="Active", assigned=po_a)
            .at("2026-11-06 09:00", state="Closed", assigned=po_a)
        )
        (
            b_mc.item(5, "Task", parent=4)
            .at("2026-11-04 09:00", iteration=S29_PATH, assigned=MAYA, state="In Review")
            .at("2026-11-06 09:00", state="Closed")
        )
        (
            b_mc.item(6, "Task", parent=4)
            .at("2026-11-04 09:00", iteration=S29_PATH, assigned=MAYA, state="In QA")
            .at("2026-11-06 09:00", state="Closed")
        )
        # source == "child" cleared ("") and reassigned-to-ours (MAYA) on closing rev -> both fire.
        for idx, close_who in ((10, ""), (12, MAYA)):
            (
                b_mc.item(idx)
                .at("2026-10-01 09:00", iteration=S29_PATH, assigned=EXT, state="Active")
                .at("2026-11-04 09:00", state="In Review", assigned=po_a)
                .at("2026-11-06 09:00", state="Closed", assigned=close_who)
            )
            (
                b_mc.item(idx + 1, "Task", parent=idx)
                .at("2026-11-04 09:00", iteration=S29_PATH, assigned=MAYA, state="Active")
                .at("2026-11-06 09:00", state="Closed")
            )
        r_mc, _ = run_s29(b_mc)
        mc_by_id = {n["id"]: n["text"] for n in r_mc["notices"] if n["kind"] == "closed_without_credit"}
        self.assertEqual(set(mc_by_id), {1, 4, 10, 12})
        self.assertIn("last observed state: In Review (child tasks))", mc_by_id[1])
        self.assertIn("last observed state: a protected child state)", mc_by_id[4])

        # 8. notes.md --offline rerun stability with coexisting Carry-over + closed_without_credit notice.
        b_co = spec_board()
        (
            b_co.item(1, title="Carryover with late takeover")
            .at("2026-11-02 09:00", iteration=S29_PATH, assigned=MAYA, state="New")
            .at("2026-11-14 09:00", state="Active", assigned=EXT)
            .at("2026-11-15 09:00", state="In Review", assigned=MAYA)
            .at("2026-11-17 09:00", state="Closed")
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vac = root / "vac.xlsx"
            rows = calendar_rows()
            rows[4] = {4: "Maya Brook", 3: "Alfa"}
            del rows[5]
            build_workbook(str(vac), rows, ["G2:AJ2", "AK2:BO2"])
            c = spec_config()
            c.vacations = str(vac)
            save_config(tmp, c)
            write_team(str(root / "team.csv"), [PEOPLE[0]])
            (root / "cache").mkdir()
            (root / CACHE_FILE).write_text(
                json.dumps(b_co.cache(fetched="2026-11-19T00:00:00Z")), encoding="utf-8"
            )
            args = ["--dir", tmp, "report", "--offline", "--today", "2026-11-19"]
            out1 = io.StringIO()
            self.assertEqual(cli.main(args, out=out1), 0, out1.getvalue())
            rf = next((root / "reports").glob("*"))
            n_path = rf / "notes.md"
            raw_notes = n_path.read_text(encoding="utf-8")
            self.assertIn("| Maya Brook | #1 Carryover with late takeover |", raw_notes)
            self.assertNotIn("closed_without_credit", raw_notes)
            # Answer the Carry-over row in notes.md and run --offline twice.
            answered_notes = raw_notes.replace("|  |  |", "| Waiting on vendor API |  |", 1)
            self.assertNotEqual(answered_notes, raw_notes)
            n_path.write_text(answered_notes, encoding="utf-8")
            out2 = io.StringIO()
            self.assertEqual(cli.main(args, out=out2), 0, out2.getvalue())
            out3 = io.StringIO()
            self.assertEqual(cli.main(args, out=out3), 0, out3.getvalue())
            # Zero worsening ↑, zero ALFA action for #1 (Handled), notice still prints, no notice row in notes.md.
            for out_txt in (out2.getvalue(), out3.getvalue()):
                self.assertNotIn("↑", out_txt)
                self.assertEqual(
                    [ln for ln in out_txt.splitlines() if ln.startswith("ALFA action: ") and "#1" in ln], []
                )
                self.assertEqual(
                    [ln for ln in out_txt.splitlines() if ln.startswith("ALFA notice: ")],
                    [
                        "ALFA notice: #1 - closed with no building-state time attributed to ALFA "
                        "after continuous protected participation; delivery was not counted for ALFA."
                    ],
                )
            final_notes = n_path.read_text(encoding="utf-8")
            self.assertNotIn("closed_without_credit", final_notes)
            self.assertNotIn("Closed without credit", final_notes)
            self.assertEqual(final_notes.count("| Maya Brook | #1 Carryover with late takeover |"), 1)
            dm_final = (rf / "dm_2026-11-19.html").read_text(encoding="utf-8")
            self.assertIn("Handled", dm_final)
            self.assertIn("Closed without credit", dm_final)


if __name__ == "__main__":
    unittest.main()
