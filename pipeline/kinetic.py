"""Kinetic typography frame renderer — layer 0 element/attribute/tween model.

Design doc: ~/workspace/suno/lyric-video/design-2026-12-02.md (v0.2).
Attributes are what an element has; a primitive is one attribute tweened
over time. Each tween takes a duration mode — 'stretch' (to the element's
sung duration) or 'fixed' (a fixed clock) — plus how long it holds.
Settled Dec 4 (oz): both as parameters. Defaults: stretch for per-letter
work, fixed for fly-ins (0.3s in, hold until the word ends).

Attributes (design doc layer 0):
  position, scale, rotation, opacity, color, blur, tracking, kerning,
  skew, content.
Render support in this module (completed Dec 4, primitives explorer):
  position / scale / opacity / rotation / blur / color — full tween support
  tracking / kerning — tweened; the text image is re-rendered when they
    change (cached by value; the slow path, noted not hidden). kerning
    tweens a 0..1 multiplier over a base pair-spacing dict.
  skew — affine shear on the element image
  content — discrete swap via Element.add_swap(t, image); a swap is not
    a tween. crossfade between two contents is two elements + opacity.
  create/spawn — spawn_dust / spawn_ring helpers (short-lived elements
    with their own tweens). relations — partition_times, sequence_times,
    beat_grid, split_word_to_letters.

An Element is a pre-rendered RGBA image (text or image) plus base
attributes plus a list of Tweens. The renderer evaluates every tween at
time t and composites the element. Static frames are memoized by the
driver (identical attribute state -> reuse last frame bytes).
"""
import math
import random

from PIL import Image, ImageDraw, ImageFont, ImageFilter

# ---------------------------------------------------------------- easings
def linear(p):
    """Easing: constant rate. p is progress 0..1."""
    return p

def ease_out_quad(p):
    """Easing: quadratic deceleration into the end value."""
    return 1.0 - (1.0 - p) * (1.0 - p)

def ease_out_cubic(p):
    """Easing: cubic deceleration into the end value."""
    return 1.0 - (1.0 - p) ** 3

def ease_in_out_cubic(p):
    """Easing: cubic acceleration then deceleration, symmetric."""
    if p < 0.5:
        return 4.0 * p ** 3
    return 1.0 - (-2.0 * p + 2.0) ** 3 / 2.0

def ease_out_back(p, s=1.70158):
    # overshoots past 1, then settles back to 1 — the "pop"
    """Easing: overshoots past 1 then settles back — the 'pop'.
    s controls overshoot strength.
    """
    c1 = s
    c3 = c1 + 1.0
    return 1.0 + c3 * (p - 1.0) ** 3 + c1 * (p - 1.0) ** 2

EASINGS = {
    "linear": linear,
    "ease_out_quad": ease_out_quad,
    "ease_out_cubic": ease_out_cubic,
    "ease_in_out_cubic": ease_in_out_cubic,
    "ease_out_back": ease_out_back,
}

MODES = ("stretch", "fixed")


def _clamp01(p):
    return 0.0 if p < 0.0 else (1.0 if p > 1.0 else p)


