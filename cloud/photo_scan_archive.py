"""Persist a barcode-free scan and all of its submitted images in PostgreSQL."""

import base64
import hashlib
import json
from contextlib import closing
from uuid import uuid4


def save_photo_scan(connect, images, *, request_id, tester_id, vision_backend, recognized):
    photos = []
    for encoded in images:
        raw = base64.b64decode(encoded.split("base64,", 1)[-1], validate=True)
        if not raw:
            raise ValueError("Scan contains an empty image")
        photos.append((hashlib.sha256(raw).hexdigest(), raw))
    if not photos:
        raise ValueError("Scan contains no images")

    # Retrying the same request with the same ordered images retains the first
    # result. An independent scan without a request ID always gets a new ID.
    identity = json.dumps([request_id or uuid4().hex, tester_id, [sha for sha, _ in photos]])
    scan_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    payload = json.dumps(recognized, ensure_ascii=False, allow_nan=False)
    with closing(connect()) as db, db, db.cursor() as cursor:
        cursor.execute(
            """INSERT INTO photo_scan_archive
                   (scan_id, request_id, tester_id, vision_backend, recognized)
               VALUES (%s, %s, %s, %s, %s::jsonb)
               ON CONFLICT (scan_id) DO NOTHING
               RETURNING scan_id""",
            (scan_id, request_id or None, tester_id, vision_backend, payload),
        )
        if cursor.fetchone():
            cursor.executemany(
                """INSERT INTO photo_scan_archive_images
                       (scan_id, image_index, sha256, image_bytes)
                   VALUES (%s, %s, %s, %s)""",
                [(scan_id, index, sha, raw) for index, (sha, raw) in enumerate(photos)],
            )
    return scan_id
