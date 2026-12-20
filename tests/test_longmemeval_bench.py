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
            [{"role": "user", "content": sessions[s], "has_answer": s in gold},
             {"role": "assistant", "content": "ok", "has_answer": False}]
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
    # Official weights: rank 1 and rank 2 count in full, rank r >= 2 is / log2(r).
    dcg = 1.0 + 1 / math.log2(10)
    ideal = 1.0 + 1.0
    assert s["ndcg@10"] == pytest.approx(dcg / ideal)
    # A single gold session at rank 2 still scores a full 1.0, as in the official code.
    assert lme.score_question(["a", "g"], ["g"], (5,))["ndcg@10"] == pytest.approx(1.0)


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


# -- official protocol, splits and streaming ----------------------------------


def test_iter_dataset_streams_in_small_chunks(tmp_path, monkeypatch):
    monkeypatch.setattr(lme, "_CHUNK", 7)  # force many partial reads
    p = tmp_path / "spaced.json"
    p.write_text(" [\n " + ",\n  ".join(json.dumps(q) for q in FIXTURE) + " \n] \n",
                 encoding="utf-8")
    assert list(lme.iter_dataset(p)) == FIXTURE
    p.write_text("[]", encoding="utf-8")
    assert list(lme.iter_dataset(p)) == []


