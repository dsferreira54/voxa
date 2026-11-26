"""Enforce request limits before multipart bodies reach Starlette's parser."""
from starlette.responses import JSONResponse

class BodyTooLarge(Exception):
    pass

class RequestBodyLimit:
    def __init__(self, app, max_bytes):
        self.app=app
        self.max_bytes=max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope,receive,send)
        headers=dict(scope.get("headers",[]))
        try:
            length=int(headers.get(b"content-length",b"0"))
            if length < 0 or length > self.max_bytes:
                return await JSONResponse({"detail":"Requisição excede o limite."},status_code=413)(scope,receive,send)
        except ValueError:
            return await JSONResponse({"detail":"Tamanho inválido."},status_code=400)(scope,receive,send)
        total=0
        started=False
        async def limited_receive():
            nonlocal total
            message=await receive()
            if message["type"]=="http.request":
                total+=len(message.get("body",b""))
                if total>self.max_bytes:raise BodyTooLarge()
            return message
        async def capture_send(message):
            nonlocal started
            if message["type"]=="http.response.start":started=True
            await send(message)
        try:
            await self.app(scope,limited_receive,capture_send)
        except BodyTooLarge:
            if not started:
                await JSONResponse({"detail":"Requisição excede o limite."},status_code=413)(scope,receive,send)
