"""
Babbo Natale — server HTTP + WebSocket.

Avvio:
  python -m venv .venv && source .venv/bin/activate
  pip install -r requirements.txt
  uvicorn server:app --host 0.0.0.0 --port 8000

Tablet:  https://tuo-dominio/tablet
Telefono (NFC): https://tuo-dominio/pacco/rosso
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from edge_tts import Communicate
from fastapi import (
    Depends,
    FastAPI,
    File,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
PACCHI_PATH = ROOT / "pacchi.json"
PACCHI_TMP_PATH = ROOT / "pacchi.json.tmp"
MESSAGGI_PATH = ROOT / "messaggi.jsonl"
TTS_DIR = ROOT / "tts_cache"
VIDEO_PATH = STATIC / "video.mp4"
VIDEO_TMP_PATH = STATIC / "video.mp4.uploading"
MAX_VIDEO_BYTES = 100 * 1024 * 1024  # 100 MB
MAX_TTS_CHARS = 500
ADMIN_TOKEN = os.environ.get("BABBO_ADMIN_TOKEN", "natale")
TTS_VOICE = os.environ.get("BABBO_TTS_VOICE", "it-IT-DiegoNeural")
TTS_RATE = os.environ.get("BABBO_TTS_RATE", "-8%")
PACCO_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
COLORE_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

_tts_locks: dict[str, asyncio.Lock] = {}
_tts_locks_guard = asyncio.Lock()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("babbo")


def load_pacchi() -> dict[str, dict[str, Any]]:
    data = json.loads(PACCHI_PATH.read_text(encoding="utf-8"))
    return {p["id"]: p for p in data}


def pacchi_list() -> list[dict[str, Any]]:
    return list(pacchi.values())


def save_pacchi(items: list[dict[str, Any]]) -> None:
    payload = json.dumps(items, ensure_ascii=False, indent=2) + "\n"
    PACCHI_TMP_PATH.write_text(payload, encoding="utf-8")
    PACCHI_TMP_PATH.replace(PACCHI_PATH)


async def apply_pacchi(items: list[dict[str, Any]]) -> None:
    """Scrive su disco, aggiorna memoria e avvisa i tablet."""
    global pacchi
    save_pacchi(items)
    pacchi = {p["id"]: p for p in items}
    await hub.broadcast({"type": "hello", "pacchi": list(pacchi.keys())})
    log.info("pacchi aggiornati (%d): %s", len(pacchi), ", ".join(pacchi))


class MessageIn(BaseModel):
    pacco_id: str = Field(min_length=1, max_length=64)
    nome: str = Field(min_length=1, max_length=80)
    messaggio: str = Field(default="", max_length=500)


class PaccoIn(BaseModel):
    id: str = Field(min_length=1, max_length=32)
    label: str = Field(min_length=1, max_length=80)
    colore: str = Field(default="#c0392b", max_length=7)
    regalo: str = Field(min_length=1, max_length=200)
    frase_visita: str = Field(default="", max_length=400)
    frase: str = Field(min_length=1, max_length=400)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        v = value.strip().lower()
        if not PACCO_ID_RE.match(v):
            raise ValueError("id: solo a-z, 0-9, _ e - (inizia con una lettera)")
        return v

    @field_validator("colore")
    @classmethod
    def validate_colore(cls, value: str) -> str:
        v = value.strip()
        if not COLORE_RE.match(v):
            raise ValueError("colore: usa il formato #RRGGBB")
        return v.lower()

    @field_validator("label", "regalo", "frase_visita", "frase")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "colore": self.colore,
            "regalo": self.regalo,
            "frase_visita": self.frase_visita,
            "frase": self.frase,
        }


class TabletHub:
    """Client WebSocket del tablet (uno o più, per prove)."""

    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.clients.add(ws)
        log.info("tablet connesso (%d)", len(self.clients))

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.discard(ws)
        log.info("tablet disconnesso (%d)", len(self.clients))

    async def broadcast(self, payload: dict[str, Any]) -> int:
        dead: list[WebSocket] = []
        sent = 0
        for ws in list(self.clients):
            try:
                await ws.send_json(payload)
                sent += 1
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)
        return sent


hub = TabletHub()
pacchi: dict[str, dict[str, Any]] = {}


def save_messaggio(record: dict[str, Any]) -> None:
    """Append di una riga JSON su messaggi.jsonl."""
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with MESSAGGI_PATH.open("a", encoding="utf-8") as f:
        f.write(line)


def load_messaggi(limit: int = 100) -> list[dict[str, Any]]:
    if not MESSAGGI_PATH.exists():
        return []
    rows: list[dict[str, Any]] = []
    with MESSAGGI_PATH.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    if limit > 0:
        return rows[-limit:]
    return rows


def tts_cache_key(text: str) -> str:
    raw = f"{TTS_VOICE}|{TTS_RATE}|{text}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


async def ensure_tts_mp3(text: str) -> Path:
    """Genera l'MP3 con edge-tts se non è già in cache su disco."""
    TTS_DIR.mkdir(parents=True, exist_ok=True)
    key = tts_cache_key(text)
    path = TTS_DIR / f"{key}.mp3"
    if path.exists() and path.stat().st_size > 0:
        return path

    async with _tts_locks_guard:
        lock = _tts_locks.setdefault(key, asyncio.Lock())

    async with lock:
        if path.exists() and path.stat().st_size > 0:
            return path
        tmp = TTS_DIR / f"{key}.mp3.tmp"
        try:
            communicate = Communicate(text, TTS_VOICE, rate=TTS_RATE)
            await communicate.save(str(tmp))
            if not tmp.exists() or tmp.stat().st_size == 0:
                raise RuntimeError("file TTS vuoto")
            tmp.replace(path)
            log.info("tts generato %s (%d byte)", key, path.stat().st_size)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        return path


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global pacchi
    pacchi = load_pacchi()
    TTS_DIR.mkdir(parents=True, exist_ok=True)
    log.info("caricati %d pacchi: %s", len(pacchi), ", ".join(pacchi))
    log.info("archivio messaggi: %s", MESSAGGI_PATH)
    log.info("tts cache: %s (voce=%s rate=%s)", TTS_DIR, TTS_VOICE, TTS_RATE)
    yield


