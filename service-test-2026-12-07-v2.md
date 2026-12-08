# kinesys service — v2-plan renderer test

date: 2026-12-07
service: https://api.casuconsulto.click:8001/ (EC2 i-01f8f6bff968aad46,
Caddy :8001 -> 127.0.0.1:8002, systemd `kinesys.service`), version 0.2.0

## what shipped

- `pipeline/render_plan.py` (new, ~1100 lines) — generic v2-plan
  renderer: compiled playbook/strategy JSON -> kinetic.py Elements.
  CLI mirrors render_service.py (`--words --alignment --audio --out
  --font` plus `--plan` and `--strat`).
- `pipeline/dsl/` synced to v0.2 — the vendored copy already was v0.2
  when checked (a parallel sync had landed uncommitted: system/,
  system_library.py, examples/, updated core files); verified with
  the test suite, 61/61 pass in both the canonical and vendored
  copies (`python3 -m unittest dsl.tests.test_dsl`, run from the
  parent dir so the `dsl` package resolves).
- `worker.py` — a job whose plan came from a compiled .play/.strat
  renders through render_plan.py (with `--strat` when one was
  uploaded); a job with no plan keeps render_service.py.
  `_stage_plan`'s `rendered_with` marker now says what actually
  rendered (`render_plan` / `render_service`).
- `server.py` — POST /dsl/validate, GET /prims, GET /strategies
  (after the gigglebitch DSL plan §3 + §5). version bumped 0.1.0 ->
  0.2.0.
- `deploy.sh` — smoke test now curls
  https://api.casuconsulto.click:8001/health (:8001 is TLS-only;
  the old http://<ip>:8001/health is dead).

## jobs (all through the live API, same audio + lyric sheet)

audio: `dj - guest [d64b7c3c-e392-4737-9801-02c4bd055033].mp3`
(6,420,392 bytes). lyrics: 75 lines extracted from the proven
dj-guest alignment. play: `dj-guest-v2.play` (11 sections, all 8
system strategies + a build + the workspace `the slam` + one event
link + one condition link). strat: `the-slam.strat` (examples copy).

### job 1 — v2 plan: `5a9bc43c0962` — done

| stage | seconds |
|---|---|
| transcribing (whisper small int8) | 174.6 |
| aligning | 0.2 |
| staging (DSL compile, 11 sections) | 0.0 |
| rendering (24fps, 1024x1024) | 136.9 |

counts: 649 words, 57 segments, 267.45s, 75 lines — 75 matched,
0 interp, 0 partial. plan stored: `kinetic-staging-plan` v2, source
`play.play`, 11 sections, `has_strat: true`,
`rendered_with: render_plan`. video: 11,049,801 bytes, md5
`ebfdbbdd75b2f24a9ddab55f78658edb`, ffprobe h264 1024x1024 24fps +
aac, duration 267.453s. download `GET /jobs/5a9bc43c0962/video` -> 200.

display words: 654/654 matched (local validate run) — display text
is lyric-sheet tokens, not whisper strings, so the slice-1 casing
bug is gone ("but" lowercase at 20s, where slice 1 showed "But").

frame checks (12/12 pass — on-screen word cross-checked against the
job's own word timings; each frame verifies that section's strategy
signature, not just "a video came out"):

- 20.0s (verse-1, letter reveal): line 1 fully revealed, line 2
  mid-reveal — "There's a name o", the "o" of "on" half-faded in.
  letter elements present, entering at slice t0. pass.
- 60.0s (chorus-1, word fly-in): "I" fading at centre while
  "don't" flies in from below, mid-handoff. pass.
- 80.0s (verse-2, build square/persist section): three lyric lines
  accumulated as bricks in rows, words landing in sung order. pass.
- 105.0s (chorus-2, line fade): whole lines as units — "Same
  address, different steps," solid, "Same reflection, different
  depths," barely visible mid-fade. pass.
- 130.0s (verse-3, tracking spread): "Sometimes" letters spread
  wide across the frame at peak tracking. pass.
