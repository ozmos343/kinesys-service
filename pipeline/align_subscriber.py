"""WhisperX align subscriber for the kinesys service (Dec 7, 2026).

The VM runs ONLY the WhisperX model and returns finished aligned
word timings; the server does the rest (guard, merge, storage).
This subscriber is the VM side of that split: it opens a
persistent connection OUT to the box (SSE — the box cannot reach
the VM, the VM can reach the box), and on every
transcription-cached event it pulls the audio + original timings,
runs the align-only model, and POSTs the finished aligned
timings back. The box guards and stores them.

Flow per event, in order:
  1. GET /cache/aligned/{sha}/{prompt} — skip if already aligned
     (a replayed event after a crash must not re-align).
  2. GET /cache/timings/{sha}/{prompt} + GET /cache/audio/{sha}.
  3. Run pipeline/align_whisperx.py in the whisperx venv
     (subprocess, so a torch crash cannot take this process down).
  4. POST /cache/aligned/{sha}/{prompt} with the finished
     aligned timings. The box applies the >2s guard and stores.
  5. Advance last_event_id in the state file (atomic write).

Catch-up: on start and on every reconnect, GET /cache/unaligned
first and process each key — that covers rows that predate the
event log (backfilled rows) and events missed while down. Then
connect SSE with the saved last_event_id and replay from there.
The stream also reconnects at least every 10 minutes even when
healthy, so each reconnect re-runs catch-up and a failed first
catch-up cannot stall rows behind a stream that never drops.

A failed key is logged and its event id still advances: the row
stays unaligned, so the next catch-up retries it. Alignment never
blocks a job — the worker renders from the original timings
until an aligned row exists.

Runs as a systemd service (kinesys-align-subscriber.service) with
Restart=always. Stdlib only; no third-party imports. Logs to
stdout with timestamps (journald).
"""
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)

BASE = os.environ.get("KINESYS_BASE",
                      "https://api.casuconsulto.click:8001")
STATE_PATH = os.environ.get(
    "KINESYS_ALIGN_STATE",
    os.path.join(REPO, "data", "align-subscriber-state.json"))
WHISPERX_PY = os.environ.get(
    "WHISPERX_PY", "/home/hatch/workspace/venvs/whisperx/bin/python")
ALIGN_SCRIPT = os.environ.get(
    "ALIGN_SCRIPT", os.path.join(HERE, "align_whisperx.py"))
HTTP_TIMEOUT = 60
ALIGN_TIMEOUT = 1800  # 30 min; longest tracks align in ~3 min


def log(msg):
    """Print one timestamped, flushed log line (systemd journal)."""
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} "
          f"{msg}", flush=True)


def _connection(timeout):
    """One HTTP(S) connection to the box, via http.client.

    NOT urllib: urllib.request unconditionally overwrites the
    Connection header with "close" (urllib/request.py, do_open:
    headers["Connection"] = "close"), and the VM egress path
    truncates close-marked responses at ~1MB (measured Dec 7,
    2026: urllib failed 3/3 on a 6.4MB audio fetch, truncating
    at ~1MB; plain http.client with keep-alive got it whole;
    adding Connection: close to http.client reproduced the
    truncation). http.client sends no Connection header, so
    the connection stays keep-alive and large downloads
    complete."""
    scheme, host, port = _split_base()
    if scheme == "https":
        return http.client.HTTPSConnection(host, port, timeout=timeout)
    return http.client.HTTPConnection(host, port, timeout=timeout)


def _split_base():
    u = urllib.parse.urlsplit(BASE)
    return (u.scheme, u.hostname,
            u.port or (443 if u.scheme == "https" else 80))


