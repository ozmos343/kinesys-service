"""Background layer for the v2-plan renderer (0.9.8).

A section may carry a `background` — footage (or a generative
animation) playing underneath the type. The layer model does not
assume footage: a background is a source that yields one RGB frame
of the output size for a time t, and footage is one such source.
The other sources are a sampled-frame source (seeded random frames
from a video, with glitchy transmission-style transitions) and a
clip source (one time-range of a video, looping). A generative
animation source plugs into ANIMATION_SOURCES below — register a
callable and the DSL's `background animation "name"` resolves to
it; with no source registered the render fails cleanly, naming
the missing source, instead of rendering black and pretending.

Framing (decided 0.9.8, consistent everywhere): **contain** —
the source frame is scaled to fit inside the output frame with
its aspect preserved, and the leftover bars are black
(letterbox/pillarbox). Nothing is ever cropped: the whole source
frame stays visible. When the output aspect matches the source
aspect — the expected case, since the playbook's `output` follows
the source — there are no bars at all.

Footage and clip playback decode sequentially through one ffmpeg
pipe per layer (the render loop walks t monotonically, so a
forward-only decoder is enough; a backward jump restarts the pipe
with -ss). Sampled frames are extracted one at a time with ffmpeg
-ss seeks and cached as JPEGs in a temp dir, so a long section
never holds more than a few frames in memory — the box has 909MiB
and a full 343s video decoded to RAM would not fit. The sampled
frame choice is deterministic: random.Random(seed) over the
source's frame indices, so the same seed renders the same frames.

A missing asset, an unreadable video, or an unknown animation
source is a BackgroundError — raised at layer construction, before
the frame loop starts, naming the asset/source and (for a missing
asset) what the job actually has. Never a crash mid-render, never
a silent black frame.
"""

import json
import math
import os
import random
import shutil
import subprocess

from PIL import Image, ImageEnhance

DEFAULT_SAMPLE_HOLD = 0.5   # seconds each sampled frame (or group) holds
DEFAULT_SAMPLE_GROUP = 1    # frames per sample
GLITCH_BURST = 0.12         # seconds of transmission glitch at a sample change
_SAMPLE_CACHE_FRAMES = 4    # sampled frames held in memory at once


class BackgroundError(Exception):
    """A background the renderer cannot build, named plainly."""


# ---------------------------------------------------------------- animation hook
# A generative animation source: name -> callable(t, width, height)
# returning a PIL RGB image of exactly (width, height). Register one
# here (or from a plugin module) and `background animation "name"`
# resolves to it. Nothing is registered yet — the hook is the point:
# the layer model treats footage and animation as two sources for
# the same slot, so a future source needs no renderer change.
ANIMATION_SOURCES = {}


def register_animation(name, fn):
    """Register a generative animation source for `background
    animation "name"`. fn(t, width, height) -> PIL RGB image."""
    ANIMATION_SOURCES[name] = fn


# ---------------------------------------------------------------- assets
def check_asset_name(name):
    """A job asset is named by its bare filename — no directories,
    no parent references, no absolute paths. The playbook never
    carries a path; the renderer resolves the name against the
    job's assets directory."""
    if not name or name in (".", "..") or "/" in name \
            or "\\" in name or name.startswith("."):
        raise BackgroundError(
            f"background asset {name!r} is not a bare filename — "
            "name the file, not a path")


def resolve_asset(assets_dir, name):
    """A bare asset name -> its path in the job's assets directory.
    A missing asset is a clean error naming the asset and what the
    job actually has — not a crash, not a silent black frame."""
    check_asset_name(name)
    if not assets_dir or not os.path.isdir(assets_dir):
        raise BackgroundError(
            f"background asset {name!r} is missing — the job has no "
            "assets directory (upload the footage with the job: "
            "POST /jobs `assets`, or POST /jobs/{id}/assets)")
    path = os.path.join(assets_dir, name)
    if not os.path.exists(path):
        have = sorted(os.listdir(assets_dir)) or ["(none)"]
        raise BackgroundError(
            f"background asset {name!r} is missing — the job's "
            f"assets are: {', '.join(have)}")
    return path


