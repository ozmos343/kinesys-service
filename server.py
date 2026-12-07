"""kinesys service — upload a track, get a kinetic typography lyric
video back. Slice 1 (Dec 7, 2026): one user, one track, end to end.
No login (Discord OAuth is a later slice), no community features.

Endpoints:
  GET  /                    — the upload page (drag-and-drop + picker)
  GET  /health              — {"ok": true, ...}
  POST /jobs                — multipart: audio (required), lyrics
                             (required), play (.play, optional),
                             strat (.strat, optional), title (optional)
                             -> 202 {"job_id", "status": "queued"}.
                             A .play/.strat that fails DSL validation
                             is rejected here with 400 carrying the
                             same errors POST /dsl/validate returns —
                             no job is created and nothing is
                             transcribed. No play/strat means the job
                             proceeds exactly as before.
  GET  /jobs                — list of jobs (id, title, status)
  GET  /jobs/{id}           — status.json for the job
  GET  /jobs/{id}/video     — the finished mp4 (409 until done)
  GET  /jobs/{id}/timings   — word timings JSON
  GET  /jobs/{id}/alignment — line alignment JSON
  GET  /jobs/{id}/plan      — staging plan JSON (compiled DSL or default)
  POST /dsl/validate        — {dsl, seed?, user_id?, guild_id?} ->
                             always 200 {valid, layers, errors,
                             warnings, normalized}
  GET  /prims               — the 10 layer-0 prims with attributes,
                             defaults, ranges, units, DSL syntax
  GET  /strategies          — the system library, compiled live from
                             dsl/system/*.strat (never hardcoded)

Pipeline per job: transcribe (faster-whisper small) -> align lyrics
-> staging plan (DSL compile when a .play/.strat was given, else the
default fly-in/scale plan) -> render frames -> mux 1024x1024 h264.
See worker.py and pipeline/. Jobs run one at a time on the box.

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
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from pydantic import BaseModel
from typing import Optional

import worker

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("KINESYS_DATA_DIR",
                          os.path.join(HERE, "data"))
JOBS_DIR = os.path.join(DATA_DIR, "jobs")
STATIC_DIR = os.path.join(HERE, "static")

AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac", ".opus"}
MAX_AUDIO_BYTES = 100 * 1024 * 1024

app = FastAPI(title="kinesys service", version="0.6.0")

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
    return {"ok": True, "service": "kinesys", "version": "0.6.0",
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
    with open(os.path.join(STATIC_DIR, "index.html")) as f:
        return f.read()


@app.get("/jobs")
def list_jobs():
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
        lyrics: UploadFile = File(...),
        play: UploadFile = File(None),
        strat: UploadFile = File(None),
        title: str = Form(None)):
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
        lyrics_bytes = await lyrics.read()
        if not lyrics_bytes.strip():
            raise HTTPException(400, "lyrics file is empty")
        try:
            lyrics_text = lyrics_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(400, "lyrics must be utf-8 text")
        with open(os.path.join(input_dir, "lyrics.txt"), "w") as f:
            f.write(lyrics_text)
        for name, data in dsl_uploads:
            with open(os.path.join(input_dir, name), "wb") as f:
                f.write(data)
        job_title = title or os.path.splitext(audio.filename or "untitled")[0]
        job = {"id": job_id, "title": job_title,
               "audio_file": "audio" + audio_ext,
               "audio_bytes": size,
               "audio_sha256": hasher.hexdigest(),
               "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                           time.gmtime())}
        with open(os.path.join(job_dir, "job.json"), "w") as f:
            json.dump(job, f, indent=1)
        status = {"id": job_id, "title": job_title, "status": "queued",
                  "stage": "queued", "created_at": job["created_at"],
                  "updated_at": job["created_at"]}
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


@app.get("/jobs/{job_id}")
def get_job(job_id: str):
    return _job_or_404(job_id)


def _job_file(job_id, filename):
    _job_or_404(job_id)
    path = os.path.join(JOBS_DIR, job_id, filename)
    if not os.path.exists(path):
        raise HTTPException(404, f"{filename} not ready for job {job_id}")
    return path


@app.get("/jobs/{job_id}/video")
def get_video(job_id: str):
    st = _job_or_404(job_id)
    if st.get("status") != "done":
        raise HTTPException(409, f"job {job_id} is {st.get('status')}, "
                                 "video not ready")
    return FileResponse(_job_file(job_id, "video.mp4"),
                        media_type="video/mp4",
                        filename=f"kinesys-{job_id}.mp4")


@app.get("/jobs/{job_id}/timings")
def get_timings(job_id: str):
    return FileResponse(_job_file(job_id, "words.json"),
                        media_type="application/json")


@app.get("/jobs/{job_id}/alignment")
def get_alignment(job_id: str):
    return FileResponse(_job_file(job_id, "alignment.json"),
                        media_type="application/json")


@app.get("/jobs/{job_id}/plan")
def get_plan(job_id: str):
    return FileResponse(_job_file(job_id, "plan.json"),
                        media_type="application/json")


class ValidateBody(BaseModel):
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