def _http(method, path, body=None, timeout=HTTP_TIMEOUT, tries=4):
    """One API call. Returns (status, parsed_json_or_bytes).
    Retries transient transport failures (the VM egress drops
    connections mid-response: IncompleteRead, RemoteDisconnected)
    up to `tries` times. The retry sleeps spread over ~45s
    because the egress fails in bursts of tens of seconds — a
    2s retry spacing burns all attempts inside one bad window.
    502/503/504 from a loaded box are retried; other statuses
    are returned."""
    data = None
    headers = {"User-Agent": "kinesys-align-subscriber/0.6.0"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    last_exc = None
    for attempt in range(tries):
        conn = _connection(timeout)
        try:
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status in (502, 503, 504) and attempt + 1 < tries:
                last_exc = ConnectionError(
                    f"{method} {path}: HTTP {resp.status}")
                time.sleep((3, 10, 30)[attempt])
                continue
            ctype = resp.getheader("Content-Type", "")
            if "application/json" in ctype:
                return resp.status, json.loads(raw)
            return resp.status, raw
        except (OSError, http.client.HTTPException,
                TimeoutError) as exc:
            last_exc = exc
            if attempt + 1 < tries:
                time.sleep((3, 10, 30)[attempt])
        finally:
            conn.close()
    raise ConnectionError(f"{method} {path}: {last_exc}")


def load_state():
    """Last processed SSE event id from the state file, or 0.

    A missing/corrupt state file means replay from the start: catch-up
    plus the already-aligned check make replay idempotent, so losing
    state costs work, never correctness.
    """
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            st = json.load(f)
        return int(st.get("last_event_id", 0))
    except (OSError, ValueError, TypeError):
        return 0


def save_state(last_event_id):
    """Persist the last processed event id atomically (tmp + replace),
    so a crash mid-write cannot leave a truncated state file.
    """
    os.makedirs(os.path.dirname(os.path.abspath(STATE_PATH)),
                exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"last_event_id": last_event_id}, f)
    os.replace(tmp, STATE_PATH)


def process_key(audio_sha, prompt_sha):
    """Align one cache key. Returns a short outcome string."""
    try:
        status, _ = _http(
            "GET", f"/cache/aligned/{audio_sha}/{prompt_sha}")
    except ConnectionError as exc:
        return f"aligned-check failed: {exc}"
    if status == 200:
        return "already aligned, skipped"
    if status != 404:
        return f"aligned-check HTTP {status}"
    try:
        status, original = _http(
            "GET", f"/cache/timings/{audio_sha}/{prompt_sha}")
        if status != 200:
            return f"timings fetch HTTP {status}"
        status, audio = _http("GET", f"/cache/audio/{audio_sha}")
        if status != 200:
            return f"audio fetch HTTP {status}"
    except ConnectionError as exc:
        return f"fetch failed: {exc}"
    tmp = tempfile.mkdtemp(prefix="kinesys-align-sub-")
    try:
        audio_path = os.path.join(tmp, "audio")
        with open(audio_path, "wb") as f:
            f.write(audio)
        words_path = os.path.join(tmp, "words.json")
        with open(words_path, "w") as f:
            json.dump(original, f)
        out_path = os.path.join(tmp, "aligned.json")
        t0 = time.time()
        r = subprocess.run(
            [WHISPERX_PY, ALIGN_SCRIPT, "--audio", audio_path,
             "--words", words_path, "--out", out_path],
            capture_output=True, text=True, timeout=ALIGN_TIMEOUT)
        if r.returncode != 0:
            tail = (r.stderr or r.stdout or "")[-500:]
            return f"align failed (exit {r.returncode}): {tail}"
        with open(out_path, encoding="utf-8") as f:
            aligned = json.load(f)
        log(f"align done {audio_sha[:12]}... "
            f"{len(aligned.get('words', []))} words in "
            f"{time.time() - t0:.1f}s")
    except subprocess.TimeoutExpired:
        return "align timed out"
    except (OSError, ValueError) as exc:
        return f"align step failed: {exc}"
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    try:
        status, resp = _http(
            "POST", f"/cache/aligned/{audio_sha}/{prompt_sha}", {
                "aligned": aligned,
                "aligned_from": "whisperx-align-only",
                "align_model": aligned.get("align_model", ""),
                "align_runtime_s": aligned.get("align_runtime_s")},
            timeout=HTTP_TIMEOUT)
    except ConnectionError as exc:
        return f"aligned POST failed: {exc}"
    if status != 200:
        detail = resp if isinstance(resp, (str, bytes)) else resp
        return f"aligned POST HTTP {status}: {str(detail)[:300]}"
    return (f"aligned stored, guarded_words="
            f"{resp.get('guarded_words')}, dropped_words="
            f"{resp.get('dropped_words', 0)}")


