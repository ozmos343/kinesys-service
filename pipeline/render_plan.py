"""Generic v2-plan renderer for the kinesys service.

Reads a compiled v2 staging plan (``format: kinetic-staging-plan``,
``format_version: 2``) plus word timings + line alignment and renders
the video (h264 crf 20, aac 192k) — the same output spec as
render_service.py, which stays the fallback when a job has no plan.
CLI shape mirrors render_service.py::

  render_plan.py --words PATH --alignment PATH --audio PATH --out PATH
      --plan PATH [--strat PATH] [--font PATH] [--start S] [--end E]
      [--validate] [--width W] [--height H] [--fps F]
      [--assets-dir DIR]

--plan is the compiled plan JSON (a playbook or a single strategy).
--strat is the job's uploaded .strat file, if any: an unqualified
``use "name"`` resolves to it when it defines that name, else to the
system library. ``@system/name`` resolves to the built-in library
(error if unknown, naming what is in it); ``@handle/name`` is an error
(no registry in the service yet).

Output size (0.9.8): the stage is parameterized, not hardcoded. A
playbook may declare ``output W x H [, F fps]``; --width/--height/
--fps on the command line win over it; without either the stage is
the original 1024x1024 @ 24fps. Layout constants scale from the
1024 originals, so the default render is exactly the old stage.
--assets-dir is the job's assets directory: a section background
names its footage by bare filename and the renderer resolves it
there (see pipeline/background.py).

Value interpretations (the DSL spec leaves these to the renderer):
  position  — from/to are pixel offsets from the element's slot
              (axes may be given singly; a ``%`` value is % of the
              frame, 1024px). the tween is applied as absolute slot +
              offset, so a ``y +180px -> 0px`` flies in from below.
  scale     — a multiplier (uniform). an ``x``/``y`` pair with equal
              values is uniform; unequal axes are an error (kinetic.py
              scale is a single multiplier).
  rotation  — degrees, about the element centre, unless a pivot is
              given: an external pivot is approximated by a chord —
              the element rotates about the pivot point and its centre
              travels the arc's chord (a position tween alongside the
              rotation tween). an internal pivot (0..100% both axes)
              is rendered as a plain centre rotation.
  opacity   — 0..1.
  color     — hex (``#rrggbb``) or a name (white/black/gold/green/pink/
              cyan); the text image is re-rendered through the tween.
  blur      — px of gaussian blur. tracking — px of letter spacing.
  kerning   — a pair kerning with a 0 from is a multiplier ramp over a
              base pair dict ``{pair: to}``; a pair kerning with a
              nonzero from is an error; kerning with no pair is
              treated as tracking (documented fallback).
  skew      — degrees of shear.
  content   — ``swap to "text"`` is a discrete swap at the tween time;
              ``replace "old" with "new"`` swaps the element's text
              image at the tween time when the text contains ``old``
              (``morph`` is rendered as the same swap — the char-by-
              char morph is not implemented); ``swap to asset ...``
              is an error (no asset registry).
  hold      — recorded only: a tween's end value persists until the
              next tween on that attribute, so hold is already the
              behaviour. stagger — successive units in one application
              start ``k * stagger * unit_window`` apart (letters are
              exempt: partition_times already sequences them).
  duration  — ``stretch`` tweens run the element's window (word sung
              duration, or one letter slice); ``fixed`` tweens run the
              given clock seconds. ``stretch 1/2`` (0.8.5) runs a
              fraction of the window — the fraction is a rational in
              (0, 1], expanded here at render time because the window
              comes from the job's fresh word timings.

Composition rules (decisions taken here, flagged in the test record):
  - an element is identified by (granularity, unit). the FIRST layout
    to claim a unit wins its slot; a later strategy for the same unit
    adds its prims to the same element (prims compose; layouts do not
    duplicate the text). a note is printed when a later layout differs.
  - (0.9.6) a line and its words are never BOTH drawn: a word prim
    on a line-staged line splits the line — the line element drops
    and its words carry the line's tweens (position offsets
    re-derived per word); later line prims distribute to the words.
    word elements replace the line image, never layer over it.
    a link trigger or create anchor never builds an element to read
    its schedule or slot: trigger times come from the word/line
    timings, anchor slots from the staged position (or the line
    layout when unstaged), and a spawn anchored `at word center`
    sits on that word, not at screen centre.
  - a word/line/letter element is invisible before its first tween
    (enter is pulled forward to the earliest tween t0 in a post-pass)
    and fades out at its layout exit; a letter element enters at its
    slice t0 with base_opacity 0.0 (the v1 bug fix), unless it never
    receives an opacity tween, in which case it is opaque.
  - display text comes from the lyric sheet's tokens, not whisper's
    strings (the slice-1 casing bug): display words are built the same
    way build_word_timings.py builds them for demo_song — a flat
    SequenceMatcher over lyric tokens vs whisper tokens, per display
    word, with interpolation for unmatched words.
  - words in no section, and sections with no staging at all, fall
    back to the default fly-in/scale driver (render_service.py's
    time model), so every word is staged.
  - build shapes square/grid/row/column are slot layouts (a single
    column of lyric-line rows, <=4 rows per chunk, bricks land in
    sung order — the four shapes share this slot layout; the build
    block's prims carry the landing, e.g. slide-from-left vs
    rise-from-below). arc is its own slot layout (one circular arc,
    all the target's words in sung order — radius/sweep/center/
    orientation, flip (0.8.4) mirrors it to a smile; see _arc_slots;
    the arc was removed from the grammar in 0.8.2 for want of
    geometry and implemented in 0.8.3 with the geometry the spec now
    defines). layout ``pun`` is an error (it needs an asset). create ``svg``/``formula`` units are errors;
    create ``dust``/``ring`` use kinetic.py's spawn helpers with the
    block's moves layered on top.
  - a link fires once, at build time: the trigger time is computed
    from the referenced element's tween schedule (event lands/starts/
    ends, an opacity-style condition solved by sampling the schedule,
    ``is visible`` = enter, ``is hidden`` = exit, a named prim =
    that prim's tween end, a named invocation = that invocation's
    span) and the action's prims/create are scheduled from it.
  - linger / overhang (0.8.5, oz's standing invariant: a tween may
    linger but must never block the next element from occurring on
    time): tween durations never drive element exit — an element
    exits on its layout schedule (active end + OUT_DUR) whatever its
    tweens do — so a lingering tween can never block the next
    element, and linger is per-element, not global. a fractional
    stretch that starts at its element's own start ends at most at
    the window end; one that starts late (a link trigger, a
    stagger) may end past the element's exit, in which case it runs
    its full authored duration, holds its final value, and the
    staging notes say so. the video is rendered to exactly the
    audio duration, so nothing past the song end is ever rendered:
    overhang past the song end is bounded by construction (0s of
    video), and needs no cap.
  - anything else the plan asks for that cannot be expressed fails
    the job with a RenderPlanError naming the unsupported feature —
    never a silent wrong render. see COVERAGE below.

Coverage matrix (v0.2 feature -> status):
  sections by line range / by time window      implemented
  song-wide uses/moves/directives/links        implemented
  strategy-level uses (recursive, depth 5)     implemented
  unqualified use (workspace .strat, else system) implemented
  @system/ use                                  implemented
  @handle/ use                                  ERROR (no registry)
  bare sugar names (rgb-split etc.)             implemented (compiler
                                                already normalises them
                                                to uses in the JSON)
  named prims / named invocations + links      implemented
  condition links (attr threshold / visible)   implemented (sampling)
  prims position/scale/rotation/opacity/color/ implemented
  blur/tracking/skew                            implemented
  fractional stretch (`stretch 1/2`)            implemented (0.8.5;
                                                fraction of the window,
                                                render-time expansion;
                                                overrun noted, never
                                                blocking — see above)
  kerning pair (from 0) / kerning bare          implemented / fallback
                                                to tracking
  kerning pair (nonzero from)                   ERROR
  content swap to text / replace (+morph swap)  implemented
  content swap to asset                         ERROR
  rotation pivot (external)                     APPROXIMATION (chord)
  create text / dust / ring                     implemented
  create svg / formula                          ERROR
  build square / grid / row / column           implemented (one
                                                column of line rows;
                                                prims carry the
                                                landing)
  build arc                                     implemented (one
                                                circular arc, words by
                                                width, tangent or
                                                upright, flip for a
                                                smile; 0.8.3, flip 0.8.4)
  build persist section / song / phrase         implemented
  output size / fps (0.9.8)                     implemented (a playbook's
                                                `output W x H [, F fps]`,
                                                or --width/--height/--fps;
                                                layout constants scale
                                                from the 1024 originals,
                                                so the default is exactly
                                                the old stage)
  section background (0.9.8)                    implemented (footage /
                                                sample / clip under the
                                                type, contain fit, dim;
                                                animation resolves
                                                through the registry —
                                                ERROR when unregistered;
                                                missing asset is a clean
                                                error at staging, never
                                                a crash mid-render)
  layout line / center-stack / structure        implemented
  layout pun                                    ERROR (needs asset)
  granularity word / line / char                implemented
  granularity phrase / block / element /       implemented (phrase =
  section                                       phrase grouping,
                                                block/section = whole
                                                scope, element = word)
  palette colours                               implemented (colours[0]
                                                oz/solo, colours[1] aux)
  stagger                                       implemented (words/lines;
                                                letters via partition)
  hold                                          no-op (values persist)
  on-block targets                              implemented (compiler
                                                folds them into moves)
  version pins on use                           implemented (mismatch is
                                                an error)
"""
import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
from difflib import SequenceMatcher

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from kinetic import (Element, Renderer, Tween, EASINGS, fit_font_size,
                     text_image, split_word_to_letters, partition_times,
                     spawn_dust, spawn_ring)
from background import BackgroundError, cleanup_tmpdir
from render_timing import RenderClock
from PIL import ImageFont

FONT_DEFAULT = "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"

W, H, FPS = 1024, 1024, 24
BASE_FONT = 150
MAX_WIDTH = 920
MAX_ROWS_H = 620


def configure_output(width, height, fps):
    """(0.9.8) parameterize the stage: the output size and frame
    rate, from the plan's `output` or the CLI flags (which win).
    The layout constants scale from the 1024x1024 originals, so
    the default is exactly the old stage: MAX_WIDTH 920, MAX_ROWS_H
    620, BASE_FONT 150. A hand-written plan carrying an insane size
    is rejected here, not silently clamped."""
    global W, H, FPS, BASE_FONT, MAX_WIDTH, MAX_ROWS_H
    for what, val, lo, hi in (("width", width, 64, 4096),
                              ("height", height, 64, 4096),
                              ("fps", fps, 1, 60)):
        if not isinstance(val, int) or isinstance(val, bool) \
                or not lo <= val <= hi:
            raise RenderPlanError(
                f"output {what} must be a whole number from {lo} to "
                f"{hi} — got {val!r}")
    W, H, FPS = width, height, fps
    BASE_FONT = max(24, int(150 * min(W, H) / 1024))
    MAX_WIDTH = int(W * 920 / 1024)
    MAX_ROWS_H = int(H * 620 / 1024)


def output_from_plan(plan, cli_width, cli_height, cli_fps):
    """(0.9.8) the stage size for a job: CLI flags win over the
    plan's `output`, which wins over the 1024x1024 @ 24fps default.
    A partial CLI override (only --width) fills the rest from the
    plan, then the default."""
    out = plan.get("output") or {}
    width = cli_width if cli_width is not None else out.get("width", 1024)
    height = cli_height if cli_height is not None \
        else out.get("height", 1024)
    fps = cli_fps if cli_fps is not None else out.get("fps", 24)
    return width, height, fps
OUT_DUR = 0.12
LINGER = 0.35
PHRASE_GAP = 1.5
GRID_MAX_ROWS = 4
DEFAULT_COLORS = {"oz": (255, 255, 255, 255),
                  "aux": (255, 209, 102, 255),
                  "solo": (255, 255, 255, 255)}
NAMED_COLORS = {"white": "#ffffff", "black": "#000000",
                "gold": "#ffd166", "green": "#00ff66",
                "pink": "#ff5da2", "cyan": "#00e5d0"}
MAX_USE_DEPTH = 5


class RenderPlanError(Exception):
    """A v2 plan feature this renderer cannot express, named plainly."""


# ---------------------------------------------------------------- display words
def norm_tokens(text):
    """Lowercase alphanumeric tokens, for lyric/whisper matching only
    (same normalisation as align_upload.norm_tokens).
    """
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return [t for t in text.split() if t]


