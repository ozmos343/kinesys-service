"""kinesys service — upload a track, get a kinetic typography lyric
video back. Slice 1 (Dec 7, 2026): one user, one track, end to end.
No login (Discord OAuth is a later slice), no community features.

Endpoints:
  GET  /                    — the upload page (drag-and-drop + picker)
  GET  /health              — {"ok": true, ...}
  POST /jobs                — multipart: audio (required), lyrics
                             (optional but strongly recommended),
                             play (.play, optional),
                             strat (.strat, optional), title (optional),
                             assets (0.9.8: video files for section
                             backgrounds, stored in input/assets/ by
                             bare filename)
                             -> 202 {"job_id", "status": "queued"}.
                             No lyrics means the lyric lines are
                             built from whisper's own transcription
                             (marked auto_transcribed, unreliable —
                             the upload page warns up front).
                             A .play/.strat that fails DSL validation
                             is rejected here with 400 carrying the
                             same errors POST /dsl/validate returns —
                             no job is created and nothing is
                             transcribed. No play/strat means the job
                             proceeds exactly as before.
  POST /jobs/{id}/assets     — (0.9.8) multipart: assets — add video
                             footage to an existing job (409 while it
                             is rendering). A playbook's `background`
                             names an asset by bare filename; the
                             renderer resolves it from input/assets/.
  GET  /jobs/{id}/assets     — (0.9.8) the job's assets (name, bytes).
  POST /jobs/{id}/render     — {playbook_dsl?, strategies?, width?,
                             height?, fps?} ->
                             202, renders the job's current playbook
                             (manual render, Dec 8, 2026: nothing
                             renders automatically anymore). The job
                             must be ready_to_render (or done, for a
                             re-render). strategies are [{name, dsl}]
                             — each compiled here, workspace-first at
                             render time. No playbook means the
                             staged default plan renders. width/
                             height/fps (0.9.8) override the plan's
                             `output` for this render only.
  GET  /jobs                — list of jobs (id, title, status)
  GET  /jobs/{id}           — status.json for the job
  GET  /jobs/{id}/video     — the finished mp4 (409 until done)
  GET  /jobs/{id}/timings   — word timings JSON
  GET  /jobs/{id}/alignment — line alignment JSON
  GET  /jobs/{id}/plan      — staging plan JSON (compiled DSL or default)
  POST /dsl/validate        — {dsl, seed?, user_id?, guild_id?} ->
                             always 200 {valid, layers, errors,
                             warnings, normalized}
  POST /builder/chat        — conversational builder turn: {job_id?
                             or song?, messages, playbook?} -> {reply,
                             draft_dsl, valid, errors, warnings, model,
                             attempts, normalized, tools_used, apply_mode,
                             apply_mode_source}. Draft-only: the
                             endpoint never renders or submits a job.
                             playbook is the user's current sections
                             (initial context, 1-based ranges +
                             strategies); apply_mode is the model's own
                             replace/merge decision via the
                             set_apply_mode tool ("tool"), the fallback
                             ("default": merge over an existing playbook,
                             replace over an empty one), or "ask" when
                             the model asked a clarifying question
                             instead of drafting (no draft that turn).
  GET  /prims               — the 10 layer-0 prims with attributes,
                             defaults, ranges, units, DSL syntax
  GET  /strategies          — the system library, compiled live from
                             dsl/system/*.strat (never hardcoded)

Pipeline per job: transcribe (faster-whisper small) -> align lyrics
-> staging plan (DSL compile when a .play/.strat was given, else the
default fly-in/scale plan) -> READY_TO_RENDER. Rendering is manual
(Dec 8, 2026): POST /jobs/{id}/render with the playground's
playbook, then render frames -> mux 1024x1024 h264. See worker.py
and pipeline/. Jobs run one at a time on the box.

Transcription cache (Dec 7, 2026): the uploaded audio is SHA256'd
while it streams to disk and the hash is stored in job.json. The
worker looks the hash up in data/transcriptions.db (see
pipeline/transcription_cache.py) and skips re-transcribing an audio
it has already done — the same audio always yields the same timings.
"""
import asyncio
import hashlib
import json
import os
import time
import uuid

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, Response,
                              StreamingResponse)
from pydantic import BaseModel
from typing import Any, Optional

import worker

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("KINESYS_DATA_DIR",
                          os.path.join(HERE, "data"))
JOBS_DIR = os.path.join(DATA_DIR, "jobs")
STATIC_DIR = os.path.join(HERE, "static")

AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac", ".opus"}
MAX_AUDIO_BYTES = 100 * 1024 * 1024

# (0.9.8) job assets: video footage for section backgrounds. A
# playbook names an asset by its bare filename and the renderer
# resolves it from the job's input/assets/ — so the asset must be a
# video file, at most 500MB each, at most 10 per job, and never a
# path (the same bare-filename rule the DSL enforces).
VIDEO_ASSET_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
MAX_ASSET_BYTES = 500 * 1024 * 1024
MAX_ASSETS = 10

app = FastAPI(title="kinesys service", version="0.9.8")

# The playground (kinesys.casuconsulto.click) reads job data
# cross-origin: the song payload, the audio, and the job status it
# polls for the timeline. CORS is scoped to exactly those GETs —
# plus, since Dec 8 2026, the two cross-origin WRITES the
# playground itself performs: POST /jobs (the upload page lives
# on kinesys.casuconsulto.click now) and POST /jobs/{id}/render
# (the playground's render button). Both writes, like the builder
# chat, carry CORS headers only for the playground's own origin —
# never "*". Any other origin gets no CORS headers (a browser
# blocks the call); curl still works, same as unauthenticated
# POST /jobs.
import re as _re
_CORS_PATHS = (_re.compile(r"^/jobs/[^/]+$"),
               _re.compile(r"^/jobs/[^/]+/song$"),
               _re.compile(r"^/jobs/[^/]+/audio$"),
               _re.compile(r"^/jobs/[^/]+/log$"),
               _re.compile(r"^/jobs/[^/]+/log/stream$"))
_CORS_WRITE_PATHS = (_re.compile(r"^/jobs$"),
                     _re.compile(r"^/jobs/[^/]+/render$"))

# The builder chat is a cross-origin write, not a read: the
# playground POSTs to it, so the preflight and the response carry
# CORS headers only for the playground's own origin — never "*".
# Any other origin gets no CORS headers (a browser blocks the
# call); curl still works, same as unauthenticated POST /jobs.
_BUILDER_PATH = _re.compile(r"^/builder/chat$")
_PLAYGROUND_ORIGIN = "https://kinesys.casuconsulto.click"


@app.middleware("http")
async def _cors_playground_reads(request, call_next):
    _is_write = (_BUILDER_PATH.match(request.url.path) is not None
                 or any(p.match(request.url.path)
                        for p in _CORS_WRITE_PATHS))
    if (request.method in ("POST", "OPTIONS")
            and _is_write
            and request.headers.get("origin") == _PLAYGROUND_ORIGIN):
        if request.method == "OPTIONS":
            from fastapi.responses import Response as _Response
            return _Response(
                status_code=204,
                headers={"Access-Control-Allow-Origin": _PLAYGROUND_ORIGIN,
                         "Access-Control-Allow-Methods": "POST, OPTIONS",
                         "Access-Control-Allow-Headers": "content-type",
                         "Access-Control-Max-Age": "86400"})
        response = await call_next(request)
        response.headers["Access-Control-Allow-Origin"] = _PLAYGROUND_ORIGIN
        return response
    if (request.method in ("GET", "OPTIONS")
            and any(p.match(request.url.path) for p in _CORS_PATHS)):
        if request.method == "OPTIONS":
            from fastapi.responses import Response as _Response
            return _Response(
                status_code=204,
                headers={"Access-Control-Allow-Origin": "*",
                         "Access-Control-Allow-Methods": "GET, OPTIONS",
                         "Access-Control-Max-Age": "86400"})
        response = await call_next(request)
        response.headers["Access-Control-Allow-Origin"] = "*"
        return response
    return await call_next(request)


