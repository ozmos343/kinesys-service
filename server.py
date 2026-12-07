"""kinesys service — upload a track, get a kinetic typography lyric
video back. Slice 1 (Dec 7, 2026): one user, one track, end to end.
No login (Discord OAuth is a later slice), no community features.

Endpoints:
  GET  /                    — the upload page (drag-and-drop + picker)
  GET  /health              — {"ok": true, ...}
  POST /jobs                — multipart: audio (required), lyrics
                             (required), play (.play, optional),
                             strat (.strat, optional), title (optional)
                             -> 202 {"job_id", "status": "queued"}
  GET  /jobs                — list of jobs (id, title, status)
  GET  /jobs/{id}           — status.json for the job
  GET  /jobs/{id}/video     — the finished mp4 (409 until done)
  GET  /jobs/{id}/timings   — word timings JSON
  GET  /jobs/{id}/alignment — line alignment JSON
  GET  /jobs/{id}/plan      — staging plan JSON (compiled DSL or default)

Pipeline per job: transcribe (faster-whisper small) -> align lyrics
-> staging plan (DSL compile when a .play/.strat was given, else the
default fly-in/scale plan) -> render frames -> mux 1024x1024 h264.
See worker.py and pipeline/. Jobs run one at a time on the box.
"""
import json
import os
import time
import uuid

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse

import worker

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("KINESYS_DATA_DIR",
                          os.path.join(HERE, "data"))
JOBS_DIR = os.path.join(DATA_DIR, "jobs")
STATIC_DIR = os.path.join(HERE, "static")

AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac", ".opus"}
MAX_AUDIO_BYTES = 100 * 1024 * 1024

app = FastAPI(title="kinesys service", version="0.1.0")


@app.on_event("startup")
def _startup():
    os.makedirs(JOBS_DIR, exist_ok=True)
    worker.mark_interrupted_failed()
    worker.start_worker()


@app.get("/health")
def health():
    return {"ok": True, "service": "kinesys", "version": "0.1.0",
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
    job_id = uuid.uuid4().hex[:12]
    job_dir = os.path.join(JOBS_DIR, job_id)
    input_dir = os.path.join(job_dir, "input")
    os.makedirs(input_dir, exist_ok=True)
    try:
        audio_path = os.path.join(input_dir, "audio" + audio_ext)
        size = 0
        with open(audio_path, "wb") as f:
            while True:
                chunk = await audio.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_AUDIO_BYTES:
                    raise HTTPException(400, "audio over 100MB cap")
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
        for up, name in ((play, "play.play"), (strat, "strat.strat")):
            if up is not None and up.filename:
                data = await up.read()
                if data.strip():
                    with open(os.path.join(input_dir, name), "wb") as f:
                        f.write(data)
        job_title = title or os.path.splitext(audio.filename or "untitled")[0]
        job = {"id": job_id, "title": job_title,
               "audio_file": "audio" + audio_ext,
               "audio_bytes": size,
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
