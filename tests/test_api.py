import tempfile
import time
import unittest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from backend.main import create_app

class FakeTranscriber:
    def transcribe(self,owner,path):return "transcrição de teste"

class APITest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.app=create_app(data_dir=self.temp.name,mode="local",key=Fernet.generate_key())
        self.app.state.transcriber=FakeTranscriber()
        self.client=TestClient(self.app)
        self.client.__enter__()
        self.a={"x-voxa-test-user":"alice"}
        self.b={"x-voxa-test-user":"bob"}

    def tearDown(self):
        self.client.__exit__(None,None,None)
        self.temp.cleanup()

    def test_key_upload_listing_and_isolation(self):
        self.app.state.store.put_integration("local:alice",b"encrypted")
        result=self.client.post("/api/keys",json={"days":30},headers=self.a)
        self.assertEqual(result.status_code,200)
        key=result.json()["key"]
        self.assertNotIn(key,str(self.client.get("/api/keys",headers=self.a).json()))
        response=self.client.post("/api/external/recordings",headers={"x-voxa-key":key},
            data={"source":"api","delete_after_days":"30"},files={"file":("note.ogg",b"audio","audio/ogg")})
        self.assertEqual(response.status_code,202,response.text)
        ident=response.json()["id"]
        for _ in range(50):
            item=self.app.state.store.get_recording("local:alice",ident)
            if item["status"]=="done":break
            time.sleep(.01)
        self.assertEqual(item["transcript"],"transcrição de teste")
        self.assertEqual(len(self.client.get("/api/recordings",headers=self.a).json()),1)
        self.assertEqual(self.client.get("/api/recordings",headers=self.b).json(),[])
        self.assertEqual(self.client.get("/api/recordings/"+ident+"/audio",headers=self.b).status_code,404)
        self.assertEqual(self.client.delete("/api/keys/"+result.json()["id"],headers=self.a).status_code,200)
        self.assertEqual(self.client.post("/api/external/recordings",headers={"x-voxa-key":key},files={"file":("x",b"audio")}).status_code,401)

    def test_external_result_is_restricted_to_uploading_key(self):
        store=self.app.state.store
        store.put_integration("local:alice",b"encrypted")
        key_id,key=store.create_key("local:alice")
        _,other=store.create_key("local:alice")
        _,outsider=store.create_key("local:bob")
        headers={"x-voxa-key":key}
        response=self.client.post("/api/external/recordings",headers=headers,files={"file":("test.ogg",b"audio")})
        self.assertEqual(response.status_code,202)
        ident=response.json()["id"]; path="/api/external/recordings/"+ident
        for _ in range(50):
            result=self.client.get(path,headers=headers)
            if result.json()["status"]=="done":break
            time.sleep(.01)
        self.assertEqual(result.json()["transcript"],"transcrição de teste")
        self.assertEqual(set(result.json()),{"id","status","transcript","error"})
        for denied in (other,outsider):
            self.assertEqual(self.client.get(path,headers={"x-voxa-key":denied}).status_code,404)
        self.assertEqual(self.client.get(path).status_code,401)
        self.assertEqual(self.client.get("/api/external/recordings/does-not-exist",headers=headers).status_code,404)
        legacy=store.add_recording("local:alice","legacy","api")
        self.assertEqual(self.client.get("/api/external/recordings/"+legacy,headers=headers).status_code,404)
        store.revoke("local:alice",key_id)
        self.assertEqual(self.client.get(path,headers=headers).status_code,401)

    def test_csrf_and_validation(self):
        self.assertEqual(self.client.post("/api/keys",headers={**self.a,"origin":"https://evil.example"},json={}).status_code,403)
        self.assertEqual(self.client.post("/api/keys",headers=self.a,json={"days":0}).status_code,422)
        self.assertEqual(self.client.get("/api/recordings").status_code,401)
        self.assertEqual(self.client.post("/api/external/recordings",headers=self.a,files={"file":("x",b"audio")}).status_code,401)
    def test_oversized_content_length_rejected_before_parse(self):
        result=self.client.post("/api/external/recordings",headers={"content-length":str(300*1024*1024)})
        self.assertEqual(result.status_code,413)
