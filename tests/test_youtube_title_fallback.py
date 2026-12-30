"""/youtube names the note without a key (#534): title and channel from YouTube's oEmbed address.

Every request goes to a fake transport, so CI never calls YouTube.
"""

from __future__ import annotations

import json

import pytest
import requests

from scripts.research.lib import http

_VIDEO = "vid12345678"
_ANSWER = {"title": "Talk", "author_name": "Chan", "type": "video"}


class _Wire(requests.adapters.BaseAdapter):
    """Fake www.youtube.com: one canned answer; records each request."""

    def __init__(self, status=200, body=_ANSWER, raise_exc=None):
        super().__init__()
        self.status = status
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.raise_exc = raise_exc
        self.sent = []

    def send(self, request, **kwargs):
        self.sent.append((request, kwargs))
        if self.raise_exc:
            raise self.raise_exc
        resp = requests.Response()
        resp.status_code = self.status
        resp._content = self.body
        resp.url = request.url
        resp.request = request
        return resp

    def close(self):
        pass


def _youtube(monkeypatch, tmp_path, wire):
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    from scripts.research.lib import youtube

    real = http.get_session

    def session(*args, **kwargs):
        sess = real(*args, **kwargs)
        sess.mount("https://", wire)
        return sess

    monkeypatch.setattr(http, "get_session", session)
    return youtube


def test_title_and_channel_need_no_key(monkeypatch, tmp_path):
    """One request with the video address and the toolkit's name, never the contact email."""
    wire = _Wire()
    youtube = _youtube(monkeypatch, tmp_path, wire)
    monkeypatch.setattr(http, "get_contact_email", lambda: "me@example.com")

    assert youtube.get_title_and_channel(_VIDEO) == {"title": "Talk", "channel": "Chan"}
    [(request, kwargs)] = wire.sent
    assert request.url == ("https://www.youtube.com/oembed?url=https%3A%2F%2Fwww.youtube.com"
                           f"%2Fwatch%3Fv%3D{_VIDEO}&format=json")
    assert request.headers["User-Agent"] == http.USER_AGENT_BASE
    assert kwargs["timeout"] == http.DEFAULT_TIMEOUT


@pytest.mark.parametrize("wire", [
    _Wire(status=400, body=b"Bad Request"),
    _Wire(status=401, body=b"Unauthorized"),
    _Wire(body=b"<html>"),
    _Wire(body=["not", "a", "dict"]),
    _Wire(body={"title": None, "author_name": "  "}),
    _Wire(raise_exc=requests.ConnectionError("down")),
])
def test_no_answer_is_an_empty_dict(monkeypatch, tmp_path, wire):
    assert _youtube(monkeypatch, tmp_path, wire).get_title_and_channel(_VIDEO) == {}


def _run(monkeypatch, tmp_path, wire, transcript="text", metadata=None):
    _youtube(monkeypatch, tmp_path, wire)
    from scripts.research import youtube_extract as ye

    monkeypatch.setattr(ye.youtube, "get_transcript", lambda vid: transcript)
    monkeypatch.setattr(ye.tapline, "youtube_transcript", lambda vid: None)
    monkeypatch.setattr(ye.transcriptfetch, "youtube_transcript", lambda vid: None)
    monkeypatch.setattr(ye.youtube, "get_video_metadata", lambda vid: metadata)
    monkeypatch.setattr(ye.youtube, "get_top_comments", lambda vid, max_results=15: [])
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(ye.grok, "call", lambda prompt, **kw: {
        "text": "SUMMARY", "cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0})
    saved = {}

    def write_note(kind, title, fm, body):
        saved.update(title=title, fm=fm, body=body)
        return tmp_path / "note.md"

    monkeypatch.setattr(ye.vault, "write_note", write_note)
    monkeypatch.setattr(ye.vault, "print_save_links", lambda path: None)
    monkeypatch.setattr(ye.vault, "append_to_log", lambda line: None)
    return ye.main(["youtube_extract", _VIDEO]), saved


def test_note_gets_its_name_without_metadata(monkeypatch, tmp_path):
    code, saved = _run(monkeypatch, tmp_path, _Wire())

    assert code == 0
    assert saved["title"] == saved["fm"]["title"] == "Talk"
    assert saved["fm"]["channel"] == "Chan"
    assert "(unknown channel)" not in saved["body"]


def test_metadata_wins_and_nothing_is_asked(monkeypatch, tmp_path):
    """YOUTUBE_API_KEY and Tapline metadata stay first."""
    wire = _Wire()
    code, saved = _run(monkeypatch, tmp_path, wire,
                       metadata={"title": "API title", "channel": "API channel"})

    assert code == 0
    assert (saved["fm"]["title"], saved["fm"]["channel"]) == ("API title", "API channel")
    assert wire.sent == []


def test_a_title_alone_is_not_metadata(monkeypatch, tmp_path, capsys):
    """No transcript and no metadata still stops, before the title is asked for."""
    wire = _Wire()
    code, saved = _run(monkeypatch, tmp_path, wire, transcript=None)

    assert code == 1
    assert saved == {}
    assert wire.sent == []
    assert "Could not fetch transcript or metadata" in capsys.readouterr().err


def test_placeholders_stay_when_the_title_is_unavailable(monkeypatch, tmp_path):
    code, saved = _run(monkeypatch, tmp_path, _Wire(status=401, body=b"Unauthorized"))

    assert code == 0
    assert saved["title"] == f"Video {_VIDEO}"
    assert saved["fm"]["channel"] == "(unknown channel)"
