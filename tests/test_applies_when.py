"""The `applies-when` field: how it is read, and how the benchmark measures it.

The field exists so a note can be found from a task that never uses the note's
words (the hop set in scripts/eval/BENCHMARK.md). Two things can quietly break
that claim, and these tests guard both:

- Search stops reading the field. The lexical arm sees all frontmatter text,
  but the semantic index drops frontmatter, so the field only reaches it
  through the identity header. If the parser misses a shape, the field is
  silently invisible to the arm that needs it most.
- The measured lists stop being honest. They have to be written from the note
  alone, the way a saving agent would write them. A generator prompt that
  leaked a hop query would turn the benchmark into its own answer key, which
  is the exact failure tests/test_benchmark_corpus.py was written about.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "eval"))

import corpus  # noqa: E402
import gen_applies_when as gen  # noqa: E402
import semantic_search as ss  # noqa: E402

SAVE_COMMANDS = ["obsidian-save", "obsidian-decide", "obsidian-person",
                 "obsidian-project", "obsidian-ingest", "obsidian-learn"]


# --- reading the field --------------------------------------------------------

def test_block_list_is_read():
    fm = 'type: person\napplies-when:\n  - "booking a table"\n  - ordering lunch\ntags: [x]'
    assert ss.applies_when_items(fm) == ["booking a table", "ordering lunch"]


def test_inline_list_keeps_commas_inside_quoted_items():
    fm = 'applies-when: ["planning a dinner, lunch or brunch", "ordering food"]'
    assert ss.applies_when_items(fm) == ["planning a dinner, lunch or brunch", "ordering food"]


def test_inline_list_without_quotes_splits_on_commas():
    assert ss.applies_when_items("applies-when: [a dinner, a lunch]") == ["a dinner", "a lunch"]


def test_the_block_list_ends_at_the_next_key():
    fm = 'applies-when:\n  - "one"\nrelated-people:\n  - "[[Dana]]"'
    assert ss.applies_when_items(fm) == ["one"]


def test_a_nested_key_with_the_same_name_is_not_the_field():
    fm = 'relations:\n  applies-when:\n    - "not this"'
    assert ss.applies_when_items(fm) == []


def test_no_field_means_no_items():
    assert ss.applies_when_items("type: note\ntags: [a]") == []


def test_the_semantic_header_carries_the_situations():
    header, body = ss.prepare_note_text(
        "Dana", '---\ntype: person\napplies-when:\n  - "booking a table"\n---\n\n'
                "## For future agent\nVegetarian.\n")
    assert header == "Dana | person | booking a table\n"
    assert "booking a table" not in body


def test_a_note_without_the_field_gets_the_same_header_as_before():
    """Cached vectors are reused by content hash. If this header changed for a
    note without the field, an upgraded index would mix two header formats."""
    header, _ = ss.prepare_note_text(
        "Atlas", "---\ntype: project\naliases: [Ada agent]\nrelated-people: [Ada Lovelace]\n"
                 "---\n\nbody\n")
    assert header == "Atlas | project | Ada agent | Ada Lovelace\n"


# --- the corpus variant ------------------------------------------------------

@pytest.fixture(scope="module")
def frozen():
    return corpus.load_applies_when()


def test_the_default_corpus_has_no_applies_when():
    files = corpus.build(300, 20260726)
    assert not [p for p, text in files.items() if "applies-when" in text]


def test_only_canonical_notes_change(frozen):
    """The field's rules skip daily notes, meetings and research captures."""
    plain = corpus.build(300, 20260726)
    marked = corpus.build(300, 20260726, frozen)
    changed = {p for p in plain if plain[p] != marked[p]}
    assert changed == {corpus.canonical_path(t) for t in corpus.TOPICS}


def test_every_written_list_reads_back_exactly(frozen):
    """Through our parser and through a real YAML parser. Ours strips quotes
    and so would accept a list Obsidian cannot read: one generated item holds a
    colon, which unquoted YAML turns into a mapping."""
    import yaml
    marked = corpus.build(300, 20260726, frozen)
    for t in corpus.TOPICS:
        fm = ss._FM_RE.match(marked[corpus.canonical_path(t)]).group(1)
        assert ss.applies_when_items(fm) == frozen[t["term"]], t["title"]
        assert yaml.safe_load(fm)["applies-when"] == frozen[t["term"]], t["title"]


def test_the_variant_has_its_own_hash(frozen):
    sets = corpus.cases()
    assert corpus.manifest(corpus.build(300, 20260726), sets) != \
        corpus.manifest(corpus.build(300, 20260726, frozen), sets)


# --- the frozen lists ---------------------------------------------------------

def test_every_topic_has_a_list_of_the_documented_shape(frozen):
    assert set(frozen) == {t["term"] for t in corpus.TOPICS}
    for term, items in frozen.items():
        assert 2 <= len(items) <= 5, term
        for item in items:
            assert len(item.split()) < 15, (term, item)


def test_the_lists_were_generated_from_the_current_rules():
    """If the rules in ai-first-rules.md change, the measured lists no longer
    show what those rules produce. Rerun gen_applies_when.py and re-measure;
    copying the new hash in without regenerating makes the benchmark lie."""
    import hashlib
    data = json.loads(corpus.APPLIES_WHEN_FILE.read_text(encoding="utf-8"))
    current = hashlib.sha256(gen.field_rules().encode("utf-8")).hexdigest()[:16]
    assert data["rules_sha256"] == current


# --- the generator sees the note and the rules, nothing else -------------------

@pytest.mark.parametrize("topic", corpus.TOPICS, ids=lambda t: t["term"])
def test_the_generator_prompt_holds_no_query_text(topic):
    prompt = gen.prompt_for(topic, gen.field_rules())
    leaks = [hop[k] for hop in corpus.HOPS.values() for k in ("q", "bridge")]
    leaks += [t[k] for t in corpus.TOPICS for k in ("en", "es", "ru")]
    assert not [s for s in leaks if s.lower() in prompt.lower()]


@pytest.mark.parametrize("topic", corpus.TOPICS, ids=lambda t: t["term"])
def test_the_generator_prompt_holds_no_other_topic(topic):
    prompt = gen.prompt_for(topic, gen.field_rules()).lower()
    others = [t for t in corpus.TOPICS if t is not topic]
    assert not [t["term"] for t in others if t["term"] in prompt]


def test_the_rules_stop_before_the_search_internals():
    rules = gen.field_rules()
    assert rules.startswith("**Applies-when field")
    assert "Search reads the field" not in rules


def test_a_reply_parses_into_its_items():
    reply = 'applies-when:\n  - "one thing"\n  - "another thing"\n'
    assert gen.parse_items(reply) == ["one thing", "another thing"]


@pytest.mark.parametrize("reply", [
    'applies-when:\n  - "only one"\n',
    "applies-when:\n" + "".join(f'  - "item {i}"\n' for i in range(6)),
    "applies-when:\n  - unquoted\n  - also unquoted\n",
])
def test_a_reply_of_the_wrong_shape_is_refused(reply):
    with pytest.raises(ValueError):
        gen.parse_items(reply)


# --- the commands that write notes ask for it ----------------------------------

@pytest.mark.parametrize("name", SAVE_COMMANDS)
def test_save_commands_ask_for_the_field(name):
    text = (REPO_ROOT / "commands" / f"{name}.md").read_text(encoding="utf-8")
    assert "**Applies-when:**" in text and "`applies-when`" in text
