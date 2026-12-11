"""Render-phase timing for the kinesys renderers (0.8.7).

One small helper shared by render_service.py (the default
fly-in/scale driver) and render_plan.py (the v2-plan renderer), so
both report the same breakdown: what a render did, step by step,
with timings, from inside the render itself.

Phases (each timed with time.perf_counter, nothing else):
  load          input JSON (words / alignment / plan)
  staging       element build + slot layout + prim expansion
                (render_plan splits this into display_words /
                apply_plan / fallback / finalize)
  frame_loop    the frame loop, with sub-counters:
                  key   — state_key() per frame (memoization key)
                  frame — renderer.frame() + tobytes()
                  pipe  — blocked writing bytes to ffmpeg's stdin
                (pipe time is the encode-bound wait: ffmpeg reads
                stdin as fast as it encodes, so a blocked write is
                time spent waiting on the encoder)
  ffmpeg_drain  stdin close -> ffmpeg exit (encode drain + mux +
                +faststart moov rewrite)
  total         whole renderer run (main entry to exit)

Derived buckets, for the "what takes longest" question:
  cpu_render    key + frame — the renderer's own CPU
  ffmpeg        pipe + drain — everything encode-bound
slowest_phase is picked among load / staging / cpu_render / ffmpeg,
so the answer names the real bottleneck (frame loop vs ffmpeg),
not just the biggest wall-clock phase.

Frame stats: mean / p95 / max of per-rendered-frame frame() time,
plus the 10 slowest frames with their video timestamps — so a slow
frame can be matched to a time in the song (and from there to the
section). Per-section totals are NOT tracked: attributing frame
time to sections would cost a per-frame walk the render does not
already do, and the slowest-frame list answers the same question.

Cost: a handful of perf_counter() calls per frame (each ~100ns
against ~20ms of frame work) plus one float append per rendered
frame. The render is not slower for being measured.

Output: RenderClock.finish() returns the breakdown dict, writes it
to <jobdir>/render-timing.json (next to --out), and prints a
human-readable summary to stdout (which the worker appends to the
job's log.txt). The worker merges the JSON into the job status as
stages.rendering.breakdown.
"""
import json
import math
import os
import time
from contextlib import contextmanager


