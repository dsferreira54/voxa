"""Unofficial ChatGPT device flow, modeled after Quadern.

The endpoint is private and may stop working. Never log responses or token values.
"""
import base64
import json
import threading
import time
import requests
from cryptography.fernet import Fernet, InvalidToken

ISSUER = "https://auth.openai.com"
CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"

class IntegrationError(Exception):
    pass

def claims(token):
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (ValueError, IndexError, TypeError):
        return {}

def account_id(tokens):
    for name in ("id_token", "access_token"):
        data = claims(tokens.get(name, ""))
        auth = data.get("https://api.openai.com/auth")
        if isinstance(auth, dict) and auth.get("chatgpt_account_id"):
            return auth["chatgpt_account_id"]
        if data.get("https://api.openai.com/auth.chatgpt_account_id"):
            return data["https://api.openai.com/auth.chatgpt_account_id"]
    return None

class ChatGPT:
    def __init__(self, store, encryption_key, http=None):
        self.store = store
        self.cipher = Fernet(encryption_key)
        self.http = http or requests.Session()
        self.lock = threading.RLock()
        self.pending = {}

    def _post(self, url, **kwargs):
        try:
            return self.http.post(url, timeout=30, **kwargs)
        except requests.RequestException as exc:
            raise IntegrationError("Serviço de autenticação indisponível.") from exc

    def start(self, owner):
        response = self._post(ISSUER + "/api/accounts/deviceauth/usercode", json={"client_id": CLIENT_ID})
        if not response.ok:
            raise IntegrationError("Não foi possível iniciar a conexão com o ChatGPT.")
        try:
            payload = response.json()
            attempt = {"device_auth_id": payload["device_auth_id"], "user_code": payload.get("user_code") or payload["usercode"],
                       "interval": max(5, int(payload.get("interval",5))), "started": time.time(), "last_poll": 0}
        except (ValueError, KeyError, TypeError) as exc:
            raise IntegrationError("Resposta de autenticação inválida.") from exc
        with self.lock:
            self.pending[owner] = attempt
        return {"user_code": attempt["user_code"], "verification_url": ISSUER + "/codex/device", "interval": attempt["interval"]}

    def poll(self, owner):
        with self.lock:
            attempt = self.pending.get(owner)
            if not attempt or time.time() - attempt["started"] > 900:
                self.pending.pop(owner, None)
                raise IntegrationError("A solicitação de conexão expirou.")
            if time.time() - attempt["last_poll"] < attempt["interval"]:
                return False
            attempt["last_poll"] = time.time()
            response = self._post(ISSUER + "/api/accounts/deviceauth/token",
                                  json={"device_auth_id":attempt["device_auth_id"],"user_code":attempt["user_code"]})
            if response.status_code in (403,404):
                return False
            if not response.ok:
                raise IntegrationError("Falha ao confirmar conexão com o ChatGPT.")
            try:
                data = response.json()
                result = self._post(ISSUER + "/oauth/token", data={"grant_type":"authorization_code",
                    "code":data["authorization_code"],"redirect_uri":ISSUER + "/deviceauth/callback",
                    "client_id":CLIENT_ID,"code_verifier":data["code_verifier"]})
                if not result.ok:
                    raise IntegrationError("Não foi possível concluir a conexão.")
                tokens=result.json()
                if not tokens.get("access_token") or not tokens.get("refresh_token") or not account_id(tokens):
                    raise IntegrationError("A conta não informou um workspace ChatGPT.")
                self._save(owner,tokens)
                self.pending.pop(owner,None)
                return True
            except (KeyError,ValueError,TypeError) as exc:
                raise IntegrationError("Resposta de autenticação inválida.") from exc

    def _save(self, owner, tokens):
        self.store.put_integration(owner, self.cipher.encrypt(json.dumps(tokens).encode()))

    def _load(self, owner):
        ciphertext = self.store.get_integration(owner)
        if not ciphertext:
            raise IntegrationError("Conecte sua conta ChatGPT primeiro.")
        try:
            return json.loads(self.cipher.decrypt(ciphertext))
        except (InvalidToken, ValueError, TypeError) as exc:
            raise IntegrationError("Não foi possível ler a conexão existente.") from exc

    def connected(self, owner):
        return self.store.get_integration(owner) is not None

    def disconnect(self, owner):
        with self.lock:
            self.pending.pop(owner,None)
            self.store.delete_integration(owner)

    def credentials(self, owner, force_refresh=False):
        with self.lock:
            tokens = self._load(owner)
            expiration = claims(tokens.get("access_token","")).get("exp",0)
            if force_refresh or not isinstance(expiration,(int,float)) or expiration < time.time()+300:
                response = self._post(ISSUER + "/oauth/token", json={"client_id":CLIENT_ID,
                    "grant_type":"refresh_token","refresh_token":tokens["refresh_token"],"scope":"openid profile email"})
                if not response.ok:
                    raise IntegrationError("Não foi possível renovar a conexão com o ChatGPT.")
                try:
                    updated=response.json()
                    if not updated.get("access_token"):
                        raise IntegrationError("Resposta de renovação inválida.")
                    tokens.update(updated)
                    self._save(owner,tokens)
                except (ValueError,TypeError) as exc:
                    raise IntegrationError("Resposta de renovação inválida.") from exc
            account=account_id(tokens)
            if not account:
                raise IntegrationError("A conta não informou um workspace ChatGPT.")
            return tokens["access_token"], account
