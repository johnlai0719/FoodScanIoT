"""Accept binary uploads at the authenticated boundary, reusing recognition unchanged."""
import base64
from functools import wraps
import io
import json
import time

from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request

MAX_IMAGE_BYTES = 15 * 1024**2
MAX_IMAGES_BYTES = 20 * 1024**2
MAX_REQUEST_BYTES = MAX_IMAGES_BYTES + 128 * 1024


def normalize_upload(handler):
    @wraps(handler)
    async def wrapped(request, background_tasks):
        content_type = request.headers.get('content-type', '').split(';', 1)[0].lower().strip()
        if content_type != 'multipart/form-data':
            return await handler(request, background_tasks)
        length = request.headers.get('content-length')
        if length is not None:
            try:
                size = int(length)
            except ValueError as error:
                raise HTTPException(400, '請求長度不正確。') from error
            if size < 0 or size > MAX_REQUEST_BYTES:
                raise HTTPException(413, '上傳圖片總大小超過限制。')
        received = 0
        overflow = False

        async def limited_receive():
            nonlocal received, overflow
            message = await request.receive()
            if message['type'] == 'http.request':
                received += len(message.get('body', b''))
                if received > MAX_REQUEST_BYTES:
                    overflow = True
                    # Starlette closes partially spooled files on parser exceptions.
                    raise MultiPartException('Upload exceeds request limit')
            return message

        parser_request = Request(request.scope, limited_receive)
        try:
            async with parser_request.form(max_files=8, max_fields=1, max_part_size=64 * 1024) as form:
                started = time.perf_counter()
                metadata = form.get('metadata', '{}')
                if not isinstance(metadata, str):
                    raise HTTPException(422, '圖片請求的 metadata 必須是 JSON。')
                try:
                    data = json.loads(metadata)
                except ValueError as error:
                    raise HTTPException(422, '圖片請求的 metadata 格式不正確。') from error
                if not isinstance(data, dict) or 'label_images' in data:
                    raise HTTPException(422, '圖片與 metadata 必須分開傳送。')
                encoded = []
                total = 0
                for key, value in form.multi_items():
                    if key == 'metadata':
                        continue
                    if key != 'images' or not isinstance(value, UploadFile):
                        raise HTTPException(422, '請使用 images 欄位上傳圖片。')
                    raw = await value.read(MAX_IMAGE_BYTES + 1)
                    total += len(raw)
                    if len(raw) > MAX_IMAGE_BYTES or total > MAX_IMAGES_BYTES:
                        raise HTTPException(413, '上傳圖片大小超過限制。')
                    try:
                        with Image.open(io.BytesIO(raw)) as image:
                            if image.format not in {'JPEG', 'PNG', 'WEBP'} or image.width * image.height > 40_000_000:
                                raise ValueError('Unsupported image')
                    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as error:
                        raise HTTPException(422, '請上傳 JPEG、PNG 或 WebP 圖片。') from error
                    encoded.append(base64.b64encode(raw).decode('ascii'))
                if not encoded:
                    raise HTTPException(422, '至少需要一張圖片。')
                data['label_images'] = encoded
                body = json.dumps(data, ensure_ascii=False).encode('utf-8')
                sw = getattr(request.state, 'sw', None)
                if sw is not None:
                    sw._record('upload_normalize', (time.perf_counter() - started) * 1000)
        except StarletteHTTPException as error:
            if overflow:
                raise HTTPException(413, '上傳圖片總大小超過限制。') from error
            raise
        headers = [(key, value) for key, value in request.scope['headers']
                   if key.lower() not in {b'content-type', b'content-length', b'transfer-encoding'}]
        headers.extend([(b'content-type', b'application/json'), (b'content-length', str(len(body)).encode('ascii'))])
        delivered = False

        async def receive_json():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {'type': 'http.request', 'body': body, 'more_body': False}
            return {'type': 'http.disconnect'}

        normalized = Request({**request.scope, 'headers': headers}, receive_json)
        return await handler(normalized, background_tasks)
    return wrapped
