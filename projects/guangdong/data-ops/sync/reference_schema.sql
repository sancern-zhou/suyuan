-- 广东平台基础参考数据受控同步表（PostgreSQL / guangdong_ods）。
-- 数据来源：平台 AirCityProductBase 基础数据只读接口；由 sync_reference_data.py 全量快照同步。
-- 注意：本层是参考/字典快照，不是实时监测数据，也不代表账号权限范围。

CREATE SCHEMA IF NOT EXISTS guangdong_ods;
CREATE SCHEMA IF NOT EXISTS guangdong_sync;

CREATE TABLE IF NOT EXISTS guangdong_ods.ref_gd_region (
    region_code      text PRIMARY KEY,
    region_name      text NOT NULL,
    parent_code      text,
    level            integer,
    area_jc          text,
    order_id         integer,
    longitude        double precision,
    latitude         double precision,
    weather_code     text,
    source_endpoint  text NOT NULL,
    fetched_at       timestamp NOT NULL
);

CREATE TABLE IF NOT EXISTS guangdong_ods.ref_gd_city (
    city_code        text PRIMARY KEY,
    city_name        text NOT NULL,
    parent_code      text,
    level            integer,
    city_jc          text,
    longitude        double precision,
    latitude         double precision,
    source_endpoint  text NOT NULL,
    fetched_at       timestamp NOT NULL
);

CREATE TABLE IF NOT EXISTS guangdong_ods.ref_gd_station (
    unique_code          text PRIMARY KEY,
    station_code         text NOT NULL,
    station_name         text NOT NULL,
    platform_id          bigint,
    province_code         text,
    province_name         text,
    city_code             text,
    city_name             text,
    district_code         text,
    district_name         text,
    town_code             text,
    town_name             text,
    address               text,
    longitude             double precision,
    latitude              double precision,
    station_type_id       integer,
    station_type_name     text,
    station_multi_type_id text,
    status                boolean,
    is_publish            boolean,
    is_monitor            boolean,
    is_contrast           boolean,
    operation_unit_id     bigint,
    operation_unit_name   text,
    build_date            timestamp,
    stop_time             timestamp,
    update_time           timestamp,
    update_user           text,
    order_id              bigint,
    source_endpoint       text NOT NULL,
    fetched_at            timestamp NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ref_gd_station_city ON guangdong_ods.ref_gd_station (city_code);
CREATE INDEX IF NOT EXISTS idx_ref_gd_station_status ON guangdong_ods.ref_gd_station (status);
CREATE INDEX IF NOT EXISTS idx_ref_gd_station_name ON guangdong_ods.ref_gd_station (station_name);

CREATE TABLE IF NOT EXISTS guangdong_sync.reference_sync_log (
    dataset          text NOT NULL,
    started_at       timestamp NOT NULL,
    finished_at      timestamp,
    status           text NOT NULL,
    rows_fetched     bigint,
    rows_written     bigint,
    source_endpoint  text,
    error            text,
    PRIMARY KEY (dataset, started_at)
);

-- Last committed generation, for operator-reviewed restoration only.
CREATE TABLE IF NOT EXISTS guangdong_sync.reference_previous (
    dataset text PRIMARY KEY,
    replaced_at timestamp NOT NULL,
    records jsonb NOT NULL
);