def test_iter_dataset_rejects_truncated_and_trailing_text(tmp_path, monkeypatch):
    monkeypatch.setattr(lme, "_CHUNK", 5)
    full = json.dumps(FIXTURE)
    p = tmp_path / "cut.json"
    p.write_text(full[: len(full) // 2], encoding="utf-8")
    with pytest.raises(ValueError):
        list(lme.iter_dataset(p))
    p.write_text(full[:-1] + " junk]", encoding="utf-8")
    with pytest.raises(ValueError):
        list(lme.iter_dataset(p))


def test_official_notes_hold_only_user_turns(tmp_path):
    q = FIXTURE[0]
    mapping = lme.build_vault(tmp_path / "v", q, user_only=True)
    text = (tmp_path / next(iter(mapping))).read_text(encoding="utf-8")
    assert "marigold" in text or "bicycle" in text or "rye" in text
    assert "ok" not in text.split("---", 2)[2] and "user:" not in text
    mapping = lme.build_vault(tmp_path / "w", q, user_only=False)
    text = (tmp_path / next(iter(mapping))).read_text(encoding="utf-8")
    assert "assistant: ok" in text


def _relabel(q, drop):
    """Copy of q where session `drop` loses its user has_answer mark."""
    q = json.loads(json.dumps(q))
    i = q["haystack_session_ids"].index(drop)
    for turn in q["haystack_sessions"][i]:
        turn["has_answer"] = False
    return q


def test_official_gold_needs_a_user_has_answer_turn():
    q2 = _relabel(FIXTURE[1], "sE")  # sE stays in answer_session_ids, loses its mark
    assert lme.user_evidence_ids(q2) == {"sD"}
    assert lme.gold_sessions(q2, "official") == ["sD"]
    assert lme.gold_sessions(q2, "osb") == ["sD", "sE"]
    official = lme.evaluate([q2], (5,))
    osb = lme.evaluate([q2], (5,), protocol="osb")
    assert official["scored"] == 1 and osb["scored"] == 1
    assert official["protocol"] == "official" and osb["protocol"] == "osb"


def test_official_skips_questions_with_no_user_evidence():
    q1 = _relabel(FIXTURE[0], "sA")
    official = lme.evaluate([q1, FIXTURE[1]], (5,))
    assert official["scored"] == 1 and official["no_user_evidence_skipped"] == 1
    osb = lme.evaluate([q1, FIXTURE[1]], (5,), protocol="osb")
    assert osb["scored"] == 2 and osb["no_user_evidence_skipped"] == 0


def test_evaluate_rejects_unknown_protocol():
    with pytest.raises(ValueError):
        lme.evaluate(FIXTURE, (5,), protocol="lenient")


def test_split_m_downloads_the_m_file(tmp_path, monkeypatch):
    seen = {}

    def fake_download(dest, url):
        seen["dest"], seen["url"] = dest, url
        raise SystemExit(0)

    monkeypatch.setattr(lme, "download", fake_download)
    monkeypatch.setattr(lme, "cache_dir", lambda: tmp_path)
    with pytest.raises(SystemExit):
        lme.main(["--split", "m"])
    assert seen["url"].endswith("/longmemeval_m_cleaned.json")
    assert seen["dest"] == tmp_path / "longmemeval_m_cleaned.json"


def test_table_leads_with_the_official_headline(data_file, capsys):
    lme.main(["--data", str(data_file), "--k", "5"])
    head = capsys.readouterr().out.splitlines()[0]
    assert head.index("recall_all@5") < head.index("ndcg@10") < head.index("recall_any@5")


# --- embedding modes, with a fake embedder: no Ollama, no network -----------------

def _fake_vec(text, *_, **__):
    """Bag of words hashed into 64 dims: enough for a word overlap to show as meaning."""
    import zlib
    v = [0.0] * 64
    for w in "".join(c.lower() if c.isalnum() else " " for c in str(text)).split():
        v[zlib.crc32(w.encode()) % 64] += 1.0
    return v


@pytest.fixture()
def fake_embed(monkeypatch):
    calls = []

    def embed(text, *a, **k):
        calls.append(text)
        return _fake_vec(text)

    monkeypatch.setattr(lme.semantic_search, "embed", embed)
    monkeypatch.setattr(lme.vault_ops, "_embed_query", lambda text, model=None: _fake_vec(text))
    return calls


@pytest.mark.parametrize("mode", ["semantic", "default"])
def test_embedding_modes_end_to_end(data_file, fake_embed, mode):
    s = lme.evaluate(lme.load_dataset(data_file), (5,), mode=mode)
    assert s["mode"] == mode
    assert s["scored"] == 2
    assert s["notes_not_embedded"] == 0
    assert s["by_type"]["single-session-user"]["recall_all@5"] == 1.0
    if mode == "default":
        assert s["semantic_fallbacks"] == 0


def test_vector_cache_reuses_recurring_sessions(data_file, fake_embed):
    cache = lme.VectorCache(None)
    lme.evaluate(lme.load_dataset(data_file), (5,), mode="semantic", cache=cache)
    first = len(fake_embed)
    assert first > 0
    lme.evaluate(lme.load_dataset(data_file), (5,), mode="semantic", cache=cache)
    # Only the question embeddings run again; every note vector comes from the cache.
    assert len(fake_embed) - first == 2
    assert cache.misses == cache.hits


def test_vector_cache_on_disk_round_trip_and_torn_line(tmp_path):
    path = tmp_path / "vectors.jsonl"
    cache = lme.VectorCache(path)
    cache.put("k1", [[0.5, -1.25, 2.0]])
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"k": "k2", "v": ["AAA')  # an interrupted write
    again = lme.VectorCache(path)
    assert again.get("k1") == [[0.5, -1.25, 2.0]]
    assert again.get("k2") is None


def test_content_names_hide_dataset_ids_and_stay_stable(tmp_path):
    q = FIXTURE[0]
    a = lme.build_vault(tmp_path / "a", q, user_only=True, name_by_content=True)
    b = lme.build_vault(tmp_path / "b", dict(q, haystack_session_ids=q["haystack_session_ids"][::-1],
                                             haystack_sessions=q["haystack_sessions"][::-1]),
                        user_only=True, name_by_content=True)
    names = sorted(p.split("/")[1] for p in a)
    assert names == sorted(p.split("/")[1] for p in b)  # position does not change the name
    for name in names:
        assert name.startswith("h") and "sA" not in name and "answer" not in name


def test_evaluate_rejects_unknown_mode(data_file):
    with pytest.raises(ValueError):
        lme.evaluate(lme.load_dataset(data_file), (5,), mode="bogus")