class Tween:
    """One attribute tweened over time.

    attr: attribute name. t0: start (seconds). duration: seconds — for
    mode 'stretch' the driver sets this from the element's sung duration
    (or a slice of it); for 'fixed' it is a clock duration. v0 -> v1 are
    the attribute values (numbers, or (x, y) tuples for position, or an
    (r, g, b) tuple for color). easing: name in EASINGS. mode is recorded
    for the staging plan; evaluation only uses t0/duration/easing.
    """

    def __init__(self, attr, t0, duration, v0, v1, mode="fixed",
                 easing="linear"):
        """One attribute tween: attr from v0 to v1 starting at t0.

        mode is 'fixed' (duration seconds) or 'stretch' (duration already
        resolved against the unit's window by the caller). Unknown mode
        or easing asserts — a bad plan must fail at staging, not render
        wrong. v0/v1 may be scalars or tuples (position/color).
        """
        assert mode in MODES, f"unknown duration mode {mode!r}"
        assert easing in EASINGS, f"unknown easing {easing!r}"
        self.attr = attr
        self.t0 = float(t0)
        self.duration = float(duration)
        self.v0 = v0
        self.v1 = v1
        self.mode = mode
        self.easing = easing

    def value_at(self, t):
        """Eased value at time t, clamped to the tween window.

        Tuple values interpolate component-wise. A non-positive duration
        is an instant set to v1.
        """
        if self.duration <= 0:
            return self.v1
        p = _clamp01((t - self.t0) / self.duration)
        e = EASINGS[self.easing](p)
        if isinstance(self.v0, tuple):
            return tuple(a + (b - a) * e for a, b in zip(self.v0, self.v1))
        return self.v0 + (self.v1 - self.v0) * e

    def __repr__(self):
        return (f"Tween({self.attr} {self.t0:.2f}+{self.duration:.2f}s "
                f"{self.mode}/{self.easing} {self.v0}->{self.v1})")


# ---------------------------------------------------------------- text layout
def fit_font_size(text, font_path, max_width, max_size, min_size=12):
    """Largest bold size (<= max_size) at which text fits max_width px."""
    size = max_size
    while size > min_size:
        font = ImageFont.truetype(font_path, size)
        w = font.getlength(text)
        if w <= max_width:
            return size, font
        # shrink proportionally, then step down to converge
        size = max(min_size, int(size * max_width / w) - 1)
    return min_size, ImageFont.truetype(font_path, min_size)


