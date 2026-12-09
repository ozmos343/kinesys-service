"""Transcribe an uploaded track to word timings (kinesys service).

Standalone version of the proven method (demo_song record, Dec 2;
transcribe_track.py for the Suno-DB path):
- faster-whisper SMALL, int8, CPU
- decode audio to 16kHz mono wav with ffmpeg, pass PCM numpy array
  (NEVER decode_audio: av 19 dropped the metadata_errors= kwarg)
- initial_prompt seeded from the uploaded lyric sheet,
  vad_filter=False, word_timestamps=True, language="en", beam_size=5
- TIMINGS ONLY: whisper's words are never trusted, only its timings.

Usage:
  transcribe_upload.py --mp3 PATH [--lyrics PATH] --out PATH

--lyrics is optional (Dec 8, 2026): with no lyric sheet the
transcription runs with no initial prompt and the caller builds
the lyric lines from the segments afterwards. has_lyrics in the
output says which path ran.

Output: JSON with the demo_song format
  {duration, language, segments:[{start,end,text}],
   words:[{word,start,end,prob}]}
plus metadata keys: model, compute_type, initial_prompt_chars,
transcribe_runtime_s.

Exit codes: 0 ok, 2 no audio / bad lyrics, 3 transcribe/output failure.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import wave

import numpy as np


def clean_prompt(lyrics, max_chars=1000):
    """Strip [tag] lines, take the first max_chars of plain lyric text."""
    lines = []
    for raw in (lyrics or "").split("\n"):
        s = raw.strip()
        if not s:
            continue
        if re.match(r"^\[.*\]$", s):
            continue
        lines.append(s)
    return " ".join(lines)[:max_chars] or None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mp3", required=True)
    ap.add_argument("--lyrics", required=False, default=None)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    if not os.path.exists(args.mp3):
        print(f"no audio file: {args.mp3}", file=sys.stderr)
        return 2
    lyrics = ""
    if args.lyrics:
        try:
            lyrics = open(args.lyrics, encoding="utf-8").read()
        except OSError as exc:
            print(f"cannot read lyrics: {exc}", file=sys.stderr)
            return 2

    prompt = clean_prompt(lyrics) if lyrics.strip() else None
    t0 = time.time()
    tmp = tempfile.mkdtemp(prefix="kinesys-wt-")
    try:
        wav = os.path.join(tmp, "audio_16k.wav")
        r = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", args.mp3,
             "-ar", "16000", "-ac", "1", "-sample_fmt", "s16", wav],
            capture_output=True, text=True)
        if r.returncode != 0 or not os.path.exists(wav):
            print(f"ffmpeg decode failed: {r.stderr}", file=sys.stderr)
            return 3

        from faster_whisper import WhisperModel
        model = WhisperModel("small", device="cpu", compute_type="int8")
        with wave.open(wav, "rb") as w:
            n = w.getnframes()
            pcm = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
        kwargs = dict(language="en", word_timestamps=True,
                      vad_filter=False, beam_size=5)
        if prompt:
            kwargs["initial_prompt"] = prompt
        segments, info = model.transcribe(pcm, **kwargs)
        words, segs = [], []
        for s in segments:
            segs.append({"start": s.start, "end": s.end, "text": s.text})
            for wd in (s.words or []):
                words.append({"word": wd.word, "start": wd.start,
                              "end": wd.end, "prob": wd.probability})
        runtime = time.time() - t0

        out_data = {
            "model": "small",
            "compute_type": "int8",
            "duration": len(pcm) / 16000,
            "language": info.language,
            "has_lyrics": bool(prompt),
            "initial_prompt_chars": len(prompt) if prompt else 0,
            "transcribe_runtime_s": round(runtime, 1),
            "segments": segs,
            "words": words,
        }
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        tmp_out = args.out + ".tmp"
        with open(tmp_out, "w") as f:
            json.dump(out_data, f, indent=1)
        os.replace(tmp_out, args.out)
        print(f"saved {args.out} segments={len(segs)} words={len(words)} "
              f"runtime={runtime:.1f}s", flush=True)
        return 0
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
