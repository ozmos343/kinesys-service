"""Align an uploaded lyric sheet to Whisper word timings.

Generic version of the proven align.py (demo_song, Dec 2) — same
matching, interpolation, and polish logic, but paths come from argv
and the lyric sheet comes from a plain text file instead of a
track-specific parser.

Lyric sheet rules (same as the demo_song / dj-guest parsers):
- blank lines are skipped
- [bracket] lines are section markers, not sung: skipped — except
  [voice 1 ...] / [voice 2 ...], which set the voice for the lines
  that follow (oz / aux). lines before any voice marker, and sheets
  with no voice markers at all, are voice 'solo' (white).
- a line ending in '-' merges with the next line (hyphen-split word).

Trust Whisper timings only; display text always comes from the known
lyrics.

Usage:
  align_upload.py --lyrics PATH --words PATH --out PATH

--words is the transcribe_upload.py JSON ({duration, words:[...]}).
Output: {duration, events:[{line, text, voice, start, end,
matched_frac, n_tokens, n_matched, method, anchor_start, anchor_end}]}
method is matched / partial / interp / interp-tail / interp-head /
interp-none. Exit codes: 0 ok, 2 bad input, 3 failure.
"""
import argparse
import json
import re
import sys
from collections import Counter


def load_lines(path):
    """Parse a lyric sheet into sung lines: [{text, voice, merged?}].

    Blank lines and [section] tags are dropped; [voice 1]/[voice 2]
    tags set the voice (oz/aux) for following lines, default 'solo'.
    A line ending in '-' merges with the next same-voice line (a
    hyphen-split word is one sung line). See the module docstring.
    """
    raw = open(path, encoding="utf-8").read()
    lines = []
    voice = "solo"
    for raw_line in raw.split("\n"):
        s = raw_line.strip()
        if not s:
            continue
        m = re.match(r"^\[(.+)\]$", s)
        if m:
            tag = m.group(1).strip().lower()
            if tag.startswith("voice 1"):
                voice = "oz"
            elif tag.startswith("voice 2"):
                voice = "aux"
            # any other [tag] is a section marker: not sung, skip
            continue
        lines.append({"text": s, "voice": voice})
    merged = []
    for ln in lines:
        if merged and merged[-1]["text"].rstrip().endswith("-") \
                and ln["voice"] == merged[-1]["voice"]:
            prev = merged[-1]["text"].rstrip()
            merged[-1]["text"] = prev[:-1] + ln["text"].lstrip()
            merged[-1]["merged"] = True
        else:
            merged.append(dict(ln))
    return merged


def norm_tokens(text):
    """Lowercase alphanumeric tokens of a text, for matching only.

    Punctuation/case are stripped so lyric-sheet words can be paired
    with whisper's hearing of them; display text never comes from here.
    """
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return [t for t in text.split() if t]


