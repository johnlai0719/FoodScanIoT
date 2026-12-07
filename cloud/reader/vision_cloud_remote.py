"""Local Google Vision bridge, forwarding paired OCR and images over an SSH tunnel."""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import threading
import time
import uuid

from fastapi import FastAPI, Header, HTTPException
from google.auth.transport.requests import Request
from google.oauth2 import service_account
from pydantic import BaseModel, Field
import requests

try:
    from .request_limits import RequestLimits
except ImportError:
    from request_limits import RequestLimits

REMOTE = os.getenv("REMOTE_READER_URL", "http://127.0.0.1:18180").rstrip("/")
SECRET = os.getenv("API_SHARED_SECRET", "").strip()
CACHE = Path(os.getenv("VISION_OCR_CACHE", "output/vision-remote/ocr-cache"))
AUTH_LOCK = threading.Lock()
CREDENTIALS = None
app = FastAPI(title="FoodScan Vision / AIStack reader")
app.add_middleware(RequestLimits, max_bytes=32 * 1024**2, capacity=2)


class ReadRequest(BaseModel):
    label_images: list[str] = Field(min_length=1, max_length=8)
    barcode: str = "unknown"


def credentials():
    global CREDENTIALS
    if CREDENTIALS is None:
        CREDENTIALS = service_account.Credentials.from_service_account_file(
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"],
            scopes=["https://www.googleapis.com/auth/cloud-platform"])
    if not CREDENTIALS.valid:
        CREDENTIALS.refresh(Request())
    return CREDENTIALS.token


def extract_ocr(raw, digest):
    responses = raw.get("responses", [])
    if raw.get("error") or len(responses) != 1 or responses[0].get("error"):
        raise RuntimeError("Google Vision returned an error payload")
    annotation = responses[0].get("fullTextAnnotation", {})
    words = []
    for pi, page in enumerate(annotation.get("pages", [])):
        for bi, block in enumerate(page.get("blocks", [])):
            for qi, paragraph in enumerate(block.get("paragraphs", [])):
                for wi, word in enumerate(paragraph.get("words", [])):
                    symbols = word.get("symbols", [])
                    words.append({"page": pi, "block": bi, "paragraph": qi, "word": wi,
                                  "text": "".join(s.get("text", "") for s in symbols),
                                  "vertices": word.get("boundingBox", {}).get("vertices", []),
                                  "confidence": word.get("confidence"),
                                  "detected_break": symbols[-1].get("property", {}).get("detectedBreak") if symbols else None})
    return {"image_sha256": digest, "text": annotation.get("text", ""), "words": words,
            "pages": [{"width": p.get("width"), "height": p.get("height")}
                      for p in annotation.get("pages", [])]}


def vision(image):
    encoded = image.split(",", 1)[1] if image.startswith("data:") else image
    data = base64.b64decode(encoded, validate=True)
    if not data or len(data) > 15 * 1024**2:
        raise ValueError("Image must be between 1 byte and 15 MiB")
    digest = hashlib.sha256(data).hexdigest()
    path = CACHE / (digest + ".json")
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
        return extract_ocr(raw, digest), True
    with AUTH_LOCK:
        token = credentials()
    response = requests.post("https://vision.googleapis.com/v1/images:annotate",
        headers={"Authorization": "Bearer " + token},
        json={"requests": [{"image": {"content": encoded},
                             "features": [{"type": "DOCUMENT_TEXT_DETECTION"}]}]}, timeout=(10, 40))
    response.raise_for_status()
    raw = response.json()
    ocr = extract_ocr(raw, digest)
    CACHE.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    temporary.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)
    return ocr, False


@app.get("/health")
def health():
    try:
        response = requests.get(REMOTE + "/health", timeout=3)
        ready = response.status_code == 200
    except requests.RequestException:
        ready = False
    configured = bool(SECRET and os.getenv("GOOGLE_APPLICATION_CREDENTIALS"))
    if not ready or not configured:
        raise HTTPException(503, detail={"remote_ready": ready, "configured": configured})
    return {"status": "ok", "reader": "vision_remote_gemma4_v2", "remote_ready": ready,
            "auth": "enabled", "vision": "Google DOCUMENT_TEXT_DETECTION"}


@app.post("/read")
def read(req: ReadRequest, x_api_key: str = Header(default="")):
    if not SECRET:
        raise HTTPException(503, detail="Reader secret is not configured")
    if not hmac.compare_digest(x_api_key, SECRET):
        raise HTTPException(401, detail="bad api key")
    started = time.perf_counter()
    try:
        # Probe first so a broken tunnel does not trigger a paid OCR request.
        ready = requests.get(REMOTE + "/health", timeout=3)
        ready.raise_for_status()
        annotations, hits = [], []
        for image in req.label_images:
            annotation, hit = vision(image)
            annotations.append(annotation)
            hits.append(hit)
        vision_seconds = time.perf_counter() - started
        remote_started = time.perf_counter()
        response = requests.post(REMOTE + "/infer", json={
            "label_images": req.label_images, "ocr_results": annotations, "barcode": req.barcode},
            timeout=(5, 85))
        response.raise_for_status()
        result = response.json()
        result.setdefault("_meta", {}).update(vision_seconds=round(vision_seconds, 3),
            vision_cache_hits=hits, elapsed_s=round(time.perf_counter() - started, 3))
        meta = result["_meta"]
        stages = {"vision_ocr": round(vision_seconds, 3),
                  "remote_roundtrip": round(time.perf_counter() - remote_started, 3)}
        for name, value in (("yolo_crop", meta.get("crop_seconds")),
                            ("text", meta.get("text_usage", {}).get("elapsed_s")),
                            ("nutrition", meta.get("nutrition_usage", {}).get("elapsed_s"))):
            if isinstance(value, (int, float)):
                stages[name] = value
        # Cloud already forwards stage_secs as X-Timing-Cloud r_* segments.
        # The two model branches overlap, so their durations must not be added.
        meta["stage_secs"] = stages
        print("[reader_timing] " + json.dumps({"images": len(req.label_images),
            "ocr_chars": [len(item["text"]) for item in annotations], "vision_cache_hits": hits,
            "elapsed_s": meta["elapsed_s"], "stages": stages,
            "text_tokens": meta.get("text_usage", {}).get("completion_tokens"),
            "nutrition_tokens": meta.get("nutrition_usage", {}).get("completion_tokens"),
            "parallel": meta.get("parallel_branches"), "yolo_device": meta.get("yolo_device")}), flush=True)
        return result
    except ValueError as error:
        raise HTTPException(422, detail="Invalid image or provider JSON") from error
    except requests.RequestException as error:
        raise HTTPException(502, detail="OCR or remote reader request failed") from error
    except (RuntimeError, KeyError, OSError) as error:
        raise HTTPException(502, detail="OCR configuration or response failed") from error


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("READER_PORT", "8180")))
