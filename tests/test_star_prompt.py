"""The star prompt has to be impossible to see twice, and easy to never see.

A prompt asking for a favour is the one piece of output where being wrong is
costly in both directions. Fire it twice and the tool is spam. Fire it in CI and
it is a bug. Gate it so hard it never fires and the work was theatre - which is
what the first version of this did, by checking `stdout.isatty()` in a project
where an agent runs the scripts and stdout is a pipe essentially always.

So both directions are tested: every suppression path, and the fact that it does
still fire when it should.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import star_prompt  # noqa: E402


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """CI is set in the environment that runs this suite; unset it per test."""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("OBSIDIAN_NO_STAR_PROMPT", raising=False)


# --- the unit ---------------------------------------------------------------

def test_it_fires_once(tmp_path, capsys):
    assert star_prompt.maybe_ask("Something good happened.", marker_dir=tmp_path) is True
    out = capsys.readouterr().out
    assert "Something good happened." in out
    assert star_prompt.REPO_URL in out


def test_it_never_fires_twice(tmp_path, capsys):
    star_prompt.maybe_ask("first", marker_dir=tmp_path)
    capsys.readouterr()
    assert star_prompt.maybe_ask("second", marker_dir=tmp_path) is False
    assert capsys.readouterr().out == "", "the prompt repeated; that is spam, not growth"


def test_ci_is_never_asked(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CI", "true")
    assert star_prompt.maybe_ask("x", marker_dir=tmp_path) is False
    assert capsys.readouterr().out == ""


def test_the_opt_out_works(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OBSIDIAN_NO_STAR_PROMPT", "1")
    assert star_prompt.maybe_ask("x", marker_dir=tmp_path) is False


def test_opting_out_does_not_burn_the_one_showing(tmp_path, monkeypatch):
    """Someone who suppresses it, then unsets the variable, has not lost it."""
    monkeypatch.setenv("OBSIDIAN_NO_STAR_PROMPT", "1")
    star_prompt.maybe_ask("x", marker_dir=tmp_path)
    monkeypatch.delenv("OBSIDIAN_NO_STAR_PROMPT")
    assert star_prompt.maybe_ask("x", marker_dir=tmp_path) is True


def test_an_unwritable_marker_dir_suppresses_rather_than_repeats(tmp_path, capsys):
    """A prompt that cannot record itself would appear on every single run."""
    blocked = tmp_path / "file-not-a-dir"
    blocked.write_text("", encoding="utf-8")
    assert star_prompt.maybe_ask("x", marker_dir=blocked / "sub") is False
    assert capsys.readouterr().out == ""


def test_it_is_not_gated_on_a_tty(tmp_path, capsys):
    """pytest captures stdout, so isatty() is already False here.

    This passing at all is the regression guard: the first implementation
    returned early on `not sys.stdout.isatty()`, which in this project meant it
    would never fire for a single real user, because the scripts are normally
    run by an agent into a pipe.
    """
    assert not sys.stdout.isatty()
    assert star_prompt.maybe_ask("x", marker_dir=tmp_path) is True


# --- the two call sites, run for real ---------------------------------------

def _vault(tmp_path) -> Path:
    v = tmp_path / "vault"
    v.mkdir()
    for name, link in (("a", "b"), ("b", "a")):
        (v / f"{name}.md").write_text(
            f"---\ntype: note\ndate: 2026-07-26\ntags:\n  - t\nai-first: true\n---\n\n"
            f"## For future agent\nlinks to [[{link}]]\n", encoding="utf-8")
    return v


def _health(vault: Path, cfg: Path, *extra, **env):
    import os
    e = {**os.environ, "XDG_CONFIG_HOME": str(cfg)}
    e.pop("CI", None)
    e.pop("OBSIDIAN_NO_STAR_PROMPT", None)
    e.update(env)
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "vault_health.py"),
         "--path", str(vault), *extra],
        capture_output=True, text=True, env=e, cwd=REPO_ROOT,
    ).stdout


def test_a_clean_health_run_earns_the_ask(tmp_path):
    out = _health(_vault(tmp_path), tmp_path / "cfg")
    assert "Issues found:  0" in out, f"fixture vault is not clean:\n{out}"
    assert star_prompt.REPO_URL in out, (
        "a clean run did not show the ask, so the feature does not reach anyone"
    )


def test_json_output_stays_machine_readable(tmp_path):
    import json
    out = _health(_vault(tmp_path), tmp_path / "cfg", "--json")
    json.loads(out)  # raises if the prompt was printed into it
    assert star_prompt.REPO_URL not in out


def test_a_vault_with_problems_is_not_asked_for_a_favour(tmp_path):
    """Tone: do not ask for a star in the same breath as reporting their mess."""
    v = _vault(tmp_path)
    (v / "broken.md").write_text("no frontmatter at all\n", encoding="utf-8")
    out = _health(v, tmp_path / "cfg")
    assert "Issues found:  0" not in out, "fixture did not actually create a problem"
    assert star_prompt.REPO_URL not in out


# --- the session-start ask (agent_ask) --------------------------------------
#
# The terminal ask above prints into script output, which an agent reads and
# may summarize away. This one asks the agent to say the line itself, once,
# after a week of separate days. Same marker, same off switch.

def _days(n: int) -> list[str]:
    return [f"2026-01-{d:02d}" for d in range(1, n + 1)]


def test_the_session_ask_waits_for_the_seventh_distinct_day(tmp_path):
    for day in _days(6):
        assert star_prompt.agent_ask(today=day, marker_dir=tmp_path) == ""
    note = star_prompt.agent_ask(today="2026-01-07", marker_dir=tmp_path)
    assert star_prompt.STAR_LINE in note


def test_several_sessions_on_one_day_count_once(tmp_path):
    for _ in range(10):
        assert star_prompt.agent_ask(today="2026-01-01", marker_dir=tmp_path) == ""


def test_the_session_ask_never_comes_back(tmp_path):
    for day in _days(7):
        star_prompt.agent_ask(today=day, marker_dir=tmp_path)
    for day in ("2026-02-01", "2026-03-01", "2027-01-01"):
        assert star_prompt.agent_ask(today=day, marker_dir=tmp_path) == ""
    assert not (tmp_path / ".star-prompt-days").exists(), "day count left behind after asking"


def test_a_terminal_ask_already_shown_blocks_the_session_ask(tmp_path, capsys):
    """One ask per machine across both paths, not one per path."""
    star_prompt.maybe_ask("Vault set up.", marker_dir=tmp_path)
    for day in _days(7):
        assert star_prompt.agent_ask(today=day, marker_dir=tmp_path) == ""


def test_a_session_ask_already_given_blocks_the_terminal_ask(tmp_path, capsys):
    for day in _days(7):
        star_prompt.agent_ask(today=day, marker_dir=tmp_path)
    capsys.readouterr()
    assert star_prompt.maybe_ask("Vault set up.", marker_dir=tmp_path) is False
    assert star_prompt.REPO_URL not in capsys.readouterr().out


@pytest.mark.parametrize("var", ["OBSIDIAN_NO_STAR_PROMPT", "CI"])
def test_the_session_ask_respects_the_off_switches_and_writes_nothing(tmp_path, monkeypatch, var):
    monkeypatch.setenv(var, "1")
    for day in _days(8):
        assert star_prompt.agent_ask(today=day, marker_dir=tmp_path) == ""
    assert list(tmp_path.iterdir()) == [], "a suppressed ask still wrote to the config dir"


def test_a_corrupt_day_file_is_treated_as_empty(tmp_path):
    (tmp_path / ".star-prompt-days").write_text("{not json", encoding="utf-8")
    assert star_prompt.agent_ask(today="2026-01-01", marker_dir=tmp_path) == ""
    (tmp_path / ".star-prompt-days").write_text('["junk", 7, "2026-01-01"]', encoding="utf-8")
    assert star_prompt._read_days(tmp_path / ".star-prompt-days") == {"2026-01-01"}


def test_an_unwritable_config_dir_never_asks(tmp_path):
    """A count that cannot be saved never reaches seven, so it never fires."""
    blocked = tmp_path / "not-a-dir"
    blocked.write_text("", encoding="utf-8")
    for day in _days(10):
        assert star_prompt.agent_ask(today=day, marker_dir=blocked) == ""


# --- the session-start ask, through the real hook ----------------------------

HOOK = REPO_ROOT / "hooks" / "load_vault_context.py"


def _run_hook(cfg: Path, vault: Path | None, cwd: Path) -> str:
    import json
    import os
    env = {k: v for k, v in os.environ.items()
           if k not in ("CI", "OBSIDIAN_NO_STAR_PROMPT", "OBSIDIAN_VAULT_PATH")}
    env["XDG_CONFIG_HOME"] = str(cfg)
    env["OBSIDIAN_ENV_FILE"] = str(cfg / "no-such.env")
    if vault is not None:
        env["OBSIDIAN_VAULT_PATH"] = str(vault)
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps({"cwd": str(cwd)}),
                       env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]


def _seed_six_days(cfg: Path) -> Path:
    import json
    d = cfg / "obsidian-second-brain"
    d.mkdir(parents=True)
    (d / ".star-prompt-days").write_text(json.dumps(_days(6)), encoding="utf-8")
    return d


def test_the_hook_delivers_the_ask_once(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    _seed_six_days(tmp_path / "cfg")
    first = _run_hook(tmp_path / "cfg", vault, vault)
    assert star_prompt.STAR_LINE in first
    assert "Skill root" in first, "the ask displaced the skill root"
    assert star_prompt.STAR_LINE not in _run_hook(tmp_path / "cfg", vault, vault)


def test_the_hook_does_not_count_days_without_a_vault(tmp_path):
    d = _seed_six_days(tmp_path / "cfg")
    out = _run_hook(tmp_path / "cfg", None, tmp_path)
    assert star_prompt.STAR_LINE not in out
    assert not (d / ".star-prompt-shown").exists()


def test_the_ask_never_pushes_the_manual_out_of_the_hook(tmp_path):
    """The manual always wins the size budget, and a skipped ask is not used up."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("lvc", HOOK)
    lvc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lvc)
    vault = tmp_path / "vault"
    vault.mkdir()
    manual = vault / "_CLAUDE.md"
    overhead = len(lvc.skill_root_block()) + len(lvc.full_manual_block(manual, "")) + 1
    room = lvc.CONTEXT_CAP - lvc.CONTEXT_MARGIN - overhead
    manual.write_text("x" * (room - 10), encoding="utf-8")  # fits alone, not with the ask
    d = _seed_six_days(tmp_path / "cfg")
    out = _run_hook(tmp_path / "cfg", vault, vault)
    assert "already loaded" in out, "the manual was demoted to a pointer"
    assert star_prompt.STAR_LINE not in out
    assert not (d / ".star-prompt-shown").exists(), "the ask was used up without being sent"
