"""Tests for tools/verify_deploy.py.

Fully offline: the HA fetch is injected or OPENER is patched. Stdlib
only.

Run from the repo root:

    python3 -m unittest discover -s tests/verify_deploy
"""

import contextlib
import http.client
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import urllib.response
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import verify_deploy  # noqa: E402

TOKEN = "s3cr3t-token-value"


def write(root, rel, text):
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class CollectIdsTest(unittest.TestCase):
    def collect(self, files):
        with tempfile.TemporaryDirectory() as tmp:
            for rel, text in files.items():
                write(tmp, rel, text)
            return verify_deploy.collect_ids(Path(tmp))

    def test_quoting_variants(self):
        got = self.collect(
            {
                "automations/a.yaml": 'id: "1111111111111"\nalias: A\n',
                "automations/b.yaml": "id: '2222222222222'\nalias: B\n",
                "automations/c.yaml": "id: 3333333333333\nalias: C\n",
                "automations/d.yaml": "id: 4444444444444  # note\n",
                "automations/e.yaml": 'id: "5555555555555" # note\n',
            }
        )
        self.assertEqual(
            got,
            [
                ("1111111111111", "automations/a.yaml"),
                ("2222222222222", "automations/b.yaml"),
                ("3333333333333", "automations/c.yaml"),
                ("4444444444444", "automations/d.yaml"),
                ("5555555555555", "automations/e.yaml"),
            ],
        )

    def test_indented_trigger_id_ignored_before_top_level_id(self):
        text = (
            "alias: X\n"
            "triggers:\n"
            "  - trigger: state\n"
            "    id: trigger_one\n"
            "  - id: trigger_two\n"
            "id: '9999999999999'\n"
        )
        got = self.collect({"automations/x.yaml": text})
        self.assertEqual(got, [("9999999999999", "automations/x.yaml")])

    def test_only_indented_ids_means_skipped(self):
        text = "alias: X\ntriggers:\n  - id: trigger_one\n"
        self.assertEqual(
            self.collect({"automations/x.yaml": text}),
            [(None, "automations/x.yaml")],
        )

    def test_first_top_level_id_wins(self):
        text = "id: '1111111111111'\nid: '2222222222222'\n"
        got = self.collect({"automations/x.yaml": text})
        self.assertEqual(got, [("1111111111111", "automations/x.yaml")])

    def test_file_without_id_yields_none(self):
        got = self.collect(
            {
                "automations/noid.yaml": "alias: nothing\n",
                "automations/has.yaml": "id: '1234567890123'\n",
            }
        )
        self.assertEqual(
            got,
            [
                ("1234567890123", "automations/has.yaml"),
                (None, "automations/noid.yaml"),
            ],
        )

    def test_utf8_bom_before_id_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "automations" / "bom.yaml"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"\xef\xbb\xbfid: '1234567890123'\nalias: B\n")
            got = verify_deploy.collect_ids(Path(tmp))
        self.assertEqual(got, [("1234567890123", "automations/bom.yaml")])

    def test_non_yaml_ignored(self):
        got = self.collect(
            {
                "automations/README.md": "id: '1111111111111'\n",
                "automations/notes.txt": "id: '2222222222222'\n",
                "automations/real.yaml": "id: '3333333333333'\n",
            }
        )
        self.assertEqual(got, [("3333333333333", "automations/real.yaml")])

    def test_recursive_and_non_ascii_subdir(self):
        got = self.collect(
            {
                "automations/golvvärme/a.yaml": "id: '1111111111111'\n",
                "automations/deep/er/b.yaml": "id: '2222222222222'\n",
            }
        )
        self.assertEqual(
            sorted(got),
            [
                ("1111111111111", "automations/golvvärme/a.yaml"),
                ("2222222222222", "automations/deep/er/b.yaml"),
            ],
        )

    def test_only_automations_dir_is_scanned(self):
        got = self.collect(
            {
                "other/a.yaml": "id: '1111111111111'\n",
                "automations/b.yaml": "id: '2222222222222'\n",
            }
        )
        self.assertEqual(got, [("2222222222222", "automations/b.yaml")])

    def test_sorted_by_relative_posix_path(self):
        got = self.collect(
            {
                "automations/zaptec/Battery_hold.yaml": "id: '3'\n",
                "automations/belysning/z.yaml": "id: '2'\n",
                "automations/belysning/a.yaml": "id: '1'\n",
                "automations/avfuktare/m.yaml": "id: '0'\n",
            }
        )
        self.assertEqual(
            [rel for _, rel in got],
            [
                "automations/avfuktare/m.yaml",
                "automations/belysning/a.yaml",
                "automations/belysning/z.yaml",
                "automations/zaptec/Battery_hold.yaml",
            ],
        )
        self.assertEqual([i for i, _ in got], ["0", "1", "2", "3"])

    def test_real_repo_ids_are_13_digit_and_unique(self):
        got = verify_deploy.collect_ids(ROOT)
        self.assertTrue(got, "expected at least one automation id")
        ids = [i for i, _ in got]
        self.assertNotIn(None, ids)
        for i in ids:
            self.assertRegex(i, r"^\d{13}$")
        self.assertEqual(len(ids), len(set(ids)))


class SlugifyTest(unittest.TestCase):
    def test_examples(self):
        cases = {
            "P1 fas 1 filtrerad": "p1_fas_1_filtrerad",
            "VictoriaMetrics dataalder": "victoriametrics_dataalder",
            "Golvv\u00e4rme": "golvvarme",
        }
        for name, want in cases.items():
            with self.subTest(name=name):
                self.assertEqual(verify_deploy.slugify(name), want)

    def test_leading_and_trailing_punctuation_stripped(self):
        self.assertEqual(verify_deploy.slugify("  --Foo bar!! "), "foo_bar")
        self.assertEqual(verify_deploy.slugify("(P1) fas"), "p1_fas")

    def test_runs_of_other_characters_collapse(self):
        self.assertEqual(verify_deploy.slugify("a  -- /b"), "a_b")
        self.assertEqual(verify_deploy.slugify("A_B"), "a_b")

    def test_swedish_letters_lose_accents(self):
        self.assertEqual(verify_deploy.slugify("\u00c5ngv\u00e4der \u00d6"), "angvader_o")


