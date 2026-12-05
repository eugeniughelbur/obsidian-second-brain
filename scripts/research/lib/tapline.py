# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Tapline fallback for /youtube and /obsidian-ingest (#444). Paid; runs only with TAPLINE_API_KEY.

CLI for /obsidian-ingest: python -m scripts.research.lib.tapline "<url>" prints JSON or exits 1.
"""

from __future__ import annotations

import functools
import json
import re
import sys
from datetime import datetime, timezone
from typing import Any

from . import config, http, usage

API_BASE = "https://api.tapline.sh"

_YOUTUBE = re.compile(r"(?:youtube\.com|youtu\.be)/")
_TIKTOK = re.compile(r"tiktok\.com/@[^/]+/video/\d+")
_FACEBOOK = re.compile(r"(?:^|[/.])facebook\.com/")
_X_POST = re.compile(r"(?:^|[/.])(?:x|twitter)\.com/(?:[^/]+|i(?:/web)?)/status/\d+")

_batch: list[str] | None = None


def is_enabled() -> bool:
    return bool(config.TAPLINE_API_KEY())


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
                returned = len(found) if isinstance(found, list) else int(bool(found))
                usage.log_call(command, "tapline", 0, 0, 0.0, extra={
                    "provider": "tapline", "requests": sent, "items_returned": returned})
            return found

        return run

    return wrap


def _get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
    key = config.TAPLINE_API_KEY()
    if not key:
        return None
    if _batch is not None:
        _batch.append(path)
    try:
        resp = _session().get(
            f"{API_BASE}{path}",
            params=params,
            # The session User-Agent carries RESEARCH_CONTACT_EMAIL; Tapline gets the bare name.
            headers={"X-API-Key": key, "User-Agent": http.USER_AGENT_BASE},
            timeout=http.DEFAULT_TIMEOUT,
        )
        if resp.status_code != 200:
            return None
        body = resp.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


@_logged("youtube")
def youtube_transcript(video_id: str) -> str | None:
    from .youtube import _transcript_languages

    preferred, *fallback = _transcript_languages() or ["en"]
    body = _get(f"/v1/youtube/videos/{video_id}/subtitles", {
        "subtitle_format": "txt",
        "language": preferred,
        "fallback_languages": [*fallback, "*"],
    })
    text = (body or {}).get("transcript")
    if not isinstance(text, str):
        return None
    return " ".join(line.strip() for line in text.splitlines() if line.strip()) or None


@functools.lru_cache(maxsize=8)
def _youtube_comments_body(video_id: str) -> dict[str, Any] | None:
    return _get(f"/v1/youtube/videos/{video_id}/comments")


def _vtt_text(vtt: object) -> str | None:
    if not isinstance(vtt, str):
        return None
    lines = [line.strip() for line in vtt.splitlines()]
    kept = [line for line in lines
            if line and line != "WEBVTT" and "-->" not in line and not line.isdigit()]
    return " ".join(kept) or None


def _expand_links(text: str, entities: object) -> str:
    links = entities.get("urls") if isinstance(entities, dict) else None
    for link in links or []:
        if isinstance(link, dict) and link.get("url") and link.get("expanded_url"):
            text = text.replace(link["url"], link["expanded_url"])
    return text


def _iso_datetime(timestamp: object) -> str | None:
    if not isinstance(timestamp, int):
        return None
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_duration(seconds: object) -> str | None:
    if not isinstance(seconds, int) or seconds < 0:
        return None
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    parts = (f"{hours}H" if hours else "") + (f"{minutes}M" if minutes else "")
    return f"PT{parts}{secs}S" if secs or not parts else f"PT{parts}"


@_logged("youtube")
def youtube_metadata(video_id: str) -> dict[str, Any] | None:
    body = _get(f"/v1/youtube/videos/{video_id}/metadata")
    if not body or not body.get("title"):
        return None
    return {
        "title": body.get("title"),
        "channel": body.get("channel"),
        "channel_id": body.get("channel_id"),
        "published_at": _iso_datetime(body.get("timestamp")),
        "description": (body.get("description") or "")[:500],
        "tags": body.get("tags") or [],
        "duration": _iso_duration(body.get("duration")),
        "view_count": body.get("view_count"),
        "like_count": body.get("like_count"),
        "comment_count": (_youtube_comments_body(video_id) or {}).get("total_count"),
    }


@_logged("youtube")
def youtube_comments(video_id: str, max_results: int = 20) -> list[dict[str, Any]]:
    body = _youtube_comments_body(video_id)
    comments = []
    for thread in (body or {}).get("threads") or []:
        top = (thread or {}).get("comment") or {}
        if top.get("text"):
            comments.append({
                "author": top.get("author"),
                "text": top.get("text"),
                "like_count": top.get("like_count") or 0,
            })
    return comments[:max_results]


def _tiktok_post(url: str) -> dict[str, Any] | None:
    body = _get("/v1/tiktok/video", {"url": url, "get_transcript": "true"}) or {}
    video = body.get("video")
    if not video or not video.get("description"):
        return None
    author = video.get("author") or {}
    return {
        "platform": "tiktok",
        "author": author.get("unique_id") if isinstance(author, dict) else None,
        "published_at": video.get("create_time_utc"),
        "text": video.get("description"),
        "transcript": _vtt_text(body.get("transcript")),
    }


def _facebook_post(url: str) -> dict[str, Any] | None:
    story_id = ((_get("/v1/facebook/resolve", {"url": url}) or {}).get("ids") or {}).get("story_id")
    if not story_id:
        return None
    post = (_get(f"/v1/facebook/posts/{story_id}") or {}).get("post")
    if not post or not post.get("text"):
        return None
    author = post.get("author") or {}
    return {
        "platform": "facebook",
        "author": author.get("name") if isinstance(author, dict) else None,
        "published_at": post.get("created_at"),
        "text": post.get("text"),
    }


def _x_post(url: str) -> dict[str, Any] | None:
    tweet = _get("/v1/twitter/tweet", {"url": url})
    if not tweet or not tweet.get("text"):
        return None
    author = tweet.get("author") or {}
    article = tweet.get("article") or {}
    return {
        "platform": "x",
        "author": author.get("handle") if isinstance(author, dict) else None,
        "published_at": tweet.get("created_at"),
        "text": _expand_links(tweet["text"], tweet.get("entities")),
        "article_title": article.get("title") if isinstance(article, dict) else None,
        "article_text": article.get("text") if isinstance(article, dict) else None,
    }


def _youtube_capture(url: str) -> dict[str, Any] | None:
    from .youtube import parse_video_id

    try:
        video_id = parse_video_id(url)
    except ValueError:
        return None
    transcript = youtube_transcript(video_id)
    metadata = youtube_metadata(video_id)
    if not transcript and not metadata:
        return None
    return {"platform": "youtube", "video_id": video_id, "metadata": metadata,
            "transcript": transcript}


@_logged("obsidian-ingest")
def capture(url: str) -> dict[str, Any] | None:
    if not is_enabled():
        return None
    for pattern, fetch in ((_YOUTUBE, _youtube_capture), (_TIKTOK, _tiktok_post),
                           (_X_POST, _x_post), (_FACEBOOK, _facebook_post)):
        if pattern.search(url):
            found = fetch(url)
            return {"url": url, "source": "tapline", **found} if found else None
    return None


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("Usage: python -m scripts.research.lib.tapline <url>", file=sys.stderr)
        return 2
    found = capture(argv[1].strip())
    if not found:
        print("[Tapline: no capture (TAPLINE_API_KEY unset, unsupported URL, or the "
              "request failed)]", file=sys.stderr)
        return 1
    print(json.dumps(found, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
