"""실제 항적을 정제하고, 경로를 왕복시켜 원하는 기간으로 늘린다."""
import json
from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np
import pandas as pd

KM_PER_NM = 1.852
FIRST_SHIP_ID = 900000001  # 실제 선박 번호와 겹치지 않는 가상 ID


@dataclass
class Template:
    ship_id: int
    t: np.ndarray  # 첫 기록부터 지난 시간(초)
    lat: np.ndarray
    lon: np.ndarray
    stationary: bool


def haversine_km(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = (np.sin((lat2 - lat1) / 2) ** 2
         + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2)
    return 2 * 6371 * np.arcsin(np.sqrt(a))


def speed_kn(t, lat, lon):
    """연속한 두 점 사이의 환산 속력(노트). t는 초 단위로 증가해야 한다."""
    km = haversine_km(lat[:-1], lon[:-1], lat[1:], lon[1:])
    return km / KM_PER_NM / (np.diff(t) / 3600)


def drop_jumps(t, lat, lon, limit_kn):
    """직전 유효 지점에서 limit_kn보다 빨리 움직여야 하는 점을 뺀다."""
    keep = [0]
    for i in range(1, len(t)):
        pair = [keep[-1], i]
        if speed_kn(t[pair], lat[pair], lon[pair])[0] <= limit_kn:
            keep.append(i)
    return t[keep], lat[keep], lon[keep]


def load_templates(path, cfg):
    with open(path, encoding="utf-8") as file:
        data = json.load(file)

    # 속도 배율을 곱한 뒤에도 상한을 넘지 않도록 여유를 둔다
    limit_kn = cfg["max_speed_kn"] / max(1.0, cfg["speed_factor"][1])
    templates = []
    for ship_id in sorted(data, key=int):
        records = sorted(data[ship_id].items())
        t = np.array([
            datetime.strptime(k, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
            for k, _ in records
        ])
        lat = np.array([v["latitude"] for _, v in records], dtype=float)
        lon = np.array([v["longitude"] for _, v in records], dtype=float)
        t, lat, lon = drop_jumps(t, lat, lon, limit_kn)
        if len(t) < cfg["min_points"] or t[-1] - t[0] < cfg["min_duration_s"]:
            continue
        stationary = np.median(speed_kn(t, lat, lon)) < cfg["stationary_kn"]
        templates.append(Template(int(ship_id), t - t[0], lat, lon, bool(stationary)))
    return templates


def replay(template, seconds, factor, dwell, phase):
    """경로 왕복: 가는 길, 끝에서 정박, 오는 길, 출발지에서 정박."""
    leg = template.t[-1] / factor
    u = (seconds + phase * 2 * (leg + dwell)) % (2 * (leg + dwell))
    path = np.where(u <= leg + dwell, np.minimum(u, leg), np.maximum(2 * leg + dwell - u, 0))
    path = path * factor
    return np.interp(path, template.t, template.lat), np.interp(path, template.t, template.lon)


def build_tracks(templates, n_vessels, days, cfg, rng):
    """(vessels, points)를 돌려준다. points는 배, 시각 순으로 정렬되어 있다."""
    if not templates:
        raise ValueError("조건을 만족하는 항적 템플릿이 없습니다")
    # 배가 템플릿보다 많을 때만 같은 템플릿을 다시 쓴다
    order = np.concatenate([
        rng.permutation(len(templates)) for _ in range(-(-n_vessels // len(templates)))
    ])[:n_vessels]

    duration = days * 86400
    jitter = cfg["interval_jitter"]
    vessels, points = [], []
    for i, index in enumerate(order):
        template = templates[index]
        interval = cfg["interval_stationary_s"] if template.stationary else cfg["interval_moving_s"]
        count = int(duration / (interval * (1 - jitter))) + 2
        steps = np.rint(interval * rng.uniform(1 - jitter, 1 + jitter, count))
        seconds = np.cumsum(steps) - steps[0] + np.floor(rng.uniform(0, interval))
        seconds = seconds[seconds < duration]
        lat, lon = replay(template, seconds, rng.uniform(*cfg["speed_factor"]),
                          rng.uniform(*cfg["dwell_s"]), rng.uniform())
        ship_id = FIRST_SHIP_ID + i
        vessels.append((ship_id, template.ship_id))
        points.append(pd.DataFrame({
            "ship_id": ship_id, "seconds": seconds.astype("int64"),
            "latitude": lat.round(6), "longitude": lon.round(6),
        }))
    return (pd.DataFrame(vessels, columns=["ship_id", "template_ship_id"]),
            pd.concat(points, ignore_index=True))
