"""Japanese trigger phrases must be complete and unambiguous.

SKILL.md's routing table names English phrases, so it cannot arbitrate a Japanese
collision: no phrase may equal or sit inside another command's phrase.
"""

from __future__ import annotations

import itertools
import json
import re
from pathlib import Path

COMMANDS = Path(__file__).resolve().parents[1] / "commands"


def _triggers() -> dict[str, list[str]]:
    out = {}
    for f in sorted(COMMANDS.glob("*.md")):
        m = re.search(r"^triggers_ja: (\[.*\])\r?$", f.read_text(encoding="utf-8"), re.M)
        if m:
            out[f.stem] = json.loads(m.group(1))
    return out


def test_every_command_has_japanese_triggers():
    trig = _triggers()
    missing = sorted({f.stem for f in COMMANDS.glob("*.md")} - set(trig))
    assert not missing, "commands without triggers_ja: " + ", ".join(missing)
    assert all(len(set(p)) >= 3 for p in trig.values())
    # adapters/lib.sh splits the array on commas.
    assert not [p for ps in trig.values() for p in ps if "," in p or p != p.strip()]


def test_no_japanese_phrase_routes_to_two_commands():
    # Japanese has no spaces between words; people only add them around Latin text.
    found = [
        f"{x!r} ({a}) is inside {y!r} ({b})"
        for (a, ta), (b, tb) in itertools.permutations(_triggers().items(), 2)
        for x, y in itertools.product(ta, tb)
        if x.replace(" ", "") in y.replace(" ", "")
    ]
    assert not found, "\n  ".join(found)
