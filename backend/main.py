"""Recall backend - FastAPI app.

Single-origin design (the key to mobile capture): this one server both serves the
built frontend (frontend/dist) AND exposes the /ws WebSocket. When fronted by a
cloudflared quick tunnel, the phone loads an https page and the WebSocket upgrades
to wss automatically - no mixed-content, no second tunnel.

Week 2 additions: always-on ingestion loop (record_start / record_stop), ChromaDB
memory store, /memory GET+DELETE endpoints, /thumbnails static serving.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import secrets
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode

from dotenv import load_dotenv
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import HTTPConnection

load_dotenv()

from . import memory, metrics, perception  # noqa: E402  (after load_dotenv so GEMINI_API_KEY is available)
from .live import run_live  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)s  %(message)s")
log = logging.getLogger("recall")


class DropQueryStrings(logging.Filter):
    """Cuts the query off every address uvicorn logs: it can hold the token or a search."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                arg.partition("?")[0] if isinstance(arg, str) and arg.startswith("/") else arg
                for arg in record.args
            )
        return True


# uvicorn.access logs HTTP requests, uvicorn.error logs WebSocket handshakes.
for _name in ("uvicorn.access", "uvicorn.error"):
    logging.getLogger(_name).addFilter(DropQueryStrings())

app = FastAPI(title="Recall", version="0.2.0")

# Shared secret protecting every route + the /ws socket - the cloudflared tunnel is
# public, so anyone with the URL could otherwise read or wipe camera memories (S1,
# MASTER-FIX-PLAN.md). Pass it once as `?token=` and the cookie set below carries it
# for the rest of the browser session (including asset loads and the WS handshake,
# which both send cookies automatically) - no frontend changes required.
RECALL_TOKEN = os.environ.get("RECALL_TOKEN")
if not RECALL_TOKEN:
    RECALL_TOKEN = secrets.token_urlsafe(24)
    log.warning("RECALL_TOKEN not set - generated a one-off token for this run: %s", RECALL_TOKEN)
    log.warning("Set RECALL_TOKEN in .env to keep a stable token across restarts.")

_TOKEN_COOKIE = "recall_token"


def _is_token(sent: str | None) -> bool:
    return secrets.compare_digest((sent or "").encode("utf-8", "replace"), RECALL_TOKEN.encode("utf-8"))


def _has_token(connection: HTTPConnection) -> bool:
    """Any one right credential is enough: a proxy may add an Authorization header of its own."""
    scheme, _, bearer = connection.headers.get("authorization", "").partition(" ")
    return any([
        _is_token(connection.headers.get("x-recall-token")),
        scheme.lower() == "bearer" and _is_token(bearer.strip()),
        _is_token(connection.query_params.get("token")),
        _is_token(connection.cookies.get(_TOKEN_COOKIE)),
    ])


SIGN_IN_PATH = "/sign-in"
MAX_SIGN_IN_BYTES = 4096


async def _signed_in(request: Request) -> bool:
    """The form posts the token, so it is in no address and no proxy's log."""
    length = request.headers.get("content-length", "")
    if not length.isdecimal() or int(length) > MAX_SIGN_IN_BYTES:
        return False
    fields = parse_qs((await request.body()).decode("utf-8", "replace"))
    return _is_token(fields.get("token", [""])[0])


