import asyncio
import contextlib
import io
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from request_timing import RequestTimingMiddleware


class RequestTimingTests(unittest.TestCase):
    def test_body_wait_and_counts_without_body_logging(self):
        async def scenario():
            chunks=iter([{'type':'http.request','body':b'secret-image','more_body':False}])
            async def receive():
                await asyncio.sleep(.01)
                return next(chunks)
            sent=[]
            async def send(message):sent.append(message)
            async def app(scope,receive,send):
                await receive()
                await send({'type':'http.response.start','status':200,'headers':[(b'x-timing-cloud',b'matching=2;total=15')]})
                await send({'type':'http.response.body','body':b'{}'})
            with contextlib.redirect_stdout(io.StringIO()) as log:
                await RequestTimingMiddleware(app)({'type':'http','path':'/api/analyze','headers':[(b'x-request-id',b'test')]},receive,send)
            record=json.loads(log.getvalue().split('[cloud_timing] ')[1])
            self.assertGreaterEqual(record['body_receive_ms'],8)
            self.assertEqual(record['request_bytes'],12)
            self.assertEqual(record['response_bytes'],2)
            self.assertNotIn('secret-image',log.getvalue())
            self.assertIn(b'body_receive=',sent[0]['headers'][0][1])
            self.assertIn(b'matching=2',sent[0]['headers'][0][1])
        asyncio.run(scenario())


if __name__=='__main__':unittest.main()
