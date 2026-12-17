"""The manager_, dm_ and person_ HTML pages, and the `report` and `person` commands."""

import os
import re
from datetime import date, datetime
from html import escape, unescape
from urllib.parse import quote

from ledger.ado import AdoError, Client, cached_ids, fetch, load_cache, save_cache
from ledger.config import (
    DEFAULT_MANAGER_METRICS,
    SEVERITY,
    Notes,
    Person,
    carry_reasons,
    email_index,
    find_project_key,
    is_sprint,
    iteration_root_of,
    late_grace_days_of,
    load_config,
    load_report_notes,
    matches_iteration_root,
    metrics_of,
    project_dir,
    project_keys,
    read_team,
    reconcile_notes,
    root_of_iteration,
    show_flow_of,
    valid_late_grace_days,
    write_report_notes,
)
from ledger.metrics import (
    CARRIED_FLAG,
    GREEN_SHARE,
    NOT_STARTED_DAY,
    STALE_DAYS,
    TREND,
    WAIT_FLAG_DAYS,
    WAIT_RED_DAYS,
    WIP_FLAG,
    NoticeKind,
    histories,
    shared_roster_ids,
    team_actions,
    team_sprint,
    team_sprints,
)
from ledger.replay import compute_observation_bounds, day_end, local_tz, parse_ts, to_us
from ledger.theme import Theme, load_theme
from ledger.xlsx import read_vacations, resolve_name

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
PO_BANDS = {
    5: ("Very satisfied", "green"),
    4: ("Satisfied", "green"),
    3: ("Mixed", "amber"),
    2: ("Dissatisfied", "red"),
    1: ("Very dissatisfied", "red"),
}
CSS = """:root{--bg:#F6F7F9;--paper:#FFF;--fg:#16202A;--muted:#5A6573;--line:#DCE1E7;--accent:#1E5B86;
--accent-soft:#E6EEF5;--good:#2C7A4B;--good-soft:#E5F2EA;--warn:#9A6514;--warn-soft:#FBF0DC;
--bad:#A8352D;--bad-soft:#F8E4E2;--other:#B8C0CA;
--font:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;--font-heading:var(--font);
--mono:ui-monospace,Menlo,Consolas,monospace;--radius-card:8px;--radius:6px;--max-width:980px}
@media (prefers-color-scheme: dark){:root{--bg:#11161C;--paper:#171E26;--fg:#E4E9EF;--muted:#9AA6B4;
--line:#2A3440;--accent:#7FB3DA;--accent-soft:#1D2B38;--good:#7CC79A;--good-soft:#18291F;
--warn:#E3B260;--warn-soft:#2E2414;--bad:#EE8E86;--bad-soft:#331C1A;color-scheme:dark}}
body{background:var(--bg);color:var(--fg);font:15px/1.5 var(--font);margin:0;padding:24px 16px 56px}
.wrap{max-width:var(--max-width);margin:0 auto;display:flex;flex-direction:column;gap:20px}
h1,h2,h3,p{margin:0}h1,h2,h3{font-family:var(--font-heading)}h1{font-size:26px}h2{font-size:20px}
h3{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin-bottom:4px}
.meta,.cap,.note,.ask{color:var(--muted);font-size:13px}.cap{text-align:right}a{color:inherit}
.squad{background:var(--paper);border:1px solid var(--line);border-radius:var(--radius-card);padding:22px;
display:flex;flex-direction:column;gap:18px}
.top{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
ul{margin:0;padding-left:18px}
.figs{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:1px;
background:var(--line);border:1px solid var(--line);border-radius:var(--radius);overflow:hidden}
.fig{background:var(--paper);padding:12px 14px;display:flex;flex-direction:column}
.n{font-size:24px;font-weight:600}.n small{font-size:14px;color:var(--muted)}
.fig .l{font-size:12.5px;color:var(--muted)}.key .n{color:var(--accent)}
.tbl{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13.5px;
font-variant-numeric:tabular-nums}th{text-align:left;font-size:12px;color:var(--muted);
text-transform:uppercase;padding:6px 10px;border-bottom:1px solid var(--line)}
td{padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
.id{font-family:var(--mono);color:var(--accent);white-space:nowrap}
.chip{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap}
.GREEN,.green{background:var(--good-soft);color:var(--good)}
.AMBER,.amber{background:var(--warn-soft);color:var(--warn)}
.RED,.red{background:var(--bad-soft);color:var(--bad)}.wait,.track{background:var(--accent-soft);color:var(--accent)}
.grey{background:var(--bg);color:var(--muted)}
.foot{font-size:12.5px;color:var(--muted);border-top:1px solid var(--line);padding-top:14px;
display:flex;flex-direction:column;gap:6px}
.private{background:var(--bad-soft);color:var(--bad);font-size:12px;padding:6px 10px;
border-radius:var(--radius);align-self:flex-start}
details{border:1px solid var(--line);border-radius:var(--radius);padding:8px 12px}summary{cursor:pointer;font-weight:600}
.carry-empty{background:var(--paper);border:1px solid var(--line);border-radius:var(--radius);padding:12px 14px}"""


MANAGER_CSS = (
    ".d{font-size:12px;font-weight:600;margin-top:2px}.d.up{color:var(--good)}.d.down{color:var(--bad)}"
)


def _tag(name: str, inner: str, cls: str = "") -> str:
    cls_attr = f' class="{cls}"' if cls else ""
    return f"<{name}{cls_attr}>{inner}</{name}>"


def _num(x) -> str:
    return "–" if x is None else f"{round(x, 1):g}"


def _days(x) -> str:
    return "–" if x is None else f"{int(x)} d"


def _pct(x, cap=None) -> str:
    if x is None:
        return "–"
    n = round(x * 100)
    return f"{min(cap, n) if cap is not None else n}%"


def _last(n: int) -> str:
    return "last sprint" if n == 1 else f"last {n} sprints"


def _ids(ids) -> str:
    return _tag("span", " ".join(f"#{i}" for i in ids), "id") if ids else "–"


def _table(head: list[str], rows: list[list[str]]) -> str:
    """`head` is plain text; cells are HTML already."""
    th = "".join(_tag("th", escape(h)) for h in head)
    body = "".join(_tag("tr", "".join(_tag("td", c) for c in r)) for r in rows)
    return _tag("div", _tag("table", _tag("thead", _tag("tr", th)) + _tag("tbody", body)), "tbl")


def _day(d: date, year: bool = True) -> str:
    yr = f" {d.year}" if year else ""
    return f"{d.day} {MONTHS[d.month - 1]}{yr}"


def _dates(sprint: dict) -> str:
    a, b = date.fromisoformat(sprint["start"]), date.fromisoformat(sprint["end"])
    return f"{_day(a, a.year != b.year)} – {_day(b)}"


def _page(
    title: str,
    body: str,
    light: bool = False,
    extra_css: str = "",
    theme: Theme | None = None,
    report: str = "",
) -> str:
    """`light` drops the dark theme, for pages sent to readers whatever their system setting."""
    css = re.sub(r"@media \(prefers-color-scheme: dark\)\{.*?\}\}\n", "", CSS, flags=re.S) if light else CSS
    css += extra_css
    csp = ""
    if theme is not None:
        csp = (
            '<meta http-equiv="Content-Security-Policy" '
            "content=\"default-src 'none'; style-src 'unsafe-inline'; img-src data:;\">\n"
        )
        if theme.logo_uri:
            css += (
                "\n.brand-head{display:flex;align-items:center;gap:14px;flex-wrap:wrap}"
                ".brand-logo{max-height:36px;width:auto;display:block}"
            )
        if theme.css:
            css += "\n" + theme.css
    body_cls = f' class="report-{report}"' if report else ""
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"{csp}<title>{escape(title)}</title>\n<style>\n{css}\n</style></head>\n"
        f'<body{body_cls}><div class="wrap">\n{body}\n</div></body></html>\n'
    )