class CollectSensorIdsTest(unittest.TestCase):
    def collect(self, files):
        with tempfile.TemporaryDirectory() as tmp:
            for rel, text in files.items():
                write(tmp, rel, text)
            return verify_deploy.collect_sensor_ids(Path(tmp))

    def test_two_space_and_dash_forms(self):
        got = self.collect(
            {
                "sensors/a.yaml": (
                    "- platform: statistics\n"
                    "  name: Alpha One\n"
                    "- name: Beta Two\n"
                    "  platform: filter\n"
                )
            }
        )
        self.assertEqual(got, ["sensor.alpha_one", "sensor.beta_two"])

    def test_quoting_and_trailing_comment(self):
        got = self.collect(
            {
                "sensors/a.yaml": (
                    '  name: "Double Q"\n'
                    "  name: 'Single Q'\n"
                    "  name: Plain\n"
                    "  name: Commented  # note\n"
                    '  name: "Quoted Comment" # note\n'
                )
            }
        )
        self.assertEqual(
            got,
            [
                "sensor.commented",
                "sensor.double_q",
                "sensor.plain",
                "sensor.quoted_comment",
                "sensor.single_q",
            ],
        )

    def test_deeper_name_ignored(self):
        got = self.collect(
            {
                "sensors/a.yaml": (
                    "  name: Top\n"
                    "    name: Nested\n"
                    "      name: Deeper\n"
                    "  attributes:\n"
                    "    name: AlsoNested\n"
                    "  - name: Dash In List Under Key\n"
                )
            }
        )
        self.assertIn("sensor.top", got)
        for bad in (
            "sensor.nested",
            "sensor.deeper",
            "sensor.alsonested",
            "sensor.dash_in_list_under_key",
        ):
            self.assertNotIn(bad, got)

    def test_only_sensors_dir_top_level_yaml_scanned(self):
        got = self.collect(
            {
                "sensors/a.yaml": "  name: In Sensors\n",
                "sensors/sub/b.yaml": "  name: Too Deep\n",
                "sensors/notes.txt": "  name: Not Yaml\n",
                "other/c.yaml": "  name: Elsewhere\n",
                "automations/d.yaml": "  name: Automation\n",
            }
        )
        self.assertEqual(got, ["sensor.in_sensors"])

    def test_sorted_and_deduplicated(self):
        got = self.collect(
            {
                "sensors/b.yaml": "  name: Zed\n  name: Alpha\n",
                "sensors/a.yaml": "  name: Alpha\n  name: Mid\n",
            }
        )
        self.assertEqual(got, ["sensor.alpha", "sensor.mid", "sensor.zed"])

    def test_no_sensors_dir_is_empty(self):
        self.assertEqual(self.collect({"automations/a.yaml": "id: '1'\n"}), [])

    def test_real_repo_sensor_ids(self):
        self.assertEqual(
            verify_deploy.collect_sensor_ids(ROOT),
            [
                "sensor.p1_fas_1_filtrerad",
                "sensor.p1_fas_2_filtrerad",
                "sensor.p1_fas_3_filtrerad",
                "sensor.victoriametrics_dataalder",
            ],
        )


class TemplateTest(unittest.TestCase):
    def test_template_mentions_required_pieces(self):
        t = verify_deploy.TEMPLATE
        self.assertIsInstance(t, str)
        self.assertIn('attributes.get("id")', t)
        self.assertIn('integration_entities("template")', t)
        self.assertIn("to_json", t)

    def test_template_mentions_duplicates_check(self):
        t = verify_deploy.TEMPLATE
        self.assertIn("duplicates", t)
        self.assertIn("regex_replace", t)

    def test_template_mentions_sensors_list(self):
        t = verify_deploy.TEMPLATE
        self.assertIn("sensors", t)
        self.assertIn("states.sensor", t)

    def test_template_mentions_restored(self):
        self.assertIn("restored", verify_deploy.TEMPLATE)


class FetchTest(unittest.TestCase):
    def test_request_shape(self):
        seen = {}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"automations": [], "templates": []}'

        class FakeOpener:
            def open(self, req, *args, **kwargs):
                seen["req"] = req
                seen["kwargs"] = kwargs
                seen["args"] = args
                return Resp()

        with mock.patch.object(verify_deploy, "OPENER", FakeOpener()):
            out = verify_deploy.fetch("http://ha.local:8123/", TOKEN)
        req = seen["req"]
        self.assertEqual(req.full_url, "http://ha.local:8123/api/template")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Authorization"), f"Bearer {TOKEN}")
        self.assertEqual(
            json.loads(req.data), {"template": verify_deploy.TEMPLATE}
        )
        self.assertEqual(out, {"automations": [], "templates": []})
        self.assertEqual(seen["kwargs"].get("timeout"), 15)


class NoRedirectTest(unittest.TestCase):
    def test_redirect_request_returns_none(self):
        h = verify_deploy.NoRedirect()
        req = urllib.request.Request("http://ha.local:8123/api/template")
        got = h.redirect_request(
            req, None, 302, "Found", {}, "http://evil.example/"
        )
        self.assertIsNone(got)

    def test_302_is_not_followed(self):
        seen = []

        class Fake302(urllib.request.HTTPHandler):
            def http_open(self, req):
                seen.append(req.full_url)
                headers = http.client.HTTPMessage()
                headers["Location"] = "http://evil.example/"
                resp = urllib.response.addinfourl(
                    io.BytesIO(b""), headers, req.full_url, 302
                )
                resp.msg = "Found"
                return resp

        opener = urllib.request.build_opener(verify_deploy.NoRedirect, Fake302)
        with mock.patch.object(verify_deploy, "OPENER", opener):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                verify_deploy.fetch("http://ha.local:8123", TOKEN)
        cm.exception.close()
        self.assertEqual(cm.exception.code, 302)
        self.assertEqual(seen, ["http://ha.local:8123/api/template"])


def auto(i, ent, state="on", changed="2026-11-18T10:00:00+00:00"):
    return {"id": i, "entity_id": ent, "state": state, "last_changed": changed}


def tmpl(ent, state, changed="2026-11-18T10:00:00+00:00"):
    return {"entity_id": ent, "state": state, "last_changed": changed}


def dup(ent, state, base, base_state):
    return {
        "entity_id": ent,
        "state": state,
        "base": base,
        "base_state": base_state,
    }


def sens(ent, state, restored=None):
    # restored=None leaves the key out, as HA does for provided entities.
    d = {"entity_id": ent, "state": state}
    if restored is not None:
        d["restored"] = restored
    return d


