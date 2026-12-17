"""Azure DevOps access: WIQL, the work item REST APIs and the revisions cache."""

import http.client
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime

ADO_RESOURCE = "499b84ac-1321-427f-aa17-267ca6975798"
BATCH = 200
CACHE_FILE = os.path.join("cache", "revisions.json")
GUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
WORKERS = 8
ROW_KEYS = [
    "id",
    "rev",
    "changed",
    "type",
    "state",
    "category",
    "reason",
    "iteration",
    "area",
    "assigned",
    "parent",
    "title",
    "tags",
]
CACHE_KEYS = ("fetched", "levels", "iterations", "revisions", "parents")
CATEGORIES = ("Proposed", "InProgress", "Resolved", "Completed", "Removed")
AZ_TIMEOUT = 60
QUERY_FORMS = (
    "a saved query URL (.../_queries/query/<id>), a query id, a WIQL text starting "
    "with SELECT, or an area path"
)


class AdoError(Exception):
    def __init__(self, message: str, next_step: str = "", code: int = 0):
        super().__init__(message)
        self.next_step = next_step
        self.code = code


def az_token(run=subprocess.run) -> str:
    cmd = [
        "az",
        "account",
        "get-access-token",
        "--resource",
        ADO_RESOURCE,
        "--query",
        "accessToken",
        "-o",
        "tsv",
    ]
    try:
        res = run(cmd, capture_output=True, text=True, timeout=AZ_TIMEOUT)
    except FileNotFoundError as err:
        raise AdoError(
            "the Azure CLI (az) is not installed", "install the Azure CLI, then run: az login"
        ) from err
    except subprocess.TimeoutExpired as err:
        raise AdoError(
            f"az did not answer within {AZ_TIMEOUT} seconds",
            "run az login in a terminal, then try again",
        ) from err
    if res.returncode != 0:
        raise AdoError(f"could not get an Azure DevOps token: {(res.stderr or '').strip()}", "az login")
    return (res.stdout or "").strip()


def az_defaults(run=subprocess.run) -> tuple[str | None, str | None]:
    try:
        res = run(["az", "devops", "configure", "--list"], capture_output=True, text=True, timeout=AZ_TIMEOUT)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None, None
    if res.returncode != 0:
        return None, None
    found: dict[str, str] = {}
    for line in (res.stdout or "").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            found[key.strip().lower()] = value.strip()
    return found.get("organization") or None, found.get("project") or None


def _open(req: urllib.request.Request) -> str:
    """The decoded body; an HTTP error status raises AdoError with its code."""
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = " ".join(e.read().decode("utf-8", "replace")[:300].split())
        e.close()
        if e.code in (401, 403):
            raise AdoError(
                f"Azure DevOps refused the request (HTTP {e.code}): {detail}",
                "check that your account can read this project",
                e.code,
            ) from e
        raise AdoError(
            f"Azure DevOps returned HTTP {e.code} for {req.full_url}: {detail}",
            "check the query, organisation and project; for HTTP 429 or 5xx run again later",
            e.code,
        ) from e


def _request(method: str, url: str, body: dict | None, token: str) -> dict:
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in ("https", "http"):
        raise ValueError(f"unsupported Azure DevOps URL scheme in {url!r}; expected https:// or http://")
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    text = ""
    for attempt in range(3):
        try:
            text = _open(req)
            break
        except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
            if attempt == 2:
                raise AdoError(
                    f"could not reach Azure DevOps: {getattr(e, 'reason', e)}",
                    f"check your network connection: {url}",
                ) from e
            time.sleep(2 * (attempt + 1))
    try:
        return json.loads(text or "{}")
    except ValueError as err:
        raise AdoError(
            f"Azure DevOps answered {url} with a page that is not JSON (often a sign-in page)",
            "run az login again, then try again",
        ) from err


def az_http(run=subprocess.run) -> Callable:
    """An `http(method, url, body)` callable that gets the az token once and reuses it."""
    token: list[str] = []

    def http(method: str, url: str, body: dict | None = None) -> dict:
        if not token:
            token.append(az_token(run))
        return _request(method, url, body, token[0])

    return http


def lit(text: str) -> str:
    """Escape a value for an OData or WIQL single-quoted string literal."""
    return text.replace("'", "''")


def _chunks(items: list, size: int = BATCH):
    for i in range(0, len(items), size):
        yield items[i : i + size]