def _brand_title(title: str, theme: Theme | None) -> list[str]:
    parts = [_tag("p", escape(theme.header_note), "brand-header")] if theme and theme.header_note else []
    h1 = _tag("h1", escape(title))
    if theme and theme.logo_uri:
        logo = f'<img class="brand-logo" src="{theme.logo_uri}" alt="{escape(theme.logo_alt)}">'
        return [*parts, _tag("div", logo + h1, "brand-head")]
    return [*parts, h1]


def _brand_footer(theme: Theme | None) -> str:
    return _tag("p", escape(theme.footer_note), "brand-footer") if theme and theme.footer_note else ""


def _head(
    title: str,
    teams: list[dict],
    generated: datetime,
    private: bool,
    board: str,
    theme: Theme | None = None,
) -> str:
    dated = next((t["sprint"] for t in teams if not t.get("missing")), None)
    meta = [_dates(dated)] if dated else []
    meta.append(f"{len(teams)} team{'' if len(teams) == 1 else 's'}")
    if board:
        meta.append(f"Board data as of {board}")
    return "\n".join(
        (
            [_tag("p", "Internal: delivery manager and team leads only. Not for the customer.", "private")]
            if private
            else []
        )
        + _brand_title(title, theme)
        + [
            _tag("p", escape(" · ".join(meta)), "meta"),
            _tag("p", f"generated {generated.strftime('%Y-%m-%d %H:%M %Z').strip()}", "meta"),
        ]
    )


def _missing(t: dict) -> str:
    return _tag(
        "article",
        _tag("div", _tag("h2", escape(t["team"])), "top") + _tag("p", escape(t["missing"]), "note"),
        "squad",
    )


def _capacity(t: dict) -> str:
    c = t["capacity"]
    eng = f"{c['engineers']} engineer{'' if c['engineers'] == 1 else 's'}"
    if c["onboarding"]:
        eng += f", {c['onboarding']} onboarding"
    lines = [f"{t['sprint']['name']} ({_dates(t['sprint'])})", f"{eng} ({_num(c['available'])} PD capacity)"]
    return _tag("span", "<br>".join(escape(line) for line in lines), "cap")


def _fig(n: str, label: str, key: bool = False, arrow: str = "", extra: str = "") -> str:
    return _tag(
        "div",
        _tag("span", n, "n") + _tag("span", escape(label), "l") + extra + arrow,
        "fig key" if key else "fig",
    )


def _arrow(
    now_text: str,
    before_text: str | None,
    better: bool,
    sprints: list[str],
    *,
    now_val: float | None = None,
    before_val: float | None = None,
) -> str:
    if before_text is None or before_text == now_text or not sprints:
        return ""
    if now_val is not None and before_val is not None:
        now, before = float(now_val), float(before_val)
    else:
        try:
            now, before = [
                float(re.sub(r"<[^>]+>", "", v).split()[0].rstrip("%")) for v in (now_text, before_text)
            ]
        except ValueError:
            return ""
    if now == before:
        return ""
    names = sprints[0] if len(sprints) == 1 else sprints[0] + "–" + sprints[-1]
    prefix = "" if sprints[0].lower().startswith("sprint") else "sprints "
    tri = "▲" if now > before else "▼"
    return _tag(
        "span", f"{tri} from {escape(before_text)} vs {prefix}{escape(names)}", "d up" if better else "d down"
    )


def _decimal(value) -> str:
    if value is None:
        return "–"
    v = 0.0 if abs(round(value, 1)) == 0 else value
    return f"{v:.1f}"


def _build_trend(value) -> str:
    if value is None:
        return "–"
    return "<0.1" if 0 < value < 0.05 else _decimal(value)


def _day_count(value: str) -> str:
    n = float(value)
    return (str(int(n)) if n in (0, 1) else value) + (" day" if n == 1 else " days")


def _first_pass(t: dict) -> str:
    f = t["first_pass"]
    if not f["scored"]:
        return _fig("–", "first-time pass")
    if not f["tracked"]:
        return _fig(
            "not tracked",
            f"first-time pass: too few items went through a test state in the last {TREND} sprints",
        )
    now = _pct(f["share"], 99 if f["returned"] else 100)
    before = f.get("before")
    previous = None if before is None else _pct(before, 99 if before < 1 else 100)
    return _fig(
        now,
        f"first-time pass (last 3 sprints, {len(f['returned'])} of {f['scored']} returned)",
        arrow=_arrow(now, previous, before is not None and f["share"] > before, t["windows"]["before"]),
    )


def _po_satisfaction(t: dict) -> str:
    po = t.get("po_satisfaction")
    if po is None:
        return _fig("–", "PO satisfaction")
    label, colour = PO_BANDS[po["score"]]
    chip = f'<div style="margin-top:4px"><span class="chip {colour}">{escape(label)}</span></div>'
    arrow = (
        ""
        if po["before"] is None or not po.get("before_sprint")
        else _arrow(str(po["score"]), str(po["before"]), po["score"] > po["before"], [po["before_sprint"]])
    )
    return _fig(f"{po['score']} <small>/ 5</small>", "PO satisfaction", arrow=arrow, extra=chip)


def _window_fig(t: dict, key: str, field: str, label: str, unit: str = "") -> str:
    value, before = t[key][field], t[key]["before"]
    is_build = key == "build"

    def fmt(v: float | None) -> tuple[str | None, str, float | None]:
        if v is None:
            return None, "–", None
        if is_build and 0 < v < 0.05:
            return "<0.1 day", "&lt;0.1 <small>day</small>", 0.0
        dec = _decimal(v)
        text = _day_count(dec) if unit else dec
        return text, re.sub(r" (days?)$", r" <small>\1</small>", text), float(dec)

    now_text, now_html, now_val = fmt(value)
    prev_text, _, prev_val = fmt(before)
    better = (
        now_val is not None
        and prev_val is not None
        and (now_val < prev_val if is_build else now_val > prev_val)
    )
    return _fig(
        now_html,
        label,
        arrow=_arrow(
            now_text or "–",
            prev_text,
            better,
            t["windows"]["before"],
            now_val=now_val,
            before_val=prev_val,
        ),
    )


def _build_fig(t: dict) -> str:
    b = t["build"]
    scored = b.get("scored")
    label = (
        f"build time, median (last 3 sprints, {b['n']} of {scored} measured)"
        if scored is not None and b.get("n", 0) < scored
        else "build time, median (last 3 sprints)"
    )
    return _window_fig(t, "build", "median", label, " days")


_METRIC_RENDERERS = {
    "planned": (
        lambda t: _fig(
            f"{len(t['delivered_planned'])} <small>of {len(t['planned'])}</small>",
            "planned work items delivered",
            True,
        ),
        lambda t, tr: (
            ["Planned work items delivered"] + [f"{s['delivered_planned']}/{s['planned']}" for s in tr]
        ),
    ),
    "delivered": (
        lambda t: _fig(str(len(t["delivered"])), "work items delivered in total"),
        lambda t, tr: ["Work items delivered in total"] + [str(s["delivered"]) for s in tr],
    ),
    "throughput": (
        lambda t: _window_fig(t, "throughput", "per10", "work items per 10 person-days (last 3 sprints)"),
        lambda t, tr: ["Work items per 10 PD"] + [_decimal(s["per10"]) for s in tr],
    ),
    "build_time": (
        _build_fig,
        lambda t, tr: ["Build time median (days)"] + [_build_trend(s["build"]) for s in tr],
    ),
    "first_pass": (
        _first_pass,
        lambda t, tr: (
            ["First-time pass"]
            + [
                "–"
                if s["first_pass"] is None
                else _pct(s["first_pass"], 99 if s["first_pass"] < 1.0 else 100)
                if t["first_pass"]["tracked"]
                else "not tracked"
                for s in tr
            ]
        ),
    ),
    "po_satisfaction": (
        _po_satisfaction,
        lambda t, tr: (
            ["PO satisfaction"]
            + [f"{s['po_satisfaction']}/5" if s.get("po_satisfaction") is not None else "–" for s in tr]
        ),
    ),
}


