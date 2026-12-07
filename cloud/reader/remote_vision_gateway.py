"""Parallel OCR-text and nutrition gateway for AIStack's resident vLLM."""

import ast
import base64
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import io
import json
import os
from pathlib import Path
import threading
import time

import cv2
import numpy as np
from PIL import Image, ImageOps
from pydantic import BaseModel, Field, FiniteFloat, ValidationError
import requests
from ultralytics import YOLO
import torch


ROOT = Path(os.getenv("FOODSCAN_REMOTE_ROOT", "/mnt/data/foodscaniot"))
VLLM_URL = os.getenv("FOODSCAN_VLLM_URL", "http://127.0.0.1:8000").rstrip("/")
WEIGHTS = ROOT / "tfda-pilot/full/runs_yolo/yolo_obb_2cls/weights/best.pt"


class TextLabel(BaseModel):
    is_food_label: bool
    name: str | None = None
    manufacturer: str | None = None
    ingredients_raw: str | None = None
    ingredients_list: list[str] = Field(default_factory=list)
    allergy_warning: str | None = None


class ListTextLabel(BaseModel):
    model_config = {"extra": "forbid"}
    is_food_label: bool
    name: str | None = None
    manufacturer: str | None = None
    ingredients_list: list[str]
    allergy_warning: str | None = None


def list_only_prompt(prompt):
    lines = prompt.splitlines()
    lines = [line for line in lines if not line.startswith("ingredients_raw ")]
    return "\n".join(lines) + "\n" + (
        "ingredients_list 按包裝成分順序列成字串陣列，保留完整成分名稱、括號和括號內複方配方，"
        "括號內整團保留，不要把營養表、產品宣傳或『不添加』內容列成成分。\n"
        "成分斷行可以整理；只有原文字形與上下文明確支持才修正明顯 OCR 錯字，不得縮短化學名稱或改成泛稱。\n"
        "JSON 只包含 is_food_label、name、manufacturer、ingredients_list、allergy_warning 五個欄位。"
        "成分只輸出 ingredients_list，不輸出 ingredients_raw，不重複輸出整段成分。\n")


def normalize_list_label(value):
    label = ListTextLabel.model_validate(value).model_dump()
    # Compatibility text assembled from list items; never claim verbatim transcription.
    label["ingredients_raw"] = "、".join(label["ingredients_list"]) or None
    return label


class Nutrition(BaseModel):
    calories: FiniteFloat | None = Field(default=None, ge=0)
    protein: FiniteFloat | None = Field(default=None, ge=0)
    fat: FiniteFloat | None = Field(default=None, ge=0)
    saturated_fat: FiniteFloat | None = Field(default=None, ge=0)
    trans_fat: FiniteFloat | None = Field(default=None, ge=0)
    carbohydrates: FiniteFloat | None = Field(default=None, ge=0)
    sugar: FiniteFloat | None = Field(default=None, ge=0)
    fiber: FiniteFloat | None = Field(default=None, ge=0)
    sodium: FiniteFloat | None = Field(default=None, ge=0)


class NutritionLabel(BaseModel):
    nutrition: Nutrition = Field(default_factory=Nutrition)
    nutrition_per_serving: Nutrition = Field(default_factory=Nutrition)


def load_prompts():
    tree = ast.parse((ROOT / "archive/eval_stage2_vllm.py").read_text(encoding="utf-8"))
    prompts = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in {"TEXT_PROMPT_PREFIX", "NUT_PROMPT"}:
                    prompts[target.id] = ast.literal_eval(node.value)
    return prompts["TEXT_PROMPT_PREFIX"], prompts["NUT_PROMPT"]


def resize_image(image):
    image = image.convert("RGB")
    image.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
    return image


def deskew_crop(image, points):
    # Same corner ordering, padding and perspective transform as eval_stage2_vllm.py.
    points = np.asarray(points, dtype=np.float32)
    sums = points.sum(axis=1)
    differences = np.diff(points, axis=1).ravel()
    rectangle = np.array([points[np.argmin(sums)], points[np.argmin(differences)],
                          points[np.argmax(sums)], points[np.argmax(differences)]], dtype=np.float32)
    center = rectangle.mean(axis=0)
    rectangle = center + (rectangle - center) * 1.12
    width = max(int(round(max(np.linalg.norm(rectangle[1] - rectangle[0]),
                              np.linalg.norm(rectangle[2] - rectangle[3])))), 1)
    height = max(int(round(max(np.linalg.norm(rectangle[3] - rectangle[0]),
                               np.linalg.norm(rectangle[2] - rectangle[1])))), 1)
    if width < 12 or height < 12:
        return None
    destination = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], dtype=np.float32)
    transform = cv2.getPerspectiveTransform(rectangle, destination)
    pixels = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)
    crop = cv2.warpPerspective(pixels, transform, (width, height), flags=cv2.INTER_CUBIC,
                              borderMode=cv2.BORDER_REPLICATE)
    return resize_image(Image.fromarray(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)))


