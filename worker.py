"""kinesys service worker — one job at a time, stages on disk.

A job is a directory data/jobs/<id>/ with:
  input/audio.<ext>, input/lyrics.txt, input/play.play?, input/strat.strat?
  job.json      — title, filenames, created_at
  status.json   — the live status (the API reads this file)
  log.txt       — appended stdout/stderr of every pipeline step
  words.json    — transcribe_upload.py output
  alignment.json — align_upload.py output
  plan.json     — compiled DSL plan, or the default staging plan
  video.mp4     — the finished render

Stages: queued -> transcribing -> aligning -> staging -> rendering
-> done | failed. One job runs at a time (the t3.micro cannot do two);
the rest wait in a FIFO queue. If the service restarts, any job left
in a non-terminal stage is marked failed with "service restarted"
rather than left stuck — a re-queue pass is a next-slice item.

Each pipeline step runs as a subprocess under the same Python that
runs this worker (the venv has faster-whisper + PIL), so a crash in
one step cannot take the server down. The DSL compile runs in-process
(stdlib only, fast) — a syntax error fails the job with the DSL's
clean file:line:col message.
"""
import json
import os
import queue
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PIPELINE = os.path.join(HERE, "pipeline")
sys.path.insert(0, PIPELINE)

DATA_DIR = os.environ.get("KINESYS_DATA_DIR",
                          os.path.join(HERE, "data"))
JOBS_DIR = os.path.join(DATA_DIR, "jobs")

FONT = "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"

_job_queue = queue.Queue()
_worker_thread = None


def _job_dir(job_id):
    return os.path.join(JOBS_DIR, job_id)


def _status_path(job_id):
    return os.path.join(_job_dir(job_id), "status.json")


def read_status(job_id):
    path = _status_path(job_id)
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


