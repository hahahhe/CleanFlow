"""데이터 불량을 주입하고, 어느 행이 왜 불량인지 정답을 남긴다."""
import numpy as np
import pandas as pd

from .field import COLUMNS, SENSORS

FAULT_COLUMNS = ["row", "fault_type", "column_name"]


def inject(readings, config, rng):
    """(불량이 섞인 table, faults, origin)을 돌려준다.

    한 행에는 불량을 하나만 넣어 정답을 분명하게 한다. faults의 row는 table의 행 위치,
    origin은 table의 각 행이 온 readings의 행 위치다(중복 때문에 둘이 다르다).
    """
    cfg = config["faults"]
    n = len(readings)
    values = {c: readings[c].to_numpy(copy=True) for c in ["latitude", "longitude", *COLUMNS]}
    used = np.zeros(n, dtype=bool)
    found = []

    def record(rows, fault_type, columns):
        used[rows] = True
        found.append(pd.DataFrame({"row": rows, "fault_type": fault_type, "column_name": columns}))

    def pick(rate, allowed=True):
        pool = np.flatnonzero(~used & allowed)
        return np.sort(rng.choice(pool, min(round(rate * n), len(pool)), replace=False))

    ships = readings["ship_id"].to_numpy()
    first = np.flatnonzero(np.r_[True, ships[1:] != ships[:-1]])
    size = np.diff(np.r_[first, n])

    # 센서 고착: 한 센서가 몇 시간 동안 같은 값을 낸다. 구간의 첫 값은 정상이므로 정답에서 뺀다
    n_stuck = max(1, round(cfg["stuck_ships"] * len(first))) if cfg["stuck_ships"] > 0 else 0
    seconds = readings["seconds"].to_numpy()
    for ship in np.sort(rng.choice(len(first), n_stuck, replace=False)):
        own = slice(first[ship], first[ship] + size[ship])
        hours = min(rng.uniform(*cfg["stuck_hours"]), config["days"] * 12)
        begin = rng.uniform(0, config["days"] * 86400 - hours * 3600)
        a, b = first[ship] + np.searchsorted(seconds[own], [begin, begin + hours * 3600])
        column = SENSORS[rng.integers(len(SENSORS))]
        values[column][a:b] = values[column][a]
        record(np.arange(a + 1, b), "stuck", column)
        used[a] = True  # 기준이 되는 첫 행에는 다른 불량을 넣지 않는다

    # 위치 튐: 앞뒤 행은 정상이도록 간격을 둔다
    position = np.arange(n) - np.repeat(first, size)
    inside = (position % 3 == 1) & (position < np.repeat(size, size) - 1)
    rows = pick(cfg["position_jump"], inside)
    angle, degrees = rng.uniform(0, 2 * np.pi, len(rows)), rng.uniform(*cfg["jump_degrees"], len(rows))
    values["latitude"][rows] = (values["latitude"][rows] + degrees * np.sin(angle)).round(6)
    values["longitude"][rows] = (values["longitude"][rows] + degrees * np.cos(angle)).round(6)
    record(rows, "position_jump", "latitude,longitude")

    # 범위 밖 값: 절반은 음수, 절반은 상한의 2~10배
    rows = pick(cfg["out_of_range"])
    columns = np.array(COLUMNS)[rng.integers(len(COLUMNS), size=len(rows))]
    negative, factor = rng.random(len(rows)) < 0.5, rng.uniform(2, 10, len(rows))
    for column in COLUMNS:
        m = columns == column
        high = config["valid_max"][column] * factor[m]
        values[column][rows[m]] = np.where(negative[m], -values[column][rows[m]] - 1, high).round(4)
    record(rows, "out_of_range", columns)

    rows = pick(cfg["missing"])
    columns = np.array(COLUMNS)[rng.integers(len(COLUMNS), size=len(rows))]
    for column in COLUMNS:
        values[column][rows[columns == column]] = np.nan
    record(rows, "missing", columns)

    # 중복: 정상 행을 바로 뒤에 한 번 더 넣는다. 뒤의 행이 불량이다
    copied = pick(cfg["duplicate"])
    origin = np.repeat(np.arange(n), 1 + np.isin(np.arange(n), copied))
    table = readings.assign(**values).iloc[origin].reset_index(drop=True)

    faults = pd.concat(found, ignore_index=True)
    faults["row"] = np.searchsorted(origin, faults["row"].to_numpy())
    again = np.searchsorted(origin, copied) + 1
    faults = pd.concat([faults, pd.DataFrame(
        {"row": again, "fault_type": "duplicate", "column_name": ""})], ignore_index=True)
    return table, faults.astype({"row": "int64"}).sort_values("row", ignore_index=True)[FAULT_COLUMNS], origin
