"""Russian trigger phrases must be complete, Russian, and unambiguous.

tests/test_trigger_precedence.py documents collisions between English triggers
through a routing table in SKILL.md. That table is written in English and names
English phrases, so it cannot arbitrate a Russian collision. The Russian set
therefore takes the stricter rule: no collisions at all. A phrase may not belong
to two commands, may not sit inside a longer phrase of another command, and may
not be a whole-word run inside one either, however short it is.

The case this guards is concrete. "сохрани это" (/obsidian-save, a sweep across
people, projects, tasks and boards) is a prefix of "сохрани этого человека",
which reads like the natural phrase for /obsidian-person (one note). The person
command says "запомни этого человека" instead, and this test is what keeps a
later edit from putting the collision back.

What this file cannot do: decide that two differently worded phrases mean the
same thing. That stays a job for a native speaker reading the list.
"""

from __future__ import annotations

import html
import itertools
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
COMMANDS = REPO_ROOT / "commands"
DOCS = REPO_ROOT / "docs"

FM_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.S)
CYRILLIC = re.compile(r"[а-яё]", re.I)
LATIN = re.compile(r"[a-z]", re.I)
WORD = re.compile(r"[0-9a-zа-яё-]+", re.I)
# Product names and one acronym that a Russian speaker says as-is.
LATIN_ONLY_OK = {"notebooklm", "adr"}
MIN_SUBSTRING = 7  # same threshold as test_trigger_precedence.py
# Em and en dash, guillemets, curly quotes, ellipsis, no-break space. Written as
# code points because the repo bans the characters themselves from its files.
NOBODY_TYPES = "".join(map(chr, (0x2014, 0x2013, 0xAB, 0xBB, 0x201C, 0x201D, 0x201E, 0x2026, 0xA0)))


def _frontmatter_line(path: Path, key: str) -> str | None:
    m = FM_RE.match(path.read_text(encoding="utf-8"))
    assert m, f"{path.name} has no frontmatter"
    for line in m.group(1).splitlines():
        if line.startswith(f"{key}:"):
            return line[len(key) + 1 :].strip()
    return None


