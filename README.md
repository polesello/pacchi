# Babbo Natale — installazione NFC + tablet

Tablet a schermo intero con Babbo Natale (webcam → movimento).  
Dietro i pacchi di carta: tag NFC che aprono un form sul telefono.  
Quando qualcuno invia il messaggio, il tablet reagisce via **WebSocket** (frase + regalo).

## Avvio

```bash
cd /Users/nello/projects/babbo
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
# Dietro nginx: ascolta solo in locale
uvicorn server:app --host 127.0.0.1 --port 8000
```

- Tablet: `https://babbo.figherie.it/tablet`
- Telefono / NFC: `https://babbo.figherie.it/pacco/rosso` (e analoghi)

Elenco pacchi: `GET /api/pacchi`  
Messaggi salvati in `messaggi.jsonl` — lettura: `GET /api/messaggi`

## Pacchi e NFC

Puoi modificare i pacchi dalla pagina web **`/gestione`** (stessa password del video), oppure editando `pacchi.json`.  
La frase supporta `{nome}` e `{regalo}`. Le modifiche da gestione sono attive subito e avvisano i tablet collegati.

Programma ogni tag NFC con l’URL completo HTTPS del pacco corrispondente, ad esempio:

| Pacco   | URL                              |
|---------|----------------------------------|
| rosso   | `https://babbo.figherie.it/pacco/rosso` |
| verde   | `https://babbo.figherie.it/pacco/verde` |
| oro     | `https://babbo.figherie.it/pacco/oro`   |
| blu     | `https://babbo.figherie.it/pacco/blu`   |
| chiave  | `https://babbo.figherie.it/pacco/chiave` |

Dopo aver cambiato `pacchi.json`, riavvia uvicorn (o manda `{"type":"reload_pacchi"}` sul WS del tablet).

### Pacco speciale: chiave + buco serratura

- URL NFC: `https://babbo.figherie.it/pacco/chiave`
- Quando viene aperto, il tablet riceve un evento speciale e invita a cercare il buco della serratura.
- Sul telefono si apre la pagina `buco.html` con rilevamento della sagoma e overlay di `static/video.mp4`.
- La sagoma da stampare/tagliare è in `static/sagoma.svg`.
- Gestione web (pacchi + video): `https://babbo.figherie.it/gestione` (password `BABBO_ADMIN_TOKEN`, default `natale`). Video max 100 MB, solo MP4. L’id pacco `chiave` apre la pagina AR del buco.

## nginx (HTTPS + WebSocket)

La webcam su Chrome richiede **HTTPS**. Config di esempio in `deploy/`:

Dominio: **babbo.figherie.it** — cert wildcard in `/etc/letsencrypt/live/figherie.it/`.

1. DNS: record `A` (o `CNAME`) di `babbo.figherie.it` verso il server.
2. Installa il vhost (un solo file, WebSocket già incluso in `location /ws`) e ricarica:

```bash
sudo cp deploy/nginx-babbo.conf /etc/nginx/sites-available/babbo
sudo ln -sf /etc/nginx/sites-available/babbo /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

Uvicorn su `127.0.0.1:8000`; nginx termina TLS e fa proxy di `/` e `/ws`.

`client_max_body_size` è a `100m` per consentire l’upload del video da `/gestione`. Dopo aver aggiornato il vhost: `sudo nginx -t && sudo systemctl reload nginx`.

Password gestione (consigliato in produzione):

```bash
export BABBO_ADMIN_TOKEN='una-password-tua'
uvicorn server:app --host 127.0.0.1 --port 8000
```

Se i file del wildcard sono in un’altra cartella live (es. `figherie.it-0001`), aggiorna i path `ssl_certificate*` di conseguenza.

## Uso sul tablet

1. Apri `/tablet` in Chrome → Avvia → consenti fotocamera → schermo intero.
2. All’avvicinamento: Babbo compare e invita ad appoggiare il telefono su un pacco.
3. Al submit dal telefono: Babbo parla e mostra il regalo.

Tasti utili sul tablet: `D` debug, `+`/`-` sensibilità, `M` audio, `T` prova arrivo, `G` prova regalo, `Esc` esci.

### Voce (edge-tts)

Il tablet chiede `GET /api/tts?text=...`: il server genera un MP3 con **edge-tts** (default `it-IT-DiegoNeural`) e lo salva in `tts_cache/` così le stesse frasi non vengono risintetizzate. Serve rete in uscita solo alla prima generazione di ogni testo.

```bash
export BABBO_TTS_VOICE='it-IT-DiegoNeural'   # oppure ElsaNeural / IsabellaNeural / GiuseppeMultilingualNeural
export BABBO_TTS_RATE='-8%'                  # più lento = più “Babbo”
```

## Flusso tecnico

```
Telefono POST /api/messaggio  →  server  →  broadcast WS /ws  →  tablet
Tablet GET /api/tts?text=…     →  MP3 (cache su disco)
```
