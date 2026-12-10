# kinesys service — upload a track, get a lyric video back

Slice 1 (Dec 7, 2026) + manual render (Dec 8, 2026, 0.9.0): one
user, one track, end to end. No login (Discord OAuth is a later
slice), no community features. Uploading prepares the job
(transcribe -> align -> stage); nothing renders until the
playground's render button calls POST /jobs/{id}/render.

## shape decision

**FastAPI behind Caddy TLS on api.casuconsulto.click:8001**
(`https://api.casuconsulto.click:8001/`), uvicorn on internal
127.0.0.1:8002,
systemd `kinesys.service` on the AWS box. Why this shape and not
the alternatives:

- **Vercel API routes proxying to EC2** — rejected. Uploads through
  Vercel serverless hit body-size limits and function timeouts, and a
  render takes minutes. The playground stays on Vercel untouched.
- **A subdomain / Caddy route** — done Dec 7, 2026. `api.casuconsulto.click`
  already pointed at the box and Caddy already held a valid cert for it,
  so the route was just a new Caddy block (`https://api.casuconsulto.click:8001`
  -> 127.0.0.1:8002) with the service moved to the internal port first.
  The gigglebitch API (`api.casuconsulto.click` -> :8000 on 443) was
  untouched and verified still healthy after the reload.
- **EC2-direct on its own port** — the gigglebitch API already runs
  this way (:8000, http). Same pattern, isolated port, nothing shared.

## endpoints

| method | path | what |
|---|---|---|
| GET | `/` | upload page (drag-and-drop + picker) |
| GET | `/health` | `{"ok": true, ...}` |
| POST | `/jobs` | multipart: `audio` (required), `lyrics` (optional but strongly recommended), `play` (.play, optional), `strat` (.strat, optional), `title` (optional), `assets` (0.9.8: video files for section backgrounds, stored in `input/assets/` by bare filename) -> 202 `{"job_id", "status": "queued"}`. No lyrics means the lyric lines are built from whisper's own transcription, marked `auto_transcribed` (unreliable — the upload page warns up front). |
| POST | `/jobs/{id}/assets` | (0.9.8) multipart: `assets` — add video footage to an existing job (409 while it is rendering). A playbook's `background` names an asset by bare filename; the renderer resolves it from `input/assets/`. |
| GET | `/jobs/{id}/assets` | (0.9.8) the job's assets (name, bytes). |
| POST | `/jobs/{id}/render` | `{playbook_dsl?, strategies?, width?, height?, fps?}` -> 202. Manual render: the job must be `ready_to_render` (or `done`, for a re-render). Strategies are `[{name, dsl}]`, compiled here, workspace-first at render time. No playbook means the staged plan renders. `width`/`height`/`fps` (0.9.8) override the playbook's `output` for this render only. |
| GET | `/jobs` | list of jobs |
| GET | `/jobs/{id}` | status (stage, counts, plan, error) |
| GET | `/jobs/{id}/video` | finished mp4 (409 until done) |
| GET | `/jobs/{id}/timings` | word timings JSON |
| GET | `/jobs/{id}/alignment` | line alignment JSON |
| GET | `/jobs/{id}/plan` | staging plan JSON |

## pipeline per job

1. **transcribe** — `pipeline/transcribe_upload.py`: ffmpeg decode to
   16kHz mono wav, faster-whisper **small** int8 CPU, `initial_prompt`
   seeded from the uploaded lyrics, `vad_filter=False`,
   `word_timestamps=True`. Timings only — whisper's words are never
   trusted. (Standalone version of the proven `transcribe_track.py`;
   no Suno DB involved.)
2. **align** — `pipeline/align_upload.py`: the uploaded lyric sheet
   parsed into sung lines (blank lines skipped, `[tags]` are section
   markers, `[voice 1]`/`[voice 2]` split oz/aux, otherwise one
   `solo` voice), difflib SequenceMatcher against whisper tokens,
   same interpolation + polish as the proven `align.py`. The generic
   aligner reproduces the proven dj-guest alignment exactly
   (75 lines, 74 matched / 1 interp, zero diffs).
