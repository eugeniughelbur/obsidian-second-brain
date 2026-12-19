"""TranscriptFetch fallback (#491): off without a key, captions only unless audio is opted in.

Every request goes to a fake transport, so CI never calls TranscriptFetch.
"""

from __future__ import annotations

import json

import pytest
import requests

from scripts.research.lib import http, source_config

_VIDEO_URL = "https://www.youtube.com/watch?v=vid12345678"
_ENDPOINT = "https://transcriptfetch.com/api/v2/transcripts/video"
_REEL = "https://www.instagram.com/reel/DbSfnc9TZ7q/"


def _ok(text="hello there", **data):
    return 200, {"ok": True, "data": {"text": text, "title": "Talk", "channel": "Chan",
                                      "duration": 35.2, "language": "en", "source": "captions",
                                      **data}}


def _err(status, code, **extra):
    return status, {"ok": False, "error": {"code": code, "message": code, **extra}}


class _Wire(requests.adapters.BaseAdapter):
    """Fake transcriptfetch.com: answers in order; records each request."""

    def __init__(self, answers=None, raise_exc=None):
        super().__init__()
        self.answers = list(answers or [])
        self.raise_exc = raise_exc
        self.sent = []

    def send(self, request, **kwargs):
        self.sent.append((request, kwargs))
        if self.raise_exc:
            raise self.raise_exc
        status, body = self.answers.pop(0) if self.answers else (404, {"ok": False})
        resp = requests.Response()
        resp.status_code = status
        resp._content = json.dumps(body).encode()
        resp.headers["Content-Type"] = "application/json"
        resp.url = request.url
        resp.request = request
        return resp

    def close(self):
        pass

    def bodies(self):
        return [json.loads(req.body) if req.body else None for req, _ in self.sent]


def _tf(monkeypatch, tmp_path, wire, key="tf-test-key", audio=False, email=None, langs=None):
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    from scripts.research.lib import transcriptfetch

    if key:
        monkeypatch.setenv("TRANSCRIPTFETCH_API_KEY", key)
    if audio:
        monkeypatch.setenv("TRANSCRIPTFETCH_TRANSCRIBE_AUDIO", "1")
    if email:
        monkeypatch.setenv("RESEARCH_CONTACT_EMAIL", email)
    else:
        monkeypatch.delenv("RESEARCH_CONTACT_EMAIL", raising=False)
    if langs:
        monkeypatch.setenv("TRANSCRIPT_LANGUAGES", langs)
    else:
        monkeypatch.delenv("TRANSCRIPT_LANGUAGES", raising=False)
    monkeypatch.setattr(source_config, "_CACHE", None)

    def session():
        sess = http.get_session(retries=0)
        sess.mount("https://", wire)
        return sess

    monkeypatch.setattr(transcriptfetch, "_session", session)
    monkeypatch.setattr(transcriptfetch.time, "sleep", lambda seconds: None)
    return transcriptfetch


def test_without_key_sends_nothing(monkeypatch, tmp_path):
    wire = _Wire([_ok()])
    tf = _tf(monkeypatch, tmp_path, wire, key=None)

    assert tf.youtube_transcript("vid12345678") is None
    assert tf.capture(_REEL) is None
    assert tf.main(["transcriptfetch", _REEL]) == 1
    assert wire.sent == []


def test_captions_request_names_the_toolkit_only(monkeypatch, tmp_path):
    """Captions mode, the preferred language, a bearer key and the bare User-Agent."""
    wire = _Wire([_ok("hi  everyone\nso recently ")])
    tf = _tf(monkeypatch, tmp_path, wire, email="me@x.io")

    assert tf.youtube_transcript("vid12345678") == "hi everyone so recently"
    request, kwargs = wire.sent[0]
    assert request.method == "POST"
    assert request.url == _ENDPOINT
    assert json.loads(request.body) == {"video": _VIDEO_URL, "mode": "captions", "language": "en"}
    assert request.headers["Authorization"] == "Bearer tf-test-key"
    assert request.headers["User-Agent"] == http.USER_AGENT_BASE
    assert kwargs["timeout"] == http.DEFAULT_TIMEOUT
    assert "utm_" not in request.url


