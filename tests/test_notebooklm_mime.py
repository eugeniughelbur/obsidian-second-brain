"""`/notebooklm` uploads `.md` temp files on Python 3.10 and 3.11.

Python's stdlib `mimetypes` table added `.md -> text/markdown` in 3.12. On 3.10
and 3.11 `mimetypes.guess_type("nblm-xyz.md")` returns `(None, None)`, so
`google.genai`'s `prepare_resumable_upload` raised `ValueError: Unknown mime
type` unless `mime_type` was passed explicitly in `config`.
"""

from __future__ import annotations

import mimetypes
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))


def _ensure_genai_stub() -> None:
    try:
        import google.genai  # noqa: F401

        return
    except ImportError:
        pass
    google_pkg = sys.modules.setdefault("google", types.ModuleType("google"))
    genai = types.ModuleType("google.genai")
    genai.types = types.ModuleType("google.genai.types")
    google_pkg.genai = genai
    sys.modules["google.genai"] = genai
    sys.modules["google.genai.types"] = genai.types


def _resolve_upload_mime(file_path: str, config: dict | None) -> str:
    """Use google-genai's real prepare_resumable_upload when installed, or its
    exact mime_type -> mimetypes.guess_type fallback in base-deps CI."""
    user_mime = (config or {}).get("mime_type")
    try:
        from google.genai import _extra_utils
    except ImportError:
        mime = user_mime or mimetypes.guess_type(file_path)[0]
        if not mime:
            raise ValueError(f"Unknown mime type for {file_path}")
        return mime
    http_opts, _size, _ = _extra_utils.prepare_resumable_upload(
        file_path,
        user_http_options=(config or {}).get("http_options"),
        user_mime_type=user_mime,
    )
    return (http_opts.headers or {}).get("X-Goog-Upload-Header-Content-Type", user_mime or "")


def test_upload_and_wait_passes_explicit_markdown_mime_type(tmp_path, monkeypatch):
    _ensure_genai_stub()
    from research import notebooklm

    src = tmp_path / "note.md"
    src.write_text("# Note\n\nBody.\n", encoding="utf-8")

    # Simulate Python 3.10 / 3.11 where `.md` is unknown to stdlib mimetypes.
    monkeypatch.setattr(mimetypes, "guess_type", lambda *_a, **_kw: (None, None))

    captured = {}

    def fake_upload(*, file, file_search_store_name, config=None):
        resolved_mime = _resolve_upload_mime(file, config)
        captured["store"] = file_search_store_name
        captured["config"] = dict(config or {})
        captured["resolved_mime"] = resolved_mime
        captured["exists_during_call"] = Path(file).is_file()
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
    assert captured["resolved_mime"] == "text/markdown"
    assert captured["exists_during_call"] is True


def test_without_explicit_mime_type_python_311_mimetypes_raises(tmp_path, monkeypatch):
    """Guard: proves the simulated Python 3.11 failure reproduces without `mime_type`."""
    f = tmp_path / "nblm-sample.md"
    f.write_text("hello\n", encoding="utf-8")
    monkeypatch.setattr(mimetypes, "guess_type", lambda *_a, **_kw: (None, None))
    with pytest.raises(ValueError, match="mime type"):
        _resolve_upload_mime(str(f), config=None)