# Where "open in composer" goes: the playground playbook with this
# job loaded (?job=<id> fetches the song payload from this service).
COMPOSER_BASE = "https://kinesys.casuconsulto.click/playground"
SERVICE_BASE = "https://api.casuconsulto.click:8001"

# The 10 layer-0 prims (design doc layer 0): one entry each with the
# attribute's meaning, unit, range, default, and DSL syntax. This is
# the registry the DSL editor reads — the single source for
# autocomplete/docs, after the gigglebitch plan's GET
# /builder/primitives (here it is GET /prims).
PRIMS = [
    {"name": "position",
     "description": "pixel offset from the element's slot; the tween "
                    "moves the element from the from-offset to the "
                    "to-offset",
     "unit": "px (or % of the 1024px frame)",
     "range": None,
     "default": "0px -> 0px (no movement)",
     "duration_default": "fixed 0.3s",
     "dsl_syntax": "position: y +180px -> 0px, 0.3s fixed, ease-out-cubic"},
    {"name": "scale",
     "description": "uniform multiplier on the element's settled size",
     "unit": "ratio",
     "range": "> 0 (no cap)",
     "default": "1.0",
     "duration_default": "fixed 0.35s",
     "dsl_syntax": "scale: 1.4 -> 1.0, 0.35s fixed, ease-out-back"},
    {"name": "rotation",
     "description": "degrees, about the element centre; a pivot "
                    "makes it a swing — an external pivot rotates the "
                    "element about that point",
     "unit": "deg",
     "range": None,
     "default": "0deg",
     "duration_default": "fixed 0.35s",
     "dsl_syntax": "rotation: pivot (50%, -120%), -38deg -> 0deg, "
                   "0.35s fixed, ease-out-back"},
    {"name": "opacity",
     "description": "how visible the element is; 0 is invisible, "
                    "1 is solid",
     "unit": "ratio 0..1",
     "range": [0, 1],
     "default": "1.0",
     "duration_default": "stretch",
     "dsl_syntax": "opacity: 0 -> 1, stretch"},
    {"name": "color",
     "description": "text colour; the text image is re-rendered "
                    "through the tween",
     "unit": "hex #rrggbb or white/black/gold/green/pink/cyan",
     "range": None,
     "default": "white",
     "duration_default": "fixed 0.08s",
     "dsl_syntax": "color: white -> #00ff66, 0.2s fixed"},
    {"name": "blur",
     "description": "gaussian blur radius; a blur-to-sharp entrance "
                    "snaps into focus",
     "unit": "px",
     "range": ">= 0",
     "default": "0px",
     "duration_default": "fixed 0.15s",
     "dsl_syntax": "blur: 8px -> 0px, 0.3s fixed"},
    {"name": "tracking",
     "description": "uniform letter spacing; a tracking spread opens "
                    "the letters up and closes them again",
     "unit": "px",
     "range": None,
     "default": "0px",
     "duration_default": "stretch",
     "dsl_syntax": "tracking: 0px -> 26px, stretch"},
    {"name": "kerning",
     "description": "spacing for one letter pair (e.g. \"av\"); "
                    "without a pair it is uniform spacing, i.e. "
                    "tracking",
     "unit": "px",
     "range": None,
     "default": "0px",
     "duration_default": "stretch",
     "dsl_syntax": "kerning: pair \"av\", 0px -> -2px, stretch"},
    {"name": "skew",
     "description": "shear angle; strongest at character level",
     "unit": "deg",
     "range": None,
     "default": "0deg",
     "duration_default": "fixed 0.3s",
     "dsl_syntax": "skew: -12deg -> 0deg, 0.3s fixed"},
    {"name": "content",
     "description": "discrete text substitution — swap the whole text "
                    "at a time, or replace a substring (morph "
                    "animates only what changed, char by char; the "
                    "renderer renders a morph as a swap)",
     "unit": "text",
     "range": None,
     "default": None,
     "duration_default": "fixed 0.1s",
     "dsl_syntax": "content: swap to \"text\" | content: replace "
                   "\"old\" with \"new\" [morph chars]"},
]

EASINGS = ["linear", "ease_out_quad", "ease_out_cubic",
           "ease_in_out_cubic", "ease_out_back"]


@app.on_event("startup")
def _startup():
    os.makedirs(JOBS_DIR, exist_ok=True)
    worker.mark_interrupted_failed()
    worker.start_worker()


@app.get("/health")
def health():
    """GET /health — liveness, service version, and queue depth.

    The queue depth is the one operational signal worth exposing:
    jobs run one at a time, so it says how long a new job waits.
    """
    return {"ok": True, "service": "kinesys", "version": "0.9.8",
            "queue": worker._job_queue.qsize()}


# ---- Pubsub: SSE event stream + cache reads (Dec 7, 2026) ----
#
# The WhisperX align step runs on the VM, not the box: the box
# cannot reach the VM (no ingress — the tunnel takes no inbound
# connections), but the VM can reach the box. So the VM opens a
# persistent connection OUT to this endpoint and the box streams
# events down it (SSE, not websockets: one-way, plain HTTP, and the
# VM acts back over the regular API). The subscriber runs the
# WhisperX model and returns finished aligned timings; the box
# owns the guard, the merge, and the storage (see
# pipeline/transcription_cache.py).
#
# Events live in a durable sqlite log (events table), not memory:
# a subscriber resubscribing with Last-Event-ID (header or
# ?last_event_id=) gets every event it missed, and a service
# restart does not lose the log. The stream also carries a
# heartbeat comment so proxies do not kill an idle connection.
# Caddy must not buffer this route (flush_interval -1 on the :8001
# reverse_proxy block) or events stall behind the proxy buffer.

def _cache_db_path():
    from transcription_cache import default_db_path
    return default_db_path()


@app.get("/events")
async def events(request: Request, last_event_id: int = 0):
    """Stream transcription-cached events as SSE. `last_event_id`
    (query param, or the Last-Event-ID header a browser sends on
    reconnect) replays every missed event first, then the stream
    stays open and pushes new events as they land."""
    header_id = request.headers.get("last-event-id")
    if header_id is not None:
        try:
            last_event_id = int(header_id)
        except ValueError:
            pass
    db_path = _cache_db_path()

    async def gen():
        from transcription_cache import list_events_since
        last = last_event_id
        heartbeat_at = time.time()
        try:
            while True:
                for ev in list_events_since(db_path, last):
                    payload = {"audio_sha256": ev["audio_sha256"],
                               "prompt_sha256": ev["prompt_sha256"],
                               **ev["payload"]}
                    yield (f"id: {ev['id']}\n"
                           f"event: {ev['type']}\n"
                           f"data: {json.dumps(payload)}\n\n")
                    last = ev["id"]
                if time.time() - heartbeat_at >= 15:
                    yield ": ping\n\n"
                    heartbeat_at = time.time()
                await asyncio.sleep(1)
        except (asyncio.CancelledError, GeneratorExit):
            return

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache",
                 "X-Accel-Buffering": "no",
                 "Connection": "keep-alive"})