def _write_status(job_id, status):
    status["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    path = _status_path(job_id)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(status, f, indent=1)
    os.replace(tmp, path)


def _log(job_id, text):
    with open(os.path.join(_job_dir(job_id), "log.txt"), "a") as f:
        f.write(text)
        if not text.endswith("\n"):
            f.write("\n")


def _run_step(job_id, status, stage, cmd):
    """Run one pipeline step as a subprocess; log output; raise on failure."""
    status["stage"] = stage
    status["status"] = stage
    status.setdefault("stages", {})[stage] = {
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    _write_status(job_id, status)
    _log(job_id, f"\n=== {stage}: {' '.join(cmd)} ===\n")
    t0 = time.time()
    with open(os.path.join(_job_dir(job_id), "log.txt"), "ab") as logf:
        proc = subprocess.run(cmd, stdout=logf, stderr=subprocess.STDOUT)
    dt = round(time.time() - t0, 1)
    status["stages"][stage]["finished"] = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    status["stages"][stage]["seconds"] = dt
    _write_status(job_id, status)
    if proc.returncode != 0:
        raise RuntimeError(f"stage {stage} failed (exit {proc.returncode}) "
                           f"after {dt}s — see log.txt")
    _log(job_id, f"--- {stage} done in {dt}s ---\n")
    return dt


def _stage_plan(job_id, status):
    """DSL compile when a .play/.strat was uploaded, else the default
    staging plan. A compiled plan renders through render_plan.py (the
    generic v2-plan renderer); a job with no plan keeps the default
    fly-in/scale driver (render_service.py)."""
    status["stage"] = "staging"
    status["status"] = "staging"
    status.setdefault("stages", {})["staging"] = {
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    _write_status(job_id, status)
    t0 = time.time()
    job_dir = _job_dir(job_id)
    play = os.path.join(job_dir, "input", "play.play")
    strat = os.path.join(job_dir, "input", "strat.strat")
    src = None
    src_name = None
    if os.path.exists(play):
        src, src_name = play, "play.play"
    elif os.path.exists(strat):
        src, src_name = strat, "strat.strat"
    if src is not None:
        from dsl import compile_source, DSLError
        try:
            with open(src, encoding="utf-8") as fh:
                source = fh.read()
            plan = compile_source(source, filename=src_name)
        except DSLError as exc:
            raise RuntimeError(f"dsl compile failed: {exc}")
        plan["_kinesys"] = {
            "source": src_name,
            "rendered_with": "render_plan.py (generic v2-plan renderer)",
        }
        with open(os.path.join(job_dir, "plan.json"), "w") as f:
            json.dump(plan, f, indent=1)
        status["plan"] = {"source": src_name, "format": plan.get("format"),
                          "format_version": plan.get("format_version"),
                          "sections": len(plan.get("sections", [])),
                          "has_strat": os.path.exists(strat),
                          "rendered_with": "render_plan"}
    else:
        plan = {"format": "kinetic-staging-plan", "format_version": 2,
                "strategy": "fly-in-scale",
                "note": "default staging plan: center-stack fly-in + "
                        "scale tween, one word at a time"}
        with open(os.path.join(job_dir, "plan.json"), "w") as f:
            json.dump(plan, f, indent=1)
        status["plan"] = {"source": None, "strategy": "fly-in-scale",
                          "rendered_with": "render_service"}
    dt = round(time.time() - t0, 1)
    status["stages"]["staging"]["finished"] = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    status["stages"]["staging"]["seconds"] = dt
    _write_status(job_id, status)


def run_job(job_id):
    job_dir = _job_dir(job_id)
    status = read_status(job_id)
    if status is None:
        return
    try:
        job = json.load(open(os.path.join(job_dir, "job.json")))
        audio = os.path.join(job_dir, "input", job["audio_file"])
        lyrics = os.path.join(job_dir, "input", "lyrics.txt")
        words = os.path.join(job_dir, "words.json")
        alignment = os.path.join(job_dir, "alignment.json")
        video = os.path.join(job_dir, "video.mp4")
        py = sys.executable

        _run_step(job_id, status, "transcribing",
                  [py, os.path.join(PIPELINE, "transcribe_upload.py"),
                   "--mp3", audio, "--lyrics", lyrics, "--out", words])
        wd = json.load(open(words))
        status["counts"] = {"words": len(wd["words"]),
                            "segments": len(wd["segments"]),
                            "duration": round(wd["duration"], 2)}
        _write_status(job_id, status)

        _run_step(job_id, status, "aligning",
                  [py, os.path.join(PIPELINE, "align_upload.py"),
                   "--lyrics", lyrics, "--words", words,
                   "--out", alignment])
        al = json.load(open(alignment))
        from collections import Counter
        methods = Counter(e["method"] for e in al["events"])
        status["counts"]["lines"] = len(al["events"])
        status["counts"]["matched"] = methods.get("matched", 0)
        status["counts"]["interp"] = (methods.get("interp", 0)
                                      + methods.get("interp-tail", 0)
                                      + methods.get("interp-head", 0)
                                      + methods.get("interp-none", 0))
        status["counts"]["partial"] = methods.get("partial", 0)
        _write_status(job_id, status)

        _stage_plan(job_id, status)

        # A job whose plan came from a compiled .play/.strat renders
        # through the generic v2-plan renderer; a job with no plan
        # keeps the default fly-in/scale driver.
        if status.get("plan", {}).get("source"):
            render_cmd = [py, os.path.join(PIPELINE, "render_plan.py"),
                          "--words", words, "--alignment", alignment,
                          "--audio", audio, "--out", video,
                          "--font", FONT,
                          "--plan", os.path.join(job_dir, "plan.json")]
            strat_path = os.path.join(job_dir, "input", "strat.strat")
            if os.path.exists(strat_path):
                render_cmd += ["--strat", strat_path]
        else:
            render_cmd = [py, os.path.join(PIPELINE, "render_service.py"),
                          "--words", words, "--alignment", alignment,
                          "--audio", audio, "--out", video, "--font", FONT]
        _run_step(job_id, status, "rendering", render_cmd)
        status["video"] = {"bytes": os.path.getsize(video),
                           "path": "video.mp4"}
        status["status"] = "done"
        status["stage"] = "done"
        _write_status(job_id, status)
        _log(job_id, "=== job done ===\n")
    except Exception as exc:  # noqa: BLE001 — the job must fail, not hang
        status["status"] = "failed"
        status["stage"] = "failed"
        status["error"] = str(exc)
        _write_status(job_id, status)
        _log(job_id, f"=== job failed: {exc} ===\n")


def _worker_loop():
    while True:
        job_id = _job_queue.get()
        try:
            run_job(job_id)
        finally:
            _job_queue.task_done()


def enqueue(job_id):
    _job_queue.put(job_id)


def start_worker():
    global _worker_thread
    if _worker_thread is None:
        _worker_thread = threading.Thread(target=_worker_loop, daemon=True)
        _worker_thread.start()


def mark_interrupted_failed():
    """On startup: any job left in a non-terminal stage was cut off by
    a restart. Mark it failed rather than leaving it stuck."""
    if not os.path.isdir(JOBS_DIR):
        return
    for job_id in os.listdir(JOBS_DIR):
        status = read_status(job_id)
        if status and status.get("status") not in ("done", "failed"):
            status["status"] = "failed"
            status["stage"] = "failed"
            status["error"] = ("service restarted while this job was "
                               f"in stage {status.get('stage')}; "
                               "resubmit to retry")
            _write_status(job_id, status)
