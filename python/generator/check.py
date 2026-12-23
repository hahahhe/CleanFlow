"""합격 기준 2~5 확인. 저장소 루트에서: python -m python.generator.check

등급은 생성 결과를 점검하려고 여기서만 계산한다. 서비스용 등급은 SQL이 계산한다.
항목별 기준은 대한해협 값을 전 해역에 임시로 적용한다. 불량 검사도 주입이 제대로 됐는지
보는 용도이며, 같은 규칙을 나중에 SQL로 구현한다.
"""
import argparse
import os
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from . import run, tracks
from .field import COLUMNS, SENSORS


def wqi_grade(r):
    rising = lambda col, cuts: 1 + np.searchsorted(cuts, r[col].to_numpy(), side="left")
    falling = lambda col, cuts: 1 + sum((r[col].to_numpy() <= c).astype(int) for c in cuts)
    wqi = (10 * falling("do_saturation", [90, 81, 67.5, 45])
           + 3 * (rising("chlorophyll", [6.3, 6.93, 7.88, 9.45]) + falling("transparency", [2.5, 2.25, 1.88, 1.25]))
           + 2 * (rising("din", [220, 242, 275, 330]) + rising("dip", [35, 38.5, 43.75, 52.5])))
    return 1 + np.searchsorted([24, 34, 47, 60], wqi, side="right")


def measure(readings, max_speed_kn):
    same = readings["ship_id"].to_numpy()[1:] == readings["ship_id"].to_numpy()[:-1]
    speed = np.concatenate([
        tracks.speed_kn(g["seconds"].to_numpy(), g["latitude"].to_numpy(), g["longitude"].to_numpy())
        for _, g in readings.groupby("ship_id")
    ])
    grade = wqi_grade(readings)
    jump = np.abs(np.diff(grade))[same]
    return {
        "행": len(readings),
        "TN<DIN": int((readings["tn"] < readings["din"]).sum()),
        "TP<DIP": int((readings["tp"] < readings["dip"]).sum()),
        "과속": int((speed > max_speed_kn).sum()),
        "최고속력": float(speed.max()),
        "4~5등급": float((grade >= 4).mean()),
        "급변": float((jump >= 2).mean()),
        "등급변경": float((jump >= 1).mean()),
        "등급분포": (np.bincount(grade, minlength=6)[1:] / len(grade)).round(3).tolist(),
        "유분최대": float(readings["oil_ppm"].max()),
    }


def passed(m):
    return (m["TN<DIN"] == m["TP<DIP"] == m["과속"] == 0
            and m["4~5등급"] <= 0.10 and m["급변"] <= 0.01)


STUCK_RUN = 10  # 같은 값이 이만큼 이어지면 고착으로 본다


def detect_faults(table, config):
    """정답을 보지 않고 규칙만으로 불량을 찾는다. {(유형): 행 위치 배열}"""
    limit = config["tracks"]["max_speed_kn"]
    duplicate = table.duplicated(["ship_id", "seconds"]).to_numpy()
    high = np.array([config["valid_max"][c] for c in COLUMNS])
    values = table[COLUMNS].to_numpy()
    found = {
        "duplicate": np.flatnonzero(duplicate),
        "missing": np.flatnonzero(np.isnan(values).any(axis=1)),
        "out_of_range": np.flatnonzero(((values < 0) | (values > high)).any(axis=1)),
    }
    one = table[~duplicate]
    rows, ship = one.index.to_numpy(), one["ship_id"].to_numpy()
    same = ship[1:] == ship[:-1]

    # 앞뒤 모두 과속이어야 그 점이 튄 것이다. 한쪽만 과속이면 옆의 점이 튄 것이다
    km = tracks.haversine_km(*(one[c].to_numpy()[s] for s in (slice(None, -1), slice(1, None))
                               for c in ("latitude", "longitude")))
    fast = same & (km / tracks.KM_PER_NM > limit * np.diff(one["seconds"].to_numpy()) / 3600)
    found["position_jump"] = rows[1:-1][fast[:-1] & fast[1:]]

    stuck = np.zeros(len(one), dtype=bool)
    for c in SENSORS:
        v = one[c].to_numpy()
        run_id = np.cumsum(np.r_[True, ~(same & (v[1:] == v[:-1]))]) - 1
        later = np.r_[False, run_id[1:] == run_id[:-1]]  # 구간의 첫 행은 정상
        stuck |= later & (np.bincount(run_id)[run_id] >= STUCK_RUN)
    found["stuck"] = rows[stuck]
    return found