class RenderClock:
    """Phase timer + frame-loop stats for one render."""

    def __init__(self, out_path, renderer):
        """out_path is the video path (the timing sidecar lands beside
        it); renderer names the driver in the breakdown. Timing starts
        at construction, so construct before the load phase.
        """
        self.out_path = out_path
        self.renderer = renderer
        self.t_start = time.perf_counter()
        self.phases = {}       # name -> {"seconds": float, "sub": {...}}
        self._open = {}        # name -> perf_counter start
        self._sub_open = {}    # (parent, name) -> perf_counter start
        self._key_times = []   # state_key() seconds, every frame
        self._frame_times = []  # (seconds, frame_idx, t_video), rendered
        self._pipe_s = 0.0
        self.n_frames = 0
        self.rendered = 0
        self.reused = 0
        self._loop_t0 = None

    # ---- phases -------------------------------------------------
    @contextmanager
    def phase(self, name):
        """Context manager timing one named phase. Sub-timings recorded
        inside the phase are preserved, not clobbered.
        """
        t0 = time.perf_counter()
        try:
            yield
        finally:
            # keep any sub-timings recorded inside the phase (the
            # staging sub-phases) — don't clobber the entry.
            entry = self.phases.get(name, {})
            entry["seconds"] = round(time.perf_counter() - t0, 3)
            self.phases[name] = entry

    @contextmanager
    def sub(self, parent, name):
        """Context manager timing a named sub-phase of a parent phase."""
        t0 = time.perf_counter()
        try:
            yield
        finally:
            entry = self.phases.setdefault(parent, {})
            subs = entry.setdefault("sub", {})
            subs[name] = round(time.perf_counter() - t0, 3)

    # ---- frame loop ---------------------------------------------
    def loop_start(self, n_frames):
        """Mark the frame loop's start and total frame count (for ETA)."""
        self.n_frames = n_frames
        self._loop_t0 = time.perf_counter()

    def note_frame(self, key_s, render_s, pipe_s, frame_idx, t_video,
                   rendered=True):
        """One frame's split timings. render_s is 0 for a reused frame
        (no frame() call); key_s is measured for every frame."""
        self._key_times.append(key_s)
        self._pipe_s += pipe_s
        if rendered:
            self._frame_times.append((render_s, frame_idx, t_video))
            self.rendered += 1
        else:
            self.reused += 1

    def progress(self, f, n_frames, t_video, rendered, reused):
        """Periodic progress line (the loop calls this every 1200
        frames = 50s of video): elapsed + frames/s + ETA."""
        if self._loop_t0 is None:
            return
        elapsed = time.perf_counter() - self._loop_t0
        if f > 0 and elapsed > 0:
            fps = f / elapsed
            eta = (n_frames - f) / fps if fps > 0 else 0.0
            tail = f" {fps:.1f} fps eta={eta:.0f}s"
        else:
            tail = ""
        print(f"  frame {f}/{n_frames} t={t_video:.1f}s "
              f"rendered={rendered} reused={reused} "
              f"elapsed={elapsed:.0f}s{tail}",
              flush=True)

    # ---- finish -------------------------------------------------
    def _stats(self, values):
        if not values:
            return {"mean_s": 0.0, "p95_s": 0.0, "max_s": 0.0}
        vals = sorted(values)
        n = len(vals)
        mean = sum(vals) / n
        p95 = vals[min(n - 1, math.ceil(0.95 * n) - 1)]
        return {"mean_s": round(mean, 4), "p95_s": round(p95, 4),
                "max_s": round(vals[-1], 4)}

    def finish(self):
        """Compute the breakdown dict, write render-timing.json beside
        the output, print the human summary to the job log, and return
        the dict. A sidecar write failure is swallowed — measurement
        must never fail a finished render. See module docstring for the
        phase/bucket definitions.
        """
        total = time.perf_counter() - self.t_start
        loop_s = (time.perf_counter() - self._loop_t0
                  if self._loop_t0 is not None else 0.0)
        if "frame_loop" not in self.phases:
            self.phases["frame_loop"] = {"seconds": round(loop_s, 3)}
        key_s = sum(self._key_times)
        frame_s = sum(t for t, _f, _v in self._frame_times)
        pipe_s = self._pipe_s
        drain_s = self.phases.get("ffmpeg_drain", {}).get("seconds", 0.0)
        cpu_render_s = key_s + frame_s
        ffmpeg_s = pipe_s + drain_s
        frame_stats = self._stats(
            [t for t, _f, _v in self._frame_times])
        key_stats = self._stats(self._key_times)
        slowest = sorted(self._frame_times, reverse=True)[:10]
        slowest_frames = [
            {"frame": f, "t_video_s": round(t, 2),
             "frame_s": round(s, 4)} for s, f, t in slowest]
        if slowest:
            frame_stats["max_frame"] = slowest[0][1]
            frame_stats["max_t_video_s"] = round(slowest[0][2], 2)
        # slowest phase, over the derived buckets (see module docstring).
        buckets = {
            "load": self.phases.get("load", {}).get("seconds", 0.0),
            "staging": self.phases.get("staging", {}).get("seconds", 0.0),
            "frame_loop_cpu": round(cpu_render_s, 3),
            "ffmpeg": round(ffmpeg_s, 3),
        }
        slowest_phase = max(buckets, key=buckets.get)
        breakdown = {
            "version": 1,
            "renderer": self.renderer,
            "total_s": round(total, 3),
            "phases": {
                "load": self.phases.get("load", {"seconds": 0.0}),
                "staging": self.phases.get("staging",
                                           {"seconds": 0.0}),
                "frame_loop": {
                    "seconds": self.phases["frame_loop"]["seconds"],
                    "frames": self.n_frames,
                    "rendered": self.rendered,
                    "reused": self.reused,
                    "loop_fps": round(
                        self.n_frames / loop_s, 1) if loop_s > 0 else 0.0,
                    "key_s": round(key_s, 3),
                    "frame_s": round(frame_s, 3),
                    "pipe_s": round(pipe_s, 3),
                    "frame_stats": frame_stats,
                    "key_stats": key_stats,
                },
                "ffmpeg_drain": self.phases.get(
                    "ffmpeg_drain", {"seconds": 0.0}),
            },
            "derived": {
                "cpu_render_s": round(cpu_render_s, 3),
                "ffmpeg_s": round(ffmpeg_s, 3),
            },
            "slowest_phase": slowest_phase,
            "slowest_phase_seconds": buckets[slowest_phase],
            "slowest_frames": slowest_frames,
        }
        # sidecar next to --out (the job dir on the service).
        try:
            sidecar = os.path.join(
                os.path.dirname(os.path.abspath(self.out_path)),
                "render-timing.json")
            with open(sidecar, "w") as fh:
                json.dump(breakdown, fh, indent=1)
        except OSError:
            pass
        self._print_summary(breakdown)
        return breakdown

    def _print_summary(self, b):
        ph = b["phases"]
        fl = ph["frame_loop"]
        fs = fl["frame_stats"]
        staging = ph["staging"]
        sub = ""
        if staging.get("sub"):
            sub = (" (" + ", ".join(
                f"{k} {v:.2f}s" for k, v in staging["sub"].items())
                + ")")
        print("render timing:", flush=True)
        print(f"  load          {ph['load']['seconds']:7.2f}s",
              flush=True)
        print(f"  staging       {staging['seconds']:7.2f}s{sub}",
              flush=True)
        print(f"  frame_loop    {fl['seconds']:7.2f}s "
              f"({fl['frames']} frames, {fl['rendered']} rendered / "
              f"{fl['reused']} reused, {fl['loop_fps']} fps; "
              f"key {fl['key_s']:.1f}s, frame {fl['frame_s']:.1f}s, "
              f"pipe {fl['pipe_s']:.1f}s)", flush=True)
        print(f"  ffmpeg_drain  "
              f"{ph['ffmpeg_drain']['seconds']:7.2f}s", flush=True)
        print(f"  total         {b['total_s']:7.2f}s", flush=True)
        print(f"  frame stats (rendered): mean {fs['mean_s'] * 1000:.1f}ms "
              f"p95 {fs['p95_s'] * 1000:.1f}ms max {fs['max_s'] * 1000:.1f}ms"
              + (f" @ t={fs['max_t_video_s']}s "
                 f"(frame {fs['max_frame']})" if "max_frame" in fs
                 else ""), flush=True)
        print(f"  slowest phase: {b['slowest_phase']} "
              f"({b['slowest_phase_seconds']:.2f}s of "
              f"{b['total_s']:.2f}s; cpu_render "
              f"{b['derived']['cpu_render_s']:.2f}s, ffmpeg "
              f"{b['derived']['ffmpeg_s']:.2f}s)", flush=True)