def _figs(t: dict, metrics=None) -> str:
    metrics = t.get("manager_metrics", DEFAULT_MANAGER_METRICS) if metrics is None else metrics
    return _tag("div", "".join(_METRIC_RENDERERS[m][0](t) for m in metrics), "figs") if metrics else ""


def _scope(t: dict) -> str:
    handed = t.get("handed_off") or ()
    parts = []
    if t["added"] or t["removed"]:
        parts.append(f"+{len(t['added'])} added / −{len(t['removed'])} removed mid-sprint")
    if handed:
        parts.append(f"−{len(handed)} handed off")
    changes = " · ".join(parts) if parts else "no changes mid-sprint"
    n = len(t["carry"])
    carry = (
        f"{n} planned work item{'' if n == 1 else 's'} carried over"
        if n
        else "no planned work items carried over"
    )
    other = t.get("other_unplanned") or ()
    suffix = f" · +{len(other)} other unplanned delivered" if other else ""
    return _tag("p", f"Scope: {changes} · {carry}{suffix}", "note")


def _flow(t: dict) -> str:
    f = t["flow"]
    if f is None:
        return ""
    states = f" ({escape(', '.join(f['states']))})" if f["states"] else ""
    sentence = (
        f"{_day_count(str(f['total']))} typical from start to done: "
        f"{f['building']}% building · {f['waiting']}% waiting{states} · {f['other']}% other"
    )
    bar = (
        '<div class="flow-bar" aria-hidden="true" style="display:flex;height:6px;border-radius:3px;overflow:hidden">'
        + "".join(
            f'<span style="flex:{f[k]};background:{color}"></span>'
            for k, color in (
                ("building", "var(--accent)"),
                ("waiting", "var(--warn)"),
                ("other", "var(--other)"),
            )
        )
        + "</div>"
    )
    return _tag("div", _tag("h3", "Where the time goes (last 6 sprints)") + _tag("p", sentence) + bar)


def _fold(summary: str, inner: str) -> str:
    return _tag("details", _tag("summary", escape(summary)) + inner)


def _summary(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) == 1:
        return _tag("p", escape(lines[0]))
    return _tag("ul", "".join(_tag("li", escape(line)) for line in lines))


def _carry(t: dict) -> str:
    held = sum(1 for c in t["carry"] if c["held"])
    rows = [
        [
            _tag("span", f"#{c['id']}", "id"),
            escape(c["title"] or ""),
            str(c["sprints"]),
            escape(c["state"]),
            _days(c["held"]) if c["held"] else "–",
            escape(c["reason"]) or "–",
        ]
        for c in t["carry"]
    ]
    if not rows:
        return _tag(
            "div",
            _tag("h3", "Planned items carried over (0)")
            + _tag("p", "No planned items carried over.", "note"),
            "carry-empty",
        )
    table = _table(["Work item", "Title", "Times carried", "At sprint end", "On Hold", "Reason"], rows)
    held_suffix = f" ({held} On Hold)" if held else ""
    return _fold(f"Planned items carried over ({len(rows)}){held_suffix}", table)


def _delivered(t: dict) -> str:
    items = t["delivered_items"]
    if not items:
        return _tag("p", "No work items delivered.", "note")
    late = sum(d["late"] for d in items)
    head = ["Work item", "Title", "Origin"] + (["Late"] if late else [])
    rows = [
        [
            _tag("span", f"#{d['id']}", "id"),
            escape(d["title"] or ""),
            escape(d.get("origin") or ("Planned" if d["planned"] else "Added")),
        ]
        + ([_tag("span", "Late", "chip amber") if d["late"] else ""] if late else [])
        for d in items
    ]
    late_suffix = f", {late} late" if late else ""
    return _fold(f"Delivered items ({len(items)}{late_suffix})", _table(head, rows))


def _trend_table(t: dict, metrics=None) -> str:
    tr = t["trend"]
    metrics = t.get("manager_metrics", DEFAULT_MANAGER_METRICS) if metrics is None else metrics
    rows = [_METRIC_RENDERERS[m][1](t, tr) for m in metrics]
    return _table([""] + [s["sprint"] for s in tr], [[r[0]] + [escape(c) for c in r[1:]] for r in rows])


def _exec_team(t: dict) -> str:
    """The manager_ card: highlights, stats, delivered and carried-over panels, trend; no RAG
    status and no per-person data."""
    parts = [_tag("div", _tag("h2", escape(t["team"])) + _capacity(t), "top")]
    summary, exec_note = t["notes"]["summary"], t["notes"]["exec_note"]
    if summary or exec_note:
        parts.append(
            _tag(
                "div",
                _tag("h3", "Delivery highlights")
                + (_summary(summary) if summary else "")
                + (_tag("p", escape(exec_note)) if exec_note else ""),
            )
        )
    metrics = t.get("manager_metrics", DEFAULT_MANAGER_METRICS)
    po = t.get("po_satisfaction") if "po_satisfaction" in metrics else None
    po_feedback = (
        _tag("p", f"PO feedback: {escape(po['comment'])}", "note") if po and po.get("comment") else ""
    )
    parts += [
        _tag("div", _tag("h3", "Delivery stats") + _figs(t, metrics) + _scope(t) + po_feedback),
        _flow(t) if t.get("show_flow", True) else "",
        _delivered(t),
        _carry(t),
    ]
    if metrics:
        parts.append(_fold(f"Delivery stats per sprint ({_last(len(t['trend']))})", _trend_table(t, metrics)))
    return _tag("article", "\n".join(parts), "squad")


def _late_footnote(teams: list[dict] | None) -> str:
    if not teams:
        return "Late = any delivered work item closed after its sprint end date."
    graces: list[tuple[str, int]] = []
    for t in teams:
        name = t.get("team", "")
        raw = t.get("late_grace_days", 0)
        graces.append((name if isinstance(name, str) else "", raw if valid_late_grace_days(raw) else 0))
    distinct = {g for _, g in graces}
    if distinct == {0}:
        return "Late = any delivered work item closed after its sprint end date."
    if len(distinct) == 1:
        n = next(iter(distinct))
        unit = "day" if n == 1 else "days"
        return (
            f"Late = closed after the last day of the grace window ({n} working {unit} "
            "after its sprint end date)."
        )
    if all(name.strip() for name, _ in graces):
        parts = [
            f"{escape(name)}: {'none' if g == 0 else f'{g} working ' + ('day' if g == 1 else 'days')}"
            for name, g in graces
        ]
        return f"Late = closed after its sprint end date beyond the team's grace window ({'; '.join(parts)})."
    return "Late = closed after its sprint end date beyond each team's configured working-day grace window."


