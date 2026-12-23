import getpass
import json
from datetime import datetime, timezone

import psycopg

with open("json/all_data.json", encoding="utf-8") as file:
    data = json.load(file)

# JSON 중첩 구조 펼치기
rows = []
skipped = 0
for ship_id, records in data.items():
    for time_text, values in records.items():
        received_at = datetime.strptime(time_text, "%Y-%m-%d %H:%M:%S")
        received_at = received_at.replace(tzinfo=timezone.utc)
        latitude = values.get("latitude")
        longitude = values.get("longitude")

        if latitude is None or longitude is None:
            skipped += 1
            continue

        rows.append((int(ship_id), received_at, latitude, longitude))

print(len(rows), "행 추출")
print(skipped, "개")

# DB 저장
password = getpass.getpass("PostgreSQL 비밀번호: ")
with psycopg.connect(host="localhost", dbname="cleanflow", user="postgres", password=password) as conn:
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO ship.vessel_position (ship_id, received_at, latitude, longitude)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (ship_id, received_at) DO NOTHING
            """,
            rows
        )
        print(cur.rowcount, "개 저장")