# ---------------------------------------------------------------- probing + fit
def probe_video(path):
    """ffprobe a video file -> {duration, fps, width, height}.
    A file ffprobe cannot read is a BackgroundError, not a crash."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries",
             "stream=width,height,r_frame_rate,duration",
             "-show_entries", "format=duration",
             "-of", "json", path],
            capture_output=True, text=True, timeout=60, check=True)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired,
            FileNotFoundError) as exc:
        raise BackgroundError(
            f"cannot probe background video {os.path.basename(path)!r}: "
            f"{exc}")
    try:
        data = json.loads(out.stdout)
        stream = (data.get("streams") or [{}])[0]
        num, den = stream["r_frame_rate"].split("/")
        fps = float(num) / float(den)
        duration = float(stream.get("duration")
                         or data["format"]["duration"])
    except (KeyError, ValueError, ZeroDivisionError, IndexError) as exc:
        raise BackgroundError(
            f"cannot probe background video {os.path.basename(path)!r}: "
            f"no video stream ({exc})")
    if fps <= 0 or duration <= 0:
        raise BackgroundError(
            f"background video {os.path.basename(path)!r} has no "
            f"usable fps/duration (fps={fps}, duration={duration})")
    return {"duration": duration, "fps": fps,
            "width": int(stream["width"]), "height": int(stream["height"])}


def contain_box(src_w, src_h, dst_w, dst_h):
    """Contain fit: the (x, y, w, h) box the source occupies inside
    the output frame, aspect preserved, black bars where it does
    not fill. The whole source frame stays visible — nothing is
    ever cropped."""
    scale = min(dst_w / src_w, dst_h / src_h)
    w, h = int(src_w * scale), int(src_h * scale)
    return (dst_w - w) // 2, (dst_h - h) // 2, w, h


def _fit_filter(src_w, src_h, dst_w, dst_h):
    """The ffmpeg filter that does the contain fit in one pass:
    scale down to fit, then pad to the output size with black."""
    return (f"scale={dst_w}:{dst_h}:force_original_aspect_ratio=decrease,"
            f"pad={dst_w}:{dst_h}:(ow-iw)/2:(oh-ih)/2:black")


# ---------------------------------------------------------------- sampled frames
def sample_plan(duration, fps, seed, hold, group):
    """Deterministic sampled-frame plan for a section of `duration`
    seconds over a source of `fps` frames per second.

    Returns [(sample_start_s, [frame, ...]), ...]: one sample per
    `hold` seconds, each a start frame drawn with
    random.Random(seed) plus `group` consecutive frames after it
    (wrapping at the end of the source). The same seed, hold, group
    and source always yield the same plan — a render is
    reproducible. Pure: no ffmpeg, no disk, unit-testable."""
    total = max(1, int(duration * fps))
    n_samples = max(1, math.ceil(duration / hold))
    rng = random.Random(seed)
    plan = []
    for i in range(n_samples):
        start = rng.randrange(total)
        frames = [(start + k) % total for k in range(group)]
        plan.append((i * hold, frames))
    return plan


def apply_dim(img, dim):
    """Darken a background frame by `dim` (0..1) so the type stays
    legible: 0 is untouched, 1 is black."""
    if not dim:
        return img
    return ImageEnhance.Brightness(img).enhance(1.0 - float(dim))


def transmission_glitch(img, rng, strength):
    """Glitchy transmission-style transition over a background
    frame: an rgb channel split (red/blue shifted apart), a
    scanline overlay, and a brightness flicker. The same
    (image, rng state, strength) always yields the same frame —
    the caller seeds the rng per sample, so the glitch is
    deterministic too. Reuses the glitch prims' visual language
    (rgb-split, scanlines, flicker) as true pixel effects on the
    background, where the text-level approximations cannot reach."""
    if strength <= 0:
        return img
    w, h = img.size
    r, g, b = img.split()
    shift = max(1, int(8 * strength))
    dx_r = rng.randint(-shift, shift)
    dx_b = rng.randint(-shift, shift)
    dy = rng.randint(-2, 2)
    r = r.transform((w, h), Image.AFFINE, (1, 0, -dx_r, 0, 1, -dy))
    b = b.transform((w, h), Image.AFFINE, (1, 0, -dx_b, 0, 1, dy))
    out = Image.merge("RGB", (r, g, b))
    # scanlines: every fourth line darkened, depth follows strength.
    px = out.load()
    dark = 1.0 - 0.25 * strength
    for y in range(0, h, 4):
        for x in range(w):
            r0, g0, b0 = px[x, y]
            px[x, y] = (int(r0 * dark), int(g0 * dark), int(b0 * dark))
    # flicker: a brightness dip, depth follows strength.
    flicker = 1.0 - 0.3 * strength * rng.random()
    out = ImageEnhance.Brightness(out).enhance(flicker)
    return out


# ---------------------------------------------------------------- decoders
class _StreamDecoder:
    """Sequential ffmpeg decode pipe: yields output-size RGB frames
    at the render fps. The render loop walks t monotonically, so a
    forward-only decoder is enough; a backward jump (a loop, or a
    seek to an earlier source time) restarts the pipe with -ss."""

    def __init__(self, path, src_w, src_h, dst_w, dst_h, fps):
        """Decoder for one footage file, contain-fit to dst_w x dst_h.

        No ffmpeg process starts until the first frame is requested.
        """
        self.path = path
        self.dst_w, self.dst_h, self.fps = dst_w, dst_h, fps
        self.filter = _fit_filter(src_w, src_h, dst_w, dst_h)
        self.proc = None
        self.next_idx = None
        self.frame_bytes = dst_w * dst_h * 3

    def _start(self, t):
        self.close()
        self.proc = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", self.path,
             "-vf", self.filter, "-f", "rawvideo", "-pix_fmt", "rgb24",
             "-r", str(self.fps), "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.next_idx = int(t * self.fps)

    def frame_at(self, src_t):
        """The RGB frame at source time src_t (seconds)."""
        target = int(src_t * self.fps)
        if self.proc is None or target < self.next_idx:
            self._start(src_t)
        while self.next_idx < target:
            chunk = self.proc.stdout.read(self.frame_bytes)
            if len(chunk) < self.frame_bytes:
                # the pipe ended early (duration estimate off): start
                # over at the requested time rather than returning
                # a short frame.
                self._start(src_t)
                break
            self.next_idx += 1
        raw = self.proc.stdout.read(self.frame_bytes)
        if len(raw) < self.frame_bytes:
            self._start(src_t)
            raw = self.proc.stdout.read(self.frame_bytes)
            if len(raw) < self.frame_bytes:
                raise BackgroundError(
                    f"background video {os.path.basename(self.path)!r} "
                    "ended before its probed duration")
        self.next_idx += 1
        return Image.frombytes("RGB", (self.dst_w, self.dst_h), raw)

    def close(self):
        """Kill the ffmpeg pipe if running; safe to call repeatedly."""
        if self.proc is not None:
            try:
                self.proc.kill()
            except OSError:
                pass
            self.proc = None
            self.next_idx = None


class BackgroundLayer:
    """One section's background: a spec from the compiled plan plus
    the section's time window, yielding one output-size RGB frame
    per render time t."""

    def __init__(self, spec, section_start, section_end, assets_dir,
                 out_w, out_h, fps, tmpdir):
        """Build one section's background from its compiled-plan spec.

        kind is footage/sample/clip/animation (see ast_nodes.Background).
        Asset resolution and probing happen here, at staging, so a missing
        or unreadable asset fails the job before any frame renders rather
        than minutes into the frame loop. Raises BackgroundError with the
        asset/source named.
        """
        self.spec = spec
        self.start = float(section_start)
        self.end = float(section_end)
        self.out_w, self.out_h, self.fps = out_w, out_h, fps
        self.kind = spec.get("kind")
        self.dim = float(spec.get("dim") or 0)
        self.tmpdir = tmpdir
        self._decoder = None
        self._sample_cache = {}   # frame idx -> PIL image (<= 4 kept)
        self._sample_order = []
        if self.kind == "animation":
            name = spec.get("source")
            if name not in ANIMATION_SOURCES:
                have = sorted(ANIMATION_SOURCES) or ["(none registered)"]
                raise BackgroundError(
                    f"background animation {name!r} has no source "
                    f"registered — the animation registry holds: "
                    f"{', '.join(have)}. register one with "
                    "background.register_animation()")
            self._anim_fn = ANIMATION_SOURCES[name]
            return
        if self.kind not in ("footage", "sample", "clip"):
            raise BackgroundError(
                f"unknown background kind {self.kind!r} — expected "
                "footage, sample, clip or animation")
        path = resolve_asset(assets_dir, spec.get("asset"))
        self.path = path
        info = probe_video(path)
        self.src_duration = info["duration"]
        self.src_fps = info["fps"]
        self._src_size = (info["width"], info["height"])
        self._decoder = _StreamDecoder(
            path, info["width"], info["height"], out_w, out_h, fps)
        if self.kind == "sample":
            hold = float(spec.get("hold") or DEFAULT_SAMPLE_HOLD)
            group = int(spec.get("group") or DEFAULT_SAMPLE_GROUP)
            if hold <= 0:
                raise BackgroundError(
                    "a sample background's hold must be over 0s")
            if group < 1:
                raise BackgroundError(
                    "a sample background's group must be at least 1")
            self.hold = hold
            self.group = group
            self.plan = sample_plan(self.end - self.start, self.src_fps,
                                    spec.get("seed"), hold, group)
        elif self.kind == "clip":
            self.clip_start = float(spec.get("start"))
            self.clip_end = float(spec.get("end"))
            if self.clip_end > self.src_duration:
                raise BackgroundError(
                    f"background clip ends at {self.clip_end}s but "
                    f"{os.path.basename(path)!r} is only "
                    f"{self.src_duration:.2f}s long")
            if self.clip_start >= self.clip_end:
                raise BackgroundError(
                    "a background clip's end must come after its start")

    # -- sampled frames -------------------------------------------------
    def _sample_frame(self, frame_idx):
        """One sampled frame, extracted once to a JPEG in the temp
        dir and cached in memory (a few at a time)."""
        if frame_idx in self._sample_cache:
            return self._sample_cache[frame_idx]
        src_t = frame_idx / self.src_fps
        tmp = os.path.join(self.tmpdir, f"sample-{frame_idx}.jpg")
        if not os.path.exists(tmp):
            sw, sh = self._src_size
            filt = _fit_filter(sw, sh, self.out_w, self.out_h)
            subprocess.run(
                ["ffmpeg", "-v", "error", "-ss", f"{src_t:.3f}",
                 "-i", self.path, "-vf", filt, "-frames:v", "1",
                 "-q:v", "4", "-y", tmp],
                check=True, timeout=120)
        img = Image.open(tmp).convert("RGB")
        self._sample_cache[frame_idx] = img
        self._sample_order.append(frame_idx)
        while len(self._sample_order) > _SAMPLE_CACHE_FRAMES:
            old = self._sample_order.pop(0)
            self._sample_cache.pop(old, None)
        return img

    # -- per-frame ------------------------------------------------------
    def frame_at(self, t):
        """(PIL RGB image of the output size, memoization key) for
        render time t. The key changes whenever the background
        frame does, so the frame loop's reuse still works."""
        rel = t - self.start
        if self.kind == "animation":
            img = self._anim_fn(t, self.out_w, self.out_h)
            if img.size != (self.out_w, self.out_h):
                img = img.resize((self.out_w, self.out_h))
            img = apply_dim(img.convert("RGB"), self.dim)
            return img, ("animation", self.spec.get("source"),
                         int(t * self.fps))
        if self.kind == "footage":
            src_t = rel % self.src_duration
            img = apply_dim(self._decoder.frame_at(src_t), self.dim)
            return img, ("footage", os.path.basename(self.path),
                         int(src_t * self.fps))
        if self.kind == "clip":
            span = self.clip_end - self.clip_start
            src_t = self.clip_start + (rel % span)
            img = apply_dim(self._decoder.frame_at(src_t), self.dim)
            return img, ("clip", os.path.basename(self.path),
                         int(src_t * self.fps))
        # sample: one sample per hold; a group of frames plays in
        # order inside the hold; the first GLITCH_BURST of each
        # sample carries the transmission glitch, decaying.
        idx = max(0, min(int(rel / self.hold), len(self.plan) - 1))
        _sample_start, frames = self.plan[idx]
        in_sample = rel - idx * self.hold
        per_frame = self.hold / len(frames)
        gidx = min(int(in_sample / per_frame), len(frames) - 1)
        img = self._sample_frame(frames[gidx])
        if in_sample < GLITCH_BURST:
            strength = 1.0 - in_sample / GLITCH_BURST
            rng = random.Random(
                f"{self.spec.get('seed')}:{idx}:{gidx}")
            img = transmission_glitch(img.copy(), rng, strength)
        img = apply_dim(img, self.dim)
        key = ("sample", os.path.basename(self.path), idx, gidx,
               int(t * self.fps) if in_sample < GLITCH_BURST else -1)
        return img, key

    def close(self):
        """Release the footage decoder pipe, if one was opened."""
        if self._decoder is not None:
            self._decoder.close()


class BackgroundCompositor:
    """All of a job's section backgrounds, in section order: the
    frame at time t is the active section's background, or None
    (black stage) outside every background section."""

    def __init__(self, backgrounds, assets_dir, out_w, out_h, fps,
                 tmpdir):
        """Build every section layer up front (fail fast on bad assets).

        backgrounds is [{spec, start, end}] in section order, as collected
        by render_plan.apply_section.
        """
        self.layers = []
        for bg in backgrounds:
            self.layers.append(BackgroundLayer(
                bg["spec"], bg["start"], bg["end"], assets_dir,
                out_w, out_h, fps, tmpdir))

    def frame_at(self, t):
        """(PIL RGB image or None, memoization key or None)."""
        for layer in self.layers:
            if layer.start <= t < layer.end:
                return layer.frame_at(t)
        return None, None

    def close(self):
        """Close every layer's decoder pipe."""
        for layer in self.layers:
            layer.close()


def cleanup_tmpdir(tmpdir):
    """Remove a background temp dir (sampled frames), ignoring errors.

    Cleanup must never mask the render's own result or failure.
    """
    shutil.rmtree(tmpdir, ignore_errors=True)
