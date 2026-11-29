import json
import unittest
from datetime import UTC, date, datetime

from ledger.replay import (
    History,
    compute_observation_bounds,
    day_end,
    day_start,
    local_tz,
    parse_ts,
    to_us,
)
from tests.fixture import Board

UTC = UTC


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def history(item, nd=()):
    return History(item.rows, nd)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.b = Board()
        self.tz = self.b.tz

    def test_first_active_and_done(self):
        it = (
            self.b.item(1)
            .at("2026-11-02 10:00")
            .at("2026-11-03 09:00", state="Active")
            .at("2026-11-06 17:00", state="Closed", reason="Done")
        )
        h = history(it, ["Cut"])
        self.assertEqual(h.first_active, utc(2026, 11, 3, 8, 0))
        self.assertEqual(h.done_at, utc(2026, 11, 6, 16, 0))
        self.assertFalse(h.reopened)

    def test_not_delivered_reason_is_not_done(self):
        it = (
            self.b.item(1)
            .at("2026-11-02 10:00", state="Active")
            .at("2026-11-04 10:00", state="Closed", reason="Cut")
        )
        self.assertIsNone(history(it, ["Cut"]).done_at)

    def test_reopen_keeps_first_done(self):
        it = (
            self.b.item(1)
            .at("2026-11-02 10:00", state="Active")
            .at("2026-11-05 10:00", state="Closed", reason="Done")
            .at("2026-11-06 10:00", state="Active", reason="Reopened")
            .at("2026-11-10 10:00", state="Closed", reason="Done")
        )
        h = history(it)
        self.assertEqual(h.done_at, utc(2026, 11, 5, 9, 0))
        self.assertTrue(h.reopened)

    def test_waiting_seconds_states_and_blocked_tag(self):
        it = (
            self.b.item(1)
            .at("2026-11-02 00:00", state="Active")
            .at("2026-11-03 00:00", state="Ready for QA")
            .at("2026-11-04 00:00", state="Active", tags=["blocked"])
            .at("2026-11-05 00:00", tags=[])
            .at("2026-11-06 00:00", state="Closed")
        )
        h = history(it)
        s, e = day_start(date(2026, 11, 2), self.tz), day_start(date(2026, 11, 7), self.tz)
        self.assertEqual(h.waiting_seconds(s, e, ["Ready for QA"]), 2 * 86400)
        # Blocked and waiting at once counts once; window clips
        it2 = (
            self.b.item(2)
            .at("2026-11-02 00:00", state="Ready for QA", tags=["Blocked"])
            .at("2026-11-04 00:00", state="Active", tags=[])
        )
        h2 = history(it2)
        self.assertEqual(
            h2.waiting_seconds(s, day_start(date(2026, 11, 3), self.tz), ["Ready for QA"]), 86400
        )

    def test_timezone_boundary(self):
        tz = local_tz("Europe/Zurich")
        it = self.b.item(1).at("2026-11-07 00:30", state="Closed", reason="Done")
        self.assertEqual(it.rows[0]["changed"], "2026-11-06T23:30:00Z")
        h = History(it.rows, [])
        self.assertGreater(h.done_at, day_end(date(2026, 11, 6), tz))
        self.assertEqual(day_end(date(2026, 11, 6), tz), day_start(date(2026, 11, 7), tz))

    def test_at_and_was_in(self):
        it = (
            self.b.item(1)
            .at("2026-11-02 10:00", iteration="Proj\\S1")
            .at("2026-11-05 10:00", iteration="Proj\\S2")
        )
        h = history(it)
        self.assertIsNone(h.at(utc(2026, 11, 1)))
        self.assertTrue(h.was_in("Proj\\S1", utc(2026, 11, 4)))
        self.assertFalse(h.was_in("Proj\\S1", utc(2026, 11, 6)))
        self.assertTrue(h.was_in("Proj\\S2", utc(2026, 11, 5, 9, 0)))
        self.assertEqual(h.last_change(utc(2026, 11, 4)), utc(2026, 11, 2, 9, 0))

    def test_assignees_active_and_metadata(self):
        it = (
            self.b.item(7, parent=3, title="T")
            .at("2026-11-02 10:00", assigned="a@v.example")
            .at("2026-11-03 10:00", state="Active")
            .at("2026-11-04 10:00", assigned="b@v.example")
            .at("2026-11-09 10:00", assigned="c@v.example")
        )
        h = history(it)
        self.assertEqual(h.assignees_active(utc(2026, 11, 5)), {"a@v.example", "b@v.example"})
        self.assertEqual((h.id, h.type, h.title, h.parent), (7, "User Story", "T", 3))

    def test_parse_ts_and_cache_json(self):
        self.assertEqual(
            parse_ts("2026-11-06T23:30:00.1234567Z"), datetime(2026, 11, 6, 23, 30, 0, 123456, tzinfo=UTC)
        )
        self.assertEqual(parse_ts("2026-11-06T23:30:00+01:00"), utc(2026, 11, 6, 22, 30))
        self.b.sprint("S1", "2026-11-02", "2026-11-13")
        self.b.item(1, parent=9).at("2026-11-02 10:00", state="Active", iteration="Proj\\S1")
        c = json.loads(json.dumps(self.b.cache()))
        self.assertEqual(c["parents"], {"9": "Parent 9"})
        self.assertEqual(c["iterations"][0]["path"], "Proj\\S1")
        self.assertEqual(c["revisions"][0]["category"], "InProgress")

    def test_history_rejects_empty_revisions(self):
        with self.assertRaises(ValueError):
            History([], [])

    def test_compute_observation_bounds_precision_and_non_utc_explicit_today(self):
        tz_utc = local_tz("UTC")
        # has_frac=False: whole-second fetched extends fetch_vis_bound by +1s (1_000_000 us).
        b_whole = compute_observation_bounds("2026-11-20T12:00:00Z", date(2026, 11, 21), tz_utc, False)
        self.assertEqual(b_whole.trusted_fetched_us, to_us(utc(2026, 11, 20, 12, 0, 0)))
        self.assertEqual(b_whole.fetch_vis_bound, to_us(utc(2026, 11, 20, 12, 0, 1)))
        self.assertEqual(b_whole.obs_end, b_whole.fetch_vis_bound)

        # has_frac=True: fractional fetched extends fetch_vis_bound by +1 us only.
        b_frac = compute_observation_bounds("2026-11-20T12:00:00.123456Z", date(2026, 11, 21), tz_utc, False)
        self.assertEqual(b_frac.trusted_fetched_us, to_us(utc(2026, 11, 20, 12, 0, 0, 123456)))
        self.assertEqual(b_frac.fetch_vis_bound, to_us(utc(2026, 11, 20, 12, 0, 0, 123457)))
        self.assertEqual(b_frac.obs_end, b_frac.fetch_vis_bound)

        # Non-UTC timezone (Europe/Zurich = UTC+1 in Nov) when day_start(today, tz) < vis:
        # explicit_today=False keeps obs_end == vis (same-day revisions visible);
        # explicit_today=True clamps obs_end to day_start(today, tz).
        tz_zh = local_tz("Europe/Zurich")
        today = date(2026, 11, 20)
        day_start_zh_us = to_us(day_start(today, tz_zh))  # 2026-11-19T23:00:00Z
        b_implicit = compute_observation_bounds("2026-11-20T10:00:00.000000Z", today, tz_zh, False)
        b_explicit = compute_observation_bounds("2026-11-20T10:00:00.000000Z", today, tz_zh, True)
        self.assertLess(day_start_zh_us, b_implicit.fetch_vis_bound)
        self.assertEqual(b_implicit.obs_end, b_implicit.fetch_vis_bound)
        self.assertEqual(b_implicit.settle_bound, b_implicit.trusted_fetched_us)
        self.assertEqual(b_explicit.obs_end, day_start_zh_us)
        self.assertEqual(b_explicit.settle_bound, day_start_zh_us)

        # Verify visibility of a same-day Zurich revision (2026-11-20 09:00 CET = 08:00Z).
        it = self.b.item(1).at("2026-11-20 09:00", state="Active")
        h = history(it)
        self.assertEqual(len(h.visible_events(b_implicit.obs_end)), 1)
        self.assertEqual(len(h.visible_events(b_explicit.obs_end)), 0)


if __name__ == "__main__":
    unittest.main()
