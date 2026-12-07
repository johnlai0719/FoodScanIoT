"""Observe request-body waits without buffering images or logging request content."""
import json
import time


class RequestTimingMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope.get('path') not in {'/api/analyze', '/analyze', '/query'}:
            return await self.app(scope, receive, send)
        received_bytes = 0
        receive_ms = 0.0
        response_bytes = 0
        response_status = None
        timing_header = ''
        transport = next((v.decode('ascii', errors='replace').split(';', 1)[0] for k, v in scope.get('headers', []) if k.lower() == b'content-type'), '')
        request_id = next((v.decode('ascii', errors='replace')[:120] for k, v in scope.get('headers', []) if k.lower() == b'x-request-id'), '')

        async def measured_receive():
            nonlocal received_bytes, receive_ms
            started = time.perf_counter()
            message = await receive()
            if message['type'] == 'http.request':
                receive_ms += (time.perf_counter() - started) * 1000
                received_bytes += len(message.get('body', b''))
            return message

        async def measured_send(message):
            nonlocal response_bytes, response_status, timing_header
            if message['type'] == 'http.response.start':
                response_status = message['status']
                headers = list(message.get('headers', []))
                for i, (key, value) in enumerate(headers):
                    if key.lower() == b'x-timing-cloud':
                        timing_header = value.decode('ascii') + ';body_receive=%d' % round(receive_ms)
                        headers[i] = (key, timing_header.encode('ascii'))
                        break
                message = {**message, 'headers': headers}
            elif message['type'] == 'http.response.body':
                response_bytes += len(message.get('body', b''))
            await send(message)

        try:
            await self.app(scope, measured_receive, measured_send)
        finally:
            print('[cloud_timing] ' + json.dumps({
                'request_id': request_id, 'status': response_status,
                'body_receive_ms': round(receive_ms, 2), 'request_bytes': received_bytes,
                'response_bytes': response_bytes, 'timing': timing_header,
                'transport': transport,
            }), flush=True)
