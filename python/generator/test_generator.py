"""저장소 루트에서: python -m unittest python.generator.test_generator"""
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from . import check, events, run, tracks
from .field import COLUMNS


class GeneratorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = run.load_config(run.ROOT / "config/generator.yaml")
        cls.config.update(seed=42, days=0.5, vessels=40)
        cls.result = run.generate(cls.config)
        cls.vessels, cls.readings = run.make_background(cls.config)

    def test_same_seed_same_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = run.write(self.result, self.config, Path(tmp) / "a")
            second = run.write(run.generate(self.config), self.config, Path(tmp) / "b")
        self.assertEqual(first["files"], second["files"])

    def test_different_seed_differs(self):
        other = run.make_background({**self.config, "seed": 43})[1]
        self.assertFalse(self.readings.equals(other))

    def test_physical_rules(self):
        m = check.measure(self.readings, self.config["tracks"]["max_speed_kn"])
        self.assertEqual((m["TN<DIN"], m["TP<DIP"], m["과속"]), (0, 0, 0))
        self.assertFalse(self.readings.isna().any().any())
        self.assertTrue((self.readings["oil_ppm"] > 0).all())

    def test_keys_unique_and_ids_virtual(self):
        self.assertFalse(self.readings.duplicated(["ship_id", "seconds"]).any())
        self.assertEqual(self.vessels["ship_id"].tolist(),
                         list(range(tracks.FIRST_SHIP_ID, tracks.FIRST_SHIP_ID + 40)))

    def test_more_vessels_than_templates(self):
        templates = tracks.load_templates(run.ROOT / self.config["source"], self.config["tracks"])[:3]
        vessels, _ = tracks.build_tracks(templates, 7, 0.05, self.config["tracks"], np.random.default_rng(0))
        self.assertEqual((len(vessels), vessels["template_ship_id"].nunique()), (7, 3))

    def test_drop_jumps(self):
        t = np.array([0.0, 60, 120])
        lat, lon = np.array([35.0, 36.0, 35.001]), np.full(3, 129.0)
        self.assertEqual(tracks.drop_jumps(t, lat, lon, 40)[0].tolist(), [0, 120])

    def test_replay_visits_both_ends_and_dwells(self):
        template = tracks.Template(1, np.array([0.0, 100]), np.array([35.0, 36]), np.array([129.0, 129]), False)
        lat, _ = tracks.replay(template, np.array([0, 50, 100, 140, 200, 250, 290]), 1.0, 50.0, 0.0)
        np.testing.assert_allclose(lat, [35, 35.5, 36, 36, 35.5, 35, 35])

    def test_event_starts_at_source_ship(self):
        self.assertGreater(len(self.result.events), 0)
        for e in self.result.events.itertuples():
            here = self.readings[(self.readings["ship_id"] == e.source_ship_id)
                                 & (self.readings["seconds"] == e.started_s)]
            self.assertEqual(here[["latitude", "longitude"]].values.tolist(), [[e.latitude, e.longitude]])

    def test_impact_grows_then_fades_and_falls_with_distance(self):
        cfg = self.config["events"]
        event = {"started_s": 3600, "latitude": 35.0, "longitude": 129.0, "radius_km": 0.7,
                 "magnitude": 0.8, "drift_east_kmh": 0, "drift_north_kmh": 0}
        at = lambda s, lat: events.impact_of(event, np.array([s]), np.array([lat]), np.array([129.0]), cfg)[0]
        self.assertEqual(at(0, 35.0), 0)      # 시작 전
        self.assertEqual(at(3600, 35.0), 0)   # 시작 순간
        self.assertGreater(at(7200, 35.0), at(86400, 35.0))
        self.assertGreater(at(7200, 35.0), at(7200, 35.02))

    def test_pollution_direction_and_untouched_rows(self):
        impacts = pd.DataFrame({"row": [5, 5], "event_id": [1, 2], "impact": [0.3, 0.2]})
        after = events.pollute(self.readings, impacts, self.config["events"]["effect"])
        for c in COLUMNS:
            compare = self.assertLess if c in ("do_saturation", "transparency") else self.assertGreater
            compare(after[c].iloc[5], self.readings[c].iloc[5])
        pd.testing.assert_frame_equal(after.drop(index=5), self.readings.drop(index=5))

    def test_only_recorded_rows_are_faulty(self):
        polluted = run.add_events(self.readings, self.config)[0]
        table, faults, origin = run.add_faults(polluted, self.config)
        self.assertEqual(set(faults["fault_type"]),
                         {"missing", "duplicate", "out_of_range", "position_jump", "stuck"})
        self.assertFalse(faults["row"].duplicated().any())
        normal = np.setdiff1d(np.arange(len(table)), faults["row"])
        pd.testing.assert_frame_equal(table.iloc[normal].reset_index(drop=True),
                                      polluted.iloc[origin[normal]].reset_index(drop=True))

    def test_impacts_follow_rows_after_duplicates(self):
        polluted, _, impacts = run.add_events(self.readings, self.config)
        _, _, origin = run.add_faults(polluted, self.config)
        final = self.result.impacts
        self.assertGreater(len(final), 0)
        back = final.assign(row=origin[final["row"]]).drop_duplicates().sort_values(["row", "event_id"])
        self.assertEqual(back[["row", "event_id", "impact"]].values.tolist(),
                         impacts.sort_values(["row", "event_id"]).values.tolist())

    def test_faults_and_events_can_be_disabled(self):
        config = {**self.config,
                  "events": {**self.config["events"], "per_100_vessel_days": 0},
                  "faults": {**self.config["faults"], **dict.fromkeys(
                      ["missing", "duplicate", "out_of_range", "position_jump", "stuck_ships"], 0)}}
        result = run.generate(config)
        self.assertEqual((len(result.events), len(result.impacts), len(result.faults)), (0, 0, 0))
        pd.testing.assert_frame_equal(result.readings, self.readings)


if __name__ == "__main__":
    unittest.main()