app = FastAPI(title="Babbo Natale", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def root():
    return {
        "ok": True,
        "tablet": "/tablet",
        "gestione": "/gestione",
        "pacchi": [f"/pacco/{pid}" for pid in pacchi],
    }


@app.get("/tablet")
async def tablet_page():
    path = STATIC / "tablet.html"
    if not path.exists():
        raise HTTPException(404, "tablet.html mancante")
    return FileResponse(
        path,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
        },
    )


@app.get("/buco")
async def buco_page():
    path = STATIC / "buco.html"
    if not path.exists():
        raise HTTPException(404, "buco.html mancante")
    return FileResponse(path)


@app.get("/gestione")
async def gestione_page():
    path = STATIC / "gestione.html"
    if not path.exists():
        raise HTTPException(404, "gestione.html mancante")
    return FileResponse(path)


def video_info() -> dict[str, Any]:
    if not VIDEO_PATH.exists():
        return {"exists": False, "size": 0, "mtime": 0, "url": "/static/video.mp4"}
    st = VIDEO_PATH.stat()
    mtime = int(st.st_mtime)
    return {
        "exists": True,
        "size": st.st_size,
        "mtime": mtime,
        "url": f"/static/video.mp4?v={mtime}",
    }


def require_admin(x_babbo_token: str | None = Header(default=None, alias="X-Babbo-Token")) -> None:
    if not x_babbo_token or not secrets.compare_digest(x_babbo_token, ADMIN_TOKEN):
        raise HTTPException(401, "Token non valido")


@app.get("/api/video")
async def api_video():
    """Info pubblica sul filmato (cache-bust per /buco)."""
    return video_info()


