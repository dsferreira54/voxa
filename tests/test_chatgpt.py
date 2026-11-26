import base64
import json
import time
import unittest
from cryptography.fernet import Fernet
from backend.chatgpt import ChatGPT, IntegrationError
from backend.store import Store

def token():
    body={"exp":int(time.time())+3600,"https://api.openai.com/auth":{"chatgpt_account_id":"account"}}
    data=base64.urlsafe_b64encode(json.dumps(body).encode()).decode().rstrip("=")
    return "x."+data+".x"

class Response:
    def __init__(self, value, status=200): self.value=value; self.status_code=status; self.ok=200<=status<300
    def json(self): return self.value

class FakeHttp:
    def post(self, url, **kw):
        if url.endswith("/usercode"): return Response({"device_auth_id":"id","user_code":"code","interval":5})
        if url.endswith("/deviceauth/token"): return Response({"authorization_code":"auth","code_verifier":"verifier"})
        return Response({"access_token":token(),"refresh_token":"sensitive"})

class ChatGPTTest(unittest.TestCase):
    def test_device_flow_encrypts_and_isolates(self):
        store=Store(":memory:")
        integration=ChatGPT(store,Fernet.generate_key(),FakeHttp())
        self.assertEqual(integration.start("alice")["user_code"],"code")
        self.assertTrue(integration.poll("alice"))
        self.assertEqual(integration.credentials("alice")[1],"account")
        self.assertNotIn(b"sensitive",store.get_integration("alice"))
        self.assertFalse(integration.connected("bob"))
        with self.assertRaises(IntegrationError): integration.credentials("bob")
        integration.disconnect("alice")
        self.assertFalse(integration.connected("alice"))
