"""Tests for automations/zaptec/Plug_in_reminder.yaml.

Renders the automation's `variables:` block against a mocked
`sensor.zag064494_laddstatus` and the pause-until input_datetime, then
evaluates the template condition and returns the notify data the way
Home Assistant would. "Today" is the harness NOW (2026-11-18, treated
as local; see ha_harness).

Run from the repo root with `make test`, or directly:

    python3 -m unittest discover -s tests/zaptec

Needs jinja2 and pyyaml; `make test` installs them into .venv from
requirements-dev.txt.
"""

import datetime as dt
import unittest

import yaml

from ha_harness import (
    NOW,
    ROOT,
    Entity,
    as_list,
    load_yaml,
    make_env,
    render_variables,
)

REMINDER = ROOT / "automations" / "zaptec" / "Plug_in_reminder.yaml"
HELPER_DIR = ROOT / "helpers" / "input_datetime"
HELPER = HELPER_DIR / "elbil_laddpaminnelse_pausad_till.yaml"
DASHBOARD = ROOT / "dashboards" / "home.yaml"
CAR = "sensor.zag064494_laddstatus"
PAUSE = "input_datetime.elbil_laddpaminnelse_pausad_till"
TARGET = "notify.parents"

TODAY = NOW.date()
YESTERDAY = (TODAY - dt.timedelta(days=1)).isoformat()
TOMORROW = (TODAY + dt.timedelta(days=1)).isoformat()

DISCONNECTED_TITLE = "Elbilen är inte inkopplad"
DISCONNECTED_MSG = (
    "Laddaren ser ingen bil kl 21:00. Koppla in bilen om den ska laddas i natt."
)
UNKNOWN_TITLE = "Laddarens status okänd"
UNKNOWN_MSG = (
    "Laddarens status är okänd kl 21:00 -- kolla att bilen är inkopplad."
)

CONNECTED = (
    "connected_requesting",
    "connected_charging",
    "connected_finished",
    "connected_something_new",
)
NOT_PAUSED = "1970-01-01"


def entities(status, pause=NOT_PAUSED):
    """Entity map; status/pause of None leave the entity missing."""
    ents = {}
    if status is not None:
        ents[CAR] = Entity(status, NOW, NOW)
    if pause is not None:
        ents[PAUSE] = Entity(pause, NOW, NOW)
    return ents


class RenderMixin:
    @classmethod
    def setUpClass(cls):
        cls.automation = load_yaml(REMINDER)

    def scope(self, ents):
        env = make_env(ents)
        return env, render_variables(env, self.automation["variables"], {})

    def passes(self, ents):
        env, scope = self.scope(ents)
        (cond,) = as_list(self.automation["conditions"])
        self.assertEqual(cond["condition"], "template")
        return bool(env.from_string(cond["value_template"]).render(**scope))

    def sent(self, ents):
        """Notify data the run would send, rendered; [] if gated off."""
        if not self.passes(ents):
            return []
        env, scope = self.scope(ents)
        out = []
        for action in as_list(self.automation["actions"]):
            self.assertEqual(action["action"], TARGET)
            out.append(self.render(env, scope, action["data"]))
        return out

    def render(self, env, scope, value):
        if isinstance(value, str):
            return env.from_string(value).render(**scope)
        if isinstance(value, dict):
            return {k: self.render(env, scope, v) for k, v in value.items()}
        return value

    def assert_disconnected(self, ents):
        (msg,) = self.sent(ents)
        self.assertEqual(msg["title"], DISCONNECTED_TITLE)
        self.assertEqual(msg["message"], DISCONNECTED_MSG)

    def assert_unknown(self, ents):
        (msg,) = self.sent(ents)
        self.assertEqual(msg["title"], UNKNOWN_TITLE)
        self.assertEqual(msg["message"], UNKNOWN_MSG)


class TestPlugInReminderStatus(RenderMixin, unittest.TestCase):
    def test_disconnected_sends_not_plugged_in(self):
        self.assert_disconnected(entities("disconnected"))

    def test_unavailable_sends_unknown_status(self):
        self.assert_unknown(entities("unavailable"))

    def test_unknown_sends_unknown_status(self):
        self.assert_unknown(entities("unknown"))

    def test_missing_charger_entity_sends_unknown_status(self):
        # states() of a missing entity is "unknown".
        self.assert_unknown(entities(None))

    def test_unexpected_status_sends_unknown_status(self):
        for status in ("no_vehicle", "something_new", "Disconnected", ""):
            with self.subTest(status=status):
                self.assert_unknown(entities(status))

    def test_non_string_looking_states_send_unknown_status(self):
        # HA parses a rendered `variables:` value into a native type, so
        # these arrive as None, True, 0 and 123, which have no
        # .startswith. They must send the unknown message, not abort.
        for status in ("None", "True", "0", "123"):
            with self.subTest(status=status):
                self.assert_unknown(entities(status))

    def test_harness_parses_those_states_to_native_types(self):
        expected = {"None": type(None), "True": bool, "0": int, "123": int}
        for status, kind in expected.items():
            with self.subTest(status=status):
                _, scope = self.scope(entities(status))
                self.assertIs(type(scope["status"]), kind)

    def test_connected_statuses_are_silent(self):
        for status in CONNECTED:
            with self.subTest(status=status):
                self.assertEqual(self.sent(entities(status)), [])

    def test_connected_statuses_fail_the_condition(self):
        for status in CONNECTED:
            with self.subTest(status=status):
                self.assertFalse(self.passes(entities(status)))