def _footnote(dm: bool, teams: list[dict] | None = None, theme: Theme | None = None) -> str:
    has_po = False
    if dm:
        first = (
            "<b>Method.</b> Each team counts the work items of one level set in config.json: "
            "stories (backlog items), tasks, or a list of work item types. The figures per team "
            "are in the manager report. "
        )
        lines = [
            first + "A work item counts for a team when the team's engineers built it, or when nobody "
            "built it and the team held it through review or QA. Reviewing someone else's work does "
            "not count. Planned = in the sprint, open and owned by the team at the end of its first "
            "day; work that the team takes on later counts as added. Scope is set by the "
            "customer's product owner. A sprint gets credit for the work items closed while on its "
            "iteration, even after its end date. Cycle time = calendar days from the team's first owned "
            "active or protected work to done, inclusive (used for team cycle time and P85); Team vs rest "
            "of squad uses lifetime cycle time from first active for both groups, while open ages and "
            "operational signals start from the team's current contiguous ownership episode. The report shows the "
            "median and the 85th "
            "percentile (P85), not averages, so figures can differ from Azure DevOps widgets. Ages and "
            f"the status rule use the team's P85 over its last {TREND} sprints. "
            "First-time pass = share of delivered work items never sent back from a test state "
            "and never reopened, counted per team; “not tracked” means no item moved back and "
            f"fewer than half of the delivered items went through a test state in the last {TREND} "
            "sprints."
        ]
        lines.append(
            f"<b>Status rule</b> (a local convention, not an industry standard): GREEN = at least {round(GREEN_SHARE * 100)}% of "
            "planned work items delivered, not counting removed ones, and no carry-over older than the "
            "team's P85 (or no carry-over when P85 is unavailable); AMBER = one condition missed; RED = both missed, or a "
            f"work item waiting (in a waiting state or blocked) for more than {WAIT_RED_DAYS} working days."
        )
        lines.append(
            "<b>Running sprint.</b> Rows use the start of today in the configured time zone "
            "(end of yesterday). Working days count Monday–Friday through yesterday. Planned "
            "scope uses the end of the first day, clamped to that snapshot; added, removed and "
            "done use that snapshot too. There is no running carry-over or running status."
        )
        lines.append(
            "<b>Signals</b> (a local convention, not an industry standard): Stuck = waiting or On Hold "
            f"over {WAIT_RED_DAYS} working days, or older than P85 and carried in; Waiting = waiting or Blocked "
            f"over {WAIT_FLAG_DAYS} working days; On Hold = in a hold state; Chase = older than P85; No movement "
            f"= no board change for {STALE_DAYS} working days; Not started = still Proposed after working "
            f"day {NOT_STARTED_DAY}. Carry-over = unfinished planned item still on a sprint at sprint end "
            f"(red when carried {CARRIED_FLAG}+ sprints and older than P85). No work = available, not onboarding, "
            f"no sprint participation; Too much WIP = over {WIP_FLAG} in progress; Nothing delivered = no delivery in "
            "the closed sprint. On track = open without a signal; Done = delivered in the running sprint. "
            "Board hygiene & handoff notices (grey, non-actionable) cover items without a building state, "
            "external or cross-team handoffs, shared items, Proposed stories with active child tasks, "
            "reopened items, and protected-state takeovers without team building-state time. "
            "Handled = answered without worsening (carry-over rows also "
            "need a local reason in this folder); ↑ = higher severity, a new signal kind or a new sprint since "
            "the answer. Answers inherited from another report folder do not supply a carry-over reason; "
            "change or clear and re-enter the Answer to publish it."
        )
    else:
        enabled = (
            {m for t in teams for m in t.get("manager_metrics", DEFAULT_MANAGER_METRICS)}
            if teams
            else set(DEFAULT_MANAGER_METRICS)
        )
        show_flow = any(t.get("show_flow", True) for t in teams) if teams else True
        has_po = "po_satisfaction" in enabled
        first = (
            "<b>Method.</b> Each team counts its own agreed work item types, so figures are not "
            "comparable between teams. PD = person-days available after leave. "
        )
        lines = [
            first + "A work item counts for a team when the team's engineers built it, or when nobody "
            "built it and the team held it through review or QA. Reviewing someone else's work does "
            "not count. Planned = in the sprint, open and owned by the team at the end of its first "
            "day; work that the team takes on later counts as added. Scope is set by the "
            "customer's product owner. A sprint gets credit for work items closed while on its "
            f"iteration, even after its end date. {_late_footnote(teams)} "
            "Carried over = planned work items still open on this or a later sprint at sprint end; "
            "items added mid-sprint are excluded."
        ]
        tb = []
        if "throughput" in enabled:
            tb.append(
                "Work items per 10 person-days = delivered work items divided by available person-days "
                "after leave, times 10, pooled over the last 3 sprints."
            )
        if "build_time" in enabled:
            tb.append(
                "Build time = the team's active building time from first owned active work to the first "
                "test handoff or delivered close, excluding waiting, hold, Blocked, external active, and "
                "unassigned building gaps; the median of measured items delivered in the last 3 sprints."
            )
        if tb:
            lines.append(" ".join(tb))
        if "first_pass" in enabled:
            lines.append(
                "First-time pass = share of delivered work items never sent back from a test state "
                "and never reopened, pooled over the last 3 sprints; “not tracked” means no item moved "
                "back and fewer than half of the delivered items went through a test state in the "
                "last 6 sprints. – means no scored items; a return caps the display at 99%."
            )
        higher = [
            label
            for key, label in (("throughput", "throughput"), ("first_pass", "first-time pass"))
            if key in enabled
        ]
        better_parts = (["higher " + " or ".join(higher)] if higher else []) + (
            ["lower build time"] if "build_time" in enabled else []
        )
        if better_parts:
            arrows_label = "Delivery-metric arrows" if has_po else "Arrows"
            lines.append(
                f"{arrows_label} compare the last 3 sprints with the 3 before: the triangle follows the number; "
                f"green means better ({', '.join(better_parts)}), red worse. "
                "No arrow means a missing value or no change at displayed precision. Compare a team only "
                "with its own past. Arrows are a direction, not a verdict, especially with small samples."
            )
        if show_flow:
            lines.append(
                "Where the time goes = median calendar days touched from the team's start to done over the last "
                "6 sprints; percentages are shares of pooled elapsed time into building (the team's pre-first-test "
                "build), waiting (named states or Blocked) and other, including hold, external gaps and rework."
            )
        if has_po:
            lines.append(
                "PO satisfaction = product owner's 1–5 sprint rating recorded by the delivery manager "
                "(5 Very satisfied, 4 Satisfied, 3 Mixed, 2 Dissatisfied, 1 Very dissatisfied); its arrow "
                "compares with the most recent prior rated sprint in the last 6 sprints."
            )
        if teams and len(teams) > 1 and shared_roster_ids([t for t in teams if not t.get("missing")]):
            lines.append(
                "Some work items were credited to more than one team; do not sum delivered totals "
                "across teams without deduplicating work item IDs."
            )
    lines.append(
        "On Hold = days the work item spent in a hold state or tagged Blocked during the "
        "sprint; shown for context and not counted against the team."
    )
    figures_label = "Board figures" if has_po else "Figures"
    lines.append(
        f"{figures_label} are recomputed from the board history on every run and do not change for "
        "a closed sprint unless the history changes."
    )
    return _tag("div", "".join(_tag("p", line) for line in lines) + _brand_footer(theme), "foot")


def _teams(teams: list[dict]) -> list[str]:
    return [_missing(t) if t.get("missing") else _exec_team(t) for t in teams]


def render_manager(
    sprint_name: str,
    teams: list[dict],
    generated: datetime,
    board: str = "",
    theme: Theme | None = None,
) -> str:
    """Render closed-sprint results; `board` is the board data time."""
    title = f"{sprint_name} delivery summary"
    body = [_head(title, teams, generated, False, board, theme)]
    return _page(
        title,
        "\n".join(body + _teams(teams) + [_footnote(False, teams, theme)]),
        light=True,
        extra_css=MANAGER_CSS,
        theme=theme,
        report="manager",
    )


