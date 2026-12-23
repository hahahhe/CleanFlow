"""생성 결과를 PostgreSQL에 적재한다. 저장소 루트에서:

python -m python.generator.load --init                    테이블 생성
python -m python.generator.load data/generated/seed_42    적재
"""
import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from .run import ROOT, sha256

SCHEMA_FILE = ROOT / "sql/001_sim_schema.sql"
# 외래 키 때문에 순서가 중요하다
TABLES = {
    "vessels.csv": ("sim", "vessel"),
    "readings.csv": ("staging", "sensor_reading"),
    "truth/events.csv": ("sim", "truth_event"),
    "truth/impacts.csv": ("sim", "truth_impact"),
    "truth/faults.csv": ("sim", "truth_fault"),
}


class LoadError(Exception):
    """사용자에게 그대로 보여줄 수 있는 적재 오류."""


def read_manifest(folder):
    """manifest를 읽고, 파일이 생성된 뒤 바뀌지 않았는지 확인한다."""
    path = folder / "manifest.json"
    if not path.is_file():
        raise LoadError(f"manifest.json이 없습니다: {folder}")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if set(manifest["files"]) != set(TABLES):
        raise LoadError("파일 구성이 다릅니다. 현재 버전의 생성기로 다시 만드세요")
    for name, expected in manifest["files"].items():
        if not (folder / name).is_file() or sha256(folder / name) != expected:
            raise LoadError(f"파일이 없거나 생성된 뒤 바뀌었습니다: {name}")
    return manifest


def copy_csv(cur, path, table, run_id):
    """CSV의 각 줄 앞에 run_id를 붙여 COPY한다. 적재한 행 수를 돌려준다."""
    prefix = f"{run_id},".encode()
    with open(path, "rb") as file:
        columns = ["run_id", *file.readline().decode().strip().split(",")]
        command = sql.SQL("COPY {} ({}) FROM STDIN (FORMAT csv)").format(
            sql.Identifier(*table), sql.SQL(", ").join(map(sql.Identifier, columns)))
        with cur.copy(command) as copy:
            # 생성기가 만든 CSV에는 줄바꿈이 든 값이 없어 줄 단위로 처리해도 된다
            while lines := file.readlines(1 << 20):
                copy.write(b"".join([prefix + line for line in lines]))
    return cur.rowcount


def load(conn, folder):
    """한 트랜잭션으로 적재하고 (run_id, 표별 행 수)를 돌려준다. 실패하면 아무것도 남지 않는다."""
    folder = Path(folder)
    manifest = read_manifest(folder)
    content = hashlib.sha256(json.dumps(manifest["files"], sort_keys=True).encode()).hexdigest()

    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO sim.generation_run
                (seed, config, code_version, source_sha256, content_sha256, row_count)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (content_sha256) DO NOTHING
            RETURNING run_id
            """,
            (manifest["seed"], Jsonb(manifest["config"]), manifest["code_version"],
             manifest["source_sha256"], content, manifest["rows"]))
        row = cur.fetchone()
        if row is None:
            cur.execute("SELECT run_id FROM sim.generation_run WHERE content_sha256 = %s", (content,))
            raise LoadError(f"이미 run_id {cur.fetchone()[0]}(으)로 적재된 결과입니다")
        run_id = row[0]

        counts = {".".join(table): copy_csv(cur, folder / name, table, run_id)
                  for name, table in TABLES.items()}
        expected = {"staging.sensor_reading": manifest["rows"], "sim.vessel": manifest["vessels"],
                    "sim.truth_event": manifest["events"], "sim.truth_fault": sum(manifest["faults"].values())}
        for table, count in expected.items():
            if counts[table] != count:
                raise LoadError(f"{table} 행 수가 다릅니다: 예상 {count}, 적재 {counts[table]}")
        cur.execute("UPDATE sim.generation_run SET status = 'staged' WHERE run_id = %s", (run_id,))
        # 방금 넣은 대량의 행을 다음 검증 쿼리의 실행 계획에 반영한다
        for table in TABLES.values():
            cur.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(*table)))
    return run_id, counts


def init(conn):
    with conn.transaction():
        conn.execute(SCHEMA_FILE.read_text(encoding="utf-8"))


def main():
    parser = argparse.ArgumentParser(description="생성 결과를 PostgreSQL에 적재")
    parser.add_argument("folder", type=Path, nargs="?", help="예: data/generated/seed_42")
    parser.add_argument("--init", action="store_true", help="스키마와 테이블을 만든다")
    parser.add_argument("--host", default=os.environ.get("PGHOST", "localhost"))
    parser.add_argument("--port", default=os.environ.get("PGPORT", "5432"))
    parser.add_argument("--dbname", default=os.environ.get("PGDATABASE", "cleanflow"))
    parser.add_argument("--user", default=os.environ.get("PGUSER", "postgres"))
    args = parser.parse_args()
    if not args.init and args.folder is None:
        parser.error("적재할 폴더나 --init 중 하나는 필요합니다")

    password = os.environ.get("PGPASSWORD") or getpass.getpass("PostgreSQL 비밀번호: ")
    try:
        with psycopg.connect(host=args.host, port=args.port, dbname=args.dbname,
                             user=args.user, password=password) as conn:
            if args.init:
                init(conn)
                print("스키마 준비 완료")
            if args.folder:
                run_id, counts = load(conn, args.folder)
                print(f"run_id {run_id} 적재 완료")
                for table, count in counts.items():
                    print(f"  {table}: {count:,}행")
    except LoadError as error:
        raise SystemExit(f"적재하지 않았습니다. {error}")
    except psycopg.errors.UndefinedTable:
        raise SystemExit("적재하지 않았습니다. 테이블이 없으니 --init을 먼저 실행하세요")


if __name__ == "__main__":
    main()