SENSOR_FAIL = (
    "FAIL: %d repo sensor(s) MISSING or RESTORED (no provider); "
    "see DEPLOY.md, \"Changing a sensor's platform\""
)
P1 = "sensor.p1_fas_1_filtrerad"
DUP_FAIL = (
    "FAIL: %d duplicate entity id(s); "
    "see DEPLOY.md, \"Changing a sensor's platform\""
)
P1_DUP = dup(
    "sensor.p1_fas_1_filtrerad_2",
    "19.2",
    "sensor.p1_fas_1_filtrerad",
    "unavailable",
)


class FormatReportTest(unittest.TestCase):
    def test_all_present_exact_output(self):
        repo = [
            ("1111111111111", "automations/a.yaml"),
            ("2222222222222", "automations/b.yaml"),
        ]
        data = {
            "automations": [
                auto("2222222222222", "automation.bb", "off", "T2"),
                auto("1111111111111", "automation.a_long_name", "on", "T1"),
            ],
            "templates": [],
            "duplicates": [],
            "sensors": [
                sens("sensor.p1_fas_1_filtrerad", "18.5"),
                sens("sensor.victoriametrics_dataalder", "42"),
                sens("sensor.unrelated", "1"),
            ],
        }
        lines, code = verify_deploy.format_report(
            repo,
            data,
            ["sensor.p1_fas_1_filtrerad", "sensor.victoriametrics_dataalder"],
        )
        self.assertEqual(
            lines,
            [
                "Automations (2 in repo):",
                "  1111111111111  automation.a_long_name  on   T1",
                "  2222222222222  automation.bb           off  T2",
                "Template entities (0):",
                "Repo sensors (2):",
                "  sensor.p1_fas_1_filtrerad         18.5",
                "  sensor.victoriametrics_dataalder  42",
                "Duplicate entities (0):",
                "OK: all 2 automation ids loaded, all 2 repo sensors present, "
                "no duplicate entities",
            ],
        )
        self.assertEqual(code, 0)

    def test_id_column_aligned_to_longest_id(self):
        repo = [("1", "automations/a.yaml"), ("1234567", "automations/b.yaml")]
        data = {
            "automations": [
                auto("1", "automation.x", "on", "T"),
                auto("1234567", "automation.y", "on", "T"),
            ],
            "templates": [],
            "duplicates": [],
            "sensors": [],
        }
        lines, _ = verify_deploy.format_report(repo, data)
        self.assertEqual(lines[1], "  1        automation.x  on  T")
        self.assertEqual(lines[2], "  1234567  automation.y  on  T")

    def test_missing_id_reports_relpath_and_fails(self):
        repo = [
            ("1111111111111", "automations/a.yaml"),
            ("2222222222222", "automations/zaptec/b.yaml"),
        ]
        data = {
            "automations": [auto("1111111111111", "automation.alpha", "on", "T1")],
            "templates": [],
            "duplicates": [],
            "sensors": [],
        }
        lines, code = verify_deploy.format_report(repo, data)
        self.assertEqual(
            lines,
            [
                "Automations (2 in repo):",
                "  1111111111111  automation.alpha  on  T1",
                "  2222222222222  MISSING           automations/zaptec/b.yaml",
                "Template entities (0):",
                "Repo sensors (0):",
                "Duplicate entities (0):",
                "FAIL: 1 of 2 automation(s) not OK "
                "(MISSING: 1, unavailable: 0, NO-ID: 0)",
            ],
        )
        self.assertEqual(code, 1)

    def test_ha_only_automation_not_listed(self):
        repo = [("1111111111111", "automations/a.yaml")]
        data = {
            "automations": [
                auto("1111111111111", "automation.alpha", "on", "T1"),
                auto("7777777777777", "automation.gui_only", "on", "T"),
                auto(None, "automation.no_id", "on", "T"),
            ],
            "templates": [],
            "duplicates": [],
            "sensors": [],
        }
        lines, code = verify_deploy.format_report(repo, data)
        text = "\n".join(lines)
        self.assertNotIn("gui_only", text)
        self.assertNotIn("no_id", text)
        self.assertNotIn("7777777777777", text)
        self.assertEqual(lines[0], "Automations (1 in repo):")
        self.assertEqual(code, 0)

    def test_templates_sorted_and_aligned(self):
        data = {
            "automations": [],
            "templates": [
                tmpl("sensor.zeta", "1", "T3"),
                tmpl("binary_sensor.a", "unavailable", "T1"),
                tmpl("sensor.mid", "5", "T2"),
            ],
            "duplicates": [],
            "sensors": [],
        }
        lines, code = verify_deploy.format_report([], data)
        self.assertEqual(
            lines,
            [
                "Automations (0 in repo):",
                "Template entities (3):",
                "  binary_sensor.a  unavailable  T1",
                "  sensor.mid       5            T2",
                "  sensor.zeta      1            T3",
                "Repo sensors (0):",
                "Duplicate entities (0):",
                "FAIL: no automation files found under automations/",
            ],
        )
        self.assertEqual(code, 1)

    def test_no_trailing_whitespace(self):
        repo = [("1", "automations/a.yaml"), ("22", "automations/b.yaml")]
        data = {
            "automations": [auto("22", "automation.q", "on", "")],
            "templates": [tmpl("sensor.a", "x", ""), tmpl("sensor.bbb", "yy", "")],
            "duplicates": [],
            "sensors": [],
        }
        lines, _ = verify_deploy.format_report(repo, data)
        for line in lines:
            self.assertEqual(line, line.rstrip(), repr(line))

    def test_multiple_missing_counted(self):
        repo = [("1", "automations/a.yaml"), ("2", "automations/b.yaml")]
        lines, code = verify_deploy.format_report(
            repo, {"automations": [], "templates": [], "duplicates": [], "sensors": []}
        )
        self.assertEqual(
            lines[-1],
            "FAIL: 2 of 2 automation(s) not OK "
            "(MISSING: 2, unavailable: 0, NO-ID: 0)",
        )
        self.assertEqual(code, 1)

    def test_no_id_row_and_failure(self):
        repo = [
            ("1111111111111", "automations/a.yaml"),
            (None, "automations/noid.yaml"),
        ]
        data = {
            "automations": [auto("1111111111111", "automation.alpha", "on", "T1")],
            "templates": [],
            "duplicates": [],
            "sensors": [],
        }
        lines, code = verify_deploy.format_report(repo, data)
        self.assertEqual(
            lines,
            [
                "Automations (2 in repo):",
                "  1111111111111  automation.alpha  on  T1",
                "  NO-ID          automations/noid.yaml",
                "Template entities (0):",
                "Repo sensors (0):",
                "Duplicate entities (0):",
                "FAIL: 1 of 2 automation(s) not OK "
                "(MISSING: 0, unavailable: 0, NO-ID: 1)",
            ],
        )
        self.assertEqual(code, 1)

    def test_no_id_does_not_match_ha_automation_without_id(self):
        repo = [(None, "automations/noid.yaml")]
        data = {
            "automations": [auto(None, "automation.gui", "on", "T")],
            "templates": [],
            "duplicates": [],
            "sensors": [],
        }
        lines, code = verify_deploy.format_report(repo, data)
        self.assertNotIn("automation.gui", "\n".join(lines))
        self.assertEqual(code, 1)

    def test_id_width_is_at_least_no_id_width(self):
        repo = [("1", "automations/a.yaml"), (None, "automations/b.yaml")]
        data = {
            "automations": [auto("1", "automation.x", "on", "T")],
            "templates": [],
            "duplicates": [],
            "sensors": [],
        }
        lines, _ = verify_deploy.format_report(repo, data)
        self.assertEqual(lines[1], "  1      automation.x  on  T")
        self.assertEqual(lines[2], "  NO-ID  automations/b.yaml")

    def test_unavailable_is_normal_row_but_failure(self):
        repo = [
            ("1111111111111", "automations/a.yaml"),
            ("2222222222222", "automations/b.yaml"),
        ]
        data = {
            "automations": [
                auto("1111111111111", "automation.alpha", "on", "T1"),
                auto("2222222222222", "automation.beta", "unavailable", "T2"),
            ],
            "templates": [],
            "duplicates": [],
            "sensors": [],
        }
        lines, code = verify_deploy.format_report(repo, data)
        self.assertEqual(
            lines[2], "  2222222222222  automation.beta   unavailable  T2"
        )
        self.assertEqual(
            lines[-1],
            "FAIL: 1 of 2 automation(s) not OK "
            "(MISSING: 0, unavailable: 1, NO-ID: 0)",
        )
        self.assertEqual(code, 1)

    def test_mixed_failures_summed(self):
        repo = [
            ("1", "automations/a.yaml"),
            ("2", "automations/b.yaml"),
            (None, "automations/c.yaml"),
            ("4", "automations/d.yaml"),
        ]
        data = {
            "automations": [
                auto("1", "automation.a", "unavailable", "T"),
                auto("4", "automation.d", "on", "T"),
            ],
            "templates": [],
            "duplicates": [],
            "sensors": [],
        }
        lines, code = verify_deploy.format_report(repo, data)
        self.assertEqual(lines[0], "Automations (4 in repo):")
        self.assertEqual(
            lines[-1],
            "FAIL: 3 of 4 automation(s) not OK "
            "(MISSING: 1, unavailable: 1, NO-ID: 1)",
        )
        self.assertEqual(code, 1)

    def test_empty_repo_fails(self):
        lines, code = verify_deploy.format_report(
            [], {"automations": [], "templates": [], "duplicates": [], "sensors": []}
        )
        self.assertEqual(lines[0], "Automations (0 in repo):")
        self.assertEqual(
            lines[-1], "FAIL: no automation files found under automations/"
        )
        self.assertEqual(code, 1)

    def dup_data(self, duplicates, templates=(), automations=(), sensors=()):
        return {
            "automations": list(automations),
            "templates": list(templates),
            "duplicates": list(duplicates),
            "sensors": list(sensors),
        }

    def test_repo_sensor_duplicate_exact_lines_and_fail(self):
        repo = [("1111111111111", "automations/a.yaml")]
        data = self.dup_data(
            [P1_DUP],
            automations=[auto("1111111111111", "automation.a", "on", "T")],
            sensors=[sens(P1, "unavailable"), sens("sensor.p1_fas_1_filtrerad_2", "19.2")],
        )
        lines, code = verify_deploy.format_report(
            repo, data, ["sensor.p1_fas_1_filtrerad"]
        )
        self.assertEqual(
            lines,
            [
                "Automations (1 in repo):",
                "  1111111111111  automation.a  on  T",
                "Template entities (0):",
                "Repo sensors (1):",
                "  sensor.p1_fas_1_filtrerad  unavailable",
                "Duplicate entities (1):",
                "  sensor.p1_fas_1_filtrerad_2  19.2  "
                "(sensor.p1_fas_1_filtrerad: unavailable)",
                DUP_FAIL % 1,
            ],
        )
        self.assertEqual(code, 1)

    def test_template_entity_duplicate_by_entity_id_fails(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [dup("sensor.t_2", "5", "sensor.t", "5")],
            templates=[tmpl("sensor.t_2", "5", "T")],
            automations=[auto("1", "automation.a", "on", "T")],
        )
        lines, code = verify_deploy.format_report(repo, data)
        self.assertEqual(code, 1)
        self.assertIn("Duplicate entities (1):", lines)
        self.assertIn(DUP_FAIL % 1, lines)

    def test_template_entity_duplicate_by_base_fails(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [dup("sensor.t_2", "5", "sensor.t", "5")],
            templates=[tmpl("sensor.t", "5", "T")],
            automations=[auto("1", "automation.a", "on", "T")],
        )
        lines, code = verify_deploy.format_report(repo, data)
        self.assertEqual(code, 1)
        self.assertIn(DUP_FAIL % 1, lines)

    def test_unrelated_duplicate_ignored(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [
                dup(
                    "sensor.fonsterbelysning_energi_2",
                    "3",
                    "sensor.fonsterbelysning_energi",
                    "4",
                )
            ],
            templates=[tmpl("sensor.t", "5", "T")],
            automations=[auto("1", "automation.a", "on", "T")],
            sensors=[sens(P1, "18.5")],
        )
        lines, code = verify_deploy.format_report(repo, data, [P1])
        self.assertEqual(code, 0)
        self.assertEqual(
            lines,
            [
                "Automations (1 in repo):",
                "  1      automation.a  on  T",
                "Template entities (1):",
                "  sensor.t  5  T",
                "Repo sensors (1):",
                "  sensor.p1_fas_1_filtrerad  18.5",
                "Duplicate entities (0):",
                "OK: all 1 automation ids loaded, all 1 repo sensors present, "
                "no duplicate entities",
            ],
        )

    def test_no_duplicates_ok_line_and_section(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [],
            automations=[auto("1", "automation.a", "on", "T")],
            sensors=[sens(P1, "18.5")],
        )
        lines, code = verify_deploy.format_report(repo, data, [P1])
        self.assertEqual(code, 0)
        self.assertEqual(lines[-2], "Duplicate entities (0):")
        self.assertEqual(
            lines[-1],
            "OK: all 1 automation ids loaded, all 1 repo sensors present, "
            "no duplicate entities",
        )

    def test_automation_fail_then_duplicate_fail_in_order(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data([P1_DUP], sensors=[sens(P1, "unavailable")])
        lines, code = verify_deploy.format_report(repo, data, [P1])
        self.assertEqual(code, 1)
        self.assertEqual(
            lines[-2:],
            [
                "FAIL: 1 of 1 automation(s) not OK "
                "(MISSING: 1, unavailable: 0, NO-ID: 0)",
                DUP_FAIL % 1,
            ],
        )
        self.assertFalse(any(line.startswith("OK:") for line in lines))

    def test_duplicates_sorted_aligned_and_counted(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [
                dup(
                    "sensor.p1_fas_3_filtrerad_2",
                    "7",
                    "sensor.p1_fas_3_filtrerad",
                    "unavailable",
                ),
                dup(
                    "sensor.p1_fas_1_filtrerad_10",
                    "19.2",
                    "sensor.p1_fas_1_filtrerad",
                    "on",
                ),
            ],
            automations=[auto("1", "automation.a", "on", "T")],
        )
        lines, code = verify_deploy.format_report(
            repo, data, ["sensor.p1_fas_1_filtrerad", "sensor.p1_fas_3_filtrerad"]
        )
        self.assertEqual(code, 1)
        i = lines.index("Duplicate entities (2):")
        self.assertEqual(
            lines[i + 1 : i + 3],
            [
                "  sensor.p1_fas_1_filtrerad_10  19.2  "
                "(sensor.p1_fas_1_filtrerad: on)",
                "  sensor.p1_fas_3_filtrerad_2   7     "
                "(sensor.p1_fas_3_filtrerad: unavailable)",
            ],
        )
        self.assertEqual(lines[-1], DUP_FAIL % 2)

    def test_only_relevant_duplicates_counted_in_header(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [P1_DUP, dup("sensor.other_2", "1", "sensor.other", "2")],
            automations=[auto("1", "automation.a", "on", "T")],
        )
        lines, _ = verify_deploy.format_report(
            repo, data, ["sensor.p1_fas_1_filtrerad"]
        )
        self.assertIn("Duplicate entities (1):", lines)
        self.assertNotIn("other", "\n".join(lines))

    def test_duplicate_section_has_no_trailing_whitespace(self):
        data = self.dup_data([P1_DUP])
        lines, _ = verify_deploy.format_report(
            [("1", "automations/a.yaml")], data, ["sensor.p1_fas_1_filtrerad"]
        )
        self.assertIn("Duplicate entities (1):", lines)
        for line in lines:
            self.assertEqual(line, line.rstrip(), repr(line))

    def test_no_automation_files_still_returns_early(self):
        lines, code = verify_deploy.format_report(
            [], self.dup_data([P1_DUP]), ["sensor.p1_fas_1_filtrerad"]
        )
        self.assertEqual(
            lines[-1], "FAIL: no automation files found under automations/"
        )
        self.assertEqual(code, 1)

    def test_repo_sensors_section_exact_with_missing(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [],
            automations=[auto("1", "automation.a", "on", "T")],
            sensors=[sens("sensor.p1_fas_1_filtrerad", "18.5")],
        )
        lines, code = verify_deploy.format_report(
            repo,
            data,
            ["sensor.victoriametrics_dataalder", "sensor.p1_fas_1_filtrerad"],
        )
        i = lines.index("Repo sensors (2):")
        self.assertEqual(
            lines[i : i + 4],
            [
                "Repo sensors (2):",
                "  sensor.p1_fas_1_filtrerad         18.5",
                "  sensor.victoriametrics_dataalder  MISSING",
                "Duplicate entities (0):",
            ],
        )
        self.assertEqual(code, 1)

    def test_section_order(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [],
            templates=[tmpl("sensor.t", "5", "T")],
            automations=[auto("1", "automation.a", "on", "T")],
            sensors=[sens(P1, "1")],
        )
        lines, _ = verify_deploy.format_report(repo, data, [P1])
        heads = [
            lines.index(h)
            for h in (
                "Automations (1 in repo):",
                "Template entities (1):",
                "Repo sensors (1):",
                "Duplicate entities (0):",
            )
        ]
        self.assertEqual(heads, sorted(heads))

    def test_half_done_swap_base_missing_fails(self):
        # Old entry deleted, _2 not renamed: base id absent everywhere.
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [],
            automations=[auto("1", "automation.a", "on", "T")],
            sensors=[sens("sensor.p1_fas_1_filtrerad_2", "19.2")],
        )
        lines, code = verify_deploy.format_report(repo, data, [P1])
        self.assertEqual(code, 1)
        self.assertIn("Repo sensors (1):", lines)
        self.assertIn("  sensor.p1_fas_1_filtrerad  MISSING", lines)
        self.assertIn("Duplicate entities (0):", lines)
        self.assertEqual(lines[-1], SENSOR_FAIL % 1)
        self.assertFalse(any(line.startswith("OK:") for line in lines))

    def test_unavailable_repo_sensor_is_not_missing(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [],
            automations=[auto("1", "automation.a", "on", "T")],
            sensors=[sens(P1, "unavailable")],
        )
        lines, code = verify_deploy.format_report(repo, data, [P1])
        self.assertEqual(code, 0)
        self.assertIn("  sensor.p1_fas_1_filtrerad  unavailable", lines)

    def test_unavailable_with_restored_false_passes(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [],
            automations=[auto("1", "automation.a", "on", "T")],
            sensors=[sens(P1, "unavailable", restored=False)],
        )
        lines, code = verify_deploy.format_report(repo, data, [P1])
        self.assertEqual(code, 0)
        self.assertIn("  sensor.p1_fas_1_filtrerad  unavailable", lines)
        self.assertFalse(any(line.startswith("FAIL:") for line in lines))

    def test_restored_repo_sensor_fails_with_restored_row(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [],
            automations=[auto("1", "automation.a", "on", "T")],
            sensors=[sens(P1, "unavailable", restored=True)],
        )
        lines, code = verify_deploy.format_report(repo, data, [P1])
        self.assertEqual(code, 1)
        self.assertIn("Repo sensors (1):", lines)
        self.assertIn("  sensor.p1_fas_1_filtrerad  RESTORED", lines)
        self.assertNotIn("  sensor.p1_fas_1_filtrerad  unavailable", lines)
        self.assertEqual(lines[-1], SENSOR_FAIL % 1)
        self.assertFalse(any(line.startswith("OK:") for line in lines))

    def test_restored_overrides_numeric_state_text(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [],
            automations=[auto("1", "automation.a", "on", "T")],
            sensors=[sens(P1, "18.5", restored=True)],
        )
        lines, code = verify_deploy.format_report(repo, data, [P1])
        self.assertEqual(code, 1)
        self.assertIn("  sensor.p1_fas_1_filtrerad  RESTORED", lines)

    def test_restored_sensor_outside_repo_ignored(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [],
            automations=[auto("1", "automation.a", "on", "T")],
            sensors=[
                sens(P1, "18.5"),
                sens("sensor.torktumlare_effekt", "unavailable", restored=True),
            ],
        )
        lines, code = verify_deploy.format_report(repo, data, [P1])
        self.assertEqual(code, 0)
        self.assertNotIn("RESTORED", "\n".join(lines))

    def test_missing_and_restored_counted_together(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [],
            automations=[auto("1", "automation.a", "on", "T")],
            sensors=[
                sens("sensor.a", "unavailable", restored=True),
                sens("sensor.c", "1"),
            ],
        )
        lines, code = verify_deploy.format_report(
            repo, data, ["sensor.a", "sensor.b", "sensor.c"]
        )
        self.assertEqual(code, 1)
        self.assertIn("  sensor.a  RESTORED", lines)
        self.assertIn("  sensor.b  MISSING", lines)
        self.assertIn("  sensor.c  1", lines)
        fails = [line for line in lines if line.startswith("FAIL:")]
        self.assertEqual(fails, [SENSOR_FAIL % 2])

    def test_real_state_missing_fails_closed(self):
        # The verdict compares the displayed text, so a sensor whose real
        # state is the string "MISSING" also fails.
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [],
            automations=[auto("1", "automation.a", "on", "T")],
            sensors=[sens(P1, "MISSING")],
        )
        lines, code = verify_deploy.format_report(repo, data, [P1])
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1], SENSOR_FAIL % 1)

    def test_restored_fail_order_with_automation_and_duplicates(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [P1_DUP], sensors=[sens(P1, "unavailable", restored=True)]
        )
        lines, code = verify_deploy.format_report(repo, data, [P1])
        self.assertEqual(code, 1)
        self.assertEqual(
            lines[-3:],
            [
                "FAIL: 1 of 1 automation(s) not OK "
                "(MISSING: 1, unavailable: 0, NO-ID: 0)",
                SENSOR_FAIL % 1,
                DUP_FAIL % 1,
            ],
        )

    def test_each_missing_sensor_counted(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data(
            [],
            automations=[auto("1", "automation.a", "on", "T")],
            sensors=[sens("sensor.c", "1")],
        )
        lines, code = verify_deploy.format_report(
            repo, data, ["sensor.a", "sensor.b", "sensor.c"]
        )
        self.assertEqual(code, 1)
        self.assertEqual(lines[-1], SENSOR_FAIL % 2)

    def test_fail_lines_in_order_automations_sensors_duplicates(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data([P1_DUP])
        lines, code = verify_deploy.format_report(repo, data, [P1])
        self.assertEqual(code, 1)
        self.assertEqual(
            lines[-3:],
            [
                "FAIL: 1 of 1 automation(s) not OK "
                "(MISSING: 1, unavailable: 0, NO-ID: 0)",
                SENSOR_FAIL % 1,
                DUP_FAIL % 1,
            ],
        )
        self.assertFalse(any(line.startswith("OK:") for line in lines))

    def test_sensor_fail_alone_has_no_other_fail_line(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data([], automations=[auto("1", "automation.a", "on", "T")])
        lines, code = verify_deploy.format_report(repo, data, [P1])
        self.assertEqual(code, 1)
        fails = [line for line in lines if line.startswith("FAIL:")]
        self.assertEqual(fails, [SENSOR_FAIL % 1])

    def test_no_sensor_ids_section_empty_and_ok(self):
        repo = [("1", "automations/a.yaml")]
        data = self.dup_data([], automations=[auto("1", "automation.a", "on", "T")])
        lines, code = verify_deploy.format_report(repo, data)
        self.assertEqual(code, 0)
        self.assertIn("Repo sensors (0):", lines)
        self.assertEqual(
            lines[-1],
            "OK: all 1 automation ids loaded, all 0 repo sensors present, "
            "no duplicate entities",
        )

    def test_missing_sensors_key_raises_keyerror(self):
        with self.assertRaises(KeyError):
            verify_deploy.format_report(
                [("1", "automations/a.yaml")],
                {"automations": [], "templates": [], "duplicates": []},
            )

    def test_missing_duplicates_key_raises_keyerror(self):
        with self.assertRaises(KeyError):
            verify_deploy.format_report(
                [("1", "automations/a.yaml")],
                {"automations": [], "templates": [], "sensors": []},
            )


class MainTest(unittest.TestCase):
    def run_main(self, fetch, files=None, token_text=TOKEN + "\n", token=True):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            for rel, text in (files or {}).items():
                write(root, rel, text)
            root.mkdir(exist_ok=True)
            tok = Path(tmp) / "token"
            if token:
                tok.write_text(token_text, encoding="utf-8")
            argv = [
                "--url", "http://ha.local:8123",
                "--token-file", str(tok),
                "--root", str(root),
            ]
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = verify_deploy.main(argv, fetch=fetch)
            return code, out.getvalue(), err.getvalue(), str(tok)

    def test_happy_path_exit_0(self):
        calls = []

        def fake(url, token):
            calls.append((url, token))
            return {
                "automations": [auto("1111111111111", "automation.alpha")],
                "templates": [tmpl("sensor.t", "3")],
                "duplicates": [],
                "sensors": [],
            }

        code, out, err, _ = self.run_main(
            fake, {"automations/a.yaml": "id: '1111111111111'\n"}
        )
        self.assertEqual(code, 0)
        self.assertEqual(calls, [("http://ha.local:8123", TOKEN)])
        self.assertIn("Automations (1 in repo):", out)
        self.assertIn("automation.alpha", out)
        self.assertIn("Template entities (1):", out)
        self.assertIn("OK: all 1 automation ids loaded", out)
        self.assertNotIn(TOKEN, out + err)

    def test_missing_propagates_exit_1(self):
        def fake(url, token):
            return {"automations": [], "templates": [], "duplicates": [], "sensors": []}

        code, out, err, _ = self.run_main(
            fake, {"automations/a.yaml": "id: '1111111111111'\n"}
        )
        self.assertEqual(code, 1)
        self.assertIn("MISSING", out)
        self.assertIn("FAIL: 1 of 1 automation(s) not OK", out)
        self.assertIn("MISSING: 1", out)
        self.assertNotIn(TOKEN, out + err)

    def test_http_401_exit_2(self):
        def fake(url, token):
            raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)

        code, out, err, _ = self.run_main(fake)
        self.assertEqual(code, 2)
        self.assertIn("verify-deploy failed:", err)
        self.assertIn("401", err)
        self.assertNotIn(TOKEN, out + err)

    def test_url_error_exit_2(self):
        def fake(url, token):
            raise urllib.error.URLError("connection refused")

        code, out, err, _ = self.run_main(fake)
        self.assertEqual(code, 2)
        self.assertIn("verify-deploy failed:", err)
        self.assertIn("connection refused", err)
        self.assertNotIn(TOKEN, out + err)

    def test_timeout_exit_2(self):
        def fake(url, token):
            raise TimeoutError("timed out")

        code, out, err, _ = self.run_main(fake)
        self.assertEqual(code, 2)
        self.assertIn("verify-deploy failed:", err)
        self.assertNotIn(TOKEN, out + err)

    def test_bad_json_exit_2(self):
        def fake(url, token):
            raise json.JSONDecodeError("bad", "doc", 0)

        code, out, err, _ = self.run_main(fake)
        self.assertEqual(code, 2)
        self.assertIn("verify-deploy failed: ", err)
        self.assertIn("bad", err)
        self.assertNotIn(TOKEN, out + err)

    def test_value_error_generic_message(self):
        def fake(url, token):
            raise ValueError(f"bad header {token}")

        code, out, err, _ = self.run_main(fake)
        self.assertEqual(code, 2)
        self.assertEqual(
            err.strip(),
            "verify-deploy failed: invalid request (check URL and token)",
        )
        self.assertNotIn(TOKEN, out + err)
        self.assertNotIn("bad header", out + err)

    def test_unexpected_exception_names_type_only(self):
        def fake(url, token):
            raise TypeError(f"contains {token}")

        code, out, err, _ = self.run_main(fake)
        self.assertEqual(code, 2)
        self.assertEqual(err.strip(), "verify-deploy failed: unexpected TypeError")
        self.assertNotIn("contains", out + err)
        self.assertNotIn(TOKEN, out + err)

    def test_multiline_token_rejected(self):
        def fake(url, token):
            raise AssertionError("fetch must not be called")

        code, out, err, tok = self.run_main(fake, token_text="tokA\ntokB\n")
        self.assertEqual(code, 2)
        self.assertEqual(
            err.strip(),
            f"verify-deploy failed: token file {tok} does not hold a "
            "single-line token",
        )
        self.assertNotIn("tokA", out + err)
        self.assertNotIn("tokB", out + err)

    def test_empty_token_rejected(self):
        def fake(url, token):
            raise AssertionError("fetch must not be called")

        code, out, err, tok = self.run_main(fake, token_text=" \n\n")
        self.assertEqual(code, 2)
        self.assertIn("does not hold a single-line token", err)

    def test_token_with_inner_space_or_non_ascii_rejected(self):
        def fake(url, token):
            raise AssertionError("fetch must not be called")

        for text in ("tok en", "tok\ten", "tok\u00e5en", "tok\x7fen"):
            with self.subTest(text=text):
                code, out, err, _ = self.run_main(fake, token_text=text)
                self.assertEqual(code, 2)
                self.assertIn("does not hold a single-line token", err)

    def test_unreadable_automations_exit_2(self):
        def fake(url, token):
            raise AssertionError("fetch must not be called")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            bad = root / "automations" / "bad.yaml"
            bad.parent.mkdir(parents=True)
            bad.write_bytes(b"id: '1'\n\xff\xfe\x80\n")
            tok = Path(tmp) / "token"
            tok.write_text(TOKEN + "\n", encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = verify_deploy.main(
                    [
                        "--url", "http://ha.local:8123",
                        "--token-file", str(tok),
                        "--root", str(root),
                    ],
                    fetch=fake,
                )
        self.assertEqual(code, 2)
        self.assertTrue(
            err.getvalue().startswith(
                "verify-deploy failed: cannot read automations:"
            ),
            err.getvalue(),
        )
        self.assertEqual(out.getvalue(), "")
        self.assertNotIn(TOKEN, out.getvalue() + err.getvalue())

    def test_invalid_utf8_token_file(self):
        def fake(url, token):
            raise AssertionError("fetch must not be called")

        with tempfile.TemporaryDirectory() as tmp:
            tok = Path(tmp) / "token"
            tok.write_bytes(b"\xff\xfe\x80abc")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = verify_deploy.main(
                    [
                        "--url", "http://ha.local:8123",
                        "--token-file", str(tok),
                        "--root", tmp,
                    ],
                    fetch=fake,
                )
        self.assertEqual(code, 2)
        self.assertEqual(
            err.getvalue().strip(),
            f"verify-deploy failed: cannot read token file {tok}",
        )

    def test_missing_key_exit_2(self):
        def fake(url, token):
            return {"automations": []}  # no "templates"

        code, out, err, _ = self.run_main(fake)
        self.assertEqual(code, 2)
        self.assertIn("verify-deploy failed:", err)
        self.assertNotIn(TOKEN, out + err)

    def test_unreadable_token_file_exit_2(self):
        def fake(url, token):
            raise AssertionError("fetch must not be called")

        code, out, err, tok = self.run_main(fake, token=False)
        self.assertEqual(code, 2)
        self.assertIn("verify-deploy failed: cannot read token file", err)
        self.assertIn(tok, err)

    def test_token_is_stripped(self):
        seen = []

        def fake(url, token):
            seen.append(token)
            return {"automations": [], "templates": [], "duplicates": [], "sensors": []}

        self.run_main(fake, token_text="  " + TOKEN + " \n\n")
        self.assertEqual(seen, [TOKEN])

    def test_missing_duplicates_key_exit_2(self):
        def fake(url, token):
            return {"automations": [], "templates": []}  # no "duplicates"

        code, out, err, _ = self.run_main(
            fake, {"automations/a.yaml": "id: '1111111111111'\n"}
        )
        self.assertEqual(code, 2)
        self.assertIn("verify-deploy failed:", err)
        self.assertNotIn(TOKEN, out + err)

    def test_repo_sensor_duplicate_exit_1_via_sensors_dir(self):
        def fake(url, token):
            return {
                "automations": [auto("1111111111111", "automation.alpha")],
                "templates": [],
                "duplicates": [P1_DUP],
                "sensors": [sens(P1, "unavailable")],
            }

        code, out, err, _ = self.run_main(
            fake,
            {
                "automations/a.yaml": "id: '1111111111111'\n",
                "sensors/p1.yaml": '  name: "P1 fas 1 filtrerad"\n',
            },
        )
        self.assertEqual(code, 1)
        self.assertIn("Duplicate entities (1):", out)
        self.assertIn(DUP_FAIL % 1, out)
        self.assertNotIn("OK:", out)

    def test_unrelated_duplicate_exit_0(self):
        def fake(url, token):
            return {
                "automations": [auto("1111111111111", "automation.alpha")],
                "templates": [],
                "duplicates": [P1_DUP],
                "sensors": [],
            }

        code, out, err, _ = self.run_main(
            fake, {"automations/a.yaml": "id: '1111111111111'\n"}
        )
        self.assertEqual(code, 0)
        self.assertIn("Duplicate entities (0):", out)
        self.assertIn(
            "OK: all 1 automation ids loaded, all 0 repo sensors present, "
            "no duplicate entities",
            out,
        )

    def test_half_done_swap_exit_1_via_sensors_dir(self):
        def fake(url, token):
            return {
                "automations": [auto("1111111111111", "automation.alpha")],
                "templates": [],
                "duplicates": [],
                "sensors": [sens("sensor.p1_fas_1_filtrerad_2", "19.2")],
            }

        code, out, err, _ = self.run_main(
            fake,
            {
                "automations/a.yaml": "id: '1111111111111'\n",
                "sensors/p1.yaml": '  name: "P1 fas 1 filtrerad"\n',
            },
        )
        self.assertEqual(code, 1)
        self.assertIn("  sensor.p1_fas_1_filtrerad  MISSING", out)
        self.assertIn(SENSOR_FAIL % 1, out)
        self.assertNotIn("OK:", out)
        self.assertEqual(err, "")

    def test_restored_repo_sensor_exit_1_via_sensors_dir(self):
        def fake(url, token):
            return {
                "automations": [auto("1111111111111", "automation.alpha")],
                "templates": [],
                "duplicates": [],
                "sensors": [sens(P1, "unavailable", restored=True)],
            }

        code, out, err, _ = self.run_main(
            fake,
            {
                "automations/a.yaml": "id: '1111111111111'\n",
                "sensors/p1.yaml": '  name: "P1 fas 1 filtrerad"\n',
            },
        )
        self.assertEqual(code, 1)
        self.assertIn("  sensor.p1_fas_1_filtrerad  RESTORED", out)
        self.assertIn(SENSOR_FAIL % 1, out)
        self.assertNotIn("OK:", out)
        self.assertEqual(err, "")

    def test_plain_unavailable_repo_sensor_exit_0_via_sensors_dir(self):
        def fake(url, token):
            return {
                "automations": [auto("1111111111111", "automation.alpha")],
                "templates": [],
                "duplicates": [],
                "sensors": [sens(P1, "unavailable", restored=False)],
            }

        code, out, err, _ = self.run_main(
            fake,
            {
                "automations/a.yaml": "id: '1111111111111'\n",
                "sensors/p1.yaml": '  name: "P1 fas 1 filtrerad"\n',
            },
        )
        self.assertEqual(code, 0)
        self.assertIn("  sensor.p1_fas_1_filtrerad  unavailable", out)

    def test_all_repo_sensors_present_exit_0_via_sensors_dir(self):
        def fake(url, token):
            return {
                "automations": [auto("1111111111111", "automation.alpha")],
                "templates": [],
                "duplicates": [],
                "sensors": [sens(P1, "18.5")],
            }

        code, out, err, _ = self.run_main(
            fake,
            {
                "automations/a.yaml": "id: '1111111111111'\n",
                "sensors/p1.yaml": '  name: "P1 fas 1 filtrerad"\n',
            },
        )
        self.assertEqual(code, 0)
        self.assertIn(
            "OK: all 1 automation ids loaded, all 1 repo sensors present, "
            "no duplicate entities",
            out,
        )

    def test_missing_sensors_key_exit_2(self):
        def fake(url, token):
            return {"automations": [], "templates": [], "duplicates": []}

        code, out, err, _ = self.run_main(
            fake, {"automations/a.yaml": "id: '1111111111111'\n"}
        )
        self.assertEqual(code, 2)
        self.assertIn("verify-deploy failed:", err)
        self.assertEqual(out, "")
        self.assertNotIn(TOKEN, out + err)

    def test_unreadable_sensors_exit_2(self):
        def fake(url, token):
            raise AssertionError("fetch must not be called")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            write(root, "automations/a.yaml", "id: '1'\n")
            bad = root / "sensors" / "bad.yaml"
            bad.parent.mkdir(parents=True)
            bad.write_bytes(b"  name: x\n\xff\xfe\x80\n")
            tok = Path(tmp) / "token"
            tok.write_text(TOKEN + "\n", encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = verify_deploy.main(
                    [
                        "--url", "http://ha.local:8123",
                        "--token-file", str(tok),
                        "--root", str(root),
                    ],
                    fetch=fake,
                )
        self.assertEqual(code, 2)
        self.assertTrue(
            err.getvalue().startswith(
                "verify-deploy failed: cannot read sensors:"
            ),
            err.getvalue(),
        )
        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
