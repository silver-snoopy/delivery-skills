"""Sprint figures per team, replayed from the revision cache under a single observation bound."""

import math
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import pairwise
from statistics import median
from typing import Any, Literal, NamedTuple

from ledger.config import (
    MAX_SPRINT_DAYS as MAX_SPRINT_DAYS,
)
from ledger.config import (
    SEVERITY,
    Config,
    Notes,
    Person,
    carry_reasons,
    count_of,
    iteration_root_of,
    late_grace_days_of,
    matches_iteration_root,
    metrics_of,
    root_of_iteration,
    show_flow_of,
)
from ledger.config import (
    is_sprint as is_sprint,
)
from ledger.config import (
    team_value as _by_team,
)
from ledger.replay import (
    Event,
    History,
    day_end,
    day_start,
    from_us,
    is_active,
    is_building_state,
    is_closed,
    is_cut,
    is_delivered_rev,
    is_held,
    is_protected,
    is_test,
    is_waiting,
    local_tz,
    norm_tags,
    to_us,
)

P85 = 0.85
CARRIED_FLAG = 2
WAIT_FLAG_DAYS = 3
WAIT_RED_DAYS = 10
STALE_DAYS = 5
WIP_FLAG = 3
NOT_STARTED_DAY = 3
GREEN_SHARE = 0.8
TREND = 6
NOW = 3
_DAY_US = 86_400_000_000

Actor = Literal["ours", "other_roster", "external", "unassigned"]
BuilderActor = Literal["ours", "other_roster", "external"]
NoticeKind = Literal[
    "no_build_state",
    "external_handoff_ours",
    "external_handoff_away",
    "roster_handoff",
    "shared_roster",
    "proposed_with_active_kids",
    "reopened",
    "closed_without_credit",
    "protected_without_build",
]


def _norm_email(value: str | None) -> str:
    return (value or "").strip().lower()


def percentile(values: list[int], p: float) -> int | None:
    """Nearest rank: sorted(v)[ceil(p*n)-1]; None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(round(p * len(ordered), 9)) - 1)]


def _stats(values: list[int]) -> dict[str, int | None]:
    return {"n": len(values), "median": percentile(values, 0.5), "p85": percentile(values, P85)}


def histories(data: dict, not_delivered: Sequence[str]) -> dict[int, History]:
    rows: dict[int, list[dict]] = {}
    for r in data["revisions"]:
        rows.setdefault(r["id"], []).append(r)
    return {i: History(rs, not_delivered) for i, rs in rows.items()}


def _row(h: History, t: datetime | None) -> dict | None:
    return h.rows[-1] if t is None else h.at(t)


def level_of(
    h: History, levels: dict, hist_map: dict[int, History], at: datetime | None = None
) -> str | None:
    """ "stories" or "tasks" at `at` (default: now); an unlisted Bug follows its parent's level."""
    row = _row(h, at)
    if row is None:
        return None
    for level in ("stories", "tasks"):
        if row["type"] in levels.get(level, []):
            return level
    if row["type"] != "Bug":
        return None
    parent = hist_map.get(row["parent"])
    prow = _row(parent, at) if parent is not None else None
    return "tasks" if prow is not None and prow["type"] in levels.get("stories", []) else "stories"


def _emails(people: list[Person], team: str) -> set[str]:
    return {e.lower() for p in people if p.team.lower() == team.lower() for e in p.emails if e}


def _key(sprint: dict) -> tuple[str, str, str]:
    return sprint["end"], sprint["start"], sprint["path"]


def _with(sprints: list[dict], sprint: dict) -> list[dict]:
    rest = [s for s in sprints if s["path"] != sprint["path"]]
    return sorted([*rest, sprint], key=_key)


def is_onboarding(person: Person, sprints: list[dict], sprint: dict, n: int) -> bool:
    """In the sprint containing `joined` (or next if gap < sprint length) or the following n - 1 sprints."""
    if person.joined is None:
        return False
    ordered = _with(sprints, sprint)
    first = next((i for i, s in enumerate(ordered) if date.fromisoformat(s["end"]) >= person.joined), None)
    if first is None:
        return False
    start, end = (date.fromisoformat(ordered[first][k]) for k in ("start", "end"))
    return start - person.joined <= end - start and first <= ordered.index(sprint) < first + n


def _workdays_after(a: date, b: date) -> int:
    """Mon-Fri days after `a` up to and including `b`."""
    return sum(1 for k in range(1, (b - a).days + 1) if (a + timedelta(days=k)).weekday() < 5)


def _add_workdays(d: date, n: int) -> date:
    """Advance `d` by `n` Mon-Fri working days (0 returns `d`)."""
    if n <= 0:
        return d
    wd = d.weekday()
    cur = d + timedelta(days=1 if wd < 4 else 7 - wd)
    weeks, rem = divmod(n - 1, 5)
    extra = rem + (2 if cur.weekday() + rem >= 5 else 0)
    return cur + timedelta(days=weeks * 7 + extra)


def _working_days(person: Person, start: date, end: date) -> list[date]:
    days, d = [], start
    while d <= end:
        if (
            d.weekday() < 5
            and (person.joined is None or d >= person.joined)
            and (person.left is None or d < person.left)
        ):
            days.append(d)
        d += timedelta(days=1)
    return days


class _Rates(NamedTuple):
    our_b: int
    non_ours_b: int
    other_roster_b: int
    ext_b: int
    unass_b: int
    our_p: int
    non_ours_p: int
    unass_p: int


@dataclass(frozen=True, slots=True)
class _Totals:
    our_build_us: int = 0
    non_ours_build_us: int = 0
    other_roster_build_us: int = 0
    ext_build_us: int = 0
    unassigned_build_us: int = 0
    our_prot_us: int = 0
    non_ours_prot_us: int = 0
    unassigned_prot_us: int = 0
    last_builder: frozenset[BuilderActor] = frozenset()

    @property
    def total_build_us(self) -> int:
        return self.our_build_us + self.non_ours_build_us + self.unassigned_build_us

    @property
    def total_prot_us(self) -> int:
        return self.our_prot_us + self.non_ours_prot_us + self.unassigned_prot_us

    def add(self, dt: int, rates: _Rates, active_b: frozenset[BuilderActor]) -> "_Totals":
        return _Totals(
            self.our_build_us + dt * rates.our_b,
            self.non_ours_build_us + dt * rates.non_ours_b,
            self.other_roster_build_us + dt * rates.other_roster_b,
            self.ext_build_us + dt * rates.ext_b,
            self.unassigned_build_us + dt * rates.unass_b,
            self.our_prot_us + dt * rates.our_p,
            self.non_ours_prot_us + dt * rates.non_ours_p,
            self.unassigned_prot_us + dt * rates.unass_p,
            active_b if active_b else self.last_builder,
        )


def builder_owned_at_totals(tot: _Totals) -> bool | None:
    """Core builder ownership predicate from cumulative build and protected-state totals."""
    if tot.total_build_us > 0:
        if tot.our_build_us == 0:
            return False
        return ("ours" in tot.last_builder) or (tot.our_build_us >= tot.non_ours_build_us)
    if tot.total_prot_us > 0:
        return tot.our_prot_us > 0 and tot.our_prot_us >= tot.non_ours_prot_us + tot.unassigned_prot_us
    return None


@dataclass(frozen=True, slots=True, kw_only=True)
class _Interval:
    lo: int
    hi: int
    rates: _Rates
    active_builders: frozenset[BuilderActor]
    person_b_emails: frozenset[str]
    person_p_emails: frozenset[str]
    ours: bool
    has_work: bool
    is_our_builder: bool
    is_test: bool
    is_waiting: bool
    is_held: bool
    is_closed: bool
    is_counted: bool
    iteration: str | None
    state: str


@dataclass(frozen=True, slots=True)
class _ItemGrid:
    pts: tuple[int, ...]
    ivs: tuple[_Interval, ...]
    prefix: tuple[_Totals, ...]

    def totals(self, t_us: int) -> _Totals:
        """Exact cumulative totals over (-inf, t_us) in O(log K)."""
        if not self.pts or t_us <= self.pts[0]:
            return _Totals()
        j = bisect_right(self.pts, t_us) - 1
        if j >= len(self.ivs):
            return self.prefix[-1]
        dt = t_us - self.pts[j]
        return (
            self.prefix[j]
            if dt <= 0
            else self.prefix[j].add(dt, self.ivs[j].rates, self.ivs[j].active_builders)
        )

    def interval_at_tick(self, u: int) -> _Interval | None:
        if not self.pts or u < self.pts[0] or u >= self.pts[-1]:
            return None
        return self.ivs[bisect_right(self.pts, u) - 1]

    def ours_at_tick(self, u: int) -> bool:
        iv = self.interval_at_tick(u)
        return iv.ours if iv is not None else False

    def span_ivs(self, lo_us: int, hi_us: int) -> tuple[_Interval, ...]:
        """Intervals overlapping [lo_us, hi_us)."""
        if not self.ivs or hi_us <= lo_us or hi_us <= self.pts[0] or lo_us >= self.pts[-1]:
            return ()
        j0 = max(0, bisect_right(self.pts, lo_us) - 1)
        j1 = min(len(self.ivs), bisect_left(self.pts, hi_us))
        return self.ivs[j0:j1]

    def person_us(self, emails: set[str], lo_us: int | None, hi_us: int, *, protected: bool = False) -> int:
        if not self.ivs or not emails:
            return 0
        start = self.pts[0] if lo_us is None else max(lo_us, self.pts[0])
        end = min(hi_us, self.pts[-1])
        total = 0
        for iv in self.span_ivs(start, end):
            pset = iv.person_p_emails if protected else iv.person_b_emails
            if pset and not pset.isdisjoint(emails):
                total += min(iv.hi, end) - max(iv.lo, start)
        return total


@dataclass(frozen=True, slots=True)
class _BoardIndex:
    hist: dict[int, History]
    children: dict[int, set[int]]
    it_map: dict[str, dict]
    sprint_at: dict[str, dict]
    root_cache: dict[str, str]
    peers: dict[str, "_Team"]


def _fmt_build_days(us: int) -> str:
    days = us / _DAY_US
    if 0 < days < 0.05:
        return "<0.1 day"
    rounded = round(days, 1)
    return "1 day" if rounded == 1.0 else f"{rounded:.1f} days"


def _notice(
    kind: NoticeKind,
    item_id: int,
    sprint: dict,
    text: str,
    other_teams: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "id": item_id,
        "sprint": sprint["name"],
        "sprint_path": sprint["path"],
        "text": text,
        **({"other_teams": other_teams} if other_teams else {}),
    }


def _default_obs_end(data: dict, hist_map: dict[int, History], tz, extra_us: int = 0) -> int:
    top = max((h.times_us[-1] + 1 for h in hist_map.values() if h.times_us), default=1)
    for it in data.get("iterations") or ():
        if is_sprint(it):
            top = max(top, to_us(day_end(date.fromisoformat(it["end"]), tz)) + 1)
    return max(top, extra_us)


def _prev_parent_row(h: History, rev: int) -> dict | None:
    for idx, row in enumerate(h.rows):
        if row["rev"] == rev:
            return h.rows[idx - 1] if idx > 0 else None
    return None


