import tempfile
import unittest
from pathlib import Path
from backend.transcription import Transcriber, TranscriptionError

class Auth:
    def __init__(self): self.flags=[]
    def credentials(self,owner,force_refresh=False):
        self.flags.append(force_refresh)
        return ("token","account")
class Response:
    def __init__(self,status,text="hello"):
        self.status_code=status
        self.ok=status==200
        self.text=text
    def json(self): return {"text":self.text}
class Http:
    def __init__(self,results):self.results=iter(results)
    def post(self,*args,**kwargs):return next(self.results)

class TranscriptionTest(unittest.TestCase):
    def test_refresh_on_401(self):
        auth=Auth()
        service=Transcriber(auth,Http([Response(401),Response(200)]))
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"audio.m4a";p.write_bytes(b"test")
            self.assertEqual(service._send("alice",p),"hello")
        self.assertEqual(auth.flags,[False,True])
    def test_rejected_response_is_safe(self):
        service=Transcriber(Auth(),Http([Response(500)]))
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"audio.m4a";p.write_bytes(b"test")
            with self.assertRaises(TranscriptionError):service._send("alice",p)