@app.get("/api/tts")
async def api_tts(text: str = Query(..., min_length=1, max_length=MAX_TTS_CHARS)):
    """Sintesi vocale edge-tts; MP3 salvato in tts_cache/ e riusato."""
    cleaned = " ".join(text.split()).strip()
    if not cleaned:
        raise HTTPException(422, "Testo vuoto")
    try:
        path = await ensure_tts_mp3(cleaned)
    except Exception as exc:
        log.error("tts fallito: %s", exc)
        raise HTTPException(502, "Sintesi vocale non disponibile") from exc
    return FileResponse(
        path,
        media_type="audio/mpeg",
        filename="babbo.mp3",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@app.get("/api/gestione/video")
async def api_gestione_video(_: None = Depends(require_admin)):
    return video_info()


@app.post("/api/gestione/video")
async def api_gestione_video_upload(
    file: UploadFile = File(...),
    _: None = Depends(require_admin),
):
    name = (file.filename or "").lower()
    ctype = (file.content_type or "").lower()
    if not (name.endswith(".mp4") or ctype in {"video/mp4", "application/mp4", "application/octet-stream"}):
        raise HTTPException(415, "Carica un file MP4")

    written = 0
    header = b""
    try:
        with VIDEO_TMP_PATH.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                if written == 0:
                    header = chunk[:32]
                    if b"ftyp" not in header:
                        raise HTTPException(415, "Il file non sembra un MP4 valido")
                written += len(chunk)
                if written > MAX_VIDEO_BYTES:
                    raise HTTPException(413, f"File troppo grande (max {MAX_VIDEO_BYTES // (1024 * 1024)} MB)")
                out.write(chunk)
        if written == 0:
            raise HTTPException(400, "File vuoto")
        VIDEO_TMP_PATH.replace(VIDEO_PATH)
    except HTTPException:
        VIDEO_TMP_PATH.unlink(missing_ok=True)
        raise
    except OSError as exc:
        VIDEO_TMP_PATH.unlink(missing_ok=True)
        log.error("upload video fallito: %s", exc)
        raise HTTPException(500, "Errore nel salvataggio del video") from exc
    finally:
        await file.close()

    info = video_info()
    log.info("video aggiornato: %d byte (mtime=%s)", info["size"], info["mtime"])
    return {"ok": True, **info}


@app.get("/api/gestione/pacchi")
async def api_gestione_pacchi(_: None = Depends(require_admin)):
    return [
        {**p, "url": f"/pacco/{p['id']}", "speciale": p["id"] == "chiave"}
        for p in pacchi_list()
    ]


@app.post("/api/gestione/pacchi")
async def api_gestione_pacchi_create(body: PaccoIn, _: None = Depends(require_admin)):
    if body.id in pacchi:
        raise HTTPException(409, f"Esiste già un pacco con id «{body.id}»")
    items = pacchi_list() + [body.as_dict()]
    await apply_pacchi(items)
    return {"ok": True, "pacco": {**body.as_dict(), "url": f"/pacco/{body.id}", "speciale": body.id == "chiave"}}


@app.put("/api/gestione/pacchi/{pacco_id}")
async def api_gestione_pacchi_update(
    pacco_id: str,
    body: PaccoIn,
    _: None = Depends(require_admin),
):
    if pacco_id not in pacchi:
        raise HTTPException(404, "Pacco non trovato")
    if body.id != pacco_id:
        raise HTTPException(400, "L’id del pacco non si può cambiare (elimina e ricrea)")
    items = [body.as_dict() if p["id"] == pacco_id else p for p in pacchi_list()]
    await apply_pacchi(items)
    return {"ok": True, "pacco": {**body.as_dict(), "url": f"/pacco/{body.id}", "speciale": body.id == "chiave"}}


@app.delete("/api/gestione/pacchi/{pacco_id}")
async def api_gestione_pacchi_delete(pacco_id: str, _: None = Depends(require_admin)):
    if pacco_id not in pacchi:
        raise HTTPException(404, "Pacco non trovato")
    items = [p for p in pacchi_list() if p["id"] != pacco_id]
    if not items:
        raise HTTPException(400, "Deve restare almeno un pacco")
    await apply_pacchi(items)
    return {"ok": True, "deleted": pacco_id}


async def notify_visit(pacco_id: str, request: Request | None = None) -> dict[str, Any]:
    pacco = pacchi.get(pacco_id)
    if not pacco:
        raise HTTPException(404, f"Pacco sconosciuto: {pacco_id}")

    frase = pacco.get("frase_visita") or (
        f"Oh! Qualcuno ha scelto il {pacco['label']}! Scrivi pure il tuo messaggio!"
    )
    is_chiave = pacco_id == "chiave"
    event = {
        "type": "keyhole_visit" if is_chiave else "visit",
        "pacco_id": pacco_id,
        "label": pacco["label"],
        "colore": pacco.get("colore", "#c0392b"),
        "frase": frase,
    }
    if is_chiave:
        event["prompt_title"] = "Pacco speciale: la chiave"
        event["prompt_text"] = "Trova il buco della serratura sul muro e inquadralo con il telefono."
        event["buco_url"] = "/buco"
    n = await hub.broadcast(event)
    host = request.client.host if request and request.client else "?"
    log.info("visita pacco %s → %d tablet (%s)", pacco_id, n, host)
    return {"ok": True, "tablets": n, "frase": frase}


@app.get("/pacco/{pacco_id}", response_class=HTMLResponse)
async def pacco_page(pacco_id: str, request: Request):
    if pacco_id not in pacchi:
        raise HTTPException(404, f"Pacco sconosciuto: {pacco_id}")
    # Notifica subito il tablet (appena si apre il link NFC)
    await notify_visit(pacco_id, request)

    if pacco_id == "chiave":
        return FileResponse(STATIC / "buco.html")

    path = STATIC / "pacco.html"
    if not path.exists():
        raise HTTPException(404, "pacco.html mancante")
    html = path.read_text(encoding="utf-8")
    pacco = pacchi[pacco_id]
    html = (
        html.replace("{{PACCO_ID}}", pacco_id)
        .replace("{{PACCO_LABEL}}", pacco["label"])
        .replace("{{PACCO_COLORE}}", pacco.get("colore", "#c0392b"))
    )
    return HTMLResponse(html)


@app.post("/api/visita/{pacco_id}")
async def api_visita(pacco_id: str, request: Request):
    """Endpoint esplicito (es. refresh JS); di solito basta aprire /pacco/..."""
    return await notify_visit(pacco_id, request)


@app.get("/api/pacchi")
async def api_pacchi():
    return [
        {"id": p["id"], "label": p["label"], "colore": p.get("colore"), "url": f"/pacco/{p['id']}"}
        for p in pacchi.values()
    ]


@app.get("/api/messaggi")
async def api_messaggi(limit: int = Query(default=100, ge=1, le=1000)):
    """Ultimi messaggi salvati (dal più vecchio al più recente nel sottoinsieme)."""
    return load_messaggi(limit)


@app.post("/api/messaggio")
async def api_messaggio(body: MessageIn, request: Request):
    pacco = pacchi.get(body.pacco_id)
    if not pacco:
        raise HTTPException(404, "Pacco non trovato")

    nome = body.nome.strip()
    messaggio = body.messaggio.strip()
    if not nome:
        raise HTTPException(422, "Il nome è obbligatorio")

    frase = pacco["frase"].format(nome=nome, regalo=pacco["regalo"])
    host = request.client.host if request.client else None
    now = datetime.now(timezone.utc).isoformat()

    record = {
        "ts": now,
        "pacco_id": body.pacco_id,
        "label": pacco["label"],
        "nome": nome,
        "messaggio": messaggio,
        "regalo": pacco["regalo"],
        "frase": frase,
        "ip": host,
    }
    try:
        save_messaggio(record)
    except OSError as exc:
        log.error("impossibile salvare messaggio: %s", exc)
        raise HTTPException(500, "Errore nel salvataggio del messaggio") from exc

    event = {
        "type": "gift",
        "pacco_id": body.pacco_id,
        "label": pacco["label"],
        "colore": pacco.get("colore", "#c0392b"),
        "nome": nome,
        "messaggio": messaggio,
        "regalo": pacco["regalo"],
        "frase": frase,
    }

    n = await hub.broadcast(event)
    log.info(
        "messaggio da %s su %s → %d tablet (%s)",
        nome,
        body.pacco_id,
        n,
        host or "?",
    )
    return {"ok": True, "tablets": n, "frase": frase, "regalo": pacco["regalo"]}


@app.websocket("/ws")
async def ws_tablet(ws: WebSocket):
    global pacchi
    await hub.connect(ws)
    try:
        await ws.send_json({"type": "hello", "pacchi": list(pacchi.keys())})
        while True:
            # Il tablet può mandare ping o comandi di test; li ignoriamo o rispondiamo
            data = await ws.receive_json()
            if isinstance(data, dict) and data.get("type") == "ping":
                await ws.send_json({"type": "pong"})
            elif isinstance(data, dict) and data.get("type") == "reload_pacchi":
                pacchi = load_pacchi()
                await ws.send_json({"type": "hello", "pacchi": list(pacchi.keys())})
    except WebSocketDisconnect:
        hub.disconnect(ws)
    except Exception as exc:
        log.warning("ws error: %s", exc)
        hub.disconnect(ws)