def _triggers(lang: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for f in sorted(COMMANDS.glob("*.md")):
        raw = _frontmatter_line(f, f"triggers_{lang}")
        if raw is not None:
            value = json.loads(raw)
            assert isinstance(value, list), f"{f.name}: triggers_{lang} is not a JSON array"
            assert all(isinstance(p, str) for p in value), f"{f.name}: non-string trigger"
            out[f.stem] = value
    return out


def _norm(phrase: str) -> str:
    """Lowercase and fold ё to е: people type both, so both must collide."""
    return phrase.lower().replace("ё", "е")


def _words(phrase: str) -> list[str]:
    return WORD.findall(_norm(phrase))


def _is_word_run(short: list[str], long: list[str]) -> bool:
    n = len(short)
    return 0 < n < len(long) and any(long[i : i + n] == short for i in range(len(long) - n + 1))


def _collisions(trig: dict[str, list[str]]) -> list[str]:
    found: set[str] = set()
    for (a, ta), (b, tb) in itertools.combinations(sorted(trig.items()), 2):
        for x, y in itertools.product(ta, tb):
            nx, ny = _norm(x), _norm(y)
            wx, wy = _words(x), _words(y)
            if nx == ny or wx == wy:
                found.add(f"{x!r} is in both {a} and {b}")
            elif (len(nx) >= MIN_SUBSTRING and nx in ny) or _is_word_run(wx, wy):
                found.add(f"{x!r} ({a}) is inside {y!r} ({b})")
            elif (len(ny) >= MIN_SUBSTRING and ny in nx) or _is_word_run(wy, wx):
                found.add(f"{y!r} ({b}) is inside {x!r} ({a})")
    return sorted(found)


def test_every_command_has_russian_triggers_in_frontmatter():
    """A command added later without a `triggers_ru` line is unreachable in Russian.
    Compared against the files on disk, so the count never has to be kept by hand."""
    stems = {f.stem for f in COMMANDS.glob("*.md")}
    assert stems, "the scan of commands/ found nothing"
    missing = sorted(stems - set(_triggers("ru")))
    assert not missing, "commands without triggers_ru in frontmatter: " + ", ".join(missing)


def test_russian_line_has_enough_distinct_phrases():
    ru, en = _triggers("ru"), _triggers("en")
    problems = []
    for name, phrases in ru.items():
        if not all(p and p == p.strip() for p in phrases):
            problems.append(f"{name}: empty or padded phrase")
        if len({_norm(p) for p in phrases}) != len(phrases):
            problems.append(f"{name}: the same phrase twice")
        # Never fewer ways in than half of what English offers, and never under three.
        need = max(3, len(en.get(name, [])) // 2)
        if len(phrases) < need:
            problems.append(f"{name}: {len(phrases)} phrases, need at least {need}")
    assert not problems, "\n  ".join(problems)


def test_russian_phrases_are_russian_and_split_safely():
    problems = []
    for name, phrases in _triggers("ru").items():
        for p in phrases:
            if not CYRILLIC.search(p) and p.lower() not in LATIN_ONLY_OK:
                problems.append(f"{name}: {p!r} has no Cyrillic letter")
            # adapters/lib.sh and test_trigger_precedence.py split the array on commas.
            if any(ch in p for ch in ',"[]'):
                problems.append(f"{name}: {p!r} has a character that breaks the comma split")
            # Nobody types these: a phrase carrying one can never match a request.
            if any(ch in p for ch in NOBODY_TYPES):
                problems.append(f"{name}: {p!r} has a dash, quote or space nobody types")
            # A Latin "o" or "c" inside a Russian word looks right and never matches input.
            for w in WORD.findall(p):
                if CYRILLIC.search(w) and LATIN.search(w):
                    problems.append(f"{name}: {p!r} mixes Cyrillic and Latin in {w!r}")
    assert not problems, "\n  ".join(problems)


def test_no_russian_phrase_routes_to_two_commands():
    """The rule from the module docstring, applied to the real set: no shared
    phrase, no phrase inside another command's phrase, no whole-word run."""
    found = _collisions(_triggers("ru"))
    assert not found, (
        "Russian triggers collide, and SKILL.md's English routing table cannot "
        "arbitrate them. Reword one side:\n  " + "\n  ".join(found)
    )


def test_no_russian_phrase_is_another_commands_english_trigger():
    """A name said as-is ("notebooklm", "ADR") must stay with its own command."""
    ru, en = _triggers("ru"), _triggers("en")
    clashes = [
        f"{p!r}: Russian for {a}, English for {b}"
        for a, phrases in ru.items()
        for p in phrases
        for b, en_phrases in en.items()
        if a != b and _norm(p) in {_norm(e) for e in en_phrases}
    ]
    assert not clashes, "\n  ".join(clashes)


def test_the_collision_check_catches_each_kind_of_collision():
    """Synthetic input, one case per branch, so the check is known to fail when it should."""
    same = _collisions({"a": ["сохрани это"], "b": ["Сохрани это"]})
    assert same and "is in both" in same[0]

    prefix = _collisions({"save": ["сохрани это"], "person": ["сохрани этого человека"]})
    assert prefix == ["'сохрани это' (save) is inside 'сохрани этого человека' (person)"]

    # Six letters, under MIN_SUBSTRING: only the whole-word rule can see it.
    short_word = _collisions({"board": ["канбан"], "hygiene": ["наведи порядок на канбан"]})
    assert short_word, "a short whole-word trigger inside another command went unnoticed"

    yo = _collisions({"a": ["ежемесячный платёж"], "b": ["ежемесячный платеж"]})
    assert yo, "ё and е spellings of one phrase must collide"

    assert _collisions({"a": ["итоги недели"], "b": ["обзор недели"]}) == []


def test_every_command_page_lists_its_russian_phrases():
    """Every page, not one sample: a page that drops the block must fail here."""
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        import build_site
    finally:
        sys.path.pop(0)

    assert ("ru", "Русский") in build_site.LANGS
    problems = []
    for name, phrases in _triggers("ru").items():
        page = (DOCS / "commands" / f"{name}.html").read_text(encoding="utf-8")
        label = '<p class="lang">Русский</p>'
        if label not in page:
            problems.append(f"{name}: no Русский block")
            continue
        # Only the list right under the label counts, not a phrase elsewhere on the page.
        block = page.split(label, 1)[1].split("</ul>", 1)[0]
        problems.extend(
            f"{name}: {p!r} is not in the Русский block"
            for p in phrases
            if f"<li>{html.escape(p)}</li>" not in block
        )
    assert not problems, "\n  ".join(problems)