def _find_job_audio(audio_sha256):
    """Find a stored job audio file by its SHA256 (the job's
    job.json carries the hash). Returns the path or None."""
    if not os.path.isdir(JOBS_DIR):
        return None
    for job_id in os.listdir(JOBS_DIR):
        try:
            with open(os.path.join(JOBS_DIR, job_id, "job.json")) as f:
                job = json.load(f)
        except (OSError, ValueError):
            continue
        if job.get("audio_sha256") != audio_sha256:
            continue
        path = os.path.join(JOBS_DIR, job_id, "input",
                            job.get("audio_file", ""))
        if os.path.exists(path):
            return path
    return None


@app.get("/cache/audio/{audio_sha256}")
def get_cache_audio(audio_sha256: str):
    """The stored audio bytes for a SHA256 — what the VM align
    step needs alongside the timings. Read-only."""
    path = _find_job_audio(audio_sha256)
    if path is None:
        raise HTTPException(404, f"no audio for sha {audio_sha256}")
    ext = os.path.splitext(path)[1].lower()
    media = {".mp3": "audio/mpeg", ".wav": "audio/wav",
             ".m4a": "audio/mp4", ".flac": "audio/flac",
             ".ogg": "audio/ogg", ".aac": "audio/aac",
             ".opus": "audio/opus"}.get(ext, "audio/mpeg")
    return FileResponse(path, media_type=media,
                        filename=f"{audio_sha256}{ext}")


@app.get("/cache/timings/{audio_sha256}/{prompt_sha256}")
def get_cache_timings(audio_sha256: str, prompt_sha256: str):
    """The stored original transcription for a cache key,
    verbatim. Read-only."""
    from transcription_cache import lookup_raw
    text, _ = lookup_raw(_cache_db_path(), audio_sha256, prompt_sha256)
    if text is None:
        raise HTTPException(
            404, f"no transcription for {audio_sha256[:12]}...")
    return json.loads(text)


@app.get("/cache/aligned/{audio_sha256}/{prompt_sha256}")
def get_cache_aligned(audio_sha256: str, prompt_sha256: str):
    """Aligned timings + provenance for a key, or 404 when the key
    has not been aligned yet. The subscriber checks this before
    doing any work, so an aligned row is never re-aligned."""
    from transcription_cache import lookup_aligned
    text, prov = lookup_aligned(_cache_db_path(), audio_sha256,
                                prompt_sha256)
    if text is None:
        raise HTTPException(
            404, f"no aligned timings for {audio_sha256[:12]}...")
    return {"aligned": True, "provenance": prov,
            "timings": json.loads(text)}


@app.get("/cache/unaligned")
def get_cache_unaligned():
    """Keys with a transcription but no aligned timings — the
    subscriber's catch-up source on (re)connect, covering rows
    that predate the event log (e.g. backfilled rows) and events
    missed while it was down. Read-only."""
    from transcription_cache import list_unaligned
    return {"unaligned": list_unaligned(_cache_db_path())}


class AlignedBody(BaseModel):
    """POST /cache/aligned body: finished WhisperX aligned timings
    from the VM subscriber, plus provenance (source/model/runtime).
    The guard/merge/storage happen server-side in the handler.
    """
    aligned: dict
    aligned_from: Optional[str] = None
    align_model: Optional[str] = None
    align_runtime_s: Optional[float] = None


@app.post("/cache/aligned/{audio_sha256}/{prompt_sha256}")
def post_cache_aligned(audio_sha256: str, prompt_sha256: str,
                       body: AlignedBody):
    """Receive finished aligned timings from the VM. The guard,
    the merge, and the storage all happen HERE, server-side — the
    VM returns raw aligned timings and owns nothing else. Words
    the aligner dropped keep their original timings (the guard
    pairs by text); a submission is rejected (400) only when
    fewer than half the original words find a counterpart. The
    original row is untouched either way. This endpoint is
    unauthenticated, like POST /jobs — the service has no auth in
    this slice, and the same trust model applies."""
    from transcription_cache import store_aligned
    ok, info = store_aligned(
        _cache_db_path(), audio_sha256, prompt_sha256, body.aligned,
        aligned_from=body.aligned_from or "whisperx-align-only",
        align_model=body.align_model or "",
        align_runtime_s=body.align_runtime_s)
    if not ok:
        raise HTTPException(400, detail=info)
    return {"ok": True, "aligned": True,
            "guarded_words": info["guarded_words"],
            "guarded_details": info["guarded_details"],
            "dropped_words": info["dropped_words"],
            "dropped_details": info["dropped_details"]}


@app.get("/", response_class=HTMLResponse)
def index():
    """GET / — the upload page, at the root on purpose (0.9.0).

    The root IS the upload page: no redirect to a /playground path
    and no api-host:port link to send anyone — the bare service URL
    is the thing you hand out. Uploading prepares the job
    (transcribe -> align -> stage); nothing renders until the
    playground's render button calls POST /jobs/{id}/render.
    """
    with open(os.path.join(STATIC_DIR, "index.html")) as f:
        return f.read()


@app.get("/jobs")
def list_jobs():
    """GET /jobs — every job's id/title/status/stage/created_at,
    read from each job's status.json. No auth in this slice.
    """
    out = []
    if os.path.isdir(JOBS_DIR):
        for job_id in sorted(os.listdir(JOBS_DIR)):
            st = worker.read_status(job_id)
            if st:
                out.append({"id": job_id, "title": st.get("title"),
                            "status": st.get("status"),
                            "stage": st.get("stage"),
                            "created_at": st.get("created_at")})
    return {"jobs": out}


