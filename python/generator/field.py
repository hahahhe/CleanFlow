"""위치와 시각에 따라 매끄럽게 변하는 배경 수질을 만든다."""
import numpy as np

# 센서가 직접 재는 항목. tn, tp는 여기서 계산한다
SENSORS = ["do_saturation", "chlorophyll", "din", "dip", "transparency", "oil_ppm"]
METRICS = SENSORS + ["organic_n", "organic_p"]
COLUMNS = ["do_saturation", "chlorophyll", "din", "dip", "tn", "tp", "transparency", "oil_ppm"]
CHUNK = 200_000


def to_km(lat, lon):
    """위경도를 평면 km 좌표로 근사한다."""
    return (lon - 126) * 111.2 * np.cos(np.radians(lat)), (lat - 36) * 111.2


class SmoothField:
    """평균 0, 분산 1에 가까운 매끄러운 장 (무작위 푸리에 특징)."""

    def __init__(self, rng, length_km, time_h, features):
        self.freq = np.column_stack([
            rng.normal(0, 1 / length_km, (features, 2)),
            rng.normal(0, 1 / time_h, features),
        ])
        self.phase = rng.uniform(0, 2 * np.pi, features)

    def __call__(self, xyt):
        return np.sqrt(2 / len(self.phase)) * np.cos(xyt @ self.freq.T + self.phase).sum(axis=1)


def region_base(x, y, regions, blend_km):
    """해역 기준값을 중심까지의 거리로 가중 평균한다."""
    centers = np.array([to_km(*r["center"]) for r in regions.values()])
    base = np.array([[r["base"][m] for m in METRICS] for r in regions.values()], dtype=float)
    d2 = (x[:, None] - centers[:, 0]) ** 2 + (y[:, None] - centers[:, 1]) ** 2
    # 가장 가까운 해역을 0으로 맞춰, 아주 먼 곳에서도 가중치 합이 0이 되지 않게 한다
    weight = np.exp(-(d2 - d2.min(axis=1, keepdims=True)) / (2 * blend_km ** 2))
    weight /= weight.sum(axis=1, keepdims=True)
    return dict(zip(METRICS, (weight @ base).T))


def background(points, config, field_rng, sensor_rng):
    """points에 수질 항목을 붙인 새 DataFrame을 돌려준다."""
    cfg, amp = config["field"], config["field"]["amplitude"]
    make = lambda: SmoothField(field_rng, cfg["length_km"], cfg["time_h"], cfg["features"])
    common, own = make(), {m: make() for m in METRICS}
    share, rest = cfg["shared"], np.sqrt(1 - cfg["shared"] ** 2)

    vessel = points["ship_id"].factorize()[0]
    bias = sensor_rng.normal(0, cfg["sensor_bias"], (vessel.max() + 1, len(SENSORS)))
    out = {c: np.empty(len(points)) for c in COLUMNS}

    for lo in range(0, len(points), CHUNK):
        part = slice(lo, min(lo + CHUNK, len(points)))
        x, y = to_km(points["latitude"].to_numpy()[part], points["longitude"].to_numpy()[part])
        xyt = np.column_stack([x, y, points["seconds"].to_numpy()[part] / 3600])
        shared = common(xyt)
        level = {m: share * shared + rest * own[m](xyt) for m in METRICS}  # 클수록 나쁨
        base = region_base(x, y, config["regions"], config["region_blend_km"])

        value = {m: base[m] * np.exp(amp[m] * level[m]) for m in METRICS}
        value["do_saturation"] = base["do_saturation"] - amp["do_saturation"] * level["do_saturation"]
        value["transparency"] = base["transparency"] * np.exp(-amp["transparency"] * level["transparency"])

        noise = bias[vessel[part]] + sensor_rng.normal(0, cfg["sensor_noise"], (len(x), len(SENSORS)))
        for i, m in enumerate(SENSORS):
            # 산소 센서는 상대 오차를 절반으로 둔다
            value[m] = value[m] * np.exp(noise[:, i] * (0.5 if m == "do_saturation" else 1))
        value["do_saturation"] = np.clip(value["do_saturation"], 0, 130)
        value["tn"] = value["din"] + value["organic_n"]
        value["tp"] = value["dip"] + value["organic_p"]
        for c in COLUMNS:
            out[c][part] = value[c]

    return points.assign(**{c: v.round(4) for c, v in out.items()})