def decode_image(value):
    value = value.split(",", 1)[1] if value.startswith("data:") else value
    raw = base64.b64decode(value, validate=True)
    if len(raw) > 15 * 1024 * 1024:
        raise ValueError("Image exceeds 15 MiB")
    with Image.open(io.BytesIO(raw)) as image:
        if image.width * image.height > 40_000_000:
            raise ValueError("Image exceeds 40 million pixels")
        image = ImageOps.exif_transpose(image).convert("RGB")
    return image, hashlib.sha256(raw).hexdigest()


def image_content(image):
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=95)
    return {"type": "image_url", "image_url": {
        "url": "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")}}


class Reader:
    def __init__(self):
        self.text_prompt, self.nutrition_prompt = load_prompts()
        self.ingredients_mode = os.getenv("REMOTE_INGREDIENTS_MODE", "list_only")
        if self.ingredients_mode not in {"list_only", "raw_and_list"}:
            raise ValueError("Invalid REMOTE_INGREDIENTS_MODE")
        if self.ingredients_mode == "list_only":
            self.text_prompt = list_only_prompt(self.text_prompt)
        self.device = os.getenv("REMOTE_YOLO_DEVICE", "0")
        if self.device == "cpu":
            torch.set_num_threads(int(os.getenv("REMOTE_YOLO_CPU_THREADS", "4")))
        self.detector = YOLO(str(WEIGHTS))
        self.detector.to("cpu" if self.device == "cpu" else "cuda:" + self.device)
        self.detector_lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(2)
        # Initialization and kernel warmup stay outside measured scan requests.
        self.detector.predict(Image.new("RGB", (1024, 1024)), imgsz=1024,
                              conf=0.25, device=self.device, verbose=False)
        self.parallel = os.getenv("REMOTE_PARALLEL_BRANCHES", "1") != "0"

    def model_name(self):
        response = requests.get(VLLM_URL + "/v1/models", timeout=3)
        response.raise_for_status()
        return response.json()["data"][0]["id"]

    def generate(self, content, max_tokens):
        started = time.perf_counter()
        response = requests.post(VLLM_URL + "/v1/chat/completions", json={
            "model": self.model_name(), "temperature": 0, "max_tokens": max_tokens,
            "repetition_penalty": 1.08,
            "messages": [{"role": "user", "content": content}],
        }, timeout=(5, 90))
        response.raise_for_status()
        result = response.json()
        choice = result["choices"][0]
        if choice["finish_reason"] != "stop":
            raise RuntimeError("vLLM output did not complete")
        text = choice["message"]["content"] or ""
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end < start:
            raise RuntimeError("vLLM did not return JSON")
        usage = result.get("usage", {})
        usage["elapsed_s"] = round(time.perf_counter() - started, 3)
        return json.loads(text[start:end + 1]), usage

    def read_nutrition(self, decoded):
        crops = []
        crop_started = time.perf_counter()
        for image, _ in decoded:
            with self.detector_lock:
                detection = self.detector.predict(image, imgsz=1024, conf=0.25, device=self.device, verbose=False)[0]
            if detection.obb is not None:
                boxes = sorted(zip(detection.obb.cls.cpu().numpy(), detection.obb.conf.cpu().numpy(),
                                   detection.obb.xyxyxyxy.cpu().numpy()), key=lambda item: -item[1])
                for category, confidence, points in boxes:
                    if int(category) == 0 and confidence >= 0.30:
                        crop = deskew_crop(image, points)
                        if crop is not None:
                            crops.append(crop)
        crop_seconds = time.perf_counter() - crop_started
        selected = crops[:2] or [resize_image(image.copy()) for image, _ in decoded[:2]]
        content = [image_content(image) for image in selected] + [{"type": "text", "text": self.nutrition_prompt}]
        values, usage = self.generate(content, 512)
        return NutritionLabel.model_validate(values), usage, len(crops), crop_seconds

    def normalize_label(self, value):
        if self.ingredients_mode == "list_only":
            return normalize_list_label(value)
        return TextLabel.model_validate(value).model_dump()

    def read(self, request):
        if not isinstance(request, dict):
            raise ValueError("Request must be an object")
        images = request.get("label_images")
        ocr = request.get("ocr_results")
        if not isinstance(images, list) or not 1 <= len(images) <= 8 or not isinstance(ocr, list) or len(ocr) != len(images):
            raise ValueError("Provide 1–8 paired label_images and ocr_results")
        if any(not isinstance(value, str) for value in images) or any(not isinstance(value, dict) for value in ocr):
            raise ValueError("Invalid image or OCR entry")
        decoded = [decode_image(value) for value in images]
        for (_, digest), annotation in zip(decoded, ocr):
            if annotation.get("image_sha256") != digest or not isinstance(annotation.get("text"), str):
                raise ValueError("OCR and image association differs")
        started = time.perf_counter()
        text = "\n".join(annotation["text"] for annotation in ocr)
        text_content = self.text_prompt + json.dumps({"ocr_text": text}, ensure_ascii=False)
        nutrition_usage = {}
        nutrition = NutritionLabel()
        crop_count, crop_seconds = 0, 0
        if self.parallel:
            # Await both branches before releasing admission, including failure paths.
            # For non-food scans the speculative nutrition output is discarded.
            with ThreadPoolExecutor(max_workers=2) as pool:
                nutrition_future = pool.submit(self.read_nutrition, decoded)
                label, text_usage = self.generate(text_content, 1536)
                label = self.normalize_label(label)
                if label["is_food_label"]:
                    nutrition, nutrition_usage, crop_count, crop_seconds = nutrition_future.result()
        else:
            label, text_usage = self.generate(text_content, 1536)
            label = self.normalize_label(label)
            if label["is_food_label"]:
                nutrition, nutrition_usage, crop_count, crop_seconds = self.read_nutrition(decoded)
        return {**label, **nutrition.model_dump(), "brand": None, "serving_size": None,
                "serving_unit": None, "servings_per_container": None, "certification_marks": [],
                "reject_reason": None if label["is_food_label"] else "Not a readable food label",
                "_meta": {"reader": "vision_remote_gemma4_v2", "model": self.model_name(),
                          "image_sha256": [digest for _, digest in decoded],
                          "ocr_words": [len(annotation.get("words", [])) for annotation in ocr],
                          "nutrition_crops": crop_count, "nutrition_image_mode": "crop" if crop_count else "full_image",
                          "parallel_branches": self.parallel, "yolo_device": self.device,
                          "ingredients_mode": self.ingredients_mode,
                          "ingredients_raw_is_reconstructed": self.ingredients_mode == "list_only" and label["ingredients_raw"] is not None,
                          "crop_seconds": round(crop_seconds, 3),
                          "remote_seconds": round(time.perf_counter() - started, 3),
                          "text_usage": text_usage, "nutrition_usage": nutrition_usage}}


