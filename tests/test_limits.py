import asyncio
import unittest
from backend.limits import RequestBodyLimit

class LimitTest(unittest.TestCase):
    def test_chunked_body_is_bounded(self):
        sent=[]
        chunks=iter([{"type":"http.request","body":b"1234","more_body":True},{"type":"http.request","body":b"5678","more_body":False}])
        async def receive(): return next(chunks)
        async def send(msg):sent.append(msg)
        async def app(scope,receive,send):
            while (await receive()).get("more_body"):pass
            await send({"type":"http.response.start","status":200,"headers":[]})
        asyncio.run(RequestBodyLimit(app,6)({"type":"http","headers":[]},receive,send))
        self.assertEqual(sent[0]["status"],413)
