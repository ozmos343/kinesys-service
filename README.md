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
| POST | `/jobs` | multipart: `audio` (required), `lyrics` (optional but strongly recommended), `play` (.play, optional), `strat` (.strat, optional), `title` (optional) -> 202 `{"job_id", "status": "queued"}`. No lyrics means the lyric lines are built from whisper's own transcription, marked `auto_transcribed` (unreliable — the upload page warns up front). |
| POST | `/jobs/{id}/render` | `{playbook_dsl?, strategies?}` -> 202. Manual render: the job must be `ready_to_render` (or `done`, for a re-render). Strategies are `[{name, dsl}]`, compiled here, workspace-first at render time. No playbook means the staged plan renders. |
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
   IN, voice colors oz white / aux gold / solo white. Frames piped
   to ffmpeg: **1024×1024, h264 crf 20, aac 192k** — the same output
   spec as the proven renders.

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
./deploy.sh   # from the VM; box, key and awscli default to the live
              # values in deploy.sh — override with env or
              # ~/.config/kinesys/deploy.env (see configuration)
```

## configuration

every value that ties the service to one specific host, box, or
account is a user config var, not a hardcoded literal — so a fork
can point it at its own domain / box / thing. pattern
(wake-trigger): **env var > config file > default**, and every
default is the exact value that works today, so a fresh clone runs
with nothing set.

- server config file: `~/.config/kinesys/config.json` — keys
  `playground_origin`, `composer_base`, `service_base`. a bad or
  missing file just falls through to the default.
- deploy config file: `~/.config/kinesys/deploy.env` (or
  `$KINESYS_CONFIG`) — plain shell assignments
  (`KINESYS_BOX=ubuntu@1.2.3.4`, …).

| variable | default | what it does | read by |
|---|---|---|---|
| `KINESYS_PLAYGROUND_ORIGIN` | `https://kinesys.casuconsulto.click` | cors origin for the builder chat + the upload/render writes; the composer base derives from it | `server.py` |
| `KINESYS_COMPOSER_BASE` | `<playground origin>/playground` | "open in composer" link — job timeline + the upload page's post-upload redirect. set only when the composer lives somewhere other than the playground | `server.py` |
| `KINESYS_SERVICE_BASE` | `https://api.casuconsulto.click:8001` | public base this service tells clients about (song payload urls). must agree with `KINESYS_BASE` below | `server.py`, `deploy.sh` (smoke test) |
| `KINESYS_DATA_DIR` | `<repo>/data` | job dirs + transcription cache db | `server.py`, `worker.py`, `pipeline/` |
| `KINESYS_BASE` | `https://api.casuconsulto.click:8001` | service base as the align subscriber sees it. must agree with `KINESYS_SERVICE_BASE` | `pipeline/align_subscriber.py` |
| `KINESYS_ALIGN_STATE` | `<repo>/data/align-subscriber-state.json` | subscriber resume state | `pipeline/align_subscriber.py` |
| `WHISPERX_PY` | `/home/hatch/workspace/venvs/whisperx/bin/python` | python with whisperx for the align step | `pipeline/align_subscriber.py` |
| `ALIGN_SCRIPT` | `pipeline/align_whisperx.py` | align script the subscriber runs | `pipeline/align_subscriber.py` |
| `HARNESS_URL` | `http://127.0.0.1:18085` | inference harness — model negotiation for the builder | `pipeline/builder.py` |
| `GROQ_API_KEY` | *(none)* | groq key for fast transcription; without it the worker falls back to local faster-whisper. on the box it lives in `/home/ubuntu/kinesys/.env` (see `kinesys.service`) — never in the repo | `pipeline/groq_transcribe.py` |
| `GROQ_MODEL` | `whisper-large-v3-turbo` | groq transcription model | `pipeline/groq_transcribe.py` |
| `GROQ_MAX_AUDIO_BYTES` | 25 MiB | groq upload cap | `pipeline/groq_transcribe.py` |
| `KINESYS_BOX` | `ubuntu@54.204.96.124` | deploy target, user@host | `deploy.sh` |
| `KINESYS_SG_ID` | `sg-06f9d6775c316b7a8` | aws security group opened on port 8001 | `deploy.sh` |
| `KINESYS_SSH_KEY` | `/home/hatch/.ssh/bouncer-aws.pem` | ssh key for rsync/ssh to the box | `deploy.sh` |
| `KINESYS_AWSCLI` | `/home/hatch/workspace/venvs/awscli/bin/aws` | awscli for the security-group step | `deploy.sh` |
| `KINESYS_CONFIG` | `~/.config/kinesys/deploy.env` | deploy.sh config file path | `deploy.sh` |

`kinesys.service` needs no vars for this: it already sets
`KINESYS_DATA_DIR` and reads the optional `.env` file for
`GROQ_API_KEY`.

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