class _Team:
    def __init__(
        self,
        data: dict,
        cfg: Config,
        people: list[Person],
        team: str,
        *,
        obs_end: int | None = None,
        min_obs_end: int = 0,
        _index: _BoardIndex | None = None,
    ):
        self.cfg, self.data, self.people, self.team = cfg, data, people, team
        self.tz = local_tz(cfg.timezone)
        if _index is None:
            hist = histories(data, cfg.not_delivered_reasons)
            children: dict[int, set[int]] = {}
            for r in data["revisions"]:
                if r["parent"] is not None:
                    children.setdefault(r["parent"], set()).add(r["id"])
            it_map = {it["path"]: it for it in data.get("iterations") or () if it.get("path")}
            sprint_at = {p: s for p, s in it_map.items() if is_sprint(s)}
            _index = _BoardIndex(hist, children, it_map, sprint_at, {}, {})
        self._index = _index
        self.hist = _index.hist
        self.children = _index.children
        self.it_map = _index.it_map
        self.sprint_at = _index.sprint_at
        self._root_cache = _index.root_cache
        self.obs_end = (
            obs_end
            if obs_end is not None
            else _default_obs_end(data, self.hist, self.tz, extra_us=min_obs_end)
        )
        self.count = count_of(cfg, team)
        self.late_grace_days = late_grace_days_of(cfg, team)
        self._count_set = set(self.count) if isinstance(self.count, list) else None
        levels = data.get("levels") or {}
        self._stories_types = set(levels.get("stories") or ())
        self._tasks_types = set(levels.get("tasks") or ())
        self._wait_set, self._hold_set, self._test_set = (
            set(cfg.waiting_states),
            set(cfg.hold_states),
            set(cfg.test_states),
        )
        self._not_deliv = [r.strip().lower() for r in cfg.not_delivered_reasons]
        self.emails = _emails(people, team)
        self.all_roster_emails = {e.lower() for p in people for e in p.emails if e}
        self.email_to_team = {e.lower(): p.team.upper() for p in people for e in p.emails if e and p.team}
        self.names = {
            e.lower(): p.name for p in people if p.team.lower() == team.lower() for e in p.emails if e
        }
        self._other_teams = tuple(
            sorted({p.team.upper() for p in people if p.team and p.team.lower() != team.lower()})
        )
        self._grids: dict[int, _ItemGrid] = {}
        self._index.peers[team.upper()] = self

    def peer(self, other_team: str) -> "_Team":
        key = other_team.upper()
        if key == self.team.upper():
            return self
        if key not in self._index.peers:
            self._index.peers[key] = _Team(
                self.data, self.cfg, self.people, key, obs_end=self.obs_end, _index=self._index
            )
        return self._index.peers[key]

    def root_of(self, path: str) -> str:
        if path not in self._root_cache:
            self._root_cache[path] = root_of_iteration(path, self.it_map)
        return self._root_cache[path]

    def same_iteration_root(self, later: dict, sprint: dict) -> bool:
        p1, p2 = later["path"], sprint["path"]
        if (cfg_root := iteration_root_of(self.cfg, self.team)) is not None:
            return matches_iteration_root(p1, cfg_root, self.root_of(p1)) and matches_iteration_root(
                p2, cfg_root, self.root_of(p2)
            )
        return self.root_of(p1).lower() == self.root_of(p2).lower()

    def actor_class(self, assigned: str | None) -> Actor:
        a = _norm_email(assigned)
        if not a:
            return "unassigned"
        return "ours" if a in self.emails else ("other_roster" if a in self.all_roster_emails else "external")

    def _assigned_emails(self, rows: Sequence[dict], fallback: dict | None = None) -> set[str]:
        if emails := {a for row in rows if (a := _norm_email(row["assigned"]))}:
            return emails
        return {fa} if fallback is not None and (fa := _norm_email(fallback["assigned"])) else set()

    def _builder_actors(self, emails: set[str]) -> set[BuilderActor]:
        return {
            "ours" if a in self.emails else ("other_roster" if a in self.all_roster_emails else "external")
            for a in emails
        }

    def _actors_ours(self, actors: set[BuilderActor], tick_tot: _Totals) -> bool:
        if "ours" in actors:
            return True
        return False if (actors & {"other_roster", "external"}) else bool(builder_owned_at_totals(tick_tot))

    def _is_counted_row(self, row: dict | None, parent_row: dict | None) -> bool:
        if row is None:
            return False
        if self._count_set is not None:
            return row["type"] in self._count_set
        t = row["type"]
        if t in self._stories_types:
            level: str | None = "stories"
        elif t in self._tasks_types:
            level = "tasks"
        elif t == "Bug":
            level = (
                "tasks" if parent_row is not None and parent_row["type"] in self._stories_types else "stories"
            )
        else:
            level = None
        return level == self.count

    def _parent_row(self, row: dict, t_us: int, *, before: bool) -> dict | None:
        if self._count_set is not None or row["type"] != "Bug" or row["parent"] is None:
            return None
        parent = self.hist.get(row["parent"])
        if parent is None:
            return None
        return parent.state_before(t_us, self.obs_end) if before else parent.state_at_us(t_us, self.obs_end)

    def is_counted_at(self, h: History, t_us: int) -> bool:
        row = h.state_before(t_us, self.obs_end)
        return row is not None and self._is_counted_row(row, self._parent_row(row, t_us, before=True))

    def is_counted_at_event(self, h: History, ev: Event) -> bool:
        return self._is_counted_row(ev.row, self._parent_row(ev.row, ev.t_eff, before=True))

    def kids_before(self, h: History, t_us: int) -> list[tuple[History, dict]]:
        if self.count == "tasks":
            return []
        found = []
        for cid in sorted(self.children.get(h.id, ())):
            k = self.hist[cid]
            kr = k.state_before(t_us, self.obs_end)
            if kr is not None and kr["parent"] == h.id and not self.is_counted_at(k, t_us):
                found.append((k, kr))
        return found

    def _ours_tick(
        self,
        r: dict | None,
        open_kids: list[dict],
        deliv_kids: list[dict],
        b_actors: set[BuilderActor],
        tick_tot: _Totals,
    ) -> bool:
        w, ho, te = self._wait_set, self._hold_set, self._test_set
        if r is None or is_closed(r):
            return False
        if is_protected(r, w, ho, te):
            if (
                r["category"] == "Proposed"
                and not is_test(r, te)
                and not any(is_active(kr) or is_test(kr, te) for kr in open_kids)
            ):
                if tick_tot.total_build_us > 0:
                    return bool(builder_owned_at_totals(tick_tot))
                return "ours" in self._builder_actors(self._assigned_emails(open_kids, r))
            return bool(builder_owned_at_totals(tick_tot))
        if is_building_state(r, w, ho, te):
            if open_kids:
                if any(is_building_state(kr, w, ho, te) for kr in open_kids):
                    return self._actors_ours(b_actors, tick_tot)
                if any(is_protected(kr, w, ho, te) for kr in open_kids):
                    return bool(builder_owned_at_totals(tick_tot))
                child_ac = self._builder_actors(self._assigned_emails(open_kids))
                if child_ac:
                    return "ours" in child_ac
                bo = builder_owned_at_totals(tick_tot)
                return bo if bo is not None else self.actor_class(r["assigned"]) == "ours"
            if deliv_kids:
                if (bo := builder_owned_at_totals(tick_tot)) is not None:
                    return bo
                return "ours" in self._builder_actors(self._assigned_emails(deliv_kids, r))
            return self._actors_ours(self._builder_actors(self._assigned_emails([r])), tick_tot)
        # Unprotected Proposed
        open_unprot = [kr for kr in open_kids if not is_protected(kr, w, ho, te)]
        return self._actors_ours(self._builder_actors(self._assigned_emails(open_unprot, r)), tick_tot)

    def grid(self, h: History) -> _ItemGrid:
        if (cached := self._grids.get(h.id)) is not None:
            return cached
        obs_end = self.obs_end
        h_n = bisect_left(h.times_us, obs_end)
        if h_n == 0:
            self._grids[h.id] = _ItemGrid((), (), (_Totals(),))
            return self._grids[h.id]

        ts_set: set[int] = set(h.times_us[:h_n])
        kids_all: list[tuple[History, int]] = []
        if self.count != "tasks":
            for cid in sorted(self.children.get(h.id, ())):
                k = self.hist[cid]
                if kn := bisect_left(k.times_us, obs_end):
                    kids_all.append((k, kn))
                    ts_set.update(k.times_us[:kn])
        if self._count_set is None:
            for pid in {
                h.rows[i]["parent"]
                for i in range(h_n)
                if h.rows[i]["type"] == "Bug" and h.rows[i]["parent"] is not None
            }:
                if (p := self.hist.get(pid)) is None:
                    continue
                prev_type = None
                for i in range(bisect_left(p.times_us, obs_end)):
                    if i == 0 or p.rows[i]["type"] != prev_type:
                        ts_set.add(p.times_us[i])
                        prev_type = p.rows[i]["type"]

        g0 = [*sorted(ts_set), obs_end]
        w, ho, te, nd = self._wait_set, self._hold_set, self._test_set, self._not_deliv
        p_idx, c_idx = -1, [-1] * len(kids_all)
        tot = _Totals()
        pts: list[int] = []
        ivs: list[_Interval] = []
        prefix: list[_Totals] = []

        for lo, hi in pairwise(g0):
            if hi <= lo:
                continue
            while p_idx + 1 < h_n and h.times_us[p_idx + 1] <= lo:
                p_idx += 1
            r = h.rows[p_idx] if p_idx >= 0 else None

            open_kids: list[dict] = []
            deliv_kids: list[dict] = []
            if r is not None and kids_all:
                for ci, (k, kn) in enumerate(kids_all):
                    idx = c_idx[ci]
                    while idx + 1 < kn and k.times_us[idx + 1] <= lo:
                        idx += 1
                    c_idx[ci] = idx
                    if idx >= 0 and (kr := k.rows[idx])["parent"] == h.id and not self._is_counted_row(kr, r):
                        if not is_closed(kr):
                            open_kids.append(kr)
                        elif is_delivered_rev(kr, nd):
                            deliv_kids.append(kr)

            is_cnt = r is not None and self._is_counted_row(r, self._parent_row(r, lo, before=False))
            d_ob = d_nb = d_rb = d_eb = d_ub = d_op = d_np = d_up = 0
            active_b: frozenset[BuilderActor] = frozenset()
            pb_emails: frozenset[str] = frozenset()
            pp_emails: frozenset[str] = frozenset()
            b_actors: set[BuilderActor] = set()
            has_work = is_our_b = prot_accum = False
            prot_emails: set[str] | None = None

            if r is not None and is_building_state(r, w, ho, te):
                build_kids = [kr for kr in open_kids if is_building_state(kr, w, ho, te)]
                if (not open_kids and not deliv_kids) or build_kids:
                    has_work = True
                    emails_b = self._assigned_emails(build_kids) if open_kids else self._assigned_emails([r])
                    b_actors = self._builder_actors(emails_b)
                    if "ours" in b_actors:
                        d_ob, is_our_b = 1, True
                        pb_emails = frozenset(a for a in emails_b if a in self.emails)
                    d_nb = int(bool(b_actors & {"other_roster", "external"}))
                    d_rb = int("other_roster" in b_actors)
                    d_eb = int("external" in b_actors)
                    if not b_actors:
                        d_ub = 1
                    else:
                        active_b = frozenset(b_actors)
                elif prot_kids := [kr for kr in open_kids if is_protected(kr, w, ho, te)]:
                    prot_emails = self._assigned_emails(prot_kids)
            elif (
                r is not None
                and is_protected(r, w, ho, te)
                and not (
                    r["category"] == "Proposed"
                    and not is_test(r, te)
                    and not any(is_active(kr) or is_test(kr, te) for kr in open_kids)
                )
            ):
                qual = [kr for kr in open_kids if is_protected(kr, w, ho, te) or is_active(kr)]
                prot_emails = self._assigned_emails(qual) if qual else self._assigned_emails([r])

            if prot_emails is not None:
                has_work = prot_accum = True
                p_actors = self._builder_actors(prot_emails)
                if "ours" in p_actors:
                    d_op = 1
                    pp_emails = frozenset(a for a in prot_emails if a in self.emails)
                d_np = int(bool(p_actors & {"other_roster", "external"}))
                d_up = int(not p_actors)

            rates = _Rates(d_ob, d_nb, d_rb, d_eb, d_ub, d_op, d_np, d_up)
            segs: list[tuple[int, int]] = [(lo, hi)]
            # Branch-2 crossing split: when no build time exists yet, protected-only ownership
            # (`our_prot >= non_ours_prot + unassigned_prot`) can flip sign mid-interval at t_cross.
            if prot_accum and tot.total_build_us == 0:
                if d_op == 1 and d_np == 0 and d_up == 0:
                    deficit = (tot.non_ours_prot_us + tot.unassigned_prot_us) - tot.our_prot_us
                    if deficit > 1 and lo + deficit - 1 < hi:
                        segs = [(lo, lo + deficit - 1), (lo + deficit - 1, hi)]
                elif d_op == 0 and (d_np == 1 or d_up == 1):
                    surplus = tot.our_prot_us - (tot.non_ours_prot_us + tot.unassigned_prot_us)
                    if 0 < surplus < hi - lo:
                        segs = [(lo, lo + surplus), (lo + surplus, hi)]

            is_cl = r is None or is_closed(r)
            is_t = r is not None and is_test(r, te)
            is_w = r is not None and is_waiting(r, w)
            is_h = r is not None and is_held(r, ho)
            it_path, st_name = (r["iteration"], r["state"]) if r is not None else (None, "")
            for s_lo, s_hi in segs:
                # Probe 1 us into the constant-rate sub-interval so the tick's own rate is reflected.
                ours = self._ours_tick(r, open_kids, deliv_kids, b_actors, tot.add(1, rates, active_b))
                pts.append(s_lo)
                prefix.append(tot)
                ivs.append(
                    _Interval(
                        lo=s_lo,
                        hi=s_hi,
                        rates=rates,
                        active_builders=active_b,
                        person_b_emails=pb_emails,
                        person_p_emails=pp_emails,
                        ours=ours,
                        has_work=has_work,
                        is_our_builder=is_our_b,
                        is_test=is_t,
                        is_waiting=is_w,
                        is_held=is_h,
                        is_closed=is_cl,
                        is_counted=is_cnt,
                        iteration=it_path,
                        state=st_name,
                    )
                )
                tot = tot.add(s_hi - s_lo, rates, active_b)

        pts.append(obs_end)
        prefix.append(tot)
        self._grids[h.id] = _ItemGrid(tuple(pts), tuple(ivs), tuple(prefix))
        return self._grids[h.id]

    def totals(self, h: History, t_us: int) -> _Totals:
        return self.grid(h).totals(t_us)

    def ours_open(self, h: History, boundary_us: int) -> bool:
        return self.grid(h).ours_at_tick(boundary_us - 1)

    def _branch3_emails(self, h: History, ev: Event) -> set[str]:
        rev, ev_us, ev_row = ev
        non_cut_kids = [kr for _, kr in self.kids_before(h, ev_us) if not is_cut(kr, self._not_deliv)]
        if child_emails := self._assigned_emails(non_cut_kids):
            return child_emails
        if ev_email := _norm_email(ev_row["assigned"]):
            return {ev_email}
        prev_row = _prev_parent_row(h, rev)
        return {pa} if prev_row is not None and (pa := _norm_email(prev_row["assigned"])) else set()

    def owned_delivered(self, h: History) -> bool:
        ev = h.first_delivered_event(self.obs_end)
        if ev is None:
            return False
        res = builder_owned_at_totals(self.totals(h, ev.t_eff))
        return res if res is not None else any(a in self.emails for a in self._branch3_emails(h, ev))

    def closed_in(self, h: History, path: str) -> bool:
        ev = h.first_delivered_event(self.obs_end)
        return ev is not None and ev.row["iteration"] == path and self.is_counted_at_event(h, ev)

    def build_start(self, h: History, ev: Event) -> int | None:
        if self.totals(h, ev.t_eff).our_build_us == 0:
            return None
        return next((iv.lo for iv in self.grid(h).ivs if iv.lo < ev.t_eff and iv.is_our_builder), None)

    def handoff(self, h: History, ev: Event, bs: int) -> int:
        return next((iv.lo for iv in self.grid(h).ivs if bs <= iv.lo < ev.t_eff and iv.is_test), ev.t_eff)

    def build_us(self, h: History) -> int | None:
        ev = h.first_delivered_event(self.obs_end)
        if ev is None or (bs := self.build_start(h, ev)) is None:
            return None
        ho = self.handoff(h, ev, bs)
        return sum(
            min(iv.hi, ho) - max(iv.lo, bs)
            for iv in self.grid(h).ivs
            if iv.lo < ho and iv.hi > bs and iv.is_our_builder
        )

    def first_ours_owned_active(self, h: History, ev: Event) -> int | None:
        return next((iv.lo for iv in self.grid(h).ivs if iv.lo < ev.t_eff and iv.ours and iv.has_work), None)

    def _reopen_times(self, h: History, before_us: int | None = None) -> list[int]:
        ev = h.first_delivered_event(self.obs_end)
        limit = min(before_us, self.obs_end) if before_us is not None else self.obs_end
        if ev is None or ev.t_eff >= limit:
            return []
        reopens: list[int] = []
        prev_closed = past_ev = False
        for rev, t_eff, row in h.visible_events(limit):
            if rev == ev.rev:
                past_ev = prev_closed = True
                continue
            if not past_ev:
                continue
            cur_closed = is_closed(row)
            if prev_closed and not cur_closed:
                reopens.append(t_eff)
            prev_closed = cur_closed
        return reopens

    def _reopen_floor(self, h: History, boundary_us: int) -> int | None:
        return reopens[-1] if (reopens := self._reopen_times(h, boundary_us)) else None

    def episode_start(self, h: History, boundary_us: int) -> tuple[int, int | None] | None:
        """Return (ep_lo, active_start) for an open item with ours_open(h, boundary_us), else None."""
        if not self.ours_open(h, boundary_us):
            return None
        g = self.grid(h)
        k = bisect_right(g.pts, boundary_us - 1) - 1
        reopen_floor = self._reopen_floor(h, boundary_us)
        ep_lo = g.ivs[k].lo
        while k >= 0 and g.ivs[k].ours:
            ep_lo = g.ivs[k].lo
            if reopen_floor is not None and ep_lo <= reopen_floor:
                ep_lo = reopen_floor
                break
            k -= 1
        active_start = next(
            (max(iv.lo, ep_lo) for iv in g.span_ivs(ep_lo, boundary_us) if iv.has_work),
            None,
        )
        return ep_lo, active_start

    def instants(self, sprint: dict) -> tuple[int, int, int]:
        start, end = date.fromisoformat(sprint["start"]), date.fromisoformat(sprint["end"])
        return to_us(day_start(start, self.tz)), to_us(day_end(start, self.tz)), to_us(day_end(end, self.tz))

    def late_cutoff(self, sprint: dict) -> int:
        """Exclusive local-day boundary (UTC microseconds) after which a delivery is Late."""
        end = date.fromisoformat(sprint["end"])
        return to_us(day_end(_add_workdays(end, self.late_grace_days), self.tz))

    def local_us(self, t_us: int) -> date:
        return from_us(t_us).astimezone(self.tz).date()

    def team_cycle_days(self, h: History) -> int | None:
        ev = h.first_delivered_event(self.obs_end)
        if ev is None or (s := self.first_ours_owned_active(h, ev)) is None or s > ev[1]:
            return None
        return (self.local_us(ev[1]) - self.local_us(s)).days + 1

    def lifetime_first_active_us(self, h: History) -> int | None:
        return next((t_eff for _, t_eff, row in h.visible_events(self.obs_end) if is_active(row)), None)

    def lifetime_cycle_days(self, h: History) -> int | None:
        ev, fa = h.first_delivered_event(self.obs_end), self.lifetime_first_active_us(h)
        if ev is None or fa is None or fa > ev[1]:
            return None
        return (self.local_us(ev[1]) - self.local_us(fa)).days + 1

    def lifetime_waiting_share(self, ids: list[int]) -> float | None:
        waited = total = 0
        for i in ids:
            h = self.hist[i]
            ev, fa = h.first_delivered_event(self.obs_end), self.lifetime_first_active_us(h)
            if ev is None or fa is None or fa >= ev[1]:
                continue
            ev_us = ev[1]
            total += ev_us - fa
            evs = h.visible_events(self.obs_end)
            for idx, (_, t_eff, row) in enumerate(evs):
                if t_eff >= ev_us:
                    break
                nxt = evs[idx + 1][1] if idx + 1 < len(evs) else ev_us
                lo, hi = max(t_eff, fa), min(nxt, ev_us)
                if hi > lo and is_waiting(row, self._wait_set):
                    waited += hi - lo
        return waited / total if total else None

    def was_tested(self, h: History) -> bool:
        ev = h.first_delivered_event(self.obs_end)
        if ev is None or (s := self.first_ours_owned_active(h, ev)) is None:
            return False
        return any(s <= iv.lo < ev[1] and iv.is_test for iv in self.grid(h).ivs)

    def returned(self, h: History) -> bool:
        ev = h.first_delivered_event(self.obs_end)
        if ev is None:
            return False
        ev_rev, ev_us, _ = ev
        if any(e_rev > ev_rev and not is_closed(e_row) for e_rev, _, e_row in h.visible_events(self.obs_end)):
            return True
        if (s := self.first_ours_owned_active(h, ev)) is None:
            return False
        g, te_start = self.grid(h), None
        for iv in g.ivs:
            if iv.lo >= ev_us:
                break
            if iv.is_test:
                te_start = iv.lo if te_start is None else te_start
            elif te_start is not None:
                if iv.is_closed:
                    te_start = None
                elif not (iv.is_waiting or iv.is_held):
                    if te_start >= s:
                        lb = g.totals(te_start).last_builder
                        if ("ours" in lb) if lb else g.ours_at_tick(te_start - 1):
                            return True
                    te_start = None
        return False

    def flow_parts(self, h: History) -> tuple[int, int, int, set[str], bool] | None:
        ev = h.first_delivered_event(self.obs_end)
        if ev is None or (s := self.first_ours_owned_active(h, ev)) is None or ev[1] <= s:
            return None
        ev_us = ev[1]
        b_us = self.build_us(h) or 0
        w_us, seen_states, saw_blocked = 0, set(), False
        for iv in self.grid(h).ivs:
            if iv.lo >= ev_us:
                break
            if iv.lo >= s and iv.ours and iv.is_waiting:
                w_us += min(iv.hi, ev_us) - iv.lo
                if iv.state in self._wait_set:
                    seen_states.add(iv.state)
                else:
                    saw_blocked = True
        return b_us, w_us, (ev_us - s) - b_us - w_us, seen_states, saw_blocked

    def _team_overlap(self, sprint: dict) -> bool:
        s_start, s_end = date.fromisoformat(sprint["start"]), date.fromisoformat(sprint["end"])
        return any(
            p.team.lower() == self.team.lower()
            and (p.joined is None or p.joined <= s_end)
            and (p.left is None or p.left > s_start)
            for p in self.people
        )

    def sprints(self, *, today: date | None = None, warnings_out: list[str] | None = None) -> list[dict]:
        cfg_root = iteration_root_of(self.cfg, self.team)
        if cfg_root is not None:
            norm_root = cfg_root.strip().strip("\\")
            matched = [
                dict(s)
                for p, s in self.sprint_at.items()
                if matches_iteration_root(p, norm_root, self.root_of(p))
            ]
            if not matched and warnings_out is not None:
                msg = (
                    f"team {self.team} iteration_root '{cfg_root}' matched no valid sprints in the "
                    'board cache; check "iteration_root" in config.json'
                )
                if msg not in warnings_out:
                    warnings_out.append(msg)
            elif warnings_out is not None:
                for a, b in pairwise(sorted(matched, key=lambda s: (s["start"], s["end"], s["path"]))):
                    if a["start"] <= b["end"] and b["start"] <= a["end"]:
                        msg = (
                            f"team {self.team} iteration_root '{cfg_root}' contains overlapping "
                            f"sprints ({a['name']} and {b['name']})"
                        )
                        if msg not in warnings_out:
                            warnings_out.append(msg)
                        break
        else:
            active_us: dict[str, int] = {}
            owned_items: dict[str, set[int]] = {}
            display_root: dict[str, str] = {}
            seen_sprints: set[str] = set()
            for h in self.hist.values():
                for iv in self.grid(h).ivs:
                    if iv.is_counted and iv.ours and iv.iteration in self.sprint_at:
                        root = self.root_of(iv.iteration)
                        rkey = root.lower()
                        display_root.setdefault(rkey, root)
                        owned_items.setdefault(rkey, set()).add(h.id)
                        seen_sprints.add(iv.iteration)
                        if iv.has_work:
                            active_us[rkey] = active_us.get(rkey, 0) + (iv.hi - iv.lo)
                ev = h.first_delivered_event(self.obs_end)
                if (
                    ev is not None
                    and ev.row["iteration"] in self.sprint_at
                    and self.is_counted_at_event(h, ev)
                    and self.owned_delivered(h)
                ):
                    root = self.root_of(ev.row["iteration"])
                    rkey = root.lower()
                    display_root.setdefault(rkey, root)
                    owned_items.setdefault(rkey, set()).add(h.id)
                    seen_sprints.add(ev.row["iteration"])
            cands = {
                r for r in set(active_us) | set(owned_items) if active_us.get(r, 0) > 0 or owned_items.get(r)
            }
            if not cands:
                return []
            team_rkey = min(cands, key=lambda r: (-active_us.get(r, 0), -len(owned_items.get(r, ())), r))
            team_root = display_root[team_rkey]
            matched = [dict(s) for p, s in self.sprint_at.items() if self.root_of(p).lower() == team_rkey]
            if any(
                a["start"] <= b["end"] and b["start"] <= a["end"]
                for a, b in pairwise(sorted(matched, key=lambda s: (s["start"], s["end"], s["path"])))
            ):
                # Under an inferred root, drop overlapping sprints with zero observed team activity
                # so sibling sub-team tracks are not pulled in, and advise pinning iteration_root.
                if warnings_out is not None:
                    msg = (
                        f"team {self.team} inferred iteration_root '{team_root}' contains overlapping "
                        f'sprints; set "iteration_root" for {self.team} in config.json to pin its sprint track'
                    )
                    if msg not in warnings_out:
                        warnings_out.append(msg)
                overlapped = {
                    s["path"]
                    for s in matched
                    if any(
                        o["path"] != s["path"] and s["start"] <= o["end"] and o["start"] <= s["end"]
                        for o in matched
                    )
                }
                matched = [s for s in matched if s["path"] in seen_sprints or s["path"] not in overlapped]
        return sorted(
            (
                s
                for s in matched
                if self._team_overlap(s) and (today is None or date.fromisoformat(s["start"]) <= today)
            ),
            key=_key,
        )

    def _on_s_and_ours_witness(self, h: History, path: str, t0: int, upper: int) -> bool:
        if upper <= t0 or not (g := self.grid(h)).ivs:
            return False
        prev_iv = g.interval_at_tick(t0 - 1)
        prev = prev_iv is not None and prev_iv.iteration == path and prev_iv.is_counted and prev_iv.ours
        for iv in g.span_ivs(t0, upper):
            cur = iv.iteration == path and iv.is_counted and iv.ours
            if not prev and cur:
                return True
            prev = cur
        return False

    def figures(self, sprint: dict, until_us: int | None = None) -> dict[str, list[int]]:
        """Frozen-t0 planned, owned delivered, strict planned=delivered_planned+carry+handed_off+removed."""
        path = sprint["path"]
        s0, t0, t1 = self.instants(sprint)
        if until_us is not None:
            t0, t1 = min(t0, until_us), until_us
        late_cutoff = t1 if until_us is not None or self.late_grace_days == 0 else self.late_cutoff(sprint)
        f: dict[str, list[int]] = {
            k: []
            for k in (
                "planned",
                "delivered_planned",
                "added",
                "removed",
                "handed_off",
                "delivered",
                "late",
                "reopened",
                "carry",
            )
        }
        for i in sorted(self.hist):
            h = self.hist[i]
            ev = h.first_delivered_event(self.obs_end)
            ev_us = ev[1] if ev is not None else None
            is_deliv = ev is not None and self.closed_in(h, path) and self.owned_delivered(h)

            row0, row_s0 = h.state_before(t0, self.obs_end), h.state_before(s0, self.obs_end)
            open0 = (
                self.is_counted_at(h, t0)
                and row0 is not None
                and row0["iteration"] == path
                and not is_closed(row0)
                and not (ev_us is not None and ev_us < t0)
                and self.ours_open(h, t0)
            )
            day1_pre = (
                is_deliv
                and ev_us is not None
                and s0 <= ev_us < t0
                and self.is_counted_at(h, s0)
                and row_s0 is not None
                and row_s0["iteration"] == path
                and not is_closed(row_s0)
                and self.ours_open(h, s0)
            )
            is_planned = open0 or day1_pre

            row1 = h.state_before(t1, self.obs_end)
            later = self.sprint_at.get(row1["iteration"]) if row1 else None
            elig_later = (
                later is not None
                and later["start"] > sprint["start"]
                and self.same_iteration_root(later, sprint)
            )
            still_open_ours = (
                row1 is not None
                and not is_closed(row1)
                and self.is_counted_at(h, t1)
                and (row1["iteration"] == path or elig_later)
                and self.ours_open(h, t1)
            )

            if is_deliv:
                f["delivered"].append(i)
                if ev_us is not None and ev_us >= late_cutoff:
                    f["late"].append(i)
            if is_planned:
                f["planned"].append(i)
                handed = (
                    ev is not None
                    and ev_us is not None
                    and s0 <= ev_us < t1
                    and self.is_counted_at_event(h, ev)
                    and not self.owned_delivered(h)
                ) or (
                    row1 is not None
                    and not is_closed(row1)
                    and not self.ours_open(h, t1)
                    and self.is_counted_at(h, t1)
                    and row1["iteration"] in self.sprint_at
                    and self._recipient(h, t1, delivered=False)[0] in ("other_roster", "external")
                )
                bucket = (
                    "delivered_planned"
                    if is_deliv
                    else ("carry" if still_open_ours else ("handed_off" if handed else "removed"))
                )
                f[bucket].append(i)
            else:
                witness_upper = min(t1, ev_us) if ev_us is not None else t1
                if self._on_s_and_ours_witness(h, path, t0, witness_upper) and (
                    (is_deliv and ev_us is not None and ev_us >= t0)
                    or ((ev_us is None or ev_us >= t1) and still_open_ours)
                ):
                    f["added"].append(i)

            for t_eff in self._reopen_times(h, t1):
                if t_eff >= s0:
                    iv = self.grid(h).interval_at_tick(t_eff)
                    if iv is not None and iv.is_counted and (iv.ours or self.owned_delivered(h)):
                        f["reopened"].append(i)
                        break
        return f

    def _last_internal_emails(self, h: History, boundary_us: int, *, protected: bool) -> list[str]:
        g = self.grid(h)
        if not g.ivs:
            return []
        j = min(len(g.ivs) - 1, bisect_left(g.pts, boundary_us) - 1)
        while j >= 0:
            emails = g.ivs[j].person_p_emails if protected else g.ivs[j].person_b_emails
            if emails:
                return sorted(emails)
            j -= 1
        return []

    def _responsible_ranked(self, h: History, boundary_us: int) -> list[str]:
        if not self.ours_open(h, boundary_us):
            return []
        r = h.state_before(boundary_us, self.obs_end)
        if r is None or is_closed(r):
            return []
        w, ho, te = self._wait_set, self._hold_set, self._test_set
        open_kb = [(k, kr) for k, kr in self.kids_before(h, boundary_us) if not is_closed(kr)]

        def from_kids(subset: list[tuple[History, dict]]) -> list[str]:
            ranked = sorted(
                (
                    (k.last_semantic_change_us(boundary_us, self.obs_end) or 0, -k.id, self.names[a])
                    for k, kr in subset
                    if (a := _norm_email(kr["assigned"])) in self.names
                ),
                reverse=True,
            )
            return list(dict.fromkeys(nm for _, _, nm in ranked))

        def from_emails(emails: list[str]) -> list[str]:
            return sorted({self.names[a] for a in emails if a in self.names})

        kids_only_prot = (
            is_building_state(r, w, ho, te)
            and bool(open_kb)
            and not any(is_building_state(kr, w, ho, te) for _, kr in open_kb)
            and any(is_protected(kr, w, ho, te) for _, kr in open_kb)
        )
        if is_protected(r, w, ho, te) or kids_only_prot:
            if lb := from_emails(self._last_internal_emails(h, boundary_us, protected=False)):
                return lb
            backlog_prot = (
                is_protected(r, w, ho, te)
                and r["category"] == "Proposed"
                and not is_test(r, te)
                and not any(is_active(kr) or is_test(kr, te) for _, kr in open_kb)
            )
            prot_kids = (
                open_kb
                if backlog_prot
                else [(k, kr) for k, kr in open_kb if is_protected(kr, w, ho, te) or is_active(kr)]
            )
            if cur := from_kids(prot_kids):
                return cur
            if (not prot_kids or backlog_prot) and (ra := _norm_email(r["assigned"])) in self.names:
                return [self.names[ra]]
            return from_emails(self._last_internal_emails(h, boundary_us, protected=True))

        build_kids = [(k, kr) for k, kr in open_kb if is_building_state(kr, w, ho, te)]
        if cur := from_kids(build_kids or open_kb):
            return cur
        if (ra := _norm_email(r["assigned"])) in self.names:
            return [self.names[ra]]
        return from_emails(self._last_internal_emails(h, boundary_us, protected=False)) or from_emails(
            self._last_internal_emails(h, boundary_us, protected=True)
        )

    def responsible_now_people(self, h: History, boundary_us: int) -> set[str]:
        return set(self._responsible_ranked(h, boundary_us))

    def owner(self, h: History, boundary_us: int) -> str:
        if ranked := self._responsible_ranked(h, boundary_us):
            return ranked[0]
        for prot in (False, True):
            if names := sorted(
                self.names[a]
                for a in self._last_internal_emails(h, boundary_us, protected=prot)
                if a in self.names
            ):
                return names[0]
        if (ev := h.first_delivered_event(self.obs_end)) is not None and (
            names := sorted(self.names[a] for a in self._branch3_emails(h, ev) if a in self.names)
        ):
            return names[0]
        return "Unassigned"

    def is_wip_building(self, h: History, boundary_us: int) -> bool:
        """Strictly active building work owned by us (never QA/waiting/hold/post-task Stories)."""
        r = h.state_before(boundary_us, self.obs_end)
        w, ho, te = self._wait_set, self._hold_set, self._test_set
        if not self.ours_open(h, boundary_us) or r is None or not is_building_state(r, w, ho, te):
            return False
        if self.count != "tasks":
            kb = self.kids_before(h, boundary_us)
            open_k = [kr for _, kr in kb if not is_closed(kr)]
            deliv_k = [kr for _, kr in kb if is_delivered_rev(kr, self._not_deliv)]
            return (not open_k and not deliv_k) or any(is_building_state(kr, w, ho, te) for kr in open_k)
        return True

    def contributed_delivery(self, p_emails: set[str], h: History) -> bool:
        ev = h.first_delivered_event(self.obs_end)
        if ev is None:
            return False
        tot = self.totals(h, ev[1])
        if tot.total_build_us > 0:
            return self.grid(h).person_us(p_emails, None, ev[1], protected=False) > 0
        if tot.total_prot_us > 0:
            return self.grid(h).person_us(p_emails, None, ev[1], protected=True) > 0
        return bool(self._branch3_emails(h, ev) & p_emails)

    def participated_in_sprint(
        self, person: Person, h: History, s0: int, upper_us: int, delivered_ids: set[int]
    ) -> bool:
        p_emails = {e.lower() for e in person.emails if e}
        if h.id in delivered_ids and self.contributed_delivery(p_emails, h):
            return True
        if self.is_counted_at(h, upper_us) and person.name in self.responsible_now_people(h, upper_us):
            return True
        return any(
            iv.is_counted
            and (
                (iv.person_b_emails and not iv.person_b_emails.isdisjoint(p_emails))
                or (iv.person_p_emails and not iv.person_p_emails.isdisjoint(p_emails))
            )
            for iv in self.grid(h).span_ivs(s0, upper_us)
        )

    def held_days(self, h: History, sprint: dict) -> int:
        start, end = date.fromisoformat(sprint["start"]), date.fromisoformat(sprint["end"])
        s0, _, t1 = self.instants(sprint)
        upper = min(t1, self.obs_end)
        spans = [
            (max(iv.lo, s0), min(iv.hi, upper))
            for iv in self.grid(h).ivs
            if iv.is_held and iv.ours and iv.lo < upper and iv.hi > s0
        ]
        if not spans:
            return 0
        count, d = 0, start
        while d <= end:
            if d.weekday() < 5:
                lo, hi = to_us(day_start(d, self.tz)), to_us(day_end(d, self.tz))
                if any(a < hi and b > lo for a, b in spans):
                    count += 1
            d += timedelta(days=1)
        return count

    def open_age(self, h: History, boundary_us: int, end_date: date) -> int | None:
        ep = self.episode_start(h, boundary_us)
        return (end_date - self.local_us(ep[1])).days + 1 if ep is not None and ep[1] is not None else None

    def _state_run_since(self, h: History, boundary_us: int, pred: Callable[[dict], bool]) -> date | None:
        ep = self.episode_start(h, boundary_us)
        if ep is None:
            return None
        start_us = None
        for _, t_eff, row in reversed(h.visible_events(min(boundary_us, self.obs_end))):
            if not pred(row):
                break
            start_us = t_eff
        return self.local_us(max(start_us, ep[0])) if start_us is not None else None

    def since(self, h: History, boundary_us: int, *, waiting: bool) -> date | None:
        if waiting:
            return self._state_run_since(h, boundary_us, lambda row: is_waiting(row, self._wait_set))
        ep = self.episode_start(h, boundary_us)
        if ep is None:
            return None
        stamps = [
            ts
            for x in [h, *(k for k, _ in self.kids_before(h, boundary_us))]
            if (ts := x.last_semantic_change_us(boundary_us, self.obs_end)) is not None
        ]
        return self.local_us(max(max(stamps), ep[0])) if stamps else None

    def hold_since(self, h: History, boundary_us: int) -> date | None:
        return self._state_run_since(h, boundary_us, lambda row: row["state"] in self._hold_set)

    def parent_title(self, h: History, t1_us: int, *, delivered: bool = False) -> str:
        ev = h.first_delivered_event(self.obs_end) if delivered else None
        parent = (
            ev.row["parent"] if ev is not None else (h.state_before(t1_us, self.obs_end) or {}).get("parent")
        )
        if parent is None:
            return "Other"
        title = self.data.get("parents", {}).get(str(parent))
        if title is None and parent in self.hist:
            title = self.hist[parent].title
        return title or f"Parent {parent}"

    def members(
        self,
        sprints: list[dict],
        sprint: dict,
        days_off: dict[str, dict[date, float]],
    ) -> list[dict]:
        start, end = date.fromisoformat(sprint["start"]), date.fromisoformat(sprint["end"])
        found = []
        for p in sorted(self.people, key=lambda p: p.name):
            days = _working_days(p, start, end) if p.team.lower() == self.team.lower() else []
            if days:
                off = sum(days_off.get(p.name, {}).get(d, 0.0) for d in days)
                found.append(
                    {
                        "person": p,
                        "nominal": len(days) * p.allocation,
                        "available": (len(days) - off) * p.allocation,
                        "onboarding": is_onboarding(p, sprints, sprint, self.cfg.onboarding_sprints),
                    }
                )
        return found

    def window_available(self, group: list[dict], days_off: dict[str, dict[date, float]]) -> float:
        total = 0.0
        for p in self.people:
            if p.team.lower() != self.team.lower():
                continue
            days = {
                d
                for s in group
                for d in _working_days(p, date.fromisoformat(s["start"]), date.fromisoformat(s["end"]))
            }
            if days:
                total += (len(days) - sum(days_off.get(p.name, {}).get(d, 0.0) for d in days)) * p.allocation
        return total

    def person(self, m: dict, f: dict, sprint: dict) -> dict:
        p, (s0, _, t1) = m["person"], self.instants(sprint)
        end, p_emails, deliv_set = (
            date.fromisoformat(sprint["end"]),
            {e.lower() for e in p.emails if e},
            set(f["delivered"]),
        )
        delivered = [i for i in f["delivered"] if self.contributed_delivery(p_emails, self.hist[i])]
        in_progress, ages, items = [], [], []
        for i in sorted(self.hist):
            h = self.hist[i]
            if self.participated_in_sprint(p, h, s0, t1, deliv_set):
                items.append(i)
            if (
                i not in deliv_set
                and self.is_counted_at(h, t1)
                and p.name in self.responsible_now_people(h, t1)
            ):
                if self.is_wip_building(h, t1):
                    in_progress.append(i)
                if (age := self.open_age(h, t1, end)) is not None:
                    ages.append((age, -i))
        oldest = max(ages, default=None)
        return {
            "name": p.name,
            "available": m["available"],
            "nominal": m["nominal"],
            "delivered": delivered,
            "in_progress": in_progress,
            "oldest": [-oldest[1], oldest[0]] if oldest else None,
            "median": percentile(
                [c for c in (self.team_cycle_days(self.hist[i]) for i in delivered) if c is not None], 0.5
            ),
            "items": items,
            "held": [[i, d] for i in items if (d := self.held_days(self.hist[i], sprint)) > 0],
            "onboarding": m["onboarding"],
            "no_assignment": not bool(items),
        }

    def rest(self, members: list[dict], sprint: dict) -> dict | None:
        """Delivered items at team's level under members' time-weighted main areas that are not ours."""
        _, _, t1 = self.instants(sprint)
        limit, w, ho, te = min(t1, self.obs_end), self._wait_set, self._hold_set, self._test_set
        areas: set[str] = set()
        for m in members:
            p_emails = {e.lower() for e in m["person"].emails if e}
            area_us: dict[str, int] = {}
            for h in self.hist.values():
                evs = h.visible_events(limit)
                for idx, (_, t_eff, row) in enumerate(evs):
                    dt = (evs[idx + 1][1] if idx + 1 < len(evs) else limit) - t_eff
                    if (
                        dt > 0
                        and not is_closed(row)
                        and (is_building_state(row, w, ho, te) or is_protected(row, w, ho, te))
                        and _norm_email(row["assigned"]) in p_emails
                        and (area := row.get("area") or "")
                    ):
                        area_us[area] = area_us.get(area, 0) + dt
            if area_us:
                areas.add(min(area_us.items(), key=lambda kv: (-kv[1], kv[0]))[0])
        ids = [
            i
            for i in sorted(self.hist)
            if (ev := self.hist[i].first_delivered_event(self.obs_end)) is not None
            and ev[2]["iteration"] == sprint["path"]
            and ev[2].get("area") in areas
            and self.is_counted_at_event(self.hist[i], ev)
            and not self.owned_delivered(self.hist[i])
        ]
        if not ids:
            return None
        cycles = [c for c in (self.lifetime_cycle_days(self.hist[i]) for i in ids) if c is not None]

        def workers(h: History) -> set[str]:
            ev = h.first_delivered_event(self.obs_end)
            if ev is None:
                return set()
            found = {
                a
                for k, _ in self.kids_before(h, ev[1])
                for _, _t, row in k.visible_events(ev[1])
                if is_active(row) and (a := _norm_email(row["assigned"]))
            }
            if not found:
                found = {
                    a
                    for _, _t, row in h.visible_events(ev[1])
                    if is_active(row) and (a := _norm_email(row["assigned"]))
                }
            if not found and (a := _norm_email(ev[2]["assigned"])):
                found.add(a)
            return found

        return {
            "assignees": len({a for i in ids for a in workers(self.hist[i])}),
            "delivered": len(ids),
            "median": percentile(cycles, 0.5),
            "p85": percentile(cycles, P85),
            "waiting_share": self.lifetime_waiting_share(ids),
        }

    def _recipient(self, h: History, at_us: int, *, delivered: bool) -> tuple[Actor, str | None]:
        if delivered:
            ev = h.first_delivered_event(self.obs_end)
            if ev is None:
                return "unassigned", None
            if winners := [o for o in self._other_teams if self.peer(o).owned_delivered(h)]:
                counted = [o for o in winners if self.peer(o).is_counted_at_event(h, ev)]
                return "other_roster", (counted or winners)[0]
            tot = self.totals(h, ev.t_eff)
            if tot.ext_build_us > 0:
                return "external", None
            for a in sorted(self._branch3_emails(h, ev)):
                if (cls := self.actor_class(a)) in ("other_roster", "external"):
                    return cls, self.email_to_team.get(a) if cls == "other_roster" else None
            return ("external", None) if tot.non_ours_prot_us > 0 else ("unassigned", None)

        if winners := [o for o in self._other_teams if self.peer(o).ours_open(h, at_us)]:
            counted = [o for o in winners if self.peer(o).is_counted_at(h, at_us)]
            return "other_roster", (counted or winners)[0]
        tot = self.totals(h, at_us)
        if (r := h.state_before(at_us, self.obs_end)) is not None:
            w, ho, te = self._wait_set, self._hold_set, self._test_set
            open_kids = [kr for _, kr in self.kids_before(h, at_us) if not is_closed(kr)]
            in_prot = is_protected(r, w, ho, te) or (
                is_building_state(r, w, ho, te)
                and any(is_protected(kr, w, ho, te) for kr in open_kids)
                and not any(is_building_state(kr, w, ho, te) for kr in open_kids)
            )
            if in_prot and tot.ext_build_us > 0:
                return "external", None
            for kr in [*open_kids, r]:
                if (a := _norm_email(kr["assigned"])) and (cls := self.actor_class(a)) in (
                    "other_roster",
                    "external",
                ):
                    return cls, self.email_to_team.get(a) if cls == "other_roster" else None
        return ("external", None) if tot.ext_build_us > 0 else ("unassigned", None)

    def _state_label(self, row: dict, *, active_fallback: bool = False) -> str:
        raw = row["state"] or ""
        low = raw.lower()
        named = raw in self._wait_set or raw in self._hold_set or raw in self._test_set
        blocked = not named and "blocked" in norm_tags(row)
        leaked = any(e in low for e in self.all_roster_emails) or any(
            p.name and re.search(rf"(?<!\w){re.escape(p.name.lower())}(?!\w)", low) for p in self.people
        )
        if leaked or not raw.strip():
            safe = "an active state" if active_fallback and not (named or blocked) else "a protected state"
        else:
            safe = raw
        return f"{safe} (Blocked)" if blocked else safe

    def _trailing_our_prot_us(self, h: History, boundary_us: int) -> int:
        g = self.grid(h)
        if not g.ivs or boundary_us <= g.pts[0] or boundary_us > g.pts[-1]:
            return 0
        # Probe boundary_us - 1 to capture the last positive-duration interval even with same-timestamp revisions.
        idx = bisect_right(g.pts, boundary_us - 1) - 1
        if g.ivs[idx].is_closed or not g.ivs[idx].person_p_emails:
            return 0
        start = g.ivs[idx].lo
        for j in range(idx - 1, -1, -1):
            if g.ivs[j].is_closed or not g.ivs[j].person_p_emails:
                break
            start = g.ivs[j].lo
        return boundary_us - start

    def _protected_source_and_phrase(
        self, h: History, boundary_us: int
    ) -> tuple[Literal["parent", "child"], str]:
        if (r := h.state_before(boundary_us, self.obs_end)) is None:
            return "parent", "a protected state"
        w, ho, te = self._wait_set, self._hold_set, self._test_set
        open_kids = [kr for _, kr in self.kids_before(h, boundary_us) if not is_closed(kr)]
        if is_protected(r, w, ho, te):
            qual = [kr for kr in open_kids if is_protected(kr, w, ho, te) or is_active(kr)]
            if not qual:
                return "parent", self._state_label(r)
            labels = {
                self._state_label(kr, active_fallback=True)
                for kr in qual
                if _norm_email(kr["assigned"]) in self.emails
            }
            p_lbl = self._state_label(r)
            return (
                "child",
                f"{p_lbl} (child: {next(iter(labels))})" if len(labels) == 1 else f"{p_lbl} (child tasks)",
            )
        if is_building_state(r, w, ho, te):
            labels = {
                self._state_label(kr)
                for kr in open_kids
                if is_protected(kr, w, ho, te) and _norm_email(kr["assigned"]) in self.emails
            }
            return (
                "child",
                f"{next(iter(labels))} (child task)" if len(labels) == 1 else "a protected child state",
            )
        return "parent", "a protected state"

    def protected_takeover_text(self, h: History, boundary_us: int, ev: Event | None = None) -> str | None:
        if (
            self.totals(h, boundary_us).our_build_us != 0
            or (prot_us := self._trailing_our_prot_us(h, boundary_us)) < _DAY_US
            or any(
                self.peer(o).owned_delivered(h) if ev is not None else self.peer(o).ours_open(h, boundary_us)
                for o in self._other_teams
            )
        ):
            return None
        source, state_phrase = self._protected_source_and_phrase(h, boundary_us)
        if ev is None:
            return (
                f"#{h.id} has {_fmt_build_days(prot_us)} of continuous protected participation "
                f"(last observed state: {state_phrase}) with no building-state time attributed to "
                f"{self.team}; check whether the board state reflects actual work."
            )
        ev_email = _norm_email(ev.row["assigned"])
        if source == "parent":
            consistent = ev_email == "" or ev_email in self.emails
        else:
            # Use _prev_parent_row (not state_before) to detect reassignment on the closing rev even at identical timestamps.
            prev_rev = _prev_parent_row(h, ev.rev)
            prev_email = _norm_email(prev_rev["assigned"]) if prev_rev is not None else ""
            consistent = ev_email == "" or ev_email in self.emails or ev_email == prev_email
        if not consistent:
            return None
        return (
            f"#{h.id} was closed with no building-state time attributed to {self.team} "
            f"after {_fmt_build_days(prot_us)} of continuous protected participation "
            f"(last observed state: {state_phrase}); "
            f"delivery was not counted for {self.team}."
        )

    def has_proposed_active_kids(self, h: History, path: str, boundary_us: int) -> dict | None:
        if self.count == "tasks":
            return None
        row = h.state_before(boundary_us, self.obs_end)
        if (
            row is not None
            and row["iteration"] == path
            and self.is_counted_at(h, boundary_us)
            and row["category"] == "Proposed"
            and any(
                not is_closed(kr) and is_active(kr) and self.actor_class(kr["assigned"]) == "ours"
                for _, kr in self.kids_before(h, boundary_us)
            )
        ):
            return row
        return None

    def notices_for_sprint(self, sprint: dict, f: dict, open_credited: set[int]) -> list[dict]:
        """Non-actionable DM hygiene and handoff notices for a closed sprint."""
        s0, _, t1 = self.instants(sprint)
        path = sprint["path"]
        notices: list[dict] = []
        seen: set[tuple[str, int, str]] = set()

        def emit(kind: NoticeKind, item_id: int, text: str, other_teams: list[str] | None = None) -> None:
            if (key := (path, item_id, kind)) in seen:
                return
            seen.add(key)
            notices.append(_notice(kind, item_id, sprint, text, other_teams))

        def emit_handoff(
            item_id: int, h: History, probe_us: int, *, delivered: bool, ev: Event | None = None
        ) -> None:
            cls, rteam = self._recipient(h, probe_us, delivered=delivered)
            if cls == "other_roster":
                if rteam:
                    ot = self.peer(rteam)
                    counted = (
                        (ot.owned_delivered(h) and ev is not None and ot.is_counted_at_event(h, ev))
                        if delivered
                        else (ot.ours_open(h, probe_us) and ot.is_counted_at(h, probe_us))
                    )
                    suffix = f"(counted for {rteam})" if counted else f"({rteam} does not count this level)"
                    emit(
                        "roster_handoff",
                        item_id,
                        f"#{item_id} was handed over to team {rteam} {suffix}.",
                        [rteam],
                    )
                else:
                    emit(
                        "roster_handoff",
                        item_id,
                        f"#{item_id} was handed over to a roster member with no team in team.csv "
                        f"(not counted for {self.team}).",
                    )
            elif cls == "external":
                our_b_us = self.totals(h, probe_us).our_build_us
                built = f" ({self.team} built {_fmt_build_days(our_b_us)})" if our_b_us > 0 else ""
                emit(
                    "external_handoff_away",
                    item_id,
                    f"#{item_id} was handed off outside the roster{built} and is not counted for {self.team}.",
                )

        deliv_set, planned_set = set(f["delivered"]), set(f["planned"])
        for i in f["delivered"]:
            h = self.hist[i]
            if (ev := h.first_delivered_event(self.obs_end)) is None:
                continue
            tot = self.totals(h, ev.t_eff)
            if tot.our_build_us == 0:
                emit(
                    "no_build_state",
                    i,
                    f"#{i} was delivered without building-state time (build time unmeasured).",
                )
            if tot.ext_build_us > 0:
                reclaimed = ev.t_eff > s0 and not any(iv.ours for iv in self.grid(h).span_ivs(s0, ev.t_eff))
                msg = (
                    f"#{i} was closed outside {self.team}, but delivery credit returned to {self.team} "
                    "by build-time majority (external build time present)."
                    if reclaimed
                    else f"#{i} was delivered by {self.team} with external build time."
                )
                emit("external_handoff_ours", i, msg)
        for i in f["reopened"]:
            emit("reopened", i, f"#{i} was reopened.")

        for i in sorted(self.hist):
            h = self.hist[i]
            ev = h.first_delivered_event(self.obs_end)
            if i not in deliv_set:
                deliv_ev = (
                    ev
                    if ev is not None
                    and ev.t_eff >= s0
                    and ev.row["iteration"] == path
                    and self.is_counted_at_event(h, ev)
                    and not self.owned_delivered(h)
                    else None
                )
                if (
                    deliv_ev is not None
                    and (i in planned_set or self.totals(h, deliv_ev.t_eff).our_build_us > 0)
                    and (
                        i in planned_set
                        or (g := self.grid(h)).ours_at_tick(s0 - 1)
                        or any(iv.ours for iv in g.span_ivs(s0, deliv_ev.t_eff))
                    )
                ):
                    emit_handoff(i, h, deliv_ev.t_eff, delivered=True, ev=deliv_ev)
                elif not self.ours_open(h, t1) and (i in planned_set or self.totals(h, t1).our_build_us > 0):
                    g = self.grid(h)
                    prev_iv = g.interval_at_tick(s0 - 1)
                    prev_ours = prev_iv.ours if prev_iv is not None else False
                    flip_iv: _Interval | None = None
                    for iv in g.span_ivs(s0, t1):
                        if prev_ours and not iv.ours and not iv.is_closed:
                            flip_iv = iv
                        prev_ours = iv.ours
                    if flip_iv is not None:
                        row1 = h.state_before(t1, self.obs_end)
                        if i in planned_set or (
                            flip_iv.is_counted
                            and (
                                flip_iv.iteration == path or (row1 is not None and row1["iteration"] == path)
                            )
                        ):
                            probe = (
                                t1 if (row1 is not None and not is_closed(row1)) else min(t1, flip_iv.lo + 1)
                            )
                            emit_handoff(i, h, probe, delivered=False)
                if deliv_ev is not None and (
                    text := self.protected_takeover_text(h, deliv_ev.t_eff, deliv_ev)
                ):
                    emit("closed_without_credit", i, text)

            if (row1 := self.has_proposed_active_kids(h, path, t1)) is not None:
                emit(
                    "proposed_with_active_kids",
                    i,
                    f"#{i} is still {row1['state']} while {self.team} has active child tasks under it.",
                )

        for i in sorted(deliv_set | open_credited) if self._other_teams else ():
            h = self.hist[i]
            also = []
            for o in self._other_teams:
                ot = self.peer(o)
                if i in deliv_set and ot.closed_in(h, path) and ot.owned_delivered(h):
                    also.append(o)
                elif i in open_credited and ot.is_counted_at(h, t1) and ot.ours_open(h, t1):
                    r1 = h.state_before(t1, self.obs_end)
                    if r1 is not None and not is_closed(r1):
                        also.append(o)
            if also:
                names = sorted([*also, self.team.upper()])
                emit(
                    "shared_roster",
                    i,
                    f"#{i} is counted for teams {', '.join(names[:-1])} and {names[-1]}.",
                    names,
                )

        notices.sort(key=lambda n: (n["id"], n["kind"]))
        return notices