- 160.0s (bridge-1, rgb-split): whole lines snapped cyan (#00e5d0)
  with the micro x-shift — the documented approximation, visibly
  rendering. pass.
- 175.0s (chorus-3, scale pop): "next," large centre-stack, popped
  and settled. pass.
- 187.6s (verse-4, event link): "And" (word[1] of line 53) mid-slam
  with the ring from `when word[1] of line 53 lands then create
  ring` expanding over it, dust motes trailing — the link fired.
  pass.
- 195.0s (verse-4, the slam): "somehow," rotated mid-swing (pivot
  chord approximation) with dust bursting at its corner — the
  workspace .strat resolved, pivot + create both rendering. pass.
- 228.0s (bridge-2, scanlines): lines soft/blurred and dimmed — the
  blur+dim approximation. pass.
- 240.0s (chorus-4, flicker): lines dim gold — the flicker
  approximation (see known limitations). pass.
- 260.0s (outro, word fly-in + condition link): "I'm" centre-stack.
  pass.

### job 2 — no .play regression: `619b5d18d131` — done

transcribing 172.2s, aligning 0.2, staging 0.0, rendering 144.9s.
`rendered_with: render_service`. video 13,189,827 bytes, md5
`6e755e7e64699c5c111b13fb277706d6` — **byte-identical to the slice-1
video**. the default driver is untouched.

### job 3 — bad .play: `6de96145922a` — failed (correctly)

failed at staging after transcribe+align, with a clean error and no
500: `dsl compile failed: play.play:3:5: unknown system strategy
"nope" -- the system library has: flicker, letter reveal, line fade,
rgb-split, scale pop, scanlines, tracking spread, word fly-in`.
video endpoint -> 409.

## endpoints (live)

- POST /dsl/validate, good .play -> HTTP 200, valid:true, layers:1,
  normalized.kind:"playbook". bad .play -> HTTP 200, valid:false,
  errors:["dsl:3:5: unknown system strategy \"nope\" -- ..."].
  @handle/ use -> valid:true with a warning that resolution is
  deferred to render time. deviation from the gigglebitch plan,
  documented in the endpoint docstring: no 128px dry-run render —
  kinesys has no audio/timings at validate time, so the check is
  compile + strategy resolution. `seed` is accepted and ignored
  (compiling is deterministic).
- GET /prims -> 10 prims (position, scale, rotation, opacity, color,
  blur, tracking, kerning, skew, content) with attributes, defaults,
  ranges, units, DSL syntax, plus the easings and duration modes.
- GET /strategies -> 8 system strategies, compiled live from
  dsl/system/*.strat (flicker, letter reveal, line fade, rgb-split,
  scale pop, scanlines, tracking spread, word fly-in) with layouts
  and prims.
- regression: https://api.casuconsulto.click/ still returns 200
  (gigglebitch API untouched); kinesys /health returns version 0.2.0.

## coverage matrix (v0.2 feature -> status)

implemented: sections by line range and by time window; song-wide
uses/moves/directives/links; strategy-level uses (recursive, depth
5); unqualified use (workspace .strat first, then system);
@system/ use; bare sugar names (compiler normalises them to uses);
named prims / named invocations + links; condition links (attribute
threshold solved by sampling the tween schedule, is visible/hidden);
prims position/scale/rotation/opacity/color/blur/tracking/skew;
kerning pair from 0 (multiplier ramp) and kerning without a pair
(falls back to tracking); content swap to text and replace (morph
renders as a swap); rotation pivot, external (chord approximation);
create text/dust/ring; build square/grid/row with persist
section/song/phrase; layouts line/center-stack/structure;
granularities word/line/char/phrase/block/element/section; palette
colours (colours[0] oz/solo, colours[1] aux); stagger (words/lines;
letters via partition_times); hold (no-op — values persist);
on-block targets (compiler folds them into moves); version pins
(mismatch is an error); display text from lyric tokens; uncovered
words fall back to the default fly-in/scale driver.
errors (clear message, job fails, never a silent wrong render):
@handle/ use (no registry); build arc/column; layout pun (needs an
asset); create svg/formula; content swap to asset; kerning pair with
a nonzero from; unknown @system/ strategy (compiler); unknown
strategy / version mismatch; link condition that never becomes true;
link naming something out of scope.
approximations (honest, per the spec): rgb-split / scanlines /
flicker render their layer-0 prim definitions, not the real effect.

## design decisions taken here (brief didn't cover)

- an element is identified by (granularity, unit); the FIRST layout
  to claim a unit wins its slot and later strategies add prims to
  the same element (prims compose, layouts don't duplicate text). a
  note is printed when a later layout differs. build bricks are the
  exception: they are separate elements, so a word can be both a
  strategy element and a brick when the plan asks for both.
- a strategy's create fires once per unit in its scope, at the
  unit's start (so the slam's dust fires per word); a section's
  create fires once at the section start; a link's create fires at
  the trigger time.
- `lands` = element enter + its earliest entry tween's duration.
  a named invocation's lands = its first word start + 0.3s.
- a bare `word[n]` target with no line means the nth word of every
  line in scope; a link action prim with a bare granularity target
  applies to the trigger element(s).
- position `%` offsets are % of the 1024px frame; pivot `%` is % of
  the element image (origin top-left).
- a word/line element is invisible before its first tween; a letter
  with no opacity tween is opaque (created at 0.0, fixed post-pass).

## known limitations (honest)

- flicker as written in dsl/system/flicker.strat dips opacity 1 ->
  0.2 + gold over 0.05s and never comes back — the comment says
  "down to near-invisible and back", but the .strat has no return
  move, so words hold dim gold for the rest of the section. the
  renderer is faithful to the .strat; the .strat is the thing to fix
  if a blink-and-return is wanted.
- rgb-split/scanlines/flicker are approximations (spec says so);
  true channel-split / scanline overlays / seeded flicker still need
  renderer support.
- a bad .play still pays the full transcribe (~160-175s) before
  staging fails — the pipeline order is transcribe -> align ->
  stage. validating the .play at upload time (POST /jobs) would fail
  fast; that's a next-slice item.
- time-only sections were compiled and resolved in code but not
  exercised by a live job (the test playbook uses line ranges only).
- the 20-layer-style cap question doesn't apply here (no cap in the
  kinesys DSL); element counts grow with letters + dust (this job:
  1764 elements locally) and render time held at ~137s.

## collateral

- gigglebitch API (:8000) untouched; both systemd services active.
- local test artefacts (not in the repo): /tmp/kinesys-v2-test/
  (video, timings, alignment, plan, frames).

## builder — apply mode + playbook context + lock (0.8.6, Dec 8, 2026)

Replace is no longer the only mode. The model decides replace vs
merge itself, from the conversation, and records the decision with
the `set_apply_mode` tool (`replace` | `merge` | `ask`); the
response carries `apply_mode` + `apply_mode_source` (`tool`, or
`default` when the model never called the tool — merge over an
existing playbook, replace over an empty one). An `ask` turn means
the model asked a clarifying question instead of drafting (no draft
that turn, `valid: false` with empty errors). Merge means the
draft's sections replace the sections they overlap and the rest of
the playbook stays untouched; a merge draft contains only the
sections being added or changed. Replace keeps its old meaning: the
draft is the whole playbook.

The client's current playbook rides along with every turn as
initial context (`playbook: [{strategy, start_line, end_line}]`,
1-based) — not a re-fetch tool, because the playbook is locked
during a builder session and can't change mid-session. The panel
says which mode applies before the user hits Apply, and while a
session runs the playbook is not editable by the user (section
controls disabled, visibly so). The session ends on apply, discard,
end session, tab switch, or song change; the lock lifts with it.

Verified live Dec 8, 2026 (job `26edebdc049c`, dj-guest 0–30s):
"give the opening lines a slow fade" (empty playbook) -> valid,
`replace` via the tool; "add a build to the last line" (playbook
lines 1..4 `line fade`) -> valid, `merge` via the tool, draft only
the new section (lines 75..75); "make it dreamy" over lines 1..10
-> `ask` via the tool, reply asks replace-vs-merge, no draft;
answering "layer it onto what I have" -> valid, `merge`
(default — the model narrated recording the mode instead of
calling the tool that turn; the fallback agreed). Fractional
stretch (`stretch 1/2`) still validates. Health 0.8.6, queue 0;
gigglebitch root 200. Playground: `ff1b34f` in
`~/workspace/vercel-apps/kinesys/` (live bundle carries the lock +
merge copy).

## render timing — per-phase breakdown inside the renderers (0.8.7, Dec 8, 2026)

Oz asked, after reading the timing picture: every time a render
hits a new step, show how long the render takes from within the
renderer itself, and what takes the longest. Both renderers now
report a breakdown, and the job status carries it as
`stages.rendering.breakdown` (the render stage keeps its old shape
— started / finished / seconds — and gains the sub-breakdown; the
six-stage timeline is untouched).

Shared helper `pipeline/render_timing.py` (`RenderClock`), used by
`render_service.py` (default driver) and `render_plan.py` (v2-plan
renderer). Phases, each `time.perf_counter` only: `load` (input
JSON), `staging` (element build + slot layout + prim expansion;
render_plan splits it into `display_words` / `apply_plan` /
`fallback` / `finalize`), `frame_loop` (with sub-counters `key` =
`state_key()` per frame, `frame` = `renderer.frame()` + `tobytes()`,
`pipe` = blocked writing to ffmpeg's stdin), `ffmpeg_drain`
(stdin close -> ffmpeg exit: encode drain + mux + faststart).
Derived buckets: `cpu_render` = key + frame, `ffmpeg` = pipe +
drain. `slowest_phase` is picked among load / staging /
frame_loop_cpu / ffmpeg, so the answer names the real bottleneck
(frame loop vs ffmpeg), not just the biggest wall-clock phase.
Frame stats: mean / p95 / max of per-rendered-frame `frame()`
time, plus the 10 slowest frames with video timestamps (so a slow
frame maps to a time in the song, and from there to the section).
Per-section totals are NOT tracked: attributing frame time to
sections would cost a per-frame walk the render does not already
do, and the slowest-frame list answers the same question.
Progress inside the loop stays every 1200 frames (50s of video),
now with frames/s + ETA. Cost is a handful of `perf_counter()`
calls per frame plus one float append per rendered frame — the
render is not slower for being measured.

Surfacing: the renderer writes `render-timing.json` next to
`video.mp4` and prints a human summary to stdout (the job's
`log.txt`); the worker merges the JSON into the status as
`stages.rendering.breakdown` (plus `stage_seconds`, the worker's
own wall time for the render step — the renderer's `total_s` is
slightly under it by interpreter startup, ~0.1–0.2s). A missing
sidecar never fails a job. `GET /jobs/{id}` returns the whole
status, so the upload timeline / any status poll sees the
breakdown; the render-timings log picks it up per job.

Verified locally before deploy: both renderers produce
byte-identical video to 0.8.6 on the same 15s dj-guest window
(render_plan `a53c8a4c…`, render_service `4e7474b9…`; the original
render_plan run twice also hashes identically, so the check is
meaningful). DSL suites 85/85 in both copies (service
`pipeline/dsl`, lyric-video `dsl`); 4/4 new `RenderClock` unit
tests (`pipeline/test_render_timing.py`).

Deploy: the dj - stupid people render finished 13:49:07 CST
(job `a40b48e4abf8`, 88.1s) before any deploy step — queue was 0
and no job non-terminal at the 14:01 CST pre-deploy check, so the
restart killed nothing. Deployed 14:03:35 CST via `./deploy.sh`;
health 0.8.7, queue 0, upload page 200. Builder still answers
(smoke turn: valid, `meta/muse-ember-1.1:free`, `replace`);
`/prims` 10, `/strategies` 8, `/dsl/validate` valid. Gigglebitch
root 200 (localhost:8000, untouched — its uvicorn predates the
deploy). Timeline six stages + `?job=` loading intact in both
verification jobs' statuses.

Live verification, two 30s dj-guest clip jobs (clip 10–40s, full
75-line lyric sheet; job 1 groq transcribe 2.2s, job 2 cache-hit
0s from job 1 — same audio + lyrics):

- job `6cc5d52c24d6` (render_plan, dj-guest-proof.play, 13
  sections): render 15.3s for 721 frames (585 rendered / 136
  reused, 52.5 fps loop). Breakdown: load 0.01s, staging 1.37s
  (apply_plan 1.36s, display_words 0.00s, fallback 0.00s,
  finalize 0.00s), frame_loop 13.36s (key 2.19s, frame 6.08s,
  pipe 5.05s), ffmpeg_drain 0.37s, total 15.10s. Slowest phase:
  **frame_loop_cpu 8.27s** (cpu_render 8.27s vs ffmpeg 5.42s).
  Frame stats: mean 10.4ms, p95 19.5ms, max 30.5ms @ t=4.12s
  (frame 99). Note the letter-heavy proof play defeats
  memoization: `state_key` alone costs 2.19s across the loop.
- job `397f818bb327` (render_service, default driver): render
  13.6s for 721 frames (271 rendered / 450 reused, 53.7 fps
  loop). Breakdown: load 0.00s, staging 0.07s, frame_loop 13.01s
  (key 0.06s, frame 3.61s, pipe 9.33s), ffmpeg_drain 0.41s,
  total 13.49s. Slowest phase: **ffmpeg 9.74s** (cpu_render
  3.67s vs ffmpeg 9.74s). Frame stats: mean 13.3ms, p95 26.7ms,
  max 41.9ms @ t=7.08s (frame 170).

The two jobs answer oz's question from opposite sides: the plan
path is renderer-CPU-bound (per-letter tweens change state every
frame, so memoization rarely reuses and `state_key` walks 1,586
elements a frame), while the default driver is ffmpeg-bound
(heavy reuse — 450 of 721 frames — so the loop mostly waits on
the encoder). Both jobs' clips cover only ~4 sung lines (the rest
of the 75-line sheet interpolates) — expected for a 30s clip, and
irrelevant to the timing question. Commit `099d69d`.

## live log — tail a render as it runs (0.8.9, Dec 8, 2026)

Oz asked for a live running log for each track: something one can
tail while the encoding runs and see what it's doing as it's doing
it. The lines already existed (the render loop prints progress
with flush=True every 1200 frames, plus phase lines and the
summary at finish; the worker appends every step's stdout/stderr
to the job's log.txt) — what didn't exist was any way to read
log.txt while the job runs.

New endpoints (server.py):
- `GET /jobs/{id}/log` — the log text so far, plain text. The
  dumb-client half: curl it mid-render and it grows; open it with
  JS off. 404 for an unknown job.
- `GET /jobs/{id}/log/stream` — SSE: replays every line so far
  (id = 1-based line number), then tails the file and emits each
  new line as it lands. A reconnect sends Last-Event-ID (header
  or ?last_event_id=) and replays only from the next line — no
  loss, no full duplication. When the job reaches a terminal
  state the stream drains the last lines, emits a `done` event
  carrying the final status, and closes, so the client knows the
  log is complete. `: ping` heartbeat every 15s. Same shape as
  GET /events; the Caddy :8001 block already carries
  flush_interval -1 (verified live on the box), so the stream is
  not buffered behind the proxy. CORS follows the sibling job
  GETs (added to _CORS_PATHS — GET + OPTIONS, never a
  cross-origin write).

One real fix underneath: the renderers print most staging lines
without flush=True, and a Python child writing to a file buffers
stdout in 8KB blocks — those lines would only have reached
log.txt in bursts or at exit, so the tail would have shown
nothing during staging. `worker._run_step` now passes
PYTHONUNBUFFERED=1 to every pipeline step, so every print lands
in the file as it happens. That is the change that makes the tail
actually live; the endpoints alone would have shown the
flush=True progress lines only.

Upload page (static/index.html, served by the service): the job
view gains a live log panel under the timeline. It opens an
EventSource to the stream when the job is submitted, appends each
line as it arrives (auto-scrolls), and shows "— complete" when
the `done` event lands. If the stream can't stay up, it falls
back to polling GET /jobs/{id}/log every 3s (the browser's
auto-reconnect gets 5s to recover first — it resumes from
Last-Event-ID). The existing status polling and six-stage
timeline are untouched; the panel is additive.

Verified locally before deploy (scratch venv + uvicorn on
127.0.0.1:8101, fake job): pollable log returns the text, 404
for an unknown job, CORS headers on the preflight; replay emits
ids 1..N in order; two appended lines arrive live as the next
ids; a reconnect with Last-Event-ID: 5 emits only id 6; a fresh
connect after the job is done replays everything, then the
`done` event, then the server closes the stream (curl exits 0).

Deploy: queue 0, no job non-terminal at the pre-deploy check, so
the restart killed nothing. Deployed via ./deploy.sh; health
0.8.9, queue 0, upload page 200. Commits `74236a3` (endpoints +
unbuffered child output) and `9803919` (upload page panel).

Live verification, job `860251fdc4b2` (full dj-guest, 267s,
dj-guest-proof.play, render_plan; transcribe a cache hit, 0s,
aligned timings from whisperx):
- Stream connected at submit: replayed 393 lines immediately
  (transcribe / align / staging — including the section lines and
  `elements=1586 staged_words=654`, which are non-flush prints
  and would previously have been invisible until the render
  ended), then live: frame 0, frame 1200 (elapsed 21s), frame
  2400 (45s) — each arriving during the render, not in a burst
  at the end.
- Reconnect mid-render with Last-Event-ID: 395 → only ids 396
  (frame 3600) and 397 (frame 4800) arrived, plus a `: ping`
  heartbeat between them. No loss, no duplication.
- Render 134.3s, slowest phase frame_loop_cpu (74.4s of
  132.5s); the stream's final lines were ids 408–410
  (`--- rendering done in 134.3s ---`, the breakdown line,
  `=== job done ===`), then `event: done` `{"status": "done"}`
  and the server closed the stream. The pollable log at the end
  is 410 lines — exactly the stream's 410 ids, so both reads
  agree. Video 200.
- Regressions: builder turn valid (`replace` via the tool);
  timeline all six stages done; song payload 75 lines, aligned
  timings (?job= loading intact); gigglebitch root 200.

Not verified live in a browser: the cloud browser cannot reach
:8001, so the upload page's panel was verified to the served-HTML
level (the page carries the log panel + EventSource wiring) —
the live click-through (submit, watch lines arrive) needs oz's
phone. Progress lines stay every 1200 frames (50s of video, ~24s
of wall time at ~50fps), so a clip under 50s of video shows
stage markers and the finish summary live, but no mid-loop
progress lines — that cadence was deliberately left alone.
