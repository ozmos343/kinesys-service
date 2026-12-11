"""Backfill the transcription cache from completed jobs on disk.

Usage (on the box, from the service dir):
  venv/bin/python pipeline/backfill_cache.py <job_id> [<job_id> ...]

For each job id: hash the job's input audio, hash the initial prompt
derived from its input lyrics, read its words.json, and store the
row. Jobs whose words.json is gone are skipped and reported. Jobs
that map to the same (audio, prompt) key — e.g. the five dj-guest
uploads of the same file — collapse to one row; the first insert
wins and the rest report already-present.

Run when the queue is empty: the worker is the only other writer,
and sqlite serialises writers, but there is no reason to race it.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from transcription_cache import (default_db_path, lookup_raw,
                                 prompt_sha256, sha256_file,
                                 store as cache_store)
from transcribe_upload import clean_prompt

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("KINESYS_DATA_DIR",
                          os.path.join(HERE, "data"))
JOBS_DIR = os.path.join(DATA_DIR, "jobs")


def backfill_one(db_path, job_id):
    """Insert one finished job's transcription into the cache.

    Returns a human-readable outcome line (stored / already-present /
    skipped with reason) rather than raising for the expected gaps —
    a job whose words.json or audio is gone is reported, not fatal.
    """
    job_dir = os.path.join(JOBS_DIR, job_id)
    job_path = os.path.join(job_dir, "job.json")
    if not os.path.exists(job_path):
        return f"{job_id}: skipped — no job.json"
    job = json.load(open(job_path))
    audio = os.path.join(job_dir, "input", job["audio_file"])
    lyrics = os.path.join(job_dir, "input", "lyrics.txt")
    words = os.path.join(job_dir, "words.json")
    if not os.path.exists(words):
        return f"{job_id}: skipped — no words.json on disk"
    if not os.path.exists(audio):
        return f"{job_id}: skipped — no input audio on disk"
    audio_sha = sha256_file(audio)
    with open(lyrics, encoding="utf-8") as fh:
        prompt_sha = prompt_sha256(clean_prompt(fh.read()))
    existing, source = lookup_raw(db_path, audio_sha, prompt_sha)
    wd = json.load(open(words))
    if existing is not None:
        return (f"{job_id}: already present (from job {source}) — "
                f"sha256={audio_sha[:12]}... words={len(wd['words'])}")
    with open(words, encoding="utf-8") as f:
        raw = f.read()
    ok = cache_store(db_path, audio_sha, prompt_sha, raw,
                     source_filename=job.get("audio_file"),
                     audio_bytes=job.get("audio_bytes"),
                     source_job_id=job_id)
    return (f"{job_id}: {'stored' if ok else 'STORE FAILED'} — "
            f"sha256={audio_sha[:12]}... words={len(wd['words'])}")


def main(argv):
    """CLI: backfill each job id in argv[1:]; 2 on usage error.

    One job's failure is reported and the rest still run. Run with an
    empty queue: the worker is the cache's only other writer.
    """
    if len(argv) < 2:
        print("usage: backfill_cache.py <job_id> [<job_id> ...]",
              file=sys.stderr)
        return 2
    db_path = default_db_path()
    for job_id in argv[1:]:
        try:
            print(backfill_one(db_path, job_id))
        except Exception as exc:  # noqa: BLE001 — report, don't stop
            print(f"{job_id}: FAILED — {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