def measure_events(readings, events, impacts, oil_thresholds=(0.1, 0.15, 0.2)):
    """이벤트가 데이터에 드러나는 정도. 강한 영향은 0.3 이상으로 본다."""
    total = np.zeros(len(readings))
    np.add.at(total, impacts["row"].to_numpy(dtype=int), impacts["impact"].to_numpy(dtype=float))
    strong, none, oil = total >= 0.3, total == 0, readings["oil_ppm"].to_numpy()
    grade = wqi_grade(readings)
    return {
        "이벤트": len(events), "영향행": float((total > 0).mean()), "강한행": int(strong.sum()),
        "여러배가관측": float((events["affected_ships"] >= 2).mean()),
        "관측없음": int((events["affected_rows"] == 0).sum()),
        "강한행중4~5등급": round(float((grade[strong] >= 4).mean()), 3),
        "무관행중4~5등급": round(float((grade[none] >= 4).mean()), 3),
        **{f"유분>{t}": {"강한행": round(float((oil[strong] > t).mean()), 3),
                       "무관행": round(float((oil[none] > t).mean()), 6)} for t in oil_thresholds},
    }


def check_seed(config):
    background = run.make_background(config)[1]
    m = measure(background, config["tracks"]["max_speed_kn"])
    polluted, events, impacts = run.add_events(background, config)
    physical = int((polluted["tn"] < polluted["din"]).sum() + (polluted["tp"] < polluted["dip"]).sum())
    table, faults, _ = run.add_faults(polluted, config)
    truth = {k: g["row"].to_numpy() for k, g in faults.groupby("fault_type")}
    recall, wrong = {}, {}
    for name, rows in detect_faults(table, config).items():
        expected = truth.get(name, np.array([], dtype=int))
        hit = np.isin(rows, expected).sum()
        recall[name] = round(float(hit / len(expected)), 4) if len(expected) else 1.0
        wrong[name] = int(len(rows) - hit)
    return m, {"오염후 TN<DIN, TP<DIP": physical, **measure_events(polluted, events, impacts)}, {
        "주입": {k: len(v) for k, v in truth.items()}, "탐지율": recall, "오탐": wrong}


def main():
    parser = argparse.ArgumentParser(description="여러 seed로 생성해 합격 기준 확인")
    parser.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3, 4, 42])
    parser.add_argument("--days", type=float, default=7)
    parser.add_argument("--vessels", type=int, default=762)
    parser.add_argument("--jobs", type=int, default=min(3, max(1, (os.cpu_count() or 2) // 2)),
                        help="동시에 돌릴 seed 수. 메모리가 부족하면 줄인다")
    args = parser.parse_args()
    config = run.load_config(run.ROOT / "config/generator.yaml")
    config.update(days=args.days, vessels=args.vessels)
    ok = True
    # seed끼리 독립이라 병렬로 돌려도 결과가 같다
    with ProcessPoolExecutor(args.jobs) as pool:
        for seed, (m, event, fault) in zip(args.seeds, pool.map(check_seed, [{**config, "seed": s} for s in args.seeds])):
            good = (passed(m) and event["오염후 TN<DIN, TP<DIP"] == 0
                    and min(fault["탐지율"].values()) >= 0.95)
            ok &= good
            print(f"seed {seed}: {'합격' if good else '불합격'}")
            print(f"  배경 {m}\n  이벤트 {event}\n  불량 {fault}", flush=True)
    raise SystemExit(not ok)


if __name__ == "__main__":
    main()
