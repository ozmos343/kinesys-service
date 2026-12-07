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

# Event log for the pubsub stream (Dec 7, 2026): one row per
# transcription landing in the cache. The SSE endpoint replays
# from this table, so a subscriber that reconnects with a
# Last-Event-ID never misses an event — and a service restart does
# not lose the log. One row per transcription (a few per day at
# most), so no pruning. The worker emits the event after storing a
# fresh transcription; cache hits emit nothing (no new row).
EVENTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  type TEXT NOT NULL,
  audio_sha256 TEXT NOT NULL,
  prompt_sha256 TEXT NOT NULL,
  payload TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""

# Aligned timings, stored ALONGSIDE the original (Dec 7, 2026):
# the original transcription is never overwritten. The worker
# prefers the aligned blob for later jobs when present; the
# original stays the fallback. Provenance lives here (and in the
# stored blob's "aligned" block), never inside the original.
# The >2s sanity guard is applied server-side on receipt (see
# apply_guard): the VM returns finished aligned timings, the box
# owns the guard, the merge, and the storage.
ALIGNED_SCHEMA = """
CREATE TABLE IF NOT EXISTS aligned_timings (
  audio_sha256 TEXT NOT NULL,
  prompt_sha256 TEXT NOT NULL,
  aligned_json TEXT NOT NULL,
  aligned_from TEXT,
  align_model TEXT,
  align_runtime_s REAL,
  guarded_words INTEGER,
  guarded_details TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (audio_sha256, prompt_sha256)
);
"""

# The WhisperX failure the guard exists for (Dec 7, 2026): the
# align-only run misplaced the dj-guest outro "home." by ~9s
# (254.89 vs the true ~263.82) because the tail segment's text
# didn't match what was sung and the forced aligner placed the
# words on an earlier vowel rather than admitting the mismatch.
# Any word whose aligned span disagrees with the original by more
# than this keeps its ORIGINAL timing.
GUARD_THRESHOLD_S = 2.0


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
    conn.execute(EVENTS_SCHEMA)
    conn.execute(ALIGNED_SCHEMA)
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


# ---- WhisperX alignment: guard, store, lookup (Dec 7, 2026) ----
#
# The split, per oz: the VM runs ONLY the WhisperX model and returns
# finished aligned word timings; the server does the rest. The
# alignment computation rides with the model run (one library call
# in WhisperX, same torch stack) — the seam is after the finished
# timings, not between the model and the math. So the guard, the
# merge, and the storage all live here, server-side, on receipt.

def _lcs_pairs(orig_text, al_text):
    """Longest-common-subsequence pairing of two word-text lists.
    Returns {original index: aligned index}. Exact DP (0.11s for
    a 649-word song) — the aligner only deletes words, so the
    aligned list is a subsequence of the original and the LCS
    pairs every word it kept. difflib's greedy longest-block
    matching is not used here: on repetitive lyrics it pairs far
    fewer words than the true pairing."""
    n, m = len(orig_text), len(al_text)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        oi = orig_text[i]
        row = dp[i]
        nxt = dp[i + 1]
        for j in range(m - 1, -1, -1):
            if oi == al_text[j]:
                row[j] = nxt[j + 1] + 1
            else:
                row[j] = nxt[j] if nxt[j] >= row[j + 1] else row[j + 1]
    pairs = {}
    i = j = 0
    while i < n and j < m:
        if (orig_text[i] == al_text[j]
                and dp[i][j] == dp[i + 1][j + 1] + 1):
            pairs[i] = j
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return pairs