def team_sprints(
    data: dict,
    cfg: Config,
    people: list[Person],
    team: str,
    until: datetime | None = None,
    *,
    obs_end: int | None = None,
    today: date | None = None,
    warnings_out: list[str] | None = None,
) -> list[dict]:
    """Dated sprints on the team's iteration_root overlapping team employment, up to `today`/`obs_end`."""
    tz = local_tz(cfg.timezone)
    eff_obs = obs_end if obs_end is not None else (to_us(until) + 1 if until is not None else None)
    eff_today = today if today is not None else (until.astimezone(tz).date() if until is not None else None)
    return _Team(data, cfg, people, team, obs_end=eff_obs).sprints(today=eff_today, warnings_out=warnings_out)


ASK = {
    "old": "Ask what is blocking it.",
    "held": "Ask what is blocking it.",
    "not_started": "Ask what is blocking it.",
    "carry": "Record why it was carried over in notes.md.",
    "waiting": "Raise it with the PO.",
    "stale": "Ask whether it is moving and the board is behind, or it is stuck.",
    "none": "Find out what they worked on; if it was off-board work, add it to notes.md.",
    "nothing": "Ask what is blocking them.",
    "wip": "Ask which item to finish first.",
}
_BADGES = {
    "old": "Chase",
    "carry": "Carry-over",
    "waiting": "Waiting",
    "held": "On Hold",
    "stale": "No movement",
    "not_started": "Not started",
    "none": "No work",
    "nothing": "Nothing delivered",
    "wip": "Too much WIP",
}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _ids(ids: Sequence[int]) -> str:
    return ", ".join(f"#{i}" for i in ids)