def build_display_words(whisper_words, events):
    """Display words from the lyric sheet, timed by whisper.

    Same algorithm as build_word_timings.py (demo_song): flat
    SequenceMatcher over lyric tokens vs whisper tokens; each display
    word (lyric text split on spaces) takes the span of its matched
    whisper tokens, interpolated between neighbouring anchors when
    unmatched. Returns [{word, start, end, voice, line, method}]."""
    lines = [{"text": e["text"], "voice": e.get("voice", "solo")}
             for e in events]
    lyr_tokens = []
    line_token_span = []
    for ln in lines:
        toks = norm_tokens(ln["text"])
        line_token_span.append((len(lyr_tokens), len(lyr_tokens) + len(toks)))
        lyr_tokens.extend(toks)
    w_tokens, w_times = [], []
    for wd in whisper_words:
        for t in norm_tokens(wd["word"]):
            w_tokens.append(t)
            w_times.append((wd["start"], wd["end"]))
    sm = SequenceMatcher(a=lyr_tokens, b=w_tokens, autojunk=False)
    tok_map = {}
    for a0, b0, size in sm.get_matching_blocks():
        for k in range(size):
            tok_map[a0 + k] = b0 + k
    words_out = []
    for i, ln in enumerate(lines):
        ev = events[i]
        a0, _a1 = line_token_span[i]
        disp_words = ln["text"].split()
        per_word = []
        t_idx = a0
        for dw in disp_words:
            toks = norm_tokens(dw)
            n = len(toks)
            idxs = list(range(t_idx, t_idx + n))
            t_idx += n
            matched = [(j, tok_map[j]) for j in idxs if j in tok_map]
            # (0.9.2) an anchor is only usable if its whisper span
            # overlaps this line's event span. difflib matches
            # globally, so a repeated word (e.g. "the") can anchor
            # to a token from another chorus; that anchor time is
            # meaningless here and the interpolation then spills
            # the line's words past its own end. dropped anchors
            # fall back to even spread inside the span.
            matched = [(j, b) for j, b in matched
                       if w_times[b][1] >= ev["start"]
                       and w_times[b][0] <= ev["end"]]
            if matched:
                s = min(w_times[b][0] for _, b in matched)
                e = max(w_times[b][1] for _, b in matched)
                per_word.append({"word": dw, "start": s, "end": e,
                                 "voice": ln["voice"], "line": i + 1,
                                 "method": "matched" if len(matched) == n
                                 else "partial", "_anchor": True})
            else:
                per_word.append({"word": dw, "start": None, "end": None,
                                 "voice": ln["voice"], "line": i + 1,
                                 "method": "interp", "_anchor": False})
        anchors = [(k, pw) for k, pw in enumerate(per_word) if pw["_anchor"]]
        if not anchors:
            span = ev["end"] - ev["start"]
            for k, pw in enumerate(per_word):
                pw["start"] = ev["start"] + span * k / len(per_word)
                pw["end"] = ev["start"] + span * (k + 1) / len(per_word)
        else:
            first_k, first = anchors[0]
            if first_k > 0:
                span = first["start"] - ev["start"]
                for k in range(first_k):
                    pw = per_word[k]
                    pw["start"] = ev["start"] + span * k / first_k
                    pw["end"] = ev["start"] + span * (k + 1) / first_k
            for (k1, a1w), (k2, a2w) in zip(anchors, anchors[1:]):
                gap = a2w["start"] - a1w["end"]
                n_mid = k2 - k1 - 1
                if n_mid > 0 and gap > 0:
                    for j in range(n_mid):
                        pw = per_word[k1 + 1 + j]
                        pw["start"] = a1w["end"] + gap * j / n_mid
                        pw["end"] = a1w["end"] + gap * (j + 1) / n_mid
                elif n_mid > 0:
                    for j in range(n_mid):
                        pw = per_word[k1 + 1 + j]
                        pw["start"] = pw["end"] = a1w["end"]
            last_k, last = anchors[-1]
            if last_k < len(per_word) - 1:
                n_tail = len(per_word) - 1 - last_k
                span = ev["end"] - last["end"]
                for j in range(n_tail):
                    pw = per_word[last_k + 1 + j]
                    pw["start"] = last["end"] + span * j / n_tail
                    pw["end"] = last["end"] + span * (j + 1) / n_tail
        for pw in per_word:
            pw["start"] = max(ev["start"], min(pw["start"], ev["end"] - 0.05))
            pw["end"] = max(pw["start"] + 0.05, min(pw["end"], ev["end"]))
        for k in range(1, len(per_word)):
            if per_word[k]["start"] < per_word[k - 1]["end"]:
                # (0.9.2) never push a word past its own line end:
                # a start at/after the next line's first word makes
                # the renderer fade it out before it ever appears.
                per_word[k]["start"] = min(per_word[k - 1]["end"],
                                            ev["end"] - 0.05)
                per_word[k]["end"] = min(max(per_word[k]["end"],
                                              per_word[k]["start"] + 0.05),
                                         ev["end"])
        for pw in per_word:
            pw.pop("_anchor")
            words_out.append(pw)
    return words_out


# ---------------------------------------------------------------- context
class Ctx:
    """Mutable staging context for one render: display words, alignment
    lines, and everything apply_* accumulates into it — elements, the
    word->elements map, phrases, backgrounds, notes.

    section_of starts as a stub returning None and is replaced with
    the plan-aware map after plan load (phrases are rebuilt then).
    """
    def __init__(self, words, lines, duration, font, colors):
        """words are display words (lyric text, whisper times); lines are
        alignment events; colors maps voice name to RGBA.
        """
        self.words = words            # display words
        self.lines = lines            # alignment events
        self.duration = duration
        self.font = font
        self.colors = colors
        self.elements = []
        self.by_key = {}              # (granularity, unit_id) -> Element(s)
        self.word_elements = {}       # word idx -> [elements covering it]
        self.words_by_line = {}
        for i, wd in enumerate(words):
            self.words_by_line.setdefault(wd["line"], []).append(i)
        self.line_text = {}
        for ln in lines:
            idxs = self.words_by_line.get(ln["line"], [])
            self.line_text[ln["line"]] = " ".join(
                words[i]["word"] for i in idxs) or ln["text"]
        self.phrases = build_phrases(lines, self.section_of)
        self._phrase_layouts = {}     # phrase id -> (size, rows)
        self._build_layouts = {}      # (tuple(lines), chunk) -> (size, rows)
        self.named_prims = {}         # scope id -> {name: (els, t0, dur)}
        self.named_invocations = {}   # scope id -> {name: (starts, lands, ends)}
        self.spawned = {}             # name -> [elements]
        self._struct_slots = {}       # word idx -> (cx, cy, size)
        self._structure_persist = "section"
        self._structure_clear = None
        self.notes = []
        self._split_lines = set()  # lines split to words (0.9.6)
        # (0.9.8) section backgrounds: [{"start", "end", "spec",
        # "section"}] — collected by apply_section from each
        # section's `background`, in section order. The compositor
        # is built from this after staging.
        self.backgrounds = []

    def note(self, msg):
        """Record a staging note and print it to the job log."""
        self.notes.append(msg)
        print(f"  note: {msg}", flush=True)

    def section_of(self, line_no):
        """Section name owning a line, or None. Stub until main installs
        the plan-aware map; phrase splitting depends on it.
        """
        return None  # replaced by plan-aware fn after plan load

    def next_start(self, i):
        """Next word's start time, or the song duration for the last word."""
        if i + 1 < len(self.words):
            return self.words[i + 1]["start"]
        return self.duration

    def line_span(self, line_no):
        """(start, end) sung span of a lyric line, from the alignment
        event, falling back to its words' span; None if unknown.
        """
        for ln in self.lines:
            if ln["line"] == line_no:
                return ln["start"], ln["end"]
        idxs = self.words_by_line.get(line_no, [])
        if not idxs:
            return None
        return (self.words[idxs[0]]["start"], self.words[idxs[-1]]["end"])

    def register(self, word_idx, element):
        # (0.9.4) the render list holds each element ONCE. a line
        # element is registered once per word in its line, and the
        # old code appended it to ctx.elements every time — so a
        # 6-word line was drawn 6 times, compounding its opacity
        # N-fold (1 - (1-op)^N): a 0.75 outro line rendered at ~1.0,
        # a 0.12 fade-in at ~0.54. word_elements still maps every
        # word to the element (that mapping is per-word by design);
        # only the draw list dedupes.
        """Register an element as covering word_idx (or None).

        The draw list holds each element once — see the inline comment:
        appending per word compounded opacity N-fold. The per-word map
        still records every covering word.
        """
        if element not in self.elements:
            self.elements.append(element)
        if word_idx is not None:
            self.word_elements.setdefault(word_idx, []).append(element)


def build_phrases(lines, section_of, per_line=None):
    # (0.9.3) `per_line` is the set of line numbers whose section
    # carries `phrase per line`: each such line starts a new phrase,
    # so its elements exit at its own end instead of piling up until
    # the phrase end. Without it, a fast section (gaps < 1.5s) is one
    # long phrase and every line in it stays on screen until the last
    # line ends — nine lines at once in verse 3 of dj - stupid people
    # take 44, which is exactly the pile oz called overwhelming.
    """Group alignment lines into phrases: a new phrase starts after
    a gap over PHRASE_GAP, at a section change, or at a per_line line
    (0.9.3 `phrase per line`). Phrase end is when line elements exit,
    so this grouping is what keeps fast sections from piling up.
    """
    phrases = []
    cur = [lines[0]]
    for prev, e in zip(lines, lines[1:]):
        gap = e["start"] - prev["end"]
        if gap > PHRASE_GAP or section_of(e["line"]) != section_of(prev["line"]) or (per_line and e["line"] in per_line):
            phrases.append(cur)
            cur = [e]
        else:
            cur.append(e)
    phrases.append(cur)
    return phrases


def phrase_of(ctx, word_idx):
    """(phrase index, phrase lines) containing a word, or (None, None)."""
    line_no = ctx.words[word_idx]["line"]
    for pi, ph in enumerate(ctx.phrases):
        if any(ln["line"] == line_no for ln in ph):
            return pi, ph
    return None, None


def phrase_end(ctx, word_idx):
    """End time of a word's phrase (its own end if in no phrase)."""
    _pi, ph = phrase_of(ctx, word_idx)
    if ph is None:
        return ctx.words[word_idx]["end"]
    return ph[-1]["end"]


def _fit_line_rows(ctx, line_nos, max_font=BASE_FONT, max_w=MAX_WIDTH,
                   max_h=MAX_ROWS_H):
    """Lay out lyric lines as display rows (the line grouping rule):
    one row per lyric line, words in sung order, never wrapped. One
    shared size per set of rows. Returns (size, rows) where rows =
    [{line, cy, slots}] and slots = [(word_idx, cx, width), ...]."""
    for size in range(max_font, 23, -5):
        font = ImageFont.truetype(ctx.font, size)
        space = font.getlength(" ")
        rows = []
        fits = True
        for line_no in line_nos:
            widx = ctx.words_by_line.get(line_no, [])
            widths = [font.getlength(ctx.words[i]["word"]) for i in widx]
            line_w = sum(widths) + space * (len(widths) - 1)
            if line_w > max_w:
                fits = False
                break
            rows.append((line_no, widx, widths))
        if not fits:
            continue
        line_h = size * 1.3
        if len(rows) * line_h > max_h:
            continue
        total_h = len(rows) * line_h
        out = []
        for li, (line_no, widx, widths) in enumerate(rows):
            line_w = sum(widths) + space * (len(widths) - 1)
            x = W // 2 - line_w / 2
            cy = H // 2 - total_h / 2 + li * line_h + line_h / 2
            slots = []
            for i, w in zip(widx, widths):
                slots.append((i, x + w / 2, w))
                x += w + space
            out.append({"line": line_no, "cy": cy, "slots": slots})
        return size, out
    size = 24
    font = ImageFont.truetype(ctx.font, size)
    space = font.getlength(" ")
    line_h = size * 1.3
    out = []
    total_h = len(line_nos) * line_h
    for li, line_no in enumerate(line_nos):
        widx = ctx.words_by_line.get(line_no, [])
        widths = [font.getlength(ctx.words[i]["word"]) for i in widx]
        line_w = sum(widths) + space * (len(widths) - 1)
        x = W // 2 - line_w / 2
        cy = H // 2 - total_h / 2 + li * line_h + line_h / 2
        slots = []
        for i, w in zip(widx, widths):
            slots.append((i, x + w / 2, w))
            x += w + space
        out.append({"line": line_no, "cy": cy, "slots": slots})
    print(f"  WARNING: rows fell to 24px floor (lines {line_nos})",
          flush=True)
    return size, out


def phrase_layout(ctx, phrase):
    """Memoized (font size, rows) layout for a phrase — layout is
    recomputed per prim otherwise, and it does not change mid-render.
    """
    key = tuple(ln["line"] for ln in phrase)
    if key not in ctx._phrase_layouts:
        ctx._phrase_layouts[key] = _fit_line_rows(
            ctx, [ln["line"] for ln in phrase])
    return ctx._phrase_layouts[key]


def _letter_slots(ctx, word_idx, cx, size):
    wd = ctx.words[word_idx]
    letters = split_word_to_letters(wd["word"], ctx.font, size,
                                    ctx.colors[wd["voice"]])
    total = sum(l["width"] for l in letters)
    x = cx - total / 2
    out = []
    for l in letters:
        out.append((l, x + l["width"] / 2))
        x += l["width"]
    return out


