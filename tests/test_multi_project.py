import csv
import io
import json
import os
import tempfile
import unittest
import zipfile
from argparse import Namespace
from copy import deepcopy
from datetime import UTC, date, datetime
from pathlib import Path
from unittest import mock

from ledger import cli, render, setup
from ledger.ado import CACHE_FILE, AdoError
from ledger.config import (
    CONFIG_FILE,
    Config,
    Person,
    load_config,
    project_dir,
    project_keys,
    read_raw_config,
    read_team,
    save_config,
    validate_project_key,
    write_team,
)
from tests.fixture import Board
from tests.test_xlsx import build_workbook, calendar_rows

ARI = "ari@vendor.example"
BEA = "bea@vendor.example"
CAM = "cam@vendor.example"
MAYA = "maya.r@vendor.example"
JOHN = "john.doe@vendor.example"
ORG_ONE = "https://dev.azure.com/acme-one"
ORG_TWO = "https://dev.azure.com/acme-two"


def _make_calendar(path: Path, people_rows: list[tuple[str, str]]) -> str:
    rows = calendar_rows()
    for row_idx in list(rows):
        if row_idx >= 4:
            del rows[row_idx]
    for offset, (name, squad) in enumerate(people_rows):
        rows[4 + offset] = {4: name, 3: squad}
    build_workbook(str(path), rows, ["G2:AJ2", "AK2:BO2"])
    return str(path)


def _write_corrupt_deflate_xlsx(path: Path) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/workbook.xml", "<workbook>" + "x" * 200 + "</workbook>")
    raw = bytearray(path.read_bytes())
    with zipfile.ZipFile(path) as z:
        info = z.getinfo("xl/workbook.xml")
        extra_len = int.from_bytes(raw[info.header_offset + 28 : info.header_offset + 30], "little")
        data_offset = info.header_offset + 30 + len(info.filename.encode("utf-8")) + extra_len
    # First compressed byte with BTYPE=11 triggers zlib.error on decompression
    raw[data_offset] = 0x06
    path.write_bytes(bytes(raw))


def _write_cache(runtime_dir: Path, data: dict) -> None:
    cache = runtime_dir / CACHE_FILE
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(data), encoding="utf-8")


def _simple_board(
    email: str,
    *,
    sprint: str = "Sprint 1",
    start: str = "2026-10-26",
    end: str = "2026-11-06",
    item_id: int = 101,
    title: str = "Delivered story",
    closed_at: str = "2026-11-05 15:00",
    area: str = "Proj\\Alfa",
) -> Board:
    b = Board().sprint(sprint, start, end)
    b.item(item_id, title=title, area=area).at(
        f"{start} 09:00", state="Active", iteration=f"Proj\\{sprint}", assigned=email
    ).at(closed_at, state="Closed")
    return b


class _QueryRoutingClient:
    """Single fake ADO client routing fetch() calls by query name without client-dict branching."""

    def __init__(self, datasets: dict[str, dict]):
        self.datasets = datasets
        self.queries_seen: list[str] = []
        self._active: dict | None = None

    def query_ids(self, query: str, since) -> list[int]:
        self.queries_seen.append(query)
        self._active = self.datasets[query]
        return list(self._active["ids"])

    def wiql(self, text: str) -> list[int]:
        return []

    def revisions(self, wid: int) -> list[dict]:
        assert self._active is not None
        return [r for r in self._active["revisions"] if r["id"] == wid]

    def categories(self, wtype: str) -> dict[str, str]:
        return {"New": "Proposed", "Active": "InProgress", "Closed": "Completed"}

    def levels(self) -> dict[str, list[str]]:
        return {"stories": ["User Story"], "tasks": ["Task"]}

    def iterations(self) -> list[dict]:
        assert self._active is not None
        return list(self._active["iterations"])

    def titles(self, ids: list[int]) -> dict[str, str | None]:
        return {}


def _raw_rev(wid: int, rev: int, *, changed: str, state: str, assigned: str, title: str, sprint: str) -> dict:
    return {
        "id": wid,
        "rev": rev,
        "fields": {
            "System.ChangedDate": changed,
            "System.WorkItemType": "User Story",
            "System.State": state,
            "System.Reason": "Completed" if state == "Closed" else "Implementation started",
            "System.IterationPath": f"Proj\\{sprint}",
            "System.AreaPath": "Proj\\Alfa",
            "System.Parent": None,
            "System.Title": title,
            "System.Tags": None,
            "System.AssignedTo": {"uniqueName": assigned},
        },
    }


class MultiProjectConfigTest(unittest.TestCase):
    def test_single_project_config_unchanged_and_rejects_project_arg(self):
        with tempfile.TemporaryDirectory() as d:
            save_config(
                d,
                Config(
                    organization=ORG_ONE,
                    project="AdoProjectOne",
                    query="Proj\\Alfa",
                    timezone="Europe/Zurich",
                    teams={"ALFA": {"count": "stories"}},
                ),
            )
            self.assertIsNone(project_keys(d))
            cfg = load_config(d)
            self.assertEqual(
                (cfg.organization, cfg.project, cfg.query), (ORG_ONE, "AdoProjectOne", "Proj\\Alfa")
            )
            with self.assertRaises(ValueError) as cm:
                load_config(d, project="PROJ-1")
            self.assertIn("no 'projects'", str(cm.exception))

    def test_multi_project_keys_order_lookup_and_requires_project_arg(self):
        with tempfile.TemporaryDirectory() as d:
            save_config(
                d,
                {
                    "organization": ORG_ONE,
                    "timezone": "Europe/Zurich",
                    "projects": {
                        "PROJ-2": {"project": "AdoProjectTwo", "query": "Q2"},
                        "PROJ-1": {"project": "AdoProjectOne", "query": "Q1"},
                        "Proj.3_a": {"project": "AdoProjectThree", "query": "Q3"},
                    },
                },
            )
            self.assertEqual(project_keys(d), ["PROJ-2", "PROJ-1", "Proj.3_a"])
            self.assertEqual(project_dir(d, None), d)
            self.assertEqual(project_dir(d, "PROJ-1"), os.path.join(d, "projects", "proj-1"))

            with self.assertRaises(ValueError) as cm:
                load_config(d)
            self.assertIn("multi-project mode", str(cm.exception))

            cfg = load_config(d, project="proj-1")
            self.assertEqual((cfg.project, cfg.query, cfg.organization), ("AdoProjectOne", "Q1", ORG_ONE))

            with self.assertRaises(ValueError) as cm:
                load_config(d, project="NOPE")
            self.assertIn("PROJ-2, PROJ-1, Proj.3_a", str(cm.exception))

    def test_forbidden_top_level_keys_rejected(self):
        for key, value in (
            ("project", "AdoProjectOne"),
            ("query", "Q1"),
            ("staff", "staff.txt"),
            ("teams", {"ALFA": {"count": "stories"}}),
        ):
            with self.subTest(forbidden_key=key), tempfile.TemporaryDirectory() as d:
                save_config(
                    d,
                    {
                        "organization": ORG_ONE,
                        key: value,
                        "projects": {"PROJ-1": {"project": "AdoProjectOne", "query": "Q1"}},
                    },
                )
                with self.assertRaises(ValueError) as cm:
                    project_keys(d)
                self.assertIn(key, str(cm.exception))
                with self.assertRaises(ValueError):
                    load_config(d, project="PROJ-1")

    def test_key_validation_and_projects_shape(self):
        for bad in ("PROJ 1", "-bad", "../escape", "", "a" * 65, ".dot", "a/b", "a\\b", "all", "ALL", "All"):
            with self.subTest(bad_key=bad):
                with self.assertRaises(ValueError):
                    validate_project_key(bad)
                with tempfile.TemporaryDirectory() as d:
                    save_config(d, {"projects": {bad: {"project": "P", "query": "Q"}}})
                    with self.assertRaises(ValueError):
                        project_keys(d)

        for good in ("a", "A" * 64, "PROJ-1.a_2"):
            with self.subTest(good_key=good):
                self.assertEqual(validate_project_key(good), good)

        with tempfile.TemporaryDirectory() as d:
            save_config(d, {"projects": {"PROJ-1": {}, "proj-1": {}}})
            with self.assertRaises(ValueError) as cm:
                project_keys(d)
            self.assertIn("duplicate project", str(cm.exception))

        for bad_projects in ([], "PROJ-1", None, 42):
            with self.subTest(bad_projects=bad_projects), tempfile.TemporaryDirectory() as d:
                save_config(d, {"projects": bad_projects})
                with self.assertRaises(ValueError):
                    project_keys(d)
                with self.assertRaises(ValueError):
                    project_keys(d, allow_empty=True)

        with tempfile.TemporaryDirectory() as d:
            save_config(d, {"projects": {}})
            with self.assertRaises(ValueError):
                project_keys(d)
            self.assertEqual(project_keys(d, allow_empty=True), [])

        for bad_entry in ("not-a-dict", ["list"], {"projects": {"SUB": {}}}):
            with self.subTest(bad_entry=bad_entry), tempfile.TemporaryDirectory() as d:
                save_config(d, {"projects": {"PROJ-1": bad_entry}})
                with self.assertRaises(ValueError) as cm:
                    load_config(d, project="PROJ-1")
                self.assertTrue(str(cm.exception).startswith("project PROJ-1: "), str(cm.exception))

    def test_inheritance_merge_unknown_keys_and_sibling_error_isolation(self):
        with tempfile.TemporaryDirectory() as d:
            save_config(
                d,
                {
                    "organization": ORG_ONE,
                    "timezone": "Europe/Zurich",
                    "vacations": "/shared/vac.xlsx",
                    "theme": "brand/",
                    "theme_reports": ["manager"],
                    "manager_metrics": ["planned", "delivered"],
                    "late_grace_days": 1,
                    "waiting_states": ["In Review", "Waiting QA"],
                    "state_categories": {"Legacy Review": "Proposed", "Top Old": "Completed"},
                    "name_aliases": {"Shared Cal": "Ari Pine", "Overlap": "Top Person"},
                    "squad_teams": {"Core": "ALFA", "Shared": "TOP_TEAM"},
                    "unknown_top": True,
                    "projects": {
                        "PROJ-1": {
                            "project": "AdoProjectOne",
                            "query": "Q1",
                            "staff": "/p1/staff.txt",
                            "organization": ORG_TWO,
                            "late_grace_days": 3,
                            "waiting_states": ["Blocked QA"],
                            "state_categories": {"legacy review": "InProgress", "Local Cut": "Removed"},
                            "name_aliases": {"Overlap": "Proj Person", "Local Cal": "Bea Cedar"},
                            "squad_teams": {"Shared": "PROJ_TEAM", "Sub": "BETA"},
                            "teams": {"ALFA": {"count": "stories"}},
                            "unknown_proj": 123,
                        },
                        "PROJ-EMPTY": {
                            "project": "AdoProjectTwo",
                            "query": "Q2",
                            "waiting_states": [],
                            "teams": {"ALFA": {"count": "tasks"}},
                        },
                        "BAD-TZ": {
                            "project": "AdoBadTz",
                            "query": "Q3",
                            "timezone": "Mars/Base",
                        },
                        "BAD-COUNT": {
                            "project": "AdoBadCount",
                            "query": "Q4",
                            "teams": {"ALFA": {"count": "epics"}},
                        },
                    },
                },
            )
            self.assertEqual(project_keys(d), ["PROJ-1", "PROJ-EMPTY", "BAD-TZ", "BAD-COUNT"])

            warnings: list[str] = []
            cfg1 = load_config(d, warn=warnings.append, project="PROJ-1")
            self.assertEqual(cfg1.organization, ORG_TWO)
            self.assertEqual(cfg1.timezone, "Europe/Zurich")
            self.assertEqual(cfg1.vacations, "/shared/vac.xlsx")
            self.assertEqual(cfg1.theme, "brand/")
            self.assertEqual(cfg1.manager_metrics, ["planned", "delivered"])
            self.assertEqual(cfg1.late_grace_days, 3)
            self.assertEqual(cfg1.waiting_states, ["Blocked QA"])
            self.assertEqual(
                cfg1.state_categories,
                {"Top Old": "Completed", "legacy review": "InProgress", "Local Cut": "Removed"},
            )
            self.assertEqual(
                cfg1.name_aliases,
                {"Shared Cal": "Ari Pine", "Overlap": "Proj Person", "Local Cal": "Bea Cedar"},
            )
            self.assertEqual(
                cfg1.squad_teams,
                {"Core": "ALFA", "Shared": "PROJ_TEAM", "Sub": "BETA"},
            )
            self.assertTrue(any("unknown_top" in w and "unknown_proj" in w for w in warnings), warnings)

            # Explicit empty list overrides inherited non-empty list
            cfg_empty = load_config(d, project="PROJ-EMPTY")
            self.assertEqual(cfg_empty.waiting_states, [])
            self.assertEqual(cfg_empty.organization, ORG_ONE)

            # Bad sibling projects fail with 'project <KEY>:' prefix without breaking PROJ-1
            with self.assertRaises(ValueError) as cm_tz:
                load_config(d, project="BAD-TZ")
            self.assertTrue(str(cm_tz.exception).startswith("project BAD-TZ: "), str(cm_tz.exception))

            with self.assertRaises(ValueError) as cm_cnt:
                load_config(d, project="BAD-COUNT")
            self.assertTrue(str(cm_cnt.exception).startswith("project BAD-COUNT: "), str(cm_cnt.exception))

    def test_invalid_alias_and_squad_maps_rejected(self):
        for field in ("name_aliases", "squad_teams"):
            for bad_map in (["not-a-dict"], {"Key": 123}, "string"):
                for level in ("top", "proj"):
                    with (
                        self.subTest(field=field, bad_map=bad_map, level=level),
                        tempfile.TemporaryDirectory() as d,
                    ):
                        raw: dict = {"projects": {"PROJ-1": {"project": "P", "query": "Q"}}}
                        if level == "top":
                            raw[field] = bad_map
                        else:
                            raw["projects"]["PROJ-1"][field] = bad_map
                        save_config(d, raw)
                        with self.assertRaises(ValueError) as cm:
                            load_config(d, project="PROJ-1")
                        self.assertTrue(str(cm.exception).startswith("project PROJ-1: "), str(cm.exception))

    def test_state_categories_multi_project_validation_no_masking(self):
        for bad in (
            None,
            ["not-a-dict"],
            {"Legacy": "Bogus"},
            {"": "InProgress"},
            {"Dup": "Proposed", "dup": "InProgress"},
        ):
            for level in ("top", "proj"):
                with (
                    self.subTest(bad=bad, level=level),
                    tempfile.TemporaryDirectory() as d,
                ):
                    raw: dict = {
                        "state_categories": {"Legacy": "InProgress"},
                        "projects": {
                            "PROJ-1": {
                                "project": "P",
                                "query": "Q",
                                "state_categories": {"Legacy": "Completed"},
                            },
                            "PROJ-OK": {"project": "P2", "query": "Q2"},
                        },
                    }
                    if level == "top":
                        raw["state_categories"] = bad
                    else:
                        raw["projects"]["PROJ-1"]["state_categories"] = bad
                    save_config(d, raw)
                    with self.assertRaises(ValueError) as cm:
                        load_config(d, project="PROJ-1")
                    self.assertTrue(str(cm.exception).startswith("project PROJ-1: "), str(cm.exception))
                    if level == "proj":
                        self.assertEqual(
                            load_config(d, project="PROJ-OK").state_categories,
                            {"Legacy": "InProgress"},
                        )

    def test_atomic_save_config_for_config_and_dict(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "nested", "work")
            save_config(d, Config(organization=ORG_ONE, project="AdoProjectOne", query="Q1"))
            self.assertEqual(os.listdir(d), [CONFIG_FILE])
            self.assertEqual(load_config(d).project, "AdoProjectOne")

            raw = {
                "organization": ORG_ONE,
                "projects": {"PROJ-1": {"project": "AdoProjectOne", "query": "Q1"}},
            }
            save_config(d, raw)
            self.assertEqual(os.listdir(d), [CONFIG_FILE])
            self.assertEqual(read_raw_config(d), raw)
            self.assertTrue(Path(d, CONFIG_FILE).read_text(encoding="utf-8").endswith("\n"))

    def test_save_config_rollback_on_replace_failure_leaves_original_intact(self):
        with tempfile.TemporaryDirectory() as d:
            original = {"organization": ORG_ONE, "projects": {"PROJ-1": {"project": "Old", "query": "Q1"}}}
            save_config(d, original)
            before = Path(d, CONFIG_FILE).read_text(encoding="utf-8")

            with (
                mock.patch("ledger.config.os.replace", side_effect=OSError("disk full")),
                self.assertRaises(OSError),
            ):
                save_config(d, {"organization": ORG_TWO, "projects": {"PROJ-1": {"project": "New"}}})

            self.assertEqual(Path(d, CONFIG_FILE).read_text(encoding="utf-8"), before)
            self.assertEqual(os.listdir(d), [CONFIG_FILE])

    def test_read_raw_config_rejects_non_object_json_root(self):
        for payload in ("[]", '"hello"', "42", "null"):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as d:
                Path(d, CONFIG_FILE).write_text(payload + "\n", encoding="utf-8")
                with self.assertRaises(ValueError) as cm:
                    read_raw_config(d)
                self.assertIn("object", str(cm.exception))


class MultiProjectInitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.work = self.root / "work"
        self.staff1 = self.root / "staff1.txt"
        self.staff2 = self.root / "staff2.txt"
        self.vac = self.root / "vacations.xlsx"
        self.staff1.write_text(f"Maya R. <{MAYA}>; John Doe <{JOHN}>\n", encoding="utf-8")
        self.staff2.write_text(f"Bea Cedar <{BEA}>\n", encoding="utf-8")
        _make_calendar(
            self.vac,
            [("Maya R.", "Alfa"), ("John Doe", "Alfa"), ("Bea Cedar", "Beta"), ("Cal Alias", "Alfa")],
        )

    def _board_for(self, email: str, *, area: str, extra_states: tuple[str, ...] = ()) -> dict:
        b = _simple_board(email, area=area)
        for idx, state in enumerate(extra_states, 200):
            cat = "Proposed" if state == "Ready for QA" else "InProgress"
            b.item(idx, area=area).at("2026-10-27 09:00", state=state, category=cat, assigned=email)
        return b.cache()

    def test_init_new_project_and_second_project_inherit_defaults_cleanly(self):
        data1 = self._board_for(
            MAYA, area="Proj\\Alfa", extra_states=("In Review", "On Hold", "Ready for QA")
        )
        out1 = io.StringIO()
        with mock.patch("ledger.setup.fetch", return_value=deepcopy(data1)):
            code = cli.main(
                [
                    "--dir",
                    str(self.work),
                    "init",
                    "--name",
                    "PROJ-1",
                    "--org",
                    ORG_ONE,
                    "--project",
                    "AdoProjectOne",
                    "--query",
                    "Q1",
                    "--staff",
                    str(self.staff1),
                    "--vacations",
                    str(self.vac),
                    "--timezone",
                    "Europe/Zurich",
                    "--yes",
                ],
                client=object(),
                out=out1,
            )
        self.assertEqual(code, 0, out1.getvalue())
        text1 = out1.getvalue()
        self.assertIn("project: PROJ-1\n", text1)
        p1_team = self.work / "projects" / "proj-1" / "team.csv"
        p1_cache = self.work / "projects" / "proj-1" / CACHE_FILE
        self.assertIn(str(self.work / CONFIG_FILE), text1)
        self.assertIn(str(p1_team), text1)
        self.assertIn(str(p1_cache), text1)
        self.assertTrue(p1_team.is_file())
        self.assertTrue(p1_cache.is_file())
        self.assertFalse((self.work / "team.csv").exists())
        self.assertFalse((self.work / "cache").exists())

        raw1 = read_raw_config(str(self.work))
        self.assertEqual(raw1["organization"], ORG_ONE)
        self.assertEqual(raw1["timezone"], "Europe/Zurich")
        self.assertEqual(raw1["vacations"], os.path.abspath(str(self.vac)))
        for forbidden in ("project", "query", "staff", "teams"):
            self.assertNotIn(forbidden, raw1)
        p1_cfg = raw1["projects"]["PROJ-1"]
        self.assertEqual(p1_cfg["project"], "AdoProjectOne")
        self.assertEqual(p1_cfg["query"], "Q1")
        self.assertEqual(p1_cfg["staff"], os.path.abspath(str(self.staff1)))
        self.assertEqual(p1_cfg["teams"], {"ALFA": {"count": "stories"}})
        self.assertEqual(p1_cfg["waiting_states"], ["In Review"])
        self.assertEqual(p1_cfg["hold_states"], ["On Hold"])
        self.assertEqual(p1_cfg["test_states"], ["Ready for QA"])
        for shared_key in ("organization", "timezone", "vacations"):
            self.assertNotIn(shared_key, p1_cfg)

        # Add custom top-level key to verify second init preserves it and PROJ-1 verbatim
        raw1["custom_top"] = "preserve-me"
        save_config(str(self.work), raw1)
        p1_snapshot = deepcopy(raw1["projects"]["PROJ-1"])

        # Second project omits --vacations, --org, --timezone -> inherits top-level defaults without freezing
        data2 = self._board_for(BEA, area="Proj\\Beta")
        out2 = io.StringIO()
        with mock.patch("ledger.setup.fetch", return_value=deepcopy(data2)):
            code = cli.main(
                [
                    "--dir",
                    str(self.work),
                    "init",
                    "--name",
                    "PROJ-2",
                    "--project",
                    "AdoProjectTwo",
                    "--query",
                    "Q2",
                    "--staff",
                    str(self.staff2),
                    "--yes",
                ],
                client=object(),
                out=out2,
            )
        self.assertEqual(code, 0, out2.getvalue())
        self.assertIn("project: PROJ-2\n", out2.getvalue())
        p2_team = self.work / "projects" / "proj-2" / "team.csv"
        p2_cache = self.work / "projects" / "proj-2" / CACHE_FILE
        self.assertTrue(p2_team.is_file())
        self.assertTrue(p2_cache.is_file())

        raw2 = read_raw_config(str(self.work))
        self.assertEqual(raw2["custom_top"], "preserve-me")
        self.assertEqual(raw2["projects"]["PROJ-1"], p1_snapshot)
        p2_cfg = raw2["projects"]["PROJ-2"]
        self.assertEqual(p2_cfg["project"], "AdoProjectTwo")
        self.assertEqual(p2_cfg["query"], "Q2")
        for shared_key in ("organization", "timezone", "vacations"):
            self.assertNotIn(shared_key, p2_cfg)

        loaded2 = load_config(str(self.work), project="PROJ-2")
        self.assertEqual(
            (loaded2.organization, loaded2.timezone, loaded2.vacations),
            (ORG_ONE, "Europe/Zurich", os.path.abspath(str(self.vac))),
        )
        self.assertEqual([p.name for p in read_team(str(p1_team))], ["Maya R.", "John Doe"])
        self.assertEqual([p.name for p in read_team(str(p2_team))], ["Bea Cedar"])

    def test_reinit_case_insensitive_preserves_defaults_empty_states_unknown_keys_and_aliases(self):
        save_config(
            str(self.work),
            {
                "organization": ORG_ONE,
                "timezone": "Europe/Zurich",
                "vacations": str(self.vac),
                "name_aliases": {"Top Shared Alias": "Maya R."},
                "custom_top": "keep-top",
                "projects": {
                    "PROJ-1": {
                        "project": "AdoProjectOne",
                        "query": "Q1-old",
                        "staff": str(self.staff1),
                        "waiting_states": [],
                        "hold_states": [],
                        "test_states": [],
                        "name_aliases": {"Existing Local": "Maya R."},
                        "teams": {"ALFA": {"count": "stories"}},
                        "custom_proj": "keep-proj",
                    }
                },
            },
        )
        data = self._board_for(MAYA, area="Proj\\Alfa", extra_states=("In Review", "On Hold", "Ready for QA"))
        args = Namespace(
            dir=str(self.work),
            name="proj-1",  # different casing than canonical PROJ-1
            query="Q1-new",
            staff=None,
            vacations=None,
            org=None,
            project=None,
            timezone=None,
            yes=False,
        )

        def fake_ask(prompt: str, default: str) -> str:
            if "Cal Alias" in prompt:
                return "John Doe"
            return default

        out = io.StringIO()
        with mock.patch("ledger.setup.fetch", return_value=deepcopy(data)):
            code = setup.run_init(args, object(), fake_ask, out)
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("project: PROJ-1\n", out.getvalue())

        raw = read_raw_config(str(self.work))
        self.assertEqual(list(raw["projects"].keys()), ["PROJ-1"])
        self.assertEqual(raw["custom_top"], "keep-top")
        p1 = raw["projects"]["PROJ-1"]
        self.assertEqual(p1["project"], "AdoProjectOne")
        self.assertEqual(p1["query"], "Q1-new")
        self.assertEqual(p1["staff"], str(self.staff1))
        self.assertEqual(p1["teams"], {"ALFA": {"count": "stories"}})
        self.assertEqual(p1["custom_proj"], "keep-proj")
        self.assertEqual((p1["waiting_states"], p1["hold_states"], p1["test_states"]), ([], [], []))
        # Inherited shared defaults were NOT frozen into projects.PROJ-1
        for shared_key in ("organization", "timezone", "vacations"):
            self.assertNotIn(shared_key, p1)
        # Pre-existing local alias survives alongside newly learned alias; top-level alias was NOT frozen
        self.assertEqual(p1["name_aliases"], {"Existing Local": "Maya R.", "Cal Alias": "John Doe"})

        # Editing top-level timezone now propagates to PROJ-1
        raw["timezone"] = "America/New_York"
        save_config(str(self.work), raw)
        loaded = load_config(str(self.work), project="PROJ-1")
        self.assertEqual(loaded.timezone, "America/New_York")
        self.assertEqual(
            loaded.name_aliases,
            {"Top Shared Alias": "Maya R.", "Existing Local": "Maya R.", "Cal Alias": "John Doe"},
        )

    def test_init_per_project_overrides_and_state_inheritance(self):
        vac2 = self.root / "vacations2.xlsx"
        _make_calendar(vac2, [("Bea Cedar", "Beta")])
        save_config(
            str(self.work),
            {
                "organization": ORG_ONE,
                "timezone": "Europe/Zurich",
                "vacations": str(self.vac),
                "waiting_states": ["Top Wait"],
                "hold_states": ["Top Hold"],
                "test_states": ["Top Test"],
                "projects": {
                    "PROJ-1": {
                        "project": "AdoProjectOne",
                        "query": "Q1",
                        "staff": str(self.staff1),
                        "teams": {"ALFA": {"count": "stories"}},
                    }
                },
            },
        )
        data2 = self._board_for(BEA, area="Proj\\Beta", extra_states=("In Review", "On Hold", "Ready for QA"))
        out = io.StringIO()
        with mock.patch("ledger.setup.fetch", return_value=deepcopy(data2)):
            code = cli.main(
                [
                    "--dir",
                    str(self.work),
                    "init",
                    "--name",
                    "PROJ-2",
                    "--org",
                    ORG_TWO,
                    "--project",
                    "AdoProjectTwo",
                    "--query",
                    "Q2",
                    "--staff",
                    str(self.staff2),
                    "--vacations",
                    str(vac2),
                    "--timezone",
                    "America/New_York",
                    "--yes",
                ],
                client=object(),
                out=out,
            )
        self.assertEqual(code, 0, out.getvalue())

        raw = read_raw_config(str(self.work))
        self.assertEqual(raw["organization"], ORG_ONE)
        self.assertEqual(raw["timezone"], "Europe/Zurich")
        self.assertEqual(raw["vacations"], str(self.vac))
        p2 = raw["projects"]["PROJ-2"]
        self.assertEqual(p2["organization"], ORG_TWO)
        self.assertEqual(p2["timezone"], "America/New_York")
        self.assertEqual(p2["vacations"], os.path.abspath(str(vac2)))
        # Inherited top-level state lists are not copied into projects.PROJ-2
        for state_key in ("waiting_states", "hold_states", "test_states"):
            self.assertNotIn(state_key, p2)

        # Re-init omitting overrides preserves them; updating --timezone updates only PROJ-2
        out2 = io.StringIO()
        with mock.patch("ledger.setup.fetch", return_value=deepcopy(data2)):
            code = cli.main(
                ["--dir", str(self.work), "init", "--name", "PROJ-2", "--query", "Q2", "--yes"],
                client=object(),
                out=out2,
            )
        self.assertEqual(code, 0, out2.getvalue())
        raw2 = read_raw_config(str(self.work))
        self.assertEqual(raw2["projects"]["PROJ-2"]["organization"], ORG_TWO)
        self.assertEqual(raw2["projects"]["PROJ-2"]["timezone"], "America/New_York")
        self.assertEqual(raw2["projects"]["PROJ-2"]["vacations"], os.path.abspath(str(vac2)))

        out3 = io.StringIO()
        with mock.patch("ledger.setup.fetch", return_value=deepcopy(data2)):
            code = cli.main(
                [
                    "--dir",
                    str(self.work),
                    "init",
                    "--name",
                    "PROJ-2",
                    "--query",
                    "Q2",
                    "--timezone",
                    "Europe/London",
                    "--yes",
                ],
                client=object(),
                out=out3,
            )
        self.assertEqual(code, 0, out3.getvalue())
        raw3 = read_raw_config(str(self.work))
        self.assertEqual(raw3["timezone"], "Europe/Zurich")
        self.assertEqual(raw3["projects"]["PROJ-2"]["timezone"], "Europe/London")

        # When top-level omits state lists and suggest() returns [], init --name does NOT freeze []
        clean_dir = self.root / "clean-states"
        save_config(
            str(clean_dir),
            {
                "organization": ORG_ONE,
                "timezone": "Europe/Zurich",
                "vacations": str(self.vac),
                "projects": {},
            },
        )
        out_clean = io.StringIO()
        with mock.patch("ledger.setup.fetch", return_value=self._board_for(BEA, area="Proj\\Beta")):
            code = cli.main(
                [
                    "--dir",
                    str(clean_dir),
                    "init",
                    "--name",
                    "PROJ-CLEAN",
                    "--project",
                    "AdoClean",
                    "--query",
                    "QC",
                    "--staff",
                    str(self.staff2),
                    "--yes",
                ],
                client=object(),
                out=out_clean,
            )
        self.assertEqual(code, 0, out_clean.getvalue())
        p_clean = read_raw_config(str(clean_dir))["projects"]["PROJ-CLEAN"]
        for state_key in ("waiting_states", "hold_states", "test_states"):
            self.assertNotIn(state_key, p_clean)

    def test_init_multi_project_state_category_does_not_freeze_top_level(self):
        save_config(
            str(self.work),
            {
                "organization": ORG_ONE,
                "timezone": "Europe/Zurich",
                "vacations": str(self.vac),
                "state_categories": {"Top Retired": "Proposed"},
                "projects": {
                    "PROJ-1": {
                        "project": "AdoProjectOne",
                        "query": "Q1",
                        "staff": str(self.staff1),
                        "state_categories": {"Local Old": "Proposed"},
                        "teams": {"ALFA": {"count": "stories"}},
                    }
                },
            },
        )
        seen_state_cats: list[dict[str, str]] = []

        def fake_fetch(ado, query, emails, today, history_days, warn, known=(), state_categories=None):
            seen_state_cats.append(dict(state_categories or {}))
            return self._board_for(MAYA, area="Proj\\Alfa")

        out1 = io.StringIO()
        with mock.patch("ledger.setup.fetch", side_effect=fake_fetch):
            code1 = cli.main(
                ["--dir", str(self.work), "init", "--name", "PROJ-1", "--query", "Q1", "--yes"],
                client=object(),
                out=out1,
            )
        self.assertEqual(code1, 0, out1.getvalue())
        self.assertEqual(seen_state_cats[-1], {"Top Retired": "Proposed", "Local Old": "Proposed"})
        raw1 = read_raw_config(str(self.work))
        self.assertEqual(raw1["projects"]["PROJ-1"]["state_categories"], {"Local Old": "Proposed"})

        out2 = io.StringIO()
        with mock.patch("ledger.setup.fetch", side_effect=fake_fetch):
            code2 = cli.main(
                [
                    "--dir",
                    str(self.work),
                    "init",
                    "--name",
                    "PROJ-1",
                    "--query",
                    "Q1",
                    "--state-category",
                    "local old=InProgress",
                    "--state-category",
                    "New Legacy=Completed",
                    "--yes",
                ],
                client=object(),
                out=out2,
            )
        self.assertEqual(code2, 0, out2.getvalue())
        self.assertEqual(
            seen_state_cats[-1],
            {"Top Retired": "Proposed", "local old": "InProgress", "New Legacy": "Completed"},
        )
        raw2 = read_raw_config(str(self.work))
        self.assertEqual(raw2["state_categories"], {"Top Retired": "Proposed"})
        self.assertEqual(
            raw2["projects"]["PROJ-1"]["state_categories"],
            {"local old": "InProgress", "New Legacy": "Completed"},
        )

        out3 = io.StringIO()
        with mock.patch("ledger.setup.fetch", side_effect=fake_fetch):
            code3 = cli.main(
                [
                    "--dir",
                    str(self.work),
                    "init",
                    "--name",
                    "PROJ-2",
                    "--project",
                    "AdoProjectTwo",
                    "--query",
                    "Q2",
                    "--staff",
                    str(self.staff2),
                    "--yes",
                ],
                client=object(),
                out=out3,
            )
        self.assertEqual(code3, 0, out3.getvalue())
        self.assertNotIn("state_categories", read_raw_config(str(self.work))["projects"]["PROJ-2"])

    def test_init_multi_project_fresh_state_category_and_reinit_normalizes_padded_keys(self):
        fresh_dir = self.root / "fresh-multi"
        seen_state_cats: list[dict[str, str]] = []

        def fake_fetch(ado, query, emails, today, history_days, warn, known=(), state_categories=None):
            seen_state_cats.append(dict(state_categories or {}))
            return self._board_for(MAYA, area="Proj\\Alfa")

        out1 = io.StringIO()
        with mock.patch("ledger.setup.fetch", side_effect=fake_fetch):
            code1 = cli.main(
                [
                    "--dir",
                    str(fresh_dir),
                    "init",
                    "--name",
                    "PROJ-1",
                    "--org",
                    ORG_ONE,
                    "--project",
                    "AdoProjectOne",
                    "--query",
                    "Q1",
                    "--staff",
                    str(self.staff1),
                    "--vacations",
                    str(self.vac),
                    "--timezone",
                    "Europe/Zurich",
                    "--state-category",
                    "Old=Completed",
                    "--yes",
                ],
                client=object(),
                out=out1,
            )
        self.assertEqual(code1, 0, out1.getvalue())
        self.assertEqual(seen_state_cats[-1], {"Old": "Completed"})
        raw1 = read_raw_config(str(fresh_dir))
        self.assertNotIn("state_categories", raw1)
        self.assertEqual(raw1["projects"]["PROJ-1"]["state_categories"], {"Old": "Completed"})

        raw1["projects"]["PROJ-1"]["state_categories"] = {"  Old  ": "Completed"}
        save_config(str(fresh_dir), raw1)

        out2 = io.StringIO()
        with mock.patch("ledger.setup.fetch", side_effect=fake_fetch):
            code2 = cli.main(
                [
                    "--dir",
                    str(fresh_dir),
                    "init",
                    "--name",
                    "PROJ-1",
                    "--query",
                    "Q1",
                    "--state-category",
                    "  New State = InProgress ",
                    "--yes",
                ],
                client=object(),
                out=out2,
            )
        self.assertEqual(code2, 0, out2.getvalue())
        self.assertEqual(seen_state_cats[-1], {"Old": "Completed", "New State": "InProgress"})
        raw2 = read_raw_config(str(fresh_dir))
        self.assertEqual(
            raw2["projects"]["PROJ-1"]["state_categories"],
            {"Old": "Completed", "New State": "InProgress"},
        )

    def test_reinit_updating_staff_preserves_custom_team_csv_and_marks_left(self):
        save_config(
            str(self.work),
            {
                "organization": ORG_ONE,
                "timezone": "Europe/Zurich",
                "vacations": str(self.vac),
                "projects": {
                    "PROJ-1": {
                        "project": "AdoProjectOne",
                        "query": "Q1",
                        "staff": str(self.staff1),
                        "teams": {"CUSTOM": {"count": "stories"}, "ALFA": {"count": "stories"}},
                    }
                },
            },
        )
        p1_team = Path(project_dir(str(self.work), "PROJ-1")) / "team.csv"
        write_team(
            str(p1_team),
            [
                Person("Maya R.", [MAYA], "CUSTOM", date(2025, 1, 15), None),
                Person("John Doe", [JOHN], "ALFA", date(2025, 2, 1), None),
            ],
        )
        staff_v2 = self.root / "staff1_v2.txt"
        staff_v2.write_text(f"Maya R. <{MAYA}>; Ari Pine <{ARI}>\n", encoding="utf-8")

        b = _simple_board(MAYA, area="Proj\\Alfa")
        b.item(102, title="Ari story", area="Proj\\Alfa").at(
            "2026-10-26 09:00", state="Active", iteration="Proj\\Sprint 1", assigned=ARI
        ).at("2026-11-05 15:00", state="Closed")

        out = io.StringIO()
        with mock.patch("ledger.setup.fetch", return_value=b.cache()):
            code = cli.main(
                [
                    "--dir",
                    str(self.work),
                    "init",
                    "--name",
                    "PROJ-1",
                    "--query",
                    "Q1",
                    "--staff",
                    str(staff_v2),
                    "--yes",
                ],
                client=object(),
                out=out,
            )
        self.assertEqual(code, 0, out.getvalue())
        by_name = {p.name: p for p in read_team(str(p1_team))}
        self.assertEqual(by_name["Maya R."].team, "CUSTOM")
        self.assertEqual(by_name["Maya R."].joined, date(2025, 1, 15))
        self.assertIsNone(by_name["Maya R."].left)
        self.assertEqual(by_name["John Doe"].left, date.today())
        self.assertIn("Ari Pine", by_name)
        self.assertIsNone(by_name["Ari Pine"].left)
        self.assertEqual(
            read_raw_config(str(self.work))["projects"]["PROJ-1"]["staff"], os.path.abspath(str(staff_v2))
        )

    def test_init_multi_project_edge_cases(self):
        # 1. Starter {"projects": {}} with no top-level timezone uses machine_timezone()
        tz_dir = self.root / "no-tz"
        save_config(str(tz_dir), {"organization": ORG_ONE, "vacations": str(self.vac), "projects": {}})
        out = io.StringIO()
        with (
            mock.patch("ledger.setup.machine_timezone", return_value="Europe/Budapest"),
            mock.patch("ledger.setup.fetch", return_value=self._board_for(MAYA, area="Proj\\Alfa")),
        ):
            code = cli.main(
                [
                    "--dir",
                    str(tz_dir),
                    "init",
                    "--name",
                    "PROJ-1",
                    "--project",
                    "AdoProjectOne",
                    "--query",
                    "Q1",
                    "--staff",
                    str(self.staff1),
                    "--yes",
                ],
                client=object(),
                out=out,
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(read_raw_config(str(tz_dir))["projects"]["PROJ-1"]["timezone"], "Europe/Budapest")
        self.assertEqual(load_config(str(tz_dir), project="PROJ-1").timezone, "Europe/Budapest")

        # 2. Missing --vacations when no top-level vacations default exists raises ValueError
        novac_dir = self.root / "no-vac"
        save_config(str(novac_dir), {"organization": ORG_ONE, "timezone": "Europe/Zurich", "projects": {}})
        args = Namespace(
            dir=str(novac_dir),
            name="PROJ-1",
            query="Q1",
            staff=str(self.staff1),
            vacations=None,
            org=None,
            project="AdoProjectOne",
            timezone=None,
            yes=True,
        )
        with self.assertRaises(ValueError) as cm:
            setup.run_init(args, object(), lambda _p, d: d, io.StringIO())
        self.assertIn("--vacations is required", str(cm.exception))

        # 3. Explicit "PROJ-1": null is rejected on init --name PROJ-1 without mutating config.json
        null_dir = self.root / "null-entry"
        save_config(
            str(null_dir),
            {
                "organization": ORG_ONE,
                "timezone": "Europe/Zurich",
                "vacations": str(self.vac),
                "projects": {"PROJ-1": None},
            },
        )
        before = (null_dir / CONFIG_FILE).read_text(encoding="utf-8")
        out = io.StringIO()
        code = cli.main(
            [
                "--dir",
                str(null_dir),
                "init",
                "--name",
                "PROJ-1",
                "--project",
                "AdoProjectOne",
                "--query",
                "Q1",
                "--staff",
                str(self.staff1),
                "--yes",
            ],
            client=object(),
            out=out,
        )
        self.assertEqual(code, 1)
        self.assertIn("project PROJ-1:", out.getvalue())
        self.assertEqual((null_dir / CONFIG_FILE).read_text(encoding="utf-8"), before)

        # 4. Adding and updating a project succeeds when siblings have invalid config bodies
        sib_dir = self.root / "bad-sibling"
        broken_body = {"project": "AdoBad", "query": "QBad", "timezone": "Mars/Base"}
        save_config(
            str(sib_dir),
            {
                "organization": ORG_ONE,
                "timezone": "Europe/Zurich",
                "vacations": str(self.vac),
                "projects": {"BROKEN": deepcopy(broken_body), "NULL-SIB": None},
            },
        )
        data2 = self._board_for(BEA, area="Proj\\Beta")
        out_add = io.StringIO()
        with mock.patch("ledger.setup.fetch", return_value=deepcopy(data2)):
            code = cli.main(
                [
                    "--dir",
                    str(sib_dir),
                    "init",
                    "--name",
                    "PROJ-2",
                    "--project",
                    "AdoProjectTwo",
                    "--query",
                    "Q2",
                    "--staff",
                    str(self.staff2),
                    "--yes",
                ],
                client=object(),
                out=out_add,
            )
        self.assertEqual(code, 0, out_add.getvalue())
        raw_after_add = read_raw_config(str(sib_dir))
        self.assertEqual(raw_after_add["projects"]["BROKEN"], broken_body)
        self.assertIsNone(raw_after_add["projects"]["NULL-SIB"])
        self.assertEqual(raw_after_add["projects"]["PROJ-2"]["query"], "Q2")

        out_upd = io.StringIO()
        with mock.patch("ledger.setup.fetch", return_value=deepcopy(data2)):
            code = cli.main(
                ["--dir", str(sib_dir), "init", "--name", "PROJ-2", "--query", "Q2-updated", "--yes"],
                client=object(),
                out=out_upd,
            )
        self.assertEqual(code, 0, out_upd.getvalue())
        raw_after_upd = read_raw_config(str(sib_dir))
        self.assertEqual(raw_after_upd["projects"]["BROKEN"], broken_body)
        self.assertIsNone(raw_after_upd["projects"]["NULL-SIB"])
        self.assertEqual(raw_after_upd["projects"]["PROJ-2"]["query"], "Q2-updated")

    def test_init_guards_and_required_flags(self):
        # 1. Starter empty projects map allows init --name PROJ-1
        starter_dir = self.root / "starter"
        save_config(
            str(starter_dir),
            {
                "organization": ORG_ONE,
                "timezone": "Europe/Zurich",
                "vacations": str(self.vac),
                "projects": {},
            },
        )
        out = io.StringIO()
        with mock.patch("ledger.setup.fetch", return_value=self._board_for(MAYA, area="Proj\\Alfa")):
            code = cli.main(
                [
                    "--dir",
                    str(starter_dir),
                    "init",
                    "--name",
                    "PROJ-1",
                    "--project",
                    "AdoProjectOne",
                    "--query",
                    "Q1",
                    "--staff",
                    str(self.staff1),
                    "--yes",
                ],
                client=object(),
                out=out,
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(project_keys(str(starter_dir)), ["PROJ-1"])

        # 2. Multi-project config: init without --name rejected (plain + hint when --project matches a key)
        out = io.StringIO()
        code = cli.main(
            ["--dir", str(starter_dir), "init", "--query", "Q1", "--yes"], client=object(), out=out
        )
        self.assertEqual(code, 1)
        self.assertIn("pass --name PROJECT_KEY", out.getvalue())

        out = io.StringIO()
        code = cli.main(
            ["--dir", str(starter_dir), "init", "--project", "proj-1", "--query", "Q1", "--yes"],
            client=object(),
            out=out,
        )
        self.assertEqual(code, 1)
        self.assertIn("pass --name PROJ-1 (use --project for the Azure DevOps project name)", out.getvalue())

        # 3. Missing --staff on a new project in multi-project mode rejected
        out = io.StringIO()
        code = cli.main(
            [
                "--dir",
                str(starter_dir),
                "init",
                "--name",
                "PROJ-2",
                "--project",
                "AdoProjectTwo",
                "--query",
                "Q2",
                "--yes",
            ],
            client=object(),
            out=out,
        )
        self.assertEqual(code, 1)
        self.assertIn("--staff is required", out.getvalue())

        # 4. Blank --name rejected
        out = io.StringIO()
        code = cli.main(
            [
                "--dir",
                str(starter_dir),
                "init",
                "--name",
                "",
                "--query",
                "Q2",
                "--staff",
                str(self.staff2),
                "--yes",
            ],
            client=object(),
            out=out,
        )
        self.assertEqual(code, 1)
        self.assertIn("invalid project name", out.getvalue())

        # 5. init --name on existing single-project config rejected without mutating files
        single_dir = self.root / "single"
        save_config(
            str(single_dir),
            Config(organization=ORG_ONE, project="AdoProjectOne", query="Q1", vacations=str(self.vac)),
        )
        before = (single_dir / CONFIG_FILE).read_text(encoding="utf-8")
        out = io.StringIO()
        code = cli.main(
            [
                "--dir",
                str(single_dir),
                "init",
                "--name",
                "PROJ-1",
                "--query",
                "Q1",
                "--staff",
                str(self.staff1),
                "--vacations",
                str(self.vac),
                "--yes",
            ],
            client=object(),
            out=out,
        )
        self.assertEqual(code, 1)
        self.assertIn("single-project", out.getvalue())
        self.assertEqual((single_dir / CONFIG_FILE).read_text(encoding="utf-8"), before)
        self.assertFalse((single_dir / "projects").exists())

        # 6. Single-project init missing --staff or --vacations rejected
        fresh_single = self.root / "fresh-single"
        out = io.StringIO()
        code = cli.main(
            ["--dir", str(fresh_single), "init", "--query", "Q1", "--vacations", str(self.vac), "--yes"],
            client=object(),
            out=out,
        )
        self.assertEqual(code, 1)
        self.assertIn("--staff is required", out.getvalue())

        out = io.StringIO()
        code = cli.main(
            ["--dir", str(fresh_single), "init", "--query", "Q1", "--staff", str(self.staff1), "--yes"],
            client=object(),
            out=out,
        )
        self.assertEqual(code, 1)
        self.assertIn("--vacations is required", out.getvalue())


class MultiProjectReportTest(unittest.TestCase):
    def _build_collision_workspace(self, root: Path) -> Path:
        """Build PROJ-1 and PROJ-2 sharing team ALFA, sprint Sprint 1, and work item #101."""
        work = root / "work"
        vac = _make_calendar(root / "vacations.xlsx", [("Ari Pine", "Alfa"), ("Bea Cedar", "Alfa")])

        # Shared prepared theme at <DIR>/theme/
        theme_dir = work / "theme"
        theme_dir.mkdir(parents=True)
        (theme_dir / "theme.css").write_text(":root{--accent:#335577}\n", encoding="utf-8")
        (theme_dir / "theme.json").write_text(
            json.dumps({"header_note": "Shared Portfolio Theme", "footer_note": "Portfolio Footer"}),
            encoding="utf-8",
        )

        save_config(
            str(work),
            {
                "timezone": "Europe/Zurich",
                "vacations": vac,
                "theme": "theme",
                "theme_reports": ["manager"],
                "projects": {
                    "PROJ-1": {
                        "organization": ORG_ONE,
                        "project": "AdoProjectOne",
                        "query": "Q1",
                        "late_grace_days": 0,
                        "hold_states": ["On Hold"],
                        "teams": {"ALFA": {"count": "stories"}},
                    },
                    "PROJ-2": {
                        "organization": ORG_TWO,
                        "project": "AdoProjectTwo",
                        "query": "Q2",
                        "late_grace_days": 2,
                        "hold_states": ["Vendor Hold"],
                        "teams": {"ALFA": {"count": "stories"}},
                    },
                },
            },
        )

        # Both projects: ALFA, Sprint 1 (2026-10-26..2026-11-06), Sprint 2 (2026-11-09..2026-11-20),
        # item #101 closed 2026-11-09 10:00 (1 working day after Nov 6: Late in PROJ-1, on-time in PROJ-2),
        # item #102 in Sprint 2 in state "On Hold" (flagged On Hold in PROJ-1, NOT On Hold in PROJ-2).
        for key, person_name, email, title101, title102, other_name, secret_note in (
            (
                "PROJ-1",
                "Ari Pine",
                ARI,
                "Proj1 Billing Export",
                "Proj1 Retry Queue",
                "Bea Cedar",
                "Private proj1 note",
            ),
            (
                "PROJ-2",
                "Bea Cedar",
                BEA,
                "Proj2 Catalog Sync",
                "Proj2 Webhook Fanout",
                "Ari Pine",
                "Private proj2 note",
            ),
        ):
            rdir = Path(project_dir(str(work), key))
            write_team(str(rdir / "team.csv"), [Person(person_name, [email], "ALFA", None, None)])
            b = (
                Board()
                .sprint("Sprint 1", "2026-10-26", "2026-11-06")
                .sprint("Sprint 2", "2026-11-09", "2026-11-20")
            )
            b.item(101, title=title101).at(
                "2026-10-26 09:00", state="Active", iteration="Proj\\Sprint 1", assigned=email
            ).at("2026-11-09 10:00", state="Closed")
            b.item(102, title=title102).at(
                "2026-11-09 09:00",
                state="On Hold",
                category="InProgress",
                iteration="Proj\\Sprint 2",
                assigned=email,
            )
            _write_cache(rdir, b.cache())
            notes_dir = rdir / "reports" / "sprint-1"
            notes_dir.mkdir(parents=True, exist_ok=True)
            # Mention the OTHER project's engineer in Summary to prove name-leak scans stay isolated per roster
            answer_text = f"{key} agreed waiting on customer sandbox"
            (notes_dir / "notes.md").write_text(
                f"<!-- ledger notes: ALFA=Proj\\Sprint 1 -->\n"
                f"# ALFA\n"
                f"## Summary\n- {key} summary coordinated with {other_name}.\n\n"
                f"## Note\n{secret_note}\n\n"
                f"## Actions\n"
                f"| Person | Work item | Problem | Answer | Answered |\n"
                f"|---|---|---|---|---|\n"
                f"| {person_name} | #102 {title102} | On Hold | {answer_text} |  |\n",
                encoding="utf-8",
            )
        return work

    def test_deliberate_collision_isolation_and_shared_theme(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = self._build_collision_workspace(Path(tmp))

            # Run proj-1 (case-insensitive)
            out1 = io.StringIO()
            code1 = cli.main(
                ["--dir", str(work), "report", "--project", "proj-1", "--offline", "--today", "2026-11-13"],
                out=out1,
            )
            self.assertEqual(code1, 0, out1.getvalue())
            self.assertIn("project: PROJ-1\n", out1.getvalue())
            self.assertNotIn("warning: manager file mentions Bea Cedar", out1.getvalue())

            p1_dir = work / "projects" / "proj-1" / "reports" / "sprint-1"
            p1_mgr = (p1_dir / "manager_2026-11-13.html").read_text(encoding="utf-8")
            p1_dm = (p1_dir / "dm_2026-11-13.html").read_text(encoding="utf-8")
            self.assertIn(f"{ORG_ONE}/AdoProjectOne/_workitems/edit/101", p1_mgr)
            self.assertIn("Proj1 Billing Export", p1_mgr)
            self.assertIn("PROJ-1 summary", p1_mgr)
            self.assertIn('class="chip amber">Late</span>', p1_mgr)
            self.assertIn("--accent:#335577", p1_mgr)
            self.assertIn("Shared Portfolio Theme", p1_mgr)
            for forbidden in (
                ORG_TWO,
                "AdoProjectTwo",
                "Proj2 Catalog Sync",
                "PROJ-2 summary",
                "Private proj2 note",
            ):
                self.assertNotIn(forbidden, p1_mgr)
            self.assertIn("Private proj1 note", p1_dm)
            self.assertIn("Ari Pine", p1_dm)
            self.assertIn("PROJ-1 agreed waiting on customer sandbox", p1_dm)
            self.assertIn('class="chip grey">Handled</span>', p1_dm)
            self.assertNotIn("Private proj2 note", p1_dm)
            self.assertNotIn("PROJ-2 agreed waiting on customer sandbox", p1_dm)
            self.assertNotIn("Proj2 Webhook Fanout", p1_dm)
            # PROJ-2 HTML must not have been written yet
            self.assertFalse(
                (work / "projects" / "proj-2" / "reports" / "sprint-1" / "manager_2026-11-13.html").exists()
            )

            # Run PROJ-2
            out2 = io.StringIO()
            code2 = cli.main(
                ["--dir", str(work), "report", "--project", "PROJ-2", "--offline", "--today", "2026-11-13"],
                out=out2,
            )
            self.assertEqual(code2, 0, out2.getvalue())
            self.assertIn("project: PROJ-2\n", out2.getvalue())
            self.assertNotIn("warning: manager file mentions Ari Pine", out2.getvalue())

            p2_dir = work / "projects" / "proj-2" / "reports" / "sprint-1"
            p2_mgr = (p2_dir / "manager_2026-11-13.html").read_text(encoding="utf-8")
            p2_dm = (p2_dir / "dm_2026-11-13.html").read_text(encoding="utf-8")
            self.assertIn(f"{ORG_TWO}/AdoProjectTwo/_workitems/edit/101", p2_mgr)
            self.assertIn("Proj2 Catalog Sync", p2_mgr)
            self.assertIn("PROJ-2 summary", p2_mgr)
            self.assertNotIn('class="chip amber">Late</span>', p2_mgr)
            self.assertIn("--accent:#335577", p2_mgr)
            self.assertIn("Shared Portfolio Theme", p2_mgr)
            for forbidden in (
                ORG_ONE,
                "AdoProjectOne",
                "Proj1 Billing Export",
                "PROJ-1 summary",
                "Private proj1 note",
            ):
                self.assertNotIn(forbidden, p2_mgr)
            self.assertIn("Private proj2 note", p2_dm)
            self.assertIn("Bea Cedar", p2_dm)
            self.assertNotIn("ALFA action: Bea Cedar #102 On Hold", out2.getvalue())
            self.assertNotIn("Private proj1 note", p2_dm)
            self.assertNotIn("PROJ-1 agreed waiting on customer sandbox", p2_dm)
            self.assertNotIn("Proj1 Retry Queue", p2_dm)

    def test_report_project_all_offline_runs_in_config_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            vac = _make_calendar(root / "vacations.xlsx", [("Ari Pine", "Alfa"), ("Bea Cedar", "Beta")])
            save_config(
                str(work),
                {
                    "organization": ORG_ONE,
                    "timezone": "Europe/Zurich",
                    "vacations": vac,
                    "projects": {
                        "PROJ-2": {
                            "project": "AdoProjectTwo",
                            "query": "Q2",
                            "teams": {"BETA": {"count": "stories"}},
                        },
                        "PROJ-1": {
                            "project": "AdoProjectOne",
                            "query": "Q1",
                            "teams": {"ALFA": {"count": "stories"}},
                        },
                    },
                },
            )
            for key, person, email, team, title in (
                ("PROJ-2", "Bea Cedar", BEA, "BETA", "Beta story"),
                ("PROJ-1", "Ari Pine", ARI, "ALFA", "Alfa story"),
            ):
                rdir = Path(project_dir(str(work), key))
                write_team(str(rdir / "team.csv"), [Person(person, [email], team, None, None)])
                _write_cache(rdir, _simple_board(email, title=title).cache())

            out = io.StringIO()
            code = cli.main(
                ["--dir", str(work), "report", "--project", "ALL", "--offline", "--today", "2026-11-13"],
                out=out,
            )
            self.assertEqual(code, 0, out.getvalue())
            text = out.getvalue()
            self.assertLess(text.index("project: PROJ-2"), text.index("project: PROJ-1"))
            self.assertTrue(
                (work / "projects" / "proj-2" / "reports" / "sprint-1" / "manager_2026-11-13.html").is_file()
            )
            self.assertTrue(
                (work / "projects" / "proj-1" / "reports" / "sprint-1" / "manager_2026-11-13.html").is_file()
            )

    def test_report_project_all_live_with_query_routing_fake_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            vac = _make_calendar(root / "vacations.xlsx", [("Ari Pine", "Alfa"), ("Bea Cedar", "Alfa")])
            save_config(
                str(work),
                {
                    "organization": ORG_ONE,
                    "timezone": "Europe/Zurich",
                    "vacations": vac,
                    "projects": {
                        "PROJ-1": {
                            "project": "AdoProjectOne",
                            "query": "Q1",
                            "teams": {"ALFA": {"count": "stories"}},
                        },
                        "PROJ-2": {
                            "project": "AdoProjectTwo",
                            "query": "Q2",
                            "teams": {"ALFA": {"count": "stories"}},
                        },
                    },
                },
            )
            write_team(
                str(Path(project_dir(str(work), "PROJ-1")) / "team.csv"),
                [Person("Ari Pine", [ARI], "ALFA", None, None)],
            )
            write_team(
                str(Path(project_dir(str(work), "PROJ-2")) / "team.csv"),
                [Person("Bea Cedar", [BEA], "ALFA", None, None)],
            )
            iters = [
                {"path": "Proj\\Sprint 1", "name": "Sprint 1", "start": "2026-10-26", "end": "2026-11-06"}
            ]
            client = _QueryRoutingClient(
                {
                    "Q1": {
                        "ids": [101],
                        "iterations": iters,
                        "revisions": [
                            _raw_rev(
                                101,
                                1,
                                changed="2026-10-26T08:00:00Z",
                                state="Active",
                                assigned=ARI,
                                title="Live P1",
                                sprint="Sprint 1",
                            ),
                            _raw_rev(
                                101,
                                2,
                                changed="2026-11-05T14:00:00Z",
                                state="Closed",
                                assigned=ARI,
                                title="Live P1",
                                sprint="Sprint 1",
                            ),
                        ],
                    },
                    "Q2": {
                        "ids": [201],
                        "iterations": iters,
                        "revisions": [
                            _raw_rev(
                                201,
                                1,
                                changed="2026-10-26T08:00:00Z",
                                state="Active",
                                assigned=BEA,
                                title="Live P2",
                                sprint="Sprint 1",
                            ),
                            _raw_rev(
                                201,
                                2,
                                changed="2026-11-05T14:00:00Z",
                                state="Closed",
                                assigned=BEA,
                                title="Live P2",
                                sprint="Sprint 1",
                            ),
                        ],
                    },
                }
            )
            fixed_now = datetime(2026, 11, 13, 10, 0, 0, tzinfo=UTC)
            out = io.StringIO()
            with mock.patch("ledger.ado.datetime") as dt_mock:
                dt_mock.now.return_value = fixed_now
                code = cli.main(
                    ["--dir", str(work), "report", "--project", "all", "--today", "2026-11-13"],
                    client=client,
                    out=out,
                )
            self.assertEqual(code, 0, out.getvalue())
            self.assertEqual(client.queries_seen, ["Q1", "Q2"])
            self.assertIn("data: fetched board at 2026-11-13", out.getvalue())
            p1_mgr = (
                work / "projects" / "proj-1" / "reports" / "sprint-1" / "manager_2026-11-13.html"
            ).read_text(encoding="utf-8")
            p2_mgr = (
                work / "projects" / "proj-2" / "reports" / "sprint-1" / "manager_2026-11-13.html"
            ).read_text(encoding="utf-8")
            self.assertIn("Live P1", p1_mgr)
            self.assertNotIn("Live P2", p1_mgr)
            self.assertIn("Live P2", p2_mgr)
            self.assertNotIn("Live P1", p2_mgr)
            self.assertTrue((work / "projects" / "proj-1" / CACHE_FILE).is_file())
            self.assertTrue((work / "projects" / "proj-2" / CACHE_FILE).is_file())

    def test_cross_sprint_notes_carry_forward_and_po_history_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            vac = _make_calendar(root / "vacations.xlsx", [("Ari Pine", "Alfa"), ("Bea Cedar", "Alfa")])
            save_config(
                str(work),
                {
                    "organization": ORG_ONE,
                    "timezone": "Europe/Zurich",
                    "vacations": vac,
                    "hold_states": ["On Hold"],
                    "manager_metrics": ["planned", "delivered", "po_satisfaction"],
                    "projects": {
                        "PROJ-1": {
                            "project": "AdoProjectOne",
                            "query": "Q1",
                            "teams": {"ALFA": {"count": "stories"}},
                        },
                        "PROJ-2": {
                            "project": "AdoProjectTwo",
                            "query": "Q2",
                            "teams": {"ALFA": {"count": "stories"}},
                        },
                    },
                },
            )
            for key, person_name, email, po_s1, answer_s1 in (
                ("PROJ-1", "Ari Pine", ARI, "4/5", "PROJ-1 Sprint1 open answer"),
                ("PROJ-2", "Bea Cedar", BEA, "2/5", "PROJ-2 Sprint1 open answer"),
            ):
                rdir = Path(project_dir(str(work), key))
                write_team(str(rdir / "team.csv"), [Person(person_name, [email], "ALFA", None, None)])
                b = (
                    Board()
                    .sprint("Sprint 1", "2026-10-26", "2026-11-06")
                    .sprint("Sprint 2", "2026-11-09", "2026-11-20")
                    .sprint("Sprint 3", "2026-11-23", "2026-12-04")
                )
                b.item(101, title=f"{key} S1 delivered").at(
                    "2026-10-26 09:00", state="Active", iteration="Proj\\Sprint 1", assigned=email
                ).at("2026-11-05 15:00", state="Closed")
                b.item(103, title=f"{key} S2 delivered").at(
                    "2026-11-09 09:00", state="Active", iteration="Proj\\Sprint 2", assigned=email
                ).at("2026-11-19 15:00", state="Closed")
                b.item(102, title=f"{key} held item").at(
                    "2026-11-23 09:00",
                    state="On Hold",
                    category="InProgress",
                    iteration="Proj\\Sprint 3",
                    assigned=email,
                )
                _write_cache(rdir, b.cache(fetched="2026-11-25T10:00:00Z"))
                s1_dir = rdir / "reports" / "sprint-1"
                s1_dir.mkdir(parents=True, exist_ok=True)
                (s1_dir / "notes.md").write_text(
                    "<!-- ledger notes: ALFA=Proj\\Sprint 1 -->\n"
                    "# ALFA\n"
                    f"## PO satisfaction\n{po_s1}\n\n"
                    "## Actions\n"
                    "| Person | Work item | Problem | Answer | Answered |\n"
                    "|---|---|---|---|---|\n"
                    f"| {person_name} | #102 {key} held item | On Hold | {answer_s1} | 2026-11-13 amber On Hold |\n",
                    encoding="utf-8",
                )

            # Decoy root Sprint 1 notes.md that must never bleed into either project
            decoy_s1 = work / "reports" / "sprint-1"
            decoy_s1.mkdir(parents=True, exist_ok=True)
            (decoy_s1 / "notes.md").write_text(
                "<!-- ledger notes: ALFA=Proj\\Sprint 1 -->\n"
                "# ALFA\n"
                "## PO satisfaction\n1/5\n\n"
                "## Actions\n"
                "| Person | Work item | Problem | Answer | Answered |\n"
                "|---|---|---|---|---|\n"
                "| Ari Pine | #102 decoy item | On Hold | ROOT decoy answer | 2026-11-13 amber On Hold |\n",
                encoding="utf-8",
            )

            p1_s2 = work / "projects" / "proj-1" / "reports" / "sprint-2"
            p2_s2 = work / "projects" / "proj-2" / "reports" / "sprint-2"
            self.assertFalse(p1_s2.exists())
            self.assertFalse(p2_s2.exists())

            out = io.StringIO()
            code = cli.main(
                ["--dir", str(work), "report", "--project", "all", "--offline", "--today", "2026-11-25"],
                out=out,
            )
            self.assertEqual(code, 0, out.getvalue())

            p1_notes = (p1_s2 / "notes.md").read_text(encoding="utf-8")
            p2_notes = (p2_s2 / "notes.md").read_text(encoding="utf-8")
            self.assertIn("PROJ-1 Sprint1 open answer", p1_notes)
            self.assertNotIn("PROJ-2 Sprint1 open answer", p1_notes)
            self.assertNotIn("ROOT decoy answer", p1_notes)
            self.assertIn("PROJ-2 Sprint1 open answer", p2_notes)
            self.assertNotIn("PROJ-1 Sprint1 open answer", p2_notes)
            self.assertNotIn("ROOT decoy answer", p2_notes)

            # Rate Sprint 2 PO satisfaction differently per project and verify delta/history isolation
            (p1_s2 / "notes.md").write_text(
                p1_notes.replace("## PO satisfaction\n", "## PO satisfaction\n5/5\n", 1), encoding="utf-8"
            )
            (p2_s2 / "notes.md").write_text(
                p2_notes.replace("## PO satisfaction\n", "## PO satisfaction\n1/5\n", 1), encoding="utf-8"
            )
            out2 = io.StringIO()
            code2 = cli.main(
                ["--dir", str(work), "report", "--project", "all", "--offline", "--today", "2026-11-25"],
                out=out2,
            )
            self.assertEqual(code2, 0, out2.getvalue())

            p1_mgr = (p1_s2 / "manager_2026-11-25.html").read_text(encoding="utf-8")
            p2_mgr = (p2_s2 / "manager_2026-11-25.html").read_text(encoding="utf-8")
            self.assertIn("▲ from 4 vs Sprint 1", p1_mgr)
            self.assertIn("4/5", p1_mgr)
            self.assertNotIn("from 2 vs Sprint 1", p1_mgr)
            self.assertNotIn("from 1 vs Sprint 1", p1_mgr)
            self.assertNotIn("2/5", p1_mgr)
            self.assertIn("▼ from 2 vs Sprint 1", p2_mgr)
            self.assertIn("2/5", p2_mgr)
            self.assertNotIn("from 4 vs Sprint 1", p2_mgr)
            self.assertNotIn("4/5", p2_mgr)

    def test_report_project_all_live_client_construction_cached_ids_and_ado_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            vac = _make_calendar(
                root / "vacations.xlsx",
                [("Ari Pine", "Alfa"), ("Bea Cedar", "Alfa"), ("Cam Oak", "Alfa")],
            )
            save_config(
                str(work),
                {
                    "timezone": "Europe/Zurich",
                    "vacations": vac,
                    "state_categories": {"Top Legacy": "InProgress"},
                    "projects": {
                        "PROJ-1": {
                            "organization": ORG_ONE,
                            "project": "AdoProjectOne",
                            "query": "Q1",
                            "teams": {"ALFA": {"count": "stories"}},
                        },
                        "PROJ-2": {
                            "organization": ORG_TWO,
                            "project": "AdoProjectTwo",
                            "query": "Q2",
                            "state_categories": {"top legacy": "Completed", "P2 Old": "Removed"},
                            "teams": {"ALFA": {"count": "stories"}},
                        },
                    },
                },
            )
            p1_dir = Path(project_dir(str(work), "PROJ-1"))
            p2_dir = Path(project_dir(str(work), "PROJ-2"))
            write_team(str(p1_dir / "team.csv"), [Person("Ari Pine", [ARI], "ALFA", None, None)])
            write_team(str(p2_dir / "team.csv"), [Person("Bea Cedar", [BEA], "ALFA", None, None)])
            b1 = _simple_board(ARI, item_id=101, title="P1 Live Story").cache()
            b2 = _simple_board(BEA, item_id=202, title="P2 Live Story").cache()
            _write_cache(p1_dir, b1)
            _write_cache(p2_dir, b2)
            # Decoy root cache whose ID must never leak into per-project cached_ids()
            _write_cache(work, _simple_board(ARI, item_id=999, title="Root Decoy").cache())

            created_clients: list[tuple[str, str]] = []
            fetch_calls: list[tuple[tuple[str, str], str, set[int], dict[str, str]]] = []

            def fake_client_ctor(org: str, project: str):
                created_clients.append((org, project))
                return (org, project)

            def fake_fetch(ado, query, emails, today, history_days, warn, known=None, state_categories=None):
                fetch_calls.append((ado, query, set(known or ()), dict(state_categories or {})))
                return deepcopy(b1 if query == "Q1" else b2)

            out = io.StringIO()
            with (
                mock.patch("ledger.render.Client", side_effect=fake_client_ctor),
                mock.patch("ledger.render.fetch", side_effect=fake_fetch),
            ):
                code = cli.main(
                    ["--dir", str(work), "report", "--project", "all", "--today", "2026-11-13"],
                    client=None,
                    out=out,
                )
            self.assertEqual(code, 0, out.getvalue())
            self.assertEqual(created_clients, [(ORG_ONE, "AdoProjectOne"), (ORG_TWO, "AdoProjectTwo")])
            self.assertEqual(
                fetch_calls,
                [
                    ((ORG_ONE, "AdoProjectOne"), "Q1", {101}, {"Top Legacy": "InProgress"}),
                    (
                        (ORG_TWO, "AdoProjectTwo"),
                        "Q2",
                        {202},
                        {"top legacy": "Completed", "P2 Old": "Removed"},
                    ),
                ],
            )
            self.assertIn(
                "P1 Live Story",
                (p1_dir / "reports" / "sprint-1" / "manager_2026-11-13.html").read_text(encoding="utf-8"),
            )
            self.assertIn(
                "P2 Live Story",
                (p2_dir / "reports" / "sprint-1" / "manager_2026-11-13.html").read_text(encoding="utf-8"),
            )

            # Live AdoError partial failure on B (with and without next_step) while A and C succeed
            for next_step in ("run az login", ""):
                with self.subTest(next_step=next_step):
                    w3 = root / f"ado-err-{'next' if next_step else 'none'}"
                    save_config(
                        str(w3),
                        {
                            "organization": ORG_ONE,
                            "timezone": "Europe/Zurich",
                            "vacations": vac,
                            "projects": {
                                "A": {
                                    "project": "AdoA",
                                    "query": "QA",
                                    "teams": {"ALFA": {"count": "stories"}},
                                },
                                "B": {
                                    "project": "AdoB",
                                    "query": "QB",
                                    "teams": {"ALFA": {"count": "stories"}},
                                },
                                "C": {
                                    "project": "AdoC",
                                    "query": "QC",
                                    "teams": {"ALFA": {"count": "stories"}},
                                },
                            },
                        },
                    )
                    boards = {
                        "QA": _simple_board(ARI, item_id=101, title="Story A").cache(),
                        "QC": _simple_board(CAM, item_id=303, title="Story C").cache(),
                    }
                    for key, name, email in (
                        ("A", "Ari Pine", ARI),
                        ("B", "Bea Cedar", BEA),
                        ("C", "Cam Oak", CAM),
                    ):
                        write_team(
                            str(Path(project_dir(str(w3), key)) / "team.csv"),
                            [Person(name, [email], "ALFA", None, None)],
                        )

                    def failing_fetch(
                        ado,
                        query,
                        emails,
                        today,
                        history_days,
                        warn,
                        known=None,
                        state_categories=None,
                        *,
                        _next_step=next_step,
                        _boards=boards,
                    ):
                        if query == "QB":
                            raise AdoError("HTTP 401 unauthorized", _next_step)
                        return deepcopy(_boards[query])

                    out_err = io.StringIO()
                    with (
                        mock.patch("ledger.render.Client", side_effect=lambda o, p: (o, p)),
                        mock.patch("ledger.render.fetch", side_effect=failing_fetch),
                    ):
                        code_err = cli.main(
                            ["--dir", str(w3), "report", "--project", "all", "--today", "2026-11-13"],
                            client=None,
                            out=out_err,
                        )
                    text = out_err.getvalue()
                    self.assertEqual(code_err, 1, text)
                    self.assertIn("error: [B] HTTP 401 unauthorized", text)
                    if next_step:
                        self.assertIn(f"next: {next_step}", text)
                    else:
                        self.assertNotIn("next: ", text)
                    for ok_key in ("a", "c"):
                        self.assertTrue(
                            (
                                w3 / "projects" / ok_key / "reports" / "sprint-1" / "manager_2026-11-13.html"
                            ).is_file()
                        )
                    self.assertFalse((w3 / "projects" / "b" / "reports").exists())

            # Blank organization/project/query fails fast with ValueError in live mode before Client/fetch
            for field in ("organization", "project", "query"):
                for blank in ("", "   "):
                    with self.subTest(field=field, blank=blank):
                        wb = root / f"blank-{field}-{len(blank)}"
                        entry = {
                            "organization": ORG_ONE,
                            "project": "AdoOne",
                            "query": "Q1",
                            "teams": {"ALFA": {"count": "stories"}},
                        }
                        entry[field] = blank
                        save_config(
                            str(wb),
                            {
                                "timezone": "Europe/Zurich",
                                "vacations": vac,
                                "projects": {"PROJ-1": entry},
                            },
                        )
                        write_team(
                            str(Path(project_dir(str(wb), "PROJ-1")) / "team.csv"),
                            [Person("Ari Pine", [ARI], "ALFA", None, None)],
                        )
                        args = Namespace(
                            dir=str(wb),
                            project="PROJ-1",
                            sprint=None,
                            offline=False,
                            today="2026-11-13",
                            theme=None,
                        )
                        with (
                            mock.patch("ledger.render.Client") as m_client,
                            mock.patch("ledger.render.fetch") as m_fetch,
                            self.assertRaises(ValueError) as cm,
                        ):
                            render.run_report(args, None, io.StringIO(), explicit_today=True)
                        self.assertIn(f"{field} is required for live board fetch", str(cm.exception))
                        m_client.assert_not_called()
                        m_fetch.assert_not_called()

    def test_report_project_all_partial_failure_isolation(self):
        modes = (
            "bad_timezone",
            "missing_team_csv",
            "malformed_team_csv",
            "csv_error_team_csv",
            "truncated_team_csv",
            "corrupt_xlsx",
            "xlsx_missing_workbook",
            "xlsx_corrupt_xml",
            "xlsx_corrupt_deflate",
            "bad_tz_type",
            "bad_waiting_type",
            "bad_history_type",
            "notes_md_is_dir",
            "missing_cache",
        )
        for mode in modes:
            with self.subTest(failure_mode=mode), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                work = root / "work"
                good_vac = _make_calendar(
                    root / "vac.xlsx",
                    [("Ari Pine", "Alfa"), ("Bea Cedar", "Alfa"), ("Cam Oak", "Alfa")],
                )
                bad_vac = root / f"{mode}.xlsx"
                if mode == "corrupt_xlsx":
                    bad_vac.write_bytes(b"not a valid zip archive")
                elif mode == "xlsx_missing_workbook":
                    with zipfile.ZipFile(bad_vac, "w") as z:
                        z.writestr("dummy.txt", "no workbook here")
                elif mode == "xlsx_corrupt_xml":
                    with zipfile.ZipFile(bad_vac, "w") as z:
                        z.writestr("xl/workbook.xml", "<broken")
                elif mode == "xlsx_corrupt_deflate":
                    _write_corrupt_deflate_xlsx(bad_vac)

                proj_b: dict = {
                    "project": "AdoB",
                    "query": "QB",
                    "teams": {"ALFA": {"count": "stories"}},
                }
                if mode == "bad_timezone":
                    proj_b["timezone"] = "Mars/Base"
                elif mode in (
                    "corrupt_xlsx",
                    "xlsx_missing_workbook",
                    "xlsx_corrupt_xml",
                    "xlsx_corrupt_deflate",
                ):
                    proj_b["vacations"] = str(bad_vac)
                elif mode == "bad_tz_type":
                    proj_b["timezone"] = 123
                elif mode == "bad_waiting_type":
                    proj_b["waiting_states"] = "In Review"
                elif mode == "bad_history_type":
                    proj_b["history_days"] = True

                save_config(
                    str(work),
                    {
                        "organization": ORG_ONE,
                        "timezone": "Europe/Zurich",
                        "vacations": good_vac,
                        "projects": {
                            "A": {"project": "AdoA", "query": "QA", "teams": {"ALFA": {"count": "stories"}}},
                            "B": proj_b,
                            "C": {"project": "AdoC", "query": "QC", "teams": {"ALFA": {"count": "stories"}}},
                        },
                    },
                )
                for key, name, email in (
                    ("A", "Ari Pine", ARI),
                    ("B", "Bea Cedar", BEA),
                    ("C", "Cam Oak", CAM),
                ):
                    rdir = Path(project_dir(str(work), key))
                    if not (key == "B" and mode == "missing_team_csv"):
                        if key == "B" and mode == "malformed_team_csv":
                            rdir.mkdir(parents=True, exist_ok=True)
                            (rdir / "team.csv").write_text(
                                "name,email\nBea Cedar,bea@vendor.example\n", encoding="utf-8"
                            )
                        elif key == "B" and mode == "csv_error_team_csv":
                            rdir.mkdir(parents=True, exist_ok=True)
                            oversized = "x" * (csv.field_size_limit() + 1)
                            (rdir / "team.csv").write_text(
                                f"name,email,team,joined,left,allocation\n{oversized},bea@vendor.example,ALFA,,,1\n",
                                encoding="utf-8",
                            )
                        elif key == "B" and mode == "truncated_team_csv":
                            rdir.mkdir(parents=True, exist_ok=True)
                            (rdir / "team.csv").write_text(
                                "name,email,team,joined,left,allocation\nBea Cedar,bea@vendor.example\n",
                                encoding="utf-8",
                            )
                        else:
                            write_team(str(rdir / "team.csv"), [Person(name, [email], "ALFA", None, None)])
                    if not (key == "B" and mode == "missing_cache"):
                        _write_cache(rdir, _simple_board(email, title=f"Story {key}").cache())
                    if key == "B" and mode == "notes_md_is_dir":
                        (rdir / "reports" / "sprint-1" / "notes.md").mkdir(parents=True, exist_ok=True)

                out = io.StringIO()
                code = cli.main(
                    ["--dir", str(work), "report", "--project", "all", "--offline", "--today", "2026-11-13"],
                    out=out,
                )
                text = out.getvalue()
                self.assertEqual(code, 1, text)
                self.assertLess(text.index("project: A"), text.index("project: B"))
                self.assertLess(text.index("project: B"), text.index("project: C"))
                self.assertNotIn("error: [B] project B:", text)
                err_line = next((ln for ln in text.splitlines() if ln.startswith("error: [B] ")), "")
                self.assertTrue(err_line, text)

                expected_cause = {
                    "bad_timezone": "Mars/Base",
                    "missing_team_csv": "team.csv",
                    "malformed_team_csv": "team.csv",
                    "csv_error_team_csv": "team.csv",
                    "truncated_team_csv": "team.csv",
                    "corrupt_xlsx": str(bad_vac),
                    "xlsx_missing_workbook": str(bad_vac),
                    "xlsx_corrupt_xml": str(bad_vac),
                    "xlsx_corrupt_deflate": str(bad_vac),
                    "bad_tz_type": "timezone must be a string",
                    "bad_waiting_type": "waiting_states must be a list of strings",
                    "bad_history_type": "history_days must be a non-negative integer",
                    "notes_md_is_dir": "notes.md",
                    "missing_cache": "cache",
                }[mode]
                self.assertIn(expected_cause, err_line)

                if mode == "missing_cache":
                    self.assertIn("next: run without --offline", text)
                else:
                    self.assertNotIn("next: ", text)
                # A and C both succeeded and wrote their reports; B wrote no HTML reports
                for ok_key in ("a", "c"):
                    self.assertTrue(
                        (
                            work / "projects" / ok_key / "reports" / "sprint-1" / "manager_2026-11-13.html"
                        ).is_file(),
                        f"{ok_key} report missing for {mode}",
                    )
                    self.assertTrue(
                        (work / "projects" / ok_key / "reports" / "sprint-1" / "dm_2026-11-13.html").is_file()
                    )
                if mode == "notes_md_is_dir":
                    b_s1 = work / "projects" / "b" / "reports" / "sprint-1"
                    self.assertFalse((b_s1 / "manager_2026-11-13.html").exists())
                    self.assertFalse((b_s1 / "dm_2026-11-13.html").exists())
                else:
                    self.assertFalse((work / "projects" / "b" / "reports").exists())

    def test_report_project_all_invalid_today_fails_once_up_front(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            vac = _make_calendar(root / "vac.xlsx", [("Ari Pine", "Alfa")])
            save_config(
                str(work),
                {
                    "organization": ORG_ONE,
                    "timezone": "Europe/Zurich",
                    "vacations": vac,
                    "projects": {
                        "A": {"project": "AdoA", "query": "QA", "teams": {"ALFA": {"count": "stories"}}},
                        "B": {"project": "AdoB", "query": "QB", "teams": {"ALFA": {"count": "stories"}}},
                        "C": {"project": "AdoC", "query": "QC", "teams": {"ALFA": {"count": "stories"}}},
                    },
                },
            )
            out = io.StringIO()
            code = cli.main(
                ["--dir", str(work), "report", "--project", "all", "--offline", "--today", "bad-date"],
                out=out,
            )
            text = out.getvalue()
            self.assertEqual(code, 1, text)
            self.assertEqual(text.count("error:"), 1, text)
            self.assertNotIn("project: A", text)
            for key in ("a", "b", "c"):
                self.assertFalse((work / "projects" / key / "reports").exists())

    def test_report_project_named_sprint_and_per_project_theme_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = self._build_collision_workspace(root)

            # 1. Valid --project NAME --sprint "Sprint 1" selects Sprint 1 even after Sprint 2 ends
            for key, email in (("PROJ-1", ARI), ("PROJ-2", BEA)):
                rdir = Path(project_dir(str(work), key))
                b = (
                    Board()
                    .sprint("Sprint 1", "2026-10-26", "2026-11-06")
                    .sprint("Sprint 2", "2026-11-09", "2026-11-20")
                )
                b.item(101, title=f"{key} Sprint1 Item").at(
                    "2026-10-26 09:00", state="Active", iteration="Proj\\Sprint 1", assigned=email
                ).at("2026-11-05 15:00", state="Closed")
                b.item(102, title=f"{key} Sprint2 Item").at(
                    "2026-11-09 09:00", state="Active", iteration="Proj\\Sprint 2", assigned=email
                ).at("2026-11-19 15:00", state="Closed")
                _write_cache(rdir, b.cache(fetched="2026-11-25T10:00:00Z"))

            out_sp = io.StringIO()
            code_sp = cli.main(
                [
                    "--dir",
                    str(work),
                    "report",
                    "--project",
                    "PROJ-1",
                    "--sprint",
                    "Sprint 1",
                    "--offline",
                    "--today",
                    "2026-11-25",
                ],
                out=out_sp,
            )
            self.assertEqual(code_sp, 0, out_sp.getvalue())
            self.assertIn("project: PROJ-1\n", out_sp.getvalue())
            self.assertIn("sprint: Sprint 1\n", out_sp.getvalue())
            p1_s1_mgr = (
                work / "projects" / "proj-1" / "reports" / "sprint-1" / "manager_2026-11-25.html"
            ).read_text(encoding="utf-8")
            self.assertIn("PROJ-1 Sprint1 Item", p1_s1_mgr)
            self.assertNotIn("PROJ-1 Sprint2 Item", p1_s1_mgr)
            self.assertFalse((work / "projects" / "proj-1" / "reports" / "sprint-2").exists())
            self.assertFalse(
                (work / "projects" / "proj-2" / "reports" / "sprint-1" / "manager_2026-11-25.html").exists()
            )

            # 2. Per-project ready-made theme (.css) overrides shared <DIR>/theme/ for PROJ-1 only
            (work / "proj1-custom.css").write_text(":root{--accent:#aa2244}\n", encoding="utf-8")
            raw = read_raw_config(str(work))
            raw["projects"]["PROJ-1"]["theme"] = "proj1-custom.css"
            save_config(str(work), raw)

            out_th = io.StringIO()
            code_th = cli.main(
                ["--dir", str(work), "report", "--project", "all", "--offline", "--today", "2026-11-25"],
                out=out_th,
            )
            self.assertEqual(code_th, 0, out_th.getvalue())
            p1_mgr = (
                work / "projects" / "proj-1" / "reports" / "sprint-2" / "manager_2026-11-25.html"
            ).read_text(encoding="utf-8")
            p2_mgr = (
                work / "projects" / "proj-2" / "reports" / "sprint-2" / "manager_2026-11-25.html"
            ).read_text(encoding="utf-8")
            self.assertIn("--accent:#aa2244", p1_mgr)
            self.assertNotIn("--accent:#335577", p1_mgr)
            self.assertNotIn("Shared Portfolio Theme", p1_mgr)
            self.assertIn("--accent:#335577", p2_mgr)
            self.assertIn("Shared Portfolio Theme", p2_mgr)
            self.assertNotIn("--accent:#aa2244", p2_mgr)

            # 3. --theme none disables both per-project and shared theming
            out_none = io.StringIO()
            code_none = cli.main(
                [
                    "--dir",
                    str(work),
                    "report",
                    "--project",
                    "all",
                    "--theme",
                    "none",
                    "--offline",
                    "--today",
                    "2026-11-25",
                ],
                out=out_none,
            )
            self.assertEqual(code_none, 0, out_none.getvalue())
            for key in ("proj-1", "proj-2"):
                mgr = (
                    work / "projects" / key / "reports" / "sprint-2" / "manager_2026-11-25.html"
                ).read_text(encoding="utf-8")
                self.assertNotIn("--accent:#aa2244", mgr)
                self.assertNotIn("--accent:#335577", mgr)
                self.assertNotIn("Shared Portfolio Theme", mgr)
                self.assertNotIn("Content-Security-Policy", mgr)

    def test_report_guards_auto_select_and_missing_count_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            vac = _make_calendar(root / "vac.xlsx", [("Ari Pine", "Alfa"), ("Bea Cedar", "Beta")])

            # 1-project multi-project config auto-selects when --project omitted
            save_config(
                str(work),
                {
                    "organization": ORG_ONE,
                    "timezone": "Europe/Zurich",
                    "vacations": vac,
                    "projects": {
                        "PROJ-1": {
                            "project": "AdoProjectOne",
                            "query": "Q1",
                            "teams": {"ALFA": {"count": "stories"}},
                        }
                    },
                },
            )
            rdir1 = Path(project_dir(str(work), "PROJ-1"))
            write_team(
                str(rdir1 / "team.csv"),
                [
                    Person("Ari Pine", [ARI], "ALFA", None, None),
                    Person("Bea Cedar", [BEA], "BETA", None, None),
                ],
            )
            b1 = _simple_board(ARI, title="Alfa item")
            b1.item(102, title="Beta item").at(
                "2026-10-26 09:00", state="Active", iteration="Proj\\Sprint 1", assigned=BEA
            ).at("2026-11-05 15:00", state="Closed")
            _write_cache(rdir1, b1.cache())

            out = io.StringIO()
            code = cli.main(["--dir", str(work), "report", "--offline", "--today", "2026-11-13"], out=out)
            self.assertEqual(code, 0, out.getvalue())
            self.assertIn("project: PROJ-1\n", out.getvalue())
            # Missing counting-level warning references projects.<KEY>.teams
            self.assertIn('projects.PROJ-1.teams["BETA"].count', out.getvalue())
            self.assertTrue((rdir1 / "reports" / "sprint-1" / "manager_2026-11-13.html").is_file())

            # Add second project -> omitting --project now fails listing all keys
            raw = read_raw_config(str(work))
            raw["projects"]["PROJ-2"] = {
                "project": "AdoProjectTwo",
                "query": "Q2",
                "teams": {"ALFA": {"count": "stories"}},
            }
            save_config(str(work), raw)

            out = io.StringIO()
            code = cli.main(["--dir", str(work), "report", "--offline", "--today", "2026-11-13"], out=out)
            self.assertEqual(code, 1)
            self.assertIn("PROJ-1, PROJ-2", out.getvalue())

            # --sprint with --project all rejected unconditionally (both non-empty and empty string) before writing
            rdir2 = Path(project_dir(str(work), "PROJ-2"))
            for sprint_val in ("Sprint 1", ""):
                with self.subTest(sprint_val=sprint_val):
                    out = io.StringIO()
                    code = cli.main(
                        [
                            "--dir",
                            str(work),
                            "report",
                            "--project",
                            "all",
                            "--sprint",
                            sprint_val,
                            "--offline",
                            "--today",
                            "2026-11-13",
                        ],
                        out=out,
                    )
                    self.assertEqual(code, 1)
                    self.assertIn("--sprint cannot be used with --project all", out.getvalue())
                    self.assertFalse((rdir2 / "reports").exists())

            # Unknown --project lists available keys
            out = io.StringIO()
            code = cli.main(
                ["--dir", str(work), "report", "--project", "NOPE", "--offline", "--today", "2026-11-13"],
                out=out,
            )
            self.assertEqual(code, 1)
            self.assertIn("PROJ-1, PROJ-2", out.getvalue())

            # Blank --project rejected
            for blank in ("", "   "):
                with self.subTest(blank=blank):
                    out = io.StringIO()
                    code = cli.main(
                        [
                            "--dir",
                            str(work),
                            "report",
                            "--project",
                            blank,
                            "--offline",
                            "--today",
                            "2026-11-13",
                        ],
                        out=out,
                    )
                    self.assertEqual(code, 1)
                    self.assertIn("--project must not be blank", out.getvalue())

            # Passing --project (named or 'all') on single-project config rejected with ValueError
            single = root / "single"
            save_config(
                str(single), Config(organization=ORG_ONE, project="AdoProjectOne", query="Q1", vacations=vac)
            )
            for proj_val in ("PROJ-1", "all"):
                with self.subTest(single_project_selector=proj_val):
                    out = io.StringIO()
                    code = cli.main(
                        [
                            "--dir",
                            str(single),
                            "report",
                            "--project",
                            proj_val,
                            "--offline",
                            "--today",
                            "2026-11-13",
                        ],
                        out=out,
                    )
                    self.assertEqual(code, 1)
                    self.assertIn("no 'projects' map", out.getvalue())
            args_all = Namespace(
                dir=str(single), project="all", sprint=None, offline=True, today="2026-11-13", theme=None
            )
            with self.assertRaises(ValueError) as cm_all:
                render.run_report(args_all, None, io.StringIO(), explicit_today=True)
            self.assertIn("no 'projects' map", str(cm_all.exception))


class MultiProjectPersonTest(unittest.TestCase):
    def _setup_two_projects(self, root: Path) -> Path:
        work = root / "work"
        vac = _make_calendar(root / "vac.xlsx", [("Ari Pine", "Alfa"), ("Bea Cedar", "Beta")])
        save_config(
            str(work),
            {
                "organization": ORG_ONE,
                "timezone": "Europe/Zurich",
                "vacations": vac,
                "projects": {
                    "PROJ-1": {
                        "project": "AdoProjectOne",
                        "query": "Q1",
                        "teams": {"ALFA": {"count": "stories"}},
                    },
                    "PROJ-2": {
                        "project": "AdoProjectTwo",
                        "query": "Q2",
                        "teams": {"BETA": {"count": "stories"}},
                    },
                },
            },
        )
        for key, name, email, team, wid in (
            ("PROJ-1", "Ari Pine", ARI, "ALFA", 101),
            ("PROJ-2", "Bea Cedar", BEA, "BETA", 202),
        ):
            rdir = Path(project_dir(str(work), key))
            write_team(str(rdir / "team.csv"), [Person(name, [email], team, None, None)])
            _write_cache(rdir, _simple_board(email, item_id=wid, title=f"{key} task").cache())
        return work

    def test_person_with_project_writes_isolated_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = self._setup_two_projects(Path(tmp))
            out = io.StringIO()
            code = cli.main(
                [
                    "--dir",
                    str(work),
                    "person",
                    ARI,
                    "--project",
                    "proj-1",
                    "--offline",
                    "--today",
                    "2026-11-13",
                ],
                out=out,
            )
            self.assertEqual(code, 0, out.getvalue())
            self.assertIn("project: PROJ-1\n", out.getvalue())
            target = work / "projects" / "proj-1" / "people" / "person_Ari_Pine_2026-11-13.html"
            self.assertTrue(target.is_file())
            self.assertIn(str(target), out.getvalue())
            html = target.read_text(encoding="utf-8")
            self.assertIn("Ari Pine", html)
            self.assertIn("#101", html)
            self.assertFalse((work / "people").exists())
            self.assertFalse((work / "projects" / "proj-2" / "people").exists())

    def test_person_auto_select_and_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = self._setup_two_projects(root)

            # 2+ projects without --project -> fails listing keys
            out = io.StringIO()
            code = cli.main(
                ["--dir", str(work), "person", ARI, "--offline", "--today", "2026-11-13"], out=out
            )
            self.assertEqual(code, 1)
            self.assertIn("PROJ-1, PROJ-2", out.getvalue())

            # --project all rejected
            for val in ("all", "ALL"):
                with self.subTest(project=val):
                    out = io.StringIO()
                    code = cli.main(
                        [
                            "--dir",
                            str(work),
                            "person",
                            ARI,
                            "--project",
                            val,
                            "--offline",
                            "--today",
                            "2026-11-13",
                        ],
                        out=out,
                    )
                    self.assertEqual(code, 1)
                    self.assertIn("--project all is only supported on report", out.getvalue())

            # Unknown and blank --project rejected
            out = io.StringIO()
            code = cli.main(
                [
                    "--dir",
                    str(work),
                    "person",
                    ARI,
                    "--project",
                    "NOPE",
                    "--offline",
                    "--today",
                    "2026-11-13",
                ],
                out=out,
            )
            self.assertEqual(code, 1)
            self.assertIn("PROJ-1, PROJ-2", out.getvalue())

            out = io.StringIO()
            code = cli.main(
                ["--dir", str(work), "person", ARI, "--project", "", "--offline", "--today", "2026-11-13"],
                out=out,
            )
            self.assertEqual(code, 1)
            self.assertIn("--project must not be blank", out.getvalue())

            # 1 project configured -> omitting --project auto-selects it
            raw = read_raw_config(str(work))
            del raw["projects"]["PROJ-2"]
            save_config(str(work), raw)
            out = io.StringIO()
            code = cli.main(
                ["--dir", str(work), "person", ARI, "--offline", "--today", "2026-11-13"], out=out
            )
            self.assertEqual(code, 0, out.getvalue())
            self.assertIn("project: PROJ-1\n", out.getvalue())
            self.assertTrue(
                (work / "projects" / "proj-1" / "people" / "person_Ari_Pine_2026-11-13.html").is_file()
            )

            # --project on single-project config rejected
            single = root / "single"
            save_config(str(single), Config(organization=ORG_ONE, project="AdoProjectOne", query="Q1"))
            out = io.StringIO()
            code = cli.main(
                [
                    "--dir",
                    str(single),
                    "person",
                    ARI,
                    "--project",
                    "PROJ-1",
                    "--offline",
                    "--today",
                    "2026-11-13",
                ],
                out=out,
            )
            self.assertEqual(code, 1)
            self.assertIn("no 'projects' map", out.getvalue())

    def test_single_project_commands_emit_no_project_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "single"
            staff = root / "staff.txt"
            staff.write_text(f"Ari Pine <{ARI}>\n", encoding="utf-8")
            vac = _make_calendar(root / "vac.xlsx", [("Ari Pine", "Alfa")])
            board_data = _simple_board(ARI, title="Single story").cache()

            out_init = io.StringIO()
            with mock.patch("ledger.setup.fetch", return_value=deepcopy(board_data)):
                code_init = cli.main(
                    [
                        "--dir",
                        str(work),
                        "init",
                        "--org",
                        ORG_ONE,
                        "--project",
                        "AdoProjectOne",
                        "--query",
                        "Q1",
                        "--staff",
                        str(staff),
                        "--vacations",
                        vac,
                        "--timezone",
                        "Europe/Zurich",
                        "--yes",
                    ],
                    client=object(),
                    out=out_init,
                )
            self.assertEqual(code_init, 0, out_init.getvalue())
            self.assertNotIn("project:", out_init.getvalue())

            out_rep = io.StringIO()
            code_rep = cli.main(
                ["--dir", str(work), "report", "--offline", "--today", "2026-11-13"], out=out_rep
            )
            self.assertEqual(code_rep, 0, out_rep.getvalue())
            self.assertNotIn("project:", out_rep.getvalue())

            out_per = io.StringIO()
            code_per = cli.main(
                ["--dir", str(work), "person", ARI, "--offline", "--today", "2026-11-13"], out=out_per
            )
            self.assertEqual(code_per, 0, out_per.getvalue())
            self.assertNotIn("project:", out_per.getvalue())


if __name__ == "__main__":
    unittest.main()