def apply_guard(original, aligned, threshold=GUARD_THRESHOLD_S):
    """Apply the >2s sanity guard to finished aligned timings.

    `original` and `aligned` are words.json dicts. The align step
    re-times words, it never re-transcribes — but it CAN drop
    words it cannot place (dogs go bark: 393 original, 319
    aligned — non-lexical vocalizations the forced aligner
    would not put anywhere). So the word lists are paired by
    longest common subsequence (exact DP, not difflib —
    difflib's greedy longest-block matching misaligns repetitive
    lyrics, pairing only 405 of 576 words in a synthetic
    dropped-words test where the true pairing is all 576). The
    aligner only deletes words, never reorders or rewords them,
    so the aligned list is a subsequence of the original and the
    LCS pairs every word the aligner kept:
      - a word with an aligned counterpart keeps the aligned
        timings UNLESS the aligned span disagrees with the
        original by more than `threshold` on either boundary —
        then it keeps its ORIGINAL timing, listed in
        guarded_details with both spans;
      - a word the aligner dropped keeps its ORIGINAL timing,
        listed in dropped_details.
    Returns (guarded_dict, guarded_details, dropped_details).
    Segment bounds are recomputed from the guarded words so the
    blob stays self-consistent.

    Raises ValueError when the lists cannot be paired sanely:
    fewer than half the original words find a counterpart (the
    aligner went off the rails — the timings are unusable as a
    whole, not patchable word by word).
    """
    orig_words = original.get("words")
    al_words = aligned.get("words")
    if not isinstance(orig_words, list) or not isinstance(al_words, list):
        raise ValueError("original/aligned timings have no words list")
    orig_text = [str(w.get("word", "")).strip() for w in orig_words]
    al_text = [str(w.get("word", "")).strip() for w in al_words]
    pairs = _lcs_pairs(orig_text, al_text)
    if len(orig_words) and len(pairs) < len(orig_words) / 2:
        raise ValueError(
            f"too few words paired: {len(pairs)} of "
            f"{len(orig_words)} original words found an aligned "
            f"counterpart")
    guarded_details = []
    dropped_details = []
    guarded_words = []
    for i, o in enumerate(orig_words):
        try:
            o_start, o_end = float(o["start"]), float(o["end"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"word {i} missing start/end")
        j = pairs.get(i)
        if j is None:
            guarded_words.append({
                "word": o.get("word"), "start": o_start, "end": o_end,
                "prob": o.get("prob")})
            dropped_details.append({
                "index": i, "word": o.get("word"),
                "original_start": o_start, "original_end": o_end})
            continue
        a = al_words[j]
        try:
            a_start, a_end = float(a["start"]), float(a["end"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"word {i} aligned timing missing start/end")
        if (abs(a_start - o_start) > threshold
                or abs(a_end - o_end) > threshold):
            guarded_words.append({
                "word": o.get("word"), "start": o_start, "end": o_end,
                "prob": o.get("prob")})
            guarded_details.append({
                "index": i, "word": o.get("word"),
                "original_start": o_start, "original_end": o_end,
                "aligned_start": a_start, "aligned_end": a_end})
        else:
            guarded_words.append({
                "word": a.get("word"), "start": a_start, "end": a_end,
                "prob": a.get("prob")})
    # Recompute segment bounds from the guarded words. Partition
    # the word list by the ORIGINAL segment spans: words are
    # ordered and each word belongs to the segment whose end it
    # does not pass (a word may start a hair before its segment's
    # start — faster-whisper does that — so only the upper bound
    # is checked). Each aligned segment then spans its words'
    # guarded times. If the partition fails, keep the aligned
    # segments as-is rather than inventing bounds.
    guarded_segments = []
    orig_segments = original.get("segments") or []
    al_segments = aligned.get("segments") or []
    try:
        idx = 0
        ok = True
        for j, seg in enumerate(orig_segments):
            s_end = float(seg["end"])
            seg_words = []
            while (idx < len(orig_words)
                   and float(orig_words[idx]["start"]) <= s_end + 0.01):
                seg_words.append(guarded_words[idx])
                idx += 1
            if not seg_words:
                ok = False
                break
            # Segment text stays the ORIGINAL's: the partition is
            # the original's segmentation, re-bounded from the
            # guarded words. (WhisperX re-splits sentences, so the
            # aligned segment texts describe a different split.)
            text = seg.get("text", "")
            guarded_segments.append({
                "start": min(w["start"] for w in seg_words),
                "end": max(w["end"] for w in seg_words),
                "text": text})
        if idx < len(orig_words):
            # Leftover words (after the last segment's end) join
            # the final segment.
            if not guarded_segments:
                ok = False
            else:
                tail = guarded_words[idx:]
                guarded_segments[-1]["end"] = max(
                    guarded_segments[-1]["end"],
                    max(w["end"] for w in tail))
                idx = len(orig_words)
        if not ok or idx != len(orig_words):
            raise ValueError("segment partition failed")
    except (ValueError, KeyError, TypeError, IndexError):
        guarded_segments = al_segments
    out = dict(aligned)
    out["words"] = guarded_words
    out["segments"] = guarded_segments
    out["duration"] = original.get("duration", aligned.get("duration"))
    out["language"] = original.get("language", aligned.get("language"))
    return out, guarded_details, dropped_details


def store_aligned(db_path, audio_sha256, prompt_sha256, aligned, *,
                  aligned_from, align_model, align_runtime_s):
    """Validate, guard, and store aligned timings alongside the
    original. `aligned` is the finished aligned words.json dict
    from the VM. Returns (True, info) on success where info has
    guarded_words (count), guarded_details, dropped_words
    (count) and dropped_details, or (False, error string) — the
    original row is untouched either way, and a failure here
    never fails a job. The stored blob keeps the original's
    transcription metadata (model, compute_type) with an
    "aligned" provenance block added, so it is a drop-in
    replacement for the original words.json."""
    try:
        orig_text, _ = lookup_raw(db_path, audio_sha256, prompt_sha256)
        if orig_text is None:
            return False, "no original transcription for this key"
        original = json.loads(orig_text)
        guarded, details, dropped = apply_guard(original, aligned)
    except ValueError as exc:
        return False, str(exc)
    except (json.JSONDecodeError, TypeError) as exc:
        return False, f"unusable timings: {exc}"
    guarded["model"] = original.get("model")
    guarded["compute_type"] = original.get("compute_type")
    guarded["has_lyrics"] = original.get("has_lyrics", True)
    guarded["initial_prompt_chars"] = original.get(
        "initial_prompt_chars")
    guarded["transcribe_runtime_s"] = original.get(
        "transcribe_runtime_s")
    guarded["aligned"] = {
        "from": aligned_from,
        "align_model": align_model,
        "align_runtime_s": align_runtime_s,
        "guarded_words": len(details),
        "guarded_details": details,
        "dropped_words": len(dropped),
        "dropped_details": dropped,
    }
    raw = json.dumps(guarded, indent=1)
    try:
        conn = _connect(db_path)
        try:
            conn.execute(
                "INSERT OR REPLACE INTO aligned_timings "
                "(audio_sha256, prompt_sha256, aligned_json, "
                "aligned_from, align_model, align_runtime_s, "
                "guarded_words, guarded_details, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (audio_sha256, prompt_sha256, raw, aligned_from,
                 align_model, align_runtime_s, len(details),
                 json.dumps(details),
                 time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return False, f"db error: {exc}"
    return True, {"guarded_words": len(details),
                  "guarded_details": details,
                  "dropped_words": len(dropped),
                  "dropped_details": dropped}


def lookup_aligned(db_path, audio_sha256, prompt_sha256):
    """Return (aligned words.json text, provenance dict) or
    (None, None) when no aligned timings exist for the key. Any DB
    error is a miss — the caller falls back to the original."""
    try:
        conn = _connect(db_path)
        try:
            row = conn.execute(
                "SELECT aligned_json, aligned_from, align_model, "
                "align_runtime_s, guarded_words, created_at FROM "
                "aligned_timings WHERE audio_sha256 = ? AND "
                "prompt_sha256 = ?",
                (audio_sha256, prompt_sha256)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None, None
    if row is None:
        return None, None
    return row[0], {"aligned_from": row[1], "align_model": row[2],
                    "align_runtime_s": row[3],
                    "guarded_words": row[4], "created_at": row[5]}


def list_unaligned(db_path):
    """Keys with a transcription but no aligned timings — the
    subscriber's catch-up source on (re)connect. Returns a list
    of {audio_sha256, prompt_sha256, duration, model,
    source_job_id}. Any DB error returns []."""
    try:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                "SELECT t.audio_sha256, t.prompt_sha256, t.duration, "
                "t.model, t.source_job_id FROM transcriptions t "
                "WHERE NOT EXISTS (SELECT 1 FROM aligned_timings a "
                "WHERE a.audio_sha256 = t.audio_sha256 AND "
                "a.prompt_sha256 = t.prompt_sha256) "
                "ORDER BY t.created_at").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return [{"audio_sha256": r[0], "prompt_sha256": r[1],
             "duration": r[2], "model": r[3],
             "source_job_id": r[4]} for r in rows]


# ---- Event log (pubsub) ----

def emit_event(db_path, event_type, audio_sha256, prompt_sha256,
               payload):
    """Append one event to the durable log and return its id, or
    None on any DB error. Events must never fail a job, so this
    never raises."""
    try:
        conn = _connect(db_path)
        try:
            cur = conn.execute(
                "INSERT INTO events (type, audio_sha256, "
                "prompt_sha256, payload, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (event_type, audio_sha256, prompt_sha256,
                 json.dumps(payload),
                 time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def list_events_since(db_path, last_id, limit=100):
    """Events with id > last_id, in order. Returns a list of
    {id, type, audio_sha256, prompt_sha256, payload, created_at}.
    Any DB error returns []."""
    try:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                "SELECT id, type, audio_sha256, prompt_sha256, "
                "payload, created_at FROM events WHERE id > ? "
                "ORDER BY id LIMIT ?",
                (last_id, limit)).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    out = []
    for r in rows:
        try:
            payload = json.loads(r[4])
        except ValueError:
            payload = {}
        out.append({"id": r[0], "type": r[1], "audio_sha256": r[2],
                    "prompt_sha256": r[3], "payload": payload,
                    "created_at": r[5]})
    return out
