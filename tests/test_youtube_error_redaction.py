"""YouTube Data API failures must not print the request URL.

googleapiclient's HttpError text includes the request URL, and that URL carries
the key as a query parameter. The error lines in research/lib/youtube.py print
the HTTP status and reason, or the exception type for any other error.
"""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

# youtube.py imports config, which requires a vault path at import time.
os.environ.setdefault("OBSIDIAN_VAULT_PATH", str(REPO_ROOT / "examples" / "sample-vault"))

SECRET = "AIzaSyFAKE-test-key-0123456789"
URL = (f"https://youtube.googleapis.com/youtube/v3/videos?part=snippet&id=vid"
       f"&key={SECRET}&alt=json")


class _FakeHttpError(Exception):
    """Mimics googleapiclient.errors.HttpError: status, reason, URL in str()."""

    def __init__(self):
        self.resp = types.SimpleNamespace(status=403, reason="Forbidden")
        self.reason = "quotaExceeded"
        super().__init__(f'<HttpError 403 when requesting {URL} returned "quota">')


def test_summary_uses_status_and_reason_only():
    from research.lib import youtube

    out = youtube._api_error_summary(_FakeHttpError())
    assert out == "_FakeHttpError: HTTP 403 quotaExceeded"
    assert SECRET not in out
    assert URL not in out
    assert "youtube.googleapis.com" not in out


def test_summary_drops_url_embedded_in_reason():
    from research.lib import youtube

    class HttpWithUrlReason(Exception):
        def __init__(self):
            self.resp = types.SimpleNamespace(status=403, reason="Forbidden")
            self.reason = f"quota exceeded for {URL}"
            super().__init__(self.reason)

    out = youtube._api_error_summary(HttpWithUrlReason())
    assert out == "HttpWithUrlReason: HTTP 403 quota exceeded for"
    assert SECRET not in out
    assert URL not in out
    assert "youtube.googleapis.com" not in out


def test_summary_uses_exception_type_for_other_errors():
    from research.lib import youtube

    out = youtube._api_error_summary(RuntimeError(f"connection failed for {URL}"))
    assert out == "RuntimeError"
    assert SECRET not in out
    assert URL not in out


def _install_fake_client(monkeypatch, exc: Exception):
    class _Call:
        def execute(self):
            raise exc

    class _Resource:
        def list(self, **_kw):
            return _Call()

    class _Client:
        def videos(self):
            return _Resource()

        def commentThreads(self):
            return _Resource()

    discovery = types.ModuleType("googleapiclient.discovery")
    discovery.build = lambda *a, **kw: _Client()
    pkg = types.ModuleType("googleapiclient")
    pkg.discovery = discovery
    httplib2 = types.ModuleType("httplib2")
    httplib2.Http = lambda *a, **kw: object()
    monkeypatch.setitem(sys.modules, "googleapiclient", pkg)
    monkeypatch.setitem(sys.modules, "googleapiclient.discovery", discovery)
    monkeypatch.setitem(sys.modules, "httplib2", httplib2)


def test_metadata_and_comments_errors_do_not_print_key(monkeypatch, capsys):
    from research.lib import youtube

    monkeypatch.setattr(youtube, "YOUTUBE_API_KEY", lambda: SECRET)
    _install_fake_client(monkeypatch, _FakeHttpError())
    assert youtube.get_video_metadata("vid") is None
    assert youtube.get_top_comments("vid") == []
    printed = capsys.readouterr().out
    assert SECRET not in printed
    assert URL not in printed
    assert "youtube.googleapis.com" not in printed
    assert "metadata error" in printed and "comments error" in printed
    assert "HTTP 403 quotaExceeded" in printed
