"""Groq speech-to-text for the kinesys service (Dec 7, 2026).

Transcription chain, in order: cache -> Groq -> local faster-whisper.
Groq is the fast path: whisper-large-v3-turbo behind an
OpenAI-compatible endpoint, word + segment timestamps, ~seconds per
track instead of ~200s of box CPU. Local faster-whisper stays the
fallback: on ANY Groq failure the job transcribes locally, never
fails because Groq failed.

Key: GROQ_API_KEY in the service environment (systemd
EnvironmentFile /home/ubuntu/kinesys/.env, chmod 600 — the key is
never in the repo, never in logs, never in memory). The key lives in
Muse's stored custom.groq connection on the VM; the box cannot reach
the vault, so the service reads its own env. No key set means Groq
is skipped silently and the job transcribes locally.

THE PROMPT IS NOT SENT — measured Dec 7, 2026 on dj-guest, same
audio, same code path: whisper-large-v3-turbo WITH the lyric-sheet
prompt hallucinates (alignment 57 matched / 11 partial / 7 interp,
words crammed into 0.4s spans, text like "The movie was the same");
WITHOUT the prompt it transcribes correctly (74 matched / 1 interp
— identical to local faster-whisper small). whisper-large-v3 with
the prompt is worse still (52 / 4 / 19). So this module never sends
a prompt, even though the API accepts one. The cache key still
hashes the full lyric prompt (prompt_sha256) — the key's job is
identity, and the Groq result is a deterministic function of
(audio, lyrics) either way.

Gotcha, found the hard way (connector doc): Groq sits behind
Cloudflare bot management — a request with urllib's default
user-agent gets a 403 (error code 1010). Every request here carries
a browser user-agent, copied from the connector helper.

Limits: Groq free tier caps uploads at 25 MB (dev tier 100 MB).
Audio over the cap skips Groq and transcribes locally — the cap is
GROQ_MAX_AUDIO_BYTES, default 25 MB. Model is GROQ_MODEL, default
whisper-large-v3-turbo ($0.04/audio-hour); whisper-large-v3
($0.111/hr) is the accuracy option.

Response mapping: Groq returns verbose_json {text, duration,
language, segments[], words[]}. This module maps it to the exact
words.json shape transcribe_upload.py produces (same top-level keys,
same segment/word key sets) so the rest of the pipeline — align,
render, cache — cannot tell the two apart. Two honest differences:
Groq words carry no probability (prob is None — nothing downstream
reads it) and Groq's language comes back as a full name
("english"), normalised here to the ISO code ("en").
"""
import json
import os
import time
import urllib.error
import urllib.request

GROQ_URL = ("https://api.groq.com/openai/v1/audio/transcriptions")
DEFAULT_MODEL = "whisper-large-v3-turbo"
DEFAULT_MAX_AUDIO_BYTES = 25 * 1024 * 1024  # Groq free-tier cap
DEFAULT_TIMEOUT_S = 120
# Cloudflare bot management rejects urllib's default user-agent
# (403, error code 1010). Send a browser user-agent, as the
# connector helper does.
USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

_LANG_MAP = {
    "english": "en", "spanish": "es", "french": "fr", "german": "de",
    "italian": "it", "portuguese": "pt", "dutch": "nl", "russian": "ru",
    "japanese": "ja", "chinese": "zh", "korean": "ko", "arabic": "ar",
    "hindi": "hi", "turkish": "tr", "polish": "pl", "swedish": "sv",
}


