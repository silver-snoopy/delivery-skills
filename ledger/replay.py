"""Replay a work item's revision rows: when it became active, was done, waited or moved."""

import re
from bisect import bisect_left
from collections.abc import Callable, Collection, Iterable, Sequence
from datetime import UTC, date, datetime, timedelta, tzinfo
from itertools import pairwise
from typing import NamedTuple

ACTIVE = ("InProgress", "Resolved")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_TS = re.compile(r"^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)(?:\.(\d+))?(Z|[+-]\d\d:?\d\d)?$")
_SEMANTIC = ("type", "state", "category", "reason", "iteration", "area", "assigned", "parent", "title")
_States = Collection[str]


def local_tz(name: str) -> tzinfo:
    """The named IANA time zone; ValueError when it is unknown (or tz data is missing)."""
    from zoneinfo import ZoneInfo

    try:
        return ZoneInfo(name)
    except (ValueError, KeyError, OSError) as err:
        raise ValueError(
            f"unknown time zone '{name}'; set \"timezone\" in config.json to a name such "
            "as Europe/Zurich (on Windows, install the tzdata package)"
        ) from err


def to_us(dt: datetime) -> int:
    d = dt.astimezone(UTC) - _EPOCH
    return ((d.days * 86_400) + d.seconds) * 1_000_000 + d.microseconds


def from_us(us: int) -> datetime:
    return _EPOCH + timedelta(microseconds=us)


def parse_ts_us(text: str) -> tuple[int, bool]:
    """ISO timestamp as (utc_microseconds, has_fractional_seconds)."""
    m = _TS.match(text.strip())
    if not m:
        raise ValueError(f"bad timestamp: {text!r}")
    y, mo, d, h, mi, s, frac, zone = m.groups()
    micro = int((frac or "0")[:6].ljust(6, "0"))
    dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), micro, tzinfo=UTC)
    if zone and zone != "Z":
        digits = zone[1:].replace(":", "")
        dt -= (1 if zone[0] == "+" else -1) * timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    return to_us(dt), frac is not None


def parse_ts(text: str) -> datetime:
    return from_us(parse_ts_us(text)[0])


class ObsBounds(NamedTuple):
    trusted_fetched_us: int
    fetch_vis_bound: int
    obs_end: int

    @property
    def settle_bound(self) -> int:
        return min(self.trusted_fetched_us, self.obs_end)


class Event(NamedTuple):
    rev: int
    t_eff: int
    row: dict


def compute_observation_bounds(fetched_text: str, today: date, tz: tzinfo, explicit_today: bool) -> ObsBounds:
    """Return ObsBounds(trusted_fetched_us, fetch_vis_bound, obs_end)."""
    trusted, has_frac = parse_ts_us(fetched_text)
    vis = trusted + (1 if has_frac else 1_000_000)
    day_us = to_us(day_start(today, tz))
    return ObsBounds(trusted, vis, day_us if explicit_today and day_us < vis else vis)


def norm_tags(row: dict) -> set[str]:
    return {str(t).strip().lower() for t in (row.get("tags") or ())}


def is_closed(row: dict) -> bool:
    return row["category"] in ("Completed", "Removed")


def is_cut(row: dict, not_delivered: Iterable[str]) -> bool:
    if row["category"] == "Removed":
        return True
    reason = (row.get("reason") or "").strip().lower()
    return row["category"] == "Completed" and any(reason == r.strip().lower() for r in not_delivered)


def is_delivered_rev(row: dict, not_delivered: Iterable[str]) -> bool:
    return row["category"] == "Completed" and not is_cut(row, not_delivered)


def is_waiting(row: dict, waiting_states: _States) -> bool:
    return not is_closed(row) and (row["state"] in waiting_states or "blocked" in norm_tags(row))


def is_held(row: dict, hold_states: _States) -> bool:
    return not is_closed(row) and (row["state"] in hold_states or "blocked" in norm_tags(row))


def is_test(row: dict, test_states: _States) -> bool:
    return not is_closed(row) and row["state"] in test_states


def is_protected(row: dict, waiting_states: _States, hold_states: _States, test_states: _States) -> bool:
    return is_waiting(row, waiting_states) or is_held(row, hold_states) or is_test(row, test_states)


def is_active(row: dict) -> bool:
    return row["category"] in ACTIVE


def is_building_state(row: dict, waiting_states: _States, hold_states: _States, test_states: _States) -> bool:
    return is_active(row) and not is_protected(row, waiting_states, hold_states, test_states)


def semantic_key(row: dict) -> tuple:
    return (*(row.get(k) for k in _SEMANTIC), tuple(sorted(norm_tags(row))))


