"""`/notebooklm` uploads `.md` temp files on Python 3.10 and 3.11.

Python's stdlib `mimetypes` table added `.md -> text/markdown` in 3.12. On 3.10
and 3.11 `mimetypes.guess_type("nblm-xyz.md")` returns `(None, None)`, so
`google.genai`'s `prepare_resumable_upload` raised `ValueError: Unknown mime
type` unless `mime_type` was passed explicitly in `config`.
"""

from __future__ import annotations

import mimetypes
from types import SimpleNamespace

import pytest
from google.genai import _extra_utils


def test_upload_and_wait_passes_explicit_markdown_mime_type(tmp_path, monkeypatch):
    from scripts.research import notebooklm

    src = tmp_path / "note.md"
    src.write_text("# Note\n\nBody.\n", encoding="utf-8")

    # Simulate Python 3.10 / 3.11 where `.md` is unknown to stdlib mimetypes.
    monkeypatch.setattr(mimetypes, "guess_type", lambda *_a, **_kw: (None, None))

    captured = {}

    def fake_upload(*, file, file_search_store_name, config=None):
        # Run google-genai's real MIME resolution to prove it no longer raises.
        http_opts, size_bytes, _ = _extra_utils.prepare_resumable_upload(
            file,
            user_http_options=(config or {}).get("http_options"),
            user_mime_type=(config or {}).get("mime_type"),
        )
        captured["store"] = file_search_store_name
        captured["config"] = dict(config or {})
        captured["size"] = size_bytes
        captured["headers"] = http_opts.headers
        return SimpleNamespace(done=True)

    fake_client = SimpleNamespace(
        file_search_stores=SimpleNamespace(upload_to_file_search_store=fake_upload),
        operations=SimpleNamespace(get=lambda op: op),
    )

    notebooklm.upload_and_wait(
        fake_client,
        "fileSearchStores/test-store",
        {"path": "Projects/The Steer.md", "abs_path": str(src)},
    )

    assert captured["config"]["mime_type"] == "text/markdown"
    assert captured["config"]["display_name"] == "Projects/The Steer.md"
    assert captured["size"] > 0


def test_without_explicit_mime_type_python_311_mimetypes_raises(tmp_path, monkeypatch):
    """Guard: proves the simulated Python 3.11 failure reproduces without `user_mime_type`."""
    f = tmp_path / "nblm-sample.md"
    f.write_text("hello\n", encoding="utf-8")
    monkeypatch.setattr(mimetypes, "guess_type", lambda *_a, **_kw: (None, None))
    with pytest.raises(ValueError, match="mime type"):
        _extra_utils.prepare_resumable_upload(str(f), user_mime_type=None)
