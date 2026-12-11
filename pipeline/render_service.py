"""Service render driver: center-stack fly-in + scale tween.

Generic version of the proven render_flyin_scale.py (demo_song, Dec 4,
9/9 frame checks) — same strategy, same time model, but inputs come
from argv and word voices come from the alignment (each word takes the
voice of the alignment line whose span contains the word's start).

Strategy: center-stack layout, one word at a time. Each word flies in
from alternating edges (translate tween) AND pops with a scale tween.
Voice colors: oz white, aux gold #ffd166, solo white (single-voice
tracks). True black background.

Time model (settled Dec 4 — both as parameters): FIXED clock for the
IN — 0.3s in, then hold until the word ends — with one guard: the IN
is capped at 60% of the word's window so it never collides with the
OUT on very short words. The OUT is a 0.12s fade + scale-down starting
when the next word arrives (or 0.35s after the word's sung end for
line-final words).

Usage:
  render_service.py --words PATH --alignment PATH --audio PATH
      --out PATH [--font PATH] [--start S] [--end E]

--words is the transcribe_upload.py JSON, --alignment the
align_upload.py JSON. Output: 1024x1024, h264 crf 20, aac 192k —
the same output spec as the proven renders.
"""
import argparse
import json
import math
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from kinetic import (Element, Renderer, Tween, fit_font_size, text_image)
from render_timing import RenderClock

FONT_DEFAULT = "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"

W, H, FPS = 1024, 1024, 24
BASE_FONT = 150
MAX_WIDTH = 920
IN_DUR = 0.3        # fixed clock for the IN (settled default for fly-ins)
OUT_DUR = 0.12
LINGER = 0.35       # line-final words linger this long past their sung end
COLORS = {"oz": (255, 255, 255, 255),
          "aux": (255, 209, 102, 255),
          "solo": (255, 255, 255, 255)}


def configure_output(width, height, fps):
    """(0.9.8) the same stage parameterization as render_plan.py:
    the fallback driver has no plan to read an `output` from, so
    the size comes from the CLI only. The layout constants scale
    from the 1024 originals, so the default is exactly the old
    stage."""
    global W, H, FPS, BASE_FONT, MAX_WIDTH
    for what, val, lo, hi in (("width", width, 64, 4096),
                              ("height", height, 64, 4096),
                              ("fps", fps, 1, 60)):
        if not isinstance(val, int) or isinstance(val, bool) \
                or not lo <= val <= hi:
            raise ValueError(
                f"output {what} must be a whole number from {lo} to "
                f"{hi} — got {val!r}")
    W, H, FPS = width, height, fps
    BASE_FONT = max(24, int(150 * min(W, H) / 1024))
    MAX_WIDTH = int(W * 920 / 1024)


def voice_for_word(word, events):
    """Voice of the alignment line whose span contains the word start;
    nearest line by start when the word falls in a gap (e.g. an
    interpolated line's words); 'solo' when there are no lines."""
    if not events:
        return "solo"
    start = word["start"]
    for e in events:
        if e["start"] is not None and e["start"] <= start < e["end"]:
            return e["voice"]
    # gap: nearest line start
    best, best_d = None, None
    for e in events:
        if e["start"] is None:
            continue
        d = abs(e["start"] - start)
        if best_d is None or d < best_d:
            best, best_d = e, d
    return best["voice"] if best else "solo"


