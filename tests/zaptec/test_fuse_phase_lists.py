"""Tests for the fuse guard's per-phase lists (#52).

`live`, `v`, `c`, `household` and `household_stop` each hold one value
per phase. A degraded P1 meter on one phase must read as not live and
fail safe to `failsafe_other` on that phase only, and every per-phase
entity id must stay visible to the degraded-input scan in
test_fuse_degraded_inputs, which finds the inputs by their literal ids.

Uses the interpreter from test_fuse_stop_confirm: the real automation
YAML, a mocked entity table, and the service calls recorded instead of
executed.

Run from the repo root with `make test`, or directly:

    python3 -m unittest discover -s tests/zaptec

Needs jinja2 and pyyaml; `make test` installs them into .venv from
requirements-dev.txt.
"""

import datetime as dt
import itertools
import unittest
from ast import literal_eval

from jinja2 import Environment, StrictUndefined

from ha_harness import NOW, P1_RAW, load_yaml
from test_dynamic_fuse_protection import AUTOMATION, CAR, P1_FILT
from test_fuse_degraded_inputs import degrade, read_entity_ids
from test_fuse_stop_confirm import Guard, entities

LISTS = ("live", "v", "c", "household", "household_stop")


# Every non-empty set of P1 phase indices; a real outage silences all
# three at once.
PHASE_SETS = [
    s for n in (1, 2, 3) for s in itertools.combinations(range(3), n)
]


def reported(age, phases):
    """A resting table with the given P1 raw phases last reported age s ago."""
    e = entities(p1=10.0, max_a=16, car=4, ems="2")
    for i in phases:
        e[P1_RAW[i]].last_reported = NOW - dt.timedelta(seconds=age)
    return e


def stale_ages(automation):
    """Just fresh, just stale (the check is `<`) and well past max_age."""
    max_age = automation["variables"]["max_age"]
    return (max_age - 1, max_age, 2 * max_age)


class PhaseListsBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.automation = load_yaml(AUTOMATION)

    def scope(self, table):
        return Guard(self.automation, table).scope


class TestPhaseLists(PhaseListsBase):
    def test_each_list_has_one_value_per_phase(self):
        s = self.scope(entities(p1=10.0, max_a=16, car=16, ems="2"))
        for name in LISTS:
            with self.subTest(name=name):
                self.assertEqual(len(s[name]), 3)

    def test_phases_stay_in_order(self):
        # Every phase differs in P1, car and household load, so a swap
        # in any list shows.
        e = entities(p1=10.0, max_a=16, car=4, ems="2")
        for n, (raw, filt, car) in enumerate(zip(P1_RAW, P1_FILT, CAR)):
            e[raw].state = str(10.0 + 2 * n)
            e[filt].state = str(10.0 + 2 * n)
            e[car].state = str(1.0 + n)
        s = self.scope(e)
        self.assertEqual(s["c"], [1.0, 2.0, 3.0])
        self.assertEqual(s["household"], [9.0, 10.0, 11.0])
        self.assertEqual(s["household_stop"], [9.0, 10.0, 11.0])

    def test_one_degraded_meter_fails_safe_on_its_phase_only(self):
        for how in ("unavailable", "unknown", "missing"):
            with self.subTest(how=how):
                e = entities(p1=10.0, max_a=16, car=4, ems="2")
                degrade(e, P1_RAW[1], how)
                s = self.scope(e)
                failsafe = s["failsafe_other"]
                self.assertEqual(s["live"], [True, False, True])
                self.assertEqual(s["household"], [6.0, failsafe, 6.0])
                self.assertEqual(s["household_stop"], [6.0, failsafe, 6.0])

    def test_a_stale_meter_reads_not_live(self):
        fresh, *stale = stale_ages(self.automation)
        for phases in PHASE_SETS:
            for age in (fresh, *stale):
                with self.subTest(phases=phases, age=age):
                    expected = [
                        not (age in stale and i in phases) for i in range(3)
                    ]
                    self.assertEqual(
                        self.scope(reported(age, phases))["live"], expected
                    )


class TestListsSurviveHaParsing(PhaseListsBase):
    """HA renders each variable to text and parses it back with
    literal_eval (homeassistant/helpers/template/__init__.py,
    _cached_parse_result); the harness keeps native values and skips
    that step. A list whose text does not parse stays a string in HA,
    and `live[i]` would then read a truthy character such as '['.
    """

    @staticmethod
    def ha_text(g, name):
        env = Environment(undefined=StrictUndefined)
        env.globals.update(g.env.globals)
        env.filters.update(g.env.filters)
        template = g.automation["variables"][name]
        return env.from_string(template).render(**g.scope).strip()

    def tables(self):
        yield "resting", entities(p1=10.0, max_a=16, car=4, ems="2")
        for eid in (P1_RAW[1], P1_FILT[1], CAR[1]):
            for how in ("unavailable", "unknown", "missing"):
                e = entities(p1=10.0, max_a=16, car=4, ems="2")
                degrade(e, eid, how)
                yield f"{eid} {how}", e
        # A stale meter keeps its state; only last_reported ages.
        for phases in PHASE_SETS:
            for age in stale_ages(self.automation):
                yield f"phases {phases} reported {age} s ago", reported(
                    age, phases
                )

    def test_each_list_parses_back_to_its_native_value(self):
        for label, table in self.tables():
            g = Guard(self.automation, table)
            for name in LISTS:
                with self.subTest(table=label, name=name):
                    parsed = literal_eval(self.ha_text(g, name))
                    self.assertIsInstance(parsed, list)
                    self.assertEqual(len(parsed), 3)
                    self.assertEqual(parsed, g.scope[name])
            with self.subTest(table=label, name="live is bools"):
                for value in literal_eval(self.ha_text(g, "live")):
                    self.assertIsInstance(value, bool)


class TestPerPhaseInputsScanned(unittest.TestCase):
    def test_every_per_phase_entity_is_found_by_the_scan(self):
        read = read_entity_ids(AUTOMATION.read_text())
        for eid in P1_RAW + P1_FILT + CAR:
            with self.subTest(entity=eid):
                self.assertIn(eid, read)


if __name__ == "__main__":
    unittest.main()
