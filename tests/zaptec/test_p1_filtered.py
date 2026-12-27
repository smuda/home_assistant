"""Tests for the filtered P1 phase sensors and their use by the guard (#63).

The `statistics` sensors are modelled by ha_harness.AverageStepSensor
(HA 2026.11.3, components/statistics/sensor.py): the model shows what
the filtered value does when the raw meter steps and then holds
steady. The guard tests feed such a value to the real automation, and
pin the trigger and the sensor definitions the decision relies on.
See automations/zaptec/README.md, "Noise filtering (avoids false
stops)".

Run from the repo root with `make test`, or directly:

    python3 -m unittest discover -s tests/zaptec

Needs jinja2 and pyyaml; `make test` installs them into .venv from
requirements-dev.txt.
"""

import unittest

from ha_harness import (
    P1_RAW,
    ROOT,
    AverageStepSensor,
    as_list,
    load_yaml,
)
from test_dynamic_fuse_protection import AUTOMATION, P1_FILT
from test_fuse_stop_confirm import SET_MAX, Guard, entities

SENSORS = ROOT / "sensors" / "p1_filtered_sensors.yaml"


def feed_reports(sensor, start, stop, value, step=5):
    """Report `value` every `step` s from start to stop inclusive."""
    t = start
    while t <= stop:
        sensor.feed(t, str(value))
        t += step


def stepped_sensor(before, after, until):
    """Reports of `before` to t=-5, then of `after` from t=0 to until."""
    s = AverageStepSensor()
    feed_reports(s, -60, -5, before)
    feed_reports(s, 0, until, after)
    return s


class TestStepThenSteady(unittest.TestCase):
    def test_reaches_the_new_level_and_stays_there(self):
        # Feeding is in time order, so build one sensor per probe time.
        for probe in (20, 60, 180):
            with self.subTest(t=probe):
                s = stepped_sensor(16.7, 20.6, probe)
                self.assertEqual(s.value(probe), 20.6)

    def test_lags_one_report_interval_after_the_step(self):
        # Just after the step the average is still mostly the old level.
        s = stepped_sensor(16.7, 20.6, 5)
        self.assertGreater(s.value(5), 16.7)
        self.assertLess(s.value(5), 20.6)

    def test_a_single_spike_stays_below_the_emergency(self):
        s = AverageStepSensor()
        feed_reports(s, -60, -5, 20.0)
        s.feed(0, "24.3")
        peak = s.value(0)
        # Probe every 0.1 s, between reports too, where the purge timer
        # recomputes.
        reports = {5 * k for k in range(1, 9)}
        for tenth in range(0, 401):
            t = tenth / 10
            if t in reports:
                s.feed(t, "20.0")
            peak = max(peak, s.value(t))
        self.assertLess(peak, 24)
        # Worst just after the first sample ages out (t = 10.1 s):
        # (20 * 10 + 24.3 * 5) / 15 = 21.43.
        self.assertAlmostEqual(peak, 21.43, delta=0.01)


class TestSourceStates(unittest.TestCase):
    def steady(self):
        s = AverageStepSensor()
        feed_reports(s, -30, 0, 17.5)
        return s

    def test_starts_unavailable(self):
        self.assertEqual(AverageStepSensor().value(0), "unavailable")

    def test_unknown_keeps_the_last_value(self):
        s = self.steady()
        s.feed(5, "unknown")
        self.assertEqual(s.value(5), 17.5)
        # Long after every sample aged out the last sample is kept.
        self.assertEqual(s.value(600), 17.5)

    def test_unavailable_makes_it_unavailable(self):
        s = self.steady()
        s.feed(5, "unavailable")
        self.assertEqual(s.value(5), "unavailable")

    def test_recovers_on_the_next_number(self):
        s = self.steady()
        s.feed(5, "unavailable")
        s.feed(10, "18.0")
        self.assertNotEqual(s.value(10), "unavailable")

    def test_unknown_after_unavailable_shows_the_last_kept_sample(self):
        s = self.steady()
        s.feed(5, "unavailable")
        self.assertEqual(s.value(5), "unavailable")
        s.feed(10, "unknown")
        self.assertEqual(s.value(10), 17.5)

    def test_unknown_adds_no_sample(self):
        s = self.steady()
        last = s.samples[-1]
        s.feed(5, "unknown")
        self.assertEqual(s.samples[-1], last)

    def test_unknown_on_a_fresh_sensor_shows_nothing(self):
        s = AverageStepSensor()
        s.feed(0, "unknown")
        self.assertEqual(s.value(0), "unavailable")