def _attention(
    t: _Team,
    carry: list[dict],
    people: list[dict],
    waits: dict[int, tuple[str, int]],
    stale: dict[int, tuple[str, int]],
    p85: int | None,
    open_ages: dict[int, int],
    at_us: int,
) -> list[dict]:
    """Actionable red and amber DM flags, ordered by severity, item id, person name, text."""
    found = []

    def add(level, ask, text, item=None, name="", kind=None, badge=None):
        found.append(
            (
                SEVERITY[level],
                item is None,
                item or 0,
                name,
                text,
                {
                    "level": level,
                    "text": text,
                    "ask": ASK[ask],
                    "id": item,
                    "person": t.owner(t.hist[item], at_us) if item is not None else name,
                    "kind": kind or ask,
                    "badge": badge or _BADGES[kind or ask],
                },
            )
        )

    def old(age):
        return p85 is not None and age is not None and age > p85

    red_carry = set()
    for c in carry:
        if old(c["age"]) and c["sprints"] >= CARRIED_FLAG:
            red_carry.add(c["id"])
            add(
                "red",
                "carry",
                f"#{c['id']} has been carried over for {c['sprints']} sprints and is "
                f"{c['age']} days old, older than the team's P85 of {p85} days.",
                c["id"],
            )
        elif c["sprints"] >= CARRIED_FLAG:
            add("amber", "carry", f"#{c['id']} has been carried over for {c['sprints']} sprints.", c["id"])
        else:
            add("amber", "carry", f"#{c['id']} was carried over.", c["id"])
    for i, age in sorted(open_ages.items()):
        if old(age) and i not in red_carry:
            add("amber", "old", f"#{i} is {age} days old, older than the team's P85 of {p85} days.", i)
    for i, (what, days) in sorted(waits.items()):
        if days > WAIT_FLAG_DAYS:
            add("amber", "waiting", f"#{i} has waited {what} for {days} working days.", i)
    for i, (state, days) in sorted(stale.items()):
        if days >= STALE_DAYS:
            add("amber", "stale", f"#{i} is {state} with no board change for {days} working days.", i)
    for p in people:
        expected = not p["onboarding"] and p["available"] > 0
        if expected and p["no_assignment"]:
            add(
                "red",
                "none",
                f"{p['name']} had {p['available']:g} available days but no item assigned during the sprint.",
                name=p["name"],
            )
        elif expected and not p["delivered"]:
            add(
                "amber",
                "nothing",
                f"{p['name']} had {p['available']:g} available days and delivered nothing.",
                name=p["name"],
            )
        if len(p["in_progress"]) > WIP_FLAG:
            add(
                "amber",
                "wip",
                f"{p['name']} has {_plural(len(p['in_progress']), 'item')} in progress: {_ids(p['in_progress'])}.",
                name=p["name"],
            )
    return [entry[-1] for entry in sorted(found, key=lambda e: e[:-1])]