3. **stage** — if a `.play`/`.strat` was uploaded, the DSL v0.1
   compiler (`pipeline/dsl/`, verbatim) compiles it to v2 plan JSON
   and stores it. **The job then rests in `ready_to_render`** —
   nothing renders until POST /jobs/{id}/render arrives with the
   playground's playbook (or a re-render request). A render with a
   playbook renders through `render_plan.py` with the playground's
   strategies workspace-first; a render with no playbook renders
   the staged plan (default fly-in/scale driver, or the uploaded
   .play/.strat).
4. **render** — `pipeline/render_service.py`: generic version of the
   proven `render_flyin_scale.py` (demo_song, 9/9 frame checks):
   center-stack fly-in + scale tween, one word at a time, 0.3s fixed
   IN, voice colors oz white / aux gold / solo white. A compiled
   playbook renders through `pipeline/render_plan.py` instead. Frames
   piped to ffmpeg: **h264 crf 20, aac 192k** — the same output spec
   as the proven renders. The stage size is parameterized (0.9.8):
   a playbook's `output W x H [, F fps]`, or `width`/`height`/`fps`
   on the render request, else the original 1024×1024 @ 24fps.
   A section may carry a `background` — footage (or a generative
   animation) under the type, from a job asset by bare filename
   (`pipeline/background.py`: footage/sample/clip, contain fit,
   seeded deterministic sampling with a transmission glitch).
   See `pipeline/dsl/dsl-spec-2026-12-04.md` (0.9.8 section) and
   `pipeline/dsl/examples/background.play`.

Jobs run **one at a time** (the t3.micro has 909Mi RAM; whisper
small needs the 2GB swapfile `deploy.sh` creates). The rest wait in
a FIFO queue. A service restart marks interrupted jobs failed
rather than leaving them stuck.

## layout

```
kinesys-service/
  server.py            — FastAPI app (routes only)
  worker.py            — job queue + pipeline orchestration
  pipeline/
    kinetic.py         — layer-0 renderer (verbatim, proven Dec 4)
    transcribe_upload.py / align_upload.py / render_service.py
    dsl/               — DSL v0.1 parser+compiler (verbatim)
  static/index.html    — upload page (drag-and-drop, no login UI)
  kinesys.service      — systemd unit (uvicorn 127.0.0.1:8002)
  deploy.sh            — rsync + remote setup + SG + smoke test
  data/                — job dirs (gitignored, lives on the box)
```

## deploy

```bash
./deploy.sh   # from the VM; needs ~/.ssh/bouncer-aws.pem + the awscli venv
```

## limits (0.9.0, honest)

- https via Caddy on api.casuconsulto.click:8001; the box IP URL is dead.
- one job at a time; a 4.5-minute track takes ~10–20 minutes wall
  clock (transcribe + 24fps render on 2 vCPU) — but prepare and
  render are separate now, so the wait splits across the two steps.
- audio cap 100MB; mp3/wav/m4a/flac/ogg/aac/opus.
- lyrics optional: no sheet means whisper's auto-transcription is
  the lyric lines, marked unreliable.
- no auth, no per-user anything: anyone with the URL can submit
  and list jobs. Discord OAuth is the next slice.
- jobs are not retried after a restart (marked failed, resubmit) —
  except `ready_to_render` jobs, which rest through a restart and
  can still be rendered.
```

## next slice (not this one)

- render from the compiled v2 plan JSON (generic v2 renderer),
  so `.play`/`.strat` uploads actually drive the video.
- Discord OAuth login + per-user jobs.
- TLS via a hostname + Caddy route (needs DNS).
- the interface oz is imagining (he hasn't described it yet — do
  not invent it).
- faster renders (bigger box, or `-preset veryfast` if quality
  holds), job retry after restart, retention/cleanup policy.
```


## box notes (ec2, not in this repo)

- **needrestart pin (2026-12-08):** `kinesys.service` is blacklisted from
  auto-restart in `/etc/needrestart/needrestart.conf`
  (`qr(^kinesys) => 0` in `$nrconf{override_rc}`, backup at
  `needrestart.conf.bak-2026-12-08`). why: unattended-upgrades at
  06:11 utc dec 8 restarted the service mid-render and killed job
  7ad712f23e66 38.8s in. with the pin, library upgrades no longer
  restart kinesys — it restarts on the next deploy instead. if the
  box is ever rebuilt, re-apply this pin.