def day_start(d: date, tz: tzinfo) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=tz).astimezone(UTC)


def day_end(d: date, tz: tzinfo) -> datetime:
    return day_start(d + timedelta(days=1), tz)


class History:
    def __init__(self, rows: list[dict], not_delivered: Sequence[str]):
        if not rows:
            raise ValueError("History requires at least one revision")
        self.rows = tuple(sorted(rows, key=lambda r: r["rev"]))
        times_us: list[int] = []
        self.monotonic_warnings: list[str] = []
        for row in self.rows:
            raw_us = parse_ts_us(row["changed"])[0]
            if times_us and raw_us < times_us[-1]:
                self.monotonic_warnings.append(f"work item #{row['id']} rev {row['rev']} timestamp regressed")
                raw_us = times_us[-1]
            times_us.append(raw_us)
        self.times_us = tuple(times_us)
        self.times = tuple(from_us(u) for u in self.times_us)
        self.not_delivered = frozenset(r.strip().lower() for r in not_delivered)
        last = self.rows[-1]
        self.id, self.type, self.title, self.parent = last["id"], last["type"], last["title"], last["parent"]

    def visible_events(self, obs_end: int | None = None) -> list[Event]:
        return [
            Event(r["rev"], t, r)
            for r, t in zip(self.rows, self.times_us, strict=True)
            if obs_end is None or t < obs_end
        ]

    def rogue_future_count(self, fetch_vis_bound: int) -> int:
        return sum(1 for t in self.times_us if t >= fetch_vis_bound)

    def state_before(self, t_us: int, obs_end: int | None = None) -> dict | None:
        idx = bisect_left(self.times_us, min(t_us, obs_end) if obs_end is not None else t_us) - 1
        return self.rows[idx] if idx >= 0 else None

    def state_at_us(self, t_us: int, obs_end: int | None = None) -> dict | None:
        return self.state_before(t_us + 1, obs_end)

    def first_delivered_event(self, obs_end: int | None = None) -> Event | None:
        for ev in self.visible_events(obs_end):
            if ev.row["category"] == "Completed" and not self.cut(ev.row):
                return ev
        return None

    def last_semantic_change_us(self, before_us: int, obs_end: int | None = None) -> int | None:
        limit = min(before_us, obs_end) if obs_end is not None else before_us
        last_us: int | None = None
        prev_key: tuple | None = None
        for _, t_eff, row in self.visible_events(limit):
            if (key := semantic_key(row)) != prev_key:
                prev_key, last_us = key, t_eff
        return last_us

    def at(self, t: datetime) -> dict | None:
        return self.state_at_us(to_us(t))

    @property
    def first_active(self) -> datetime | None:
        return next((t for r, t in zip(self.rows, self.times, strict=True) if r["category"] in ACTIVE), None)

    def cut(self, row: dict) -> bool:
        return is_cut(row, self.not_delivered)

    @property
    def done_at(self) -> datetime | None:
        return from_us(ev[1]) if (ev := self.first_delivered_event()) is not None else None

    @property
    def reopened(self) -> bool:
        done = self.done_at
        return done is not None and any(
            r["category"] in ACTIVE and t > done for r, t in zip(self.rows, self.times, strict=True)
        )

    def returned(self, test_states: Sequence[str]) -> bool:
        return any(
            (p["state"] in test_states and n["state"] not in test_states and not is_closed(n))
            or (is_delivered_rev(p, self.not_delivered) and not is_closed(n))
            for p, n in pairwise(self.rows)
        )

    def assignees_active(self, until: datetime) -> set[str]:
        return {
            r["assigned"]
            for r, t in zip(self.rows, self.times, strict=True)
            if t <= until and r["category"] in ACTIVE and r["assigned"]
        }

    def waiting_seconds(self, start: datetime, end: datetime, waiting_states: Sequence[str]) -> float:
        return self.seconds_where(start, end, lambda row: is_waiting(row, waiting_states))

    def seconds_where(self, start: datetime, end: datetime, pred: Callable[[dict], bool]) -> float:
        return sum(
            (min(nxt, end) - max(ts, start)).total_seconds()
            for row, ts, nxt in zip(self.rows, self.times, [*self.times[1:], end], strict=True)
            if pred(row) and min(nxt, end) > max(ts, start)
        )

    def last_change(self, before: datetime) -> datetime | None:
        return max((ts for ts in self.times if ts <= before), default=None)

    def was_in(self, path: str, t: datetime) -> bool:
        return (row := self.at(t)) is not None and row["iteration"] == path