@app.post("/jobs", status_code=202)
async def create_job(
        audio: UploadFile = File(...),
        lyrics: UploadFile = File(None),
        play: UploadFile = File(None),
        strat: UploadFile = File(None),
        assets: Optional[list[UploadFile]] = File(None),
        title: str = Form(None)):
    """POST /jobs — create and queue a prepare job. 202 {job_id}.

    Multipart: audio (required, <=100MB), lyrics (optional but
    strongly recommended — without a sheet the lyric lines are built
    from whisper's own transcription and marked auto_transcribed,
    which is unreliable; the upload page warns up front), play/strat
    (optional DSL, validated here so a bad file 400s before any job
    exists), assets (0.9.8 background footage, by bare filename),
    title. The audio is SHA256'd while streaming to disk for the
    transcription cache. Prepare only: the job rests in
    ready_to_render; rendering is manual via POST /jobs/{id}/render.
    """
    audio_ext = os.path.splitext(audio.filename or "")[1].lower()
    if audio_ext not in AUDIO_EXTS:
        raise HTTPException(
            400, f"audio must be one of {sorted(AUDIO_EXTS)}, "
                 f"got {audio.filename!r}")
    # Upload-time DSL validation (Dec 7, 2026): a bad .play/.strat
    # fails here, before any job exists and before anything is
    # transcribed — the same check POST /dsl/validate runs (see
    # _validate_dsl), play first then strat, so the two can never
    # drift apart. An empty file counts as no file, as before. The
    # 400 detail is the validation result itself, plus which file
    # failed, so a client can show the errors verbatim. Staging-time
    # validation in worker._stage_plan stays as the backstop.
    dsl_uploads = []
    for up, name in ((play, "play.play"), (strat, "strat.strat")):
        if up is not None and up.filename:
            data = await up.read()
            if data.strip():
                dsl_uploads.append((name, data))
    for name, data in dsl_uploads:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(400, detail={
                "valid": False, "layers": 0,
                "errors": [f"{name}: not utf-8 text"],
                "warnings": [], "normalized": None, "file": name})
        result = _validate_dsl(text)
        if not result["valid"]:
            raise HTTPException(400, detail={**result, "file": name})
    job_id = uuid.uuid4().hex[:12]
    job_dir = os.path.join(JOBS_DIR, job_id)
    input_dir = os.path.join(job_dir, "input")
    os.makedirs(input_dir, exist_ok=True)
    try:
        audio_path = os.path.join(input_dir, "audio" + audio_ext)
        size = 0
        hasher = hashlib.sha256()
        with open(audio_path, "wb") as f:
            while True:
                chunk = await audio.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_AUDIO_BYTES:
                    raise HTTPException(400, "audio over 100MB cap")
                hasher.update(chunk)
                f.write(chunk)
        if size == 0:
            raise HTTPException(400, "audio file is empty")
        # Lyrics are optional (Dec 8, 2026): strongly recommended
        # on the upload page, but a job without them still runs —
        # the worker builds the lyric lines from whisper's own
        # transcription and marks the job auto_transcribed. An
        # empty lyrics file counts as no lyrics, same as no file.
        lyrics_text = None
        if lyrics is not None and lyrics.filename:
            lyrics_bytes = await lyrics.read()
            if lyrics_bytes.strip():
                try:
                    lyrics_text = lyrics_bytes.decode("utf-8")
                except UnicodeDecodeError:
                    raise HTTPException(400, "lyrics must be utf-8 text")
                with open(os.path.join(input_dir, "lyrics.txt"), "w") as f:
                    f.write(lyrics_text)
        for name, data in dsl_uploads:
            with open(os.path.join(input_dir, name), "wb") as f:
                f.write(data)
        # (0.9.8) job assets: video footage for section backgrounds,
        # stored in input/assets/ by bare filename. Streamed to disk
        # in 1MB chunks like the audio — a 500MB asset must never sit
        # whole in memory on the t3.micro. A bad asset 400s before
        # the job is enqueued, so no job is created for it.
        asset_names = []
        if assets:
            if len(assets) > MAX_ASSETS:
                raise HTTPException(
                    400, f"at most {MAX_ASSETS} assets per job")
            assets_dir = os.path.join(input_dir, "assets")
            os.makedirs(assets_dir, exist_ok=True)
            for up in assets:
                if not up.filename:
                    continue
                asset_names.append(
                    await _store_asset(assets_dir, up, asset_names))
        job_title = title or os.path.splitext(audio.filename or "untitled")[0]
        # The cache key's prompt hash, recorded at upload: the
        # worker and the song payload both use this instead of
        # recomputing it from lyrics.txt — for a lyrics-less job
        # the prompt is empty, and lyrics.txt afterwards holds
        # whisper's segments, whose hash would be a different key.
        from transcribe_upload import clean_prompt
        from transcription_cache import prompt_sha256
        job = {"id": job_id, "title": job_title,
               "audio_file": "audio" + audio_ext,
               "audio_bytes": size,
               "audio_sha256": hasher.hexdigest(),
               "prompt_sha256": prompt_sha256(
                   clean_prompt(lyrics_text) if lyrics_text else ""),
               "lyrics_provided": lyrics_text is not None,
               "auto_transcribed": lyrics_text is None,
               "assets": asset_names,
               "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                           time.gmtime())}
        with open(os.path.join(job_dir, "job.json"), "w") as f:
            json.dump(job, f, indent=1)
        status = {"id": job_id, "title": job_title, "status": "queued",
                  "stage": "queued", "created_at": job["created_at"],
                  "updated_at": job["created_at"],
                  "auto_transcribed": job["auto_transcribed"],
                  "assets": asset_names,
                  "lyrics_source": ("lyric-sheet"
                                    if job["lyrics_provided"]
                                    else "auto-transcription")}
        with open(os.path.join(job_dir, "status.json"), "w") as f:
            json.dump(status, f, indent=1)
        with open(os.path.join(job_dir, "log.txt"), "w") as f:
            f.write(f"job {job_id} created: {job_title}\n")
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — a bad upload must 400, not 500
        raise HTTPException(400, f"could not store upload: {exc}")
    worker.enqueue(job_id)
    return {"job_id": job_id, "status": "queued"}


def _job_or_404(job_id):
    st = worker.read_status(job_id)
    if st is None:
        raise HTTPException(404, f"no job {job_id}")
    return st


def _safe_asset_name(filename):
    """(0.9.8) an asset is named by its bare filename — the same
    rule the DSL enforces on `background` names, so an uploaded
    asset is always nameable in a playbook. A path is rejected,
    not silently re-based: a silently renamed asset would leave
    the playbook naming a file that is not there."""
    name = filename or ""
    if not name or name in (".", "..") or "/" in name \
            or "\\" in name or name.startswith("."):
        raise HTTPException(
            400, f"asset name {filename!r} is not a bare filename — "
                 "upload the file itself, not a path")
    return name


async def _store_asset(assets_dir, up, taken_names):
    """(0.9.8) store one uploaded asset in the job's assets dir,
    streamed in 1MB chunks. Returns the stored bare name. A bad
    asset (wrong type, empty, over the 500MB cap, duplicate name)
    400s and leaves no partial file behind."""
    name = _safe_asset_name(up.filename)
    ext = os.path.splitext(name)[1].lower()
    if ext not in VIDEO_ASSET_EXTS:
        raise HTTPException(
            400, f"asset {name!r} is not a video file — assets must "
                 f"be one of {sorted(VIDEO_ASSET_EXTS)}")
    if name in taken_names:
        raise HTTPException(400, f"duplicate asset name {name!r}")
    path = os.path.join(assets_dir, name)
    size = 0
    try:
        with open(path, "wb") as f:
            while True:
                chunk = await up.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_ASSET_BYTES:
                    raise HTTPException(
                        400, f"asset {name!r} is over the 500MB cap")
                f.write(chunk)
    except HTTPException:
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    if size == 0:
        try:
            os.remove(path)
        except OSError:
            pass
        raise HTTPException(400, f"asset {name!r} is empty")
    return name


@app.post("/jobs/{job_id}/assets", status_code=201)
async def add_job_assets(job_id: str,
                         assets: list[UploadFile] = File(...)):
    """(0.9.8) add video footage to an existing job — for footage
    that arrives after the job was created. 409 while the job is
    rendering (the renderer reads the assets dir); any other state
    is fine, since no prepare stage reads assets. Returns the job's
    full asset list."""
    st = _job_or_404(job_id)
    if st.get("status") == "rendering":
        raise HTTPException(
            409, f"job {job_id} is rendering — add assets once it "
                 "finishes")
    if not assets:
        raise HTTPException(400, "no assets uploaded")
    if len(assets) > MAX_ASSETS:
        raise HTTPException(400, f"at most {MAX_ASSETS} assets per job")
    job_dir = os.path.join(JOBS_DIR, job_id)
    try:
        with open(os.path.join(job_dir, "job.json")) as f:
            job = json.load(f)
    except (OSError, ValueError):
        job = {}
    names = list(job.get("assets") or [])
    if len(names) + len([a for a in assets if a.filename]) > MAX_ASSETS:
        raise HTTPException(
            400, f"at most {MAX_ASSETS} assets per job")
    assets_dir = os.path.join(job_dir, "input", "assets")
    os.makedirs(assets_dir, exist_ok=True)
    try:
        for up in assets:
            if not up.filename:
                continue
            names.append(await _store_asset(assets_dir, up, names))
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — a bad upload must 400
        raise HTTPException(400, f"could not store asset: {exc}")
    job["assets"] = names
    with open(os.path.join(job_dir, "job.json"), "w") as f:
        json.dump(job, f, indent=1)
    st["assets"] = names
    worker._write_status(job_id, st)
    return {"job_id": job_id, "assets": names}


@app.get("/jobs/{job_id}/assets")
def list_job_assets(job_id: str):
    """(0.9.8) the job's assets: the bare names a playbook's
    `background` may name, with sizes."""
    _job_or_404(job_id)
    try:
        with open(os.path.join(JOBS_DIR, job_id, "job.json")) as f:
            job = json.load(f)
    except (OSError, ValueError):
        job = {}
    out = []
    for name in job.get("assets") or []:
        path = os.path.join(JOBS_DIR, job_id, "input", "assets", name)
        out.append({"name": name,
                    "bytes": (os.path.getsize(path)
                              if os.path.exists(path) else None)})
    return {"job_id": job_id, "assets": out}


# ---- Upload status timeline (Dec 7, 2026) ----
#
# The upload page shows six plain-language stages, driven here from
# the real job state — never invented. The mapping:
#   1 uploading           the job exists, so the upload finished
#   2 transcribing        the worker's transcribing stage; detail is
#                         the source (groq / local / cache) + seconds.
#                         Lyrics are already in hand at upload, so
#                         this is timings-only — there is no stage
#                         that waits on transcribing the lyrics.
#   3 timings ready       transcribing finished: N words have times.
#                         This is when the composer can open.
#   4 refining timings    background WhisperX align: active while the
#                         aligned cache row is missing, done when it
#                         lands. It never holds up stage 5 — the
#                         composer opens on standard timings.
#   5 lining up lyrics    the worker's aligning stage (lyric lines
#                         matched to the times).
#   6 refined timings     done when the aligned row exists — the
#                         composer then offers the swap.
# A cache-hit job whose key is already aligned shows 4 and 6 done
# the moment 3 is done. A failed job marks its stage failed.

def _timeline(job_id, status):
    stages = status.get("stages", {})
    counts = status.get("counts", {})
    failed = status.get("status") == "failed"

    def worker_state(name):
        """done / active / failed / pending for a worker stage, from
        its started/finished markers. On failure the failed stage is
        the one started but never finished — status['stage'] is just
        'failed' by then, so the markers are the record."""
        st = stages.get(name, {})
        if "finished" in st:
            return "done"
        if failed and "started" in st:
            return "failed"
        if "started" in st:
            return "active"
        return "pending"

    job = {}
    try:
        with open(os.path.join(JOBS_DIR, job_id, "job.json")) as f:
            job = json.load(f)
    except (OSError, ValueError):
        pass
    aligned = False
    aligned_prov = None
    audio_sha = job.get("audio_sha256")
    if audio_sha:
        try:
            from transcription_cache import (default_db_path,
                                             lookup_aligned,
                                             prompt_sha256)
            from transcribe_upload import clean_prompt
            # The prompt hash recorded at upload (Dec 8, 2026):
            # recomputing it from lyrics.txt would miss for a
            # lyrics-less job, whose lyrics.txt afterwards holds
            # whisper's own segments, not the empty prompt the
            # transcription was cached under.
            prompt_sha = job.get("prompt_sha256")
            if prompt_sha is None:
                with open(os.path.join(JOBS_DIR, job_id, "input",
                                       "lyrics.txt"),
                          encoding="utf-8") as f:
                    prompt_sha = prompt_sha256(clean_prompt(f.read()))
            text, aligned_prov = lookup_aligned(
                default_db_path(), audio_sha, prompt_sha)
            aligned = text is not None
        except Exception:  # noqa: BLE001 — aligned unknown, stay pending
            aligned = False

    tr = stages.get("transcribing", {})
    tr_done = "finished" in tr
    al_done = "finished" in stages.get("aligning", {})

    tr_detail = ""
    if tr.get("source") == "cache":
        tr_detail = "already transcribed — timings from the cache, instant"
        if tr.get("aligned"):
            tr_detail += ", refined timings in hand"
    elif tr.get("source"):
        tr_detail = (f"{tr['source']} · "
                     f"{tr.get('seconds', '?')}s")
    if tr_detail:
        tr_detail += (" — timings only, your lyrics are already in hand"
                      if not status.get("auto_transcribed")
                      else " — timings only, no lyric sheet, so the "
                           "lines are whisper's auto-transcription")

    timeline = [
        {"id": 1, "label": "uploading",
         "detail": (f"{round(job.get('audio_bytes', 0) / 1024)} KB "
                    "received") if job.get("audio_bytes") else "",
         "state": "done"},
        {"id": 2, "label": "transcribing",
         "detail": tr_detail or "turning the audio into words",
         "state": worker_state("transcribing")},
        {"id": 3, "label": "timings ready",
         "detail": (f"{counts.get('words', 0)} words timed"
                    if tr_done else "every word gets a time"),
         "state": "done" if tr_done else "pending"},
        {"id": 4, "label": "refining timings",
         "detail": ("refined timings in hand" if aligned else
                    "tightening the times in the background — "
                    "this never holds up the next step"),
         "state": "done" if aligned else (
             "active" if tr_done else "pending")},
        {"id": 5, "label": "lining up your lyrics",
         "detail": (f"{counts.get('lines', 0)} lines · "
                    f"{counts.get('matched', 0)} matched"
                    if al_done else
                    "matching the times to your lyric sheet"
                    if not status.get("auto_transcribed") else
                    "lining up the auto-transcribed lines"),
         "state": worker_state("aligning")},
        {"id": 6, "label": "refined timings available",
         "detail": (f"whisperx · "
                    f"{(aligned_prov or {}).get('guarded_words', 0)} "
                    "words held at their original time by the guard"
                    if aligned else
                    "the composer will offer the swap when they land"),
         "state": "done" if aligned else "pending"},
    ]
    return {"stages": timeline,
            "composer_url": f"{COMPOSER_BASE}?job={job_id}",
            "composer_ready": tr_done,
            "aligned": aligned}


@app.get("/jobs/{job_id}")
def get_job(job_id: str):
    """GET /jobs/{id} — the job's status.json plus its timeline
    (stage checklist for the upload page). 404 for an unknown job.
    """
    st = _job_or_404(job_id)
    out = dict(st)
    out["timeline"] = _timeline(job_id, st)
    return out


class RenderStrategy(BaseModel):
    """One playground strategy in a render request: name + DSL source."""
    name: str
    dsl: str


class RenderBody(BaseModel):
    """POST /jobs/{id}/render body. All optional: no playbook means
    the staged plan renders; width/height/fps override the playbook
    `output` for this render only (0.9.8).
    """
    playbook_dsl: Optional[str] = None
    strategies: Optional[list[RenderStrategy]] = None
    # (0.9.8) output size for this render only: wins over the
    # playbook's `output`, which wins over the 1024x1024 @ 24fps
    # default. Stored in render_options.json for the worker; a
    # render with no options removes a stale one.
    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[int] = None


@app.post("/jobs/{job_id}/render", status_code=202)
def render_job(job_id: str, body: RenderBody):
    """Manual render (Dec 8, 2026): the playground's render button.
    The job must be ready_to_render (timings + alignment + staging
    in hand) or done (a re-render). The playbook DSL is compiled
    here — a bad playbook 400s before anything is queued — and the
    compiled plan overwrites the staged plan.json; each strategy
    DSL is compiled the same way and stored in
    render_strategies.json, workspace-first at render time. No
    playbook means the staged plan renders (the default
    fly-in/scale driver, or an uploaded .play/.strat). The render
    itself runs on the worker queue, one job at a time, exactly
    like prepare; the playground polls GET /jobs/{id} for
    rendering -> done/failed and then GET /jobs/{id}/video."""
    st = _job_or_404(job_id)
    if st.get("status") not in ("ready_to_render", "done"):
        raise HTTPException(
            409, f"job {job_id} is {st.get('status')} — render only "
                 "once the timings are ready")
    plan = None
    if body.playbook_dsl and body.playbook_dsl.strip():
        result = _validate_dsl(body.playbook_dsl)
        if not result["valid"]:
            raise HTTPException(400, detail=result)
        plan = result["normalized"]
        if plan.get("kind") != "playbook":
            raise HTTPException(400, detail={
                "valid": False, "layers": 0,
                "errors": ["playbook_dsl is not a playbook"],
                "warnings": [], "normalized": None})
    strats = {}
    for s in (body.strategies or []):
        if not s.dsl or not s.dsl.strip():
            continue
        result = _validate_dsl(s.dsl)
        if not result["valid"]:
            raise HTTPException(400, detail={**result, "file": s.name})
        norm = result["normalized"]
        if norm.get("kind") != "strategy":
            raise HTTPException(400, detail={
                "valid": False, "layers": 0,
                "errors": [f"{s.name}: not a strategy"],
                "warnings": [], "normalized": None, "file": s.name})
        strats[norm.get("name") or s.name] = norm
    if plan is not None:
        # Every `use` in the playbook must resolve at render time:
        # a playground strategy, or the system library. Catching
        # an unknown name here 400s with the name in hand, instead
        # of failing the render minutes in.
        from dsl import system_library
        system_names = set(system_library.list_system_strategies())
        norm_names = {n.replace("-", " ") for n in strats}
        norm_names |= {n.replace("-", " ") for n in system_names}
        for use in _plan_uses(plan):
            name = use.get("strategy", "")
            ns = use.get("namespace")
            if ns == "handle":
                raise HTTPException(400, detail={
                    "valid": False, "layers": 0,
                    "errors": [f"use \"@{name}\" has no registry"],
                    "warnings": [], "normalized": None})
            if ns == "system":
                if (name not in system_names
                        and name.replace("-", " ") not in
                        {n.replace("-", " ") for n in system_names}):
                    raise HTTPException(400, detail={
                        "valid": False, "layers": 0,
                        "errors": [f"unknown system strategy \"{name}\""],
                        "warnings": [], "normalized": None})
            elif (name.replace("-", " ") not in norm_names
                    and name not in strats
                    and name not in system_names):
                raise HTTPException(400, detail={
                    "valid": False, "layers": 0,
                    "errors": [f"unknown strategy \"{name}\" — no "
                               "playground strategy defines it and it "
                               "is not in the system library"],
                    "warnings": [], "normalized": None})
    job_dir = os.path.join(JOBS_DIR, job_id)
    if plan is not None:
        with open(os.path.join(job_dir, "plan.json"), "w") as f:
            json.dump(plan, f, indent=1)
    strats_path = os.path.join(job_dir, "render_strategies.json")
    if strats:
        with open(strats_path, "w") as f:
            json.dump(strats, f, indent=1)
    elif os.path.exists(strats_path):
        os.remove(strats_path)
    # (0.9.8) output size for this render only, validated here so a
    # bad size 400s before anything is queued.
    options = {}
    for what, val, lo, hi in (("width", body.width, 64, 4096),
                              ("height", body.height, 64, 4096),
                              ("fps", body.fps, 1, 60)):
        if val is not None:
            if not lo <= val <= hi:
                raise HTTPException(400, detail={
                    "valid": False, "layers": 0,
                    "errors": [f"output {what} must be a whole number "
                               f"from {lo} to {hi} — got {val}"],
                    "warnings": [], "normalized": None})
            options[what] = val
    opts_path = os.path.join(job_dir, "render_options.json")
    if options:
        with open(opts_path, "w") as f:
            json.dump(options, f, indent=1)
    elif os.path.exists(opts_path):
        os.remove(opts_path)
    st["status"] = "rendering"
    st["stage"] = "rendering"
    st.setdefault("stages", {})["rendering"] = {
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    worker._write_status(job_id, st)
    worker._log(job_id, f"render requested: "
                        f"{'playbook' if plan is not None else 'staged plan'}"
                        + (f", {len(strats)} playground strategies"
                           if strats else "")
                        + (f", output {options}" if options else "")
                        + "\n")
    worker.enqueue_render(job_id)
    return {"job_id": job_id, "status": "rendering"}


@app.get("/jobs/{job_id}/song")
def get_song(job_id: str):
    """The playground Song payload for a job: lines with per-word
    timings (lyric-sheet text, whisper times), the audio URL, and
    which timings it carries (original / aligned). 409 while the
    timings or the alignment are not ready yet — the composer polls
    until this is 200. Timings prefer the aligned cache blob when
    one exists, so a job whose align landed after its own
    transcribe stage still serves refined timings."""
    _job_or_404(job_id)
    from song_payload import build_song
    job_dir = os.path.join(JOBS_DIR, job_id)
    try:
        song, _kind = build_song(job_id, job_dir, SERVICE_BASE)
    except FileNotFoundError as exc:
        raise HTTPException(409, str(exc))
    return song


@app.get("/jobs/{job_id}/audio")
def get_job_audio(job_id: str):
    """The job's uploaded audio, for the composer's <audio> element."""
    _job_or_404(job_id)
    try:
        with open(os.path.join(JOBS_DIR, job_id, "job.json")) as f:
            job_meta = json.load(f)
    except (OSError, ValueError):
        job_meta = {}
    path = os.path.join(JOBS_DIR, job_id, "input",
                        job_meta.get("audio_file", ""))
    if not os.path.exists(path):
        raise HTTPException(404, f"no audio for job {job_id}")
    ext = os.path.splitext(path)[1].lower()
    media = {".mp3": "audio/mpeg", ".wav": "audio/wav",
             ".m4a": "audio/mp4", ".flac": "audio/flac",
             ".ogg": "audio/ogg", ".aac": "audio/aac",
             ".opus": "audio/opus"}.get(ext, "audio/mpeg")
    return FileResponse(path, media_type=media,
                        filename=f"{job_id}{ext}")


def _job_file(job_id, filename):
    _job_or_404(job_id)
    path = os.path.join(JOBS_DIR, job_id, filename)
    if not os.path.exists(path):
        raise HTTPException(404, f"{filename} not ready for job {job_id}")
    return path


@app.get("/jobs/{job_id}/video")
def get_video(job_id: str):
    """GET /jobs/{id}/video — the finished mp4 as a download.
    409 until the job is done (rendering is manual; see render_job).
    """
    st = _job_or_404(job_id)
    if st.get("status") != "done":
        raise HTTPException(409, f"job {job_id} is {st.get('status')}, "
                                 "video not ready")
    return FileResponse(_job_file(job_id, "video.mp4"),
                        media_type="video/mp4",
                        filename=f"kinesys-{job_id}.mp4")


@app.get("/jobs/{job_id}/timings")
def get_timings(job_id: str):
    """GET /jobs/{id}/timings — word timings JSON (words.json)."""
    return FileResponse(_job_file(job_id, "words.json"),
                        media_type="application/json")


@app.get("/jobs/{job_id}/alignment")
def get_alignment(job_id: str):
    """GET /jobs/{id}/alignment — line alignment JSON."""
    return FileResponse(_job_file(job_id, "alignment.json"),
                        media_type="application/json")


@app.get("/jobs/{job_id}/plan")
def get_plan(job_id: str):
    """GET /jobs/{id}/plan — staging plan JSON (compiled DSL or default)."""
    return FileResponse(_job_file(job_id, "plan.json"),
                        media_type="application/json")


# ---- Live log (Dec 8, 2026, 0.8.9) ----
#
# A job's log.txt is the running record of what the render is
# doing — every pipeline step's stdout/stderr lands there, and the
# render loop prints progress lines with flush=True. Two ways to
# read it while the job runs:
#   GET /jobs/{id}/log         the text so far (dumb-client half:
#                              curl it, or open it with JS off, and
#                              it grows as the job runs)
#   GET /jobs/{job_id}/log/stream   SSE: replay every line so far
#                              (id = 1-based line number), then tail
#                              the file and emit each new line as it
#                              lands. A reconnect sends Last-Event-ID
#                              (header or ?last_event_id=) and replays
#                              only from the next line — no loss, no
#                              full duplication. When the job reaches
#                              a terminal state the stream drains the
#                              last lines, emits a `done` event with
#                              the final status, and closes, so the
#                              client knows the log is complete.
# Same shape as GET /events (15s : ping heartbeat, no buffering):
# the Caddy :8001 block must not buffer this route either
# (flush_interval -1, same as /events). CORS follows the sibling
# job GETs (see _CORS_PATHS) — GET + OPTIONS, never a
# cross-origin write.

@app.get("/jobs/{job_id}/log")
def get_job_log(job_id: str):
    """The job's log.txt so far, as plain text. 404 for an unknown
    job; the file exists from job creation, so an empty body only
    means nothing has been logged yet."""
    _job_or_404(job_id)
    path = os.path.join(JOBS_DIR, job_id, "log.txt")
    try:
        with open(path, "rb") as f:
            content = f.read()
    except OSError:
        content = b""
    return Response(content=content,
                    media_type="text/plain; charset=utf-8")


@app.get("/jobs/{job_id}/log/stream")
async def stream_job_log(request: Request, job_id: str,
                         last_event_id: int = 0):
    """Stream a job's log.txt live as SSE (see the module note
    above). The cursor is the 1-based line number; the client
    reconnects with Last-Event-ID and gets only what it missed."""
    _job_or_404(job_id)
    header_id = request.headers.get("last-event-id")
    if header_id is not None:
        try:
            last_event_id = int(header_id)
        except ValueError:
            pass
    log_path = os.path.join(JOBS_DIR, job_id, "log.txt")

    async def gen():
        emitted = 0    # lines emitted so far (== last id sent)
        offset = 0     # bytes read so far
        partial = b""  # bytes of an unterminated final line, held
        heartbeat_at = time.time()

        def drain_new():
            """Bytes appended since offset, as newly completed
            lines (each without its newline). A trailing fragment
            with no newline yet stays in `partial` until it
            completes — the classic tail -f rule, so a client never
            sees half a line."""
            nonlocal offset, partial
            try:
                with open(log_path, "rb") as fh:
                    fh.seek(offset)
                    chunk = fh.read()
            except OSError:
                return []
            if not chunk:
                return []
            offset += len(chunk)
            data = partial + chunk
            parts = data.split(b"\n")
            partial = parts.pop()
            return [p.decode("utf-8", errors="replace").rstrip("\r")
                    for p in parts]

        # Replay: every complete line so far, from after the cursor.
        try:
            with open(log_path, "rb") as fh:
                raw = fh.read()
        except OSError:
            raw = b""
        offset = len(raw)
        parts = raw.split(b"\n")
        partial = parts.pop()
        lines = [p.decode("utf-8", errors="replace").rstrip("\r")
                 for p in parts]
        for i, line in enumerate(lines, start=1):
            if i <= last_event_id:
                continue
            yield f"id: {i}\ndata: {line}\n\n"
            emitted = i
        # The cursor also covers lines the client already has:
        # never re-number a line it holds.
        emitted = max(emitted, min(last_event_id, len(lines)))
        try:
            while True:
                for line in drain_new():
                    emitted += 1
                    yield f"id: {emitted}\ndata: {line}\n\n"
                st = worker.read_status(job_id)
                if st and st.get("status") in ("done", "failed"):
                    # The worker writes the status, then the final
                    # log line ("=== job done ===") — give it a
                    # moment, drain once more, then close.
                    await asyncio.sleep(1)
                    for line in drain_new():
                        emitted += 1
                        yield f"id: {emitted}\ndata: {line}\n\n"
                    yield ("event: done\n" +
                           "data: " + json.dumps(
                               {"status": st.get("status")}) + "\n\n")
                    return
                if time.time() - heartbeat_at >= 15:
                    yield ": ping\n\n"
                    heartbeat_at = time.time()
                await asyncio.sleep(0.5)
        except (asyncio.CancelledError, GeneratorExit):
            return

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache",
                 "X-Accel-Buffering": "no",
                 "Connection": "keep-alive"})


