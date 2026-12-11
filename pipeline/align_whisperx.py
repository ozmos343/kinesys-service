"""WhisperX align-only runner for the kinesys service (Dec 7, 2026).

The VM runs ONLY the WhisperX model and returns finished aligned
word timings; the server does the rest (the >2s sanity guard, the
merge, the storage — see pipeline/transcription_cache.py). The
alignment computation rides with the model run: it is one library
call in WhisperX and needs the same torch stack, so the seam is
after the finished timings, not between the model and the math.

This is run B from the timing experiment exactly: the ORIGINAL
segments (faster-whisper or Groq — the transcriber does not
matter), re-aligned by the wav2vec2 forced aligner. Same words,
only the timestamps change. No re-transcription, no prompt.

Usage (in the whisperx venv):
  align_whisperx.py --audio PATH --words PATH --out PATH

--words is the original words.json (segments + words). --out is
the aligned words.json: same shape, aligned timestamps, plus
align_model / align_runtime_s provenance. NO guard is applied
here — the server guards on receipt.

Exit codes: 0 ok, 2 bad input, 3 align failure.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

os.environ.setdefault(
    "NLTK_DATA", "/home/hatch/workspace/venvs/whisperx/nltk_data")

ALIGN_MODEL = "torchaudio WAV2VEC2_ASR_BASE_960H"


def main():
    """CLI: re-align --words segments against --audio, write --out.

    Returns 2 on missing audio / unreadable or segment-less words
    file. Runs on the VM (the torch stack lives there); the box owns
    the guard/merge/storage of the result — see module docstring.
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", required=True)
    ap.add_argument("--words", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    if not os.path.exists(args.audio):
        print(f"no audio file: {args.audio}", file=sys.stderr)
        return 2
    try:
        original = json.load(open(args.words, encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"cannot read words: {exc}", file=sys.stderr)
        return 2
    segments = original.get("segments")
    if not isinstance(segments, list) or not segments:
        print("words file has no segments", file=sys.stderr)
        return 2
    if not isinstance(original.get("words"), list) \
            or not original["words"]:
        print("words file has no words", file=sys.stderr)
        return 2

    t0 = time.time()
    tmp = tempfile.mkdtemp(prefix="kinesys-align-")
    try:
        wav = os.path.join(tmp, "audio_16k.wav")
        r = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", args.audio,
             "-ar", "16000", "-ac", "1", "-sample_fmt", "s16", wav],
            capture_output=True, text=True)
        if r.returncode != 0 or not os.path.exists(wav):
            print(f"ffmpeg decode failed: {r.stderr}", file=sys.stderr)
            return 3

        import torch
        torch.set_num_threads(4)
        import whisperx

        audio = whisperx.load_audio(wav)
        t_load = time.time()
        model_a, metadata = whisperx.load_align_model(
            language_code="en", device="cpu")
        print(f"align model loaded in {time.time() - t_load:.1f}s",
              flush=True)
        # Tighten each segment's window to its words' span ±1s
        # before aligning. Transcribers emit loose segment bounds
        # (Groq's first segment starts at 0.0 even when the first
        # word is sung at 12s), and the forced aligner places
        # words at the start of a wide window instead of on their
        # onset — measured Dec 7, 2026 on a 30s Groq clip: the
        # whole first line landed at 0.5–4.3s instead of 12–17s.
        # Tightening to the words' span (which the transcriber
        # already placed near the speech) gives the aligner a
        # search window around the actual onset, the way
        # faster-whisper's tight segments already do. The >2s
        # guard on the server stays the backstop.
        orig_words = original["words"]
        tight_segments = []
        idx = 0
        for s in segments:
            s_end = float(s["end"])
            seg_words = []
            while (idx < len(orig_words)
                   and float(orig_words[idx]["start"]) <= s_end + 0.01):
                seg_words.append(orig_words[idx])
                idx += 1
            if seg_words:
                tight_segments.append({
                    "start": max(0.0, min(w["start"] for w in seg_words)
                                 - 1.0),
                    "end": max(w["end"] for w in seg_words) + 1.0,
                    "text": s["text"]})
            else:
                tight_segments.append({"start": s["start"],
                                       "end": s["end"],
                                       "text": s["text"]})
        t_align = time.time()
        result = whisperx.align(tight_segments, model_a, metadata,
                                audio, device="cpu")
        align_s = time.time() - t_align

        segs, words = [], []
        for s in result["segments"]:
            segs.append({"start": s["start"], "end": s["end"],
                         "text": s["text"]})
            for wd in (s.get("words") or []):
                words.append({"word": wd["word"],
                              "start": wd["start"], "end": wd["end"],
                              "prob": wd.get("score")})
        out_data = {
            "model": "whisperx-align-only",
            "compute_type": "whisperx-align",
            "duration": original.get("duration", len(audio) / 16000),
            "language": "en",
            "segments": segs,
            "words": words,
            "align_model": ALIGN_MODEL,
            "align_runtime_s": round(align_s, 1),
        }
        os.makedirs(os.path.dirname(os.path.abspath(args.out)),
                    exist_ok=True)
        tmp_out = args.out + ".tmp"
        with open(tmp_out, "w") as f:
            json.dump(out_data, f, indent=1)
        os.replace(tmp_out, args.out)
        print(f"saved {args.out} segments={len(segs)} "
              f"words={len(words)} align={align_s:.1f}s "
              f"total={time.time() - t0:.1f}s", flush=True)
        return 0
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
