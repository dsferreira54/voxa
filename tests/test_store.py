import time
import unittest
from backend.store import Store

class TestStore(unittest.TestCase):
    def setUp(self):
        self.s = Store(":memory:")

    def test_key_lifecycle(self):
        ident, key = self.s.create_key("alice")
        self.assertEqual(self.s.authenticate(key), "alice")
        self.assertFalse(self.s.revoke("bob", ident))
        self.assertTrue(self.s.revoke("alice", ident))
        self.assertIsNone(self.s.authenticate(key))
        with self.s.connection() as db:
            self.assertNotIn(key, str([tuple(x) for x in db.execute("SELECT * FROM api_keys")]))

    def test_expiry_and_list_are_owner_scoped(self):
        with self.assertRaises(ValueError):
            self.s.create_key("alice", int(time.time()) - 1)
        ident, token = self.s.create_key("alice", int(time.time()) + 3600)
        self.assertEqual(self.s.list_keys("bob"), [])
        self.assertEqual(self.s.list_keys("alice")[0]["id"], ident)
        self.assertNotIn(token, str(self.s.list_keys("alice")))
        with self.s.connection() as db:
            db.execute("UPDATE api_keys SET expires=? WHERE id=?",(int(time.time())-1,ident))
        self.assertIsNone(self.s.authenticate(token))

    def test_recordings_are_isolated(self):
        ident = self.s.add_recording("alice", "sample.ogg", "upload")
        self.assertEqual(self.s.recordings("bob"), [])
        self.assertIsNone(self.s.get_recording("bob",ident))
        self.assertFalse(self.s.set_recording_result("bob",ident,"done","stolen"))
        self.assertTrue(self.s.set_recording_result("alice",ident,"done","hello"))
        self.assertEqual(self.s.recordings("alice")[0]["transcript"],"hello")
        with self.assertRaises(ValueError):
            self.s.add_recording("alice", "bad", "other")

    def test_integration_isolation(self):
        self.s.put_integration("alice",b"ciphertext")
        self.assertIsNone(self.s.get_integration("bob"))
        self.assertEqual(self.s.get_integration("alice"),b"ciphertext")
        self.s.delete_integration("bob")
        self.assertEqual(self.s.get_integration("alice"),b"ciphertext")
        self.s.delete_integration("alice")
        self.assertIsNone(self.s.get_integration("alice"))
    def test_expired_audio_retains_transcript(self):
        self.s.add_recording("alice","not-expired","api")
        ident=self.s.add_recording("alice","expired","api",int(time.time())+2)
        self.s.set_recording_result("alice",ident,"done","transcript")
        self.assertEqual(self.s.expired_audio(time.time()+3)[0]["id"],ident)
        self.s.mark_audio_deleted("alice",ident)
        self.assertEqual(self.s.expired_audio(time.time()+3),[])
        self.assertEqual(self.s.get_recording("alice",ident)["transcript"],"transcript")
