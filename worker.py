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

Transcription cache (Dec 7, 2026): before transcribing, the worker
looks the audio's SHA256 (+ the initial-prompt hash, since whisper
is seeded from the lyrics) up in data/transcriptions.db. On a hit
it writes the stored words.json verbatim and marks the transcribing
stage cached with 0s — the same audio always yields the same
timings, which is what the proof test needed. On a miss it
transcribes as before and stores the result. A cache failure of any
kind falls through to transcribing; it never fails a job.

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
    # Unbuffered child stdout: a Python child writing to a file
    # buffers stdout (8KB blocks), so staging lines would only
    # reach log.txt in bursts or at exit — the live tail would see
    # nothing until the step finished. PYTHONUNBUFFERED makes every
    # print land in the file as it happens, which is what the live
    # log stream (GET /jobs/{id}/log/stream, 0.8.9) reads.
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    with open(os.path.join(_job_dir(job_id), "log.txt"), "ab") as logf:
        proc = subprocess.run(cmd, stdout=logf, stderr=subprocess.STDOUT,
                              env=env)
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


def _transcribe_via_groq(job_id, status, audio, words, lyrics_text,
                         audio_sha):
    """Try the Groq path. Returns True when words.json was written
    from a Groq response (stage marked, source groq); False when
    Groq was skipped or failed — the caller falls back to local
    transcribe. Groq never fails a job. No prompt is sent to Groq
    (the lyric prompt makes it hallucinate — see
    pipeline/groq_transcribe.py); lyrics_text is only checked here
    so an unreadable lyric sheet still fails loudly via the local
    path instead of producing timings for a job that cannot align."""
    try:
        from groq_transcribe import (GroqError, groq_api_key,
                                     transcribe_via_groq)
    except Exception as exc:  # noqa: BLE001 — groq must never fail a job
        _log(job_id, f"--- groq unavailable ({exc}); "
                     "falling back to local transcribe ---\n")
        return False
    if not groq_api_key():
        _log(job_id, "--- groq skipped: GROQ_API_KEY is not set; "
                     "falling back to local transcribe ---\n")
        return False
    if lyrics_text is None:
        _log(job_id, "--- groq skipped: lyrics unreadable; "
                     "falling back to local transcribe ---\n")
        return False
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    status["stage"] = "transcribing"
    status["status"] = "transcribing"
    status.setdefault("stages", {})["transcribing"] = {"started": now}
    _write_status(job_id, status)
    t0 = time.time()
    try:
        result = transcribe_via_groq(audio)
    except GroqError as exc:
        _log(job_id, f"--- groq transcribe failed ({exc}); "
                     "falling back to local transcribe ---\n")
        return False
    except Exception as exc:  # noqa: BLE001 — any surprise is a fallback
        _log(job_id, f"--- groq transcribe failed unexpectedly ({exc}); "
                     "falling back to local transcribe ---\n")
        return False
    dt = round(time.time() - t0, 1)
    with open(words, "w") as f:
        json.dump(result, f, indent=1)
    status["stages"]["transcribing"].update({
        "finished": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "seconds": dt, "cached": False, "source": "groq",
        "model": result.get("model"), "sha256": audio_sha})
    _write_status(job_id, status)
    _log(job_id, f"--- transcribing: groq {result.get('model')} "
                 f"{len(result.get('words', []))} words in {dt}s ---\n")
    return True


def _transcribe_fresh(job_id, status, audio, lyrics, words, py):
    _run_step(job_id, status, "transcribing",
              [py, os.path.join(PIPELINE, "transcribe_upload.py"),
               "--mp3", audio, "--lyrics", lyrics, "--out", words])


