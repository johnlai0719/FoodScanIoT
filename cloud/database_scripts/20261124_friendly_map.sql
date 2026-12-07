-- Additive migration. Products remain the canonical product entity.
CREATE TABLE IF NOT EXISTS map_stores (
    store_id UUID PRIMARY KEY,
    external_place_id TEXT UNIQUE,
    name VARCHAR(120) NOT NULL,
    latitude DOUBLE PRECISION NOT NULL CHECK (latitude BETWEEN -90 AND 90),
    longitude DOUBLE PRECISION NOT NULL CHECK (longitude BETWEEN -180 AND 180),
    address VARCHAR(300) NOT NULL DEFAULT '',
    source TEXT NOT NULL CHECK (source IN ('osm', 'community')),
    last_updated TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS map_stores_location ON map_stores(latitude, longitude);

CREATE TABLE IF NOT EXISTS shared_recognition_cache (
    barcode VARCHAR(50) PRIMARY KEY REFERENCES products(barcode) ON DELETE CASCADE,
    data_version TEXT NOT NULL,
    package_token TEXT NOT NULL,
    vision JSONB NOT NULL,
    thumbnail BYTEA,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS map_scan_events (
    event_id UUID PRIMARY KEY,
    store_id UUID NOT NULL REFERENCES map_stores(store_id) ON DELETE CASCADE,
    product_barcode VARCHAR(50) REFERENCES products(barcode) ON DELETE SET NULL,
    cache_hit BOOLEAN NOT NULL,
    recognition_success BOOLEAN NOT NULL,
    image_attempted BOOLEAN NOT NULL,
    quality_metrics JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    dedupe_key TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS map_scan_events_store ON map_scan_events(store_id, created_at);

-- Relations and statistics derive from events, avoiding duplicate count maintenance.
CREATE OR REPLACE VIEW map_product_store_relations AS
SELECT store_id, product_barcode, min(created_at) AS first_seen_at,
       max(created_at) AS last_seen_at, count(*) AS observation_count,
       count(DISTINCT (created_at AT TIME ZONE 'UTC')::date) AS observation_days
FROM map_scan_events
WHERE recognition_success AND product_barcode IS NOT NULL
GROUP BY store_id, product_barcode;

CREATE OR REPLACE VIEW map_store_statistics AS
SELECT store_id, count(*) AS total_valid_scans,
       count(*) FILTER (WHERE cache_hit) AS cache_hit_count,
       count(DISTINCT product_barcode) FILTER (WHERE recognition_success) AS unique_product_count,
       count(DISTINCT (created_at AT TIME ZONE 'UTC')::date) AS observation_days,
       count(*) FILTER (WHERE image_attempted) AS environment_samples,
       count(*) FILTER (WHERE image_attempted AND recognition_success) AS recognition_success_count,
       count(DISTINCT (created_at AT TIME ZONE 'UTC')::date)
           FILTER (WHERE image_attempted) AS environment_days,
       avg((quality_metrics->>'luminance_mean')::float) FILTER (WHERE image_attempted) AS luminance_mean,
       avg((quality_metrics->>'bright_pixel_fraction')::float) FILTER (WHERE image_attempted) AS bright_pixel_fraction,
       avg((quality_metrics->>'edge_variance')::float) FILTER (WHERE image_attempted) AS edge_variance,
       max(created_at) AS last_updated
FROM map_scan_events GROUP BY store_id;