def text_image(text, font_path, size, color, tracking=0, kerning=None,
               stroke_width=0, stroke_fill=(0, 0, 0, 255)):
    """Render text to an RGBA image. tracking adds uniform px between
    letters; kerning is a dict {(left, right): extra_px} applied per pair.
    Returns (image, (width, height))."""
    font = ImageFont.truetype(font_path, size)
    if not tracking and not kerning:
        tmp = Image.new("RGBA", (8, 8))
        d = ImageDraw.Draw(tmp)
        bbox = d.textbbox((0, 0), text, font=font, stroke_width=stroke_width)
        w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        img = Image.new("RGBA", (w + 4, h + 4), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.text((2 - bbox[0], 2 - bbox[1]), text, font=font, fill=color,
               stroke_width=stroke_width, stroke_fill=stroke_fill)
        return img, (w, h)
    # letter-by-letter layout for tracking/kerning
    widths = []
    total = 0
    for i, ch in enumerate(text):
        w = font.getlength(ch)
        widths.append(w)
        total += w
        if i < len(text) - 1:
            total += tracking
            if kerning:
                total += kerning.get((ch, text[i + 1]), 0)
    ascent, descent = font.getmetrics()
    h = ascent + descent
    img = Image.new("RGBA", (math.ceil(total) + 4, h + 4), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    x = 2.0
    for i, ch in enumerate(text):
        d.text((x, 2), ch, font=font, fill=color,
               stroke_width=stroke_width, stroke_fill=stroke_fill)
        x += widths[i]
        if i < len(text) - 1:
            x += tracking
            if kerning:
                x += kerning.get((ch, text[i + 1]), 0)
    return img, (math.ceil(total), h)


# ---------------------------------------------------------------- element
class Element:
    """A drawable element: a pre-rendered RGBA image + base attributes +
    tweens. Active window [enter, exit]; outside it the element is not
    drawn. Attributes are evaluated per tween; the last tween whose t0 <= t
    wins for its attribute (tweens on the same attribute must not overlap
    in time — the driver guarantees that)."""

    def __init__(self, image, cx, cy, enter, exit, color=None,
                 base_scale=1.0, base_opacity=1.0, base_rotation=0.0,
                 base_blur=0.0, base_skew=0.0, base_tracking=0.0,
                 base_kerning_scale=1.0, tag=""):
        """One drawable unit: a settled-size RGBA image at centre (cx, cy),
        visible enter..exit, with base transform state tweens modify.

        color is the text color (r, g, b, a) or None; tag labels the
        element for logs/debugging. See the class docstring.
        """
        self.image = image  # RGBA PIL image at settled size
        self.base_cx = cx
        self.base_cy = cy
        self.enter = float(enter)
        self.exit = float(exit)
        self.base_scale = base_scale
        self.base_opacity = base_opacity
        self.base_rotation = base_rotation
        self.base_blur = base_blur
        self.base_skew = base_skew
        self.base_tracking = base_tracking
        self.base_kerning_scale = base_kerning_scale
        self.color = color  # (r,g,b,a) or None; color tweens re-render text
        self.tag = tag
        self.tweens = []
        self.swaps = []  # [(t, image)] — discrete content swaps
        self._text_spec = None  # (text, font_path, size, tracking, kerning)
        self._render_cache = {}  # (tracking, kerning_scale, color) -> image

    def add(self, tween):
        """Attach a Tween; returns self for chaining."""
        self.tweens.append(tween)
        return self

    def set_text_spec(self, text, font_path, size, tracking=0, kerning=None,
                      kerning_scale=1.0):
        """Lets tracking/kerning/color tweens re-render this text element.
        The element's current image is assumed rendered with (tracking,
        kerning scaled by kerning_scale, color) — that triple seeds the
        render cache, so the base state reuses self.image."""
        self._text_spec = (text, font_path, size, tracking, kerning)
        self.base_tracking = tracking
        self.base_kerning_scale = kerning_scale
        base_key = (round(tracking, 1), round(kerning_scale, 2),
                    tuple(self.color) if self.color else None)
        self._render_cache[base_key] = self.image
        return self

    def add_swap(self, t, image):
        """Discrete content swap at time t: after t the element shows
        `image` instead of its base image (last swap wins). A swap is not
        a tween — it changes content, which is discrete by definition."""
        self.swaps.append((float(t), image))
        self.swaps.sort(key=lambda p: p[0])
        return self

    def _attr(self, name, t, base):
        best = None
        for tw in self.tweens:
            if tw.attr == name and tw.t0 <= t:
                if best is None or tw.t0 >= best.t0:
                    best = tw
        return best.value_at(t) if best is not None else base

    def state_at(self, t):
        """Attribute values at time t. Returns None when outside [enter, exit]."""
        if t < self.enter or t >= self.exit:
            return None
        swap_idx = -1
        for k, (t0, _img) in enumerate(self.swaps):
            if t0 <= t:
                swap_idx = k
        return {
            "cx": self._attr("position", t, (self.base_cx, self.base_cy))[0],
            "cy": self._attr("position", t, (self.base_cx, self.base_cy))[1],
            "scale": self._attr("scale", t, self.base_scale),
            "opacity": self._attr("opacity", t, self.base_opacity),
            "rotation": self._attr("rotation", t, self.base_rotation),
            "blur": self._attr("blur", t, self.base_blur),
            "skew": self._attr("skew", t, self.base_skew),
            "color": self._attr("color", t, self.color),
            "tracking": self._attr("tracking", t, self.base_tracking),
            "kerning": self._attr("kerning", t, self.base_kerning_scale),
            "content": swap_idx,
        }

    def image_at(self, state):
        # content swap first: a swapped image is used as-is (transforms
        # still apply; tracking/kerning/color re-render does not — the
        # swap image is pre-rendered).
        """The image to draw for a state_at() state dict.

        A content swap wins as-is (pre-rendered; transforms still apply,
        tracking/kerning/color re-render does not). Otherwise text
        elements re-render when tracking/kerning/color depart from base,
        cached by that triple.
        """
        if state["content"] >= 0:
            img = self.swaps[state["content"]][1]
        else:
            img = self.image
        # tracking / kerning / color re-render (text elements only)
        if self._text_spec is not None and state["content"] < 0:
            color = state["color"]
            # color components are floats mid-tween — PIL needs ints, and
            # rounding them keeps the cache key stable across frames.
            ckey = tuple(int(round(c)) for c in color) if color else None
            key = (round(state["tracking"], 1), round(state["kerning"], 2),
                   ckey)
            base_key = (round(self.base_tracking, 1),
                        round(self.base_kerning_scale, 2),
                        tuple(self.color) if self.color else None)
            if key != base_key:
                if key not in self._render_cache:
                    text, font_path, size, _trk, kerning = self._text_spec
                    kdict = None
                    if kerning:
                        kdict = {p: v * key[1] for p, v in kerning.items()}
                    rgba = (ckey[0], ckey[1], ckey[2],
                            ckey[3] if len(ckey) > 3 else 255) \
                        if ckey else self.color
                    self._render_cache[key], _ = text_image(
                        text, font_path, size, rgba, key[0], kdict)
                img = self._render_cache[key]
        # skew (shear x by tan(angle) * y) then rotation then scale then blur
        if state["skew"]:
            w, h = img.size
            shear = math.tan(math.radians(state["skew"]))
            # centered shear: output_x = input_x + shear * (y - h/2), so
            # the affine (output -> input) is (1, -shear, shear*h/2).
            # the old form used (1, +shear, ...) with the centering term
            # only for positive shear, which mirrored the visual direction
            # and left the negative shear uncentered (the line shifted
            # instead of shearing symmetrically).
            img = img.transform(
                (int(w + abs(shear) * h), h), Image.AFFINE,
                (1, -shear, shear * h / 2, 0, 1, 0),
                resample=Image.BICUBIC)
        if state["rotation"]:
            img = img.rotate(state["rotation"], resample=Image.BICUBIC,
                             expand=True)
        s = state["scale"]
        if s != 1.0:
            w, h = img.size
            nw, nh = max(1, round(w * s)), max(1, round(h * s))
            img = img.resize((nw, nh), Image.BICUBIC)
        if state["blur"]:
            img = img.filter(ImageFilter.GaussianBlur(state["blur"]))
        if state["opacity"] < 1.0:
            a = img.split()[3].point(lambda v: int(v * state["opacity"]))
            img = img.copy()
            img.putalpha(a)
        return img


# ---------------------------------------------------------------- renderer
class Renderer:
    """Renders frames of size W x H at fps on a solid background color,
    or over a background image (0.9.8: a section background layer —
    footage or animation — composited underneath the type)."""

    def __init__(self, width=1024, height=1024, fps=24, bg=(0, 0, 0)):
        """Stage size, frame rate, and solid background color.

        Defaults are the original 1024x1024 @ 24fps stage; 0.9.8
        parameterizes size via the playbook `output` or render request.
        """
        self.width = width
        self.height = height
        self.fps = fps
        self.bg = bg

    def frame(self, t, elements, bg_image=None):
        # (0.9.8) bg_image is a full-frame RGB image (the background
        # layer's frame for t); the type composites over it. without
        # one the stage is the solid background color, as before.
        """Composite one frame at time t: elements in list order over
        bg_image (the background layer's frame) or the solid stage color.
        Elements outside their enter/exit window are skipped.
        """
        if bg_image is not None:
            canvas = bg_image.convert("RGB")
            if canvas.size != (self.width, self.height):
                canvas = canvas.resize((self.width, self.height))
        else:
            canvas = Image.new("RGB", (self.width, self.height), self.bg)
        for el in elements:
            st = el.state_at(t)
            if st is None:
                continue
            img = el.image_at(st)
            x = int(round(st["cx"] - img.size[0] / 2))
            y = int(round(st["cy"] - img.size[1] / 2))
            canvas.paste(img, (x, y), img)
        return canvas

    def state_key(self, t, elements):
        """Hashable snapshot of everything visible at t, for memoization."""
        key = []
        for el in elements:
            st = el.state_at(t)
            if st is None:
                continue
            key.append((el.tag,
                        round(st["cx"], 1), round(st["cy"], 1),
                        round(st["scale"], 3), round(st["opacity"], 3),
                        round(st["rotation"], 2), round(st["blur"], 2),
                        round(st["skew"], 2),
                        tuple(st["color"]) if st["color"] else None,
                        round(st["tracking"], 1), round(st["kerning"], 2),
                        st["content"]))
        return tuple(key)


# ---------------------------------------------------------------- create / spawn
def dot_image(d, color):
    """A filled circle of diameter d (px) in RGBA color."""
    img = Image.new("RGBA", (d, d), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((0, 0, d - 1, d - 1), fill=color)
    return img


def ring_image(d, color, width=4):
    """A ring (ellipse outline) of diameter d."""
    img = Image.new("RGBA", (d, d), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((0, 0, d - 1, d - 1), outline=color, width=width)
    return img


def spawn_dust(cx, cy, t0, color=(255, 255, 255, 255), n=10, spread=90,
               life=0.5, seed=0, size=7, tag="dust"):
    """create/spawn: n short-lived dust motes bursting from (cx, cy) at t0.
    Each mote flies outward (seeded random angle/distance), shrinks and
    fades. Deterministic per seed. Returns a list of Elements."""
    rng = random.Random(seed)
    els = []
    for i in range(n):
        ang = rng.uniform(0, 2 * math.pi)
        dist = rng.uniform(0.3, 1.0) * spread
        dx, dy = math.cos(ang) * dist, math.sin(ang) * dist
        img = dot_image(size, color)
        el = Element(img, cx, cy, t0, t0 + life, tag=f"{tag}{i}")
        el.add(Tween("position", t0, life, (cx, cy), (cx + dx, cy + dy),
                     mode="fixed", easing="ease_out_quad"))
        el.add(Tween("opacity", t0, life, 1.0, 0.0,
                     mode="fixed", easing="linear"))
        el.add(Tween("scale", t0, life, 1.0, 0.25,
                     mode="fixed", easing="ease_out_quad"))
        els.append(el)
    return els


def spawn_ring(cx, cy, t0, color=(255, 255, 255, 255), r0=12, r1=110,
               life=0.6, tag="ring"):
    """create/spawn: an expanding ring (a ripple) from (cx, cy) at t0.
    Scales up and fades out. Returns a one-element list."""
    d = 32
    img = ring_image(d, color, width=5)
    el = Element(img, cx, cy, t0, t0 + life, tag=tag)
    el.add(Tween("scale", t0, life, r0 / (d / 2), r1 / (d / 2),
                 mode="fixed", easing="ease_out_quad"))
    el.add(Tween("opacity", t0, life, 0.9, 0.0,
                 mode="fixed", easing="linear"))
    return [el]


# ---------------------------------------------------------------- relations
def partition_times(start, end, n):
    """partition: split [start, end] into n equal slices. Returns a list
    of (t0, duration) — the letter-by-letter reveal uses one slice per
    letter."""
    if n <= 0:
        return []
    dur = (end - start) / n
    return [(start + i * dur, dur) for i in range(n)]


def sequence_times(start, per_dur, n, gap=0.0):
    """sequencing: n staggered start times, each per_dur long, gap apart.
    Each item's tween starts when the previous one's ends (gap 0)."""
    return [start + i * (per_dur + gap) for i in range(n)]


def beat_grid(start, end, bpm, phase=0.0):
    """coupling: beat times on a fixed grid (60/bpm seconds apart) — one
    element's attribute can follow the beat by keying tweens to these
    times. Returns a list of beat times in [start, end)."""
    if bpm <= 0:
        return []
    step = 60.0 / bpm
    t = start + phase
    out = []
    while t < end:
        out.append(t)
        t += step
    return out


def split_word_to_letters(text, font_path, size, color, tracking=0):
    """Per-letter split: renders each character to its own image, for
    letter-by-letter reveals (partition + sequencing over the letters).
    Returns a list of {char, image, width}."""
    font = ImageFont.truetype(font_path, size)
    letters = []
    for ch in text:
        w = font.getlength(ch)
        img, _ = text_image(ch, font_path, size, color, tracking=0)
        letters.append({"char": ch, "image": img, "width": w})
    return letters