def _transcribe(job_id, status, job, audio, lyrics, words, py):
    """Transcribe, or reuse the cached transcription for this audio.

    Key is (audio_sha256, prompt_sha256): the audio hash comes from
    job.json (computed at upload; older jobs without it get hashed
    from disk) and the prompt hash from the lyric sheet, because
    whisper is seeded from the lyrics. On a hit the stored words.json
    is written verbatim — the timings file is byte-identical to the
    job that transcribed it — and the stage is marked cached with 0s,
    not faked timings. On a miss the job transcribes as before and
    the result is stored. Any cache failure falls through to a fresh
    transcribe; it never fails the job.
    """
    try:
        from transcription_cache import (default_db_path, lookup_raw,
                                         prompt_sha256, sha256_file,
                                         store as cache_store)
        from transcribe_upload import clean_prompt
    except Exception as exc:  # noqa: BLE001 — cache must never fail a job
        _log(job_id, f"--- transcription cache unavailable ({exc}); "
                     "transcribing fresh ---\n")
        _transcribe_fresh(job_id, status, audio, lyrics, words, py)
        return
    db_path = default_db_path()
    audio_sha = job.get("audio_sha256")
    if not audio_sha:
        audio_sha = sha256_file(audio)
    lyrics_text = None
    try:
        with open(lyrics, encoding="utf-8") as fh:
            lyrics_text = fh.read()
        prompt_sha = prompt_sha256(clean_prompt(lyrics_text))
        cached_text, cached_from = lookup_raw(db_path, audio_sha,
                                              prompt_sha)
    except Exception as exc:  # noqa: BLE001 — cache must never fail a job
        _log(job_id, f"--- transcription cache lookup failed ({exc}); "
                     "transcribing fresh ---\n")
        cached_text, cached_from, prompt_sha = None, None, None
        lyrics_text = None
    if cached_text is not None:
        # Aligned timings, when present, are what later jobs use
        # (Dec 7, 2026): the WhisperX align step refines the cached
        # timings once per key and the result lives alongside the
        # original, which stays the fallback. The stage records
        # which one the job actually rendered from.
        aligned_text, aligned_prov = (None, None)
        try:
            from transcription_cache import lookup_aligned
            aligned_text, aligned_prov = lookup_aligned(
                db_path, audio_sha, prompt_sha)
        except Exception as exc:  # noqa: BLE001 — fall back to original
            _log(job_id, f"--- aligned lookup failed ({exc}); "
                         "using original timings ---\n")
        use_aligned = aligned_text is not None
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        status["stage"] = "transcribing"
        status["status"] = "transcribing"
        status.setdefault("stages", {})["transcribing"] = {
            "started": now, "finished": now, "seconds": 0,
            "cached": True, "source": "cache", "sha256": audio_sha,
            "cached_from_job": cached_from,
            "aligned": use_aligned}
        if use_aligned:
            status["stages"]["transcribing"]["aligned_from"] = (
                aligned_prov or {}).get("aligned_from")
        _write_status(job_id, status)
        with open(words, "w") as f:
            f.write(aligned_text if use_aligned else cached_text)
        _log(job_id, "--- transcribing: cache hit sha256="
                     f"{audio_sha[:12]}... (from job {cached_from}); "
                     "skipped, 0s"
                     + ("; using aligned timings"
                        if use_aligned else "") + " ---\n")
        return
    if not _transcribe_via_groq(job_id, status, audio, words,
                                lyrics_text, audio_sha):
        _transcribe_fresh(job_id, status, audio, lyrics, words, py)
        status["stages"]["transcribing"]["cached"] = False
        status["stages"]["transcribing"]["source"] = "local"
        status["stages"]["transcribing"]["sha256"] = audio_sha
        _write_status(job_id, status)
    if prompt_sha is not None:
        try:
            with open(words, encoding="utf-8") as f:
                raw = f.read()
            ok = cache_store(db_path, audio_sha, prompt_sha, raw,
                             source_filename=job.get("audio_file"),
                             audio_bytes=job.get("audio_bytes"),
                             source_job_id=job_id)
        except Exception as exc:  # noqa: BLE001 — storing must not fail a job
            _log(job_id, "--- transcription cache store failed: "
                         f"{exc} ---\n")
        else:
            _log(job_id, f"--- transcription cached: {ok} "
                         f"sha256={audio_sha[:12]}... ---\n")
            if ok:
                # Pubsub (Dec 7, 2026): a fresh transcription
                # landing in the cache is the event the VM
                # subscriber waits on. The event log is durable
                # (sqlite), so a subscriber that missed it catches
                # up on reconnect. Emitting must never fail a job.
                try:
                    from transcription_cache import emit_event
                    wd = json.loads(raw)
                    emit_event(db_path, "transcription-cached",
                               audio_sha, prompt_sha, {
                                   "source": status["stages"].get(
                                       "transcribing", {}).get("source"),
                                   "model": wd.get("model"),
                                   "duration": wd.get("duration"),
                                   "words": len(wd.get("words", [])),
                                   "source_job_id": job_id})
                except Exception as exc:  # noqa: BLE001
                    _log(job_id, "--- event emit failed: "
                                 f"{exc} ---\n")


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

        _transcribe(job_id, status, job, audio, lyrics, words, py)
        # First-word intro clamp (0.8.8, D1): Groq merges a long
        # instrumental intro into segment 1 and stamps word 1 with
        # the segment start, so the word spans the intro and the
        # renderer stages it from t=0. Clamp it here — after every
        # transcribe path (groq / local / cache) and before align —
        # so the alignment and the renderer both see the corrected
        # window. The cache keeps the raw transcription; the clamp
        # is deterministic and re-applies on every load. A fixup
        # failure never fails the job (the unclamped timings are
        # still renderable, just wrong at the intro).
        try:
            from word_fixups import clamp_first_word_intro
            with open(words, encoding="utf-8") as f:
                wd_raw = json.load(f)
            _clamped, note = clamp_first_word_intro(wd_raw)
            if note:
                with open(words, "w") as f:
                    json.dump(wd_raw, f, indent=1)
                _log(job_id, f"--- timings fixup: {note} ---\n")
        except Exception as exc:  # noqa: BLE001 — never fail a job
            _log(job_id, f"--- timings fixup skipped ({exc}) ---\n")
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
        # Render timing breakdown (0.8.7): the renderer writes
        # render-timing.json next to video.mp4 — per-phase timings
        # from inside the render itself (load / staging / frame
        # loop / ffmpeg drain, slowest phase, slowest frames).
        # Merge it into the render stage so the status poll carries
        # it; a missing file never fails the job.
        try:
            with open(os.path.join(job_dir,
                                   "render-timing.json")) as f:
                breakdown = json.load(f)
            breakdown["stage_seconds"] = status["stages"]["rendering"]["seconds"]
            status["stages"]["rendering"]["breakdown"] = breakdown
            _write_status(job_id, status)
            _log(job_id,
                 f"--- rendering breakdown: slowest phase "
                 f"{breakdown.get('slowest_phase')} "
                 f"({breakdown.get('slowest_phase_seconds')}s of "
                 f"{breakdown.get('total_s')}s) ---\n")
        except (OSError, ValueError):
            pass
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
