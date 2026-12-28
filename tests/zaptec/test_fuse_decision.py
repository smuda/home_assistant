"""Tests for the fuse guard's `decision` variable (#52).

`decision` names the one action a run takes; the `choose` dispatches on
it alone. Each of its seven values is asserted with the calls the run
makes, plus the overlaps where more than one action's inputs hold and
the priority order decides. See README.md, "Decision".

Uses the interpreter from test_fuse_stop_confirm: the real automation
YAML, a mocked entity table, and the service calls recorded instead of
executed. Each scenario is one run of the guard.

Run from the repo root with `make test`, or directly:

    python3 -m unittest discover -s tests/zaptec

Needs jinja2 and pyyaml; `make test` installs them into .venv from
requirements-dev.txt.
"""

import unittest

from ha_harness import RAMPING, load_yaml
from test_dynamic_fuse_protection import AUTOMATION
from test_fuse_floor_start import table as unplugged
from test_fuse_outside_resume import (
    LOW_LOAD,
    PAUSE_OFF,
    PRESS_RESUME,
    paused_entities,
)
from test_fuse_stop_confirm import (
    PAUSE_ON,
    PENDING_OFF,
    PRESS_STOP,
    SET_MAX,
    Guard,
    entities,
)

RAMP_ON = ("input_boolean.turn_on", RAMPING)
RAMP_OFF = ("input_boolean.turn_off", RAMPING)

# The car at 16 A, others at 19 A on every phase: even 6 A would breach
# the fuse (19 + 6 >= 25), and the 35 A phase total is past the 24 A
# emergency level with the max above raw_target (6 A), so an emergency
# cut is due as well.
OVERLOAD = {"p1": 35.0, "max_a": 16, "car": 16, "ems": "2"}


class DecisionBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.automation = load_yaml(AUTOMATION)

    def guard(self, table):
        g = Guard(self.automation, table)
        self.assertTrue(g.passes())
        return g

    def dispatched(self):
        """The decision value each choose branch dispatches on."""
        (step,) = [s for s in self.automation["actions"] if "choose" in s]
        return [
            b["conditions"][0]["value_template"] for b in step["choose"]
        ]


class TestDecisionValues(DecisionBase):
    def test_clear_pause_unplugged(self):
        g = self.guard(unplugged(paused=True))
        self.assertEqual(g.scope["decision"], "clear_pause_unplugged")
        self.assertEqual(g.run(), [PAUSE_OFF, SET_MAX])
        self.assertEqual(g.writes, [6])

    def test_clear_pause_outside(self):
        g = self.guard(paused_entities(100, status_age=10, **OVERLOAD))
        self.assertEqual(g.scope["decision"], "clear_pause_outside")
        self.assertEqual(g.run(), [PAUSE_OFF])

    def test_resume(self):
        g = self.guard(
            paused_entities(
                400, status="connected_finished", status_age=399, **LOW_LOAD
            )
        )
        self.assertEqual(g.scope["decision"], "resume")
        self.assertEqual(g.run(), [PRESS_RESUME, PAUSE_OFF])

    def test_stop(self):
        g = self.guard(entities(pending="on", pending_age=20, **OVERLOAD))
        self.assertEqual(g.scope["decision"], "stop")
        self.assertEqual(g.run(), [PRESS_STOP, PAUSE_ON, PENDING_OFF, RAMP_OFF])

    def test_write(self):
        # Others at 4 A leave room for 16 A; the raise is ramped.
        g = self.guard(
            entities(pending="off", p1=10.0, max_a=6, car=6, ems="2")
        )
        self.assertEqual(g.scope["decision"], "write")
        self.assertEqual(g.run(), [SET_MAX, RAMP_ON])
        self.assertEqual(g.writes, [10])

    def test_floor_start(self):
        g = self.guard(unplugged())
        self.assertEqual(g.scope["decision"], "floor_start")
        self.assertEqual(g.run(), [SET_MAX])
        self.assertEqual(g.writes, [6])

    def test_none(self):
        # Already at the 16 A target: nothing to change.
        g = self.guard(
            entities(pending="off", p1=10.0, max_a=16, car=16, ems="2")
        )
        self.assertEqual(g.scope["decision"], "none")
        self.assertEqual(g.run(), [])


class TestDecisionOverlaps(DecisionBase):
    def test_unplugged_while_paused_beats_resume(self):
        g = self.guard(unplugged(paused=True))
        self.assertIs(g.scope["can_resume"], True)
        self.assertGreaterEqual(
            g.scope["secs_since_pause"], g.scope["resume_min_hold"]
        )
        self.assertEqual(g.scope["decision"], "clear_pause_unplugged")
        self.assertNotIn(PRESS_RESUME, g.run())

    def test_resumed_outside_beats_resume(self):
        # Paused 400 s and load low, so resume would hold too.
        g = self.guard(paused_entities(400, status_age=10, **LOW_LOAD))
        self.assertIs(g.scope["can_resume"], True)
        self.assertIs(g.scope["resumed_outside"], True)
        self.assertEqual(g.scope["decision"], "clear_pause_outside")
        self.assertNotIn(PRESS_RESUME, g.run())

    def test_stop_beats_the_emergency_cut(self):
        g = self.guard(entities(pending="on", pending_age=20, **OVERLOAD))
        self.assertIs(g.scope["emergency"], True)
        self.assertIs(g.scope["do_write"], True)
        self.assertEqual(g.scope["decision"], "stop")
        self.assertNotIn(SET_MAX, g.run())

    def test_emergency_cut_while_the_stop_is_pending(self):
        g = self.guard(entities(pending="on", pending_age=5, **OVERLOAD))
        self.assertIs(g.scope["stop_wanted"], True)
        self.assertIs(g.scope["stop_confirmed"], False)
        self.assertEqual(g.scope["decision"], "write")
        calls = g.run()
        self.assertNotIn(PRESS_STOP, calls)
        self.assertEqual(g.writes, [6])

    def test_paused_and_charging_in_the_cloud_lag_is_none(self):
        # laddstatus still reads connected_charging from before our own
        # stop: it changed 120 s ago, the flag only 5 s ago.
        g = self.guard(paused_entities(5, status_age=120, **OVERLOAD))
        self.assertIs(g.scope["charging"], True)
        self.assertIs(g.scope["resumed_outside"], False)
        self.assertIs(g.scope["do_write"], True)
        self.assertEqual(g.scope["decision"], "none")
        self.assertEqual(g.run(), [])


class TestDispatch(DecisionBase):
    def test_choose_dispatches_on_decision_only(self):
        self.assertEqual(
            self.dispatched(),
            [
                "{{ decision == '%s' }}" % value
                for value in (
                    "clear_pause_unplugged",
                    "clear_pause_outside",
                    "resume",
                    "stop",
                    "write",
                    "floor_start",
                )
            ],
        )

    def test_every_branch_has_one_condition(self):
        (step,) = [s for s in self.automation["actions"] if "choose" in s]
        for branch in step["choose"]:
            self.assertEqual(len(branch["conditions"]), 1)


if __name__ == "__main__":
    unittest.main()