class ValidateBody(BaseModel):
    """POST /dsl/validate body. seed/user_id/guild_id are accepted
    for gigglebitch-shape compatibility and ignored: compiling a
    kinesys plan is deterministic and unauthenticated.
    """
    dsl: str
    seed: Optional[int] = None
    user_id: Optional[str] = None
    guild_id: Optional[str] = None


def _plan_uses(plan):
    """All `uses` entries in a compiled plan, top level + sections
    (+ strategy-level uses when the plan is a strategy)."""
    out = list(plan.get("uses", []))
    for section in plan.get("sections", []):
        out.extend(section.get("uses", []))
    return out


def _validate_dsl(dsl_text):
    """Compile DSL text the way POST /dsl/validate does, and return
    the same dict the endpoint returns: {valid, layers, errors,
    warnings, normalized}. The check is compile + strategy
    resolution: the parser checks @system/ names against the
    built-in library, so an unknown system strategy fails here with
    a dsl:line:col error; unqualified names are resolved
    workspace-first at render time, not here. @handle/ uses are
    warnings, not errors. POST /jobs calls this too, so upload-time
    and endpoint validation share one code path and can never drift
    apart. `seed` is accepted by the endpoint and ignored: compiling
    a kinesys plan is deterministic. `layers` is the number of
    sections in a playbook, 1 for a strategy.

    Deviation, stated honestly: gigglebitch validates with compile +
    a 128px dry-run render, but kinesys has no audio or word timings
    at validate time, so there is no frame dry-run.
    (0.9.8) a playbook's `background` asset names are NOT checked
    against the job's uploaded assets here: an asset may arrive
    after the playbook (POST /jobs/{id}/assets), so existence is
    checked at render time, where a missing asset fails the job
    with the asset named. The parser does check the name shape
    (bare filename, never a path).
    """
    from dsl import compile_source, DSLError
    try:
        plan = compile_source(dsl_text, filename="dsl")
    except DSLError as exc:
        line, col = exc.line, exc.col
        where = f"dsl:{line}:{col}" if line is not None else "dsl"
        return {"valid": False,
                "layers": 0,
                "errors": [f"{where}: {exc.message}"],
                "warnings": [],
                "normalized": None}
    warnings = []
    for use in _plan_uses(plan):
        if use.get("namespace") == "handle":
            warnings.append(
                f"use \"@{use['strategy']}\" — @handle/ namespaces "
                "have no registry in this service; resolution is "
                "deferred to render time")
    layers = len(plan["sections"]) if plan.get("kind") == "playbook" else 1
    return {"valid": True, "layers": layers, "errors": [],
            "warnings": warnings, "normalized": plan}