def main():
    """CLI: align --lyrics to --words timings, write --out JSON.

    Returns 0 on success, 2 on bad input (unreadable/empty lyrics or
    timings). The lyric sheet is the text of record: whisper supplies
    timings only, never words.
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--lyrics", required=True)
    ap.add_argument("--words", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    try:
        lines = load_lines(args.lyrics)
    except OSError as exc:
        print(f"cannot read lyrics: {exc}", file=sys.stderr)
        return 2
    if not lines:
        print("no sung lines in lyric sheet", file=sys.stderr)
        return 2
    try:
        w = json.load(open(args.words))
    except (OSError, ValueError) as exc:
        print(f"cannot read word timings: {exc}", file=sys.stderr)
        return 2
    if not w.get("words"):
        print("no whisper words in timings file", file=sys.stderr)
        return 2

    lyr_tokens = []
    line_token_span = []
    for ln in lines:
        toks = norm_tokens(ln["text"])
        line_token_span.append((len(lyr_tokens), len(lyr_tokens) + len(toks)))
        lyr_tokens.extend(toks)

    w_tokens, w_times = [], []
    for wd in w["words"]:
        toks = norm_tokens(wd["word"])
        for t in toks:
            w_tokens.append(t)
            w_times.append((wd["start"], wd["end"]))

    # LCS pairing (exact dynamic programming) instead of difflib
    # (0.9.1, Dec 9, 2026): difflib's greedy longest-block matching
    # mis-anchors repeated lines when Groq systematically mishears a
    # word — dj - stupid people take 28's chorus variation heard
    # "Hate" as "They", and lines 52-54 anchored 4-9s late. LCS
    # maximises total matched tokens globally, in order, so the
    # repeated hook anchors where it is sung. Same pairing method
    # the WhisperX align path already uses (it pairs all tokens
    # where difflib paired 405/576 on repetitive lyrics).
    # Cost: one n*m DP table (~340k ints for a 70-line sheet, ~0.3s).
    n, m = len(lyr_tokens), len(w_tokens)
    table = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        ai = lyr_tokens[i - 1]
        row = table[i]
        prow = table[i - 1]
        for j in range(1, m + 1):
            if ai == w_tokens[j - 1]:
                row[j] = prow[j - 1] + 1
            else:
                row[j] = prow[j] if prow[j] >= row[j - 1] else row[j - 1]
    tok_map = {}
    i, j = n, m
    while i > 0 and j > 0:
        if lyr_tokens[i - 1] == w_tokens[j - 1]:
            tok_map[i - 1] = j - 1
            i -= 1
            j -= 1
        elif table[i - 1][j] >= table[i][j - 1]:
            i -= 1
        else:
            j -= 1

    events = []
    for i, ln in enumerate(lines):
        a0, a1 = line_token_span[i]
        matched = sorted(tok_map[j] for j in range(a0, a1) if j in tok_map)
        n_tok = a1 - a0
        if matched:
            start = w_times[matched[0]][0]
            end = w_times[matched[-1]][1]
            frac = len(matched) / max(n_tok, 1)
            method = "matched" if frac >= 0.5 else "partial"
        else:
            start = end = None
            frac = 0.0
            method = "interp"
        events.append({"line": i + 1, "text": ln["text"], "voice": ln["voice"],
                       "start": start, "end": end,
                       "matched_frac": round(frac, 2),
                       "n_tokens": n_tok, "n_matched": len(matched),
                       "method": method,
                       "anchor_start": w_times[matched[0]][0] if matched else None,
                       "anchor_end": w_times[matched[-1]][1] if matched else None})

    anchored = [e for e in events if e["start"] is not None]
    for idx, e in enumerate(events):
        if e["start"] is not None:
            continue
        prev_e = next((events[j] for j in range(idx - 1, -1, -1)
                       if events[j]["start"] is not None), None)
        next_e = next((events[j] for j in range(idx + 1, len(events))
                       if events[j]["start"] is not None), None)
        if prev_e and next_e:
            lo = idx
            while lo - 1 >= 0 and events[lo - 1]["start"] is None:
                lo -= 1
            hi = idx
            while hi + 1 < len(events) and events[hi + 1]["start"] is None:
                hi += 1
            run_toks = [max(events[j]["n_tokens"], 1) for j in range(lo, hi + 1)]
            total = sum(run_toks)
            gap_start = prev_e["end"]
            gap_end = next_e["start"]
            if next_e["method"] == "partial" and next_e["anchor_start"] is not None:
                gap_end = min(gap_end, next_e["anchor_start"] - 0.8)
                gap_end = max(gap_end, gap_start + 0.5)
            span = gap_end - gap_start
            off = sum(run_toks[: idx - lo]) / total * span
            own = run_toks[idx - lo] / total * span
            e["start"] = gap_start + off
            e["end"] = gap_start + off + own
            e["method"] = "interp"
        elif prev_e:  # trailing lines after last anchor: 1.2s each
            e["start"] = prev_e["end"] + 0.2 + (idx - events.index(prev_e) - 1) * 1.4
            e["end"] = e["start"] + 1.2
            e["method"] = "interp-tail"
        elif next_e:  # leading lines before first anchor: 1.2s each backwards
            back = (events.index(next_e) - idx)
            e["end"] = next_e["start"] - 0.2 - (back - 1) * 1.4
            e["start"] = e["end"] - 1.2
            e["method"] = "interp-head"
        else:
            e["start"], e["end"] = 0.0, 1.0
            e["method"] = "interp-none"

    DUR = w["duration"]
    for i, e in enumerate(events):
        if e["method"] == "partial" and e["anchor_start"] is not None:
            prev_end = events[i - 1]["end"] if i > 0 else 0.0
            e["start"] = max(prev_end + 0.02, e["anchor_start"] - 0.6)
    for i, e in enumerate(events):
        e["start"] = max(0.0, e["start"] - 0.05)
        e["end"] = min(DUR, e["end"] + 0.15)
    for i in range(1, len(events)):
        if events[i]["start"] < events[i - 1]["end"]:
            events[i]["start"] = events[i - 1]["end"] + 0.02
    for i in range(len(events) - 1):
        if events[i]["end"] > events[i + 1]["start"] - 0.02:
            events[i]["end"] = max(events[i]["start"] + 0.3,
                                  events[i + 1]["start"] - 0.02)
    for e in events:
        if e["end"] - e["start"] < 0.5:
            e["end"] = e["start"] + 0.5

    json.dump({"duration": DUR, "events": events}, open(args.out, "w"), indent=1)
    print(Counter(e["method"] for e in events))
    print("lines:", len(events), "| whisper words:", len(w_tokens),
          "| lyric tokens:", len(lyr_tokens))
    for e in events:
        if e["method"] != "matched":
            print(f"  {e['line']:3d} [{e['method']:12s} frac={e['matched_frac']}] "
                  f"{e['start']:7.2f}-{e['end']:7.2f} {e['text'][:70]}")
    print("saved", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
