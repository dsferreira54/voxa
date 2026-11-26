"""Persistent, owner-scoped state for Voxa.

Each operation owns its SQLite connection. Secrets used for integrations must be
encrypted by the caller before entering this store.
"""
import hashlib
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager

class Store:
    def __init__(self, path):
        self.path = str(path)
        # A shared in-memory database needs an anchor connection.
        self._memory = self.path == ":memory:"
        if self._memory:
            self.path = "file:voxa-" + uuid.uuid4().hex + "?mode=memory&cache=shared"
            self._anchor = self._connect()
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS api_keys (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, digest TEXT UNIQUE NOT NULL,
                    expires INTEGER, revoked INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS recordings (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, filename TEXT NOT NULL,
                    source TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER,
                    status TEXT NOT NULL, transcript TEXT, error TEXT
                );
                CREATE INDEX IF NOT EXISTS recordings_owner_created ON recordings(owner, created DESC);
                CREATE INDEX IF NOT EXISTS recordings_expiry ON recordings(expires);
                CREATE TABLE IF NOT EXISTS integrations (
                    owner TEXT PRIMARY KEY, encrypted_tokens BLOB NOT NULL
                );
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(recordings)")}
            if "audio_deleted" not in columns:
                db.execute("ALTER TABLE recordings ADD COLUMN audio_deleted INTEGER NOT NULL DEFAULT 0")
            if "api_key_id" not in columns:
                db.execute("ALTER TABLE recordings ADD COLUMN api_key_id TEXT")

    def _connect(self):
        db = sqlite3.connect(self.path, uri=self._memory, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=30000")
        return db

    @contextmanager
    def connection(self):
        db = self._connect()
        try:
            with db:
                yield db
        finally:
            db.close()

    def create_key(self, owner, expires=None):
        if expires is not None and expires <= time.time():
            raise ValueError("expiry must be in the future")
        raw = "vxa_" + secrets.token_urlsafe(32)
        ident = str(uuid.uuid4())
        digest = hashlib.sha256(raw.encode()).hexdigest()
        with self.connection() as db:
            db.execute("INSERT INTO api_keys(id,owner,digest,expires) VALUES(?,?,?,?)", (ident,owner,digest,expires))
        return ident, raw

    def authenticate_key(self, raw):
        digest = hashlib.sha256(raw.encode()).hexdigest()
        with self.connection() as db:
            row = db.execute("SELECT id,owner FROM api_keys WHERE digest=? AND revoked=0 AND (expires IS NULL OR expires>?)", (digest,time.time())).fetchone()
            return dict(row) if row else None

    def authenticate(self, raw):
        key = self.authenticate_key(raw)
        return key["owner"] if key else None

    def revoke(self, owner, ident):
        with self.connection() as db:
            return db.execute("UPDATE api_keys SET revoked=1 WHERE owner=? AND id=?", (owner,ident)).rowcount == 1

    def list_keys(self, owner):
        with self.connection() as db:
            rows = db.execute("SELECT id,expires,revoked FROM api_keys WHERE owner=? ORDER BY rowid DESC",(owner,)).fetchall()
            return [dict(row) for row in rows]

    def add_recording(self, owner, filename, source, expires=None, api_key_id=None):
        if source not in ("recording", "upload", "api"):
            raise ValueError("invalid source")
        if expires is not None and expires <= time.time():
            raise ValueError("expiry must be in the future")
        ident = str(uuid.uuid4())
        with self.connection() as db:
            db.execute("INSERT INTO recordings(id,owner,filename,source,created,expires,status,api_key_id) VALUES(?,?,?,?,?,?,?,?)",
                       (ident,owner,filename,source,int(time.time()),expires,"queued",api_key_id))
        return ident

    def recordings(self, owner):
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,filename,source,created,expires,status,transcript,error,audio_deleted FROM recordings WHERE owner=? ORDER BY created DESC", (owner,)).fetchall()]

    def get_external_recording(self, owner, api_key_id, ident):
        with self.connection() as db:
            row = db.execute("SELECT id,status,transcript,error FROM recordings WHERE owner=? AND api_key_id=? AND id=?", (owner,api_key_id,ident)).fetchone()
            return dict(row) if row else None

    def set_recording_result(self, owner, ident, status, transcript=None, error=None):
        if status not in ("queued","processing","done","failed"):
            raise ValueError("invalid status")
        with self.connection() as db:
            return db.execute("UPDATE recordings SET status=?,transcript=?,error=? WHERE owner=? AND id=?",
                              (status,transcript,error,owner,ident)).rowcount == 1

    def get_recording(self, owner, ident):
        with self.connection() as db:
            row = db.execute("SELECT * FROM recordings WHERE owner=? AND id=?", (owner,ident)).fetchone()
            return dict(row) if row else None

    def put_integration(self, owner, ciphertext):
        with self.connection() as db:
            db.execute("INSERT INTO integrations(owner,encrypted_tokens) VALUES(?,?) ON CONFLICT(owner) DO UPDATE SET encrypted_tokens=excluded.encrypted_tokens",(owner,ciphertext))

    def get_integration(self, owner):
        with self.connection() as db:
            row=db.execute("SELECT encrypted_tokens FROM integrations WHERE owner=?",(owner,)).fetchone()
            return row["encrypted_tokens"] if row else None

    def delete_integration(self, owner):
        with self.connection() as db:
            db.execute("DELETE FROM integrations WHERE owner=?",(owner,))

    def pending_recordings(self):
        with self.connection() as db:
            return [dict(row) for row in db.execute("SELECT id,owner FROM recordings WHERE status IN ('queued','processing')").fetchall()]

    def expired_audio(self, now=None):
        with self.connection() as db:
            return [dict(row) for row in db.execute("SELECT id,owner FROM recordings WHERE expires IS NOT NULL AND expires<=? AND audio_deleted=0 AND status NOT IN ('queued','processing')", (now or time.time(),)).fetchall()]

    def mark_audio_deleted(self, owner, ident):
        with self.connection() as db:
            return db.execute("UPDATE recordings SET audio_deleted=1 WHERE owner=? AND id=?", (owner,ident)).rowcount == 1

    def recover_interrupted(self):
        with self.connection() as db:
            db.execute("UPDATE recordings SET status='queued' WHERE status='processing'")

    def next_queued(self):
        with self.connection() as db:
            row=db.execute("SELECT id,owner FROM recordings WHERE status='queued' ORDER BY rowid LIMIT 1").fetchone()
            return dict(row) if row else None