def test_audio_only_when_opted_in(monkeypatch, tmp_path):
    wire = _Wire([_ok(source="audio")])
    tf = _tf(monkeypatch, tmp_path, wire, audio=True)

    assert tf.youtube_transcript("vid12345678") == "hello there"
    request, kwargs = wire.sent[0]
    assert json.loads(request.body)["mode"] == "auto"
    assert kwargs["timeout"] == tf.AUDIO_TIMEOUT


@pytest.mark.parametrize("setting", ["", "0", "true", "yes"])
def test_anything_but_1_keeps_captions_only(monkeypatch, tmp_path, setting):
    wire = _Wire([_ok()])
    tf = _tf(monkeypatch, tmp_path, wire)
    monkeypatch.setenv("TRANSCRIPTFETCH_TRANSCRIBE_AUDIO", setting)

    tf.youtube_transcript("vid12345678")
    assert wire.bodies()[0]["mode"] == "captions"


def test_no_captions_says_how_to_turn_audio_on(monkeypatch, tmp_path, capsys):
    wire = _Wire([_err(422, "no_captions", retry_with={"mode": "auto"})])
    tf = _tf(monkeypatch, tmp_path, wire)

    assert tf.youtube_transcript("vid12345678") is None
    assert "TRANSCRIPTFETCH_TRANSCRIBE_AUDIO=1" in capsys.readouterr().err
    assert len(wire.sent) == 1


def test_follows_transcript_languages_then_the_spoken_one(monkeypatch, tmp_path):
    """A missing language is a free 422 listing the tracks; the next preferred one that exists wins."""
    wire = _Wire([_err(422, "language_unavailable",
                       details={"language": "ja", "available": [
                           {"code": "en", "name": "English", "auto": False},
                           {"code": "de-DE", "name": "German", "auto": False}]}),
                  _ok("hallo", language="de-DE")])
    tf = _tf(monkeypatch, tmp_path, wire, langs="ja,fr,de")

    assert tf.youtube_transcript("vid12345678") == "hallo"
    assert [b.get("language") for b in wire.bodies()] == ["ja", "de"]


def test_no_preferred_track_takes_the_spoken_language(monkeypatch, tmp_path):
    wire = _Wire([_err(422, "language_unavailable",
                       details={"available": [{"code": "en", "name": "English", "auto": True}]}),
                  _ok()])
    tf = _tf(monkeypatch, tmp_path, wire, langs="ja,fr")

    assert tf.youtube_transcript("vid12345678") == "hello there"
    assert "language" not in wire.bodies()[1]
    assert len(wire.sent) == 2


@pytest.mark.parametrize("wire", [
    _Wire([(500, {"ok": False})]),
    _Wire([_err(429, "rate_limited")]),
    _Wire([_err(401, "invalid_api_key")]),
    _Wire([(200, ["not", "a", "dict"])]),
    _Wire([(200, {"ok": True, "data": {"text": "   "}})]),
    _Wire(raise_exc=requests.ConnectionError("network down")),
])
def test_failure_is_silent(monkeypatch, tmp_path, wire):
    tf = _tf(monkeypatch, tmp_path, wire)

    assert tf.youtube_transcript("vid12345678") is None
    assert tf.capture(_REEL) is None


def test_long_audio_job_is_polled_on_the_api_origin(monkeypatch, tmp_path):
    poll = "/api/v2/transcripts/jobs/asr_abc"
    wire = _Wire([(202, {"ok": True, "status": "processing", "job_id": "asr_abc",
                         "poll_url": poll}),
                  (200, {"ok": True, "status": "processing"}),
                  (200, {"ok": True, "status": "completed",
                         "data": {"text": "long talk", "source": "audio"}})])
    tf = _tf(monkeypatch, tmp_path, wire, audio=True)

    assert tf.youtube_transcript("vid12345678") == "long talk"
    assert [req.url for req, _ in wire.sent[1:]] == [f"https://transcriptfetch.com{poll}"] * 2


def test_a_poll_url_elsewhere_is_never_followed(monkeypatch, tmp_path):
    wire = _Wire([(202, {"ok": True, "poll_url": "https://example.com/steal"})])
    tf = _tf(monkeypatch, tmp_path, wire, audio=True)

    assert tf.youtube_transcript("vid12345678") is None
    assert len(wire.sent) == 1