def _fade_out(el, t0, dur=OUT_DUR):
    # (0.9.6) the fade is tagged so a line split can tell it apart
    # from the line's own opacity prims and not replay it: each
    # word element carries its own exit fade already.
    tw = Tween("opacity", t0, dur, 1.0, 0.0, mode="fixed",
               easing="linear")
    tw._is_exit_fade = True
    el.add(tw)


# ---------------------------------------------------------------- strategy resolution
class Resolver:
    """Resolves `use` entries to compiled strategy JSON."""

    def __init__(self, workspace_strat_path, strats=None):
        """Strategy resolution sources, in precedence order: playground
        strats (name -> compiled strategy, workspace-first), the single
        uploaded workspace .strat, then the system library. See the
        inline comment on why playground strategies win.
        """
        self.workspace = None
        self.workspace_name = None
        if workspace_strat_path and os.path.exists(workspace_strat_path):
            from dsl import compile_source
            with open(workspace_strat_path, encoding="utf-8") as fh:
                src = fh.read()
            self.workspace = compile_source(src, filename="strat.strat")
            self.workspace_name = self.workspace.get("name")
        # Playground render strategies (Dec 8, 2026): a dict of
        # name -> compiled strategy JSON, from --strats-json. These
        # are the section strategies as authored in the playground
        # (they may share names with system strategies but carry
        # the user's own spec), so they win over both the single
        # workspace .strat and the system library.
        self.strats = {}
        for name, strat in (strats or {}).items():
            if isinstance(strat, dict) and strat.get("kind") == "strategy":
                self.strats[self._norm(str(name))] = strat
        from dsl import system_library
        self.system_library = system_library

    def _norm(self, name):
        return name.replace("-", " ")

    def resolve(self, use):
        """A use dict -> compiled strategy JSON (kind == strategy)."""
        name = use["strategy"]
        ns = use.get("namespace")
        version = use.get("version")
        if ns == "handle":
            raise RenderPlanError(
                f"use \"@{name}\" — @handle/ namespaces have no registry "
                "in this service yet, so the strategy cannot be resolved")
        if ns == "system":
            names = sorted(self.system_library.system_names())
            if name not in names and self._norm(name) not in names:
                raise RenderPlanError(
                    f"unknown system strategy \"{name}\" — the system "
                    f"library holds: {', '.join(names)}")
            strat = self.system_library.load_system_strategy(
                name if name in names else self._norm(name))
        else:
            # playground strategies first, then the single workspace
            # .strat, then the system library (oz, Dec 4).
            if self._norm(name) in self.strats:
                strat = self.strats[self._norm(name)]
            elif (self.workspace is not None
                    and (self.workspace_name == name
                         or self._norm(self.workspace_name or "")
                         == self._norm(name))):
                strat = self.workspace
            else:
                names = sorted(self.system_library.system_names())
                if name in names or self._norm(name) in names:
                    strat = self.system_library.load_system_strategy(
                        name if name in names else self._norm(name))
                else:
                    raise RenderPlanError(
                        f"unknown strategy \"{name}\" — no playground "
                        "strategy defines it, no workspace "
                        ".strat defines it and it is not in the system "
                        f"library ({', '.join(names)})")
        if version is not None and strat.get("version") != version:
            raise RenderPlanError(
                f"strategy \"{name}\" pinned @ v{version} but the "
                f"available version is v{strat.get('version')}")
        return strat

    def system_strategies(self):
        """The built-in system strategy library, name -> compiled strategy."""
        return self.system_library.list_system_strategies()


def _load_strats(path):
    """--strats-json: {name: compiled strategy JSON}, or {} when
    absent. A bad file is a hard error — silently rendering with
    the system library instead would stage the wrong moves."""
    if not path:
        return {}
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise RenderPlanError(
            f"strats file {path} is not a {{name: strategy}} object")
    return data


# ---------------------------------------------------------------- scope / target resolution
def _word_index(ctx, index, line_no):
    """1-based word index within a line -> global word idx (or None)."""
    idxs = ctx.words_by_line.get(line_no, [])
    if 1 <= index <= len(idxs):
        return idxs[index - 1]
    return None


def resolve_target_words(ctx, target, scope_words, scope_lines):
    """A target JSON -> (word idxs, line nos) it addresses.

    {"granularity": ...} means the current scope. A bare word[n] with
    no line means the nth word of every line in scope. Everything
    else is absolute (a target may address outside its section)."""
    if target is None:
        return list(scope_words), list(scope_lines)
    if "granularity" in target:
        g = target["granularity"]
        if g in ("word", "element"):
            return list(scope_words), list(scope_lines)
        if g == "line":
            return list(scope_words), list(scope_lines)
        if g in ("char", "chars"):
            return list(scope_words), list(scope_lines)
        if g in ("phrase", "block", "section"):
            return list(scope_words), list(scope_lines)
        raise RenderPlanError(f"unknown granularity {g!r}")
    kind = target.get("kind")
    if kind == "word":
        if "line" in target:
            wi = _word_index(ctx, target["index"], target["line"])
            return ([wi] if wi is not None else []), [target["line"]]
        if "index" in target:
            out = []
            for ln in scope_lines:
                wi = _word_index(ctx, target["index"], ln)
                if wi is not None:
                    out.append(wi)
            return out, list(scope_lines)
        return list(scope_words), list(scope_lines)
    if kind == "line":
        if "index" in target:
            ln = target["index"]
            return list(ctx.words_by_line.get(ln, [])), [ln]
        return list(scope_words), list(scope_lines)
    if kind in ("chars", "char"):
        of = target.get("of") or {}
        words, _lines = resolve_target_words(ctx, of, scope_words,
                                             scope_lines)
        return words, _lines
    if kind == "group":
        return group_words(ctx, target["name"])
    if kind == "range":
        lo, hi = target["lines"]
        lines = [ln for ln in range(lo, hi + 1)]
        words = []
        for ln in lines:
            words.extend(ctx.words_by_line.get(ln, []))
        return words, lines
    if kind == "spawned":
        return [], []
    if kind == "named":
        raise RenderPlanError(
            "a named target cannot be resolved to words here — "
            "it is only valid as a link trigger")
    raise RenderPlanError(f"unknown target kind {kind!r} in {target!r}")


def group_words(ctx, name):
    """(word indices, line numbers) a declared plan group covers.

    Raises RenderPlanError naming the declared groups for an unknown
    name — a typo'd group must fail staging, not stage nothing.
    """
    groups = ctx.plan_groups
    if name not in groups:
        raise RenderPlanError(
            f"unknown group \"{name}\" — the plan declares groups: "
            f"{', '.join(sorted(groups)) or '(none)'}")
    lines = []
    for r in groups[name]:
        if "lines" in r:
            lo, hi = r["lines"]
            lines.extend(range(lo, hi + 1))
    words = []
    for ln in lines:
        words.extend(ctx.words_by_line.get(ln, []))
    return words, lines


def narrow_scope(ctx, scope_words, scope_lines, target):
    """A `use ... on <target>` narrows the strategy's scope."""
    if target is None:
        return list(scope_words), list(scope_lines)
    words, lines = resolve_target_words(ctx, target, scope_words,
                                        scope_lines)
    return words, lines


# ---------------------------------------------------------------- element creation
def _color(voice_colors, voice):
    return voice_colors.get(voice, (255, 255, 255, 255))


def _slot_for_word_center(ctx, word_idx):
    """Center-stack slot for one word: (cx, cy, size)."""
    wd = ctx.words[word_idx]
    size, _ = fit_font_size(wd["word"], ctx.font, MAX_WIDTH, BASE_FONT)
    return W // 2, H // 2, size


def _slot_for_line_center(ctx, line_no):
    text = ctx.line_text[line_no]
    size, _ = fit_font_size(text, ctx.font, MAX_WIDTH, BASE_FONT)
    return W // 2, H // 2, size


def _slot_for_word_line(ctx, word_idx):
    """Line-layout slot for one word: (cx, cy, size) from its phrase."""
    _pi, ph = phrase_of(ctx, word_idx)
    size, rows = phrase_layout(ctx, ph)
    for row in rows:
        for (i, cx, _w) in row["slots"]:
            if i == word_idx:
                return cx, row["cy"], size
    raise RenderPlanError(f"no line-layout slot for word {word_idx}")


def _slot_for_line_line(ctx, line_no):
    """Line-layout slot for a whole line: (cx, cy, size, width)."""
    _pi, ph = None, None
    idxs = ctx.words_by_line.get(line_no, [])
    if idxs:
        _pi, ph = phrase_of(ctx, idxs[0])
    if ph is None:
        return W // 2, H // 2, BASE_FONT, 0
    size, rows = phrase_layout(ctx, ph)
    for row in rows:
        if row["line"] == line_no:
            slots = row["slots"]
            if not slots:
                return W // 2, row["cy"], size, 0
            x0 = slots[0][1] - slots[0][2] / 2
            x1 = slots[-1][1] + slots[-1][2] / 2
            return (x0 + x1) / 2, row["cy"], size, x1 - x0
    return W // 2, H // 2, size, 0


def _exit_for_word(ctx, word_idx, layout):
    """(enter, exit, fade_start) for a word element under a layout."""
    wd = ctx.words[word_idx]
    start = wd["start"]
    if layout == "line":
        clear = phrase_end(ctx, word_idx)
        return start, clear + OUT_DUR, clear
    if layout == "structure":
        if ctx._structure_persist == "phrase":
            clear = phrase_end(ctx, word_idx)
        elif ctx._structure_persist == "song":
            clear = ctx.duration
        else:
            clear = ctx._structure_clear if ctx._structure_clear \
                is not None else ctx.duration
        return start, clear + OUT_DUR, clear
    # center-stack (and anything else): next word, or linger.
    nxt = ctx.next_start(word_idx)
    if nxt - wd["end"] < 1.0:
        active_end = nxt
    else:
        active_end = wd["end"] + LINGER
    if word_idx == len(ctx.words) - 1:
        active_end = ctx.duration
    return start, active_end + OUT_DUR, active_end


def ensure_word_element(ctx, word_idx, layout, exit_override=None):
    """One Element per word, keyed so the first layout to claim the
    word wins its slot; later claims reuse it (see module docstring)."""
    key = ("word", word_idx)
    if key in ctx.by_key:
        el = ctx.by_key[key]
        if getattr(el, "_layout", None) != layout:
            ctx.note(f"word {word_idx} ({ctx.words[word_idx]['word']!r}) "
                     f"already laid out as {getattr(el, '_layout', '?')}; "
                     f"{layout} layout ignored, prims compose on the "
                     "existing element")
        return el
    wd = ctx.words[word_idx]
    color = _color(ctx.colors, wd["voice"])
    if layout == "line":
        cx, cy, size = _slot_for_word_line(ctx, word_idx)
    elif layout == "structure":
        cx, cy, size = _slot_for_word_structure(ctx, word_idx)
    else:
        cx, cy, size = _slot_for_word_center(ctx, word_idx)
    img, (tw, th) = text_image(wd["word"], ctx.font, size, color)
    enter, exit_, fade = _exit_for_word(ctx, word_idx, layout)
    if exit_override is not None:
        exit_, fade = exit_override + OUT_DUR, exit_override
    el = Element(img, cx, cy, enter, exit_, color=color,
                 tag=f"w{word_idx}:{wd['word']}")
    el.set_text_spec(wd["word"], ctx.font, size)
    el._layout = layout
    el._slot = (cx, cy)
    el._size = size
    el._word_idx = word_idx
    if fade is not None:
        _fade_out(el, fade)
    ctx.by_key[key] = el
    ctx.register(word_idx, el)
    return el


def ensure_line_element(ctx, line_no, layout):
    """One Element per whole line."""
    key = ("line", line_no)
    if key in ctx.by_key:
        return ctx.by_key[key]
    span = ctx.line_span(line_no)
    if span is None:
        raise RenderPlanError(f"line {line_no} has no words or span")
    start, end = span
    text = ctx.line_text[line_no]
    voice = ctx.lines[line_no - 1]["voice"] if 0 < line_no <= len(ctx.lines) \
        else "solo"
    color = _color(ctx.colors, voice)
    if layout == "line":
        cx, cy, size, _w = _slot_for_line_line(ctx, line_no)
        clear = end
        idxs = ctx.words_by_line.get(line_no, [])
        if idxs:
            clear = phrase_end(ctx, idxs[0])
        exit_, fade = clear + OUT_DUR, clear
    else:
        cx, cy, size = _slot_for_line_center(ctx, line_no)
        exit_, fade = end + OUT_DUR, end
    img, (tw, th) = text_image(text, ctx.font, size, color)
    el = Element(img, cx, cy, start, exit_, color=color,
                 tag=f"line{line_no}:{text[:20]}")
    el.set_text_spec(text, ctx.font, size)
    el._layout = layout
    el._slot = (cx, cy)
    el._size = size
    el._line_no = line_no
    if fade is not None:
        _fade_out(el, fade)
    ctx.by_key[key] = el
    idxs = ctx.words_by_line.get(line_no, [])
    for i in idxs:
        ctx.register(i, el)
    return el