def catch_up():
    """Process every unaligned key. Returns how many were
    attempted."""
    try:
        status, body = _http("GET", "/cache/unaligned")
    except ConnectionError as exc:
        log(f"catch-up failed: {exc}")
        return 0
    if status != 200:
        log(f"catch-up HTTP {status}")
        return 0
    n = 0
    for key in body.get("unaligned", []):
        n += 1
        log(f"catch-up {key['audio_sha256'][:12]}... "
            f"({key.get('duration')}s)")
        try:
            out = process_key(key["audio_sha256"],
                              key["prompt_sha256"])
        except Exception as exc:  # one bad key must not stall the queue
            out = f"key failed: {exc!r}"
        log(f"  -> {out}")
    return n


def stream_events(last_event_id, deadline=None):
    """Connect to /events and yield (event_id, type, payload)
    dicts until the stream ends, errors, or `deadline` (epoch
    seconds) passes. A deadline bounds any stall: the caller
    re-runs catch-up and reconnects, so a failed first catch-up
    (e.g. a flaky egress) cannot leave rows unaligned forever
    behind a stream that never drops. Raises ConnectionError on
    transport failure or deadline."""
    path = f"/events?last_event_id={last_event_id}"
    conn = _connection(HTTP_TIMEOUT)
    try:
        conn.request("GET", path, headers={
            "Accept": "text/event-stream",
            "User-Agent": "kinesys-align-subscriber/0.6.0"})
        resp = conn.getresponse()
    except (OSError, http.client.HTTPException,
            TimeoutError) as exc:
        conn.close()
        raise ConnectionError(f"events connect: {exc}")
    if resp.status != 200:
        try:
            resp.read()
        except Exception:
            pass
        conn.close()
        raise ConnectionError(f"events HTTP {resp.status}")
    event_id = None
    event_type = None
    data_lines = []
    try:
        while True:
            if deadline is not None and time.time() >= deadline:
                raise ConnectionError(
                    "stream deadline reached, reconnecting")
            try:
                line = resp.readline()
            except (TimeoutError, ConnectionError,
                    http.client.HTTPException) as exc:
                raise ConnectionError(f"events read: {exc}")
            if not line:
                break  # stream ended
            text = line.decode("utf-8", "replace").rstrip("\n")
            if not text:
                if data_lines:
                    try:
                        payload = json.loads("\n".join(data_lines))
                    except ValueError:
                        payload = {}
                    yield (event_id, event_type, payload)
                    event_id = None
                    event_type = None
                    data_lines = []
                continue
            if text.startswith(":"):
                continue  # heartbeat comment
            if text.startswith("id:"):
                try:
                    event_id = int(text[3:].strip())
                except ValueError:
                    pass
            elif text.startswith("event:"):
                event_type = text[6:].strip()
            elif text.startswith("data:"):
                data_lines.append(text[5:].lstrip())
    finally:
        try:
            resp.close()
        except Exception:
            pass
        conn.close()


def main():
    """Subscriber entry point: catch up, then stream SSE forever.

    Reconnects at least every 10 minutes even on a healthy stream so
    each reconnect re-runs catch-up — nothing can stall behind a stream
    that never drops. Failures back off and retry; this process is
    meant to run unattended under systemd on the VM.
    """
    log(f"align subscriber starting, base={BASE}")
    last_event_id = load_state()
    log(f"state: last_event_id={last_event_id}")
    backoff = 1
    while True:
        try:
            catch_up()
            log(f"connecting to SSE (last_event_id={last_event_id})")
            # Reconnect at least every 10 minutes even when the
            # stream is healthy: each reconnect re-runs catch-up,
            # so nothing can stall behind a stream that never
            # drops (and a failed first catch-up gets retried).
            deadline = time.time() + 600
            for event_id, event_type, payload in stream_events(
                    last_event_id, deadline=deadline):
                if event_type != "transcription-cached":
                    continue
                audio_sha = payload.get("audio_sha256")
                prompt_sha = payload.get("prompt_sha256")
                if not audio_sha or not prompt_sha:
                    continue
                log(f"event {event_id} transcription-cached "
                    f"{audio_sha[:12]}... "
                    f"({payload.get('words')} words, "
                    f"{payload.get('source')})")
                out = process_key(audio_sha, prompt_sha)
                log(f"  -> {out}")
                if event_id is not None:
                    last_event_id = event_id
                    save_state(last_event_id)
            log("SSE stream ended, reconnecting")
        except ConnectionError as exc:
            log(f"stream error: {exc}")
        except Exception as exc:  # noqa: BLE001 — never die silently
            log(f"unexpected error: {exc!r}")
        time.sleep(backoff)
        backoff = min(backoff * 2, 30)


if __name__ == "__main__":
    main()
