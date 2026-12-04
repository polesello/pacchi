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

import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
PACCHI_PATH = ROOT / "pacchi.json"
MESSAGGI_PATH = ROOT / "messaggi.jsonl"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("babbo")


def load_pacchi() -> dict[str, dict[str, Any]]:
    data = json.loads(PACCHI_PATH.read_text(encoding="utf-8"))
    return {p["id"]: p for p in data}


class MessageIn(BaseModel):
    pacco_id: str = Field(min_length=1, max_length=64)
    nome: str = Field(min_length=1, max_length=80)
    messaggio: str = Field(default="", max_length=500)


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


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global pacchi
    pacchi = load_pacchi()
    log.info("caricati %d pacchi: %s", len(pacchi), ", ".join(pacchi))
    log.info("archivio messaggi: %s", MESSAGGI_PATH)
    yield


app = FastAPI(title="Babbo Natale", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def root():
    return {"ok": True, "tablet": "/tablet", "pacchi": [f"/pacco/{pid}" for pid in pacchi]}


@app.get("/tablet")
async def tablet_page():
    path = STATIC / "tablet.html"
    if not path.exists():
        raise HTTPException(404, "tablet.html mancante")
    return FileResponse(path)


@app.get("/buco")
async def buco_page():
    path = STATIC / "buco.html"
    if not path.exists():
        raise HTTPException(404, "buco.html mancante")
    return FileResponse(path)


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
