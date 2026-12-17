import json
import os
import tempfile
import unittest
from datetime import date

from ledger.config import (
    DEFAULT_MANAGER_METRICS,
    KNOWN_METRICS,
    MAX_LATE_GRACE_DAYS,
    Config,
    Person,
    check_state_categories,
    email_index,
    late_grace_days_of,
    load_config,
    merge_staff,
    merge_state_categories,
    parse_notes,
    parse_staff,
    read_team,
    root_of_iteration,
    save_config,
    write_team,
)
from ledger.metrics import metrics_of, show_flow_of
from ledger.replay import local_tz


class ConfigTest(unittest.TestCase):
    def test_parse_staff_list_formats(self):
        pairs = parse_staff(
            'Maya R. <Maya.R@vendor.example>; "Doe, John" <john.doe@vendor.example>;\nann@vendor.example'
        )
        self.assertEqual(
            pairs,
            [
                ("Maya R.", "maya.r@vendor.example"),
                ("John Doe", "john.doe@vendor.example"),
                ("ann", "ann@vendor.example"),
            ],
        )

    def test_same_name_two_emails_is_one_person(self):
        m = merge_staff([("Tom H.", "tom.h@vendor.example"), ("Tom H.", "tom.h2@vendor.example")])
        self.assertEqual(m, {"Tom H.": ["tom.h@vendor.example", "tom.h2@vendor.example"]})

    def test_team_csv_round_trip_and_case_insensitive_index(self):
        people = [
            Person(
                "Tom H.",
                ["tom.h@vendor.example", "tom.h2@vendor.example"],
                "ALFA",
                date(2024, 11, 4),
                None,
                0.5,
            ),
            Person("Ann", ["ann@vendor.example"], "BETA", None, date(2026, 1, 5)),
        ]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sub", "team.csv")
            write_team(path, people)
            self.assertEqual(read_team(path), people)
            idx = email_index(read_team(path))
        self.assertEqual(idx["TOM.H2@VENDOR.EXAMPLE".lower()].name, "Tom H.")

    def test_markdown_notes_and_legacy_rejection(self):
        n = parse_notes(
            "\ufeff# ALFA\n## Summary\n- Delivered upload\nIn progress: retries\n"
            "## Exec note\nPilot live\n## Note\nfirst\nsecond\n"
            "## Status\namber - QA slot lost\n"
        )
        self.assertEqual(n.summary["ALFA"], "Delivered upload\nIn progress: retries")
        self.assertEqual(n.exec_note["ALFA"], "Pilot live")
        self.assertEqual(n.note["ALFA"], "first\nsecond")
        self.assertEqual(n.status["ALFA"], ("AMBER", "QA slot lost"))
        old = parse_notes("#1 agreed: late\nALFA summary: old")
        self.assertFalse(old.items)
        self.assertFalse(old.summary)
        self.assertTrue(old.warnings)

    def test_markdown_blank_and_invalid_status(self):
        n = parse_notes("# ALFA\n## Status\n\n# BETA\n## Status\npurple - x\n")
        self.assertFalse(n.status)
        self.assertEqual(len(n.warnings), 1)

    def test_config_round_trip_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            save_config(
                d,
                Config(
                    organization="https://dev.azure.com/ORG",
                    teams={"ALFA": {"count": "tasks"}},
                    name_aliases={"Maya Rao": "Maya R."},
                ),
            )
            cfg = load_config(d)
        self.assertEqual(cfg.onboarding_sprints, 2)
        self.assertEqual(
            cfg.not_delivered_reasons,
            ["Removed", "Won't Fix", "Won't Do", "Cut", "Duplicate", "Obsolete", "Deferred", "Abandoned"],
        )
        self.assertEqual(cfg.teams["ALFA"]["count"], "tasks")
        self.assertEqual(cfg.name_aliases, {"Maya Rao": "Maya R."})

        self.assertEqual(cfg.history_days, 200)
        self.assertEqual(cfg.theme, "")
        self.assertEqual(cfg.theme_reports, ["manager"])

    def test_parse_staff_skips_entries_without_email(self):
        warnings = []
        pairs = parse_staff("John Doe; Maya R. <maya@vendor.example>; Tom <tom>", warnings)
        self.assertEqual(pairs, [("Maya R.", "maya@vendor.example")])
        self.assertEqual(len(warnings), 2)
        self.assertIn("John Doe", warnings[0])

    def test_team_csv_bom_and_team_case(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "team.csv")
            with open(path, "w", encoding="utf-8-sig") as f:
                f.write("name,email,team,joined,left,allocation\nAnn,Ann@vendor.example, alfa ,,,1\n")
            self.assertEqual(read_team(path), [Person("Ann", ["ann@vendor.example"], "ALFA", None, None)])

    def test_blank_email_cell_yields_no_email(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "team.csv")
            with open(path, "w") as f:
                f.write("name,email,team,joined,left,allocation\nAnn,,ALFA,,,1\n")
            self.assertEqual(read_team(path), [Person("Ann", [], "ALFA", None, None)])

    def test_write_team_round_trip_for_person_with_no_email(self):
        people = [Person("Ann", [], "ALFA", None, None)]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "team.csv")
            write_team(path, people)
            with open(path) as f:
                self.assertEqual(f.read().splitlines()[1], "Ann,,ALFA,,,1")
            self.assertEqual(read_team(path), people)

    def test_parse_staff_drops_trailing_tag_in_parentheses(self):
        pairs = parse_staff(
            'Maya Rao (external) <maya@vendor.example>; "Doe, John (ext)" <jd@vendor.example>'
        )
        self.assertEqual(pairs, [("Maya Rao", "maya@vendor.example"), ("John Doe", "jd@vendor.example")])

    def test_count_accepts_a_type_list(self):
        cfg, _ = self.load({"teams": {"ALFA": {"count": ["User Story", "Bug"]}}})
        self.assertEqual(cfg.teams["ALFA"]["count"], ["User Story", "Bug"])
        for bad in ([], [""], ["Bug", 3]):
            with self.assertRaises(ValueError) as e:
                self.load({"teams": {"ALFA": {"count": bad}}})
            self.assertIn("list of work item types", str(e.exception))

    def load(self, raw):
        warnings = []
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "config.json"), "w") as f:
                json.dump(raw, f)
            return load_config(d, warnings.append), warnings

    def test_unknown_config_keys_are_a_warning(self):
        cfg, warnings = self.load({"timezone": "UTC", "waiting_state": ["QA"], "zzz": 1})
        self.assertEqual(cfg.waiting_states, [])
        self.assertEqual(warnings, ["config.json keys not recognised and ignored: waiting_state, zzz"])

    def test_bad_count_and_timezone_are_errors(self):
        with self.assertRaises(ValueError) as e:
            self.load({"teams": {"ALFA": {"count": "story"}}})
        self.assertIn("ALFA", str(e.exception))
        with self.assertRaises(ValueError) as e:
            self.load({"timezone": "Europe/Zürich"})
        self.assertIn("Europe/Zürich", str(e.exception))
        with self.assertRaises(ValueError):
            local_tz("Nowhere/City")

    def test_manager_metrics_and_show_flow_defaults_and_resolution(self):
        cfg, warnings = self.load(
            {
                "teams": {
                    "alfa": {"count": "stories"},
                    "BETA": {"count": "tasks", "metrics": [], "show_flow": False},
                    "GAMMA": {"metrics": ["po_satisfaction", "planned"], "show_flow": True},
                }
            }
        )
        self.assertEqual(warnings, [])
        self.assertEqual(cfg.manager_metrics, list(DEFAULT_MANAGER_METRICS))
        self.assertEqual(KNOWN_METRICS, (*DEFAULT_MANAGER_METRICS, "po_satisfaction"))
        self.assertTrue(cfg.show_flow)
        # Case-insensitive lookup + inheritance
        self.assertEqual(metrics_of(cfg, "ALFA"), list(DEFAULT_MANAGER_METRICS))
        self.assertTrue(show_flow_of(cfg, "ALFA"))
        # Unconfigured team inherits global
        self.assertEqual(metrics_of(cfg, "DELTA"), list(DEFAULT_MANAGER_METRICS))
        self.assertTrue(show_flow_of(cfg, "DELTA"))
        # Explicit [] and False override global
        self.assertEqual(metrics_of(cfg, "BETA"), [])
        self.assertFalse(show_flow_of(cfg, "BETA"))
        # Custom ordering + explicit True
        self.assertEqual(metrics_of(cfg, "GAMMA"), ["po_satisfaction", "planned"])
        self.assertTrue(show_flow_of(cfg, "GAMMA"))
        # Global overrides inherited by teams without explicit overrides
        cfg2, _ = self.load(
            {
                "manager_metrics": ["delivered", "build_time"],
                "show_flow": False,
                "teams": {"ALFA": {"count": "stories"}, "BETA": {"show_flow": True}},
            }
        )
        self.assertEqual(metrics_of(cfg2, "ALFA"), ["delivered", "build_time"])
        self.assertFalse(show_flow_of(cfg2, "ALFA"))
        self.assertTrue(show_flow_of(cfg2, "BETA"))

    def test_invalid_metrics_and_show_flow_raise_value_error(self):
        bad_metrics = [
            None,
            "planned",
            123,
            {"planned": True},
            [123],
            [{"x": 1}],
            [None],
            ["planned", "bogus"],
            ["planned", "delivered", "planned"],
        ]
        for bad in bad_metrics:
            with self.assertRaises(ValueError):
                self.load({"manager_metrics": bad})
            with self.assertRaises(ValueError) as cm:
                self.load({"teams": {"ALFA": {"metrics": bad}}})
            self.assertIn("ALFA", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            self.load({"teams": {"ALFA": {"metrics": ["planned", "bogus"]}}})
        self.assertIn("bogus", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            self.load({"manager_metrics": ["planned", "delivered", "planned"]})
        self.assertIn("planned", str(cm.exception))
        for bad in (None, 0, 1, "true", "false", []):
            with self.assertRaises(ValueError):
                self.load({"show_flow": bad})
            with self.assertRaises(ValueError) as cm:
                self.load({"teams": {"ALFA": {"show_flow": bad}}})
            self.assertIn("ALFA", str(cm.exception))

    def test_invalid_teams_case_collision_and_unknown_team_keys(self):
        for bad in (None, [], "ALFA"):
            with self.assertRaises(ValueError):
                self.load({"teams": bad})
        for bad in (None, [], "stories", 1):
            with self.assertRaises(ValueError) as cm:
                self.load({"teams": {"ALFA": bad}})
            self.assertIn("ALFA", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            self.load({"teams": {"alfa": {"count": "stories"}, "ALFA": {"count": "tasks"}}})
        self.assertIn("ALFA", str(cm.exception))
        self.assertIn("alfa", str(cm.exception))
        cfg, warnings = self.load({"teams": {"ALFA": {"count": "stories", "zzz": 1, "aaa": 2}}})
        self.assertEqual(cfg.teams["ALFA"]["count"], "stories")
        self.assertEqual(len(warnings), 1)
        self.assertIn("ALFA", warnings[0])
        self.assertIn("aaa, zzz", warnings[0])

    def test_iteration_root_validation_and_normalization(self):
        for raw_root in ("Proj\\TeamA", "Proj\\TeamA\\", "  \\Proj\\TeamA\\\\  "):
            with self.subTest(iteration_root=raw_root):
                cfg, warnings = self.load(
                    {"teams": {"ALFA": {"count": "stories", "iteration_root": raw_root}}}
                )
                self.assertEqual(warnings, [])
                self.assertEqual(cfg.teams["ALFA"]["iteration_root"], "Proj\\TeamA")
        for bad in ("", "   ", "\\\\", None, 123, []):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as cm:
                    self.load({"teams": {"ALFA": {"count": "stories", "iteration_root": bad}}})
                self.assertIn("ALFA", str(cm.exception))

    def test_root_of_iteration_container_and_overlap_guards(self):
        # Dated parent > 42 days (43 days inclusive) strips; dated parent <= 42 days (42 days inclusive) stays.
        long_parent = [
            {"path": "Proj\\Rel43", "name": "Rel43", "start": "2026-10-01", "end": "2026-11-12"},
            {"path": "Proj\\Rel43\\S1", "name": "S1", "start": "2026-10-01", "end": "2026-10-14"},
        ]
        short_parent = [
            {"path": "Proj\\Rel42", "name": "Rel42", "start": "2026-10-01", "end": "2026-11-11"},
            {"path": "Proj\\Rel42\\S1", "name": "S1", "start": "2026-10-01", "end": "2026-10-14"},
        ]
        self.assertEqual(root_of_iteration("Proj\\Rel43\\S1", long_parent), "Proj")
        self.assertEqual(root_of_iteration("Proj\\Rel42\\S1", short_parent), "Proj\\Rel42")

        # Multi-level undated period containers strip both Q4 and 2026, preserving project root (len(parts) > 1).
        multi = [
            {
                "path": "Proj\\TeamA\\2026\\Q4\\Sprint 1",
                "name": "Sprint 1",
                "start": "2026-10-05",
                "end": "2026-10-16",
            },
            {
                "path": "Proj\\TeamA\\2026\\Q4\\Sprint 2",
                "name": "Sprint 2",
                "start": "2026-10-19",
                "end": "2026-10-30",
            },
        ]
        self.assertEqual(root_of_iteration("Proj\\TeamA\\2026\\Q4\\Sprint 1", multi), "Proj\\TeamA")
        self.assertEqual(
            root_of_iteration(
                "2026\\Sprint 1",
                [{"path": "2026\\Sprint 1", "name": "Sprint 1", "start": "2026-10-05", "end": "2026-10-16"}],
            ),
            "2026",
        )

        # Overlap guard: two overlapping sprints under an undated period container preserve Proj\PI-4.
        overlapping = [
            {"path": "Proj\\PI-4\\S1", "name": "S1", "start": "2026-10-19", "end": "2026-10-30"},
            {"path": "Proj\\PI-4\\S2", "name": "S2", "start": "2026-10-26", "end": "2026-11-06"},
        ]
        self.assertEqual(root_of_iteration("Proj\\PI-4\\S1", overlapping), "Proj\\PI-4")
        self.assertEqual(root_of_iteration("Proj\\PI-4\\S2", overlapping), "Proj\\PI-4")
        # Non-overlapping sprints under the same container strip PI-4.
        non_overlapping = [
            {"path": "Proj\\PI-4\\S1", "name": "S1", "start": "2026-10-19", "end": "2026-10-30"},
            {"path": "Proj\\PI-4\\S2", "name": "S2", "start": "2026-11-02", "end": "2026-11-13"},
        ]
        self.assertEqual(root_of_iteration("Proj\\PI-4\\S1", non_overlapping), "Proj")

    def test_theme_and_theme_reports_validation(self):
        cfg, warnings = self.load({})
        self.assertEqual(warnings, [])
        self.assertEqual(cfg.theme, "")
        self.assertEqual(cfg.theme_reports, ["manager"])

        for reports in ([], ["dm"], ["manager", "dm", "person"]):
            cfg, warnings = self.load({"theme": "brand/style.css", "theme_reports": reports})
            self.assertEqual(warnings, [])
            self.assertEqual(cfg.theme, "brand/style.css")
            self.assertEqual(cfg.theme_reports, reports)

        for bad_theme in (None, True, 123, ["a.css"], {"path": "a.css"}):
            with self.assertRaises(ValueError):
                self.load({"theme": bad_theme})

        for bad_reports in (
            None,
            "manager",
            123,
            {"manager": True},
            [123],
            [None],
            ["manager", "bogus"],
            ["manager", "dm", "manager"],
        ):
            with self.assertRaises(ValueError):
                self.load({"theme_reports": bad_reports})

    def test_late_grace_days_defaults_resolution_and_positional_config(self):
        cfg, warnings = self.load({})
        self.assertEqual(warnings, [])
        self.assertEqual(cfg.late_grace_days, 0)
        self.assertEqual(late_grace_days_of(cfg, "ALFA"), 0)

        # Positional construction of all pre-existing Config fields remains intact.
        positional = Config(
            "https://dev.azure.com/ORG",
            "Proj",
            "Q",
            "UTC",
            {"ALFA": {"count": "stories"}},
            list(DEFAULT_MANAGER_METRICS),
            True,
            2,
            [],
            [],
            [],
            [],
            [],
            "",
            "",
            {},
            {},
            200,
            "",
            ["manager"],
        )
        self.assertEqual(positional.late_grace_days, 0)

        cfg2, warnings2 = self.load(
            {
                "late_grace_days": 2,
                "teams": {
                    "alfa": {"count": "stories"},
                    "BETA": {"count": "tasks", "late_grace_days": 0},
                    "GAMMA": {"count": "stories", "late_grace_days": MAX_LATE_GRACE_DAYS},
                },
            }
        )
        self.assertEqual(warnings2, [])
        self.assertEqual(late_grace_days_of(cfg2, "ALFA"), 2)
        self.assertEqual(late_grace_days_of(cfg2, "beta"), 0)
        self.assertEqual(late_grace_days_of(cfg2, "GAMMA"), MAX_LATE_GRACE_DAYS)
        self.assertEqual(late_grace_days_of(cfg2, "DELTA"), 2)

        # Programmatic Config without load_config() still falls back safely.
        raw_cfg = Config(
            late_grace_days=True,  # type: ignore[arg-type]
            teams={
                "ALFA": {"late_grace_days": -1},  # type: ignore[typeddict-item]
                "BETA": {"late_grace_days": "1"},  # type: ignore[typeddict-item]
                "GAMMA": {"late_grace_days": 3},
            },
        )
        self.assertEqual(late_grace_days_of(raw_cfg, "ALFA"), 0)
        self.assertEqual(late_grace_days_of(raw_cfg, "BETA"), 0)
        self.assertEqual(late_grace_days_of(raw_cfg, "GAMMA"), 3)
        raw_cfg_valid_global = Config(
            late_grace_days=2,
            teams={"ALFA": {"late_grace_days": 366}},
        )
        self.assertEqual(late_grace_days_of(raw_cfg_valid_global, "ALFA"), 2)

    def test_late_grace_days_invalid_values_warn_fallback_and_clean_round_trip(self):
        bad_values = (-1, 1.5, True, False, "1", None, [], MAX_LATE_GRACE_DAYS + 1)
        for bad in bad_values:
            with self.subTest(scope="global", bad=bad):
                cfg, warnings = self.load({"late_grace_days": bad})
                self.assertEqual(cfg.late_grace_days, 0)
                self.assertEqual(late_grace_days_of(cfg, "ALFA"), 0)
                self.assertEqual(len(warnings), 1)
                self.assertIn("late_grace_days", warnings[0])
            with self.subTest(scope="team", bad=bad):
                cfg, warnings = self.load(
                    {
                        "late_grace_days": 2,
                        "teams": {"ALFA": {"count": "stories", "late_grace_days": bad}},
                    }
                )
                self.assertNotIn("late_grace_days", cfg.teams["ALFA"])
                self.assertEqual(late_grace_days_of(cfg, "ALFA"), 2)
                self.assertEqual(len(warnings), 1)
                self.assertIn("ALFA", warnings[0])
                self.assertIn("late_grace_days", warnings[0])

        # load -> save -> reload produces zero warnings, persists global as 0,
        # drops bad team override, and preserves valid explicit 0 override.
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "late_grace_days": "bad",
                        "teams": {
                            "ALFA": {"count": "stories", "late_grace_days": True},
                            "BETA": {"count": "tasks", "late_grace_days": 0},
                        },
                    },
                    f,
                )
            first_warnings: list[str] = []
            cfg = load_config(d, first_warnings.append)
            self.assertEqual(len(first_warnings), 2)
            self.assertEqual(cfg.late_grace_days, 0)
            self.assertNotIn("late_grace_days", cfg.teams["ALFA"])
            self.assertEqual(cfg.teams["BETA"]["late_grace_days"], 0)
            save_config(d, cfg)
            reload_warnings: list[str] = []
            reloaded = load_config(d, reload_warnings.append)
            self.assertEqual(reload_warnings, [])
            self.assertEqual(reloaded.late_grace_days, 0)
            self.assertNotIn("late_grace_days", reloaded.teams["ALFA"])
            self.assertEqual(reloaded.teams["BETA"]["late_grace_days"], 0)

    def test_state_categories_validation_round_trip_and_merge(self):
        cfg, warnings = self.load({})
        self.assertEqual(warnings, [])
        self.assertEqual(cfg.state_categories, {})

        with tempfile.TemporaryDirectory() as d:
            save_config(
                d,
                Config(state_categories={"Legacy Review": "InProgress", "Old Done": "Completed"}),
            )
            reloaded = load_config(d)
        self.assertEqual(
            reloaded.state_categories,
            {"Legacy Review": "InProgress", "Old Done": "Completed"},
        )

        for bad in (
            None,
            [],
            "InProgress",
            123,
            {"": "InProgress"},
            {"   ": "InProgress"},
            {"Legacy": "Bogus"},
            {"Legacy": "inprogress"},
            {"Legacy": None},
            {"Legacy": 123},
            {"Legacy": ["InProgress"]},
            {"Legacy Review": "InProgress", "legacy review": "Completed"},
            {" Legacy ": "InProgress", "Legacy": "Completed"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.load({"state_categories": bad})

        cfg_padded, warnings_padded = self.load(
            {"state_categories": {"  Legacy Review  ": "InProgress", "\tOld Done ": "Completed"}}
        )
        self.assertEqual(warnings_padded, [])
        self.assertEqual(
            cfg_padded.state_categories,
            {"Legacy Review": "InProgress", "Old Done": "Completed"},
        )

        with self.assertRaises(ValueError):
            check_state_categories([(123, "InProgress")], "test")

        base = {"  Legacy Review  ": "Proposed", " Old Done ": "Completed"}
        override = {"  legacy review  ": "InProgress", " Cut State ": "Removed"}
        merged = merge_state_categories(base, override)
        self.assertEqual(
            merged,
            {"Old Done": "Completed", "legacy review": "InProgress", "Cut State": "Removed"},
        )
        self.assertEqual(base, {"  Legacy Review  ": "Proposed", " Old Done ": "Completed"})


if __name__ == "__main__":
    unittest.main()