@app.post("/dsl/validate")
def validate_dsl(body: ValidateBody):
    """Validate DSL text, after the gigglebitch plan's POST
    /dsl/validate (§3): always HTTP 200 with {valid, layers, errors,
    warnings, normalized}; errors are dsl:line:col strings;
    normalized is the compiled v2 plan JSON. See _validate_dsl for
    what the check covers and its honest deviation (no frame
    dry-run: no audio or word timings at validate time).
    """
    return _validate_dsl(body.dsl)


@app.get("/prims")
def get_prims():
    """The 10 layer-0 prims with each one's attributes, defaults,
    ranges, units, and DSL syntax — the single registry source for
    autocomplete/docs, after the gigglebitch plan's GET
    /builder/primitives."""
    return {"prims": PRIMS, "easings": EASINGS,
            "duration_modes": ["stretch", "fixed"]}


@app.get("/strategies")
def get_strategies():
    """The system library, compiled live from dsl/system/*.strat on
    every call — never a hardcoded list, so the endpoint always
    matches the files on disk."""
    from dsl import system_library
    out = []
    for name, strat in sorted(
            system_library.list_system_strategies().items()):
        out.append({
            "name": name,
            "version": strat.get("version"),
            "layout": (strat.get("layout") or {}).get("name"),
            "default_target": strat.get("default_target"),
            "moves": [
                {"attribute": m["attribute"],
                 "from": m.get("from"), "to": m.get("to"),
                 "unit": m.get("unit"),
                 "duration": m.get("duration"),
                 "easing": m.get("easing")}
                for m in strat.get("moves", [])],
        })
    return {"strategies": out}