def link_ids(page: str, organization: str, project: str) -> str:
    """Turn every #123 in the text after </style> into a link to the Azure DevOps work item."""
    head, sep, body = page.partition("</style>")
    if not (organization and project and sep):
        return page
    base = escape(f"{organization.rstrip('/')}/{quote(project)}/_workitems/edit/")

    def _item_link(n: re.Match[str]) -> str:
        return f'<a href="{base}{n.group(1)}">#{n.group(1)}</a>'

    def link(m: re.Match[str]) -> str:
        return ">" + re.sub(r"(?<![\w&])#(\d+)\b", _item_link, m.group(1)) + "<"

    return head + sep + re.sub(r">([^<]+)<", link, body)


def _action_rank(row: dict) -> int:
    if row.get("handled"):
        return 3
    if row["level"] == "green":
        return 4 if row["open"] else 5
    return SEVERITY[row["level"]]


def _actions(result: dict) -> str:
    """Render the per-person action table, grouping each person's running-sprint Done items into one row."""
    rows = result["rows"]
    people = sorted(
        result["people"],
        key=lambda p: (min([3] + [_action_rank(r) for r in rows if r["person"] == p["name"]]), p["name"]),
    )
    body = []
    for person in people:
        mine = sorted(
            (r for r in rows if r["person"] == person["name"]),
            key=lambda r: (_action_rank(r), r["id"] is None, r["id"] or 0, r["badge"]),
        )
        who = (
            escape(person["name"])
            + "<br>"
            + _tag("span", f"{_num(person['available'])} / {_num(person['nominal'])} d available", "note")
        )
        if person["onboarding"]:
            who += " " + _tag("span", "onboarding", "chip wait")
        done = [r for r in mine if r["badge"] == "Done" and not r["open"] and not r.get("handled")]
        mine = [r for r in mine if r not in done] + ([{"done": done}] if done else [])
        for index, row in enumerate(mine or [None]):
            cell = f'<td rowspan="{max(1, len(mine))}">{who}</td>' if index == 0 else ""
            if row is None:
                cells = ["nothing open", "–", "–", "–", "–", "–"]
            elif "done" in row:
                done_count = f" ({len(done)})" if len(done) > 1 else ""
                cells = [
                    "<br>".join(escape(f"#{r['id']} {r['title']}") for r in done),
                    escape(", ".join(sorted({r["sprint"] for r in done}))),
                    f'<span class="chip green">Done{done_count}</span>',
                    "",
                    "",
                    "–",
                ]
            else:
                handled = row.get("handled")
                badge = "Handled" if handled else row["badge"] + (" ↑" if row.get("worse") else "")
                tooltip = ' title="worse since your answer"' if row.get("worse") and not handled else ""
                chip_cls = (
                    "grey"
                    if handled
                    else "track"
                    if row["level"] == "green" and row["open"]
                    else row["level"]
                )
                signal = f'<span class="chip {chip_cls}"{tooltip}>{escape(badge)}</span>'
                work = f"#{row['id']} {row['title']}" if row["id"] is not None else "–"
                cells = [
                    escape(work),
                    escape(row["sprint"]),
                    signal,
                    escape(row["problem"]),
                    escape(row.get("answer") or row["ask"]),
                    _days(row["age"]) if row["open"] else "–",
                ]
            body.append(_tag("tr", cell + "".join(_tag("td", c) for c in cells)))
    head = "".join(
        _tag("th", h) for h in ("Person", "Work item", "Sprint", "Signal", "Problem", "Action", "Age")
    )
    return _tag("div", _tag("table", _tag("thead", _tag("tr", head)) + _tag("tbody", "".join(body))), "tbl")


_NOTICE_BADGES: dict[NoticeKind, str] = {
    "no_build_state": "No build state",
    "external_handoff_ours": "External build",
    "external_handoff_away": "Handed off",
    "roster_handoff": "Team handoff",
    "shared_roster": "Shared item",
    "proposed_with_active_kids": "Proposed parent",
    "reopened": "Reopened",
    "closed_without_credit": "Closed without credit",
    "protected_without_build": "No team build time",
}
_CLI_NOTICE_TEXT: dict[NoticeKind, str] = {
    "closed_without_credit": (
        "closed with no building-state time attributed to {team} "
        "after continuous protected participation; delivery was not counted for {team}."
    ),
    "protected_without_build": (
        "continuous protected participation with no building-state time attributed to {team}; "
        "check whether the board state reflects actual work."
    ),
}


def _notices(notices: list[dict]) -> str:
    if not notices:
        return ""
    rows = [
        [
            _tag("span", f"#{n['id']}", "id"),
            escape(n.get("sprint", "")),
            _tag(
                "span",
                escape(_NOTICE_BADGES.get(n["kind"], n["kind"].replace("_", " ").capitalize())),
                "chip grey",
            ),
            escape(n["text"]),
        ]
        for n in notices
    ]
    return _fold(
        f"Board hygiene & handoff notices ({len(notices)})",
        _table(["Work item", "Sprint", "Notice", "Details"], rows),
    )


def _dm_team(t: dict) -> str:
    """Team name and closed-sprint status (the running sprint has none), last sprint's comparison, then current sprint."""
    st = t.get("status")
    chip = " " + _tag("span", escape(st["colour"]), "chip " + st["colour"]) if st else ""
    parts = [_tag("div", _tag("h2", escape(t["team"]) + chip), "top")]
    last = f"Last sprint: {t['sprint']['name']} ({_dates(t['sprint'])})" if t.get("sprint") else "Last sprint"
    parts.append(_tag("h3", escape(last)))
    if st:
        parts.append(_tag("p", escape((st["reason"] + (" (set by hand)" if st["manual"] else "")).strip())))
    r = t.get("rest")
    if r is None:
        message = (
            str(t["missing"]) if t.get("missing") else "No other delivered work items in this team's areas."
        )
        parts.append(_tag("p", escape(message), "note"))
    else:
        life = t.get("ours_lifetime") or t["cycle"]
        ours_wait = life["waiting_share"] if "waiting_share" in life else t["waiting_share"]
        rows = [
            [
                "<b>Team engineers</b>",
                str(t["capacity"]["engineers"]),
                str(len(t["delivered"])),
                _days(life["median"]),
                _days(life["p85"]),
                _pct(ours_wait),
            ],
            [
                "Rest of squad",
                str(r["assignees"]),
                str(r["delivered"]),
                _days(r["median"]),
                _days(r["p85"]),
                _pct(r["waiting_share"]),
            ],
        ]
        parts += [
            _table(
                [
                    "",
                    "Engineers",
                    "Work items delivered",
                    "Lifetime cycle median",
                    "Lifetime P85",
                    "Waiting share",
                ],
                rows,
            ),
            _tag(
                "p",
                "The two groups may pick up different kinds of work. Use this as context, not as a ranking.",
                "note",
            ),
        ]
    actions = t.get("actions", {"people": [], "rows": [], "current": None})
    current = actions["current"]
    if current:
        handed_str = f" · −{len(current['handed_off'])} handed off" if current.get("handed_off") else ""
        line = (
            f"{current['sprint']['name']} · day {current['day']} of {current['days']} working days · "
            f"planned done {len(current['delivered_planned'])} of {len(current['planned'])} · "
            f"+{len(current['added'])} added / −{len(current['removed'])} removed{handed_str} · "
            f"{len(current['held'])} On Hold · {len(current['waiting'])} waiting"
        )
        parts += [_tag("h3", "Current sprint"), _tag("p", escape(line), "meta")]
    elif actions.get("running_pending_note"):
        parts += [_tag("h3", "Current sprint"), _tag("p", escape(actions["running_pending_note"]), "note")]
    parts.append(_actions(actions))
    if notices := (actions.get("notices") or t.get("notices")):
        parts.append(_notices(notices))
    return _tag("article", "\n".join(parts), "squad")