def build_elements(words, events, duration, font):
    """Stage every word as a center-stack fly-in/scale element.

    Alternating-edge entry, fixed 0.3s IN capped at 60% of the word's
    window, 0.12s fade/scale OUT at the next word (or word end +
    linger for line-final words). This is the default driver when no
    playbook plan stages a word — see module docstring.
    """
    elements = []
    for i, wd in enumerate(words):
        voice = voice_for_word(wd, events)
        start = wd["start"]
        if i + 1 < len(words):
            nxt = words[i + 1]
            if nxt["start"] - wd["end"] < 1.0:
                active_end = nxt["start"]
            else:
                active_end = wd["end"] + LINGER
        else:
            active_end = duration
        window = max(0.05, active_end - start)
        in_dur = min(IN_DUR, 0.6 * window)

        size, _ = fit_font_size(wd["word"], font, MAX_WIDTH, BASE_FONT)
        img, (tw, th) = text_image(wd["word"], font, size, COLORS[voice])
        el = Element(img, W // 2, H // 2, start, active_end + OUT_DUR,
                     color=COLORS[voice], tag=f"w{i}:{wd['word']}")
        el.set_text_spec(wd["word"], font, size)
        off = W // 2 + tw // 2 + 20
        x_from = (W // 2 - off) if i % 2 == 0 else (W // 2 + off)
        el.add(Tween("position", start, in_dur, (x_from, H // 2),
                     (W // 2, H // 2), mode="fixed", easing="ease_out_cubic"))
        el.add(Tween("scale", start, in_dur, 0.5, 1.0,
                     mode="fixed", easing="ease_out_back"))
        el.add(Tween("opacity", start, in_dur, 0.0, 1.0,
                     mode="fixed", easing="ease_out_quad"))
        el.add(Tween("opacity", active_end, OUT_DUR, 1.0, 0.0,
                     mode="fixed", easing="linear"))
        el.add(Tween("scale", active_end, OUT_DUR, 1.0, 0.85,
                     mode="fixed", easing="ease_out_quad"))
        elements.append(el)
    return elements


def main():
    """CLI: render the default fly-in/scale video.

    --words/--alignment/--audio/--out required; --start/--end clip the
    render window; --width/--height/--fps set the stage (0.9.8).
    Returns 2 for a missing font or bad output size (refusing to
    render with a substitute font), else ffmpeg's exit code.
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--words", required=True)
    ap.add_argument("--alignment", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--font", default=FONT_DEFAULT)
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--end", type=float, default=None)
    ap.add_argument("--width", type=int, default=1024,
                    help="(0.9.8) output width px")
    ap.add_argument("--height", type=int, default=1024,
                    help="(0.9.8) output height px")
    ap.add_argument("--fps", type=int, default=24,
                    help="(0.9.8) output frame rate")
    args = ap.parse_args()

    if not os.path.exists(args.font):
        print(f"font not found: {args.font} — refusing to render with "
              f"a substitute font", file=sys.stderr)
        return 2
    try:
        configure_output(args.width, args.height, args.fps)
    except ValueError as exc:
        print(f"render_service: {exc}", file=sys.stderr)
        return 2
    # render timing (0.8.7): per-phase breakdown, written to
    # render-timing.json next to --out and merged into the job
    # status by the worker — see pipeline/render_timing.py.
    clock = RenderClock(args.out, "render_service")
    with clock.phase("load"):
        words_data = json.load(open(args.words))
        align_data = json.load(open(args.alignment))
        duration = words_data["duration"]
        words = words_data["words"]
        events = align_data["events"]
    t_end = args.end if args.end is not None else duration
    print(f"words={len(words)} lines={len(events)} duration={duration:.2f}s "
          f"render {args.start:.2f}-{t_end:.2f}s", flush=True)

    with clock.phase("staging"):
        elements = build_elements(words, events, duration, args.font)
    renderer = Renderer(W, H, FPS, bg=(0, 0, 0))

    cmd = ["ffmpeg", "-y", "-v", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s:v", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-i", args.audio,
           "-map", "0:v", "-map", "1:a",
           "-c:v", "libx264", "-pix_fmt", "yuv420p",
           "-crf", "20", "-preset", "medium",
           "-c:a", "aac", "-b:a", "192k",
           "-shortest", "-movflags", "+faststart", args.out]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    t0 = time.time()
    n_frames = int(math.ceil((t_end - args.start) * FPS))
    last_key = None
    last_bytes = None
    rendered = reused = 0
    clock.loop_start(n_frames)
    with clock.phase("frame_loop"):
        for f in range(n_frames):
            t = args.start + f / FPS
            k0 = time.perf_counter()
            key = renderer.state_key(t, elements)
            k1 = time.perf_counter()
            if key == last_key and last_bytes is not None:
                w0 = time.perf_counter()
                proc.stdin.write(last_bytes)
                clock.note_frame(k1 - k0, 0.0,
                                 time.perf_counter() - w0, f, t,
                                 rendered=False)
                reused += 1
            else:
                frame = renderer.frame(t, elements)
                b = frame.tobytes()
                r1 = time.perf_counter()
                proc.stdin.write(b)
                clock.note_frame(k1 - k0, r1 - k1,
                                 time.perf_counter() - r1, f, t)
                last_key, last_bytes = key, b
                rendered += 1
            if f % 1200 == 0:
                clock.progress(f, n_frames, t, rendered, reused)
    with clock.phase("ffmpeg_drain"):
        proc.stdin.close()
        proc.wait()
    print(f"done: {n_frames} frames ({rendered} rendered, {reused} reused) "
          f"in {time.time() - t0:.0f}s, ffmpeg exit={proc.returncode}", flush=True)
    clock.finish()
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
