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


@pytest.fixture(autouse=True)
def _no_star_prompt(monkeypatch):
    """The star ask writes a marker and a day count to the real config directory.

    Every hook test and every bootstrap or health-check test would otherwise
    count a day, or use up the one ask, on the developer's own machine. Tests of
    the ask itself unset this and point it at a temporary directory.
    """
    monkeypatch.setenv("OBSIDIAN_NO_STAR_PROMPT", "1")