class Client:
    def __init__(self, org: str, project: str, http: Callable | None = None):
        self.org = org.rstrip("/")
        self.project = project
        self.http = http or az_http()

    def _base(self) -> str:
        return f"{self.org}/{urllib.parse.quote(self.project)}"

    def query_ids(self, query: str, since: date) -> list[int]:
        text = query.strip()
        guid = re.search(rf"/_queries/query(?:-edit)?/({GUID})", text) or re.fullmatch(rf"({GUID})", text)
        if not guid and re.match(r"(?i)https?://", text):
            raise ValueError(f"the query '{text}' is not a saved query URL; use {QUERY_FORMS}")
        if guid:
            res = self.http("GET", f"{self._base()}/_apis/wit/wiql/{guid.group(1)}?api-version=7.1", None)
        else:
            if not text.lower().startswith("select"):
                text = (
                    "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project "
                    f"AND [System.AreaPath] UNDER '{lit(text)}' AND [System.ChangedDate] >= '{since.isoformat()}'"
                )
            res = self.http("POST", f"{self._base()}/_apis/wit/wiql?api-version=7.1", {"query": text})
        ids = [w["id"] for w in res.get("workItems") or []]
        for rel in res.get("workItemRelations") or []:
            if rel.get("target"):
                ids.append(rel["target"]["id"])
        return sorted(set(ids))

    def _api(self, path: str) -> str:
        sep = "&" if "?" in path else "?"
        return f"{self._base()}/_apis/{path}{sep}api-version=7.1"

    def wiql(self, text: str) -> list[int]:
        res = self.http("POST", self._api("wit/wiql"), {"query": text})
        return [w["id"] for w in res.get("workItems") or []]

    def _revision_page(self, wid: int, skip: int) -> list[dict]:
        res = self.http("GET", self._api(f"wit/workitems/{wid}/revisions?$top={BATCH}&$skip={skip}"), None)
        return res.get("value") or []

    def revisions(self, wid: int) -> list[dict]:
        """Every revision of `wid`; none when the item is gone or unreadable (HTTP 403/404)."""
        out: list[dict] = []
        try:
            while True:
                page = self._revision_page(wid, len(out))
                out.extend(page)
                if len(page) < BATCH:
                    return out
        except AdoError as e:
            if e.code in (403, 404):
                return []
            raise

    def categories(self, wtype: str) -> dict[str, str]:
        q = urllib.parse.quote(wtype, safe="")
        try:
            res = self.http("GET", self._api(f"wit/workitemtypes/{q}/states"), None)
        except AdoError as e:
            if e.code == 404:
                return {}
            raise
        return {s["name"]: s.get("category") for s in res.get("value") or []}

    def iterations(self) -> list[dict]:
        """Dated iterations, with paths in the form work items use (no "Iteration" segment)."""
        root = self.http("GET", self._api("wit/classificationnodes/Iterations?$depth=20"), None)
        out: list[dict] = []

        def walk(node: dict) -> None:
            attrs = node.get("attributes") or {}
            if attrs.get("startDate") and attrs.get("finishDate"):
                parts = (node.get("path") or "").strip("\\").split("\\")
                out.append(
                    {
                        "path": "\\".join(parts[:1] + parts[2:]),
                        "name": node.get("name"),
                        "start": attrs["startDate"][:10],
                        "end": attrs["finishDate"][:10],
                    }
                )
            for child in node.get("children") or []:
                walk(child)

        walk(root)
        return out

    def titles(self, ids: list[int]) -> dict[str, str | None]:
        out: dict[str, str | None] = {}
        for chunk in _chunks(ids):
            res = self.http(
                "POST",
                self._api("wit/workitemsbatch"),
                {"ids": chunk, "fields": ["System.Title"], "errorPolicy": "omit"},
            )
            for item in res.get("value") or []:
                if item:
                    out[str(item["id"])] = (item.get("fields") or {}).get("System.Title")
        return out

    def levels(self) -> dict[str, list[str]]:
        res = self.http("GET", f"{self._base()}/_apis/work/processconfiguration?api-version=7.1", None)

        def names(key: str) -> list[str]:
            return [t["name"] for t in (res.get(key) or {}).get("workItemTypes") or []]

        return {"stories": names("requirementBacklog"), "tasks": names("taskBacklog")}


def _flatten(
    raw: dict, categories: dict[tuple[str, str], str], fallback: Mapping[str, str] | None = None
) -> dict:
    f = raw.get("fields") or {}
    assigned = (f.get("System.AssignedTo") or {}).get("uniqueName")
    tags = f.get("System.Tags")
    wtype, state = f.get("System.WorkItemType"), f.get("System.State")
    cat = categories.get((wtype, state)) if isinstance(wtype, str) and isinstance(state, str) else None
    if cat is None and fallback and isinstance(state, str) and state.strip():
        cat = fallback.get(state.strip().lower())
    return {
        "id": raw["id"],
        "rev": raw["rev"],
        "changed": f.get("System.ChangedDate"),
        "type": wtype,
        "state": state,
        "category": cat,
        "reason": f.get("System.Reason"),
        "iteration": f.get("System.IterationPath"),
        "area": f.get("System.AreaPath"),
        "assigned": assigned.lower() if assigned else None,
        "parent": f.get("System.Parent"),
        "title": f.get("System.Title"),
        "tags": [t.strip() for t in tags.split(";") if t.strip()] if tags else [],
    }