def _status(
    f: dict, carry: list[dict], p85: int | None, waits: dict[int, tuple[str, int]], manual: tuple | None
) -> dict:
    """GREEN/AMBER/RED by planned delivery share, old carry-overs, and long waits."""
    if manual is not None:
        return {"colour": manual[0], "reason": manual[1], "manual": True}
    denom = len(f["planned"]) - len(f["removed"])
    removed = f", not counting {_plural(len(f['removed']), 'removed item')}" if f["removed"] else ""
    handed = f", {len(f['handed_off'])} handed off" if f.get("handed_off") else ""
    if denom:
        share = len(f["delivered_planned"]) / denom
        parts = [f"{math.floor(share * 100)}% of planned work items delivered{removed}{handed}"]
    else:
        share = 1.0
        parts = [
            "All planned work items were removed from the sprint"
            if f["removed"]
            else "There were no planned work items"
        ]
    if p85 is None:
        parts.append(f"too few finished work items in the last {TREND} sprints to judge age")
        old = [c["id"] for c in carry]
    else:
        old = [c["id"] for c in carry if c["age"] is not None and c["age"] > p85]
    if not old:
        if p85 is not None:
            parts.append("no carry-over is older than the team's P85")
    else:
        noun = f"{len(old)} carry-overs" if len(old) > 1 else "one carry-over"
        suffix = "" if p85 is None else f" {'are' if len(old) > 1 else 'is'} older than the team's P85"
        parts.append(f"{noun} ({_ids(old)}){suffix}")
    long_waits = [(i, d) for i, (_, d) in sorted(waits.items()) if d > WAIT_RED_DAYS]
    parts += [
        f"#{i} has been waiting (in a waiting state or blocked) for {d} working days" for i, d in long_waits
    ]
    met = (share >= GREEN_SHARE) + (not old)
    colour = "RED" if long_waits or met == 0 else ("GREEN" if met == 2 else "AMBER")
    return {"colour": colour, "reason": "; ".join(parts) + ".", "manual": False}


