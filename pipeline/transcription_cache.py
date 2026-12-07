"""Transcription/timings cache for the kinesys service (Dec 7, 2026).

Oz's instruction: "don't have it retranscribe. store the
transcriptions and timings in an sqlite database keyed on the SHA256
of the file."

The problem it fixes: the service re-transcribed every job (~175-210s
each) and whisper's word boundaries shift run to run — that drift
broke the first dj-guest proof job, where a link condition could
never fire because a word boundary moved 1.5s between runs. With the
cache, the same audio always yields the same timings.

Key: (audio_sha256, prompt_sha256).
- audio_sha256 is the SHA256 of the uploaded audio file, computed
  while the upload streams to disk (server.py) — the key oz asked for.
- prompt_sha256 is the SHA256 of the initial_prompt the transcription
  was seeded with. Transcription depends on the prompt (whisper is
  seeded from the lyric sheet), so the same audio with different
  lyrics can produce different timings; keying on audio alone would
  serve the wrong timings for a different lyric sheet. The prompt is
  derived from the lyrics by transcribe_upload.clean_prompt; an empty
  prompt hashes as the empty string.

What is cached: ONLY the transcription/timings (the words.json blob
from transcribe_upload.py — segments + word timings + metadata).
Alignment is NOT cached: it depends on the lyric sheet, which can
differ per job, and it costs 0.2s anyway.

The stored blob is the raw words.json text, written back verbatim on
a hit, so a cached job's timings file is byte-identical to the job
that transcribed it. Cache provenance (hit/miss, source job) lives in
the job's status.json + log.txt, never inside words.json.

The DB lives at <DATA_DIR>/transcriptions.db (KINESYS_DATA_DIR, or
<service>/data). It is under data/, which is gitignored, so it never
enters the repo. One writer in practice (the single worker thread);
connections use timeout=30 so a manual backfill script running at
the same time waits instead of failing.
"""
import hashlib
import json
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS transcriptions (
  audio_sha256 TEXT NOT NULL,
  prompt_sha256 TEXT NOT NULL,
  model TEXT,
  compute_type TEXT,
  duration REAL,
  language TEXT,
  initial_prompt_chars INTEGER,
  transcribe_runtime_s REAL,
  transcription_json TEXT NOT NULL,
  source_filename TEXT,
  audio_bytes INTEGER,
  source_job_id TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (audio_sha256, prompt_sha256)
);
"""


def default_db_path():
    """<DATA_DIR>/transcriptions.db, mirroring worker.py's DATA_DIR."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    data_dir = os.environ.get("KINESYS_DATA_DIR",
                              os.path.join(here, "data"))
    return os.path.join(data_dir, "transcriptions.db")


def sha256_file(path, chunk_size=1024 * 1024):
    """SHA256 of a file, streamed in 1MB chunks — never loads the
    whole file into memory."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def prompt_sha256(prompt):
    """SHA256 of the initial prompt (empty string when there is none)."""
    return hashlib.sha256((prompt or "").encode("utf-8")).hexdigest()


def _connect(db_path):
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    conn.execute(SCHEMA)
    conn.commit()
    return conn


def lookup_raw(db_path, audio_sha256, prompt_sha256):
    """Return the stored words.json text verbatim (plus the source
    job id) so a cache hit writes a byte-identical timings file.
    Returns (text, source_job_id) or (None, None) on a miss. Any DB
    error is a miss, never an exception — a broken cache must fall
    through to transcribing, not fail the job."""
    try:
        conn = _connect(db_path)
        try:
            row = conn.execute(
                "SELECT transcription_json, source_job_id FROM "
                "transcriptions WHERE audio_sha256 = ? AND "
                "prompt_sha256 = ?",
                (audio_sha256, prompt_sha256)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None, None
    if row is None:
        return None, None
    return row[0], row[1]


def store(db_path, audio_sha256, prompt_sha256, transcription,
          source_filename=None, audio_bytes=None, source_job_id=None):
    """Store a transcription. `transcription` is the words.json dict
    (or its raw text — it is stored verbatim either way). Returns
    True on success, False on any DB error (the caller logs it and
    carries on; the job already has its transcription)."""
    if isinstance(transcription, str):
        raw = transcription
        try:
            parsed = json.loads(raw)
        except ValueError:
            return False
    else:
        parsed = transcription
        raw = json.dumps(parsed, indent=1)
    try:
        conn = _connect(db_path)
        try:
            conn.execute(
                "INSERT OR REPLACE INTO transcriptions "
                "(audio_sha256, prompt_sha256, model, compute_type, "
                "duration, language, initial_prompt_chars, "
                "transcribe_runtime_s, transcription_json, "
                "source_filename, audio_bytes, source_job_id, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                "?, ?, ?)",
                (audio_sha256, prompt_sha256,
                 parsed.get("model"), parsed.get("compute_type"),
                 parsed.get("duration"), parsed.get("language"),
                 parsed.get("initial_prompt_chars"),
                 parsed.get("transcribe_runtime_s"),
                 raw, source_filename, audio_bytes, source_job_id,
                 time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return True


def count(db_path):
    """Number of cached transcriptions (0 if the DB does not exist
    or is unreadable)."""
    try:
        conn = _connect(db_path)
        try:
            return conn.execute(
                "SELECT COUNT(*) FROM transcriptions").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error:
        return 0