class TestPlugInReminderPauseDate(RenderMixin, unittest.TestCase):
    def test_yesterday_sends(self):
        self.assert_disconnected(entities("disconnected", YESTERDAY))

    def test_today_sends_because_pause_resumes_on_the_date(self):
        self.assert_disconnected(entities("disconnected", TODAY.isoformat()))

    def test_fresh_helper_starts_at_today_and_sends(self):
        # HA core input_datetime defaults a fresh helper to today.
        self.assert_unknown(entities("unavailable", TODAY.isoformat()))

    def test_old_past_date_sends(self):
        self.assert_disconnected(entities("disconnected", "1970-01-01"))

    def test_tomorrow_is_silent(self):
        self.assertEqual(self.sent(entities("disconnected", TOMORROW)), [])

    def test_far_future_is_silent(self):
        self.assertEqual(self.sent(entities("disconnected", "2099-12-31")), [])

    def test_paused_flag_values(self):
        cases = {
            YESTERDAY: False,
            TODAY.isoformat(): False,
            TOMORROW: True,
            "2099-12-31": True,
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                _, scope = self.scope(entities("disconnected", value))
                self.assertIs(scope["paused"], expected)

    def test_paused_silences_every_non_connected_status(self):
        for status in ("disconnected", "unavailable", "unknown", "no_vehicle"):
            with self.subTest(status=status):
                self.assertEqual(self.sent(entities(status, TOMORROW)), [])

    def test_paused_with_connected_status_is_silent(self):
        for status in CONNECTED:
            with self.subTest(status=status):
                self.assertEqual(self.sent(entities(status, TOMORROW)), [])

    def test_unpaused_with_unavailable_status_sends(self):
        self.assert_unknown(entities("unavailable", YESTERDAY))


class TestPlugInReminderBrokenHelper(RenderMixin, unittest.TestCase):
    def test_helper_unknown_is_not_paused(self):
        self.assert_disconnected(entities("disconnected", "unknown"))

    def test_helper_unavailable_is_not_paused(self):
        self.assert_disconnected(entities("disconnected", "unavailable"))

    def test_helper_missing_is_not_paused(self):
        self.assert_disconnected(entities("disconnected", None))

    def test_broken_helper_with_unknown_status_sends_unknown_message(self):
        self.assert_unknown(entities("unavailable", "unavailable"))
        self.assert_unknown(entities("unavailable", None))


class TestPlugInReminderPayload(RenderMixin, unittest.TestCase):
    def test_title_and_message_render_exactly(self):
        for status, title, message in (
            ("disconnected", DISCONNECTED_TITLE, DISCONNECTED_MSG),
            ("unavailable", UNKNOWN_TITLE, UNKNOWN_MSG),
        ):
            with self.subTest(status=status):
                _, scope = self.scope(entities(status))
                self.assertEqual(scope["title"], title)
                self.assertEqual(scope["message"], message)
                self.assertNotIn("\n", scope["message"])
                self.assertNotIn("  ", scope["message"])

    def test_time_sensitive_and_no_buttons(self):
        for status in ("disconnected", "unavailable", "unknown"):
            with self.subTest(status=status):
                (msg,) = self.sent(entities(status))
                self.assertEqual(
                    msg["data"]["push"]["interruption-level"], "time-sensitive"
                )
                self.assertNotIn("actions", msg["data"])
                self.assertNotIn("actions", msg["data"]["push"])

    def test_only_action_is_one_notify_parents_call(self):
        actions = as_list(self.automation["actions"])
        self.assertEqual(len(actions), 1, actions)
        self.assertEqual(set(actions[0]), {"action", "data"})
        self.assertEqual(actions[0]["action"], TARGET)


class TestPlugInReminderShape(RenderMixin, unittest.TestCase):
    def test_single_time_trigger_at_21(self):
        triggers = as_list(self.automation["triggers"])
        self.assertEqual(len(triggers), 1, triggers)
        self.assertEqual(triggers[0]["trigger"], "time")
        self.assertEqual(triggers[0]["at"], "21:00:00")

    def test_mode_single(self):
        self.assertEqual(self.automation["mode"], "single")

    def test_no_action_targets_the_charger(self):
        dumped = yaml.safe_dump(self.automation["actions"])
        self.assertNotIn("zag064494", dumped)


class TestPlugInReminderId(unittest.TestCase):
    def test_id_present_string(self):
        auto_id = load_yaml(REMINDER)["id"]
        self.assertIsInstance(auto_id, str)
        self.assertTrue(auto_id)

    def test_id_unique_among_automations(self):
        own = load_yaml(REMINDER)["id"]
        owners = []
        for path in sorted((ROOT / "automations").rglob("*.yaml")):
            data = load_yaml(path)
            for item in as_list(data):
                if isinstance(item, dict) and str(item.get("id")) == own:
                    owners.append(path.relative_to(ROOT).as_posix())
        self.assertEqual(owners, ["automations/zaptec/Plug_in_reminder.yaml"])


class TestPlugInReminderHelperFile(unittest.TestCase):
    def test_date_only_and_no_initial(self):
        data = load_yaml(HELPER)
        self.assertIs(data["has_date"], True)
        self.assertIs(data["has_time"], False)
        self.assertNotIn("initial", data)

    def test_dashboard_row_matches_helper_file_basename(self):
        self.assertEqual(PAUSE, f"input_datetime.{HELPER.stem}")
        self.assertTrue(HELPER.exists())
        self.assertIn(f"entity: {PAUSE}", DASHBOARD.read_text())


if __name__ == "__main__":
    unittest.main()