# A visitor following the repo's live link sees this instead of a bare JSON 401, and the owner
# signs in here. It gives no route list, token format or memory count.
_TOKEN_REQUIRED_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Recall - token required</title>
<style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#101114;color:#d8d6cf;
font:16px/1.6 ui-monospace,SFMono-Regular,Consolas,monospace;padding:16px;box-sizing:border-box}
main{max-width:34rem}h1{font-size:1.1rem;color:#f2efe6;margin:0 0 .75rem}
code{color:#e8b04a}a{color:#e8b04a}
label{display:block}input,button{font:inherit;padding:.5rem;margin:.25rem .25rem 0 0;color:#f2efe6;
background:#1b1d23;border:1px solid #6b6a64;border-radius:4px}
</style></head><body><main>
<h1>Recall is running. This instance is private.</h1>
<p>Recall remembers what a camera and screen have seen, so every route on this deployment,
including <code>/health</code>, needs the owner's token. Without it you get this page and a 401.</p>
<p>To try it, run your own copy with your own Gemini key:
<a href="https://github.com/zaidwhy/recall">github.com/zaidwhy/recall</a>.</p>
<form action="/sign-in" method="post"><label for="token">Owner's token</label>
<input id="token" name="token" type="password" autocomplete="current-password" required>
<button>Open</button></form>
</main></body></html>"""


class TokenAuthMiddleware(BaseHTTPMiddleware):
    """Requires RECALL_TOKEN (header, query param, or cookie) on every HTTP route."""

    async def dispatch(self, request: Request, call_next):
        if request.method == "POST" and request.url.path == SIGN_IN_PATH:
            if not await _signed_in(request):
                return HTMLResponse(_TOKEN_REQUIRED_PAGE, status_code=401)
            response = RedirectResponse("/", status_code=303)
            response.set_cookie(_TOKEN_COOKIE, RECALL_TOKEN, httponly=True, samesite="lax")
            return response
        page_load = request.method == "GET" and "text/html" in request.headers.get("accept", "")
        if not _has_token(request):
            if page_load:
                return HTMLResponse(_TOKEN_REQUIRED_PAGE, status_code=401)
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if page_load and "token" in request.query_params:
            # The cookie takes over, so the token leaves the address bar and any screenshot of it.
            rest = urlencode([(k, v) for k, v in request.query_params.multi_items() if k != "token"])
            path = "/" + request.url.path.lstrip("/")
            response = RedirectResponse(f"{path}?{rest}" if rest else path, status_code=303)
        else:
            response = await call_next(request)
        if request.cookies.get(_TOKEN_COOKIE) != RECALL_TOKEN:
            response.set_cookie(_TOKEN_COOKIE, RECALL_TOKEN, httponly=True, samesite="lax")
        return response


app.add_middleware(TokenAuthMiddleware)

_COUNTED_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}


class RequestMetricsMiddleware(BaseHTTPMiddleware):
    """Times every request, refused ones included, so it has to wrap the token check."""

    async def dispatch(self, request: Request, call_next):
        started, status = time.perf_counter(), 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            # Only a matched API route has a pattern. Strangers choose the path and the method, so
            # neither may become a label: each new value would be another row kept in memory.
            fallback = "static" if status in (200, 206, 304) else "unmatched"
            route = getattr(request.scope.get("route"), "path", fallback)
            method = request.method if request.method in _COUNTED_METHODS else "other"
            metrics.http.observe(time.perf_counter() - started, method, route, str(status))


app.add_middleware(RequestMetricsMiddleware)

DIST_DIR = Path(__file__).resolve().parent.parent / "frontend" / "dist"
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
THUMBS_DIR = DATA_DIR / "thumbnails"
DATA_DIR.mkdir(exist_ok=True)
THUMBS_DIR.mkdir(exist_ok=True)

# Poll interval for the ingest loop. Flash is only called when the scene actually
# changes AND the minimum gap has elapsed - so this is the check frequency, not the call rate.
INGEST_INTERVAL_S = 5

# Hard floor between Gemini Flash calls (vision + analyze combined).
# 120s floor → max 1 call/2 min → 10 calls in a 20-min demo session.
FLASH_MIN_GAP_S = 120

# Tracks the last time we made a Gemini Flash call - shared across ingest loop and analyze handler.
_last_flash_call: float = 0.0
_next_scan_at: float = 0.0           # earliest wall-clock time the next Flash call is allowed
_flash_calls_today: int = 0          # resets on server restart; used for on-screen budget display
FLASH_DAILY_BUDGET = 18              # set when gemini-2.5-flash allowed 20 a day free (retired 2026-12-01)

log.info("Vision model: %s  |  min gap between Flash calls: %ds", perception.VISION_MODEL, FLASH_MIN_GAP_S)


def _flash_blocked() -> str | None:
    """Return a human-readable reason if a Flash call is not allowed right now, else None."""
    if _flash_calls_today >= FLASH_DAILY_BUDGET:
        return f"Daily vision budget ({FLASH_DAILY_BUDGET} calls) reached. Resets when the server restarts."
    gap = time.time() - _last_flash_call
    if gap < FLASH_MIN_GAP_S:
        wait = int(FLASH_MIN_GAP_S - gap) + 1
        return f"Rate guard: wait {wait}s before next Flash call"
    return None


def _charge_flash() -> None:
    """Mark a Flash call as used and advance the next-scan timer."""
    global _last_flash_call, _next_scan_at, _flash_calls_today
    _last_flash_call = time.time()
    _next_scan_at = _last_flash_call + FLASH_MIN_GAP_S
    _flash_calls_today += 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _decode_frame(payload: str) -> bytes:
    if "," in payload:
        payload = payload.split(",", 1)[1]
    return base64.b64decode(payload, validate=False)


# ---------------------------------------------------------------------------
# API routes (must be registered before static mounts)
# ---------------------------------------------------------------------------

@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse({
        "status": "ok",
        "frontend_built": DIST_DIR.is_dir(),
        "vision_model": perception.VISION_MODEL,
        "flash_calls_today": _flash_calls_today,
        "flash_budget": FLASH_DAILY_BUDGET,
        "next_scan_in_s": max(0, round(_next_scan_at - time.time())) if _next_scan_at > 0 else 0,
    })


@app.get("/metrics")
async def prometheus_metrics() -> PlainTextResponse:
    return PlainTextResponse(metrics.render(), media_type="text/plain; version=0.0.4")


@app.get("/memory")
async def get_memory() -> JSONResponse:
    entries = await asyncio.to_thread(memory.list_all)
    for e in entries:
        e["thumbnail"] = f"/thumbnails/{e['id']}.jpg"
    return JSONResponse(entries)


@app.delete("/memory")
async def clear_memory() -> JSONResponse:
    n = await asyncio.to_thread(memory.clear_all)
    return JSONResponse({"cleared": n})


@app.delete("/memory/{entry_id}")
async def delete_memory(entry_id: str) -> JSONResponse:
    found = await asyncio.to_thread(memory.delete_observation, entry_id)
    if not found:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse({"deleted": entry_id})


@app.get("/api/stats")
async def api_stats() -> JSONResponse:
    s = await asyncio.to_thread(memory.stats)
    s["flash_calls_today"] = _flash_calls_today
    s["flash_budget"] = FLASH_DAILY_BUDGET
    s["next_scan_in_s"] = max(0, round(_next_scan_at - time.time())) if _next_scan_at > 0 else 0
    return JSONResponse(s)


@app.get("/api/search")
async def api_search(q: str = "") -> JSONResponse:
    """Recall search from the UI - returns top 3 matches with thumbnails."""
    if not q.strip():
        return JSONResponse({"error": "q is required"}, status_code=400)
    result = await asyncio.to_thread(memory.recall_for_tool, q.strip())
    for m in result["matches"]:
        m["thumbnail"] = f"/thumbnails/{m['id']}.jpg"
    return JSONResponse(result)


# ---------------------------------------------------------------------------
# WebSocket helpers
# ---------------------------------------------------------------------------

async def _stop_live(live: dict, websocket: WebSocket) -> None:
    task = live.get("task")
    if task is not None:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
        live["task"] = None
        live["queue"] = None
        try:
            await websocket.send_json({"type": "live_status", "state": "closed"})
        except Exception:
            pass


async def _stop_ingest(ingest: dict, websocket: WebSocket | None = None) -> None:
    task = ingest.get("task")
    if task is not None:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
        ingest["task"] = None
    if websocket is not None:
        try:
            await websocket.send_json({"type": "record_status", "recording": False})
        except Exception:
            pass


async def _ingest_loop(websocket: WebSocket) -> None:
    """Always-on ingestion: sample last_frame.jpg every INGEST_INTERVAL_S seconds,
    run scene-change detection, and only call Gemini Flash when something changed."""
    global _last_flash_call, _next_scan_at, _flash_calls_today
    try:
        await websocket.send_json({
            "type": "record_status",
            "recording": True,
            "flash_calls": _flash_calls_today,
            "flash_budget": FLASH_DAILY_BUDGET,
            "next_scan_at": _next_scan_at,
        })
    except Exception:
        return

    while True:
        await asyncio.sleep(INGEST_INTERVAL_S)
        frame_path = DATA_DIR / "last_frame.jpg"
        if not frame_path.exists():
            continue
        try:
            jpeg = frame_path.read_bytes()
        except OSError:
            continue
        try:
            changed = await asyncio.to_thread(perception.has_scene_changed, jpeg)
            if not changed:
                continue
            reason = _flash_blocked()
            if reason:
                if _flash_calls_today >= FLASH_DAILY_BUDGET:
                    log.warning("daily Flash budget (%d) reached - pausing ingestion", FLASH_DAILY_BUDGET)
                    await asyncio.sleep(300)
                else:
                    log.debug("flash gated: %s", reason)
                continue
            try:
                await websocket.send_json({"type": "scanning"})
            except Exception:
                pass
            _charge_flash()
            log.info("flash call #%d/%d", _flash_calls_today, FLASH_DAILY_BUDGET)
            obs = await asyncio.to_thread(perception.analyze_frame, jpeg)
            entry_id, is_new = await asyncio.to_thread(memory.log_observation, obs, jpeg)
            action = "ingested" if is_new else "updated"
            log.info("%s %s @ %s…", action, obs["location_label"], entry_id[:8])
            await websocket.send_json({
                "type": action,
                "id": entry_id,
                "thumbnail": f"/thumbnails/{entry_id}.jpg",
                "objects": obs["objects"],
                "location_label": obs["location_label"],
                "description": obs["description"],
                "timestamp": obs["timestamp"],
                "latency_ms": obs["latency_ms"],
                "flash_calls": _flash_calls_today,
                "flash_budget": FLASH_DAILY_BUDGET,
                "next_scan_at": _next_scan_at,
            })
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            msg = str(exc)
            if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                # Parse retry delay from error message; default to 60s
                import re
                m = re.search(r"retry in (\d+)", msg, re.IGNORECASE)
                wait = int(m.group(1)) + 5 if m else 65
                log.warning("rate limited by Gemini (%s quota); sleeping %ds", perception.VISION_MODEL, wait)
                try:
                    await websocket.send_json({"type": "error", "detail": f"Rate limited - pausing ingestion for {wait}s"})
                except Exception:
                    pass
                await asyncio.sleep(wait)
            else:
                log.exception("ingestion error (will retry next interval)")


# ---------------------------------------------------------------------------
# WebSocket
# ---------------------------------------------------------------------------

@app.websocket("/ws")
async def ws(websocket: WebSocket) -> None:
    """Phone <-> backend channel.

    JSON text messages: frame / analyze / ping / live_start / live_stop /
                        record_start / record_stop / talk_start / talk_end.
    Binary messages: mic audio (PCM16 @ 16 kHz) for an active Live session.
    Binary out: Gemini Live audio (PCM @ 24 kHz). See live.py.
    """
    if not _has_token(websocket):
        await websocket.close(code=4401)
        return
    await websocket.accept()
    peer = websocket.client.host if websocket.client else "?"
    log.info("WS connected from %s", peer)
    frames = 0
    total_bytes = 0
    live: dict = {"task": None, "queue": None}
    ingest: dict = {"task": None}
    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break

            # Binary frame = mic audio for the Live session.
            if message.get("bytes") is not None:
                audio_q = live.get("queue")
                if audio_q is not None:
                    audio_q.put_nowait(message["bytes"])
                continue

            raw = message.get("text")
            if raw is None:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "detail": "invalid json"})
                continue
            if not isinstance(msg, dict):
                await websocket.send_json({"type": "error", "detail": "a message must be a JSON object"})
                continue

            mtype = msg.get("type")

            if mtype == "record_start":
                if ingest.get("task") is None:
                    ingest["task"] = asyncio.create_task(_ingest_loop(websocket))
                    log.info("ingestion started")

            elif mtype == "record_stop":
                log.info("ingestion stopped")
                await _stop_ingest(ingest, websocket)

            elif mtype == "live_start":
                if live.get("task") is None:
                    new_q: asyncio.Queue = asyncio.Queue()
                    live["queue"] = new_q

                    async def _runner(q: asyncio.Queue = new_q) -> None:
                        while True:
                            try:
                                await run_live(websocket, q)
                                log.info("live session ended cleanly; reconnecting")
                            except asyncio.CancelledError:
                                break
                            except Exception as e:
                                log.exception("live session error; reconnecting in 2s")
                                try:
                                    await websocket.send_json({"type": "error", "detail": f"live: {e}"})
                                except Exception:
                                    pass
                                await asyncio.sleep(2)
                            # Drain stale activity_start/end signals before reconnect
                            while not q.empty():
                                try:
                                    q.get_nowait()
                                except asyncio.QueueEmpty:
                                    break

                    live["task"] = asyncio.create_task(_runner())
                    log.info("live_start")

            elif mtype == "live_stop":
                log.info("live_stop")
                await _stop_live(live, websocket)

            elif mtype in ("talk_start", "talk_end"):
                q = live.get("queue")
                if q is not None:
                    q.put_nowait("start" if mtype == "talk_start" else "end")

            elif mtype == "frame":
                try:
                    data = _decode_frame(msg.get("data", ""))
                except Exception:
                    data = b""
                nbytes = len(data)
                frames += 1
                total_bytes += nbytes
                if data:
                    (DATA_DIR / "last_frame.jpg").write_bytes(data)
                log.info("frame #%d  %d bytes  (total %.1f KB)", frames, nbytes, total_bytes / 1024)
                await websocket.send_json(
                    {"type": "ack", "frame": frames, "bytes": nbytes, "ts": msg.get("ts")}
                )

            elif mtype == "analyze":
                try:
                    reason = _flash_blocked()
                    if reason:
                        await websocket.send_json({"type": "error", "detail": reason})
                        continue
                    data = _decode_frame(msg.get("data", ""))
                    _charge_flash()
                    log.info("analyze: %d bytes -> Flash #%d/%d (%s)", len(data), _flash_calls_today, FLASH_DAILY_BUDGET, perception.VISION_MODEL)
                    obs = await asyncio.to_thread(perception.analyze_frame, data)
                    log.info("observation (%dms): %s @ %s", obs["latency_ms"], obs["objects"], obs["location_label"])
                    await websocket.send_json({"type": "observation", **obs})
                except Exception as e:
                    log.exception("analyze failed")
                    await websocket.send_json({"type": "error", "detail": f"analyze failed: {e}"})

            elif mtype == "ping":
                await websocket.send_json({"type": "pong"})

            else:
                await websocket.send_json({"type": "error", "detail": "unknown message type"})

    except WebSocketDisconnect:
        pass
    finally:
        await _stop_live(live, websocket)
        await _stop_ingest(ingest)
        log.info("WS disconnected from %s after %d frames (%.1f KB)", peer, frames, total_bytes / 1024)


# ---------------------------------------------------------------------------
# Static mounts (order matters: specific paths before the catch-all "/")
# ---------------------------------------------------------------------------

app.mount("/thumbnails", StaticFiles(directory=str(THUMBS_DIR)), name="thumbnails")

if DIST_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(DIST_DIR), html=True), name="frontend")
else:
    log.warning("frontend/dist not found - run `npm run build` in frontend/ for the mobile path")

    @app.get("/")
    async def no_build() -> JSONResponse:
        return JSONResponse(
            {
                "status": "backend up, frontend not built",
                "hint": "cd frontend && npm install && npm run build, then reload",
            }
        )
