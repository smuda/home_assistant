"""Tests for the fuse guard with the charger's max current degraded (#67).

number.zag064494_max_laddstrom reading `unavailable` or `unknown`
makes current_max 0, which looks like a 16 A raise. While charging, the
guard must not write on that (no deadband write, no ramp start, no ramp
step), and neither does an emergency cut; a confirmed last-resort stop
still presses stop. See automations/zaptec/README.md and
CODING_STANDARDS.md, "A write's condition stays false on a degraded
input".

Uses the interpreter from test_fuse_stop_confirm: the real automation
YAML, a mocked entity table, and the service calls recorded instead of
executed. Each case is one run of the guard.

Run from the repo root with `make test`, or directly:

    python3 -m unittest discover -s tests/zaptec

Needs jinja2 and pyyaml; `make test` installs them into .venv from
requirements-dev.txt.
"""

import datetime as dt
import unittest

from ha_harness import NOW, P1_RAW, RAMPING, Entity, load_yaml
from test_dynamic_fuse_protection import AUTOMATION, P1_FILT
from test_fuse_stop_confirm import (
    MAX_ENTITY,
    PRESS_STOP,
    SET_MAX,
    Guard,
    entities,
)

RAMP_ON = ("input_boolean.turn_on", RAMPING)
DEGRADED = ("unavailable", "unknown")


def ago(secs):
    return NOW - dt.timedelta(seconds=secs)


def table(
    max_state=None, ramp="off", ramp_age=10000, phase1=None,
    max_a=16, car=16, **kw
):
    """Charging table, 10 A household load; max_state degrades the max.

    phase1 sets both the raw and the filtered phase 1 current.
    """
    e = entities(
        pending="off", p1=10.0, max_a=max_a, car=car, batt_w=0, **kw
    )
    e[RAMPING] = Entity(ramp, ago(ramp_age), NOW)
    if max_state is not None:
        e[MAX_ENTITY].state = max_state
    if phase1 is not None:
        e[P1_RAW[0]].state = phase1
        e[P1_FILT[0]].state = phase1
    return e


class DegradedMaxBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.automation = load_yaml(AUTOMATION)

    def guard(self, e):
        return Guard(self.automation, e)


class TestNoWriteWithoutEmergency(DegradedMaxBase):
    def test_no_deadband_write_and_no_ramp_start(self):
        for state in DEGRADED:
            with self.subTest(state=state):
                g = self.guard(table(state, secs_since=1000))
                self.assertEqual(g.scope["current_max"], 0)
                calls = g.run()
                self.assertNotIn(SET_MAX, calls)
                self.assertNotIn(RAMP_ON, calls)

    def test_no_ramp_step_on_a_live_ramp(self):
        for state in DEGRADED:
            with self.subTest(state=state):
                e = table(state, ramp="on", ramp_age=200, secs_since=1000)
                g = self.guard(e)
                self.assertIs(g.scope["ramp_live"], True)
                self.assertNotIn(SET_MAX, g.run())


class TestEmergencyWritesNothing(DegradedMaxBase):
    # No readable max, no write: the emergency cut is not exempt (the
    # charger's whole integration is unavailable in these episodes).
    def test_emergency_makes_no_write_and_no_ramp(self):
        for state in DEGRADED:
            for secs in (100, 1000):
                with self.subTest(state=state, secs_since=secs):
                    g = self.guard(
                        table(state, phase1="25.0", secs_since=secs)
                    )
                    self.assertIs(g.scope["emergency"], True)
                    calls = g.run()
                    self.assertNotIn(SET_MAX, calls)
                    self.assertEqual(g.writes, [])
                    self.assertNotIn(RAMP_ON, calls)


class TestLastResortStop(DegradedMaxBase):
    # Genuine household load, not a car reading of 0: fas 1 carries
    # 36 A, the car 16 A of it, so s1 = 20 A and 20 + ev_min >= fuse.
    def stop_table(self, max_state=None):
        e = table(max_state, phase1="36.0", secs_since=1000)
        e["input_boolean.zaptec_fuse_stop_pending"] = Entity(
            "on", ago(25), NOW
        )
        return e

    def test_confirmed_stop_presses_stop_on_a_degraded_max(self):
        for state in DEGRADED:
            with self.subTest(state=state):
                g = self.guard(self.stop_table(state))
                self.assertIs(g.scope["must_stop"], True)
                self.assertIn(PRESS_STOP, g.run())

    def test_confirmed_stop_presses_stop_on_a_numeric_max(self):
        g = self.guard(self.stop_table("16"))
        self.assertIs(g.scope["must_stop"], True)
        self.assertIn(PRESS_STOP, g.run())


class TestControls(DegradedMaxBase):
    # The same tables with a numeric max still act, so the cases above
    # are not passing for an unrelated reason.
    def test_numeric_max_emergency_cuts_to_the_target(self):
        for secs in (100, 1000):
            with self.subTest(secs_since=secs):
                g = self.guard(table("16", phase1="25.0", secs_since=secs))
                calls = g.run()
                self.assertEqual(calls.count(SET_MAX), 1)
                self.assertEqual(g.writes, [13])

    def test_numeric_max_big_raise_writes_and_starts_a_ramp(self):
        # Car and max at 6 A with 10 A household load: target 16 A.
        g = self.guard(table(max_a=6, car=6, secs_since=1000))
        calls = g.run()
        self.assertEqual(g.writes, [10])
        self.assertIn(SET_MAX, calls)
        self.assertIn(RAMP_ON, calls)


if __name__ == "__main__":
    unittest.main()
