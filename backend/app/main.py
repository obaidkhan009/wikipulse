"""WikiPulse starter: reads the Wikimedia recent-change stream and forwards edits to browsers.

Run:
    pip install fastapi uvicorn requests
    uvicorn stream_client:app --reload
"""

import asyncio
import json

import requests
from fastapi import FastAPI, WebSocket, WebSocketDisconnect

STREAM_URL = "https://stream.wikimedia.org/v2/stream/recentchange"
HEADERS = {"User-Agent": "WikiPulse/0.1 (take-home starter)"}

app = FastAPI()
clients: set[WebSocket] = set()


async def read_stream():
    response = requests.get(STREAM_URL, headers=HEADERS, stream=True)
    for line in response.iter_lines():
        if not line.startswith(b"data:"):
            continue
        try:
            event = json.loads(line[5:])
            for ws in list(clients):
                await ws.send_json(event)
        except:
            pass
        await asyncio.sleep(0)


@app.on_event("startup")
async def start_reader():
    asyncio.create_task(read_stream())


@app.get("/health")
async def health():
    return {"status": "ok", "clients": len(clients)}


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    clients.add(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        clients.discard(ws)