def _hamilton_flow(b_all: int, w_all: int, o_all: int) -> tuple[int, int, int]:
    """Deterministic integer Hamilton apportionment summing to 100, tie order (other, waiting, building)."""
    t_all = b_all + w_all + o_all
    qb, rb = divmod(100 * b_all, t_all)
    qw, rw = divmod(100 * w_all, t_all)
    qo, ro = divmod(100 * o_all, t_all)
    parts = {"building": qb, "waiting": qw, "other": qo}
    # Break remainder ties conservatively toward non-building buckets so building % is never overstated.
    order = sorted((("other", ro, 0), ("waiting", rw, 1), ("building", rb, 2)), key=lambda x: (-x[1], x[2]))
    for k in range(100 - (qb + qw + qo)):
        parts[order[k][0]] += 1
    return parts["building"], parts["waiting"], parts["other"]


def team_sprint(
    data: dict,
    cfg: Config,
    people: list[Person],
    team: str,
    sprint: dict,
    notes: Notes,
    days_off: dict[str, dict[date, float]],
    *,
    obs_end: int | None = None,
    today: date | None = None,
    sprints: list[dict] | None = None,
    warnings_out: list[str] | None = None,
) -> dict:
    """Compute closed-sprint metrics, pooled 6-sprint flow percentages, DM signals, and notices."""
    tz = local_tz(cfg.timezone)
    end = date.fromisoformat(sprint["end"])
    t = _Team(data, cfg, people, team, obs_end=obs_end, min_obs_end=to_us(day_end(end, tz)) + 1)
    s0, t0, t1 = t.instants(sprint)
    sprints = t.sprints(today=today, warnings_out=warnings_out) if sprints is None else sprints
    upto = [s for s in _with(sprints, sprint) if _key(s) <= _key(sprint)]
    figs = {s["path"]: t.figures(s) for s in upto}
    f = figs[sprint["path"]]

    def cycles(ids: list[int]) -> list[int]:
        return [c for c in (t.team_cycle_days(t.hist[i]) for i in ids) if c is not None]

    def first_pass(ids: list[int]) -> dict[str, Any]:
        scored = len(ids)
        returned = sorted({i for i in ids if t.returned(t.hist[i])})
        return {
            "scored": scored,
            "returned": returned,
            "share": (scored - len(returned)) / scored if scored else None,
        }

    passes = {path: first_pass(g["delivered"]) for path, g in figs.items()}
    reasons = carry_reasons(notes, team)
    carry = []
    for i in f["carry"]:
        h = t.hist[i]
        if (row := h.state_before(t1, t.obs_end)) is None:
            continue
        carry.append(
            {
                "id": i,
                "title": row["title"] or "",
                "age": t.open_age(h, t1, end),
                "sprints": sum(1 for g in figs.values() if i in g["carry"]),
                "state": row["state"],
                "waiting": is_waiting(row, cfg.waiting_states),
                "reason": reasons.get(i, ""),
                "held": t.held_days(h, sprint),
            }
        )
    groups: dict[str, int] = {}
    deliv_set = set(f["delivered"])
    for i in sorted(deliv_set | set(f["carry"])):
        title = t.parent_title(t.hist[i], t1, delivered=i in deliv_set)
        groups[title] = groups.get(title, 0) + 1
    window = upto[-TREND:]
    now_win, before_win = window[-NOW:], window[-2 * NOW : -NOW]
    window_ids = sorted({i for s in window for i in figs[s["path"]]["delivered"]})
    tested = [i for i in window_ids if t.was_tested(t.hist[i])]
    cycle_window = _stats(cycles(window_ids))
    window_members = {s["path"]: t.members(sprints, s, days_off) for s in window}
    builds = {
        s["path"]: [
            bus / _DAY_US for i in figs[s["path"]]["delivered"] if (bus := t.build_us(t.hist[i])) is not None
        ]
        for s in window
    }

    def build(group: list[dict]) -> dict[str, Any]:
        values = [v for s in group for v in builds[s["path"]]]
        return {
            "median": median(values) if values else None,
            "n": len(values),
            "scored": sum(len(figs[s["path"]]["delivered"]) for s in group),
        }

    def throughput(group: list[dict]) -> float | None:
        available = t.window_available(group, days_off)
        return sum(len(figs[s["path"]]["delivered"]) for s in group) / available * 10 if available else None

    def pooled_pass(group: list[dict]) -> dict[str, Any]:
        return first_pass([i for s in group for i in figs[s["path"]]["delivered"]])

    flow = None
    b_all = w_all = o_all = 0
    seen_wait: set[str] = set()
    saw_blocked = False
    for i in window_ids:
        if (fp := t.flow_parts(t.hist[i])) is not None:
            b_all, w_all, o_all = b_all + fp[0], w_all + fp[1], o_all + fp[2]
            seen_wait |= fp[3]
            saw_blocked = saw_blocked or fp[4]
    if b_all + w_all + o_all > 0 and cycle_window["median"] is not None:
        b_pct, w_pct, o_pct = _hamilton_flow(b_all, w_all, o_all)
        flow_states = [st for st in cfg.waiting_states if st in seen_wait]
        if saw_blocked and "Blocked" not in flow_states:
            flow_states.append("Blocked")
        flow = {
            "total": cycle_window["median"],
            "building": b_pct,
            "waiting": w_pct,
            "other": o_pct,
            "states": flow_states,
        }

    members = window_members[sprint["path"]]
    persons = [t.person(m, f, sprint) for m in members]
    open_ages: dict[int, int] = {}
    waits: dict[int, tuple[str, int]] = {}
    stale: dict[int, tuple[str, int]] = {}
    open_credited: set[int] = set(f["carry"]) | set(f["added"])
    for i in sorted(t.hist):
        if i in deliv_set:
            continue
        h = t.hist[i]
        if i not in f["carry"] and not (t.is_counted_at(h, t1) and t.ours_open(h, t1)):
            continue
        row = h.state_before(t1, t.obs_end)
        if row is None or is_closed(row):
            continue
        if row["iteration"] == sprint["path"] or is_active(row):
            open_credited.add(i)
        if (age := t.open_age(h, t1, end)) is not None:
            open_ages[i] = age
        if is_waiting(row, cfg.waiting_states):
            what = f"in {row['state']}" if row["state"] in cfg.waiting_states else "with the Blocked tag"
            if (since := t.since(h, t1, waiting=True)) is not None:
                waits[i] = (what, _workdays_after(since, end))
        elif (
            row["state"] not in cfg.hold_states
            and (is_active(row) or any(is_active(kr) for _, kr in t.kids_before(h, t1)))
            and (since := t.since(h, t1, waiting=False)) is not None
        ):
            stale[i] = (row["state"], _workdays_after(since, end))

    planned_set, added_set, late_set = set(f["planned"]), set(f["added"]), set(f["late"])
    delivered_items = []
    for i in f["delivered"]:
        if (ev := t.hist[i].first_delivered_event(t.obs_end)) is None:
            continue
        origin = (
            "Planned"
            if i in planned_set
            else "Pre-sprint"
            if ev[1] < s0
            else "Day 1"
            if ev[1] < t0
            else "Added"
            if i in added_set
            else "Direct / post-sprint close"
        )
        delivered_items.append(
            {
                "id": i,
                "title": ev.row["title"] or "",
                "planned": i in planned_set,
                "origin": origin,
                "late": i in late_set,
            }
        )

    notices = t.notices_for_sprint(sprint, f, open_credited)
    closed_no_credit_ids = {n["id"] for n in notices if n["kind"] == "closed_without_credit"}

    worked_items = []
    for i in sorted({i for p in persons for i in p["items"]} | deliv_set | closed_no_credit_ids):
        h = t.hist[i]
        row1, ev = h.state_before(t1, t.obs_end), h.first_delivered_event(t.obs_end)
        reopened_before_t1 = ev is not None and any(
            e_rev > ev[0] and e_t < t1 and not is_closed(e_row)
            for e_rev, e_t, e_row in h.visible_events(t.obs_end)
        )
        reopened_open = reopened_before_t1 and t.ours_open(h, t1)
        if i in deliv_set and not reopened_open:
            disp = "delivered"
        elif reopened_open:
            disp = "reopened (in progress)"
        elif t.ours_open(h, t1):
            disp = "in progress"
        elif row1 is not None and is_cut(row1, cfg.not_delivered_reasons):
            disp = "cut"
        elif row1 is not None and is_delivered_rev(row1, cfg.not_delivered_reasons) and t.owned_delivered(h):
            disp = (
                "reopened (closed)"
                if (reopened_before_t1 or (ev is not None and ev[1] < s0))
                else "delivered (other sprint)"
            )
        elif i in planned_set or any(iv.ours for iv in t.grid(h).span_ivs(s0, t1)):
            disp = "handed off"
        elif i in closed_no_credit_ids:
            disp = "closed (not counted)"
        else:
            disp = "reviewed"
        title = (
            (ev.row["title"] if i in deliv_set and ev is not None else None)
            or (row1["title"] if row1 is not None else None)
            or (ev.row["title"] if ev is not None else None)
            or (lv["title"] if (lv := h.state_before(t.obs_end, t.obs_end)) is not None else None)
            or ""
        )
        worked_items.append({"id": i, "title": title, "delivered": disp == "delivered", "disposition": disp})
    worked_items.sort(key=lambda w: (w["disposition"] != "delivered", w["id"]))

    current_po, hist_po = _by_team(notes.po_satisfaction, team, None), _by_team(notes.po_history, team, {})
    po_scores = {
        s["path"]: (current_po[0] if current_po is not None else None)
        if s["path"] == sprint["path"]
        else hist_po.get(s["path"])
        for s in window
    }
    po_satisfaction = None
    if current_po is not None:
        prior_po = next(
            (
                (po_scores[s["path"]], s["name"])
                for s in reversed(window[:-1])
                if po_scores[s["path"]] is not None
            ),
            (None, None),
        )
        po_satisfaction = {
            "score": current_po[0],
            "comment": current_po[1],
            "before": prior_po[0],
            "before_sprint": prior_po[1],
        }

    life_cycles = [c for c in (t.lifetime_cycle_days(t.hist[i]) for i in f["delivered"]) if c is not None]
    life_wait = t.lifetime_waiting_share(f["delivered"])

    return {
        "team": team,
        "count": ", ".join(t.count) if isinstance(t.count, list) else t.count,
        "manager_metrics": metrics_of(cfg, team),
        "show_flow": show_flow_of(cfg, team),
        "late_grace_days": t.late_grace_days,
        "sprint": {k: sprint[k] for k in ("name", "path", "start", "end")},
        **{
            k: f[k]
            for k in (
                "planned",
                "delivered_planned",
                "added",
                "removed",
                "handed_off",
                "delivered",
                "late",
                "reopened",
            )
        },
        "other_unplanned": [i for i in f["delivered"] if i not in planned_set and i not in added_set],
        "cycle": _stats(cycles(f["delivered"])),
        "cycle_window": cycle_window,
        "ours_lifetime": {**_stats(life_cycles), "waiting_share": life_wait},
        "windows": {"now": [s["name"] for s in now_win], "before": [s["name"] for s in before_win]},
        "build": {**build(now_win), "before": build(before_win)["median"]},
        "throughput": {"per10": throughput(now_win), "before": throughput(before_win)},
        "flow": flow,
        "first_pass": {
            **pooled_pass(now_win),
            "before": pooled_pass(before_win)["share"],
            "tracked": any(passes[s["path"]]["returned"] for s in window)
            or 0 < len(window_ids) <= 2 * len(tested),
        },
        "po_satisfaction": po_satisfaction,
        "waiting_share": life_wait,
        "carry": carry,
        "delivered_items": delivered_items,
        "worked_items": worked_items,
        "worked_on": [[k, v] for k, v in sorted(groups.items(), key=lambda kv: (-kv[1], kv[0]))],
        "trend": [
            {
                "sprint": s["name"],
                "planned": len(figs[s["path"]]["planned"]),
                "delivered_planned": len(figs[s["path"]]["delivered_planned"]),
                "delivered": len(figs[s["path"]]["delivered"]),
                "first_pass": passes[s["path"]]["share"],
                "build": build([s])["median"],
                "per10": throughput([s]),
                "po_satisfaction": po_scores[s["path"]],
            }
            for s in window
        ],
        "capacity": {
            "engineers": len(members),
            "onboarding": sum(m["onboarding"] for m in members),
            "available": sum(m["available"] for m in members),
            "nominal": sum(m["nominal"] for m in members),
        },
        "people": persons,
        "rest": t.rest(members, sprint),
        "attention": _attention(t, carry, persons, waits, stale, cycle_window["p85"], open_ages, t1),
        "notices": notices,
        "status": _status(f, carry, cycle_window["p85"], waits, _by_team(notes.status, team, None)),
        "notes": {
            "summary": _by_team(notes.summary, team, ""),
            "note": _by_team(notes.note, team, ""),
            "exec_note": _by_team(notes.exec_note, team, ""),
        },
    }