# ---- Conversational builder (Dec 7, 2026; apply mode + playbook
# context Dec 8, 2026, 0.8.6) ----
#
# POST /builder/chat — the playground's chat panel. Stateless: the
# client sends the history each time. Draft-only: the endpoint
# returns a validated playbook draft and never renders or submits
# anything. The model is negotiated from the harness each turn
# (never hardcoded); the harness is reached through the ssh tunnel
# at HARNESS_URL (default http://127.0.0.1:18085 on the box).
# The client sends its current playbook sections as initial context
# (playbook: [{start_line, end_line, strategy}], 1-based) so the
# draft composes with what's there. The model decides replace vs
# merge itself, from the conversation, via the set_apply_mode tool,
# and the response carries apply_mode + apply_mode_source; "ask"
# means it asked a clarifying question instead of drafting.
# See pipeline/builder.py for the turn logic (ported from the
# gigglebitch preset builder).

class BuilderSongLine(BaseModel):
    """One lyric line as the builder sees it: number, text, timing,
    and pace fields (words-per-second is what the model reasons
    about; absolute times are not elementary — see builder.py).
    """
    n: int
    text: str = ""
    start: float = 0
    end: float = 0
    duration_s: float = 0
    words: Any = 0  # int count, or the word list from a payload
    wps: float = 0


