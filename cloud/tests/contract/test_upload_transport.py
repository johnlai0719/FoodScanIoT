import base64
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI, Request, BackgroundTasks, Depends, Header, HTTPException
from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from upload_transport import normalize_upload


class UploadTransportTests(unittest.TestCase):
    def setUp(self):
        self.calls = 0
        app = FastAPI()
        def auth(x_api_key: str = Header(default='')):
            if x_api_key != 'test':
                raise HTTPException(401)
        @app.post('/api/analyze', dependencies=[Depends(auth)])
        @normalize_upload
        async def analyze(request: Request, background_tasks: BackgroundTasks):
            self.calls += 1
            # Both the map wrapper (json) and handler (body) see identical metadata.
            value = await request.json()
            self.assertEqual(json.loads(await request.body()), value)
            return {'data': value, 'map_header': request.headers.get('X-Map-Scan')}
        self.client = TestClient(app)
        self.headers = {'X-API-Key': 'test', 'X-Map-Scan': '1'}
        image = io.BytesIO()
        Image.new('RGB', (20, 30), 'red').save(image, format='JPEG')
        self.raw = image.getvalue()

    def post(self, metadata=None, files=None):
        return self.client.post('/api/analyze', headers=self.headers,
            data={'metadata': json.dumps(metadata or {'barcode': 'TEST'})},
            files=files or [('images', ('one.jpg', self.raw, 'image/jpeg'))])

    def test_exact_bytes_order_and_map_options_preserved(self):
        extra = self.raw + b'comment'
        meta = {'barcode': 'TEST', 'map_context': {'use_shared_cache': True, 'share_observation': False}}
        result = self.post(meta, [('images', ('a.jpg', self.raw)), ('images', ('b.jpg', extra))])
        self.assertEqual(result.status_code, 200)
        value = result.json()['data']
        self.assertEqual([base64.b64decode(x) for x in value.pop('label_images')], [self.raw, extra])
        self.assertEqual(value, meta)
        self.assertEqual(result.json()['map_header'], '1')

    def test_unauthorized_never_calls_handler(self):
        result = self.client.post('/api/analyze',files={'images':('image.jpg', self.raw)})
        self.assertEqual(result.status_code, 401)
        self.assertEqual(self.calls, 0)

    def test_json_interface_unchanged(self):
        body = {'barcode': 'TEST', 'label_images': [base64.b64encode(self.raw).decode()]}
        result = self.client.post('/api/analyze',json=body,headers=self.headers)
        self.assertEqual(result.json()['data'], body)

    def test_invalid_image_rejected_before_recognition(self):
        self.assertEqual(self.post(files=[('images', ('x.jpg', b'not an image'))]).status_code, 422)
        self.assertEqual(self.calls, 0)

    def test_conflicting_metadata_rejected(self):
        self.assertEqual(self.post({'label_images': ['another image']}).status_code, 422)
        self.assertEqual(self.calls, 0)

    def test_too_many_images_rejected(self):
        self.assertEqual(self.post(files=[('images', (f'{i}.jpg', self.raw)) for i in range(9)]).status_code, 400)
        self.assertEqual(self.calls, 0)

    def test_request_size_limit_includes_chunked_uploads(self):
        with patch('upload_transport.MAX_REQUEST_BYTES', 20):
            self.assertEqual(self.post().status_code, 413)
            boundary = b'boundary'
            body = b'--boundary\r\nContent-Disposition: form-data; name="metadata"\r\n\r\n{}\r\n--boundary--\r\n'
            r = self.client.post('/api/analyze',content=iter([body]),headers={**self.headers,'Content-Type':'multipart/form-data; boundary=boundary'})
            self.assertEqual(r.status_code, 413)
        self.assertEqual(self.calls, 0)


if __name__ == '__main__':
    unittest.main()
