"""LongMemEval bench: recall math, abstention, grouping, --limit. Never downloads."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "eval"))

import longmemeval_bench as lme  # noqa: E402


def _q(qid, qtype, question, sessions, gold):
    ids = list(sessions)
    return {
        "question_id": qid,
        "question_type": qtype,
        "question": question,
        "answer": "x",
        "question_date": "2024/02/01 (Thu) 10:00",
        "haystack_session_ids": ids,
        "haystack_dates": [f"2024/01/{i + 1:02d} (Mon) 09:00" for i in range(len(ids))],
        "haystack_sessions": [
            [{"role": "user", "content": sessions[s]}, {"role": "assistant", "content": "ok"}]
            for s in ids
        ],
        "answer_session_ids": gold,
    }


FIXTURE = [
    _q("q1", "single-session-user", "Which marigold variety did Ada plant?",
       {"sA": "Ada planted a Tide Gateway marigold variety in spring.",
        "sB": "We talked about bicycle tires and pumps.",
        "sC": "Notes on baking rye bread with sourdough."}, ["sA"]),
    _q("q2", "multi-session", "How many quillfish and how many zorbwheels?",
       {"sD": "I counted four quillfish today.",
        "sE": "Bought two zorbwheels last week.",
        "sF": "Weather was cloudy with some wind."}, ["sD", "sE"]),
    _q("q3_abs", "single-session-user", "What did Ada name her glimmerfox?",
       {"sG": "Talked about taxes.", "sH": "Talked about tea."}, []),
]


@pytest.fixture()
def data_file(tmp_path):
    p = tmp_path / "tiny.json"
    p.write_text(json.dumps(FIXTURE), encoding="utf-8")
    return p


def test_score_question_hand_computed():
    ranked = ["x", "g1", "y", "z", "w", "v", "u", "t", "s", "g2", "r"]
    s = lme.score_question(ranked, ["g1", "g2"], (5, 10))
    assert s["recall_any@5"] == 1.0
    assert s["recall_all@5"] == 0.0  # g2 sits at rank 10
    assert s["recall_all@10"] == 1.0
    dcg = 1 / math.log2(3) + 1 / math.log2(11)
    ideal = 1 / math.log2(2) + 1 / math.log2(3)
    assert s["ndcg@10"] == pytest.approx(dcg / ideal)


def test_score_question_miss_and_perfect():
    miss = lme.score_question(["a", "b"], ["g"], (5,))
    assert miss["recall_any@5"] == 0.0 and miss["ndcg@10"] == 0.0
    top = lme.score_question(["g", "a"], ["g"], (5,))
    assert top["ndcg@10"] == pytest.approx(1.0)


def test_abstention_detected_by_suffix():
    assert lme.is_abstention(FIXTURE[2])
    assert not lme.is_abstention(FIXTURE[0])


def test_build_vault_hides_dataset_ids(tmp_path):
    mapping = lme.build_vault(tmp_path / "q0", FIXTURE[0])
    assert sorted(mapping.values()) == ["sA", "sB", "sC"]
    text = (tmp_path / "q0" / "n000.md").read_text(encoding="utf-8")
    assert "date: 2024-01-01" in text and "session_id: s000" in text
    assert "user: Ada planted" in text
    assert "sA" not in text.replace("Ada", "")


def test_rank_sessions_dedupes_and_ignores_unknown():
    mapping = {"q/n0.md": "a", "q/n1.md": "b"}
    results = [{"path": "q/n1.md"}, {"path": "other.md"}, {"path": "q/n1.md"},
               {"path": "q/n0.md"}]
    assert lme.rank_sessions(results, mapping) == ["b", "a"]


def test_evaluate_end_to_end_and_grouping(data_file):
    out = lme.evaluate(lme.load_dataset(data_file), (5, 10))
    assert out["scored"] == 2
    assert out["abstention_skipped"] == 1
    assert set(out["by_type"]) == {"single-session-user", "multi-session"}
    assert out["by_type"]["single-session-user"]["n"] == 1
    assert out["by_type"]["single-session-user"]["recall_any@5"] == 1.0
    assert out["by_type"]["multi-session"]["recall_all@5"] == 1.0
    assert out["overall"]["recall_any@10"] == 1.0


def test_evaluate_limit(data_file):
    out = lme.evaluate(lme.load_dataset(data_file), (5,), limit=1)
    assert out["scored"] == 1 and out["abstention_skipped"] == 0
    out = lme.evaluate(lme.load_dataset(data_file), (5,), limit=3)
    assert out["scored"] == 2 and out["abstention_skipped"] == 1


def test_load_dataset_rejects_bad_shape(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text(json.dumps([{"question_id": "a"}]), encoding="utf-8")
    with pytest.raises(ValueError):
        lme.load_dataset(p)
    p.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
    with pytest.raises(ValueError):
        lme.load_dataset(p)


def test_main_writes_json_and_never_downloads(data_file, tmp_path, monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("download attempted")

    monkeypatch.setattr(lme, "download", boom)
    out = tmp_path / "res.json"
    rc = lme.main(["--data", str(data_file), "--limit", "3", "--k", "5", "--json", str(out)])
    assert rc == 0
    res = json.loads(out.read_text(encoding="utf-8"))
    assert res["scored"] == 2 and res["ks"] == [5] and res["mode"] == "lexical"
    table = capsys.readouterr().out
    assert "ALL" in table and "abstention questions skipped: 1" in table


def test_download_refuses_non_https(tmp_path):
    with pytest.raises(ValueError):
        lme.download(tmp_path / "x.json", "http://example.com/x.json")


def test_cache_dir_honours_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert lme.cache_dir() == tmp_path / "obsidian-second-brain" / "bench"