def main():
    reader = Reader()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body):
            data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path != "/health":
                self.reply(404, {"detail": "Not found"})
                return
            try:
                self.reply(200, {"status": "ready", "reader": "vision_remote_gemma4_v2", "model": reader.model_name(),
                                 "yolo_device": reader.device, "parallel_branches": reader.parallel,
                                 "ingredients_mode": reader.ingredients_mode})
            except requests.RequestException:
                self.reply(503, {"status": "waiting_for_vllm"})

        def do_POST(self):
            if self.path != "/infer":
                self.reply(404, {"detail": "Not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.reply(400, {"detail": "Invalid Content-Length"})
                return
            if not 0 < length <= 80 * 1024 * 1024:
                self.reply(413, {"detail": "Invalid request size"})
                return
            if not reader.slots.acquire(blocking=False):
                self.reply(429, {"detail": "Reader busy"})
                return
            try:
                self.reply(200, reader.read(json.loads(self.rfile.read(length))))
            except (ValueError, ValidationError) as error:
                self.reply(422, {"detail": type(error).__name__})
            except (requests.RequestException, RuntimeError, KeyError, TypeError) as error:
                self.reply(502, {"detail": type(error).__name__})
            finally:
                reader.slots.release()

    ThreadingHTTPServer(("127.0.0.1", int(os.getenv("REMOTE_READER_PORT", "18580"))), Handler).serve_forever()


if __name__ == "__main__":
    main()
