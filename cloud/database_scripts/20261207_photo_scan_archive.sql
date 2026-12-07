CREATE TABLE IF NOT EXISTS photo_scan_archive (
    scan_id CHAR(64) PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    request_id VARCHAR(64),
    tester_id VARCHAR(64),
    vision_backend VARCHAR(32) NOT NULL,
    recognized JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS photo_scan_archive_images (
    scan_id CHAR(64) NOT NULL REFERENCES photo_scan_archive(scan_id) ON DELETE CASCADE,
    image_index INTEGER NOT NULL CHECK (image_index >= 0),
    sha256 CHAR(64) NOT NULL,
    image_bytes BYTEA NOT NULL CHECK (octet_length(image_bytes) > 0),
    PRIMARY KEY (scan_id, image_index)
);

CREATE INDEX IF NOT EXISTS photo_scan_archive_images_sha256_idx
    ON photo_scan_archive_images (sha256);
