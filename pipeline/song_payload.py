"""Build the playground Song payload for a service job.

The composer (playground playbook mode) needs one Song: the job's
title, duration, lyric lines with per-word timings, and the audio.
Lines come from the job's alignment.json (the lyric sheet mapped to
times); per-line words come from build_display_words (render_plan.py)
— lyric-sheet text timed by whisper, never whisper's own words.
Phrase grouping is the playground's 1.5s gap rule, same as its
build-time catalog script.

Timings: the payload prefers the aligned cache blob when one exists
for the job's key (the WhisperX refinement, landed in the background
after the job's own transcribe stage) and says so in `timingsKind`;
otherwise it uses the job's own words.json. The job's words.json is
whatever the worker wrote — aligned on a cache hit, original on a
fresh transcribe — so a job whose align landed after its transcribe
stage still gets the refined timings here. `refinedAvailable` tells
the composer whether a swap is possible at all.
"""
import json
import os

PHRASE_GAP_S = 1.5


def _load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _job_key(job_dir):
    """(audio_sha256, prompt_sha256) for the job, or (None, None)
    when either cannot be determined (old job, unreadable lyrics).
    The prompt hash is the initial-prompt hash, computed the same
    way the worker does: clean_prompt(lyrics) -> prompt_sha256."""
    job = _load_json(os.path.join(job_dir, "job.json"))
    audio_sha = job.get("audio_sha256")
    if not audio_sha:
        return None, None
    # The prompt hash recorded at upload time (Dec 8, 2026) is the
    # cache key: for a lyrics-less job the prompt was empty, and
    # the lyrics.txt on disk afterwards is whisper's own segments,
    # whose prompt hash would be a different key and miss the
    # aligned row. Fall back to recomputing from the sheet for
    # jobs created before the hash was stored.
    if job.get("prompt_sha256"):
        return audio_sha, job["prompt_sha256"]
    try:
        from transcription_cache import prompt_sha256
        from transcribe_upload import clean_prompt
        with open(os.path.join(job_dir, "input", "lyrics.txt"),
                  encoding="utf-8") as f:
            lyrics_text = f.read()
        return audio_sha, prompt_sha256(clean_prompt(lyrics_text))
    except Exception:  # noqa: BLE001 — no key, no aligned lookup
        return audio_sha, None


def build_song(job_id, job_dir, service_base):
    """Return (song_dict, timings_kind) or raise FileNotFoundError /
    ValueError with a plain-language reason the endpoint turns into
    a 409. The caller checks the job exists first."""
    words_path = os.path.join(job_dir, "words.json")
    align_path = os.path.join(job_dir, "alignment.json")
    if not os.path.exists(words_path):
        raise FileNotFoundError(
            "timings not ready yet — the job is still transcribing")
    if not os.path.exists(align_path):
        raise FileNotFoundError(
            "lining up your lyrics — the alignment is not ready yet")
    job = _load_json(os.path.join(job_dir, "job.json"))
    alignment = _load_json(align_path)

    # Timings: aligned cache blob when present, else the job's own
    # words.json. The aligned blob is a drop-in replacement (same
    # shape, original metadata + an "aligned" block).
    timings_kind = "original"
    words = None
    guarded_words = None
    audio_sha, prompt_sha = _job_key(job_dir)
    if audio_sha and prompt_sha:
        try:
            from transcription_cache import default_db_path, lookup_aligned
            text, prov = lookup_aligned(default_db_path(), audio_sha,
                                         prompt_sha)
            if text is not None:
                words = json.loads(text)
                timings_kind = "aligned"
                guarded_words = (prov or {}).get("guarded_words")
        except Exception:  # noqa: BLE001 — fall back to the job file
            words = None
    if words is None:
        words = _load_json(words_path)

    from render_plan import build_display_words
    display = build_display_words(words.get("words", []),
                                  alignment.get("events", []))
    by_line = {}
    for w in display:
        by_line.setdefault(w["line"], []).append(w)

    lines = []
    phrase = 0
    prev_end = None
    for ev in alignment.get("events", []):
        start, end = float(ev["start"]), float(ev["end"])
        if prev_end is not None and start - prev_end > PHRASE_GAP_S:
            phrase += 1
        prev_end = end
        line_words = [{
            "t": w["word"],
            "s": round(w["start"], 3),
            "e": round(w["end"], 3),
        } for w in by_line.get(ev["line"], [])]
        # build_display_words' monotonicity pass can cascade a word's
        # times past its line's end (0.05s per trailing word — a 30s
        # clip carrying a 75-line sheet showed 65 words up to 0.25s
        # past). The composer treats the line span as the truth, so
        # clamp each word into its line here. This is payload
        # normalization only; the shared renderer logic is untouched.
        # Clamping is monotone, so word order is preserved.
        for w in line_words:
            w["s"] = min(max(w["s"], start), end - 0.05)
            w["e"] = max(w["s"] + 0.05, min(w["e"], end))
        lines.append({
            "start": round(start, 3),
            "end": round(end, 3),
            "text": ev["text"],
            "voice": ev.get("voice") or "solo",
            "phrase": phrase,
            "words": line_words,
        })
    song = {
        "id": f"job:{job_id}",
        "title": job.get("title") or job_id,
        "youtubeId": None,
        "playlist": None,
        "duration": round(float(words.get("duration")
                                or alignment.get("duration") or 0), 3),
        "lines": lines,
        "audioUrl": f"{service_base}/jobs/{job_id}/audio",
        "serviceJobId": job_id,
        "timingsKind": timings_kind,
        "refinedAvailable": timings_kind == "aligned",
        "guardedWords": guarded_words,
        # Lyrics-less job (Dec 8, 2026): the lines are whisper's
        # own auto-transcription, unreliable by design — the
        # playground shows the same warning the upload page gave.
        "autoTranscribed": bool(job.get("auto_transcribed")),
    }
    return song, timings_kind
