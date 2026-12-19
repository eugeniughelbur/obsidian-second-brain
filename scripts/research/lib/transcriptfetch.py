# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""TranscriptFetch fallback for /youtube and /obsidian-ingest (#491). Paid; runs only with
TRANSCRIPTFETCH_API_KEY.

Captions only unless TRANSCRIPTFETCH_TRANSCRIBE_AUDIO=1, so nobody pays for audio by surprise.
Instagram videos have no caption track, so their transcript needs that setting.

CLI for /obsidian-ingest: python -m scripts.research.lib.transcriptfetch "<url>" prints JSON or
exits 1.
"""

from __future__ import annotations

import functools
import json
import re
import sys
import time
from typing import Any

from . import config, http, usage

ORIGIN = "https://transcriptfetch.com"
ENDPOINT = f"{ORIGIN}/api/v2/transcripts/video"
JOB_PATH = "/api/v2/transcripts/jobs/"
# The API holds an audio transcription open for up to 45 s before it answers 202 with a job.
AUDIO_TIMEOUT = 60
JOB_WAIT_SECONDS = 180
JOB_POLL_SECONDS = 10
AUDIO_RATE = "1 credit per started 5 minutes of audio"

_YOUTUBE = re.compile(r"(?:youtube\.com|youtu\.be)/")
_TIKTOK = re.compile(r"tiktok\.com/@[^/]+/video/\d+")
_INSTAGRAM = re.compile(r"(?:^|[/.])instagram\.com/(?:[^/?#]+/)?(?:reels?|p|tv)/[\w-]+")

_batch: list[str] | None = None


def is_enabled() -> bool:
    return bool(config.TRANSCRIPTFETCH_API_KEY())


def transcribes_audio() -> bool:
    return config.TRANSCRIPTFETCH_TRANSCRIBE_AUDIO().strip() == "1"


def _session():
    return http.get_session(retries=0)


def _logged(command: str):
    """Log one usage entry per top-level call that sent a request."""

    def wrap(fn):
        @functools.wraps(fn)
        def run(*args, **kwargs):
            global _batch
            if _batch is not None:
                return fn(*args, **kwargs)
            _batch = []
            try:
                found = fn(*args, **kwargs)
            finally:
                sent, _batch = len(_batch), None
            if sent:
                usage.log_call(command, "transcriptfetch", 0, 0, 0.0, extra={
                    "provider": "transcriptfetch", "requests": sent,
                    "items_returned": int(bool(found)),
                    "mode": "auto" if transcribes_audio() else "captions"})
            return found

        return run

    return wrap


def _headers(key: str) -> dict[str, str]:
    # The session User-Agent carries RESEARCH_CONTACT_EMAIL; TranscriptFetch gets the bare name.
    return {"Authorization": f"Bearer {key}", "User-Agent": http.USER_AGENT_BASE}


def _send(method: str, url: str, key: str, **kwargs) -> tuple[int, dict[str, Any]]:
    """One request. (0, {}) on any network or decoding failure; never raises."""
    if _batch is not None:
        _batch.append(url)
    try:
        resp = _session().request(method, url, headers=_headers(key), **kwargs)
        body = resp.json()
    except Exception:
        return 0, {}
    return resp.status_code, body if isinstance(body, dict) else {}


def _error_code(body: dict[str, Any]) -> str | None:
    error = body.get("error")
    return error.get("code") if isinstance(error, dict) else None


def _wait_for_job(poll_url: object, key: str) -> dict[str, Any] | None:
    """Poll a transcription job on the API's own origin, for at most JOB_WAIT_SECONDS."""
    if not isinstance(poll_url, str) or not poll_url.startswith(JOB_PATH):
        return None
    deadline = time.monotonic() + JOB_WAIT_SECONDS
    while time.monotonic() < deadline:
        time.sleep(JOB_POLL_SECONDS)
        status, body = _send("GET", f"{ORIGIN}{poll_url}", key, timeout=http.DEFAULT_TIMEOUT)
        if status != 200 or body.get("status") == "failed":
            return None
        if body.get("status") == "completed":
            data = body.get("data")
            return data if isinstance(data, dict) else None
    print("[TranscriptFetch: the transcription is still running. Run the command again in a few "
          "minutes; the finished transcript is kept and is not charged twice.]", file=sys.stderr)
    return None