class BuilderSong(BaseModel):
    """Song context for a builder turn when no job_id is given:
    title plus lines, optional section names.
    """
    id: Optional[str] = None
    title: str = "untitled"
    lines: list[BuilderSongLine]
    sections: Optional[list[str]] = None


class BuilderMessage(BaseModel):
    """One builder chat message (role user/assistant + content)."""
    role: str
    content: str


class BuilderPlaybookSection(BaseModel):
    """one section of the user's current playbook, as the playground
    has it: 1-based line range + the strategy already assigned.
    initial context for the turn — the playbook is locked while a
    builder session runs, so it can't change mid-session and there
    is nothing to re-fetch."""
    strategy: str = ""
    start_line: int
    end_line: int


class BuilderChatBody(BaseModel):
    """POST /builder/chat body: job_id or song for context, the full
    message history (the endpoint is stateless), and optionally the
    user's current playbook sections as initial context.
    """
    job_id: Optional[str] = None
    song: Optional[BuilderSong] = None
    messages: list[BuilderMessage]
    playbook: Optional[list[BuilderPlaybookSection]] = None


@app.post("/builder/chat")
async def builder_chat(body: BuilderChatBody):
    """One builder turn: assemble the song context, run the model
    loop (validate + repair, up to 5 models), return the draft.
    400 on bad input, 409 when a job's song payload isn't ready,
    503 when the harness has no model to offer. A turn that tries
    models but gets no valid draft is a 200 with valid=False — that
    is a result, not a transport failure. Same for an "ask" turn
    (apply_mode "ask", no draft): the model asked a clarifying
    question instead of drafting, which is also a result."""
    from builder import (MAX_HISTORY_MESSAGES, MAX_LINES,
                         MAX_MESSAGE_CHARS, pace_lines,
                         run_builder_turn)
    from song_payload import build_song

    messages = body.messages or []
    if not messages:
        raise HTTPException(400, "messages must not be empty")
    history = []
    for m in messages[-MAX_HISTORY_MESSAGES:]:
        if m.role not in ("user", "assistant"):
            raise HTTPException(400, f"bad role {m.role!r}")
        content = (m.content or "").strip()
        if not content:
            raise HTTPException(400, "empty message in history")
        if len(content) > MAX_MESSAGE_CHARS:
            raise HTTPException(
                400, f"message over {MAX_MESSAGE_CHARS} chars")
        history.append({"role": m.role, "content": content})
    if history[-1]["role"] != "user":
        raise HTTPException(400, "last message must be from the user")

    if body.job_id:
        _job_or_404(body.job_id)
        try:
            song, _kind = build_song(
                body.job_id, os.path.join(JOBS_DIR, body.job_id),
                SERVICE_BASE)
        except FileNotFoundError as exc:
            raise HTTPException(409, str(exc))
        title = song.get("title") or body.job_id
        song_id = song.get("id") or f"job:{body.job_id}"
        pace = pace_lines(song.get("lines", []))
        sections = None
    elif body.song is not None:
        if not body.song.lines:
            raise HTTPException(400, "song.lines must not be empty")
        if len(body.song.lines) > MAX_LINES:
            raise HTTPException(400, f"song over {MAX_LINES} lines")
        title = body.song.title or "untitled"
        song_id = body.song.id or title
        pace = pace_lines([ln.model_dump() for ln in body.song.lines])
        sections = body.song.sections
    else:
        raise HTTPException(400, "job_id or song is required")
    if not pace:
        raise HTTPException(400, "song has no lines")

    from dsl import list_system_strategies
    strategies = list_system_strategies()
    current_playbook = (
        [s.model_dump() for s in body.playbook]
        if body.playbook else None
    )
    try:
        result = await asyncio.to_thread(
            run_builder_turn, title, song_id, pace, history,
            _validate_dsl, PRIMS, strategies, sections,
            current_playbook=current_playbook)
    except ValueError as exc:
        raise HTTPException(503, str(exc))
    return result
