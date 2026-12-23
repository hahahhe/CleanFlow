"""오염 이벤트: 원인 선박 위치에서 시작해 퍼지고, 흘러가고, 약해지는 오염 덩어리."""
import numpy as np
import pandas as pd

from . import tracks

EVENT_COLUMNS = ["event_id", "source_ship_id", "started_s", "latitude", "longitude", "radius_km",
                 "magnitude", "drift_east_kmh", "drift_north_kmh", "affected_rows", "affected_ships"]
IMPACT_COLUMNS = ["row", "event_id", "impact"]
MAX_DECAYS = 6  # 감쇠 시간의 6배가 지나면 영향이 없다고 본다


def impact_of(event, seconds, lat, lon, cfg):
    """이벤트가 각 지점에 주는 영향. 0이면 없음, 최댓값은 magnitude보다 작다."""
    hours = np.maximum(seconds - event["started_s"], 0) / 3600
    east = (lon - event["longitude"]) * 111.2 * np.cos(np.radians(event["latitude"]))
    north = (lat - event["latitude"]) * 111.2
    d2 = (east - event["drift_east_kmh"] * hours) ** 2 + (north - event["drift_north_kmh"] * hours) ** 2
    sigma2 = event["radius_km"] ** 2 * (1 + cfg["spread_per_h"] * hours)
    growth = 1 - np.exp(-hours / cfg["growth_h"])
    return event["magnitude"] * growth * np.exp(-hours / cfg["decay_h"] - d2 / (2 * sigma2))


def apply(readings, config, rng):
    """(오염된 readings, events, impacts)를 돌려준다. impacts의 row는 readings의 행 위치다."""
    cfg = config["events"]
    n_ships = readings["ship_id"].nunique()
    expected = cfg["per_100_vessel_days"] * n_ships * config["days"] / 100
    count = max(1, round(expected)) if expected > 0 else 0

    # 배마다 확률이 같도록 배를 먼저 고르고, 그 배의 기록 중 하나를 시작점으로 삼는다
    seconds = readings["seconds"].to_numpy()
    lat, lon = readings["latitude"].to_numpy(), readings["longitude"].to_numpy()
    ships = readings["ship_id"].to_numpy()
    by_time = np.argsort(seconds, kind="stable")
    sorted_seconds = seconds[by_time]
    lo, hi = (f * config["days"] * 86400 for f in cfg["start_window"])

    events, impacts = [], []
    for event_id in range(1, count + 1):
        ship = tracks.FIRST_SHIP_ID + int(rng.integers(n_ships))
        first, last = np.searchsorted(ships, [ship, ship + 1])
        a, b = first + np.searchsorted(seconds[first:last], [lo, hi])
        start = int(rng.integers(a, max(b, a + 1)))
        event = {
            "event_id": event_id, "source_ship_id": ship, "started_s": int(seconds[start]),
            "latitude": float(lat[start]), "longitude": float(lon[start]),
            "radius_km": round(rng.uniform(*cfg["radius_km"]), 3),
            "magnitude": round(rng.uniform(*cfg["magnitude"]), 3),
            "drift_east_kmh": round(rng.normal(0, cfg["drift_sd_kmh"]), 3),
            "drift_north_kmh": round(rng.normal(0, cfg["drift_sd_kmh"]), 3),
        }
        window = np.searchsorted(
            sorted_seconds, [event["started_s"], event["started_s"] + MAX_DECAYS * cfg["decay_h"] * 3600])
        rows = by_time[window[0]:window[1]]
        value = impact_of(event, seconds[rows], lat[rows], lon[rows], cfg)
        hit = value >= cfg["min_impact"]
        rows, value = rows[hit], value[hit]
        event["affected_rows"] = len(rows)
        event["affected_ships"] = len(np.unique(ships[rows]))
        events.append(event)
        impacts.append(pd.DataFrame({"row": rows, "event_id": event_id, "impact": value.round(4)}))

    events = pd.DataFrame(events, columns=EVENT_COLUMNS)
    impacts = (pd.concat(impacts, ignore_index=True) if impacts
               else pd.DataFrame(columns=IMPACT_COLUMNS))
    return pollute(readings, impacts, cfg["effect"]), events, impacts


def pollute(readings, impacts, effect):
    """겹친 이벤트의 영향을 더해 수질값에 반영한다."""
    if impacts.empty:
        return readings
    total = impacts.groupby("row")["impact"].sum()
    out = readings.copy()
    old = readings.iloc[total.index]
    new = {}
    for metric, strength in effect.items():
        if metric == "do_saturation":  # 산소만 %p 단위로 더한다
            new[metric] = np.clip(old[metric].to_numpy() + strength * total.to_numpy(), 0, 130)
        else:
            new[metric] = old[metric].to_numpy() * np.exp(strength * total.to_numpy())
    # 총량은 무기 성분이 늘어난 만큼 같이 는다
    new["tn"] = old["tn"].to_numpy() + new["din"] - old["din"].to_numpy()
    new["tp"] = old["tp"].to_numpy() + new["dip"] - old["dip"].to_numpy()
    for metric, value in new.items():
        column = out[metric].to_numpy(copy=True)
        column[total.index] = value.round(4)
        out[metric] = column
    return out
