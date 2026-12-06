"""Converter: search log to a draft retrieval cases file."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "eval"))

import retrieval_eval  # noqa: E402
import search_log_to_cases as conv  # noqa: E402


def write_log(path, rows):
    path.write_text(
        "".join(json.dumps({"ts": "t", "source": "cli", "result_count": 1, **r}) + "\n" for r in rows),
        encoding="utf-8",
    )


def convert(tmp_path, rows, *extra):
    log = tmp_path / "log.jsonl"
    out = tmp_path / "cases.jsonl"
    write_log(log, rows)
    rc = conv.main(["--log", str(log), "--out", str(out), *extra])
    assert rc == 0
    return [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]


def test_dedupes_and_drops_short(tmp_path, capsys):
    cases = convert(
        tmp_path,
        [
            {"query": "Tide Gateway  plan", "top": ["old.md"]},
            {"query": "ab", "top": ["x.md"]},
            {"query": "tide gateway plan", "top": ["wiki/Tide Plan.md"]},
            {"query": "no hits here", "top": []},
        ],
    )
    assert len(cases) == 1
    assert cases[0]["gold"] == ["wiki/Tide Plan.md"]
    assert cases[0]["needs_review"] is True
    out = capsys.readouterr().out
    assert "Wrote 1 draft cases" in out and "Review" in out


def test_recent_flag_keeps_newest_in_order(tmp_path):
    rows = [{"query": f"query {i}", "top": [f"n{i}.md"]} for i in range(10)]
    cases = convert(tmp_path, rows, "--recent", "3")
    assert [c["q"] for c in cases] == ["query 7", "query 8", "query 9"]


def test_missing_log_is_an_error(tmp_path, capsys):
    assert conv.main(["--log", str(tmp_path / "nope"), "--out", str(tmp_path / "o")]) == 1


def test_cases_load_in_retrieval_eval(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Orchid Plan.md").write_text("# Orchid Plan\norchid roadmap\n", encoding="utf-8")
    cases = convert(tmp_path, [{"query": "orchid roadmap", "top": ["Orchid Plan.md"]}])
    assert cases[0]["q"] == "orchid roadmap"
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv("OBSIDIAN_SEARCH_SEMANTIC", "0")
    rc = retrieval_eval.evaluate(tmp_path / "cases.jsonl", as_json=True, mode="lexical")
    assert rc in (0, 1)
