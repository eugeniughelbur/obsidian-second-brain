"""Suite-wide fixtures.

research.lib.vault.print_save_links() opens every saved note in Obsidian with
`open` / `xdg-open` / `cmd /c start` unless RESEARCH_AUTOOPEN=0. A test that saves
a note would otherwise launch the developer's real Obsidian app (#357). Setting it
here reaches subprocesses too, since they inherit os.environ.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_obsidian_autoopen(monkeypatch):
    monkeypatch.setenv("RESEARCH_AUTOOPEN", "0")


@pytest.fixture(scope="session")
def _test_usage_ledger(tmp_path_factory):
    return tmp_path_factory.mktemp("usage-ledger") / "usage.log"


@pytest.fixture(autouse=True)
def _no_real_usage_ledger(monkeypatch, _test_usage_ledger):
    """Stubbed paid calls still run usage.log_call, which appends to
    ~/.research-toolkit/usage.log. Every suite run would otherwise add fake calls
    and fake cost to the developer's real ledger. Tests of the ledger itself
    point RESEARCH_USAGE_LOG at a file of their own.
    """
    monkeypatch.setenv("RESEARCH_USAGE_LOG", str(_test_usage_ledger))


@pytest.fixture(autouse=True)
def _no_star_prompt(monkeypatch):
    """The star ask writes a marker and a day count to the real config directory.

    Every hook test and every bootstrap or health-check test would otherwise
    count a day, or use up the one ask, on the developer's own machine. Tests of
    the ask itself unset this and point it at a temporary directory.
    """
    monkeypatch.setenv("OBSIDIAN_NO_STAR_PROMPT", "1")


@pytest.fixture(autouse=True)
def _no_tapline_key(monkeypatch):
    """Keep a developer's TAPLINE_API_KEY from making paid requests in tests."""
    monkeypatch.delenv("TAPLINE_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def _no_transcriptfetch_key(monkeypatch):
    """Keep a developer's TRANSCRIPTFETCH_API_KEY from making paid requests in tests."""
    monkeypatch.delenv("TRANSCRIPTFETCH_API_KEY", raising=False)
    monkeypatch.delenv("TRANSCRIPTFETCH_TRANSCRIBE_AUDIO", raising=False)


@pytest.fixture(autouse=True)
def _no_update_check(monkeypatch):
    """The SessionStart hook starts a background GitHub check when its cache is
    stale. Off by default in tests so none touches the network or the real cache;
    tests of the check itself turn it back on against a local file.
    """
    monkeypatch.setenv("OSB_UPDATE_CHECK", "0")