def _running(
    t: _Team,
    sprint: dict,
    now_us: int,
    members: list[dict],
    days_off: dict,
    p85: int | None,
    sprints: list[dict],
) -> tuple[dict, list[dict], list[History], list[dict]]:
    """Current figures, actionable signals, open items, and running notices (`t.obs_end == now_us`)."""
    start, end = date.fromisoformat(sprint["start"]), date.fromisoformat(sprint["end"])
    s0, _, _ = t.instants(sprint)
    yesterday = t.local_us(now_us - 1)
    day = _workdays_after(start - timedelta(days=1), yesterday)
    f = t.figures(sprint, until_us=now_us)
    current: dict[str, Any] = {
        "sprint": dict(sprint),
        "day": day,
        "days": _workdays_after(start - timedelta(days=1), end),
        **{k: f[k] for k in ("planned", "delivered_planned", "added", "removed", "handed_off", "delivered")},
        "held": [],
        "waiting": [],
    }
    ages: dict[int, int] = {}
    waits: dict[int, tuple[str, int]] = {}
    stale: dict[int, tuple[str, int]] = {}
    opened: list[History] = []
    running_notices: list[dict] = [
        _notice("reopened", i, sprint, f"#{i} was reopened.") for i in f["reopened"]
    ]
    for i in sorted(t.hist):
        h = t.hist[i]
        row = h.state_before(now_us, now_us)
        if row is None or is_closed(row):
            continue
        if (prow := t.has_proposed_active_kids(h, sprint["path"], now_us)) is not None:
            running_notices.append(
                _notice(
                    "proposed_with_active_kids",
                    i,
                    sprint,
                    f"#{i} is still {prow['state']} while {t.team} has active child tasks under it.",
                )
            )
        if (
            row["iteration"] == sprint["path"]
            and t.is_counted_at(h, now_us)
            and not t.ours_open(h, now_us)
            and h.first_delivered_event(now_us) is None
            and (text := t.protected_takeover_text(h, now_us))
        ):
            running_notices.append(_notice("protected_without_build", i, sprint, text))
        if not (t.is_counted_at(h, now_us) and t.ours_open(h, now_us)):
            continue
        opened.append(h)
        if (age := t.open_age(h, now_us, yesterday)) is not None:
            ages[i] = age
        if is_waiting(row, t.cfg.waiting_states):
            current["waiting"].append(i)
            what = f"in {row['state']}" if row["state"] in t.cfg.waiting_states else "with the Blocked tag"
            if (since := t.since(h, now_us, waiting=True)) is not None:
                waits[i] = (what, _workdays_after(since, yesterday))
        elif (
            row["state"] not in t.cfg.hold_states
            and (is_active(row) or any(is_active(kr) for _, kr in t.kids_before(h, now_us)))
            and (since := t.since(h, now_us, waiting=False)) is not None
        ):
            stale[i] = (row["state"], _workdays_after(since, yesterday))
        if row["state"] in t.cfg.hold_states:
            current["held"].append(i)
    signals = _attention(t, [], [], waits, stale, p85, ages, now_us)
    carried = set()
    for previous in sprints:
        if previous["end"] >= sprint["start"] or (boundary := t.instants(previous)[2]) > now_us:
            continue
        for h in opened:
            row = h.state_before(boundary, now_us)
            onward = t.sprint_at.get(row["iteration"]) if row else None
            if (
                row is not None
                and not is_closed(row)
                and onward is not None
                and onward["start"] >= previous["start"]
                and t.same_iteration_root(onward, previous)
                and t.ours_open(h, boundary)
                and any(
                    t_eff < boundary and r["iteration"] == previous["path"]
                    for _, t_eff, r in h.visible_events(now_us)
                )
            ):
                carried.add(h.id)
    for signal in signals:
        if (signal["kind"] == "old" and signal["id"] in carried) or (
            signal["kind"] == "waiting" and waits[signal["id"]][1] > WAIT_RED_DAYS
        ):
            signal.update(level="red", badge="Stuck")

    def add(kind, text, h=None, name="", level="amber", badge=None):
        signals.append(
            {
                "id": h.id if h else None,
                "person": t.owner(h, now_us) if h else name,
                "kind": kind,
                "badge": badge or _BADGES[kind],
                "level": level,
                "text": text,
                "ask": ASK[kind],
            }
        )

    for h in opened:
        if h.id in current["held"] and (since_d := t.hold_since(h, now_us)) is not None:
            days = _workdays_after(since_d, yesterday)
            stuck = days > WAIT_RED_DAYS
            add(
                "held",
                f"#{h.id} is On Hold for {days} working days.",
                h,
                level="red" if stuck else "amber",
                badge="Stuck" if stuck else None,
            )
        row = h.state_before(now_us, now_us)
        if (
            h.id in f["planned"]
            and day >= NOT_STARTED_DAY
            and row is not None
            and row["category"] == "Proposed"
            and all(kr["category"] == "Proposed" for _, kr in t.kids_before(h, now_us))
        ):
            add("not_started", f"#{h.id} is still Proposed after working day {day}.", h)

    deliv_set = set(f["delivered"])
    for m in members:
        p = m["person"]
        remaining = _working_days(p, max(start, t.local_us(now_us)), end)
        available = sum(1 - days_off.get(p.name, {}).get(d, 0) for d in remaining) * p.allocation
        has_part = any(p.name in t.responsible_now_people(h, now_us) for h in opened) or any(
            t.participated_in_sprint(p, h, s0, now_us, deliv_set) for h in t.hist.values()
        )
        if not m["onboarding"] and available > 0 and not has_part:
            add(
                "none",
                f"{p.name} has {available:g} available days left but no open item assigned.",
                name=p.name,
                level="red",
            )
        wip = [
            h.id
            for h in opened
            if t.is_wip_building(h, now_us) and p.name in t.responsible_now_people(h, now_us)
        ]
        if len(wip) > WIP_FLAG:
            add("wip", f"{p.name} has {_plural(len(wip), 'item')} in progress: {_ids(wip)}.", name=p.name)
    return current, signals, opened, running_notices


