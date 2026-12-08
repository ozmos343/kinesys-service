"""Word-timing fixups applied to a job's words.json after transcription.

One artifact lives here (0.8.8, Dec 8, 2026): the first-word intro
clamp. When a track opens with a long instrumental intro, Whisper
merges the intro into the first segment and stamps the first word
with the segment start — Groq's whisper-large-v3-turbo did exactly
this on dj - stupid people (first segment 0.0-28.56s, first word
"What's" stamped 0.00-25.84s for a 25s intro) — and the renderer
then stages that word from t=0, on top of the intro title. The
second word onward is correctly timed, so the fix re-anchors the
first word just before the second word, at the local speech rate.

The clamp is deliberately narrow so a genuinely held opening note
never trips it: the first word must start at the track start, span
over 8s, dominate its neighbours by 5x, and sit inside a first
segment that is itself long. A held note fails the dominance test
(its neighbours are sung at the same rate, not crammed into the
segment's tail) and usually the segment test too.

Applied in worker.run_job after every transcribe path (groq /
local / cache) and before align, so the alignment and the renderer
both see the corrected window. The cache keeps the raw
transcription; the clamp is deterministic and re-applies on every
load, so a cache hit gets the same fix as a fresh transcribe.
"""
import statistics

# A single sung word never spans this long while its neighbours are
# short; the artifact always starts at (or within half a second of)
# the track start, because the first segment starts at 0.0.
MAX_FIRST_WORD_S = 8.0
FIRST_WORD_START_S = 0.5
DOMINANCE = 5.0  # first word longer than 5x the median neighbour


def clamp_first_word_intro(data):
    """Clamp the first word's start in a words.json-shaped dict.

    Returns (data, note) — note is None when nothing was clamped.
    Mutates `data` in place when clamping. The first segment's start
    is clamped to match when it equals the old word start (it is the
    same artifact: the segmenter merged the intro into segment 1).
    """
    words = data.get("words") or []
    if len(words) < 2:
        return data, None
    w0, w1 = words[0], words[1]
    try:
        s0, e0 = float(w0["start"]), float(w0["end"])
        s1 = float(w1["start"])
    except (KeyError, TypeError, ValueError):
        return data, None
    d0 = e0 - s0
    if s0 > FIRST_WORD_START_S or d0 <= MAX_FIRST_WORD_S:
        return data, None
    # Median duration of the next few words: the true speech rate.
    nxt = []
    for wd in words[1:6]:
        try:
            d = float(wd["end"]) - float(wd["start"])
        except (KeyError, TypeError, ValueError):
            continue
        if d > 0:
            nxt.append(d)
    if not nxt:
        return data, None
    med = statistics.median(nxt)
    if d0 <= DOMINANCE * med:
        return data, None
    # The first segment must agree it covers a long intro, when
    # segments are present at all.
    segs = data.get("segments") or []
    if segs:
        try:
            seg_dur = float(segs[0]["end"]) - float(segs[0]["start"])
            seg_start = float(segs[0]["start"])
        except (KeyError, TypeError, ValueError):
            seg_dur, seg_start = None, None
        if seg_dur is not None and (seg_dur <= MAX_FIRST_WORD_S
                                     or abs(seg_start - s0) > 0.5):
            return data, None
    clamp_dur = min(max(med, 0.2), 1.0)
    new_start = round(s1 - clamp_dur, 2)
    if new_start <= 0 or new_start >= e0:
        return data, None
    old_start = s0
    w0["start"] = new_start
    if segs:
        try:
            if abs(float(segs[0]["start"]) - old_start) <= 0.01:
                segs[0]["start"] = new_start
        except (KeyError, TypeError, ValueError):
            pass
    note = (f"first word {w0['word']!r} spanned {old_start:.2f}-"
            f"{e0:.2f}s (first segment merged a "
            f"{e0 - old_start:.1f}s intro); clamped start to "
            f"{new_start:.2f}s (next word at {s1:.2f}s, median "
            f"neighbour {med:.2f}s)")
    return data, note
