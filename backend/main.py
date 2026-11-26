"""Voxa API: per-user audio, integration and API key management."""
import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path
import jwt
from fastapi import FastAPI, Request, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from .limits import RequestBodyLimit
from .store import Store
from .chatgpt import ChatGPT, IntegrationError
from .transcription import Transcriber, TranscriptionError

MAX_UPLOAD = 256 * 1024 * 1024
MAX_DAYS = 3650

class KeyRequest(BaseModel):
    days: int | None = Field(default=None, ge=1, le=MAX_DAYS)

def create_app(data_dir=None, mode=None, key=None, issuer=None, audience="voxa", group="/cluster-admins"):
    mode = mode or os.environ.get("VOXA_AUTH_MODE","oidc")
    if mode not in ("local","oidc") or (os.environ.get("KUBERNETES_SERVICE_HOST") and mode != "oidc"):
        raise RuntimeError("Invalid authentication mode")
    issuer = issuer or os.environ.get("VOXA_OIDC_ISSUER")
    audience = os.environ.get("VOXA_OIDC_AUDIENCE",audience)
    group = os.environ.get("VOXA_OIDC_GROUP",group)
    if mode == "oidc" and (not issuer or not issuer.startswith("https://")):
        raise RuntimeError("HTTPS OIDC issuer required")
    data = Path(data_dir or os.environ.get("VOXA_DATA_DIR", ".local")).resolve()
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    audio_dir=data/"audio";audio_dir.mkdir(exist_ok=True,mode=0o700)
    encryption_key = key or os.environ.get("VOXA_ENCRYPTION_KEY")
    if not encryption_key:
        raise RuntimeError("VOXA_ENCRYPTION_KEY is required")
    store=Store(data/"voxa.sqlite3")
    chat=ChatGPT(store,encryption_key)
    transcriber=Transcriber(chat)
    jwks=jwt.PyJWKClient(issuer.rstrip("/")+"/protocol/openid-connect/certs",timeout=10) if issuer else None
    app=FastAPI(title="Voxa")
    app.add_middleware(RequestBodyLimit,max_bytes=MAX_UPLOAD+1024*1024)
    app.state.store=store;app.state.chat=chat;app.state.transcriber=transcriber
    worker_lock=threading.Lock()
    shutdown=threading.Event()
    work_available=threading.Event()

    def api_identity(request):
        raw=request.headers.get("x-voxa-key","")
        credential=store.authenticate_key(raw) if raw.startswith("vxa_") else None
        if not credential:raise HTTPException(401,"Chave inválida ou expirada.")
        return credential

    def identity(request, allow_key=False):
        authorization=request.headers.get("authorization","")
        raw=authorization[7:] if authorization.startswith("Bearer ") else ""
        if allow_key and raw.startswith("vxa_"):
            owner=store.authenticate(raw)
            if owner:return owner
            raise HTTPException(401,"Chave inválida ou expirada.")
        if mode=="local":
            local=request.headers.get("x-voxa-test-user","")
            if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}",local):
                raise HTTPException(401,"Informe um usuário de teste.")
            return "local:"+local
        if not raw:raise HTTPException(401,"Sessão necessária.")
        try:
            signing=jwks.get_signing_key_from_jwt(raw)
            claims=jwt.decode(raw,signing.key,algorithms=["RS256"],audience=audience,issuer=issuer,
                options={"require":["iss","sub","aud","exp","iat"]},leeway=15)
            if not isinstance(claims.get("sub"),str) or not claims["sub"] or claims.get("email_verified") is not True:
                raise jwt.InvalidTokenError()
            if not isinstance(claims.get("groups"),list) or group not in claims["groups"]:
                raise HTTPException(403,"Acesso não autorizado.")
            return issuer+"|"+claims["sub"]
        except jwt.PyJWKClientConnectionError:
            raise HTTPException(503,"Não foi possível validar a sessão.") from None
        except jwt.PyJWTError:
            raise HTTPException(401,"Sessão inválida.") from None

    @app.middleware("http")
    async def safety(request, call_next):
        if request.method not in ("GET","HEAD","OPTIONS"):
            origin=request.headers.get("origin")
            expected=os.environ.get("VOXA_PUBLIC_ORIGIN")
            if origin and (not expected or origin.rstrip("/") != expected.rstrip("/")):
                return __import__("fastapi").responses.JSONResponse({"detail":"Origem não autorizada."},status_code=403)
        response=await call_next(request)
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["Cache-Control"]="no-store"
        return response

    @app.get("/api/health")
    def health():return {"status":"ok"}

    @app.get("/api/me")
    def me(request:Request):return {"owner":identity(request),"connected":chat.connected(identity(request))}

    @app.post("/api/integration/start")
    def integration_start(request:Request):
        try:return chat.start(identity(request))
        except IntegrationError as exc:raise HTTPException(503,str(exc)) from None

    @app.post("/api/integration/poll")
    def integration_poll(request:Request):
        try:return {"connected":chat.poll(identity(request))}
        except IntegrationError as exc:raise HTTPException(400,str(exc)) from None

    @app.delete("/api/integration")
    def integration_delete(request:Request):
        chat.disconnect(identity(request));return {"ok":True}

    @app.get("/api/keys")
    def list_keys(request:Request):return store.list_keys(identity(request))

    @app.post("/api/keys")
    def create_key(request:Request,body:KeyRequest):
        expires=int(time.time())+body.days*86400 if body.days is not None else None
        ident,secret=store.create_key(identity(request),expires)
        return {"id":ident,"key":secret,"expires":expires}

    @app.delete("/api/keys/{ident}")
    def revoke_key(request:Request,ident:str):
        if not store.revoke(identity(request),ident):raise HTTPException(404,"Chave não encontrada.")
        return {"ok":True}

    @app.get("/api/recordings")
    def recordings(request:Request):return store.recordings(identity(request,True))

    def process(owner,ident,path):
        with worker_lock:
            if not store.set_recording_result(owner,ident,"processing"):return
            try:
                transcript=app.state.transcriber.transcribe(owner,path)
                store.set_recording_result(owner,ident,"done",transcript=transcript)
            except Exception:
                store.set_recording_result(owner,ident,"failed",error="Falha na transcrição. Tente novamente.")

    @app.get("/api/external/recordings/{ident}")
    def external_recording(request:Request,ident:str):
        credential=api_identity(request)
        record=store.get_external_recording(credential["owner"],credential["id"],ident)
        if not record:raise HTTPException(404,"Gravação não encontrada.")
        return record

    @app.post("/api/external/recordings",status_code=202)
    @app.post("/api/recordings",status_code=202)
    async def upload(request:Request, file:UploadFile=File(...), source:str=Form("upload"), delete_after_days:int|None=Form(None)):
        external=request.url.path == "/api/external/recordings"
        credential=api_identity(request) if external else None
        owner=credential["owner"] if external else identity(request)
        if external:source="api"
        if source not in ("recording","upload","api"):raise HTTPException(400,"Origem inválida.")
        if delete_after_days is not None and not 1 <= delete_after_days <= MAX_DAYS:
            raise HTTPException(400,"Prazo inválido.")
        if not chat.connected(owner):raise HTTPException(409,"Conecte sua conta ChatGPT primeiro.")
        # Name supplied by client is display-only; on-disk name is generated internally.
        name=Path(file.filename or "audio").name[:200]
        fd,tmp=tempfile.mkstemp(dir=audio_dir,prefix=".upload-")
        total=0
        try:
            with os.fdopen(fd,"wb") as out:
                while True:
                    block=await file.read(1024*1024)
                    if not block:break
                    total+=len(block)
                    if total>MAX_UPLOAD:raise HTTPException(413,"Áudio excede 256 MB.")
                    out.write(block)
            if not total:raise HTTPException(400,"Arquivo vazio.")
            expires=int(time.time())+delete_after_days*86400 if delete_after_days else None
            ident=store.add_recording(owner,name,source,expires,credential["id"] if credential else None)
            path=audio_dir/ident
            os.replace(tmp,path)
            work_available.set()
            return {"id":ident,"status":"queued"}
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
            await file.close()

    @app.get("/api/recordings/{ident}/audio")
    def audio(request:Request,ident:str):
        owner=identity(request,True);record=store.get_recording(owner,ident)
        if not record or record["audio_deleted"]:raise HTTPException(404,"Áudio não encontrado.")
        path=audio_dir/record["id"]
        if not path.is_file():raise HTTPException(404,"Áudio não encontrado.")
        return FileResponse(path,media_type="application/octet-stream",filename=record["filename"])

    @app.post("/api/recordings/{ident}/retry",status_code=202)
    def retry(request:Request,ident:str):
        owner=identity(request,True);record=store.get_recording(owner,ident)
        if not record:raise HTTPException(404,"Áudio não encontrado.")
        if record["status"] not in ("failed",):raise HTTPException(409,"Gravação não está em falha.")
        path=audio_dir/record["id"]
        if not path.is_file():raise HTTPException(404,"Áudio não encontrado.")
        store.set_recording_result(owner,ident,"queued")
        work_available.set()
        return {"id":ident,"status":"queued"}

    def maintenance():
        while not shutdown.is_set():
            with worker_lock:
                for record in store.expired_audio():
                    try:
                        (audio_dir/record["id"]).unlink(missing_ok=True)
                        store.mark_audio_deleted(record["owner"],record["id"])
                    except OSError:
                        # Retry on the next maintenance pass; never lose the database record.
                        pass
            shutdown.wait(60)

    def worker():
        while not shutdown.is_set():
            record=store.next_queued()
            if record is None:
                work_available.wait(5)
                work_available.clear()
                continue
            path=audio_dir/record["id"]
            if path.is_file():
                process(record["owner"],record["id"],path)
            else:
                store.set_recording_result(record["owner"],record["id"],"failed",error="Arquivo de áudio não encontrado.")

    @app.on_event("startup")
    def startup():
        store.recover_interrupted()
        threading.Thread(target=worker,daemon=True).start()
        threading.Thread(target=maintenance,daemon=True).start()

    @app.on_event("shutdown")
    def stop():
        shutdown.set()
        work_available.set()

    static_dir=Path(__file__).resolve().parent.parent/"dist"
    if static_dir.is_dir():
        app.mount("/", StaticFiles(directory=static_dir,html=True), name="frontend")

    return app