def render_dm(
    sprint_name: str,
    teams: list[dict],
    generated: datetime,
    board: str = "",
    theme: Theme | None = None,
) -> str:
    title = f"{sprint_name} delivery review"
    notes = [
        _tag("li", escape(f"{t['team']}: {t['notes']['note']}"))
        for t in teams
        if t.get("notes", {}).get("note")
    ]
    body = [
        _head(title, teams, generated, True, board, theme),
        _tag(
            "div",
            _tag("h3", "Your notes for this sprint")
            + (_tag("ul", "".join(notes)) if notes else _tag("p", "No notes for this sprint.", "note")),
            "squad",
        ),
    ]
    body += [
        _missing(t)
        if t.get("missing")
        and not t.get("actions", {}).get("current")
        and not t.get("actions", {}).get("running_pending_note")
        else _dm_team(t)
        for t in teams
    ]
    return _page(
        title, "\n".join([*body, _footnote(True, theme=theme)]), light=True, theme=theme, report="dm"
    )


def render_person(person: Person, rows: list[dict], generated: datetime, theme: Theme | None = None) -> str:
    cells = []
    for r in rows:
        if r.get("available") is None:
            cells.append([escape(r["sprint"]), _tag("span", "not on the team", "note")] + ["–"] * 4)
        else:
            cells.append(
                [
                    escape(r["sprint"]),
                    f"{_num(r['available'])} / {_num(r['nominal'])}",
                    str(r["delivered"]),
                    str(r["in_progress"]),
                    _days(r["median"]),
                    _ids(r["items"]),
                ]
            )
    body = [
        _tag("p", "Private: delivery manager only", "private"),
        *_brand_title(person.name, theme),
        _tag("p", escape(f"Team {person.team} · last {len(rows)} sprints"), "meta"),
        _tag("p", f"generated {generated.strftime('%Y-%m-%d %H:%M %Z').strip()}", "meta"),
        _table(
            [
                "Sprint",
                "Days available",
                "Work items delivered",
                "In progress at end",
                "Median cycle",
                "Work items",
            ],
            cells,
        ),
        _tag(
            "div",
            _tag(
                "p",
                "This page lists what the board recorded, not an assessment. Cycle "
                "time = calendar days from the team's first owned work to done, inclusive.",
            )
            + _tag("p", "Per-person reporting may fall under local labour law and works-council rules.")
            + _brand_footer(theme),
            "foot",
        ),
    ]
    return _page(person.name, "\n".join(body), light=True, theme=theme, report="person")


def folder_name(name: str) -> str:
    return re.sub(r'[/\\:*?"<>|]', "-", name)


