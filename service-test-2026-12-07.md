# kinesys service — first end-to-end test

date: 2026-12-07
job: `4e0cdf2d6ee9` — "dj - guest (service test)"
service: http://54.204.96.124:8001/ (EC2 i-01f8f6bff968aad46, :8001, systemd `kinesys.service`)

## what was submitted (fresh upload through the API, not pre-staged)

- audio: `dj - guest [d64b7c3c-e392-4737-9801-02c4bd055033].mp3` (6,420,392 bytes)
- lyrics: 75 lines extracted from the proven dj-guest alignment
- play: minimal `dj-guest.play` (3 sections, `line fade` / `tracking bloom` /
  `the slam`) — compiled cleanly before upload
- title: "dj - guest (service test)"

## job flow (wall clock 5m43s total)

| stage | seconds |
|---|---|
| transcribing (whisper small int8, t3.micro + 2G swap) | 197.5 |
| aligning | 0.2 |
| staging (DSL compile, 3 sections) | 1.8 |
| rendering (24fps, 1024x1024) | 143.1 |

counts: 649 words, 57 segments, 267.45s, 75 lines — **75 matched, 0 interp,
0 partial** (the fresh transcription aligned even better than the Dec 6
run's 74/1). plan stored: `kinetic-staging-plan` v2, source `play.play`,
3 sections, `rendered_with: default fly-in/scale`.

## output

- video: 13,189,827 bytes, md5 `6e755e7e64699c5c111b13fb277706d6`
- ffprobe: h264 1024x1024 24fps + aac, duration 267.453s
- download: `GET /jobs/4e0cdf2d6ee9/video` -> 200

## frame checks (5/5 pass)

on-screen word cross-checked against the service's own word timings:

- 15.0s: "But" — whisper word ` But`. pass.
- 90.0s: "not" exiting, "pe…" flying in — whisper word ` people`,
  caught mid-handoff. pass.
- 150.0s: "I" — whisper word ` I`. pass.
- 220.0s: "the" fading out over "understand" flying in — whisper
  word ` the`, mid-transition. pass.
- 260.0s: "I'm" — whisper word ` I'm`. pass.

## known limitations (slice 1, honest)

- display text is whisper's word strings, not the lyric sheet's — so
  casing follows whisper ("But" at 15s where the lyric has "but").
  the design doc says display text comes from the known lyrics; the
  fix is building display words from lyric tokens (as
  `build_word_timings.py` does for demo_song) — next slice.
- the compiled `.play` is validated + stored, not rendered from —
  slice 1 always renders the default fly-in/scale driver.
- http only, no TLS; one job at a time; no auth; jobs don't survive
  a restart (marked failed, resubmit).

## collateral

- gigglebitch API (:8000) untouched and still healthy after the run;
  both systemd services active; swap peaked at 266Mi used; disk 18G free.