def check_rows(data: dict) -> None:
    """Raise AdoError when a revision row lacks a field or has an unknown state category."""
    bad: dict[tuple[str, str, str | None, bool], list[object]] = {}
    for r in data["revisions"]:
        for key in ROW_KEYS:
            if key not in r:
                raise AdoError(
                    f"the revisions lack the field '{key}' (work item {r.get('id')})",
                    "check that the revisions return every field and run init again",
                )
        cat = r["category"]
        if not isinstance(cat, str) or cat not in CATEGORIES:
            st = r["state"]
            if st is None:
                st_label, mappable = "(missing state)", False
            elif isinstance(st, str) and not st.strip():
                st_label, mappable = "(blank state)", False
            else:
                st_label, mappable = f"'{st}'", isinstance(st, str)
            row_key = (str(r["type"]), st_label, None if cat is None else str(cat), mappable)
            ids = bad.setdefault(row_key, [])
            if len(ids) < 3 and r["id"] not in ids:
                ids.append(r["id"])
    if not bad:
        return
    entries = [
        f"{st} ({wt}{'' if cat is None else f", category '{cat}'"}, e.g. {', '.join(f'#{i}' for i in ids)})"
        for (wt, st, cat, _), ids in bad.items()
    ]
    prefix = "unmapped work item states" if all(k[2] is None for k in bad) else "unknown state categories"
    next_step = (
        'map each state in config.json under "state_categories" or pass --state-category '
        f'"STATE=CATEGORY" to init (categories: {", ".join(CATEGORIES)})'
        if any(k[3] for k in bad)
        else f"check that each revision has a valid state; expected one of: {', '.join(CATEGORIES)}"
    )
    raise AdoError(f"{prefix}: {'; '.join(entries)}", next_step)


def fetch(
    client: Client,
    query: str,
    emails: list[str],
    today: date,
    history_days: int = 200,
    warn: Callable[[str], None] = lambda line: None,
    known: Sequence[int] = (),
    state_categories: Mapping[str, str] | None = None,
) -> dict:
    """Revisions of the query's items, items assigned to `emails` since `history_days` before
    `today`, the `known` (cached) items, direct children of those merged items, and parent items
    of unlisted Bugs (to resolve Bug counting level); raises AdoError when nothing comes back.
    "requested" lists every id asked for, for save_cache."""
    started = datetime.now(UTC)
    since = date.fromordinal(today.toordinal() - history_days)
    query_ids = set(client.query_ids(query, since))
    ever_ids: set[int] = set()
    scope = "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project AND "
    for chunk in _chunks(sorted(emails), 20):
        ever = " OR ".join(f"[System.AssignedTo] EVER '{lit(e)}'" for e in chunk)
        ever_ids.update(client.wiql(f"{scope}[System.ChangedDate] >= '{since.isoformat()}' AND ({ever})"))
    expand_roots = query_ids | ever_ids
    ids = set(expand_roots) | set(known)
    for chunk in _chunks(sorted(expand_roots)):
        ids.update(client.wiql(scope + f"[System.Parent] IN ({','.join(map(str, chunk))})"))
    bug_parents: list[int] = []
    with ThreadPoolExecutor(WORKERS) as pool:
        raws = [r for revs in pool.map(client.revisions, sorted(ids)) for r in revs]
        if not raws:
            raise AdoError(
                "the query returned no work items", "check the query and your access to its area paths"
            )
        levels = client.levels()
        if "Bug" not in set(levels.get("stories") or ()) | set(levels.get("tasks") or ()):
            all_bug_parents = {
                p
                for r in raws
                if (f := r.get("fields") or {}).get("System.WorkItemType") == "Bug"
                and isinstance(p := f.get("System.Parent"), int)
            }
            bug_parents = sorted(all_bug_parents - ids)
            if bug_parents:
                ids.update(bug_parents)
                raws.extend(r for revs in pool.map(client.revisions, bug_parents) for r in revs)
            expand_bp = sorted((all_bug_parents - expand_roots) & {r["id"] for r in raws})
            extra_kids: set[int] = set()
            for chunk in _chunks(expand_bp):
                extra_kids.update(client.wiql(scope + f"[System.Parent] IN ({','.join(map(str, chunk))})"))
            if new_kids := sorted(extra_kids - ids):
                ids.update(new_kids)
                raws.extend(r for revs in pool.map(client.revisions, new_kids) for r in revs)
    wtypes = ((r.get("fields") or {}).get("System.WorkItemType") for r in raws)
    types = sorted({t for t in wtypes if isinstance(t, str) and t.strip()})
    api_cats = {
        (t, s): cat
        for t in types
        for s, cat in client.categories(t).items()
        if isinstance(s, str) and cat in CATEGORIES
    }
    observed: dict[str, set[str]] = {}
    for (_, s), cat in api_cats.items():
        if key := s.strip().lower():
            observed.setdefault(key, set()).add(cat)
    fallback = {s: next(iter(cs)) for s, cs in observed.items() if len(cs) == 1}
    fallback.update(
        (k.strip().lower(), v)
        for k, v in (state_categories or {}).items()
        if isinstance(k, str) and k.strip()
    )
    rows = [_flatten(raw, api_cats, fallback) for raw in raws]
    rows.sort(key=lambda r: (r["id"], r["rev"]))
    found = {r["id"] for r in rows}

    def _sample(xs: list[int]) -> str:
        return ", ".join(f"#{i}" for i in xs[:5]) + (", ..." if len(xs) > 5 else "")

    missing = query_ids - found - set(known)
    if missing:
        warn(
            f"{len(missing)} work items from the query returned no history (possible area-path permission "
            "gaps)"
        )
    gone = sorted(set(known) - found)
    if gone:
        warn(
            f"{len(gone)} saved work items returned no history and were dropped (deleted or no longer "
            f"readable): {_sample(gone)}"
        )
    missing_bug_parents = sorted(set(bug_parents) - found)
    if missing_bug_parents:
        warn(
            f"{len(missing_bug_parents)} parent work items of unlisted Bugs returned no history "
            f"(Bug counting level may default to stories): {_sample(missing_bug_parents)}"
        )
    missing_expanded = sorted((ids - found) - query_ids - set(known) - set(bug_parents))
    if missing_expanded:
        warn(
            f"{len(missing_expanded)} expanded child or assigned work items returned no history "
            f"(possible area-path permission gaps): {_sample(missing_expanded)}"
        )
    iterations = client.iterations()
    iterations.sort(key=lambda i: (i["start"], i["path"]))
    parents = client.titles(sorted({r["parent"] for r in rows if r["parent"] is not None}))
    data = {
        "fetched": started.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "levels": levels,
        "iterations": iterations,
        "revisions": rows,
        "parents": parents,
        "requested": sorted(ids),
    }
    check_rows(data)
    return data


