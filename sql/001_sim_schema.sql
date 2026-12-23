-- 가상 데이터용 스키마. 여러 번 실행해도 안전하며 기존 ship 스키마는 건드리지 않는다.
CREATE SCHEMA IF NOT EXISTS staging;
CREATE SCHEMA IF NOT EXISTS sim;

CREATE TABLE IF NOT EXISTS sim.generation_run (
    run_id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    seed           bigint      NOT NULL,
    config         jsonb       NOT NULL,
    code_version   text        NOT NULL,          -- git commit
    source_sha256  char(64)    NOT NULL,          -- json/all_data.json
    content_sha256 char(64)    NOT NULL UNIQUE,   -- 생성 파일 전체. 같은 결과를 두 번 넣지 못하게 한다
    row_count      bigint      NOT NULL,
    status         text        NOT NULL DEFAULT 'generated'
                   CHECK (status IN ('generated', 'staged', 'validated', 'approved', 'rejected')),
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS sim.vessel (
    run_id           bigint REFERENCES sim.generation_run,
    ship_id          bigint,
    template_ship_id bigint NOT NULL,             -- 항적의 바탕이 된 실제 선박
    PRIMARY KEY (run_id, ship_id)
);

-- 불량 값도 받아야 하므로 측정값은 text로 받고 제약을 걸지 않는다
CREATE TABLE IF NOT EXISTS staging.sensor_reading (
    run_id bigint,
    row_no bigint,
    ship_id text, measured_at text, latitude text, longitude text,
    do_saturation text, chlorophyll text, din text, dip text,
    tn text, tp text, transparency text, oil_ppm text,
    PRIMARY KEY (run_id, row_no)
);

-- 검증을 통과한 행 (4단계에서 채운다)
CREATE TABLE IF NOT EXISTS sim.reading (
    run_id        bigint,
    ship_id       bigint,
    measured_at   timestamptz,
    latitude      double precision NOT NULL CHECK (latitude  BETWEEN  -90 AND  90),
    longitude     double precision NOT NULL CHECK (longitude BETWEEN -180 AND 180),
    do_saturation real NOT NULL,                  -- %
    chlorophyll   real NOT NULL,                  -- µg/L
    din           real NOT NULL,                  -- µg/L
    dip           real NOT NULL,                  -- µg/L
    tn            real NOT NULL,                  -- µg/L
    tp            real NOT NULL,                  -- µg/L
    transparency  real NOT NULL,                  -- m
    oil_ppm       real NOT NULL CHECK (oil_ppm >= 0),
    PRIMARY KEY (run_id, ship_id, measured_at),
    FOREIGN KEY (run_id, ship_id) REFERENCES sim.vessel,
    CHECK (tn >= din AND tp >= dip)
);

-- 검증에서 걸린 행 (4단계에서 채운다)
CREATE TABLE IF NOT EXISTS sim.reject (
    run_id bigint REFERENCES sim.generation_run,
    row_no bigint,
    rule   text,
    detail text,
    PRIMARY KEY (run_id, row_no, rule)
);

-- 정답 테이블: 탐지 결과를 채점할 때만 읽는다
CREATE TABLE IF NOT EXISTS sim.truth_event (
    run_id          bigint,
    event_id        int,
    source_ship_id  bigint           NOT NULL,
    started_at      timestamptz      NOT NULL,
    latitude        double precision NOT NULL,
    longitude       double precision NOT NULL,
    radius_km       real             NOT NULL,
    magnitude       real             NOT NULL,
    drift_east_kmh  real             NOT NULL,
    drift_north_kmh real             NOT NULL,
    affected_rows   int              NOT NULL,
    affected_ships  int              NOT NULL,
    PRIMARY KEY (run_id, event_id),
    FOREIGN KEY (run_id, source_ship_id) REFERENCES sim.vessel
);

CREATE TABLE IF NOT EXISTS sim.truth_impact (
    run_id   bigint,
    row_no   bigint,
    event_id int,
    impact   real NOT NULL,
    PRIMARY KEY (run_id, row_no, event_id),
    FOREIGN KEY (run_id, event_id) REFERENCES sim.truth_event
);

CREATE TABLE IF NOT EXISTS sim.truth_fault (
    run_id      bigint REFERENCES sim.generation_run,
    row_no      bigint,
    fault_type  text,
    column_name text,
    PRIMARY KEY (run_id, row_no, fault_type)
);

-- 해역별 WQI 점수 구간 (4단계에서 채운다)
CREATE TABLE IF NOT EXISTS sim.wqi_threshold (
    region      text,
    metric      text,
    score       smallint CHECK (score BETWEEN 1 AND 5),
    lower_bound real,
    upper_bound real,
    source_ref  text NOT NULL,
    PRIMARY KEY (region, metric, score)
);
