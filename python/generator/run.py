"""생성기 실행. 저장소 루트에서: python -m python.generator.run"""
import argparse
import hashlib
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from . import events, faults, field, tracks

ROOT = Path(__file__).resolve().parents[2]


def load_config(path):
    with open(path, encoding="utf-8") as file:
        return yaml.safe_load(file)


def make_rng(seed, name):
    """단계마다 독립된 난수. 단계를 추가해도 다른 단계의 결과가 바뀌지 않는다."""
    return np.random.default_rng([seed, int.from_bytes(hashlib.sha256(name.encode()).digest()[:4], "big")])


@dataclass
class Result:
    vessels: pd.DataFrame
    readings: pd.DataFrame  # 불량이 섞인 최종 결과
    events: pd.DataFrame
    impacts: pd.DataFrame
    faults: pd.DataFrame


def make_background(config):
    """이벤트와 불량이 없는 (vessels, readings)."""
    if config["vessels"] < 1 or config["days"] <= 0:
        raise ValueError("vessels와 days는 0보다 커야 합니다")
    seed = config["seed"]
    templates = tracks.load_templates(ROOT / config["source"], config["tracks"])
    vessels, points = tracks.build_tracks(
        templates, config["vessels"], config["days"], config["tracks"], make_rng(seed, "tracks"))
    return vessels, field.background(points, config, make_rng(seed, "field"), make_rng(seed, "sensor"))


def add_events(readings, config):
    return events.apply(readings, config, make_rng(config["seed"], "events"))


def add_faults(readings, config):
    return faults.inject(readings, config, make_rng(config["seed"], "faults"))


def generate(config, clean=False):
    vessels, readings = make_background(config)
    if clean:
        return Result(vessels, readings, *(pd.DataFrame(columns=c) for c in (
            events.EVENT_COLUMNS, events.IMPACT_COLUMNS, faults.FAULT_COLUMNS)))
    readings, event_table, impacts = add_events(readings, config)
    table, fault_table, origin = add_faults(readings, config)
    # 중복 행이 끼어들어 밀린 위치에 맞춘다. 중복된 행도 같은 영향을 받은 값이다
    moved = pd.DataFrame({"row": origin, "final": np.arange(len(origin))}).merge(impacts, on="row")
    impacts = moved.drop(columns="row").rename(columns={"final": "row"})
    return Result(vessels, table, event_table, impacts, fault_table)


def sha256(path):
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def git_version():
    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    try:
        dirty = git("status", "--porcelain", "--", "python/generator", "config")
        return git("rev-parse", "HEAD") + ("-dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def write(result, config, out):
    start = pd.Timestamp(config["start"])
    timestamp = lambda s: (start + pd.to_timedelta(s, unit="s")).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    numbered = lambda df: df.assign(row=df["row"] + 1).rename(columns={"row": "row_no"})

    table = result.readings.drop(columns="seconds")
    table.insert(1, "measured_at", timestamp(result.readings["seconds"]))
    table.insert(0, "row_no", np.arange(1, len(table) + 1))
    event_table = result.events.rename(columns={"started_s": "started_at"})
    event_table["started_at"] = timestamp(result.events["started_s"].astype("int64"))
    files = {
        "vessels.csv": result.vessels, "readings.csv": table,
        # 정답은 측정값과 다른 폴더에 둔다. 탐지할 때 읽지 않는다
        "truth/events.csv": event_table,
        "truth/impacts.csv": numbered(result.impacts),
        "truth/faults.csv": numbered(result.faults),
    }
    (out / "truth").mkdir(parents=True, exist_ok=True)
    for name, df in files.items():
        df.to_csv(out / name, index=False, lineterminator="\n")
    manifest = {
        "seed": config["seed"], "rows": len(table), "vessels": len(result.vessels),
        "events": len(result.events), "faults": result.faults["fault_type"].value_counts().sort_index().to_dict(),
        "code_version": git_version(),
        "source_sha256": sha256(ROOT / config["source"]),
        "files": {name: sha256(out / name) for name in files},
        "config": config,
    }
    with open(out / "manifest.json", "w", encoding="utf-8", newline="\n") as file:
        json.dump(manifest, file, ensure_ascii=False, indent=2)
    return manifest


def main():
    parser = argparse.ArgumentParser(description="가상 항적과 수질 측정값 생성")
    parser.add_argument("--config", type=Path, default=ROOT / "config/generator.yaml")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--days", type=float)
    parser.add_argument("--vessels", type=int)
    parser.add_argument("--out", type=Path, help="기본값: data/generated/seed_<seed>")
    parser.add_argument("--clean", action="store_true", help="이벤트와 불량 없이 배경값만 생성")
    args = parser.parse_args()

    config = load_config(args.config)
    config.update({k: getattr(args, k) for k in ("seed", "days", "vessels") if getattr(args, k) is not None})
    if pd.Timestamp(config["start"]).utcoffset() != pd.Timedelta(0):
        parser.error("start는 UTC(+00:00)여야 합니다")
    out = args.out or ROOT / f"data/generated/seed_{config['seed']}"
    manifest = write(generate(config, clean=args.clean), config, out)
    print(f"{manifest['vessels']}척, {manifest['rows']:,}행, 이벤트 {manifest['events']}건, "
          f"불량 {sum(manifest['faults'].values()):,}행 → {out}")


if __name__ == "__main__":
    main()