def cache_path(dir: str) -> str:
    return os.path.join(dir, CACHE_FILE)


def _merge(old: dict, new: dict, requested: set) -> dict:
    """`new` over `old`. An item in `new` or in `requested` takes its rows from `new` only, so a
    requested item with no rows (deleted, unreadable) is dropped; other old items stay. Old
    iterations stay only while a revision still uses their path. Parents by id; levels and the
    fetch time from `new`."""
    replaced = requested | {r["id"] for r in new["revisions"]}
    revs = [r for r in old["revisions"] if r["id"] not in replaced] + new["revisions"]
    used = {r["iteration"] for r in revs}
    its = {i["path"]: i for i in old["iterations"] if i["path"] in used}
    its.update((i["path"], i) for i in new["iterations"])
    return {
        "fetched": new["fetched"],
        "levels": new["levels"],
        "iterations": sorted(its.values(), key=lambda i: (i["start"], i["path"])),
        "revisions": sorted(revs, key=lambda r: (r["id"], r["rev"])),
        "parents": {**old["parents"], **new["parents"]},
    }


def cached_ids(dir: str) -> list[int]:
    """Work item ids in the cache in `dir`; none when it is missing or unreadable."""
    try:
        return sorted({r["id"] for r in load_cache(dir)["revisions"]})
    except AdoError:
        return []


def save_cache(dir: str, data: dict, warn: Callable[[str], None] = lambda line: None) -> dict:
    """Merge `data` into the cache in `dir` (an unreadable cache is replaced, with a warning);
    return the result."""
    path = cache_path(dir)
    data = dict(data)
    requested = set(data.pop("requested", ()))
    if os.path.exists(path):
        try:
            data = _merge(load_cache(dir), data, requested)
        except AdoError:
            warn(
                "the saved board data was unreadable and has been replaced; older sprints may "
                "have lost history"
            )
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)
    return data


def load_cache(dir: str) -> dict:
    path = cache_path(dir)
    if not os.path.exists(path):
        raise AdoError(f"no cache at {path}", "run without --offline")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        missing = [k for k in CACHE_KEYS if k not in data]
        if missing:
            raise AdoError(f"the cache lacks {', '.join(missing)}")
        check_rows(data)
    except (ValueError, AdoError) as e:
        raise AdoError(f"the cache at {path} is unreadable: {e}", "run without --offline") from e
    return data
