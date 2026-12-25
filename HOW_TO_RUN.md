# How to Run Recall

Three terminals, in this order. Wait for each to be up before starting the next.

## Terminal 1 - build the frontend (once, or after UI changes)

```powershell
cd C:\Users\Asus\projects\recall\frontend
npm run build
```

The FastAPI backend serves the built files, so there is no separate dev server to keep running.

## Terminal 2 - start the backend

```powershell
cd C:\Users\Asus\projects\recall
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

The first log line should read: `Vision model: gemini-3.5-flash-lite | min gap between Flash calls: 120s`.
If `RECALL_TOKEN` isn't set in `.env`, a second line logs a one-off generated token for this run -
copy it, since every route (and the tunnel) now requires it.

## Terminal 3 - tunnel (HTTPS for the phone)

```powershell
$env:PATH += ";C:\Program Files (x86)\cloudflared"
cloudflared tunnel --url http://localhost:8000
```

cloudflared prints an `https://*.trycloudflare.com` URL. Open that URL on your phone: the camera and mic permissions require HTTPS, which is the whole reason the tunnel exists.

## On the phone

1. Open the tunnel URL with `?token=<RECALL_TOKEN>` appended, once - a cookie carries the token
   for later visits from that browser (the tunnel is public, so every route now checks it).
2. Tap **Start camera**. Recording begins automatically.
3. Point the camera around the room. The pill shows when a scan fires; the Debug panel shows how many vision calls are used.
4. Hold the circular button and ask out loud, e.g. "where did I leave my keys?" Release to send.

## Notes

- The ingest loop stops at 18 vision calls. That cap dates from `gemini-2.5-flash`, which allowed 20 a day free and was retired on 2026-12-01; Google publishes no daily number for `gemini-3.5-flash-lite`, so check yours in AI Studio. Google's quota resets at midnight; Recall's own counter resets only when the server restarts, so restart it for a new day's calls. Do not enable billing: it removes the free tier.
- To wipe all memories: delete the `data/` folder.
- Eval: `python -m eval.benchmark` (uses an isolated temp ChromaDB, never touches `data/`).