class TestGuardOnFilteredStep(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.automation = load_yaml(AUTOMATION)

    def table(self, raw1, filt1):
        e = entities(
            pending="off", p1=10.0, max_a=16, car=16, batt_w=0, secs_since=60
        )
        e[P1_RAW[0]].state = raw1
        e[P1_FILT[0]].state = filt1
        return e

    def test_emergency_cut_on_a_filtered_step(self):
        # The raw phase steps 16.7 -> 25.0 and holds; 20 s on, the
        # filtered sensor has caught up.
        filtered = stepped_sensor(16.7, 25.0, 20).value(20)
        self.assertEqual(filtered, 25.0)
        g = Guard(self.automation, self.table("25.0", str(filtered)))
        self.assertIs(g.scope["emergency"], True)
        self.assertEqual(g.run().count(SET_MAX), 1)
        self.assertEqual(g.writes, [13])

    def test_dead_raw_phase_uses_failsafe_not_the_frozen_filter(self):
        g = Guard(self.automation, self.table("unknown", "5.0"))
        failsafe = g.scope["failsafe_other"]
        self.assertEqual(g.scope["household"][0], failsafe)
        self.assertEqual(g.scope["household_stop"][0], failsafe)


class TestTriggerPin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.automation = load_yaml(AUTOMATION)
        cls.numeric = [
            t
            for t in as_list(cls.automation["triggers"])
            if t.get("trigger") == "numeric_state"
        ]

    def test_filtered_trigger_fires_at_the_emergency_level(self):
        filtered = [t for t in self.numeric if t["entity_id"] == P1_FILT]
        self.assertEqual(len(filtered), 1)
        self.assertEqual(
            filtered[0]["above"],
            self.automation["variables"]["emergency_phase"],
        )

    def test_raw_wakeup_trigger_remains(self):
        raw = [t for t in self.numeric if t["entity_id"] == P1_RAW]
        self.assertEqual(len(raw), 1)
        self.assertEqual(raw[0]["above"], 23)


class TestSensorPin(unittest.TestCase):
    # The entity ids are interface: the guard reads them by name (see
    # CODING_STANDARDS.md, "Entity ids and unique_ids are interface").
    @classmethod
    def setUpClass(cls):
        cls.sensors = load_yaml(SENSORS)

    def test_three_statistics_sensors(self):
        self.assertEqual(len(self.sensors), 3)
        for n, sensor in enumerate(self.sensors, start=1):
            with self.subTest(phase=n):
                self.assertEqual(sensor["platform"], "statistics")
                self.assertEqual(sensor["name"], f"P1 fas {n} filtrerad")
                self.assertEqual(sensor["unique_id"], f"p1_fas_{n}_filtrerad")
                self.assertEqual(sensor["entity_id"], P1_RAW[n - 1])
                self.assertEqual(sensor["state_characteristic"], "average_step")
                self.assertEqual(sensor["max_age"], "00:00:20")
                self.assertIs(sensor["keep_last_sample"], True)

    def test_name_slug_is_the_entity_id_the_guard_reads(self):
        for n, sensor in enumerate(self.sensors, start=1):
            with self.subTest(phase=n):
                slug = "sensor." + sensor["name"].lower().replace(" ", "_")
                self.assertEqual(slug, P1_FILT[n - 1])


if __name__ == "__main__":
    unittest.main()
