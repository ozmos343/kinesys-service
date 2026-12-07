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
import hashlib
import json
import os
import time
import uuid

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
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

app = FastAPI(title="kinesys service", version="0.5.0")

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
    return {"ok": True, "service": "kinesys", "version": "0.5.0",
            "queue": worker._job_queue.qsize()}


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