def _action_problem(row: dict) -> str:
    """Compact the action view only; shared attention sentences stay unchanged."""
    fragments: list[tuple[int, str]] = []
    subject = f"#{row['id']} " if row["id"] is not None else row["person"] + " "
    for sentence in str(row["problem"]).split("; "):
        text: str = sentence.removeprefix(subject).removesuffix(".")
        if row["id"] is None and row["kinds"] in (["none"], ["nothing"]):
            available = text.split(" available days", 1)[0].split(" ", 1)[1]
            text = (
                f"delivered nothing, {available} available days"
                if row["kinds"] == ["nothing"]
                else f"no open item, {available} available days left"
                if " available days left " in text
                else f"no item assigned during the sprint, {available} available days"
            )
        text = (
            text.replace("has been carried over for ", "carried over ")
            .replace(" sprints and is ", " sprints; ")
            .replace(", older than the team's P85 of ", ", team P85 ")
            .replace(", older than the squad's P85 of ", ", team P85 ")
        )
        text = re.sub(r"^(?:has |is |was )", "", text)
        text = re.sub(r" for (\d+) working days$", r" \1 working days", text)
        text = re.sub(r"(?<![\d.])1 ((?:working |available )?day|sprint|item)s\b", r"1 \1", text)
        for fragment in filter(None, text.split("; ")):
            rank = (
                1
                if fragment == "carried over" or fragment.startswith("carried over ")
                else 2
                if re.match(r"\d+ days? old,", fragment)
                else 0
            )
            if (rank, fragment) not in fragments:
                fragments.append((rank, fragment))
    return "; ".join(text for _, text in sorted(fragments, key=lambda f: f[0]))


def team_actions(
    data: dict,
    cfg: Config,
    people: list[Person],
    team: str,
    closed: dict | None,
    running: dict | None,
    today: date,
    days_off: dict,
    *,
    obs_end: int | None = None,
    settle_bound: int | None = None,
) -> dict:
    """Raw DM actions and non-actionable notices, separate from closed figures and answer reconciliation."""
    tz = local_tz(cfg.timezone)
    day_us = to_us(day_start(today, tz))
    cap = settle_bound if settle_bound is not None else obs_end
    now_us = min(day_us, cap) if cap is not None else day_us

    running_pending_note = ""
    running_active = False
    if running is not None:
        running_active = now_us > to_us(day_start(date.fromisoformat(running["start"]), tz))
        if not running_active:
            running_pending_note = (
                "No running snapshot yet (sprint starts today / cached board data predates sprint start)."
            )

    sprint = running if running_active else (closed["sprint"] if closed else None)
    closed_notices = list(closed.get("notices", ())) if closed else []
    if sprint is None:
        return {
            "people": [],
            "rows": [],
            "current": None,
            "notices": closed_notices,
            "running_pending_note": running_pending_note,
        }

    t = _Team(data, cfg, people, team, obs_end=now_us if running_active else obs_end)
    current: dict[str, Any] | None = None
    signals: list[dict[str, Any]] = []
    opened: list[History] = []
    run_notices: list[dict[str, Any]] = []
    at_us = now_us if running_active else t.instants(sprint)[-1]
    p85 = closed["cycle_window"]["p85"] if closed else None
    if running_active:
        run_sprints = t.sprints(today=today)
        members = t.members(run_sprints, sprint, days_off)
        persons = [
            {
                "name": m["person"].name,
                "available": m["available"],
                "nominal": m["nominal"],
                "onboarding": m["onboarding"],
            }
            for m in members
        ]
        current, signals, opened, run_notices = _running(
            t, sprint, now_us, members, days_off, p85, run_sprints
        )
    else:
        persons = [dict(p) for p in closed["people"]] if closed else []
    carry = {c["id"]: c for c in closed["carry"]} if closed else {}
    open_ids = {h.id for h in opened}
    rows: dict[Any, dict] = {}

    def row_for(i, name, source):
        key = i if i is not None else (name, source["kind"])
        if key not in rows:
            h = t.hist.get(i)
            row = h.state_before(at_us, t.obs_end) if h else None
            is_open = (i in open_ids) if running_active else bool(row and not is_closed(row))
            rows[key] = {
                "id": i,
                "person": name,
                "title": (row["title"] or "") if row else "",
                "sprint": "Now" if running_active else sprint["name"],
                "sprint_path": sprint["path"],
                "level": "green",
                "badge": "On track" if is_open else "Done",
                "kinds": [],
                "problem": "",
                "ask": "",
                "age": t.open_age(h, at_us, t.local_us(at_us - 1)) if is_open and h is not None else None,
                "open": is_open,
                "carry": i in carry,
            }
        return rows[key]

    def merge(signal):
        i = signal["id"]
        if i is not None and running_active and i not in open_ids:
            name = signal["person"]
        elif i is not None and i in t.hist and t.hist[i].state_before(at_us, t.obs_end) is not None:
            name = t.owner(t.hist[i], at_us)
        else:
            name = signal["person"]
        row = row_for(i, name, signal)
        if SEVERITY[signal["level"]] < SEVERITY[row["level"]]:
            row.update(level=signal["level"], badge=signal["badge"])
        row["kinds"] = sorted(set(row["kinds"] + [signal["kind"]]))
        for key, value in (("problem", signal["text"]), ("ask", signal["ask"])):
            sep = "; " if key == "problem" else "\n"
            if value and value not in row[key].split(sep):
                row[key] = sep.join(filter(None, [row[key], value]))
        return row

    priority = (
        "Stuck",
        "Carry-over",
        "Waiting",
        "On Hold",
        "Chase",
        "No movement",
        "Not started",
        "No work",
        "Nothing delivered",
        "Too much WIP",
    )
    if closed:
        for signal in closed["attention"]:
            if not running_active or (signal["id"] in carry and signal["kind"] in ("carry", "old")):
                value = dict(signal)
                if running_active and signal["id"] in open_ids:
                    i = signal["id"]
                    age = t.open_age(t.hist[i], at_us, t.local_us(at_us - 1))
                    if (prev := carry[i]["age"]) is not None and age is not None:
                        value["text"] = value["text"].replace(f"{prev} days old", f"{age} days old")
                signals.append(value)
    signals.sort(key=lambda s: (SEVERITY[s["level"]], priority.index(s["badge"])))
    for signal in signals:
        row = merge(signal)
        if running_active and closed is not None and signal["id"] in carry and signal["id"] not in open_ids:
            row.update(sprint=closed["sprint"]["name"], sprint_path=closed["sprint"]["path"])
    for h in opened:
        row_for(h.id, t.owner(h, at_us), {})
    for i in current["delivered"] if current else []:
        row_for(i, t.owner(t.hist[i], at_us), {})
    for row in rows.values():
        row["problem"] = _action_problem(row)
        row["ask"] = row["ask"].replace("\n", " ")
    known = {p["name"] for p in persons}
    for name in sorted({r["person"] for r in rows.values()} - known):
        persons.append({"name": name, "available": 0, "nominal": 0, "onboarding": False})
    worst = {
        p["name"]: min(
            (SEVERITY[r["level"]] for r in rows.values() if r["person"] == p["name"]),
            default=SEVERITY["green"],
        )
        for p in persons
    }
    persons.sort(key=lambda p: (worst[p["name"]], p["name"]))
    order = {p["name"]: n for n, p in enumerate(persons)}
    ordered = sorted(
        rows.values(),
        key=lambda r: (
            order[r["person"]],
            SEVERITY[r["level"]],
            not r["open"],
            r["id"] is None,
            r["id"] or 0,
            r["kinds"],
        ),
    )

    combined_notices: list[dict] = []
    seen_n: set[tuple[str, int, str]] = set()
    for n in closed_notices + run_notices:
        if (nkey := (n["sprint_path"], n["id"], n["kind"])) not in seen_n:
            seen_n.add(nkey)
            combined_notices.append(n)
    combined_notices.sort(key=lambda n: (n["sprint_path"], n["id"], n["kind"]))

    return {
        "people": persons,
        "rows": ordered,
        "current": current,
        "notices": combined_notices,
        "running_pending_note": running_pending_note,
    }


def shared_roster_ids(team_results: list[dict]) -> dict[int, list[str]]:
    """Map work item IDs credited to 2+ teams across closed-sprint results to sorted team names."""
    by_id: dict[int, set[str]] = {}
    for res in team_results:
        if res.get("missing"):
            continue
        ids = (
            set(res.get("delivered", ()))
            | set(res.get("added", ()))
            | {c["id"] for c in res.get("carry", ())}
        )
        if not ids:
            continue
        name = res.get("team")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("shared_roster_ids: team result with work items requires a team name")
        tname = name.upper()
        for i in ids:
            by_id.setdefault(i, set()).add(tname)
    return {i: sorted(ts) for i, ts in sorted(by_id.items()) if len(ts) >= 2}
