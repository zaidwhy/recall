<picture>
<source media="(max-width: 600px)" srcset=".github/plate-narrow.svg">
<img src=".github/plate.svg" alt="Recall: Point, ask out loud, and get back the exact frame the camera saw it in. Recall@1 10 of 10; 149 ms median search; local ONNX embeddings. Core strip: 224 commits over 20 weeks, Jun 2026 to Oct 2026." width="100%">
</picture>

# Recall - an AI with a photographic memory of your world

[![CI](https://github.com/zaidwhy/recall/actions/workflows/ci.yml/badge.svg)](https://github.com/zaidwhy/recall/actions/workflows/ci.yml)
![Tests](https://img.shields.io/badge/tests-66%20passed%20offline-brightgreen)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![Node](https://img.shields.io/badge/node-18%2B-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Point your phone camera at your space. Ask out loud "where did I leave my keys?" and get a spoken answer with the exact frame it saw them in.

<img src="docs/see-then-ask.svg" alt="Recall in one picture. See loop: a frame every 2 seconds; only frames with mean pixel difference of at least 12, and at most one vision call every 120 seconds, go to Gemini Flash, whose description is embedded locally into ChromaDB. Ask loop: hold to ask, Gemini Live calls the recall_memory tool, which takes 9 semantic candidates plus exact object-name matches, re-ranks by distance plus 0.25 times log of one plus hours ago, and keeps the top 3. If the top match is within distance 1.4 you hear the location and see its frame; otherwise no frame is shown and the model is instructed to say it has not seen it yet." width="100%">

Built on Gemini Live (push-to-talk voice), Gemini Flash (always-on vision), and a local ChromaDB vector store for offline semantic recall.

**Live:** [recall-o9hg.onrender.com](https://recall-o9hg.onrender.com) (Render free tier - cold start after ~15 min idle). Every route, including `/health`, requires a token by design; a browser without the token gets a short "this instance is private" page with status 401, and API clients get a JSON 401; either means the service is up, not down. Free tier has no persistent disk, so memories reset on redeploy or after a spin-down.

<p align="center"><img src="docs/screenshots/start-screen.png" width="420" alt="Recall start screen - see once, remember always"></p>

---

## How it works

```
┌──────────────────────────────────────────────────────────────────┐
│  Phone (HTTPS via cloudflared)                                   │
│                                                                  │
│  [Camera] ──2s frames──► [WebSocket] ──► [FastAPI backend]       │
│                                               │                  │
│                              ┌────────────────┴──────────────┐   │
│                              │  Ingestion pipeline           │   │
│                              │  has_scene_changed()          │   │
│                              │   └─ pixel diff (numpy)       │   │
│                              │  analyze_frame()              │   │
│                              │   └─ Gemini Flash (vision)    │   │
│                              │  log_observation()            │   │
│                              │   └─ ChromaDB (local)         │   │
│                              └───────────────────────────────┘   │
│                                               │                  │
│  [Hold to ask]    ──mic audio──► [Gemini Live session]           │
│                                   └─ recall_memory() tool        │
│                                       └─ ChromaDB search         │
│                                           └─ spoken answer +     │
│                                              spotlight card       │
└──────────────────────────────────────────────────────────────────┘
```

- **Ingestion**: frames are pixel-diff'd against the last accepted scene; only changed scenes hit the vision API - prevents burning the free-tier quota on static views
- **Recall**: Gemini Live calls `recall_memory(query)` as a function; ChromaDB returns top-9 candidates, re-ranked with time decay (`score = distance + 0.25 × log(1 + hours_ago)`), top-3 returned
- **Confidence gate**: matches beyond L2 distance 1.4 are not surfaced - the model says "I haven't seen that yet" rather than hallucinating a location
- **Dedup**: same location seen within 60 s → updates existing memory in-place rather than growing the store
- **Embedding model**: `all-MiniLM-L6-v2` via ChromaDB default - local ONNX, no cloud calls, no cost

---

## Why this isn't just another AI wrapper

Most "AI + camera" projects pipe a frame to a vision model and echo the response. Recall does something different:

1. **Persistent spatial memory.** Descriptions are embedded into a local vector store that survives across sessions. The AI doesn't re-see your room - it *remembers* it.
2. **Time-decay re-ranking.** Recent sightings score higher than old ones. If your keys moved from the kitchen counter to your pocket, the recall reflects that.
3. **Gemini Live function calling.** The voice AI doesn't know where things are - it calls a tool. The tool searches the vector store. This is how you get a reliable answer instead of a hallucinated one.
4. **Free, local embeddings.** ChromaDB's default ONNX model runs entirely on-device. No embedding API. Frames, voice and recalled memories do go to Gemini: see [Privacy](#privacy).
5. **Quota-aware ingestion.** The ingest loop enforces a 120-second minimum between vision API calls and a daily budget, counted in the Debug panel - so a small free quota lasts an entire demo session.

---

## Features

### Live recording experience
- **Auto-start recording** - camera opens and recording begins automatically; no second tap required
- **Scanning indicator** - when a Flash call fires, the recording pill turns blue ("Scanning…") and a sweep overlay appears on the video so you always know when a capture is happening
- **Countdown timer** - pill shows `· 87s` counting down to the next available scan, then `· ready` when the gap has elapsed
- **Budget indicator** - pill turns yellow and shows `· budget full` when the budget is used up; the Debug panel counts calls used (e.g. `4/18 calls`)
- **Dynamic header** - tagline updates live: "scanning…" during a Flash call, "next scan in Xs" between calls

### Memory timeline
- **Grouped by location** - memories are grouped by `location_label` (e.g. "kitchen counter", "desk"), sorted by most recent activity per group
- **Relative timestamps** - cards show "3m ago" / "2h ago" instead of a clock time; updates as you use the app
- **Slide-in animation** - new memory cards animate in from above when they arrive
- **Search** - filter across location, description, and object chips in real time
- **Lightbox** - tap any thumbnail to view it full-screen
- **Chip overflow** - cards with more than 4 object tags show "+N more" to keep cards compact
- **Document title** - browser tab shows `Recall (3)` with the current memory count

### Voice Q&A
- **Push-to-talk** - hold the circular button; release to send. Manual activity detection - no trailing silence required
- **Tap-to-ask** - tap once to start a 7-second auto-timed turn (useful when your hands are occupied)
- **Recalled spotlight** - when Recall finds a match, the exact thumbnail + location + time is surfaced as a card below the transcript
- **Haptic feedback** - phone vibrates when PTT is pressed (where supported)

### Robustness
- **WS reconnect banner** - if the tunnel drops, a yellow banner appears with a one-tap reconnect button
- **Empty recording state** - when recording has started but no scenes exist yet, shows a helpful prompt instead of a blank screen
- **Rate-limit backoff** - on 429 errors the backend parses the retry delay from Gemini's response and sleeps exactly that long
- **Metrics** - `/metrics` (token needed, like every route) gives request counts and times by route, and vision calls by outcome, in the Prometheus text format. It holds no paths, memory ids or search words
- **Daily budget guard** - ingest loop and analyze handler share a counter; stops at 18 calls. The counter is in memory: it resets when the server restarts, not at midnight

---

## Quick start

**Prerequisites:** Python 3.12+, Node 18+, a Gemini API key (free tier, no billing required), cloudflared.

```bash
# 1. Frontend  (once, or after UI changes; the backend looks for the build when it starts)
cd frontend
npm install
npm run build
cd ..

# 2. Backend
python -m venv .venv
.venv\Scripts\activate   # Windows; macOS/Linux: source .venv/bin/activate
pip install -r backend/requirements.txt

# Copy the template, then put your GEMINI_API_KEY in the copy
cp .env.example .env

python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
# First log line should say: Vision model: gemini-3.5-flash-lite | min gap: 120s
# If RECALL_TOKEN isn't set in .env, the next line logs a one-off generated token - copy it.

# 3. Tunnel  (second terminal; gives the phone an HTTPS URL - required for camera + mic)
cloudflared tunnel --url http://localhost:8000
# Open the https://<tunnel>.trycloudflare.com URL and enter the token once - a cookie carries it after that.

# 4. Open the tunnel URL on your phone → Start camera → recording begins automatically
```

> **Free tier note:** Recall stops itself at 18 vision calls. The cap was set for `gemini-2.5-flash`, which allowed 20 a day free; Google retired it on 2026-12-01 and sends its calls to `gemini-3.5-flash-lite`, the default here now. No daily number is published for that model, so check yours in AI Studio. The Debug panel shows how many calls are used. Do **not** enable billing - it removes the free tier.

---

## Eval Results

*Last run: 2026-06-17 - 20 observations (10 targets + 10 distractors)*

| Metric | Value |
|--------|-------|
| Recall@1 | 10/10 (100%) |
| Recall@3 | 10/10 (100%) |
| Median search latency | 149.3 ms |
| P95 search latency | 167.3 ms |
| Corpus | 20 observations |

What this measures: plain vector search over ten hand-written cases plus distractors. It does not run the time-decay re-ranking, object-name match or confidence gate that the app uses, and latency is the search alone, not the time to a spoken answer.

<details>
<summary>Per-case breakdown</summary>

| # | Test case | Query | @1 | @3 | Dist | ms |
|---|-----------|-------|----|----|------|----|
| 1 | keys / kitchen counter | `where are my keys` | ✓ | ✓ | 0.885 | 167.3 |
| 2 | phone charger / bedroom desk | `where is my phone charger` | ✓ | ✓ | 0.893 | 147.9 |
| 3 | passport / desk drawer | `where is my passport` | ✓ | ✓ | 0.943 | 150.7 |
| 4 | laptop / couch | `where did I leave my laptop` | ✓ | ✓ | 1.132 | 143.5 |
| 5 | glasses / bathroom sink | `where are my glasses` | ✓ | ✓ | 0.924 | 152.0 |
| 6 | TV remote / coffee table | `where is the TV remote` | ✓ | ✓ | 0.680 | 145.9 |
| 7 | backpack / front door | `where is my backpack` | ✓ | ✓ | 0.839 | 147.9 |
| 8 | book / nightstand | `where is the book I was reading` | ✓ | ✓ | 1.104 | 144.8 |
| 9 | water bottle / kitchen table | `where did I leave my water bottle` | ✓ | ✓ | 1.062 | 157.8 |
| 10 | headphones / office desk | `where are my headphones` | ✓ | ✓ | 0.840 | 166.9 |

</details>

To reproduce: `python -m eval.benchmark --dry-run` (creates an isolated temp ChromaDB - never touches production data; without the flag it also rewrites this section).

---

## Privacy

What leaves the machine running the backend, when, and to whom:

- **Camera frames, to Gemini Flash:** while recording, each frame that passes the scene-change and quota checks, and any frame you send with **Analyze**. Gemini writes the description, object list and location label that become the memory.
- **Mic audio, to Gemini Live:** during each voice turn.
- **Matching memories, to Gemini Live:** when a voice question triggers a memory search, up to three memories are sent back to the model: location, description, object list and how long ago each was seen. Weak matches are sent too, marked not confident. Asking what Recall has seen sends every stored location label.
- **Phone traffic, through the tunnel:** a frame every 2 seconds while recording, audio, and the memories and thumbnails shown on screen all pass through Cloudflare when you use cloudflared.

What Google keeps from these requests is set by its Gemini API terms, not by this project. On the free tier, which Recall is built for, Google's pricing page says the content is used to improve its products; on a paid key it says it is not (read 2026-12-26).

- **What is stored in `data/`:** memory descriptions, embeddings and thumbnails, on the machine running the backend. The embeddings are never sent to Gemini. On a hosted copy, that machine is the host's server, not yours.
- **Embeddings:** generated locally via ONNX (`all-MiniLM-L6-v2`) - no embedding API calls
- **To delete everything:** `rm -rf data/` - the ChromaDB collection and all thumbnails are gone

---

## Stack

| Layer | Technology |
|-------|-----------|
| Voice | Gemini Live (`gemini-3.1-flash-live-preview`) - push-to-talk, function calling |
| Vision | Gemini Flash (`gemini-3.5-flash-lite`) - structured JSON output, scene analysis |
| Embeddings | `all-MiniLM-L6-v2` via ChromaDB (local ONNX, no API cost) |
| Vector store | ChromaDB (persistent local store, L2 distance, time-decay re-ranking) |
| Backend | FastAPI + WebSocket (single server for both frontend and WS) |
| Frontend | React 18 + Vite 6, built once and served by the backend from `frontend/dist` |
| Tunnel | cloudflared (HTTPS for phone camera + mic permissions) |

---

## Project status

| Week | Focus | Status |
|------|-------|--------|
| 1 | Camera → vision → push-to-talk voice round-trip | ✅ Done |
| 2 | Always-on ingestion → ChromaDB → timeline UI | ✅ Done |
| 3 | `recall_memory` tool → spoken recall + spotlight card | ✅ Done |
| 4 | `eval/benchmark.py` → recall@1/@3 + latency report | ✅ Done |
| 5 | UI polish - PTT button, tap-to-ask, search, groups, lightbox | ✅ Done |
| 6 | Live scanning indicator, countdown timer, auto-record, budget UI, relative time, animations | ✅ Done |
| 7 | Demo video + LinkedIn build-in-public series | ⬜ Planned |

---

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). The short version: tests stay offline (no
`GEMINI_API_KEY` required to run `pytest tests/ -q`), and the vision-quota / rate-limit
guards in `backend/` are load-bearing - do not relax them without updating the tests
that pin their behavior.

## License

[MIT](LICENSE).

---

<sub>One plate from the survey at [github.com/zaidwhy](https://github.com/zaidwhy). The strip on the plate above is this repository's own commit history, one band per week.</sub>
