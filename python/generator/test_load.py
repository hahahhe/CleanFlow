"""실제 PostgreSQL이 필요한 시험. TEST_DATABASE_URL이 없으면 건너뛴다.

sim, staging 스키마를 지우고 다시 만들므로 이름이 _test로 끝나는 DB에서만 돈다.
"""
import os
import tempfile
import unittest
from pathlib import Path

import psycopg

from . import load, run

URL = os.environ.get("TEST_DATABASE_URL")


@unittest.skipUnless(URL, "TEST_DATABASE_URL이 없음")
class LoadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = psycopg.connect(URL, autocommit=True)
        cls.addClassCleanup(cls.conn.close)
        if not cls.conn.info.dbname.endswith("_test"):
            raise RuntimeError("시험용 DB 이름은 _test로 끝나야 합니다")
        cls.config = run.load_config(run.ROOT / "config/generator.yaml")
        cls.config.update(seed=42, days=0.5, vessels=40)
        cls.result = run.generate(cls.config)

    def setUp(self):
        self.conn.execute("DROP SCHEMA IF EXISTS sim, staging CASCADE")
        load.init(self.conn)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.manifest = run.write(self.result, self.config, self.folder)

    def value(self, query):
        return self.conn.execute(query).fetchone()[0]

    def assert_empty(self):
        for table in ("sim.generation_run", "sim.vessel", "staging.sensor_reading", "sim.truth_event"):
            self.assertEqual(self.value(f"SELECT count(*) FROM {table}"), 0, table)

    def test_load(self):
        run_id, counts = load.load(self.conn, self.folder)
        self.assertEqual(counts["staging.sensor_reading"], len(self.result.readings))
        self.assertEqual(counts["sim.truth_impact"], len(self.result.impacts))
        self.assertEqual(self.value("SELECT status FROM sim.generation_run"), "staged")
        self.assertEqual(self.value("SELECT (config->>'days')::float FROM sim.generation_run"), 0.5)
        self.assertEqual(self.value("SELECT min(run_id) FROM staging.sensor_reading"), run_id)
        # 결측은 빈 문자열이 아니라 NULL이어야 한다
        missing = self.value("""
            SELECT count(*) FROM staging.sensor_reading
            WHERE num_nulls(do_saturation, chlorophyll, din, dip, tn, tp, transparency, oil_ppm) > 0""")
        self.assertEqual(missing, self.manifest["faults"]["missing"])
        # 정답의 row_no가 실제 그 행을 가리키는지 확인한다
        self.assertEqual(self.value("""
            SELECT count(*) FROM sim.truth_fault f JOIN staging.sensor_reading r USING (run_id, row_no)
            WHERE f.fault_type = 'missing' AND to_jsonb(r) ->> f.column_name IS NULL"""), missing)

    def test_init_twice_keeps_data(self):
        load.load(self.conn, self.folder)
        load.init(self.conn)
        self.assertEqual(self.value("SELECT count(*) FROM sim.generation_run"), 1)

    def test_same_result_is_refused(self):
        load.load(self.conn, self.folder)
        with self.assertRaisesRegex(load.LoadError, "이미 run_id 1"):
            load.load(self.conn, self.folder)
        self.assertEqual(self.value("SELECT count(*) FROM staging.sensor_reading"), len(self.result.readings))

    def test_changed_file_is_refused(self):
        with open(self.folder / "readings.csv", "a", encoding="utf-8") as file:
            file.write("x\n")
        with self.assertRaisesRegex(load.LoadError, "readings.csv"):
            load.load(self.conn, self.folder)
        self.assert_empty()

    def test_failure_midway_leaves_nothing(self):
        # 마지막 파일에서 실패하게 만들어, 앞서 넣은 행까지 되돌아가는지 본다
        self.conn.execute("ALTER TABLE sim.truth_fault ADD CHECK (fault_type <> 'stuck')")
        with self.assertRaises(psycopg.errors.CheckViolation):
            load.load(self.conn, self.folder)
        self.assert_empty()


if __name__ == "__main__":
    unittest.main()