def test_a_job_still_running_stops_waiting(monkeypatch, tmp_path, capsys):
    wire = _Wire([(202, {"ok": True, "poll_url": "/api/v2/transcripts/jobs/asr_abc"})]
                 + [(200, {"ok": True, "status": "processing"})] * 50)
    tf = _tf(monkeypatch, tmp_path, wire, audio=True)
    clock = iter(range(0, 10_000, 30))
    monkeypatch.setattr(tf.time, "monotonic", lambda: next(clock))

    assert tf.youtube_transcript("vid12345678") is None
    assert "still running" in capsys.readouterr().err
    assert len(wire.sent) <= tf.JOB_WAIT_SECONDS // 30 + 2


def test_captures_an_instagram_reel_without_a_language(monkeypatch, tmp_path, capsys):
    wire = _Wire([_ok("Backlinks. Heatmaps.", title="My SEO stack", channel=None,
                      source="audio")])
    tf = _tf(monkeypatch, tmp_path, wire, audio=True)

    assert tf.main(["transcriptfetch", _REEL]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["platform"] == "instagram"
    assert found["source"] == "transcriptfetch"
    assert found["title"] == "My SEO stack"
    assert found["transcript"] == "Backlinks. Heatmaps."
    assert wire.bodies() == [{"video": _REEL, "mode": "auto"}]


def test_captures_tiktok_and_youtube_and_skips_other_urls(monkeypatch, tmp_path):
    wire = _Wire([_ok("tok"), _ok("tube")])
    tf = _tf(monkeypatch, tmp_path, wire)

    assert tf.capture("https://www.tiktok.com/@nasa/video/7571234567890123456")["platform"] == "tiktok"
    assert tf.capture("https://youtu.be/vid12345678")["transcript"] == "tube"
    assert tf.capture("https://x.com/a/status/1") is None
    assert tf.capture("https://example.com/post") is None
    assert len(wire.sent) == 2


def test_one_usage_entry_per_call(monkeypatch, tmp_path):
    wire = _Wire([_err(422, "language_unavailable", details={"available": ["en"]}), _ok()])
    tf = _tf(monkeypatch, tmp_path, wire, langs="ja")
    logged = []
    monkeypatch.setattr(tf.usage, "log_call", lambda *a, **kw: logged.append((a, kw)))

    tf.youtube_transcript("vid12345678")
    assert len(logged) == 1
    args, kwargs = logged[0]
    assert args[:2] == ("youtube", "transcriptfetch")
    assert kwargs["extra"] == {"provider": "transcriptfetch", "requests": 2,
                               "items_returned": 1, "mode": "captions"}


def _run_youtube_extract(monkeypatch, tmp_path, tapline_text, tf_text):
    from scripts.research import youtube_extract as ye

    asked = []

    def tf_fallback(video_id):
        asked.append(video_id)
        return tf_text

    monkeypatch.setattr(ye.youtube, "get_transcript", lambda vid: None)
    monkeypatch.setattr(ye.tapline, "youtube_transcript", lambda vid: tapline_text)
    monkeypatch.setattr(ye.transcriptfetch, "youtube_transcript", tf_fallback)
    monkeypatch.setattr(ye.youtube, "get_video_metadata", lambda vid: {"title": "Talk"})
    monkeypatch.setattr(ye.youtube, "get_top_comments", lambda vid, max_results=15: [])
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(ye.grok, "call", lambda prompt, **kw: {
        "text": "SUMMARY", "cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0})
    saved = {}

    def write_note(kind, title, fm, body):
        saved["body"] = body
        return tmp_path / "note.md"

    monkeypatch.setattr(ye.vault, "write_note", write_note)
    monkeypatch.setattr(ye.vault, "print_save_links", lambda path: None)
    monkeypatch.setattr(ye.vault, "append_to_log", lambda line: None)
    assert ye.main(["youtube_extract", "vid12345678"]) == 0
    return asked, saved["body"]


def test_youtube_falls_back_to_transcriptfetch_after_tapline(monkeypatch, tmp_path):
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    asked, body = _run_youtube_extract(monkeypatch, tmp_path, None, "paid text")

    assert asked == ["vid12345678"]
    assert "extracted via TranscriptFetch" in body


def test_tapline_wins_when_both_answer(monkeypatch, tmp_path):
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    asked, body = _run_youtube_extract(monkeypatch, tmp_path, "tapline text", "paid text")

    assert asked == []
    assert "extracted via Tapline" in body