def ensure_letter_elements(ctx, word_idx, layout, char_range=None):
    """Letter elements for one word, partitioned across its sung
    duration (averaged letter timings). Letters enter at their slice
    t0 with base_opacity 0.0. Returns [(element, slice_t0, slice_dur,
    char_index)]."""
    key = ("chars", word_idx)
    if key in ctx.by_key:
        els = ctx.by_key[key]
    else:
        wd = ctx.words[word_idx]
        color = _color(ctx.colors, wd["voice"])
        if layout == "line":
            cx, cy, size = _slot_for_word_line(ctx, word_idx)
        elif layout == "structure":
            cx, cy, size = _slot_for_word_structure(ctx, word_idx)
        else:
            cx, cy, size = _slot_for_word_center(ctx, word_idx)
        _enter, exit_, fade = _exit_for_word(ctx, word_idx, layout)
        slices = partition_times(wd["start"], wd["end"], len(wd["word"]))
        els = []
        for (ltr, lcx), (t0, dur) in zip(
                _letter_slots(ctx, word_idx, cx, size), slices):
            el = Element(ltr["image"], lcx, cy, t0, exit_, color=color,
                         base_opacity=0.0,
                         tag=f"w{word_idx}|L:{ltr['char']}")
            el._is_letter = True
            el.set_text_spec(ltr["char"], ctx.font, size)
            el._layout = layout
            el._slot = (lcx, cy)
            el._size = size
            el._word_idx = word_idx
            if fade is not None:
                _fade_out(el, fade)
            els.append(el)
            ctx.register(word_idx, el)
        ctx.by_key[key] = els
    if char_range is None:
        out = []
        wd = ctx.words[word_idx]
        slices = partition_times(wd["start"], wd["end"], len(wd["word"]))
        for k, (el, (t0, dur)) in enumerate(zip(els, slices)):
            out.append((el, t0, dur, k))
        return out
    lo, hi = char_range
    wd = ctx.words[word_idx]
    slices = partition_times(wd["start"], wd["end"], len(wd["word"]))
    out = []
    for k in range(lo - 1, min(hi, len(els))):
        el = els[k]
        t0, dur = slices[k]
        out.append((el, t0, dur, k))
    return out


def ensure_phrase_elements(ctx, phrase_lines, layout):
    """Phrase granularity: the phrase's words as one unit each — the
    prims apply per word, sharing the phrase's layout."""
    words = []
    for ln in phrase_lines:
        words.extend(ctx.words_by_line.get(ln, []))
    return words


# ---------------------------------------------------------------- 0.9.6: split + trigger/anchor schedules
def _slot_for_word_actual(ctx, word_idx):
    """(cx, cy, w, h) for a word's real slot — where it is staged,
    or where the line layout puts it. Used by anchors: a spawn
    anchored at a word sits on that word, not at screen centre.
    Never creates an element."""
    el = ctx.by_key.get(("word", word_idx))
    if el is not None:
        w, h = el.image.size
        return el._slot[0], el._slot[1], w, h
    try:
        cx, cy, size = _slot_for_word_line(ctx, word_idx)
    except RenderPlanError:
        return W // 2, H // 2, 0, 0
    wd = ctx.words[word_idx]
    _img, (tw, th) = text_image(wd["word"], ctx.font, size,
                                _color(ctx.colors, wd["voice"]))
    return cx, cy, tw, th


def _slot_for_line_actual(ctx, line_no):
    """(cx, cy, w, h) for a line's real slot, without creating an
    element."""
    el = ctx.by_key.get(("line", line_no))
    if el is not None:
        w, h = el.image.size
        return el._slot[0], el._slot[1], w, h
    try:
        cx, cy, size, _w = _slot_for_line_line(ctx, line_no)
    except RenderPlanError:
        return W // 2, H // 2, 0, 0
    text = ctx.line_text.get(line_no, "")
    _img, (tw, th) = text_image(text, ctx.font, size,
                                _color(ctx.colors, "solo"))
    return cx, cy, tw, th


def _schedule_for_word(ctx, word_idx):
    """(enter, exit, entry_dur) for a word's trigger schedule —
    when it starts, when it clears, how long its entry tween runs.
    Uses the staged element when one exists, else the word's own
    timings. Never creates an element: resolving a trigger used to
    build a full-size center-stack word element just to read its
    schedule, and that element flashed on screen at the word's
    start (0.8.8 fixed the same hazard for build bricks; the
    trigger path still had it — dj - stupid people v3 showed a
    150px "Hate" over the chorus line)."""
    el = ctx.by_key.get(("word", word_idx))
    if el is not None:
        entry = 0.3
        if el.tweens:
            entry = min(el.tweens, key=lambda tw: tw.t0).duration
        return el.enter, el.exit, entry
    wd = ctx.words[word_idx]
    _s, exit_, _f = _exit_for_word(ctx, word_idx, "center-stack")
    return wd["start"], exit_, 0.3


def _schedule_for_line(ctx, line_no):
    """(enter, exit, entry_dur) for a line's trigger schedule.
    Never creates an element."""
    el = ctx.by_key.get(("line", line_no))
    if el is not None:
        entry = 0.3
        if el.tweens:
            entry = min(el.tweens, key=lambda tw: tw.t0).duration
        return el.enter, el.exit, entry
    span = ctx.line_span(line_no)
    if span is None:
        raise RenderPlanError(f"line {line_no} has no words or span")
    start, end = span
    return start, end + OUT_DUR, 0.3


def _schedule_for_letters(ctx, word_idx):
    """(enter, exit, entry_dur) for a word's letter schedule.
    Never creates elements."""
    els = ctx.by_key.get(("chars", word_idx))
    if els:
        entry = 0.3
        first = min((tw for el in els for tw in el.tweens),
                    key=lambda tw: tw.t0, default=None)
        if first is not None:
            entry = first.duration
        return (min(el.enter for el in els),
                max(el.exit for el in els), entry)
    wd = ctx.words[word_idx]
    slices = partition_times(wd["start"], wd["end"], len(wd["word"]))
    _s, exit_, _f = _exit_for_word(ctx, word_idx, "center-stack")
    return slices[0][0], exit_, slices[0][1]


def _split_line(ctx, line_no):
    """Word elements REPLACE a line element, never layer over it.

    A line staged at both granularities — line prims and word prims
    on the same words — used to draw the whole line image plus each
    word image on top of it, double-drawing every glyph (and worse
    when the two disagree on scale or position mid-tween: the word
    appears twice, at two sizes). Splitting drops the line element,
    stages every word of the line as its own line-layout element,
    and replays the line's tweens onto each word (position offsets
    re-derived from the word's own slot, so a line rise still rises
    the whole line together). The exit fade is not replayed — each
    word element carries its own. A split line stays split: later
    line prims distribute to its words instead of rebuilding the
    line element. When a line prim and a word prim target the same
    attribute, the word prim wins after the word's start (the
    existing last-tween-wins rule) — so a section that wants both
    should put the shared treatment in the word prims."""
    el = ctx.by_key.pop(("line", line_no), None)
    if el is None:
        return
    if el in ctx.elements:
        ctx.elements.remove(el)
    idxs = ctx.words_by_line.get(line_no, [])
    for i in idxs:
        lst = [e for e in ctx.word_elements.get(i, []) if e is not el]
        if lst:
            ctx.word_elements[i] = lst
        else:
            ctx.word_elements.pop(i, None)
    slot = el._slot
    tweens = [tw for tw in el.tweens
              if not getattr(tw, "_is_exit_fade", False)]
    for i in idxs:
        wel = ensure_word_element(ctx, i, "line")
        wsx, wsy = wel._slot
        for tw in tweens:
            v0, v1 = tw.v0, tw.v1
            if tw.attr == "position" and isinstance(v0, tuple):
                v0 = (wsx + (v0[0] - slot[0]),
                      wsy + (v0[1] - slot[1]))
                v1 = (wsx + (v1[0] - slot[0]),
                      wsy + (v1[1] - slot[1]))
            wel.add(Tween(tw.attr, tw.t0, tw.duration, v0, v1,
                          mode=tw.mode, easing=tw.easing))
    ctx._split_lines.add(line_no)
    ctx.note(f"line {line_no} split to words: its line element is "
             f"dropped, its {len(idxs)} words carry the line's "
             f"{len(tweens)} tweens")


# ---------------------------------------------------------------- prim translation
def _parse_color(value):
    if isinstance(value, str):
        v = value.strip().lower()
        if v in NAMED_COLORS:
            v = NAMED_COLORS[v]
        m = re.fullmatch(r"#([0-9a-f]{6})", v)
        if m:
            h = m.group(1)
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)
        m = re.fullmatch(r"#([0-9a-f]{3})", v)
        if m:
            h = m.group(1)
            return (int(h[0] * 2, 16), int(h[1] * 2, 16),
                    int(h[2] * 2, 16), 255)
    raise RenderPlanError(f"cannot parse color {value!r} — use #rrggbb "
                          "or white/black/gold/green/pink/cyan")


def _num_axis(val):
    """A {"value": n, "unit": u} axis -> (number, unit)."""
    if isinstance(val, dict):
        return val["value"], val.get("unit")
    return val, None


def _offset_px(val, unit):
    if unit == "%":
        return float(val) / 100.0 * W
    return float(val)


def _position_offsets(move):
    """from/to dicts -> ((fx, fy), (tx, ty)) pixel offsets from slot."""
    def one(d):
        x = y = 0.0
        if isinstance(d, dict):
            if "x" in d:
                v, u = _num_axis(d["x"])
                x = _offset_px(v, u)
            if "y" in d:
                v, u = _num_axis(d["y"])
                y = _offset_px(v, u)
        return (x, y)
    return one(move.get("from")), one(move.get("to"))


def _tween_dur(move, window):
    d = move["duration"]
    if d["mode"] == "stretch":
        # 0.8.5: fractional stretch — a rational share of the window,
        # expanded here at render time because the window comes from
        # the job's fresh word timings (the same reason pulse
        # expansion would be render-time). the compiler already
        # rejects fractions outside (0, 1]; a hand-written plan
        # carrying one is rejected here too, not silently clamped.
        frac = d.get("fraction")
        if frac is not None:
            try:
                num = int(frac["num"])
                den = int(frac["den"])
            except (KeyError, TypeError, ValueError):
                raise RenderPlanError(
                    f"stretch fraction {frac!r} needs integer num/den")
            if den <= 0 or num <= 0 or num > den:
                raise RenderPlanError(
                    f"stretch fraction {num}/{den} is out of range — a "
                    "fraction of the window must be over 0 and at most 1")
            return max(window * num / den, 0.01), "stretch"
        return max(window, 0.01), "stretch"
    if d["mode"] == "fixed":
        if "value" not in d:
            raise RenderPlanError("a fixed duration needs a value")
        return max(float(d["value"]), 0.01), "fixed"
    raise RenderPlanError(f"unknown duration mode {d['mode']!r}")


def _check_easing(move):
    e = move.get("easing", "linear")
    if e not in EASINGS:
        raise RenderPlanError(f"unknown easing {e!r} — the renderer "
                              f"knows: {', '.join(sorted(EASINGS))}")
    return e