def _fetch(video: str, language: str | None = None) -> tuple[dict[str, Any] | None,
                                                            dict[str, Any]]:
    """(data, error body). data is None when the request gave no transcript."""
    key = config.TRANSCRIPTFETCH_API_KEY()
    if not key:
        return None, {}
    audio = transcribes_audio()
    payload: dict[str, Any] = {"video": video, "mode": "auto" if audio else "captions"}
    if language:
        payload["language"] = language
    status, body = _send("POST", ENDPOINT, key, json=payload,
                         timeout=AUDIO_TIMEOUT if audio else http.DEFAULT_TIMEOUT)
    if status == 200 and body.get("ok") and isinstance(body.get("data"), dict):
        return body["data"], {}
    if status == 202 and audio:
        return _wait_for_job(body.get("poll_url"), key), {}
    if _error_code(body) == "no_captions" and not audio:
        print("[TranscriptFetch: this video has no caption track. Set "
              f"TRANSCRIPTFETCH_TRANSCRIBE_AUDIO=1 to transcribe its audio ({AUDIO_RATE}).]",
              file=sys.stderr)
    return None, body


def _matches(code: str, wanted: str) -> bool:
    code, wanted = code.lower(), wanted.lower()
    return code == wanted or code.startswith(f"{wanted}-")


def _youtube_data(video_id: str) -> dict[str, Any] | None:
    """Follow TRANSCRIPT_LANGUAGES like the free path, then take the spoken language.

    A missing language is a free 422 that lists the tracks the video has, so this sends at most
    two requests.
    """
    from .youtube import _transcript_languages

    url = f"https://www.youtube.com/watch?v={video_id}"
    preferred, *others = _transcript_languages() or ["en"]
    data, error_body = _fetch(url, preferred)
    if data or _error_code(error_body) != "language_unavailable":
        return data
    details = (error_body.get("error") or {}).get("details") or {}
    # Each track is {"code": "de", "name": "German", "auto": false}.
    available = [a.get("code") if isinstance(a, dict) else a
                 for a in details.get("available") or []]
    available = [a for a in available if isinstance(a, str)]
    nxt = next((lang for lang in others if any(_matches(a, lang) for a in available)), None)
    return _fetch(url, nxt)[0]


def _clean(text: object) -> str | None:
    if not isinstance(text, str):
        return None
    return " ".join(text.split()) or None


@_logged("youtube")
def youtube_transcript(video_id: str) -> str | None:
    if not is_enabled():
        return None
    return _clean((_youtube_data(video_id) or {}).get("text"))


def _shape(url: str, platform: str, data: dict[str, Any] | None) -> dict[str, Any] | None:
    transcript = _clean((data or {}).get("text"))
    if not transcript:
        return None
    return {
        "url": url,
        "source": "transcriptfetch",
        "platform": platform,
        "title": data.get("title"),
        "author": data.get("channel"),
        "duration_seconds": data.get("duration"),
        "language": data.get("language"),
        "transcript_from": data.get("source"),
        "transcript": transcript,
    }


@_logged("obsidian-ingest")
def capture(url: str) -> dict[str, Any] | None:
    if not is_enabled():
        return None
    if _YOUTUBE.search(url):
        from .youtube import parse_video_id

        try:
            video_id = parse_video_id(url)
        except ValueError:
            return None
        return _shape(url, "youtube", _youtube_data(video_id))
    # Instagram and TikTok answer in the spoken language; Instagram refuses a language field.
    for pattern, platform in ((_INSTAGRAM, "instagram"), (_TIKTOK, "tiktok")):
        if pattern.search(url):
            return _shape(url, platform, _fetch(url)[0])
    return None


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("Usage: python -m scripts.research.lib.transcriptfetch <url>", file=sys.stderr)
        return 2
    found = capture(argv[1].strip())
    if not found:
        print("[TranscriptFetch: no capture (TRANSCRIPTFETCH_API_KEY unset, unsupported URL, no "
              "transcript, or the request failed)]", file=sys.stderr)
        return 1
    print(json.dumps(found, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