class GroqError(Exception):
    """Anything that makes the Groq path unusable for this job."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        """Refuse redirects: the API key must never follow a redirect to
        an unverified endpoint.
        """
        raise GroqError("redirect refused, verify the endpoint")


def groq_api_key():
    """The key from the service environment, or None if not set.
    The key value is never logged."""
    key = os.environ.get("GROQ_API_KEY")
    return key if key else None


def groq_model():
    """Transcription model name (GROQ_MODEL env, else the default)."""
    return os.environ.get("GROQ_MODEL") or DEFAULT_MODEL


def groq_max_audio_bytes():
    """Upload size cap for the Groq path (GROQ_MAX_AUDIO_BYTES env);
    a malformed env value falls back to the default rather than
    failing transcription.
    """
    try:
        return int(os.environ.get("GROQ_MAX_AUDIO_BYTES")
                   or DEFAULT_MAX_AUDIO_BYTES)
    except ValueError:
        return DEFAULT_MAX_AUDIO_BYTES


def _normalise_language(value):
    """Groq returns a full language name ("english"); the pipeline
    stores the ISO code ("en")."""
    if not value:
        return "en"
    v = str(value).strip().lower()
    if len(v) == 2:
        return v
    return _LANG_MAP.get(v, v)


def map_groq_response(result, *, model, prompt_chars, runtime_s):
    """Map a Groq verbose_json response to the words.json shape
    transcribe_upload.py produces. Raises GroqError when the
    response is missing the pieces the pipeline needs."""
    if not isinstance(result, dict):
        raise GroqError("groq response is not a JSON object")
    raw_words = result.get("words")
    if not isinstance(raw_words, list) or not raw_words:
        raise GroqError("groq response has no words list")
    words = []
    for w in raw_words:
        try:
            words.append({
                "word": w["word"],
                "start": float(w["start"]),
                "end": float(w["end"]),
                # Groq words carry no probability; nothing
                # downstream reads prob, so None is honest.
                "prob": None,
            })
        except (KeyError, TypeError, ValueError):
            raise GroqError("groq word entry missing word/start/end")
    segments = []
    for s in result.get("segments") or []:
        try:
            segments.append({
                "start": float(s["start"]),
                "end": float(s["end"]),
                "text": s.get("text", ""),
            })
        except (KeyError, TypeError, ValueError):
            raise GroqError("groq segment entry missing start/end")
    duration = result.get("duration")
    if duration is None:
        duration = words[-1]["end"] if words else 0.0
    return {
        "model": model,
        "compute_type": "groq-api",
        "duration": float(duration),
        "language": _normalise_language(result.get("language")),
        "has_lyrics": True,
        "initial_prompt_chars": prompt_chars,
        "transcribe_runtime_s": round(float(runtime_s), 1),
        "segments": segments,
        "words": words,
    }


def _multipart_body(audio_bytes, filename, fields):
    """Build a multipart/form-data body. Field order mirrors the
    connector helper (model, response_format,
    timestamp_granularities, prompt, language, then the file)."""
    boundary = "----groq-boundary-7d3f9a1c"
    body = bytearray()
    for name, value in fields:
        body += f"--{boundary}\r\n".encode()
        body += (f'Content-Disposition: form-data; '
                 f'name="{name}"\r\n\r\n').encode()
        body += f"{value}\r\n".encode()
    body += f"--{boundary}\r\n".encode()
    body += (f'Content-Disposition: form-data; name="file"; '
             f'filename="{filename}"\r\n').encode()
    body += b"Content-Type: audio/mpeg\r\n\r\n"
    body += audio_bytes
    body += f"\r\n--{boundary}--\r\n".encode()
    return bytes(body), boundary


def transcribe_via_groq(audio_path, *, api_key=None, model=None,
                        timeout=DEFAULT_TIMEOUT_S):
    """Transcribe one audio file through Groq and return the
    words.json-shaped dict. Raises GroqError on any failure — the
    caller falls back to local transcribe. The key never appears in
    an error message or a log. No prompt is sent (see the module
    docstring: the lyric prompt makes Groq hallucinate)."""
    key = api_key or groq_api_key()
    if not key:
        raise GroqError("GROQ_API_KEY is not set")
    model = model or groq_model()
    try:
        size = os.path.getsize(audio_path)
    except OSError as exc:
        raise GroqError(f"cannot read audio: {exc}")
    if size > groq_max_audio_bytes():
        raise GroqError(
            f"audio is {size} bytes, over the groq cap "
            f"({groq_max_audio_bytes()} bytes)")
    with open(audio_path, "rb") as f:
        audio_bytes = f.read()
    fields = [
        ("model", model),
        ("response_format", "verbose_json"),
        ("timestamp_granularities[]", "word"),
        ("timestamp_granularities[]", "segment"),
        # No prompt: the lyric prompt makes Groq hallucinate
        # (see module docstring). Language is fixed to English —
        # the pipeline is English-only, same as the local path.
        ("language", "en"),
    ]
    body, boundary = _multipart_body(
        audio_bytes, os.path.basename(audio_path), fields)
    request = urllib.request.Request(
        GROQ_URL, data=body, method="POST",
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Authorization": f"Bearer {key}",
            "User-Agent": USER_AGENT,
        })
    t0 = time.time()
    try:
        with urllib.request.build_opener(_NoRedirect()).open(
                request, timeout=timeout) as response:
            raw = response.read()
    except GroqError:
        raise
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            payload = json.loads(exc.read()[:2000])
            detail = str(payload.get("error", {}).get("message", "")
                         or payload.get("error", ""))[:300]
        except Exception:  # noqa: BLE001 — error body is best-effort
            pass
        raise GroqError(f"groq HTTP {exc.code}"
                        + (f": {detail}" if detail else ""))
    except urllib.error.URLError as exc:
        raise GroqError(f"groq request failed: {exc.reason}")
    except TimeoutError:
        raise GroqError("groq request timed out")
    runtime_s = time.time() - t0
    try:
        result = json.loads(raw)
    except ValueError:
        raise GroqError("groq response is not valid JSON")
    return map_groq_response(result, model=model,
                             prompt_chars=0,
                             runtime_s=runtime_s)
