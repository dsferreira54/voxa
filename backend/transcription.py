"""Bounded audio conversion and transcription via Quadern's ChatGPT endpoint."""
import subprocess
import tempfile
from pathlib import Path
import requests
from .chatgpt import IntegrationError

URL = "https://chatgpt.com/backend-api/transcribe"
# Quadern limits each request below the service's roughly 10-minute truncation.
CHUNK_SECONDS = 240
# Reject network protocols and playlist/concat demuxers: uploads are untrusted.
INPUT_OPTIONS = ["-protocol_whitelist","file,pipe","-format_whitelist","wav,ogg,mp3,mov,matroska,flac,aac"]

class TranscriptionError(Exception):
    pass

class Transcriber:
    def __init__(self, chatgpt, http=None):
        self.chatgpt = chatgpt
        self.http = http or requests.Session()

    def _chunk(self, path, directory):
        probe = subprocess.run(["ffprobe","-v","error",*INPUT_OPTIONS,"-show_entries","format=duration",
            "-of","default=noprint_wrappers=1:nokey=1",str(path)], capture_output=True, text=True, timeout=30)
        try:
            duration=float(probe.stdout.strip())
            if probe.returncode != 0 or not 0 < duration <= 8*3600:
                raise ValueError()
        except ValueError as exc:
            raise TranscriptionError("Áudio inválido ou duração superior a 8 horas.") from exc
        chunks=[]
        for index, start in enumerate(range(0, int(duration)+1, CHUNK_SECONDS)):
            if start >= duration:
                break
            output = Path(directory) / (str(index)+".m4a")
            result = subprocess.run(["ffmpeg","-nostdin","-v","error",*INPUT_OPTIONS,"-ss",str(start),"-i",str(path),
                "-t",str(CHUNK_SECONDS),"-vn","-ac","1","-ar","16000","-c:a","aac","-b:a","48k",
                "-y",str(output)],capture_output=True,timeout=600)
            if result.returncode != 0 or not output.exists() or output.stat().st_size == 0:
                raise TranscriptionError("Não foi possível processar o áudio.")
            chunks.append(output)
        return chunks

    def transcribe(self, owner, path):
        try:
            with tempfile.TemporaryDirectory(prefix="voxa-") as directory:
                chunks = self._chunk(path, directory)
                texts=[]
                for chunk in chunks:
                    texts.append(self._send(owner, chunk))
                return " ".join(x for x in texts if x).strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TranscriptionError("Processamento de áudio indisponível.") from exc

    def _send(self, owner, chunk):
        for attempt in range(2):
            try:
                access, account = self.chatgpt.credentials(owner, force_refresh=attempt == 1)
                with chunk.open("rb") as audio:
                    response = self.http.post(URL, headers={"Authorization":"Bearer "+access,
                        "ChatGPT-Account-Id":account,"Accept":"application/json"},
                        files={"file":(chunk.name,audio,"audio/mp4")},timeout=(15,180))
            except (requests.RequestException, IntegrationError) as exc:
                raise TranscriptionError("Não foi possível acessar a transcrição ChatGPT.") from exc
            if response.status_code == 401 and attempt == 0:
                continue
            if not response.ok:
                raise TranscriptionError("O ChatGPT recusou ou não conseguiu transcrever o áudio.")
            try:
                text=response.json()["text"]
                if not isinstance(text,str):
                    raise ValueError()
                return text.strip()
            except (KeyError,ValueError,TypeError) as exc:
                raise TranscriptionError("A resposta de transcrição foi inválida.") from exc
        raise TranscriptionError("A sessão ChatGPT não foi aceita.")