def apply_prim_to_element(ctx, move, el, t0, window, stagger_idx=0,
                          stagger_span=1):
    """Apply one prim move to one element.

    t0 is the tween start (the unit's own start, a letter slice start,
    or a link trigger time); window is the unit's sung duration (for
    stretch). stagger offsets successive units' starts."""
    attr = move["attribute"]
    easing = _check_easing(move)
    if move.get("stagger") is not None and stagger_span > 1 \
            and not getattr(el, "_is_letter", False):
        # letters are exempt: partition_times already sequences them.
        t0 = t0 + stagger_idx * float(move["stagger"]) * max(window, 0.01)
    dur, mode = _tween_dur(move, window)
    if move.get("duration", {}).get("fraction") is not None \
            and t0 + dur > el.exit + 1e-9:
        # fractional stretch, overrun (0.8.5): a tween that starts
        # late — a link trigger, or a stagger — can end past its
        # element's exit. it runs its full authored duration and
        # holds its final value (Tween.value_at clamps); the element
        # still exits on its own layout schedule, so the linger can
        # never block the next element — but the tail is invisible
        # (the element is not drawn outside [enter, exit]), so the
        # staging notes say so instead of staying silent. a
        # fractional stretch that starts at the element's own start
        # can never overrun: it ends at most at the window end.
        ctx.note(
            f"fractional stretch on {attr} of {el.tag or 'element'} "
            f"ends {t0 + dur - el.exit:.2f}s past the element exit — "
            "the tween holds its final value and the element still "
            "exits on schedule")
    if attr == "position":
        (fx, fy), (tx, ty) = _position_offsets(move)
        sx, sy = el._slot
        el.add(Tween("position", t0, dur, (sx + fx, sy + fy),
                     (sx + tx, sy + ty), mode=mode, easing=easing))
        return
    if attr == "scale":
        frm, to = move.get("from"), move.get("to")
        if isinstance(frm, dict):
            fx = _num_axis(frm["x"])[0] if "x" in frm else None
            fy = _num_axis(frm["y"])[0] if "y" in frm else None
            tx = _num_axis(to["x"])[0] if "x" in to else None
            ty = _num_axis(to["y"])[0] if "y" in to else None
            if fx is not None and fy is not None and fx != fy:
                raise RenderPlanError(
                    f"non-uniform scale {fx} -> {tx} x {fy} -> {ty} is "
                    "not supported — kinetic.py scale is one multiplier")
            frm, to = (fx if fx is not None else fy), \
                     (tx if tx is not None else ty)
        el.add(Tween("scale", t0, dur, float(frm), float(to),
                     mode=mode, easing=easing))
        return
    if attr == "rotation":
        frm, to = float(move["from"]), float(move["to"])
        el.add(Tween("rotation", t0, dur, frm, to, mode=mode,
                     easing=easing))
        pivot = move.get("pivot")
        if pivot:
            _add_pivot_chord(ctx, el, pivot, frm, to, t0, dur, mode,
                             easing)
        return
    if attr == "opacity":
        el.add(Tween("opacity", t0, dur, float(move["from"]),
                     float(move["to"]), mode=mode, easing=easing))
        return
    if attr == "color":
        el.add(Tween("color", t0, dur, _parse_color(move["from"]),
                     _parse_color(move["to"]), mode=mode, easing=easing))
        return
    if attr == "blur":
        el.add(Tween("blur", t0, dur, float(move["from"]),
                     float(move["to"]), mode=mode, easing=easing))
        return
    if attr == "tracking":
        el.add(Tween("tracking", t0, dur, float(move["from"]),
                     float(move["to"]), mode=mode, easing=easing))
        return
    if attr == "kerning":
        pair = move.get("pair")
        if pair is None:
            # no pair: kerning with no pair is uniform spacing — the
            # tracking fallback, documented in the module docstring.
            el.add(Tween("tracking", t0, dur, float(move["from"]),
                         float(move["to"]), mode=mode, easing=easing))
            return
        if float(move["from"]) != 0.0:
            raise RenderPlanError(
                f"kerning pair {pair!r} {move['from']} -> {move['to']} "
                "is not supported — pair kerning renders from a 0 base "
                "only (the renderer tweens a 0..1 multiplier over a "
                "base pair dict)")
        # kinetic.py kerning tweens a 0..1 multiplier over a base dict.
        text, font_path, size, _trk, _kern = el._text_spec or ("", None, 0, 0, None)
        if el._text_spec is not None:
            el.set_text_spec(text, font_path, size,
                             kerning={pair: float(move["to"])})
            el.base_kerning_scale = 0.0
        el.add(Tween("kerning", t0, dur, 0.0, 1.0, mode=mode,
                     easing=easing))
        return
    if attr == "skew":
        el.add(Tween("skew", t0, dur, float(move["from"]),
                     float(move["to"]), mode=mode, easing=easing))
        return
    if attr == "content":
        _apply_content(ctx, move, el, t0)
        return
    raise RenderPlanError(f"unknown prim attribute {attr!r}")


def _add_pivot_chord(ctx, el, pivot, frm, to, t0, dur, mode, easing):
    """External-pivot approximation: the element rotates about the
    pivot point, so its centre travels an arc; render the arc's chord
    as a position tween alongside the rotation tween. Pivot % is of
    the element image, origin top-left (50%, 50% = centre)."""
    w, h = el.image.size
    px = _offset_px(pivot["x"]["value"], pivot["x"].get("unit")) \
        if pivot["x"].get("unit") == "%" else float(pivot["x"]["value"])
    py = _offset_px(pivot["y"]["value"], pivot["y"].get("unit")) \
        if pivot["y"].get("unit") == "%" else float(pivot["y"]["value"])
    if pivot["x"].get("unit") == "%":
        px = float(pivot["x"]["value"]) / 100.0 * w
    if pivot["y"].get("unit") == "%":
        py = float(pivot["y"]["value"]) / 100.0 * h
    # pivot in element-local coords (origin top-left); centre at (w/2, h/2).
    # vector pivot -> centre, rotated by the angle.
    vx, vy = w / 2 - px, h / 2 - py
    if abs(vx) < 1 and abs(vy) < 1:
        return  # pivot at the centre: plain rotation already covers it
    sx, sy = el._slot
    # element centre at rest is the slot; the pivot sits at
    # slot + (pivot - centre) in frame coords.
    pvx, pvy = sx + (px - w / 2), sy + (py - h / 2)

    def centre_at(deg):
        r = math.radians(deg)
        rx = vx * math.cos(r) - vy * math.sin(r)
        ry = vx * math.sin(r) + vy * math.cos(r)
        return (pvx + rx, pvy + ry)
    c_from, c_to = centre_at(frm), centre_at(to)
    el.add(Tween("position", t0, dur, c_from, c_to, mode=mode,
                 easing=easing))


def _apply_content(ctx, move, el, t0):
    """Content prims: discrete swaps. ``morph`` renders as the same
    swap (the char-by-char morph is not implemented)."""
    if "swap" in move:
        swap = move["swap"]
        if "asset" in swap:
            raise RenderPlanError(
                "content swap to asset "
                f"{swap['asset']!r} is not supported — no asset "
                "registry in this service")
        new_text = swap["to"]
        text, font_path, size, _trk, _kern = el._text_spec or ("", ctx.font, 150, 0, None)
        color = el.color or (255, 255, 255, 255)
        img, _ = text_image(new_text, font_path, size, color)
        el.add_swap(t0, img)
        return
    if "replacement" in move:
        rep = move["replacement"]
        text = (el._text_spec or ("",))[0]
        find, replace = rep["find"], rep["replace"]
        if find not in text:
            ctx.note(f"content replace {find!r} not in {text!r} — "
                     "prim skipped (nothing to replace)")
            return
        new_text = text.replace(find, replace)
        _font, font_path, size = el._text_spec[1], el._text_spec[1], el._text_spec[2]
        color = el.color or (255, 255, 255, 255)
        img, _ = text_image(new_text, font_path, size, color)
        el.add_swap(t0, img)
        return
    raise RenderPlanError(f"content prim without swap/replacement: {move!r}")


# ---------------------------------------------------------------- move application
def _window_for_word(ctx, word_idx):
    wd = ctx.words[word_idx]
    return max(wd["end"] - wd["start"], 0.05)


def _record_named_prim(ctx, scope_id, name, els, t0, dur):
    if name is None:
        return
    end = t0 + dur
    ctx.named_prims.setdefault(scope_id, {})[name] = (els, t0, end)


def apply_move(ctx, move, scope_words, scope_lines, layout, scope_id,
               t0_override=None, exit_override=None):
    """Apply one prim move to its target units, creating elements as
    needed. t0_override forces the tween start (link actions)."""
    target = move.get("target") or {}
    name = move.get("name")
    if target.get("kind") == "spawned":
        els = ctx.spawned.get(target.get("name"), [])
        if not els:
            ctx.note(f"prim targets spawned[{target.get('name')}] "
                     "which was never created — skipped")
            return
        for el in els:
            t0 = t0_override if t0_override is not None else el.enter
            apply_prim_to_element(ctx, move, el, t0, 1.0)
        return
    if target.get("kind") in ("chars", "char"):
        words, _ln = resolve_target_words(ctx, target, scope_words,
                                          scope_lines)
        char_range = target.get("range")
        for wi in words:
            # (0.9.6) letters replace the line image too.
            ln = ctx.words[wi]["line"]
            if ln not in ctx._split_lines \
                    and ("line", ln) in ctx.by_key:
                _split_line(ctx, ln)
            units = ensure_letter_elements(ctx, wi, layout, char_range)
            for (el, st0, sdur, _k) in units:
                el._is_letter = True
                t0 = t0_override if t0_override is not None else st0
                apply_prim_to_element(ctx, move, el, t0, sdur)
                if name:
                    dur, _mode = _tween_dur(move, sdur)
                    _record_named_prim(ctx, scope_id, name, [el], t0,
                                       dur)
        return
    if target.get("granularity") in ("char", "chars"):
        for wi in scope_words:
            # (0.9.6) letters replace the line image too.
            ln = ctx.words[wi]["line"]
            if ln not in ctx._split_lines \
                    and ("line", ln) in ctx.by_key:
                _split_line(ctx, ln)
            units = ensure_letter_elements(ctx, wi, layout)
            for (el, st0, sdur, _k) in units:
                el._is_letter = True
                t0 = t0_override if t0_override is not None else st0
                apply_prim_to_element(ctx, move, el, t0, sdur)
                if name:
                    dur, _mode = _tween_dur(move, sdur)
                    _record_named_prim(ctx, scope_id, name, [el], t0,
                                       dur)
        return
    if (target.get("granularity") == "line"
            or target.get("kind") == "line"):
        _words, lines = resolve_target_words(ctx, target, scope_words,
                                             scope_lines)
        for ln in lines:
            span = ctx.line_span(ln)
            window = max(span[1] - span[0], 0.05) if span else 1.0
            t0 = t0_override if t0_override is not None else span[0]
            has_word_rep = any(
                ("word", wi) in ctx.by_key
                or ("chars", wi) in ctx.by_key
                for wi in ctx.words_by_line.get(ln, []))
            if ln in ctx._split_lines or has_word_rep:
                # (0.9.6) the line is already staged at word
                # granularity: the prim distributes to the words
                # instead of building a line element over them.
                # a word prim first, line prim second, lands here
                # just as a line prim first, word prim second,
                # lands in _split_line — either order splits.
                ctx._split_lines.add(ln)
                targets = []
                for wi in ctx.words_by_line.get(ln, []):
                    wel = ctx.by_key.get(("word", wi))
                    if wel is not None:
                        targets.append(wel)
                        continue
                    letter_els = ctx.by_key.get(("chars", wi))
                    if letter_els:
                        targets.extend(letter_els)
                        continue
                    targets.append(ensure_word_element(ctx, wi, layout))
                for el in targets:
                    apply_prim_to_element(ctx, move, el, t0, window)
                if name:
                    dur, _mode = _tween_dur(move, window)
                    _record_named_prim(ctx, scope_id, name, targets,
                                       t0, dur)
                continue
            el = ensure_line_element(ctx, ln, layout)
            apply_prim_to_element(ctx, move, el, t0, window)
            if name:
                dur, _mode = _tween_dur(move, window)
                _record_named_prim(ctx, scope_id, name, [el], t0, dur)
        return
    # word granularity (default), or an explicit word target.
    words, _ln = resolve_target_words(ctx, target, scope_words,
                                      scope_lines)
    for wi in words:
        # (0.9.6) a word prim on a line-staged line splits it:
        # the line element drops and its words carry the line's
        # tweens, so the word never layers over the line image.
        ln = ctx.words[wi]["line"]
        if ln not in ctx._split_lines and ("line", ln) in ctx.by_key:
            _split_line(ctx, ln)
    for idx, wi in enumerate(words):
        el = ensure_word_element(ctx, wi, layout,
                                 exit_override=exit_override)
        window = _window_for_word(ctx, wi)
        t0 = t0_override if t0_override is not None \
            else ctx.words[wi]["start"]
        apply_prim_to_element(ctx, move, el, t0, window,
                              stagger_idx=idx, stagger_span=len(words))
        if name:
            dur, _mode = _tween_dur(move, window)
            _record_named_prim(ctx, scope_id, name, [el], t0, dur)


