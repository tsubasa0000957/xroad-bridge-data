-- BridgeBase ER設計の草案（Issue #24）
-- 設計の根拠は docs/architecture/er-design.md を参照。
-- shisetsu_id の継続性（Issue #26）が未検証のため、橋梁は代理キーで識別し、shisetsu_id は一意制約にとどめる。

CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- 取得（取得範囲ごとの1回の取得）
CREATE TABLE fetch_run (
    fetch_run_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scope_type text NOT NULL
        CHECK (scope_type IN ('nationwide', 'prefecture', 'municipality')),
    scope_code text,
    endpoint text NOT NULL
        CHECK (endpoint IN ('bridges', 'bridges/lastest')),
    started_at timestamptz NOT NULL,   -- BridgeBaseの取得日時。新旧の判断に使う
    finished_at timestamptz NOT NULL,
    reported_count integer NOT NULL,   -- 取得開始時の resultset.count
    fetched_count integer NOT NULL,
    distinct_shisetsu_id_count integer NOT NULL,
    is_complete boolean NOT NULL,      -- 正常な全件取得か
    raw_uri text NOT NULL,
    raw_sha256 char(64) NOT NULL,
    raw_bytes bigint NOT NULL,
    imported_at timestamptz,           -- 取り込みが完了した日時。未取込は NULL
    CHECK (
        (scope_type = 'nationwide' AND scope_code IS NULL)
        OR (scope_type = 'prefecture' AND scope_code ~ '^[0-9]{2}$')
        OR (scope_type = 'municipality' AND scope_code ~ '^[0-9]{6}$')
    ),
    CHECK (finished_at >= started_at),
    UNIQUE NULLS NOT DISTINCT (scope_type, scope_code, endpoint, started_at)
);

-- 論理的な橋梁（xROADの1レコード）。値は最後に観測した取得のもの
CREATE TABLE bridge (
    bridge_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    shisetsu_id text NOT NULL UNIQUE,
    name text,
    name_kana text,
    route_name text,
    built_year smallint,               -- kasetsu_nendo。空文字は NULL
    length_m numeric,
    width_m numeric,
    manager_code text,
    manager_kubun text,
    manager_name text,
    manager_office text,
    prefecture_code char(2) NOT NULL,
    prefecture_name text,
    municipality_code char(6),         -- 空のレコードがあるため NULL を許す
    municipality_name text,
    latitude double precision,         -- 取得した値のまま
    longitude double precision,
    geom geometry(Point, 4326),        -- 日本の範囲外の座標は NULL
    source_updated_at timestamptz,     -- koushin_nichiji。出典メタデータとして保持する
    first_observed_at timestamptz NOT NULL,
    last_observed_at timestamptz NOT NULL,
    last_observed_fetch_run_id bigint NOT NULL REFERENCES fetch_run,
    CHECK (first_observed_at <= last_observed_at)
);

CREATE INDEX bridge_geom_idx ON bridge USING gist (geom);
CREATE INDEX bridge_prefecture_code_idx ON bridge (prefecture_code);
CREATE INDEX bridge_municipality_code_idx ON bridge (municipality_code);
CREATE INDEX bridge_manager_code_idx ON bridge (manager_code);
CREATE INDEX bridge_name_trgm_idx ON bridge USING gin (name gin_trgm_ops);
CREATE INDEX bridge_route_name_trgm_idx ON bridge USING gin (route_name gin_trgm_ops);

-- 論理的な点検結果（橋梁・点検年度ごと）。値は同じ年度を最後に観測した取得のもの
CREATE TABLE inspection_result (
    bridge_id bigint NOT NULL REFERENCES bridge,
    inspection_year smallint NOT NULL CHECK (inspection_year > 0),
    -- tenken.nendo が0のとき、取得日時の属する年度を仮に入れたことを示す
    is_year_provisional boolean NOT NULL DEFAULT false,
    judgment_code text,                -- tenken.kiroku.hantei_kubun
    measure_status_code text,          -- tenken.syuzen.sochi_joukyou
    first_observed_at timestamptz NOT NULL,
    last_observed_at timestamptz NOT NULL,
    last_observed_fetch_run_id bigint NOT NULL REFERENCES fetch_run,
    PRIMARY KEY (bridge_id, inspection_year),
    CHECK (first_observed_at <= last_observed_at)
);

-- 橋梁ごとの最新の点検結果
-- 点検年度が実際の値の結果のうち、最も新しいもの。実際の値がない橋梁だけ、仮の年度の結果のうち最も新しいもの
CREATE VIEW bridge_latest_inspection AS
SELECT DISTINCT ON (bridge_id)
    bridge_id,
    inspection_year,
    is_year_provisional,
    judgment_code,
    measure_status_code
FROM inspection_result
ORDER BY bridge_id, is_year_provisional, inspection_year DESC;

-- 最新取得で未観測かどうか（docs/architecture/fetch-scope-and-observation.md の規則）
-- 橋梁を範囲に含む正常な全件取得のうち、最後に観測した取得より新しいものがあれば未観測とする
CREATE VIEW bridge_observation_status AS
SELECT
    b.bridge_id,
    EXISTS (
        SELECT 1
        FROM fetch_run r
        WHERE r.is_complete
            AND r.imported_at IS NOT NULL
            AND r.started_at > b.last_observed_at
            AND (
                r.scope_type = 'nationwide'
                OR (r.scope_type = 'prefecture' AND r.scope_code = b.prefecture_code)
                OR (r.scope_type = 'municipality' AND r.scope_code = b.municipality_code)
            )
    ) AS is_unobserved
FROM bridge b;