def report_folder(name: str) -> str:
    """Kebab-case folder name for a report: 'Sprints ended by 2026-11-07' -> 'sprints-ended-by-2026-11-07'."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "report"


def _warn(out, line: str) -> None:
    print(f"warning: {line}", file=out)


def _resolve_target_projects(d: str, selector: str | None, *, allow_all: bool) -> list[str] | None:
    if not os.path.isfile(os.path.join(d, "config.json")):
        raise ValueError(f"no config.json in {d}; run ledger init first")
    if (keys := project_keys(d)) is None:
        if selector is not None:
            raise ValueError("config.json has no 'projects' map; omit --project or configure projects")
        return None
    if selector is not None:
        if not (cleaned := selector.strip()):
            raise ValueError("--project must not be blank")
        if cleaned.lower() == "all":
            if not allow_all:
                raise ValueError("--project all is only supported on report; pass a single project name")
            return [*keys]
        return [find_project_key(keys, cleaned)]
    if len(keys) == 1:
        return [keys[0]]
    hint = "pass --project NAME or --project all" if allow_all else "pass --project NAME"
    raise ValueError(f"multiple projects configured in config.json ({', '.join(keys)}); {hint}")


def _load(args, client, out, project_key: str | None = None):
    """Config, people, board history, merged calendar leave by team.csv name (combining any
    duplicate calendar aliases), today and team names from team.csv, for `report` and `person`."""
    d = args.dir

    def warn(line: str) -> None:
        _warn(out, line)

    cfg = load_config(d, warn, project=project_key)
    runtime_dir = project_dir(d, project_key)
    people = read_team(os.path.join(runtime_dir, "team.csv"))
    teams = sorted({p.team for p in people if p.team})
    for team in teams:
        if not any(k.lower() == team.lower() and (v or {}).get("count") for k, v in cfg.teams.items()):
            loc = (
                f'projects.{project_key}.teams["{team}"].count'
                if project_key
                else f'"teams": {{"{team}": {{"count": "stories" or "tasks"}}}}'
            )
            _warn(
                out,
                f"team {team} in team.csv has no counting level in config.json; it counts stories (set {loc})",
            )
    for team in sorted(cfg.teams):
        if team.lower() not in {t.lower() for t in teams}:
            _warn(out, f"team {team} in config.json has no one in team.csv; it is not reported")
    today = date.fromisoformat(args.today) if args.today else date.today()
    if not cfg.vacations or not os.path.isfile(cfg.vacations):
        raise ValueError(f"team calendar not found: '{cfg.vacations}'; set \"vacations\" in config.json")
    if args.offline:
        data = load_cache(runtime_dir)
    else:
        if client is None:
            for k in ("organization", "project", "query"):
                if not getattr(cfg, k).strip():
                    raise ValueError(f"config.json: {k} is required for live board fetch")
        ado = client or Client(cfg.organization, cfg.project)
        emails = sorted({e for p in people for e in p.emails})
        known, sc = cached_ids(runtime_dir), cfg.state_categories
        raw = fetch(ado, cfg.query, emails, today, cfg.history_days, warn, known=known, state_categories=sc)
        data = save_cache(runtime_dir, raw, warn)
    vac = read_vacations(cfg.vacations, cfg.half_day_codes)
    names = [p.name for p in people]
    days_off: dict[str, dict[date, float]] = {}
    for cal, days in vac.days_off.items():
        target = resolve_name(cal, names, cfg.name_aliases)
        if target is None:
            vac.warnings.append(
                f"calendar name '{cal}' matches no one in team.csv; its leave is not "
                "counted (add it to name_aliases in config.json)"
            )
            continue
        mine = days_off.setdefault(target, {})
        for day, off in days.items():
            mine[day] = max(mine.get(day, 0.0), off)
    vac.warnings += [
        f"no calendar row for {p.name}; their leave is not counted"
        for p in people
        if p.name not in days_off and (p.left is None or p.left > today)
    ]
    for line in vac.warnings:
        _warn(out, line)
    vac.days_off = days_off
    return cfg, people, data, vac, today, teams


def _observation_bounds(data: dict, cfg, today: date, explicit_today: bool, out) -> tuple[int, int]:
    """Compute (obs_end, settle_bound) and emit cache monotonicity / rogue-future warnings."""
    tz = local_tz(cfg.timezone)
    raw_fetched = data.get("fetched")
    fetched_text = raw_fetched.strip() if isinstance(raw_fetched, str) else ""
    if not fetched_text:
        raise AdoError("cached board data is missing a 'fetched' timestamp", "run without --offline")
    try:
        # Legacy whole-second caches use +1_000_000 us for fetch_vis_bound so same-second revisions stay
        # visible, while settle_bound = min(trusted_fetched_us, obs_end) prevents premature settlement.
        bounds = compute_observation_bounds(fetched_text, today, tz, explicit_today)
    except ValueError as err:
        raise AdoError(
            f"cached board data has an invalid 'fetched' timestamp: {raw_fetched!r}",
            "run without --offline",
        ) from err
    hist_map = histories(data, cfg.not_delivered_reasons)
    for item_id, h in sorted(hist_map.items()):
        for msg in h.monotonic_warnings:
            _warn(out, msg)
        if rogue := h.rogue_future_count(bounds.fetch_vis_bound):
            _warn(
                out,
                f"work item #{item_id} has {rogue} revision{'' if rogue == 1 else 's'} "
                "after cached fetch time; excluded",
            )
    return bounds.obs_end, bounds.settle_bound


def _is_settled(sprint: dict, today: date, tz, settle_bound: int | None) -> bool:
    end = date.fromisoformat(sprint["end"])
    return end < today and (settle_bound is None or to_us(day_end(end, tz)) <= settle_bound)


def _partition_settled(
    sprints: list[dict],
    team: str,
    today: date,
    tz,
    settle_bound: int | None,
    warnings_out: list[str] | None,
) -> tuple[list[dict], bool]:
    """Partition ended sprints into settled and unsettled in one pass; warn on unsettled."""
    settled: list[dict] = []
    unsettled: list[dict] = []
    for s in sprints:
        if date.fromisoformat(s["end"]) < today:
            (settled if _is_settled(s, today, tz, settle_bound) else unsettled).append(s)
    if unsettled and warnings_out is not None:
        fallback = "using latest settled sprint" if settled else "no earlier settled sprint available"
        warnings_out.append(
            f"{team}: {unsettled[-1]['name']} ended after cached board data; "
            f"{fallback} (fetch fresh board data after the sprint ends)"
        )
    return settled, bool(unsettled)


def _no_sprint(data: dict, cfg, people: list[Person], team: str, obs_end: int | None = None) -> str:
    """Why a team has no ended sprint."""
    if cfg_root := iteration_root_of(cfg, team):
        it_map = {it["path"]: it for it in data.get("iterations") or () if it.get("path")}
        if not any(
            is_sprint(it) and matches_iteration_root(p, cfg_root, root_of_iteration(p, it_map))
            for p, it in it_map.items()
        ):
            return (
                f"No sprints matched: configured iteration_root '{cfg_root}' matched no sprints "
                "in the board cache; check config.json."
            )
    emails = {e.lower() for p in people if p.team.lower() == team.lower() for e in p.emails}
    hist_map = histories(data, cfg.not_delivered_reasons)
    if any(
        (row["assigned"] or "").lower() in emails
        for h in hist_map.values()
        for _, _, row in h.visible_events(obs_end)
    ):
        return "No ended sprint: none of the team's counted work items is on a sprint."
    n = sum(1 for p in people if p.team.lower() == team.lower() and not p.left)
    return (
        f"No work assigned: none of the team's {n} engineer{'' if n == 1 else 's'} has a work item assigned in the "
        f"board history (last {cfg.history_days} days)."
    )


def _pick(
    data,
    cfg,
    people,
    team_names,
    today,
    wanted,
    *,
    obs_end: int | None = None,
    settle_bound: int | None = None,
    warnings_out: list[str] | None = None,
    by_team: dict[str, list[dict]] | None = None,
) -> tuple:
    """(report name, {team: sprint or None}); without `wanted` each team gets its last settled
    ended sprint."""
    tz = local_tz(cfg.timezone)
    if by_team is None:
        by_team = {
            t: team_sprints(data, cfg, people, t, obs_end=obs_end, today=today, warnings_out=warnings_out)
            for t in team_names
        }
    if wanted:
        matches = [s for ss in by_team.values() for s in ss if s["name"] == wanted]
        if not matches:
            if any(
                s["name"] == wanted and date.fromisoformat(s["end"]) >= today
                for t in team_names
                for s in team_sprints(data, cfg, people, t, obs_end=obs_end)
            ):
                raise ValueError(f"sprint '{wanted}' has not ended before {today.isoformat()}")
            raise ValueError(f"no team has a sprint named '{wanted}'")
        if any(date.fromisoformat(s["end"]) >= today for s in matches):
            raise ValueError(f"sprint '{wanted}' has not ended before {today.isoformat()}")
        for s in matches:
            if not _is_settled(s, today, tz, settle_bound):
                raise AdoError(
                    f"cached board data ends before sprint {s['name']} finished",
                    "run without --offline after the sprint ends in the configured timezone",
                )
        return wanted, {
            t: next((s for s in reversed(ss) if s["name"] == wanted), None) for t, ss in by_team.items()
        }
    picked: dict[str, dict | None] = {}
    had_unsettled = False
    for t, ss in by_team.items():
        settled, has_unsettled = _partition_settled(ss, t, today, tz, settle_bound, warnings_out)
        had_unsettled = had_unsettled or has_unsettled
        picked[t] = settled[-1] if settled else None
    found = [s for s in picked.values() if s]
    if not found:
        if had_unsettled:
            return f"Sprints ended by {today.isoformat()}", picked
        raise ValueError(f"no sprint ended before {today.isoformat()}")
    names = {s["name"] for s in found}
    name = names.pop() if len(names) == 1 else f"Sprints ended by {max(s['end'] for s in found)}"
    return name, picked


def _resolve_theme(args, cfg, targets: tuple[str, ...], out) -> Theme | None:
    cli_theme = getattr(args, "theme", None)
    if cli_theme is not None:
        if not cli_theme.strip():
            raise ValueError("theme path must not be empty; use '--theme none' to disable")
        if cli_theme.strip().lower() == "none":
            return None
    if not any(t in cfg.theme_reports for t in targets):
        if cli_theme:
            _warn(
                out, f"theme_reports excludes {' and '.join(targets)}; --theme has no effect on this command"
            )
        return None
    raw, base = (cli_theme, os.getcwd()) if cli_theme is not None else (cfg.theme, args.dir)
    return load_theme(raw, base, args.dir, lambda line: _warn(out, line))


def _run_report_one(
    args, client: Client | None, out, explicit_today: bool = False, project_key: str | None = None
) -> int:
    """Generate manager_ and dm_ reports for one project."""
    runtime_dir = project_dir(args.dir, project_key)
    cfg, people, data, vac, today, team_names = _load(args, client, out, project_key=project_key)
    obs_end, settle_bound = _observation_bounds(data, cfg, today, explicit_today, out)
    if not cfg.test_states and any("first_pass" in metrics_of(cfg, team) for team in team_names):
        _warn(out, "no test states in config.json; first-time pass counts reopens only")
    sprint_warnings: list[str] = []
    try:
        by_team = {
            t: team_sprints(data, cfg, people, t, obs_end=obs_end, today=today, warnings_out=sprint_warnings)
            for t in team_names
        }
        name, picked = _pick(
            data,
            cfg,
            people,
            team_names,
            today,
            args.sprint,
            obs_end=obs_end,
            settle_bound=settle_bound,
            warnings_out=sprint_warnings,
            by_team=by_team,
        )
    finally:
        for line in sprint_warnings:
            _warn(out, line)
    theme = _resolve_theme(args, cfg, ("manager", "dm"), out)
    tz = local_tz(cfg.timezone)
    fetched_dt = parse_ts(data["fetched"]).astimezone(tz)
    source_label = "cached board from" if args.offline else "fetched board at"
    print(f"data: {source_label} {fetched_dt.strftime('%Y-%m-%d %H:%M')}", file=out)
    folder = os.path.join(runtime_dir, "reports", report_folder(name))
    notes_path = os.path.join(folder, "notes.md")
    notes = load_report_notes(runtime_dir, folder, picked, data["iterations"], lambda line: _warn(out, line))
    loaded_warnings = len(notes.warnings)
    today_s = today.isoformat()
    running = {
        t: None
        if args.sprint
        else next((s for s in reversed(by_team[t]) if s["start"] <= today_s <= s["end"]), None)
        for t in picked
    }
    teams = []
    actions = {}
    for team, sprint in picked.items():
        if sprint is not None:
            result = team_sprint(
                data,
                cfg,
                people,
                team,
                sprint,
                notes,
                vac.days_off,
                obs_end=obs_end,
                today=today,
                sprints=by_team[team],
            )
        else:
            if args.sprint:
                why = f"No sprint named {name}."
            elif any(
                date.fromisoformat(s["end"]) < today and not _is_settled(s, today, tz, settle_bound)
                for s in by_team[team]
            ):
                why = (
                    "No settled sprint: ended sprint finished after cached board data "
                    "(run without --offline to fetch fresh data)."
                )
            else:
                why = _no_sprint(data, cfg, people, team, obs_end=obs_end)
            result = {
                "team": team,
                "missing": why,
                "manager_metrics": metrics_of(cfg, team),
                "show_flow": show_flow_of(cfg, team),
                "late_grace_days": late_grace_days_of(cfg, team),
                "notes": {"note": notes.note.get(team, "")},
            }
        actions[team] = team_actions(
            data,
            cfg,
            people,
            team,
            result if sprint else None,
            running[team],
            today,
            vac.days_off,
            obs_end=obs_end,
            settle_bound=settle_bound,
        )
        result["actions"] = actions[team]
        teams.append(result)
    reconcile_notes(notes, actions, picked, today)
    for result in teams:
        if not result.get("missing"):
            reasons = carry_reasons(notes, result["team"])
            for carry in result["carry"]:
                carry["reason"] = reasons.get(carry["id"], "")
    write_report_notes(folder, notes)
    for s in {
        (t["sprint"]["name"], t["sprint"]["start"], t["sprint"]["end"]) for t in teams if not t.get("missing")
    }:
        if not any(date.fromisoformat(s[1]) <= d <= date.fromisoformat(s[2]) for d in vac.days):
            _warn(out, f"the calendar does not cover {s[0]} ({s[1]} to {s[2]}); leave is not counted")
    board = fetched_dt.strftime("%Y-%m-%d %H:%M %Z")
    generated = datetime.now().astimezone()
    paths, pages = [], []
    for prefix, render in (("manager", render_manager), ("dm", render_dm)):
        paths.append(os.path.join(folder, f"{prefix}_{today.isoformat()}.html"))
        active = theme if prefix in cfg.theme_reports else None
        pages.append(link_ids(render(name, teams, generated, board, active), cfg.organization, cfg.project))
        with open(paths[-1], "w", encoding="utf-8") as f:
            f.write(pages[-1])
    scan = re.sub(r"<style>.*?</style>", "", pages[0], count=1, flags=re.S)
    scan = re.sub(r'(<img class="brand-logo" )src="data:[^"]*"', r"\1", scan, count=1)
    manager = unescape(scan).lower()
    for term in sorted({t for p in people for t in [p.name, *p.emails]}):
        word = rf"(?<!\w){re.escape(term.lower())}(?!\w)"
        if (term.lower() in manager) if "@" in term else re.search(word, manager):
            _warn(out, f"manager file mentions {term}")
    for line in notes.warnings[loaded_warnings:]:
        _warn(out, line)
    for t in teams:
        if not t.get("missing") and not t["notes"]["summary"]:
            _warn(out, f"{t['team']} has no summary in notes.md; the manager card shows no highlights")
    for t in teams:
        if t.get("missing"):
            print(f"{t['team']}: {t['missing']}", file=out)
    print(f"Written:\n  {paths[0]}\n  {paths[1]}\n  {notes_path} (notes)", file=out)
    print(f"sprint: {name}\nnotes: {notes_path}", file=out)
    for t in sorted((t for t in teams if not t.get("missing")), key=lambda t: t["team"]):
        lines = [f"carry-over without note: #{c['id']} {c['title']}" for c in t["carry"] if not c["reason"]]
        lines += [
            f"worked on: #{w['id']} {w['title']} "
            f"({w.get('disposition') or ('delivered' if w['delivered'] else 'in progress')})"
            for w in t["worked_items"]
        ]
        for line in lines:
            print(f"{t['team']} {' '.join(line.split())}", file=out)
    for t in sorted(teams, key=lambda t: t["team"]):
        for n in t["actions"]["notices"]:
            if tmpl := _CLI_NOTICE_TEXT.get(n["kind"]):
                print(f"{t['team']} notice: #{n['id']} - {tmpl.format(team=t['team'])}", file=out)
    for t in teams:
        for row in t["actions"]["rows"]:
            if row["level"] in ("red", "amber") and not row.get("handled"):
                item = f" #{row['id']}" if row["id"] is not None else ""
                badge_text = row["badge"] + (" ↑" if row.get("worse") else "")
                line = f"{t['team']} action: {row['person']}{item} {badge_text} - {row['problem']}"
                print(" ".join(line.split()), file=out)
    return 0


def run_report(args, client: Client | None, out, explicit_today: bool = False) -> int:
    selector = getattr(args, "project", None)
    is_all = selector is not None and selector.strip().lower() == "all"
    if is_all and getattr(args, "sprint", None) is not None:
        raise ValueError("--sprint cannot be used with --project all; pass a single --project NAME")
    if args.today:
        date.fromisoformat(args.today)
    targets = _resolve_target_projects(args.dir, selector, allow_all=True)
    if targets is None or not is_all:
        key = None if targets is None else targets[0]
        if key is not None:
            print(f"project: {key}", file=out)
        return _run_report_one(args, client, out, explicit_today, project_key=key)
    failed = False
    for i, key in enumerate(targets):
        print(("\n" if i else "") + f"project: {key}", file=out)
        try:
            _run_report_one(args, client, out, explicit_today, project_key=key)
        except (AdoError, ValueError, OSError) as e:
            failed = True
            print(f"error: [{key}] {str(e).removeprefix(f'project {key}: ')}", file=out)
            if isinstance(e, AdoError) and e.next_step:
                print(f"next: {e.next_step}", file=out)
    return int(failed)


def run_person(args, client: Client | None, out, explicit_today: bool = False) -> int:
    targets = _resolve_target_projects(args.dir, getattr(args, "project", None), allow_all=False)
    project_key = None if targets is None else targets[0]
    if project_key is not None:
        print(f"project: {project_key}", file=out)
    runtime_dir = project_dir(args.dir, project_key)
    cfg, people, data, vac, today, _ = _load(args, client, out, project_key=project_key)
    obs_end, settle_bound = _observation_bounds(data, cfg, today, explicit_today, out)
    person = email_index(people).get(args.email.strip().lower())
    if person is None:
        raise ValueError(f"no one in team.csv has the email {args.email}")
    sw: list[str] = []
    sprints = team_sprints(data, cfg, people, person.team, obs_end=obs_end, today=today, warnings_out=sw)
    settled, _ = _partition_settled(sprints, person.team, today, local_tz(cfg.timezone), settle_bound, sw)
    for line in sw:
        _warn(out, line)
    theme = _resolve_theme(args, cfg, ("person",), out)
    rows = []
    for sprint in settled[-TREND:]:
        r = team_sprint(
            data,
            cfg,
            people,
            person.team,
            sprint,
            Notes(),
            vac.days_off,
            obs_end=obs_end,
            today=today,
            sprints=settled,
        )
        p = next((x for x in r["people"] if x["name"] == person.name), None)
        rows.append(
            {"sprint": sprint["name"]}
            if p is None
            else {
                "sprint": sprint["name"],
                "available": p["available"],
                "nominal": p["nominal"],
                "delivered": len(p["delivered"]),
                "in_progress": len(p["in_progress"]),
                "median": p["median"],
                "items": p["items"],
            }
        )
    path = os.path.join(
        runtime_dir, "people", f"person_{folder_name(person.name).replace(' ', '_')}_{today.isoformat()}.html"
    )
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(render_person(person, rows, datetime.now().astimezone(), theme=theme))
    print(f"Written:\n  {path}", file=out)
    return 0