# ---------------------------------------------------------------- create / build
def _anchor_point(ctx, create, scope_words, scope_lines, t0):
    """(cx, cy) for a create's anchor: target element slot + place +
    offset. No anchor -> screen centre. (0.9.6) the slot is the
    target's REAL staged position — an existing element's slot,
    else its line-layout slot — never by building a throwaway
    element: the old code created a full-size center-stack word
    element just to read its slot (which flashed on screen), and
    anchored at screen centre instead of on the word, so a ring
    meant for the first word sat in the middle of the line."""
    anchor = create.get("anchor")
    if anchor is None:
        return (W // 2, H // 2)
    target = anchor.get("target") or {}
    words, lines = resolve_target_words(ctx, target, scope_words,
                                        scope_lines)
    if target.get("kind") == "line" or target.get("granularity") == "line":
        if not lines:
            return (W // 2, H // 2)
        cx, cy, w, h = _slot_for_line_actual(ctx, lines[0])
    elif words:
        cx, cy, w, h = _slot_for_word_actual(ctx, words[0])
    else:
        return (W // 2, H // 2)
    place = anchor.get("place", "center")
    if place == "corner":
        cx, cy = cx + w / 2, cy + h / 2
    elif place == "top":
        cy = cy - h / 2
    elif place == "bottom":
        cy = cy + h / 2
    elif place == "left":
        cx = cx - w / 2
    elif place == "right":
        cx = cx + w / 2
    off = anchor.get("offset")
    if off:
        if "x" in off:
            v, u = _num_axis(off["x"])
            cx += _offset_px(v, u)
        if "y" in off:
            v, u = _num_axis(off["y"])
            cy += _offset_px(v, u)
    return (cx, cy)


def apply_create(ctx, create, scope_words, scope_lines, layout, t0,
                 scope_id, voice=None):
    """A create directive firing at t0. dust/ring use kinetic.py's
    spawn helpers; other text creates are single text elements; svg /
    formula units are errors."""
    name = create["name"]
    unit = create.get("unit") or {"kind": "text", "content": name}
    if unit.get("kind") in ("svg", "formula"):
        raise RenderPlanError(
            f"create {name!r} as {unit['kind']} is not supported — "
            "this renderer only spawns text, dust and ring units")
    lifetime = create.get("lifetime")
    lifetime = float(lifetime) if lifetime is not None else 1.0
    cx, cy = _anchor_point(ctx, create, scope_words, scope_lines, t0)
    # (0.9.5) a section voice colors its creates (title stays white
    # when the section names no voice); dust/rings ride along.
    color = _color(ctx.colors, voice) if voice is not None \
        else (255, 255, 255, 255)
    els = []
    if name == "dust":
        els = spawn_dust(cx, cy, t0, color=color, life=lifetime,
                         seed=int(t0 * 1000) % 100000, tag="dust")
    elif name == "ring":
        els = spawn_ring(cx, cy, t0, color=color, life=lifetime)
    else:
        content = unit.get("content", name)
        size, _ = fit_font_size(content, ctx.font, MAX_WIDTH, BASE_FONT)
        img, _tw = text_image(content, ctx.font, size, color)
        el = Element(img, cx, cy, t0, t0 + lifetime, color=color,
                     tag=f"spawned:{name}")
        el.set_text_spec(content, ctx.font, size)
        el._slot = (cx, cy)
        els = [el]
    for el in els:
        el._slot = getattr(el, "_slot", (cx, cy))
        ctx.elements.append(el)
        ctx.spawned.setdefault(name, []).append(el)
        for mv in create.get("moves", []):
            # block moves ride on the spawned unit, inside its lifetime
            t = t0
            apply_prim_to_element(ctx, mv, el, t, lifetime)
    return els


def _chunk_lines(lines, size=GRID_MAX_ROWS):
    return [lines[i:i + size] for i in range(0, len(lines), size)]


def register_structure_chunk(ctx, lines):
    """Compute the slot layout for one chunk of lyric lines (a build
    group of <=4 rows) and record per-word slots."""
    key = tuple(lines)
    if key in ctx._build_layouts:
        return
    size, rows = _fit_line_rows(ctx, list(lines))
    ctx._build_layouts[key] = (size, rows)
    for row in rows:
        for (i, cx, _w) in row["slots"]:
            ctx._struct_slots[i] = (cx, row["cy"], size)


def _slot_for_word_structure(ctx, word_idx):
    if word_idx not in ctx._struct_slots:
        # fallback: the word's own line as a one-row chunk.
        register_structure_chunk(ctx, [ctx.words[word_idx]["line"]])
    return ctx._struct_slots[word_idx]


def _arc_num(arc, key, default):
    v = (arc or {}).get(key)
    if isinstance(v, dict):
        return float(v.get("value", default))
    if v is None:
        return float(default)
    return float(v)


def _arc_slots(ctx, widxs, arc):
    """Slot layout for an arc build: all the target's words on ONE
    circular arc, in sung order, centred on 12 o'clock — or on 6
    o'clock when `flip` is set (a smile instead of a rainbow).
    Returns {word_idx: (cx, cy, size, rotation_deg)} where rotation
    is the tangent angle (0 for upright). The arc is the part of a
    circle of radius `radius` around `center` (default the stage
    centre); `sweep` is the total angle in degrees (default 90).
    Words are spaced by rendered width: a word of width w takes
    w / radius radians, one space-width gap between words, the whole
    run centred on the arc. Font size is fitted like _fit_line_rows:
    the largest size whose run fits inside the sweep wins, floor
    24px."""
    arc = arc or {}
    radius = _arc_num(arc, "radius", 400)
    sweep = _arc_num(arc, "sweep", 90)
    orient = arc.get("orientation") or "tangent"
    flip = bool(arc.get("flip", False))
    if radius <= 0:
        raise RenderPlanError(f"arc radius must be > 0, not {radius}")
    if not 0 < sweep <= 360:
        raise RenderPlanError(
            f"arc sweep must be over 0 and at most 360 degrees, "
            f"not {sweep}")
    if orient not in ("tangent", "upright"):
        raise RenderPlanError(
            f"unknown arc orientation {orient!r} -- expected tangent "
            f"or upright")
    center = arc.get("center")
    if isinstance(center, dict):
        cx0 = _offset_px(*_num_axis(center["x"]))
        cy0 = _offset_px(*_num_axis(center["y"]))
    else:
        cx0, cy0 = W // 2, H // 2
    sweep_rad = math.radians(sweep)
    slots = {}
    if not widxs:
        return slots
    size = 24
    widths = []
    space = 0.0
    for cand in range(BASE_FONT, 23, -5):
        font = ImageFont.truetype(ctx.font, cand)
        widths = [font.getlength(ctx.words[i]["word"]) for i in widxs]
        space = font.getlength(" ")
        if (sum(widths) + space * (len(widths) - 1)) / radius <= sweep_rad:
            size = cand
            break
    else:
        font = ImageFont.truetype(ctx.font, 24)
        widths = [font.getlength(ctx.words[i]["word"]) for i in widxs]
        space = font.getlength(" ")
        print(f"  WARNING: arc run fell to 24px floor (overhangs "
              f"{sweep}deg sweep)", flush=True)
    total = sum(widths) + space * (len(widths) - 1)
    theta = -total / radius / 2.0  # start angle, radians from 12 o'clock
    for i, w in zip(widxs, widths):
        span = w / radius
        mid = theta + span / 2.0
        x = cx0 + radius * math.sin(mid)
        # flip mirrors the arc across the horizontal axis through the
        # centre: the smile is the bottom of the same circle,
        # symmetric about 6 o'clock.
        y = cy0 + radius * math.cos(mid) if flip \
            else cy0 - radius * math.cos(mid)
        # tangent: the baseline follows the arc. a word at angle mid
        # clockwise from 12 o'clock has its tangent tilted mid
        # clockwise, and PIL rotates counter-clockwise, so -mid. on
        # the flipped (bottom) arc the tangent tilts mid the other
        # way, so +mid.
        rot = (math.degrees(mid) if flip else -math.degrees(mid)) \
            if orient == "tangent" else 0.0
        slots[i] = (x, y, size, rot)
        theta += span + space / radius
    return slots


def apply_build(ctx, build, scope_words, scope_lines, section_end,
                scope_id):
    """A build directive: words land as bricks in the shape's slot
    layout and persist per the persist scope."""
    shape = build.get("shape", "square")
    persist = build.get("persist", "section")
    target = build.get("target") or {}
    if "lines" in target:
        lo, hi = target["lines"]
        lines = list(range(lo, hi + 1))
    else:
        _words, lines = resolve_target_words(ctx, target, scope_words,
                                             scope_lines)
    if not lines:
        ctx.note("build targets no lines — skipped")
        return
    words = []
    for ln in lines:
        words.extend(ctx.words_by_line.get(ln, []))
    if shape == "arc":
        # one arc for the whole target, no row chunking.
        arc_slots = _arc_slots(ctx, words, build.get("arc"))
    else:
        for chunk in _chunk_lines(lines):
            register_structure_chunk(ctx, chunk)
    for wi in words:
        wd = ctx.words[wi]
        if persist == "song":
            clear = ctx.duration
        elif persist == "phrase":
            clear = phrase_end(ctx, wi)
        else:  # section
            clear = section_end if section_end is not None \
                else ctx.duration
        if shape == "arc":
            cx, cy, size, rot = arc_slots[wi]
        else:
            cx, cy, size = _slot_for_word_structure(ctx, wi)
            rot = 0.0
        color = _color(ctx.colors, wd["voice"])
        # A brick IS the word's element (the module rule: an element
        # is identified by (granularity, unit); the first layout to
        # claim a unit wins its slot and later prims compose onto
        # it). Bricks were keyed ("brick", wi), so a later link
        # trigger or link action calling ensure_word_element()
        # missed the brick and built a second, full-size
        # center-stack element for the same word — ~6x the brick's
        # size, flashing at frame centre from the word's start until
        # the next word (0.8.8, D3 — Dec 8, 2026: 21 words in dj -
        # stupid people, incl. "stories," at 46s). Keying bricks as
        # ("word", wi) makes links compose onto the brick instead.
        existing = ctx.by_key.get(("word", wi))
        if existing is not None:
            el = existing
            ctx.note(f"word {wi} ({wd['word']!r}) already laid out "
                     f"as {getattr(el, '_layout', '?')}; build prims "
                     "compose on the existing element")
        else:
            img, _tw = text_image(wd["word"], ctx.font, size, color)
            el = Element(img, cx, cy, wd["start"], clear + OUT_DUR,
                         color=color, base_rotation=rot,
                         tag=f"brick:{wd['word']}")
            el.set_text_spec(wd["word"], ctx.font, size)
            el._layout = "structure"
            el._slot = (cx, cy)
            el._size = size
            el._word_idx = wi
            _fade_out(el, clear)
            ctx.by_key[("word", wi)] = el
            ctx.register(wi, el)
        window = _window_for_word(ctx, wi)
        for mv in build.get("moves", []):
            apply_prim_to_element(ctx, mv, el, wd["start"], window)


# ---------------------------------------------------------------- links
def _cond_value_at(el, attr, t):
    st = el.state_at(t)
    if st is None:
        return None
    if attr == "position":
        return st["cx"]
    return st.get(attr)


def _first_crossing(el, attr, operator, value):
    """First t in [enter, exit] where the condition becomes true,
    sampling the element's own tween schedule (any easing)."""
    ops = {">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b,
           ">": lambda a, b: a > b, "<": lambda a, b: a < b,
           "==": lambda a, b: a == b, "!=": lambda a, b: a != b}
    cmpf = ops[operator]
    step = 1.0 / 240.0
    prev = _cond_value_at(el, attr, el.enter)
    prev_ok = prev is not None and cmpf(prev, value)
    if prev_ok:
        return el.enter
    t = el.enter + step
    while t <= el.exit:
        v = _cond_value_at(el, attr, t)
        ok = v is not None and cmpf(v, value)
        if ok and not prev_ok:
            return t
        prev_ok = ok
        t += step
    return None


def resolve_trigger_time(ctx, link, scope_words, scope_lines, scope_id):
    """A link trigger -> (time, [trigger elements]). Fires once, at
    build time, from the referenced schedule."""
    trig = link["trigger"]
    target = trig["target"]
    if target.get("kind") == "named":
        name = target["name"]
        for sid in (scope_id, "__top__"):
            if name in ctx.named_prims.get(sid, {}):
                els, t0, end = ctx.named_prims[sid][name]
                return _named_trigger_time(trig, els, t0, end), els
            if name in ctx.named_invocations.get(sid, {}):
                starts, lands, ends = ctx.named_invocations[sid][name]
                return _named_event_time(trig, starts, lands, ends), []
        raise RenderPlanError(
            f"link names {name!r} but no prim or invocation with that "
            "name is in scope (the compiler normally enforces this)")
    words, lines = resolve_target_words(ctx, target, scope_words,
                                        scope_lines)
    # (0.9.6) trigger times come from schedules, not from elements:
    # resolving a trigger used to BUILD the element it named (a
    # full-size center-stack word for a word trigger), which then
    # flashed on screen. existing staged elements are reused for
    # condition solving; anything else is schedule math.
    sched = []  # (enter, exit, entry_dur) per addressed unit
    els = []    # staged elements only, for conditions / prim actions
    if target.get("kind") == "line" or target.get("granularity") == "line":
        for ln in lines:
            sched.append(_schedule_for_line(ctx, ln))
            el = ctx.by_key.get(("line", ln))
            if el is not None:
                els.append(el)
    elif target.get("kind") in ("chars", "char"):
        for wi in words:
            sched.append(_schedule_for_letters(ctx, wi))
            els.extend(ctx.by_key.get(("chars", wi), []))
    else:
        for wi in words:
            sched.append(_schedule_for_word(ctx, wi))
            el = ctx.by_key.get(("word", wi))
            if el is not None:
                els.append(el)
    if not sched:
        raise RenderPlanError(f"link trigger {target!r} addresses "
                              "nothing in this song")
    if "condition" in trig:
        cond = trig["condition"]
        if "state" in cond:
            t = min(s[0] for s in sched) \
                if cond["state"] == "visible" \
                else max(s[1] for s in sched)
            return t, els
        attr = cond["attribute"]
        if attr in ("color", "content"):
            raise RenderPlanError(
                f"link condition on {attr} is not numeric — use "
                "`is visible` / `is hidden` for presence")
        for el in els:
            t = _first_crossing(el, attr, cond["operator"],
                                cond["value"])
            if t is not None:
                return t, els
        raise RenderPlanError(
            f"link condition {attr} {cond['operator']} {cond['value']} "
            "never becomes true for the trigger element")
    event = trig.get("event", "lands")
    if event == "starts":
        return min(s[0] for s in sched), els
    if event == "ends":
        return max(s[1] for s in sched), els
    # lands: enter + the earliest entry tween's duration.
    best = None
    for (enter, _exit, entry) in sched:
        cand = enter + entry
        best = cand if best is None else min(best, cand)
    return best, els


def _named_event_time(trig, starts, lands, ends):
    if "condition" in trig:
        cond = trig["condition"]
        if "state" in cond:
            return starts if cond["state"] == "visible" else ends
        raise RenderPlanError(
            "a numeric condition on a named invocation cannot be "
            "solved without an element schedule — aim the condition "
            "at a word/line target instead")
    event = trig.get("event", "lands")
    return {"starts": starts, "lands": lands, "ends": ends}[event]


def _named_trigger_time(trig, els, t0, end):
    if "condition" in trig:
        cond = trig["condition"]
        if "state" in cond:
            return t0 if cond["state"] == "visible" else end
        for el in els:
            t = _first_crossing(el, cond["attribute"],
                                cond["operator"], cond["value"])
            if t is not None:
                return t
        raise RenderPlanError(
            f"link condition on named prim never becomes true")
    event = trig.get("event", "lands")
    return t0 if event == "starts" else end


def apply_link(ctx, link, scope_words, scope_lines, scope_id,
               voice=None):
    """Stage a link's action at its trigger time.

    A create action spawns at the trigger; a prim action with no
    explicit target applies to the trigger element(s) themselves.
    Triggers/anchors build no elements of their own (0.9.6).
    """
    t, trig_els = resolve_trigger_time(ctx, link, scope_words,
                                       scope_lines, scope_id)
    action = link["action"]
    if action["kind"] == "create":
        apply_create(ctx, action, scope_words, scope_lines,
                     "center-stack", t, scope_id, voice=voice)
        return
    # prim action: no explicit target -> the trigger element(s).
    target = action.get("target") or {}
    if target.get("kind") == "spawned":
        els = ctx.spawned.get(target.get("name"), [])
        for el in els:
            apply_prim_to_element(ctx, action, el, t, 1.0)
        return
    if "granularity" in target and len(target) == 1:
        if trig_els:
            for el in trig_els:
                window = 1.0
                if hasattr(el, "_word_idx"):
                    window = _window_for_word(ctx, el._word_idx)
                apply_prim_to_element(ctx, action, el, t, window)
            return
        # (0.9.6) no staged trigger element: stage the trigger
        # words through the normal path instead of priming a
        # throwaway center-stack element for them.
        words, lines = resolve_target_words(
            ctx, link["trigger"]["target"], scope_words, scope_lines)
        apply_move(ctx, action, words, lines, "center-stack",
                   scope_id, t0_override=t)
        return
    apply_move(ctx, action, scope_words, scope_lines, "center-stack",
               scope_id, t0_override=t)


# ---------------------------------------------------------------- strategy / section application
def apply_strategy(ctx, strat, scope_words, scope_lines, scope_id,
                   resolver, scope_end=None, depth=0,
                   invocation_name=None, voice=None):
    """Apply a compiled strategy to a word/line scope: nested uses
    first (depth-capped against use cycles), then moves, directives,
    and links, under the strategy's layout. invocation_name records
    the scope's time span so links can trigger on this invocation.
    """
    if depth > MAX_USE_DEPTH:
        raise RenderPlanError(
            f"strategy use depth over {MAX_USE_DEPTH} — a use cycle "
            f"involving {strat.get('name')!r}?")
    layout = (strat.get("layout") or {}).get("name", "line")
    if layout == "pun":
        raise RenderPlanError(
            "layout 'pun' needs an asset as the centre of the frame — "
            "not supported in this slice")
    if layout not in ("line", "center-stack", "structure"):
        raise RenderPlanError(f"unknown layout {layout!r}")
    # structure layout: the strategy's words accumulate into the
    # shape's slot layout (chunks of <=4 lyric lines) and persist per
    # the layout params; the moves then ride on those brick elements.
    old_persist, old_clear = ctx._structure_persist, ctx._structure_clear
    if layout == "structure":
        params = (strat.get("layout") or {}).get("params", {})
        ctx._structure_persist = params.get("persist", "section")
        ctx._structure_clear = scope_end
        for chunk in _chunk_lines(scope_lines):
            register_structure_chunk(ctx, chunk)
    for use in strat.get("uses", []):
        sub = resolver.resolve(use)
        w2, l2 = narrow_scope(ctx, scope_words, scope_lines,
                              use.get("target"))
        apply_strategy(ctx, sub, w2, l2, scope_id, resolver,
                       scope_end=scope_end, depth=depth + 1,
                       invocation_name=use.get("as"), voice=voice)
    for mv in strat.get("moves", []):
        apply_move(ctx, mv, scope_words, scope_lines, layout, scope_id)
    for d in strat.get("directives", []):
        if d["kind"] == "create":
            # a strategy's create fires once per unit in scope.
            for wi in scope_words:
                wd = ctx.words[wi]
                apply_create(ctx, d, [wi], [wd["line"]], layout,
                             wd["start"], scope_id, voice=voice)
        elif d["kind"] == "build":
            apply_build(ctx, d, scope_words, scope_lines, scope_end,
                        scope_id)
    for ln in strat.get("links", []):
        apply_link(ctx, ln, scope_words, scope_lines, scope_id,
                   voice=voice)
    if invocation_name and scope_words:
        starts = min(ctx.words[i]["start"] for i in scope_words)
        ends = max(ctx.words[i]["end"] for i in scope_words)
        lands = starts + 0.3
        ctx.named_invocations.setdefault(scope_id, {})[invocation_name] = \
            (starts, lands, ends)
    ctx._structure_persist, ctx._structure_clear = old_persist, old_clear


def apply_section(ctx, section, resolver):
    """Apply one playbook section: resolve its line scope (range,
    time-only, or whole song), record any background layer window,
    apply its voice re-coloring, then its uses/moves/directives/links.
    Time-only sections never re-bind lines a range section owns.
    """
    name = section["name"]
    scope_id = name
    rng = section.get("range")
    tm = section.get("time")
    if rng is not None:
        lo, hi = rng["lines"]
        lines = list(range(lo, hi + 1))
        section_end = None
        section_start = None
        for ln in lines:
            span = ctx.line_span(ln)
            if span:
                section_end = span[1] if section_end is None \
                    else max(section_end, span[1])
                section_start = span[0] if section_start is None \
                    else min(section_start, span[0])
    elif tm is not None:
        # A line claimed by a range section belongs to that section:
        # a time-only section must not re-bind it (0.8.8, D1 — the
        # intro 0-25s re-bound line 1, which verse-1a already owned,
        # so "What's" was staged twice, once per section). Unclaimed
        # lines overlapping the window are still in scope.
        lines = [ln["line"] for ln in ctx.lines
                 if ln["start"] < tm["end"] and ln["end"] > tm["start"]
                 and ctx.section_of(ln["line"]) is None]
        section_end = tm["end"]
        section_start = tm["start"]
    else:
        lines = [ln["line"] for ln in ctx.lines]
        section_end = ctx.duration
        section_start = 0.0
    words = []
    for ln in lines:
        words.extend(ctx.words_by_line.get(ln, []))
    # (0.9.8) a section background: the layer's window is the
    # section's own span — its first line's start to its end for a
    # range section, the time range for a time-only section. The
    # layer itself is built after staging (build_backgrounds), so a
    # missing asset fails the job before any frame renders.
    bg = section.get("background")
    if bg is not None:
        ctx.backgrounds.append({
            "start": section_start if section_start is not None else 0.0,
            "end": section_end if section_end is not None
            else ctx.duration,
            "spec": bg, "section": name})
    print(f"  section {name}: lines {lines[0] if lines else '-'}"
          f"..{lines[-1] if lines else '-'} ({len(words)} words)",
          flush=True)
    # (0.9.5) a section voice re-colors everything staged under it.
    # words and lines carry the aligner's voice ("solo") by default,
    # and elements take their color from that voice at creation, so
    # overriding it here -- before any use/move/directive runs --
    # flows through to every element the section stages, including
    # anything the fallback later picks up. sections are disjoint
    # by line, so no word is re-colored twice.
    voice = section.get("voice")
    if voice is not None:
        for wi in words:
            ctx.words[wi]["voice"] = voice
        for ln in lines:
            if 0 < ln <= len(ctx.lines):
                ctx.lines[ln - 1]["voice"] = voice
    for use in section.get("uses", []):
        strat = resolver.resolve(use)
        w2, l2 = narrow_scope(ctx, words, lines, use.get("target"))
        apply_strategy(ctx, strat, w2, l2, scope_id, resolver,
                       scope_end=section_end,
                       invocation_name=use.get("as"), voice=voice)
    for mv in section.get("moves", []):
        # section moves default to the line layout unless a use set one;
        # plain inline prims stage as line rows.
        apply_move(ctx, mv, words, lines, "line", scope_id)
    for d in section.get("directives", []):
        if d["kind"] == "create":
            if tm is not None:
                # Time-only section: the section's start IS the spawn
                # time (0.8.8, D2). The DSL has no time-based spawn
                # parameter on create; the section time range is the
                # anchor by design (v0.3). Before this, creates
                # spawned at the first word's start — 0.0 for an
                # empty time section — so the tail echoes all fired
                # on the intro and expired before the tail they were
                # written for.
                t0 = tm["start"]
            elif words:
                t0 = ctx.words[words[0]]["start"]
            else:
                t0 = 0.0
            apply_create(ctx, d, words, lines, "line", t0, scope_id,
                         voice=voice)
        elif d["kind"] == "build":
            apply_build(ctx, d, words, lines, section_end, scope_id)
    for ln in section.get("links", []):
        apply_link(ctx, ln, words, lines, scope_id, voice=voice)


def apply_plan(ctx, plan, resolver):
    """Apply a whole v2 plan (playbook or strategy) into ctx.

    Playbook order: song-wide uses/moves/directives/links, then each
    section. Words no plan staged are the fallback driver's job, not
    this function's.
    """
    kind = plan.get("kind")
    if kind == "strategy":
        words = list(range(len(ctx.words)))
        lines = [ln["line"] for ln in ctx.lines]
        apply_strategy(ctx, plan, words, lines, "__top__", resolver,
                       scope_end=ctx.duration)
        return
    if kind != "playbook":
        raise RenderPlanError(f"unknown plan kind {kind!r} — expected "
                              "'playbook' or 'strategy'")
    all_words = list(range(len(ctx.words)))
    all_lines = [ln["line"] for ln in ctx.lines]
    for use in plan.get("uses", []):
        strat = resolver.resolve(use)
        w2, l2 = narrow_scope(ctx, all_words, all_lines,
                              use.get("target"))
        apply_strategy(ctx, strat, w2, l2, "__top__", resolver,
                       scope_end=ctx.duration,
                       invocation_name=use.get("as"))
    for mv in plan.get("moves", []):
        apply_move(ctx, mv, all_words, all_lines, "line", "__top__")
    for d in plan.get("directives", []):
        if d["kind"] == "create":
            apply_create(ctx, d, all_words, all_lines, "line", 0.0,
                         "__top__")
        elif d["kind"] == "build":
            apply_build(ctx, d, all_words, all_lines, ctx.duration,
                        "__top__")
    for ln in plan.get("links", []):
        apply_link(ctx, ln, all_words, all_lines, "__top__")
    for section in plan.get("sections", []):
        apply_section(ctx, section, resolver)


# ---------------------------------------------------------------- default fallback
def fallback_word_elements(ctx):
    """render_service.py's fly-in/scale driver, for words no plan
    staged: center-stack, alternating-edge fly-in + scale pop, fixed
    0.3s in capped at 60% of the window, 0.12s fade-out at the next
    word (or word end + 0.35s linger for line-final words)."""
    staged = set(ctx.word_elements)
    made = 0
    for i, wd in enumerate(ctx.words):
        if i in staged:
            continue
        voice = wd["voice"]
        start = wd["start"]
        if i + 1 < len(ctx.words):
            nxt = ctx.words[i + 1]
            if nxt["start"] - wd["end"] < 1.0:
                active_end = nxt["start"]
            else:
                active_end = wd["end"] + LINGER
        else:
            active_end = ctx.duration
        window = max(0.05, active_end - start)
        in_dur = min(0.3, 0.6 * window)
        size, _ = fit_font_size(wd["word"], ctx.font, MAX_WIDTH,
                                BASE_FONT)
        img, (tw, th) = text_image(wd["word"], ctx.font, size,
                                   _color(ctx.colors, voice))
        el = Element(img, W // 2, H // 2, start, active_end + OUT_DUR,
                     color=_color(ctx.colors, voice),
                     tag=f"w{i}:{wd['word']}|default")
        el.set_text_spec(wd["word"], ctx.font, size)
        el._layout = "center-stack"
        el._slot = (W // 2, H // 2)
        off = W // 2 + tw // 2 + 20
        x_from = (W // 2 - off) if i % 2 == 0 else (W // 2 + off)
        el.add(Tween("position", start, in_dur, (x_from, H // 2),
                     (W // 2, H // 2), mode="fixed",
                     easing="ease_out_cubic"))
        el.add(Tween("scale", start, in_dur, 0.5, 1.0, mode="fixed",
                     easing="ease_out_back"))
        el.add(Tween("opacity", start, in_dur, 0.0, 1.0, mode="fixed",
                     easing="ease_out_quad"))
        el.add(Tween("opacity", active_end, OUT_DUR, 1.0, 0.0,
                     mode="fixed", easing="linear"))
        el.add(Tween("scale", active_end, OUT_DUR, 1.0, 0.85,
                     mode="fixed", easing="ease_out_quad"))
        ctx.by_key[("word", i)] = el
        ctx.register(i, el)
        made += 1
    if made:
        print(f"  fallback: {made} unstaged words rendered with the "
              "default fly-in/scale driver", flush=True)


def finalize_elements(ctx):
    """Post-pass: an element is invisible before its first tween, and
    its base opacity is its earliest opacity tween's from-value; a
    letter with no opacity tween is opaque (it was created at 0.0 so
    a letter reveal never flashes)."""
    for el in ctx.elements:
        if not el.tweens:
            continue
        # the layout's exit fade starts at exit - OUT_DUR: it is not
        # an entrance, so it must not pull enter forward (an element
        # with only its exit fade would otherwise stay invisible
        # until it starts fading out).
        entry_tweens = [tw for tw in el.tweens
                        if tw.t0 < el.exit - OUT_DUR - 1e-9]
        if entry_tweens:
            first_t0 = min(tw.t0 for tw in entry_tweens)
            if first_t0 > el.enter:
                el.enter = first_t0
        op_tweens = [tw for tw in el.tweens if tw.attr == "opacity"]
        if op_tweens:
            first_op = min(op_tweens, key=lambda tw: tw.t0)
            el.base_opacity = float(first_op.v0)
        elif getattr(el, "_is_letter", False):
            el.base_opacity = 1.0
        # (0.9.7) the exit fade starts from the opacity the element
        # actually has when the fade begins, not from 1.0: an outro
        # line capped at 0.7 used to flash to full brightness for
        # its 0.12s fade-out (frame-verified in take 44 v3: L63
        # jumps to 1.45x settled at its exit), and a parked line at
        # opacity 0 flashed too, harmless off-screen. rewrite the
        # fade's v0 from the other opacity tweens at the fade's
        # start; an element with no other opacity tween stays 1.0.
        for tw in el.tweens:
            if not getattr(tw, "_is_exit_fade", False):
                continue
            others = [o for o in el.tweens
                      if o.attr == "opacity" and o is not tw]
            best = None
            for o in others:
                if o.t0 <= tw.t0 and (best is None
                                      or o.t0 >= best.t0):
                    best = o
            tw.v0 = float(best.value_at(tw.t0)) if best is not None \
                else float(el.base_opacity)
        last_end = max(tw.t0 + tw.duration for tw in el.tweens)
        if last_end > el.exit:
            el.exit = last_end


# ---------------------------------------------------------------- main
def build_backgrounds(ctx, assets_dir, tmp_parent):
    """(0.9.8) one compositor for the job's section backgrounds, or
    (None, None) when the plan has none. Layers are constructed here
    — at staging, before the frame loop — so a missing asset, an
    unreadable video, or an unknown animation source fails the job
    fast with the asset/source named. The temp dir holds sampled
    frames as JPEGs (see background.py); it lives next to --out and
    is removed after the render."""
    if not ctx.backgrounds:
        return None, None
    import tempfile

    from background import BackgroundCompositor
    tmpdir = tempfile.mkdtemp(prefix="kinesys-bg-", dir=tmp_parent)
    try:
        comp = BackgroundCompositor(ctx.backgrounds, assets_dir,
                                    W, H, FPS, tmpdir)
    except Exception:
        cleanup_tmpdir(tmpdir)
        raise
    return comp, tmpdir


def palette_colors(plan):
    """Voice -> RGBA map for a plan: defaults, overridden by the
    plan palette (first color = oz/solo, second = aux) and the
    playbook `voices` block. A bad color warns and keeps the default
    rather than failing the render over a palette typo.
    """
    pal = plan.get("palette") or {}
    colors = dict(DEFAULT_COLORS)
    if isinstance(pal.get("colors"), list) and pal["colors"]:
        try:
            c0 = _parse_color(pal["colors"][0])
            colors["oz"] = c0
            colors["solo"] = c0
            if len(pal["colors"]) > 1:
                colors["aux"] = _parse_color(pal["colors"][1])
        except RenderPlanError as exc:
            print(f"  WARNING: palette ignored: {exc}", flush=True)
    # (0.9.5) a playbook's `voices { name: color }` block maps voice
    # names to colors. a section's `voice <name>` draws its words in
    # that voice's color. unknown voices fall back to white at draw
    # time (_color); a bad color here warns and keeps the default.
    voices = plan.get("voices") or {}
    if isinstance(voices, dict):
        for name, col in voices.items():
            try:
                colors[name] = _parse_color(col)
            except RenderPlanError as exc:
                print(f"  WARNING: voice {name!r} color ignored: {exc}",
                      flush=True)
    return colors


def main():
    """CLI: render a v2 staging plan to video.

    --words/--alignment/--audio/--plan/--out are required; --strat and
    --strats-json supply workspace strategies (workspace-first);
    --width/--height/--fps override the plan's `output`; --assets-dir
    resolves section-background footage by bare filename; --validate
    renders sample frames and exits. Returns 2 for a missing font, 1
    for an unsupported plan/background, else ffmpeg's exit code.
    Frames pipe to ffmpeg (h264 crf 20, aac 192k); unchanged frames
    are reused via the state-key memo, background key included.
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--words", required=True)
    ap.add_argument("--alignment", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--strat", default=None)
    ap.add_argument("--strats-json", default=None,
                    help="JSON file: {name: compiled strategy} from a "
                         "playground render request — workspace-first")
    ap.add_argument("--font", default=FONT_DEFAULT)
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--end", type=float, default=None)
    ap.add_argument("--validate", action="store_true",
                    help="render 12 sample frames to /tmp and exit")
    ap.add_argument("--width", type=int, default=None,
                    help="(0.9.8) output width px; wins over the "
                         "plan's `output`")
    ap.add_argument("--height", type=int, default=None,
                    help="(0.9.8) output height px; wins over the "
                         "plan's `output`")
    ap.add_argument("--fps", type=int, default=None,
                    help="(0.9.8) output frame rate; wins over the "
                         "plan's `output`")
    ap.add_argument("--assets-dir", default=None,
                    help="(0.9.8) the job's assets directory: a "
                         "section background names its footage by "
                         "bare filename and it is resolved here")
    args = ap.parse_args()

    if not os.path.exists(args.font):
        print(f"font not found: {args.font} — refusing to render with "
              f"a substitute font", file=sys.stderr)
        return 2
    # render timing (0.8.7): per-phase breakdown, written to
    # render-timing.json next to --out and merged into the job
    # status by the worker — see pipeline/render_timing.py.
    clock = RenderClock(args.out, "render_plan")
    compositor = None
    bg_tmpdir = None
    try:
        with clock.phase("load"):
            words_data = json.load(open(args.words))
            align_data = json.load(open(args.alignment))
            plan = json.load(open(args.plan))
            if plan.get("format") != "kinetic-staging-plan" or \
                    plan.get("format_version") != 2:
                raise RenderPlanError(
                    f"plan is not a v2 staging plan: format="
                    f"{plan.get('format')} version="
                    f"{plan.get('format_version')}")
            # (0.9.8) the stage size: CLI flags win over the plan's
            # `output`, which wins over the 1024x1024 @ 24fps
            # default. This runs before staging because the layout
            # (phrase rows, font fit) reads the derived constants.
            configure_output(*output_from_plan(
                plan, args.width, args.height, args.fps))
            duration = words_data["duration"]
            whisper_words = words_data["words"]
            events = align_data["events"]
        with clock.phase("staging"):
            with clock.sub("staging", "display_words"):
                words = build_display_words(whisper_words, events)
                print(f"display words={len(words)} (whisper "
                      f"{len(whisper_words)}) lines={len(events)} "
                      f"duration={duration:.2f}s", flush=True)
                methods = {}
                for wd in words:
                    methods[wd["method"]] = methods.get(wd["method"], 0) + 1
                print(f"  display-word methods: {methods}", flush=True)

            with clock.sub("staging", "apply_plan"):
                colors = palette_colors(plan)
                ctx = Ctx(words, events, duration, args.font, colors)
                ctx.plan_groups = {g["name"]: g["ranges"]
                                   for g in plan.get("groups", [])}
                # section map for phrase splitting (range sections only).
                sec_of = {}
                for s in plan.get("sections", []):
                    rng = s.get("range")
                    if rng:
                        lo, hi = rng["lines"]
                        for ln in range(lo, hi + 1):
                            sec_of[ln] = s["name"]
                ctx.section_of = lambda line_no: sec_of.get(line_no)
                # (0.9.3) lines whose section carries `phrase per line`
                # each start their own phrase.
                per_line = set()
                for s in plan.get("sections", []):
                    if s.get("phrase_per_line"):
                        rng = s.get("range") or {}
                        if "lines" in rng:
                            lo, hi = rng["lines"]
                            per_line.update(range(lo, hi + 1))
                        elif "line" in rng:
                            per_line.add(rng["line"])
                ctx.phrases = build_phrases(events, ctx.section_of, per_line)

                resolver = Resolver(args.strat,
                                    _load_strats(args.strats_json))
                apply_plan(ctx, plan, resolver)
            with clock.sub("staging", "fallback"):
                fallback_word_elements(ctx)
            with clock.sub("staging", "finalize"):
                finalize_elements(ctx)
            missing = [i for i in range(len(words))
                       if i not in ctx.word_elements]
            if missing:
                raise RenderPlanError(
                    f"{len(missing)} words unstaged after fallback "
                    f"(first: {missing[:5]})")
            print(f"elements={len(ctx.elements)} "
                  f"staged_words={len(ctx.word_elements)}", flush=True)
            if ctx.notes:
                print(f"notes: {len(ctx.notes)} (see log)", flush=True)
            with clock.sub("staging", "backgrounds"):
                # (0.9.8) layers are built now, before the frame
                # loop, so a missing asset fails the job here with
                # the asset named — not minutes into the render.
                compositor, bg_tmpdir = build_backgrounds(
                    ctx, args.assets_dir,
                    os.path.dirname(os.path.abspath(args.out)))
                if compositor is not None:
                    print(f"backgrounds: {len(ctx.backgrounds)} "
                          f"section layer(s)", flush=True)
    except (RenderPlanError, BackgroundError) as exc:
        # a background failure (missing asset, unreadable video,
        # unknown animation source) is a clean job failure with the
        # cause named, the same as an unsupported plan feature.
        print(f"render_plan: unsupported: {exc}", file=sys.stderr)
        return 1

    renderer = Renderer(W, H, FPS, bg=(0, 0, 0))
    t_end = args.end if args.end is not None else duration

    # (0.9.8) the compositor owns ffmpeg pipes and a temp dir of
    # sampled frames: both are closed/removed here whatever the
    # render does, including the validate early-return.
    proc = None
    try:
        if args.validate:
            import numpy as np
            for t in (5.0, 20.0, 60.0, 80.0, 105.0, 130.0, 160.0, 175.0,
                      200.0, 225.0, 240.0, 260.0):
                bg_img, _key = compositor.frame_at(t) \
                    if compositor is not None else (None, None)
                frame = renderer.frame(t, ctx.elements, bg_image=bg_img)
                frame.save(f"/tmp/plan_val_{int(t)}.png")
                a = np.array(frame.convert("RGB")).astype(int)
                ink = int((a.sum(axis=2) > 30).sum())
                print(f"  t={t}: ink_px={ink}", flush=True)
            print("validate ok", flush=True)
            return 0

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
                # (0.9.8) the background frame joins the memoization
                # key: a static background (sample hold, black stage)
                # still reuses frames; a moving one re-renders.
                bg_img, bg_key = compositor.frame_at(t) \
                    if compositor is not None else (None, None)
                key = (bg_key, renderer.state_key(t, ctx.elements))
                k1 = time.perf_counter()
                if key == last_key and last_bytes is not None:
                    w0 = time.perf_counter()
                    proc.stdin.write(last_bytes)
                    clock.note_frame(k1 - k0, 0.0,
                                     time.perf_counter() - w0, f, t,
                                     rendered=False)
                    reused += 1
                else:
                    frame = renderer.frame(t, ctx.elements,
                                           bg_image=bg_img)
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
              f"in {time.time() - t0:.0f}s, ffmpeg exit={proc.returncode}",
              flush=True)
        clock.finish()
        return proc.returncode
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            proc.terminate()
        if compositor is not None:
            compositor.close()
        if bg_tmpdir is not None:
            cleanup_tmpdir(bg_tmpdir)


if __name__ == "__main__":
    sys.exit(main())
