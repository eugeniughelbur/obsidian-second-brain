"""Smoke tests for the two highest-risk subsystems: the adapter build pipeline
and the vault health checker. Both run the real scripts via subprocess. CI
installs only the small dependency list in .github/workflows/ci.yml (pytest,
requests, pyyaml, python-dotenv) - keep that list in sync with what these
tests exercise.

Adapted from the test added by the bmassenz fork (the only fork that shipped
any automated test). See FORK_INSIGHTS.md items #47/#48.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from _bash import BASH

REPO_ROOT = Path(__file__).resolve().parents[1]


def _json_from_stdout(stdout: str) -> dict:
    """vault_health.py prints a couple of human-readable lines before the JSON
    payload even in --json mode. Scan for the first line that opens the object."""
    lines = stdout.splitlines()
    for index, line in enumerate(lines):
        if line.strip() == "{":
            return json.loads("\n".join(lines[index:]))
    raise AssertionError(f"JSON payload not found in stdout:\n{stdout}")


def test_codex_cli_build_generates_expected_files():
    """The codex-cli adapter must emit the AGENTS.md manual and one native Codex
    Agent Skill per command (.agents/skills/<name>/SKILL.md). This guards the
    adapter pipeline that every command change depends on."""
    result = subprocess.run(
        [BASH, "scripts/build.sh", "--platform", "codex-cli"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    assert result.returncode == 0, result.stderr
    assert (REPO_ROOT / "dist/codex-cli/AGENTS.md").is_file()
    skill = REPO_ROOT / "dist/codex-cli/.agents/skills/obsidian-save/SKILL.md"
    assert skill.is_file()
    # Native skills require discovery frontmatter plus the complete command body.
    content = skill.read_text(encoding="utf-8")
    head = content[:400]
    assert "name: obsidian-save" in head
    assert "description:" in head
    assert "Triggers: save this" in head
    assert "Use the obsidian-second-brain skill. Execute `/obsidian-save`:" in content
    # Calendar depends on a Claude-only MCP and is explicitly excluded from Codex.
    assert not (REPO_ROOT / "dist/codex-cli/.agents/skills/obsidian-calendar").exists()


def test_hermes_build_generates_native_skills():
    """The hermes adapter must emit one native Hermes skill per command at
    skills/<category>/<name>/SKILL.md, with the required frontmatter Hermes
    needs to load it (name, description, version, author, license)."""
    result = subprocess.run(
        [BASH, "scripts/build.sh", "--platform", "hermes"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    assert result.returncode == 0, result.stderr
    skill = REPO_ROOT / "dist/hermes/skills/vault/obsidian-save/SKILL.md"
    assert skill.is_file()
    head = skill.read_text(encoding="utf-8")[:500]
    for field in ("name: obsidian-save", "description:", "version:", "author:", "license:"):
        assert field in head, field
    # Calendar/scheduled commands are Claude-only and must not leak to Hermes.
    assert not (REPO_ROOT / "dist/hermes/skills/vault/obsidian-calendar").exists()

    # Scheduled agents emit as opt-in blueprint skills under optional-skills/
    # (not auto-armed skills/), each carrying a cron schedule.
    nightly = REPO_ROOT / "dist/hermes/optional-skills/obsidian-nightly/SKILL.md"
    assert nightly.is_file()
    blueprint = nightly.read_text(encoding="utf-8")
    assert "blueprint:" in blueprint
    assert 'schedule: "0 22 * * *"' in blueprint
    # The opt-in arming surface, not the auto-loaded one.
    assert not (REPO_ROOT / "dist/hermes/skills/scheduled").exists()

    # #190: the blueprints are hand-written here rather than derived from
    # commands/, so they drifted out of the folder-map sweep. A hardcoded wiki/
    # path is three tool failures a night on an Obsidian-style vault, with no
    # interactive user around to notice.
    # Naming `wiki/entities/` is fine and expected - as the wiki-style *default*,
    # beside its Obsidian-style alias. What breaks an Obsidian vault is scanning it
    # unconditionally, so the negative check is the bare imperative, not the path.
    assert "references/folder-map.md" in blueprint
    for alias in ("People/", "Knowledge/"):
        assert alias in blueprint, alias
    for unconditional in ("Scan `wiki/entities/`", "create `wiki/concepts/Synthesis"):
        assert unconditional not in blueprint, unconditional

    # #191: cron jobs are armed with --workdir <vault> and this adapter's own
    # INSTALL.md points Hermes at the vault, so the working directory is never
    # the skill root. Every Python invocation has to name the root itself.
    health = REPO_ROOT / "dist/hermes/optional-skills/obsidian-health-check/SKILL.md"
    health_text = health.read_text(encoding="utf-8")
    # Anchored on "Run:" so the blueprint stays free to *name* the broken form
    # when explaining why the flag is there.
    assert "Run: `uv run --directory" in health_text
    assert "Run: `uv run -m scripts." not in health_text
    # A quoted tilde does not expand, so `--directory "~/..."` would hand uv a
    # literal `~` directory. $HOME survives the double quotes commands write.
    for md in (REPO_ROOT / "dist/hermes").rglob("*.md"):
        text = md.read_text(encoding="utf-8", errors="ignore")
        assert '--directory "."' not in text, md
        assert '--directory "~' not in text, md
    hooks_doc = REPO_ROOT / "dist/hermes/HOOKS.md"
    assert hooks_doc.is_file()
    # The on_session_finalize lifecycle hook (PostCompact analog) and its config ship.
    assert (REPO_ROOT / "dist/hermes/hooks/obsidian-hermes-session-end.sh").is_file()
    assert (REPO_ROOT / "dist/hermes/hooks/hermes-hooks.config.example.yaml").is_file()
    hooks_text = hooks_doc.read_text(encoding="utf-8")
    assert "on_session_finalize" in hooks_text
    # The docs say when the event fires per surface (#374): a one-shot run only
    # after the gateway closes its idle session, possibly after the orphan grace.
    # The install has to reach a hook that runs inside the gateway: it never sees
    # the caller's shell exports and skips a hook nobody consented to, both
    # without an error.
    assert "sessions.orphan_end_grace_s" in hooks_text
    assert "#374" in hooks_text
    assert "~/.hermes/.env" in hooks_text
    assert "--accept-hooks" in hooks_text
    assert "then: export OBSIDIAN_VAULT_PATH" not in hooks_text
    # Blueprints never arm on install (#134): the docs must teach explicit arming.
    assert "hermes cron create" in hooks_text
    assert "arms as soon as" not in hooks_text
    install_text = (REPO_ROOT / "dist/hermes/INSTALL.md").read_text(encoding="utf-8")
    assert "~/.hermes/optional-skills" not in install_text
    assert "hermes cron create" in install_text


def test_pi_build_generates_package():
    """The pi adapter must emit a valid Pi package: package.json with pi
    prompts/skills entries, prompt templates with frontmatter, and a discovery
    skill with valid Agent Skills frontmatter."""
    result = subprocess.run(
        [BASH, "scripts/build.sh", "--platform", "pi"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    assert result.returncode == 0, result.stderr

    package_json = REPO_ROOT / "dist/pi/package.json"
    assert package_json.is_file()
    manifest = json.loads(package_json.read_text(encoding="utf-8"))
    assert manifest["name"] == "obsidian-second-brain-pi"
    assert ".pi/prompts" in manifest.get("pi", {}).get("prompts", [])
    assert ".pi/skills" in manifest.get("pi", {}).get("skills", [])

    prompt = REPO_ROOT / "dist/pi/.pi/prompts/obsidian-save.md"
    assert prompt.is_file()
    head = prompt.read_text(encoding="utf-8")[:300]
    assert "---" in head
    assert "description:" in head

    skill = REPO_ROOT / "dist/pi/.pi/skills/obsidian-second-brain/SKILL.md"
    assert skill.is_file()
    skill_head = skill.read_text(encoding="utf-8")[:400]
    assert "name: obsidian-second-brain" in skill_head
    assert "description:" in skill_head

    # Paths should be rewritten for the Pi layout, not left pointing at Claude.
    prompt_body = prompt.read_text(encoding="utf-8")
    assert "~/.claude/skills/obsidian-second-brain" not in prompt_body
    assert ".pi/skills/obsidian-second-brain" in prompt_body


def test_agent_skills_build_generates_spec_compliant_tree():
    """The agent-skills adapter must emit one spec-compliant Agent Skills tree
    that Antigravity / Codex CLI / OpenCode all read from `.agents/skills/`:
    skills/<name>/SKILL.md per command plus the shared obsidian-core engine
    skill, with NO root SKILL.md (which would shadow the nested skills)."""
    result = subprocess.run(
        [BASH, "scripts/build.sh", "--platform", "agent-skills"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    assert result.returncode == 0, result.stderr

    skills_dir = REPO_ROOT / "dist/agent-skills/skills"
    assert skills_dir.is_dir()
    # A root SKILL.md shadows every nested skill in skills.sh discovery.
    assert not (REPO_ROOT / "dist/agent-skills/SKILL.md").exists()

    # A command skill: spec-minimal frontmatter, self-sufficiency preamble, the
    # full command body, and the embedded write spec.
    save = skills_dir / "obsidian-save/SKILL.md"
    assert save.is_file()
    save_text = save.read_text(encoding="utf-8")
    head = save_text[:600]
    assert "name: obsidian-save" in head
    assert "description:" in head
    assert "Triggers: save this" in head
    # Capture-type commands carry the proactive selection policy.
    assert "Use proactively" in head
    assert "$OBSIDIAN_VAULT_PATH" in save_text
    assert "Use the obsidian-second-brain skill. Execute `/obsidian-save`:" in save_text
    assert "## AI-first vault rule (embedded)" in save_text
    assert "## For future agent" in save_text

    # Non-capture commands get the explicit-only policy, not the proactive one.
    research = (skills_dir / "research/SKILL.md").read_text(encoding="utf-8")
    assert "Use only when the user explicitly asks" in research
    assert "Use proactively" not in research
    # SKILL_ROOT is rewritten to the installed obsidian-core location.
    assert "SKILL_ROOT" not in research
    assert 'uv run --directory ".agents/skills/obsidian-core"' in research

    # The shared engine skill ships references, scripts, and its uv project.
    core = skills_dir / "obsidian-core"
    assert (core / "SKILL.md").is_file()
    assert (core / "pyproject.toml").is_file()
    assert (core / "references/ai-first-rules.md").is_file()
    assert (core / "scripts").is_dir()
    assert (core / "hooks/validate-ai-first.sh").is_file()
    # Only the validator script ships; Claude Code hook registrations must not leak.
    for claude_only in ("hooks.json", "load_vault_context.sh", "obsidian-bg-agent.sh"):
        assert not (core / "hooks" / claude_only).exists()

    # Calendar depends on a Claude-only MCP and is excluded from this build.
    assert not (skills_dir / "obsidian-calendar").exists()

    # Install docs cover both the skills.sh path and the manual fallback.
    install_text = (REPO_ROOT / "dist/agent-skills/INSTALL.md").read_text(encoding="utf-8")
    assert "npx skills add" in install_text
    assert "cp -R dist/agent-skills/skills/." in install_text
    assert (REPO_ROOT / "dist/agent-skills/global-rule-snippet.md").is_file()


def test_grok_bot_build_generates_mcp_backed_skills():
    """The grok-bot adapter must emit skills/<name>/SKILL.md per command plus
    the shared obsidian-core engine skill, designed for Grok Bot / Sand with
    the user-obsidian-second-brain MCP server providing vault I/O."""
    result = subprocess.run(
        [BASH, "scripts/build.sh", "--platform", "grok-bot"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    assert result.returncode == 0, result.stderr

    skills_dir = REPO_ROOT / "dist/grok-bot/skills"
    assert skills_dir.is_dir()

    # A command skill: frontmatter with name + description, MCP preamble, the
    # full command body, and the embedded write spec.
    save = skills_dir / "obsidian-save/SKILL.md"
    assert save.is_file()
    save_text = save.read_text(encoding="utf-8")
    head = save_text[:1000]
    assert "name: obsidian-save" in head
    assert "description:" in head
    assert "Triggers: save this" in head
    assert "Use proactively" in head
    # MCP instructions must be present
    assert "user-obsidian-second-brain" in save_text
    assert "obsidian_search" in save_text
    assert "obsidian_save_note" in save_text
    assert "obsidian_validate_note" in save_text
    # Command body must be present, not just preamble
    assert "Run obsidian-save" in save_text or "obsidian-save:" in save_text
    assert "Scan the entire conversation" in save_text
    assert "Group items by type" in save_text
    assert "call obsidian_read_note" in save_text or "obsidian_read_note(" in save_text
    # No Claude-specific language
    assert "Execute `/obsidian-save`" not in save_text
    assert "Spawn parallel subagents" not in save_text
    # No filesystem Read/Write language (should be MCP calls)
    assert "Read `" not in save_text[:2000] or "call obsidian_read_note" in save_text
    assert "## AI-first vault rule (embedded)" in save_text

    # Non-capture commands get the explicit-only policy.
    research = (skills_dir / "research/SKILL.md").read_text(encoding="utf-8")
    assert "Use only when the user explicitly asks" in research
    assert "Use proactively" not in research
    # Command body must be present
    assert "research" in research.lower()
    assert len(research) > 2000, "research skill body is suspiciously short"

    # The shared engine skill ships references, scripts, and its uv project.
    core = skills_dir / "obsidian-core"
    assert (core / "SKILL.md").is_file()
    assert (core / "pyproject.toml").is_file()
    assert (core / "references/ai-first-rules.md").is_file()
    assert (core / "scripts").is_dir()
    assert (core / "hooks/validate-ai-first.sh").is_file()
    # Only the validator script ships; Claude Code hook registrations must not leak.
    for claude_only in ("hooks.json", "load_vault_context.sh", "obsidian-bg-agent.sh"):
        assert not (core / "hooks" / claude_only).exists()

    # Calendar depends on a Claude-only MCP and is excluded from this build.
    assert not (skills_dir / "obsidian-calendar").exists()

    # Install docs explain the MCP + skills model.
    install_text = (REPO_ROOT / "dist/grok-bot/INSTALL.md").read_text(encoding="utf-8")
    assert "user-obsidian-second-brain" in install_text
    assert "MCP server" in install_text or "MCP is the I/O layer" in install_text
    # Should NOT hardcode .agents/skills/ as the install path
    assert "Grok Bot and Sand load skills from the workspace `.agents/skills/` directory" not in install_text
    # Should explain workflows are invoked with / or @
    assert "invoked with `/` or `@`" in install_text or "invoke by name" in install_text
    # Grok Bot has no hooks.
    assert "no hook runtime" in install_text.lower() or "no hooks" in install_text.lower()


def test_vault_health_json_reports_clean_linked_vault(tmp_path):
    """A minimal two-note vault with reciprocal wikilinks should report zero
    issues: no orphans, no broken links, no missing frontmatter."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Home.md").write_text(
        "# Home\n\nSee [[Project Alpha]].\n",
        encoding="utf-8",
    )
    (vault / "Project Alpha.md").write_text(
        "---\n"
        "type: project\n"
        "aliases:\n"
        "  - Project Alpha\n"
        "---\n"
        "# Project Alpha\n\nBack to [[Home]].\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, "scripts/vault_health.py", "--path", str(vault), "--json"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    payload = _json_from_stdout(result.stdout)
    assert payload["total_notes"] == 2
    assert payload["total_issues"] == 0
    assert payload["counts"]["Wanted notes"] == 0
    assert payload["counts"]["Orphans"] == 0


def test_substitution_check_passes_on_repo():
    """The repo source must be free of banned substitution characters in prose
    (the CI gate). Characters inside code fences/spans are allowed."""
    result = subprocess.run(
        [sys.executable, "scripts/sweep_non_ascii.py", "--check"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_substitution_check_reads_git_paths_as_utf8(tmp_path, monkeypatch, capsys):
    """Force the Windows cp936 default for implicit text reads even on UTF-8 CI (#515)."""
    from scripts import sweep_non_ascii

    monkeypatch.chdir(tmp_path)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(key, raising=False)
    note = tmp_path / "笔记.md"
    note.write_text("a\u2014b\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "add", "-N", "--", note.name], check=True)

    run = subprocess.run

    def cp936_run(*args, **kwargs):
        if kwargs.get("text") and not kwargs.get("encoding"):
            kwargs["encoding"] = "cp936"
        return run(*args, **kwargs)

    monkeypatch.setattr(sys, "argv", ["sweep_non_ascii.py", "--check"])
    monkeypatch.setattr(subprocess, "run", cp936_run)
    assert sweep_non_ascii.main() == 1
    out, err = capsys.readouterr()
    assert note.name in out and "CHECK FAILED" in out, err


def test_substitution_check_rejects_invalid_git_paths(monkeypatch, capsys):
    from scripts import sweep_non_ascii

    result = subprocess.CompletedProcess(["git"], 0, stdout=b"\xff.md\0")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: result)
    monkeypatch.setattr(sys, "argv", ["sweep_non_ascii.py", "--check"])
    assert sweep_non_ascii.main() == 1
    out, err = capsys.readouterr()
    assert "utf-8" in err and "CHECK PASSED" not in out


def test_substitution_check_fails_when_git_cannot_list_files(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "missing"))
    result = subprocess.run(
        [sys.executable, "scripts/sweep_non_ascii.py", "--check"],
        cwd=REPO_ROOT, capture_output=True, encoding="utf-8",
    )
    assert result.returncode != 0
    assert "git ls-files" in result.stderr and "CHECK PASSED" not in result.stdout


def test_substitution_check_flags_prose_em_dash(tmp_path, monkeypatch):
    """--check must fail (exit 1) when a banned character appears in prose, and
    must NOT fail when it only appears inside an inline code span."""
    # Build the em-dash from its code point: the gate scans .py files too.
    em = "\u2014"
    # An older Windows pipe cannot encode the filename in the diagnostic.
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    bad = tmp_path / "笔记.md"
    bad.write_text(f"A prose line with an em{em}dash.\n", encoding="utf-8")
    flagged = subprocess.run(
        [sys.executable, "scripts/sweep_non_ascii.py", "--check", str(bad)],
        cwd=REPO_ROOT, check=False, capture_output=True, encoding="utf-8",
    )
    assert flagged.returncode == 1, flagged.stdout
    assert bad.name in flagged.stdout

    ok = tmp_path / "ok.md"
    ok.write_text(f"A filename in code: `2026-01-01 {em} note.md` is fine.\n", encoding="utf-8")
    passed = subprocess.run(
        [sys.executable, "scripts/sweep_non_ascii.py", "--check", str(ok)],
        cwd=REPO_ROOT, check=False, capture_output=True, encoding="utf-8",
    )
    assert passed.returncode == 0, passed.stdout


def test_health_normalizes_dashes_in_links(tmp_path):
    """Regression for #63: a wikilink written with a regular hyphen must resolve
    against a filename written with an em-dash (the #31 behavior). The non-ASCII
    sweep once rewrote _normalize_dashes()'s operands into ASCII hyphens, turning
    it into a no-op; this locks the behavior so an automated pass cannot silently
    undo it again. Em-dash built from its code point so this source stays ASCII."""
    em = "\u2014"
    (tmp_path / f"2026-05-22 {em} Learnings Review.md").write_text(
        "---\ntype: concept\n---\n# Learnings Review\n\nBack to [[Home]].\n",
        encoding="utf-8",
    )
    (tmp_path / "Home.md").write_text(
        "# Home\n\nSee [[2026-05-22 - Learnings Review]].\n", encoding="utf-8"
    )
    result = subprocess.run(
        [sys.executable, "scripts/vault_health.py", "--path", str(tmp_path), "--json"],
        cwd=REPO_ROOT, check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"wanted_note"' not in result.stdout, (
        "hyphen-written link to em-dash filename was counted as a wanted note:\n" + result.stdout
    )


def _run_health_json(tmp_path):
    """Run vault_health.py --json and return the parsed result (skips the stdout header)."""
    result = subprocess.run(
        [sys.executable, "scripts/vault_health.py", "--path", str(tmp_path), "--json"],
        cwd=REPO_ROOT, check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout[result.stdout.index("{"):])


def test_health_duplicates_exempt_dated_series(tmp_path):
    """Issue #82: dated-series notes that share a descriptive title (a weekly
    review every Friday) must NOT be flagged as duplicates, but two genuinely
    same-named notes in normal folders still are."""
    reviews = tmp_path / "Reviews"
    reviews.mkdir()
    for d in ("2026-06-19", "2026-06-26"):
        (reviews / f"{d} - Weekly Review.md").write_text(
            f"---\ntype: review\n---\n# Weekly Review\nWeek of {d}.\n", encoding="utf-8"
        )
    # A real cross-folder duplicate with near-identical content.
    (tmp_path / "A").mkdir()
    (tmp_path / "B").mkdir()
    body = "---\ntype: note\n---\n# Onboarding\nStep one, step two, step three.\n"
    (tmp_path / "A" / "Onboarding.md").write_text(body, encoding="utf-8")
    (tmp_path / "B" / "Onboarding.md").write_text(body, encoding="utf-8")

    data = _run_health_json(tmp_path)
    dup_msgs = [i["message"] for i in data["issues"] if i["type"] == "duplicate"]
    assert not any("weekly review" in m.lower() for m in dup_msgs), dup_msgs
    assert any("onboarding" in m.lower() for m in dup_msgs), dup_msgs


def test_health_excludes_export_bundle(tmp_path):
    """Issue #82 follow-up: the OKF export bundle (_export/) is a full copy of the
    vault, so scanning it made every note a duplicate of its export twin. _export
    must be excluded - the note and its copy should not be flagged or counted."""
    (tmp_path / "wiki").mkdir()
    (tmp_path / "_export" / "okf" / "wiki").mkdir(parents=True)
    body = "---\ntype: note\n---\n# Spec\nThe spec body.\n"
    (tmp_path / "wiki" / "Spec.md").write_text(body, encoding="utf-8")
    (tmp_path / "_export" / "okf" / "wiki" / "Spec.md").write_text(body, encoding="utf-8")

    data = _run_health_json(tmp_path)
    assert data["total_notes"] == 1, data["total_notes"]
    assert not [i for i in data["issues"] if i["type"] == "duplicate"]


def test_health_excludes_codex_support_directories(tmp_path):
    """Generated Codex skills and references are runtime support files, not vault
    notes. Scanning them pollutes every health metric with duplicate/orphan noise."""
    (tmp_path / ".agents" / "skills" / "demo").mkdir(parents=True)
    (tmp_path / ".codex" / "references").mkdir(parents=True)
    (tmp_path / "Templates").mkdir()
    (tmp_path / ".agents" / "skills" / "demo" / "SKILL.md").write_text(
        "# Demo skill\n\nUse [[Missing Skill Example]].\n", encoding="utf-8"
    )
    (tmp_path / ".codex" / "references" / "Rules.md").write_text(
        "# Rules\n\nUse [[Missing Reference Example]].\n", encoding="utf-8"
    )
    (tmp_path / "AGENTS.md").write_text("# Runtime manual\n", encoding="utf-8")
    (tmp_path / "INSTALL.md").write_text("# Install hint\n", encoding="utf-8")
    (tmp_path / "Templates" / "Daily Note.md").write_text(
        "# Daily template\n", encoding="utf-8"
    )
    (tmp_path / "Home.md").write_text(
        "---\ndate: 2026-07-10\ntype: home\ntags: [home]\nai-first: true\n---\n"
        "## For future agent\nThis is the test vault home.\n\n"
        "# Home\n\nUse [[Templates/Daily Note]].\n",
        encoding="utf-8",
    )

    data = _run_health_json(tmp_path)
    assert data["total_notes"] == 1, data["total_notes"]
    assert data["counts"]["Wanted notes"] == 0, data["issues"]


def test_health_wanted_notes_ignore_code_examples(tmp_path):
    """Issue #82: example wikilinks inside code fences / inline code must not be
    counted; a real link to an unwritten note still is (reported as a wanted note)."""
    (tmp_path / "Doc.md").write_text(
        "---\ntype: note\n---\n# Doc\n\n"
        "Use a link like ```\n[[Related Project]]\n``` or inline `[[Placeholder]]`.\n\n"
        "But this real one dangles: [[Nonexistent Target]].\n",
        encoding="utf-8",
    )
    data = _run_health_json(tmp_path)
    wanted = [i["message"] for i in data["issues"] if i["type"] == "wanted_note"]
    assert any("Nonexistent Target" in m for m in wanted), wanted
    assert not any("Related Project" in m or "Placeholder" in m for m in wanted), wanted


def test_health_resolves_asset_links_and_md_extension_links(tmp_path):
    """Links to non-markdown vault files ([[Bases/Tasks.base]], [[map.canvas]]) and
    links written with an explicit .md extension ([[Guide.md]]) must resolve rather
    than be counted as wanted notes, and vendored agent docs under .claude/ must be
    excluded from the scan entirely."""
    (tmp_path / "Bases").mkdir()
    (tmp_path / "Bases" / "Tasks.base").write_text("views: []\n", encoding="utf-8")
    (tmp_path / "map.canvas").write_text("{}\n", encoding="utf-8")
    (tmp_path / "Home.md").write_text(
        "# Home\n\nSee [[Bases/Tasks.base]], [[map.canvas]], and [[Guide.md]].\n",
        encoding="utf-8",
    )
    (tmp_path / "Guide.md").write_text(
        "---\ntype: note\n---\n# Guide\n\nBack to [[Home]].\n", encoding="utf-8"
    )
    skills = tmp_path / ".claude" / "skills" / "demo"
    skills.mkdir(parents=True)
    (skills / "SKILL.md").write_text(
        "# Demo skill\n\nUse [[Note Name]] and embed [[image.png]].\n", encoding="utf-8"
    )

    data = _run_health_json(tmp_path)
    assert data["total_notes"] == 2, data["total_notes"]  # .claude/ docs are not vault notes
    assert data["counts"]["Wanted notes"] == 0, data["issues"]
    # Guide.md is linked from Home via [[Guide.md]]; the extension must not hide it.
    assert data["counts"]["Orphans"] == 0, data["issues"]


def _load_vault_ops():
    """Import the MCP connector's vault_ops module (pure stdlib, no mcp dep)."""
    import importlib

    mod_dir = REPO_ROOT / "integrations" / "obsidian-mcp-server"
    sys.path.insert(0, str(mod_dir))
    try:
        return importlib.import_module("vault_ops")
    finally:
        sys.path.remove(str(mod_dir))


def test_mcp_vault_ops_save_read_search_roundtrip(tmp_path, monkeypatch):
    """The MCP connector's core data tools must round-trip against a real vault:
    save_note writes an AI-first note (frontmatter + preamble + source: mcp marker)
    to Inbox/, read_note returns it, search finds it. Pure stdlib path - exercises
    the logic the MCP server wraps without needing the mcp package."""
    vault_ops = _load_vault_ops()
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))

    saved = vault_ops.save_note(
        "Hermes connector test",
        "A note about the Hermes agent reading the vault over MCP.",
        note_type="note",
        tags=["mcp", "hermes"],
    )
    rel = saved["saved"]
    assert rel.startswith("Inbox/")

    note = (vault / rel).read_text(encoding="utf-8")
    assert "ai-first: true" in note
    assert "source: mcp" in note
    assert "## For future agent" in note

    read_back = vault_ops.read_note(rel)
    assert "Hermes agent" in read_back["content"]

    hits = vault_ops.search("hermes", limit=5)
    assert any(h["path"] == rel for h in hits)


def test_mcp_vault_health_ignores_code_example_links(tmp_path, monkeypatch):
    """Example wikilinks inside fenced blocks or inline code are quotation, not
    linkage: the bootstrapped _CLAUDE.md and init-written log pointers ship
    fenced example links, which the MCP vault_health reported as persistent
    false-positive wanted notes (the CLI got this stripping in #82/#93;
    vault_ops kept the raw regex). A real link to an unwritten note must
    still be counted."""
    vault_ops = _load_vault_ops()
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))

    (vault / "log.md").write_text(
        "---\ntype: log-pointer\nai-first: true\n---\n\n# Log\n\nExample entry:\n\n"
        "```\n**09:14** - create | Created [[Projects/Tide Gateway]]\n```\n\n"
        "Use `[[wikilinks]]` for every note touched. See [[Wanted Note]].\n",
        encoding="utf-8",
    )
    (vault / "Other.md").write_text("---\ntype: note\n---\n\nLinks to [[Log]].\n", encoding="utf-8")

    health = vault_ops.vault_health()
    wanted = [w["link"] for w in health["wanted_notes"]["sample"]]
    assert "Wanted Note" in wanted, wanted
    assert "Projects/Tide Gateway" not in wanted, wanted
    assert "wikilinks" not in wanted, wanted


def test_mcp_vault_ops_search_ranks_title_over_noise(tmp_path, monkeypatch):
    """Search ranking regression guard (retrieval-eval fixes): a short note with the
    term in its title must outrank a long note that merely repeats it, and stopwords
    must not let a long note win on filler. Locks the stopword + sublinear-TF +
    length-normalization behavior so it cannot silently regress."""
    vault_ops = _load_vault_ops()
    vault = tmp_path / "vault"
    (vault / "wiki").mkdir(parents=True)
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))

    # The canonical answer: short, term in the title.
    (vault / "wiki" / "Velo Migration.md").write_text(
        "---\ntype: project\n---\nThe Velo migration plan.\n", encoding="utf-8"
    )
    # A long, noisy note that repeats the term and is full of stopwords.
    noise = ("What is the status of the work that we did and the things " * 80) + ("velo " * 20)
    (vault / "wiki" / "Standup Log.md").write_text(
        "---\ntype: meeting\n---\n" + noise, encoding="utf-8"
    )

    hits = vault_ops.search("what is the status of the velo migration", limit=5)
    assert hits, "search returned nothing"
    assert hits[0]["path"] == "wiki/Velo Migration.md", (
        "short title-matching note should rank first, not the long noisy note: "
        + ", ".join(h["path"] for h in hits)
    )


def test_mcp_vault_ops_search_finds_cjk_words(tmp_path, monkeypatch):
    """Regression for #159: a 2-character CJK word must be findable. The old
    `len(t) > 2` term filter (calibrated for English noise words) discarded most
    Chinese/Japanese/Korean queries, since \\W+ never splits CJK and 2 chars is a
    full CJK word. The CJK-aware tokenizer indexes character bigrams instead."""
    vault_ops = _load_vault_ops()
    vault = tmp_path / "vault"
    (vault / "wiki").mkdir(parents=True)
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))

    (vault / "wiki" / "系統設計.md").write_text(
        "---\ntype: concept\n---\n系統架構與資料流的設計筆記。\n", encoding="utf-8"
    )
    (vault / "wiki" / "Unrelated.md").write_text(
        "---\ntype: note\n---\nEnglish only, nothing relevant here.\n", encoding="utf-8"
    )

    # 2-char word that used to return zero results.
    hits = vault_ops.search("系統", limit=5, semantic=False)
    assert any(h["path"] == "wiki/系統設計.md" for h in hits), (
        "2-char CJK query must find the note: " + ", ".join(h["path"] for h in hits)
    )
    # A longer phrase whose bigrams overlap the content also matches.
    hits2 = vault_ops.search("資料設計", limit=5, semantic=False)
    assert any(h["path"] == "wiki/系統設計.md" for h in hits2)
    # English side unchanged: 2-letter tokens are still noise.
    assert vault_ops._query_terms("is an ok system") == ["system"]


def test_mcp_vault_ops_resolves_vault_from_env_file(tmp_path, monkeypatch):
    """Regression for #160: when OBSIDIAN_VAULT_PATH is absent from the environment,
    resolve_vault must fall back to ~/.config/obsidian-second-brain/.env (overridable
    via OBSIDIAN_ENV_FILE), the location architecture.md documents. Before the fix the
    MCP server read only os.environ, so plugin installs configured via .env failed."""
    vault_ops = _load_vault_ops()
    vault = tmp_path / "vault"
    vault.mkdir()
    env_file = tmp_path / "config.env"
    env_file.write_text(
        f'# config\nOBSIDIAN_VAULT_PATH="{vault}"\nPERPLEXITY_API_KEY=irrelevant\n',
        encoding="utf-8",
    )
    monkeypatch.delenv("OBSIDIAN_VAULT_PATH", raising=False)
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(env_file))
    assert vault_ops.resolve_vault() == vault.resolve()

    # Environment still wins over the file when both are present.
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(other))
    assert vault_ops.resolve_vault() == other.resolve()

    # Neither source set -> a clear error that names both places checked.
    monkeypatch.delenv("OBSIDIAN_VAULT_PATH", raising=False)
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(tmp_path / "missing.env"))
    with pytest.raises(RuntimeError, match="not set"):
        vault_ops.resolve_vault()


def test_link_graph_builds_nodes_edges_and_orphans(tmp_path):
    """link_graph.py must resolve [[wikilinks]] to real notes, count degree, flag
    orphans, and report dangling links - the data /obsidian-visualize relies on."""
    vault = tmp_path / "vault"
    (vault / "wiki").mkdir(parents=True)
    (vault / "wiki" / "Hub.md").write_text(
        "---\ntype: project\n---\nLinks to [[Leaf]] and [[Missing Note]].\n", encoding="utf-8"
    )
    (vault / "wiki" / "Leaf.md").write_text(
        "---\ntype: concept\n---\nBack to [[Hub]].\n", encoding="utf-8"
    )
    (vault / "wiki" / "Orphan.md").write_text(
        "---\ntype: note\n---\nNo links here. `[[NotCounted]]` is in code.\n", encoding="utf-8"
    )
    out = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/link_graph.py"), "--path", str(vault)],
        capture_output=True, text=True, check=True,
    )
    graph = json.loads(out.stdout)
    stats = graph["stats"]
    assert stats["node_count"] == 3
    # Hub<->Leaf is one edge each way; the [[Missing Note]] is dangling, not an edge;
    # the code-fenced [[NotCounted]] must not count.
    assert stats["edge_count"] == 2
    assert stats["dangling_link_count"] == 1
    assert "wiki/Orphan.md" in stats["orphans"]
    assert graph["stats"]["top_hubs"][0]["title"] in {"Hub", "Leaf"}


def test_link_graph_resolves_unicode_composition(tmp_path):
    """Companion to PR #161: link_graph must resolve an NFC/NFD title mismatch the
    same way vault_health does. link_graph imports vault_health's (now NFC) file
    index and its docstring promises identical link rules - without matching NFC in
    its own _norm, /obsidian-visualize would still show the phantom orphan + dangling
    link that /obsidian-health just stopped showing. Byte forms are explicit so the
    test means the same on Linux CI as on macOS."""
    vault = tmp_path / "vault"
    (vault / "wiki").mkdir(parents=True)
    nfc = "Gr\u00fcndung"      # composed: single U+00FC
    nfd = "Gru\u0308ndung"     # decomposed: u + U+0308 (macOS filename form)
    # Filename decomposed, link composed - the common macOS case.
    (vault / "wiki" / f"{nfd}.md").write_text(
        "---\ntype: note\n---\nContent.\n", encoding="utf-8"
    )
    (vault / "wiki" / "Hub.md").write_text(
        f"---\ntype: project\n---\nSee [[{nfc}]] for background.\n", encoding="utf-8"
    )
    graph = json.loads(subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/link_graph.py"), "--path", str(vault)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout)
    assert graph["stats"]["dangling_link_count"] == 0, (
        "a composed link to a decomposed filename must resolve, not dangle"
    )
    assert graph["stats"]["orphan_count"] == 0, (
        "neither note may be reported as a phantom orphan"
    )
    assert graph["stats"]["edge_count"] == 1


def test_link_graph_typed_edges_and_lint(tmp_path):
    """link_graph.py must parse the `relations:` typed-edge overlay (inline and
    block list forms plus the legacy top-level `supersedes:` scalar), keep it
    separate from degree (frontmatter links already count), and --lint must flag
    unknown types, dangling targets, self-edges, contradiction cycles, and
    missing inverses. This is the graph-engineering layer /obsidian-health uses."""
    vault = tmp_path / "vault"
    (vault / "wiki").mkdir(parents=True)
    (vault / "wiki" / "ADR-007.md").write_text(
        "---\ntype: adr\nrelations:\n"
        "  supersedes: [\"[[ADR-006]]\"]\n"
        "  depends_on:\n    - \"[[Tide Gateway]]\"\n"
        "  frobnicates: [\"[[Tide Gateway]]\"]\n"
        "  caused: [\"[[Ghost Note]]\"]\n"
        "  relates_to: [\"[[ADR-007]]\"]\n"
        "---\nBody links to [[Tide Gateway]].\n",
        encoding="utf-8",
    )
    # Legacy top-level scalar; mutual supersedes with ADR-007 is a contradiction.
    (vault / "wiki" / "ADR-006.md").write_text(
        "---\ntype: adr\nsupersedes: \"[[ADR-007]]\"\n---\nOld decision.\n", encoding="utf-8"
    )
    (vault / "wiki" / "Tide Gateway.md").write_text(
        "---\ntype: project\n---\nA project.\n", encoding="utf-8"
    )

    graph = json.loads(subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/link_graph.py"), "--path", str(vault)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout)
    # Overlay is separate from connectivity: three honored typed edges, and the
    # legacy scalar is read as a typed edge too.
    assert graph["stats"]["typed_edge_count"] == 3
    typed = {(e["from"].split("/")[-1], e["to"].split("/")[-1], e["type"]) for e in graph["typed_edges"]}
    assert ("ADR-007.md", "ADR-006.md", "supersedes") in typed
    assert ("ADR-007.md", "Tide Gateway.md", "depends_on") in typed
    assert ("ADR-006.md", "ADR-007.md", "supersedes") in typed  # from the legacy scalar
    # Degree is NOT doubled: it still reflects the frontmatter/body link scan only.
    hub = next(n for n in graph["nodes"] if n["title"] == "ADR-007")
    assert hub["degree"] == 3

    lint = json.loads(subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/link_graph.py"), "--path", str(vault), "--lint"],
        capture_output=True, text=True, check=True,
    ).stdout)
    kinds = {(f["kind"], f["type"]) for f in lint["findings"]}
    assert ("unknown_type", "frobnicates") in kinds
    assert ("dangling_target", "caused") in kinds
    assert ("self_edge", "relates_to") in kinds
    assert lint["summary"]["critical"] >= 1  # ADR-006 <-> ADR-007 mutual supersedes
    assert any(f["kind"] == "contradiction" for f in lint["findings"])
    assert any(f["kind"] == "missing_inverse" for f in lint["findings"])


def test_semantic_search_math_and_carveout(monkeypatch):
    """Semantic layer's stdlib math is correct without needing a model: cosine
    behaves, hybrid RRF lifts a note strong in BOTH rankings, and the privacy
    carve-out excludes configured path prefixes."""
    import importlib
    sys.path.insert(0, str(REPO_ROOT / "scripts/eval"))
    monkeypatch.setenv("OBSIDIAN_EMBED_EXCLUDE", "wiki/private/,Journal")
    ss = importlib.reload(importlib.import_module("semantic_search"))

    assert ss.cosine([1, 2, 3], [1, 2, 3]) == 1.0
    assert ss.cosine([1, 0], [0, 1]) == 0.0
    assert round(ss.cosine([1, 0], [-1, 0]), 3) == -1.0

    # carve-out: configured prefixes never get embedded
    assert ss._excluded("wiki/private/diary.md")
    assert ss._excluded("Journal/diary.md")
    assert not ss._excluded("wiki/projects/Tide Gateway.md")

    # hybrid RRF: a note present in both rankings outranks one present in only one
    monkeypatch.setattr(ss, "semantic_search",
                        lambda q, idx, limit=10: [{"path": "both", "title": "both", "score": .9},
                                                  {"path": "sem_only", "title": "s", "score": .7}])
    lexical = [{"path": "both", "title": "both"}, {"path": "lex_only", "title": "l"}]
    fused = ss.hybrid_search("q", {"notes": {}}, lexical, limit=3)
    assert fused[0]["path"] == "both", [f["path"] for f in fused]


def test_mcp_vault_ops_hybrid_fusion_and_fallback(tmp_path, monkeypatch):
    """When a semantic index + reachable model exist, search fuses lexical with
    semantic (a meaning-only match surfaces). When the model call fails, search
    silently falls back to pure lexical - it must never break."""
    import json as _json
    vault_ops = _load_vault_ops()
    vault = tmp_path / "vault"
    (vault / "wiki").mkdir(parents=True)
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    # A note that shares NO query words - only meaning-search could surface it.
    (vault / "wiki" / "Valencia basis.md").write_text(
        "---\ntype: note\n---\nBased in Valencia, CET.\n", encoding="utf-8"
    )
    (vault / "wiki" / "Other.md").write_text("---\ntype: note\n---\nUnrelated.\n", encoding="utf-8")
    # Fake index: the Valencia note's vector points the same way as our stub query vector.
    index = {"model": "test", "notes": {
        "wiki/Valencia basis.md": {"hash": "x", "title": "Valencia basis", "vec": [1.0, 0.0]},
        "wiki/Other.md": {"hash": "y", "title": "Other", "vec": [0.0, 1.0]},
    }}
    (vault / vault_ops._SEMANTIC_INDEX_FILE).write_text(_json.dumps(index), encoding="utf-8")

    monkeypatch.setattr(vault_ops, "_embed_query", lambda q: [1.0, 0.0])
    hits = vault_ops.search("where am I based", limit=5)
    assert any(h["path"] == "wiki/Valencia basis.md" for h in hits), \
        "semantic match should surface via fusion: " + ", ".join(h["path"] for h in hits)

    # Model unreachable -> fallback to lexical, no exception.
    def _boom(q):
        raise RuntimeError("ollama down")
    monkeypatch.setattr(vault_ops, "_embed_query", _boom)
    assert vault_ops.search("Valencia", limit=5)  # still returns lexical hits, no crash


def test_mcp_vault_ops_read_guards_path_escape(tmp_path, monkeypatch):
    """read_note must refuse paths that escape the vault root."""
    vault_ops = _load_vault_ops()
    vault = tmp_path / "vault"
    vault.mkdir()
    (tmp_path / "secret.md").write_text("outside the vault\n", encoding="utf-8")
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))

    assert vault_ops.read_note("../secret.md").get("error")


def test_mcp_vault_ops_skills_exclude_niche(monkeypatch):
    """list_skills exposes the real commands but never the niche/agent-only ones,
    and get_skill blocks the excluded set (the #60 contract)."""
    vault_ops = _load_vault_ops()
    names = {s["name"] for s in vault_ops.list_skills()}
    assert "obsidian-save" in names
    assert names.isdisjoint({"obsidian-health", "obsidian-challenge", "create-command"})
    assert vault_ops.get_skill("obsidian-health").get("error")
    assert "instructions" in vault_ops.get_skill("obsidian-save")


def _skill_dir(tmp_path, monkeypatch, skills):
    """Point the skill list at a synthetic commands/ dir of name -> description."""
    cmds = tmp_path / "commands"
    cmds.mkdir()
    for name, desc in skills.items():
        (cmds / f"{name}.md").write_text(
            f'---\ndescription: "{desc}"\n---\n\nSteps for {name}.\n', encoding="utf-8"
        )
    monkeypatch.setenv("OBSIDIAN_COMMANDS_DIR", str(cmds))


def test_mcp_skills_query_ranks_name_match_above_description_match(tmp_path, monkeypatch):
    """A query word in the skill's name outranks the same word in another skill's
    description, even when the description match sorts first by name."""
    vault_ops = _load_vault_ops()
    _skill_dir(tmp_path, monkeypatch, {
        "zeta-save": "Store a note in the vault",
        "beta": "Save the chat to the vault",
        "gamma": "Draw a chart",
    })
    assert [s["name"] for s in vault_ops.list_skills("save")] == ["zeta-save", "beta"]


def test_mcp_skills_query_matches_word_starts(tmp_path, monkeypatch):
    """A query word matches the start of a skill word, so the singular finds the plural."""
    vault_ops = _load_vault_ops()
    _skill_dir(tmp_path, monkeypatch, {
        "reconcile": "Resolve contradictions between notes",
        "gamma": "Draw a chart",
    })
    assert [s["name"] for s in vault_ops.list_skills("contradiction")] == ["reconcile"]


def test_mcp_skills_query_ignores_a_word_every_skill_has(tmp_path, monkeypatch):
    """A word found in every skill narrows nothing, so it must not pull in skills
    that miss the words that do narrow."""
    vault_ops = _load_vault_ops()
    _skill_dir(tmp_path, monkeypatch, {
        "alpha": "Save a note to the vault",
        "beta": "Search the vault",
        "gamma": "Chart the vault",
    })
    assert [s["name"] for s in vault_ops.list_skills("vault save")] == ["alpha"]


def test_mcp_skills_query_of_only_common_words_returns_all(tmp_path, monkeypatch):
    """A query whose every word is in every skill returns the full list, not nothing."""
    vault_ops = _load_vault_ops()
    _skill_dir(tmp_path, monkeypatch, {"alpha": "Save to the vault", "beta": "Chart the vault"})
    assert [s["name"] for s in vault_ops.list_skills("vault")] == ["alpha", "beta"]


def test_mcp_skills_query_without_narrowing_words_returns_all(tmp_path, monkeypatch):
    """A query of only stopwords or short words returns the full list, not nothing."""
    vault_ops = _load_vault_ops()
    _skill_dir(tmp_path, monkeypatch, {"alpha": "Save a note", "beta": "Draw a chart"})
    assert [s["name"] for s in vault_ops.list_skills("the a")] == ["alpha", "beta"]


def test_mcp_skills_query_never_returns_excluded_skills(tmp_path, monkeypatch):
    """The #60 exclusions hold under a query too."""
    vault_ops = _load_vault_ops()
    _skill_dir(tmp_path, monkeypatch, {
        "obsidian-health": "Run a vault health check",
        "checkup": "Health of one project",
        "gamma": "Draw a chart",
    })
    assert [s["name"] for s in vault_ops.list_skills("health")] == ["checkup"]


def test_mcp_skills_listing_reply_shapes(tmp_path, monkeypatch):
    """No query keeps the old reply shape; a query adds counts; no match adds a hint."""
    vault_ops = _load_vault_ops()
    _skill_dir(tmp_path, monkeypatch, {"alpha": "Save a note", "beta": "Draw a chart"})

    assert set(vault_ops.skills_listing("")) == {"skills"}

    hit = vault_ops.skills_listing("chart")
    assert (hit["matched"], hit["total"]) == (1, 2)
    assert [s["name"] for s in hit["skills"]] == ["beta"]
    assert "hint" not in hit

    miss = vault_ops.skills_listing("zzzz")
    assert (miss["matched"], miss["skills"]) == (0, [])
    assert "all 2" in miss["hint"]


def test_mcp_skills_query_finds_real_command(monkeypatch):
    """Against the shipped commands/, a one-word query puts its own skill first."""
    vault_ops = _load_vault_ops()
    monkeypatch.delenv("OBSIDIAN_COMMANDS_DIR", raising=False)
    assert vault_ops.list_skills("youtube")[0]["name"] == "youtube"


def test_mcp_vault_ops_get_skill_rejects_path_traversal(monkeypatch):
    """get_skill must reject names that are not flat slugs, so a crafted name
    cannot escape the commands/ dir via path traversal (lstrip('/') alone does
    not remove '..' segments)."""
    vault_ops = _load_vault_ops()
    for bad in ("../../etc/passwd", "foo/bar", "a.b", "../obsidian-save", "with space"):
        res = vault_ops.get_skill(bad)
        assert res.get("error"), f"expected error for {bad!r}"
        assert "instructions" not in res
    # a legitimate flat slug still resolves
    assert "instructions" in vault_ops.get_skill("obsidian-save")


def test_mcp_vault_ops_update_note_guarded_edit(tmp_path, monkeypatch):
    """update_note appends a section and merges scalar frontmatter on an existing
    note, preserves the tags block, stamps `updated`, and refuses a path escape
    and a non-existent note (curator-mode guards, #79)."""
    vault_ops = _load_vault_ops()
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    note = vault / "Project Alpha.md"
    note.write_text(
        "---\ntype: project\nstatus: active\ntags:\n  - work\nai-first: true\n---\n\n"
        "## For future agent\nAlpha.\n",
        encoding="utf-8",
    )

    res = vault_ops.update_note(
        "Project Alpha.md",
        append="Shipped the adapter.",
        heading="Update",
        set_fields={"status": "done"},
    )
    assert res.get("updated") == "Project Alpha.md"
    text = note.read_text(encoding="utf-8")
    assert "status: done" in text and "status: active" not in text
    assert "updated:" in text
    assert "## Update" in text and "Shipped the adapter." in text
    assert "  - work" in text  # list frontmatter preserved verbatim

    # Guards: never create, never escape.
    assert vault_ops.update_note("Nope.md", append="x").get("error")
    assert vault_ops.update_note("../escape.md", append="x").get("error")


def test_mcp_vault_ops_validate_and_backlinks_and_health(tmp_path, monkeypatch):
    """validate_note flags a missing preamble + unresolved wikilink; backlinks
    finds the referencing note; vault_health reports the wanted note."""
    vault_ops = _load_vault_ops()
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    (vault / "Home.md").write_text(
        "---\ntype: note\ndate: 2026-06-27\ntags:\n  - x\nai-first: true\n---\n\n"
        "## For future agent\nSee [[Project Alpha]] and [[Ghost Note]].\n",
        encoding="utf-8",
    )
    (vault / "Project Alpha.md").write_text(
        "---\ntype: project\n---\n# Alpha\n",
        encoding="utf-8",
    )

    v = vault_ops.validate_note("Project Alpha.md")
    assert v["ok"] is False
    joined = " ".join(v["issues"])
    assert "For future agent" in joined
    assert "date" in joined  # missing required key

    bl = vault_ops.backlinks("Project Alpha")
    assert "Home.md" in bl["backlinks"]

    health = vault_ops.vault_health()
    assert any(b["link"] == "Ghost Note" for b in health["wanted_notes"]["sample"])


def test_mcp_vault_ops_skips_claude_dir(tmp_path, monkeypatch):
    """The MCP connector must not scan a vault-local .claude/ config dir as notes
    (issue #80). search and vault_health should ignore it entirely."""
    vault_ops = _load_vault_ops()
    vault = tmp_path / "vault"
    (vault / "wiki").mkdir(parents=True)
    (vault / ".claude" / "commands").mkdir(parents=True)
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    (vault / "wiki" / "Real.md").write_text("---\ntype: note\n---\nwidget content\n", encoding="utf-8")
    (vault / ".claude" / "CLAUDE.md").write_text("widget config\n", encoding="utf-8")
    (vault / ".claude" / "commands" / "save.md").write_text("widget command\n", encoding="utf-8")

    hits = {h["path"] for h in vault_ops.search("widget", limit=10)}
    assert "wiki/Real.md" in hits
    assert not any(p.startswith(".claude") for p in hits)
    assert vault_ops.vault_health()["notes_scanned"] == 1


def test_architect_scan_emits_manifest(tmp_path):
    """architect_scan.py must produce a JSON manifest with the expected shape
    on a minimal project (no network, no install)."""
    proj = tmp_path / "proj"
    (proj / "src" / "billing").mkdir(parents=True)
    (proj / "src" / "billing" / "charge.py").write_text("def charge():\n    pass\n", encoding="utf-8")
    (proj / "pyproject.toml").write_text(
        '[project]\nname = "paymentbot"\ndependencies = ["requests"]\n', encoding="utf-8"
    )

    result = subprocess.run(
        [sys.executable, "scripts/architect_scan.py", "--path", str(proj)],
        cwd=REPO_ROOT, check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    data = _json_from_stdout(result.stdout)
    assert data["name"] == "paymentbot"
    assert data["kind"] == "python"
    assert any(m["name"] == "billing" for m in data["modules"])
    assert "requests" in data["dependencies"]
    assert any(lang["language"] == "Python" for lang in data["languages"])


_RESEARCH_MODE_PROBE = """
import importlib
import sys

mod = importlib.import_module(sys.argv[1])
setattr(mod, sys.argv[2], lambda *a, **k: print("CHOSE=paid") or 0)
setattr(mod, sys.argv[3], lambda *a, **k: print("CHOSE=free") or 0)
sys.exit(mod.main(["prog", "smoke test topic"]))
"""


@pytest.mark.parametrize(
    ("module", "paid_fn", "free_fn"),
    [
        ("scripts.research.research", "run_paid", "run_free"),
        ("scripts.research.research_deep", "run_paid_deep", "run_free_deep"),
    ],
)
def test_research_key_in_config_env_selects_paid_mode(tmp_path, module, paid_fn, free_fn):
    """A PERPLEXITY_API_KEY set only in ~/.config/obsidian-second-brain/.env (the
    documented setup) must select paid mode, and no key anywhere must keep the
    zero-config free mode. Regression fence for #124: the free-vs-paid decision
    read os.environ before anything had loaded the .env file, so paid-mode users
    silently got the free pipeline."""
    fake_home = tmp_path / "home"
    config_dir = fake_home / ".config" / "obsidian-second-brain"
    config_dir.mkdir(parents=True)
    vault = tmp_path / "vault"
    vault.mkdir()

    env = os.environ.copy()
    env["HOME"] = str(fake_home)
    env["USERPROFILE"] = str(fake_home)  # what Path.home() reads on Windows; HOME is ignored there
    env.pop("PERPLEXITY_API_KEY", None)
    env.pop("OBSIDIAN_VAULT_PATH", None)

    def chosen_mode(env_file: str) -> str:
        (config_dir / ".env").write_text(env_file, encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-c", _RESEARCH_MODE_PROBE, module, paid_fn, free_fn],
            cwd=REPO_ROOT,
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    # research_deep requires a vault path at import time; research ignores it.
    vault_line = f"OBSIDIAN_VAULT_PATH={vault}\n"
    assert "CHOSE=paid" in chosen_mode(vault_line + "PERPLEXITY_API_KEY=pplx-smoke-test-key\n")
    assert "CHOSE=free" in chosen_mode(vault_line)


def test_update_vault_integration_script_guards():
    """The updater must be syntactically valid and fail loudly on bad input
    (missing --vault, unknown platform) BEFORE touching anything. The full
    pull->build->gate->backup->install->rollback flow is exercised manually
    (it needs a clean repo + a real vault); these fences catch regressions in
    the argument and platform guards."""
    script = REPO_ROOT / "scripts/update-vault-integration.sh"
    assert script.is_file()

    syntax = subprocess.run([BASH, "-n", str(script)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    no_vault = subprocess.run([BASH, str(script)], capture_output=True, text=True)
    assert no_vault.returncode != 0
    assert "--vault is required" in no_vault.stderr

    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        bogus = subprocess.run(
            [BASH, str(script), "--vault", tmp, "--platform", "bogus"],
            capture_output=True, text=True,
        )
        assert bogus.returncode != 0
        assert "unknown platform" in bogus.stderr


def test_retrieval_eval_external_mode(tmp_path):
    """--mode external benchmarks any engine via RETRIEVAL_EVAL_EXTERNAL_CMD:
    the command gets the query as final argv and prints ranked paths (JSON
    array or lines). A fake always-right engine must score recall@1 = 1.0."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "real.md").write_text("# real\n", encoding="utf-8")

    cases = tmp_path / "cases.jsonl"
    cases.write_text('{"q": "test question", "gold": ["real.md"], "title": "real"}\n', encoding="utf-8")

    engine = tmp_path / "engine.sh"
    engine.write_text('#!/usr/bin/env bash\necho \'["real.md", "other.md"]\'\n', encoding="utf-8")
    engine.chmod(0o755)

    env = dict(os.environ,
               OBSIDIAN_VAULT_PATH=str(vault),
               RETRIEVAL_EVAL_EXTERNAL_CMD=f'"{BASH}" {engine}')
    result = subprocess.run(
        [sys.executable, "scripts/eval/retrieval_eval.py",
         "--cases", str(cases), "--mode", "external", "--json"],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout[result.stdout.find("{"):])
    assert payload["summary"]["recall_at"]["1"] == 1.0
    assert "external engine" in payload["summary"]["search"]

    # Without the env var, external mode must fail with a clear message.
    env.pop("RETRIEVAL_EVAL_EXTERNAL_CMD")
    missing = subprocess.run(
        [sys.executable, "scripts/eval/retrieval_eval.py",
         "--cases", str(cases), "--mode", "external"],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True,
    )
    assert missing.returncode != 0
    assert "RETRIEVAL_EVAL_EXTERNAL_CMD" in missing.stderr


def test_mcp_search_supersedes_reverse_edge(tmp_path, monkeypatch):
    """When ADR A declares `supersedes: [[B]]`, B must rank below A even though
    B's own status was never updated (the reverse edge from fork-insights r2).
    Both notes match the query; without the edge, B (more term hits) wins."""
    vault_ops = _load_vault_ops()
    vault = tmp_path / "vault"
    (vault / "Knowledge").mkdir(parents=True)
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))

    # Old ADR: status still says accepted (the vault forgot to update it),
    # and it mentions the topic MORE, so pure lexical ranks it first.
    (vault / "Knowledge" / "ADR-1 caching strategy.md").write_text(
        "---\ntype: decision\nstatus: accepted\n---\n"
        "# ADR-1 caching strategy\n\ncaching strategy caching strategy caching layer choice.\n",
        encoding="utf-8",
    )
    # New ADR: declares it supersedes ADR-1.
    (vault / "Knowledge" / "ADR-2 caching strategy v2.md").write_text(
        '---\ntype: decision\nstatus: accepted\nsupersedes: "[[Knowledge/ADR-1 caching strategy]]"\n---\n'
        "# ADR-2 caching strategy v2\n\ncaching strategy: use the new layer.\n",
        encoding="utf-8",
    )

    results = vault_ops.search("caching strategy", limit=5)
    paths = [r["path"] for r in results]
    assert any("ADR-1" in p for p in paths) and any("ADR-2" in p for p in paths)
    assert paths.index(next(p for p in paths if "ADR-2" in p)) < \
           paths.index(next(p for p in paths if "ADR-1" in p)), paths


def test_validate_hook_flags_secrets(tmp_path):
    """Check 6: real key material in a vault note must warn via additionalContext;
    naming a key by env-var NAME stays clean. High precision - prose about
    passwords is not a finding."""
    hook = REPO_ROOT / "hooks/validate-ai-first.sh"
    frontmatter = "---\ntype: note\ndate: 2026-07-18\ntags: [t]\nai-first: true\n---\n\n## For future agent\n\n"

    leaky = tmp_path / "leaky.md"
    leaky.write_text(frontmatter + "key sk-test1234567890abcdefghijklmnop here\n", encoding="utf-8")
    clean = tmp_path / "clean.md"
    clean.write_text(frontmatter + "Use XAI_API_KEY from .env. Choose a strong password.\n", encoding="utf-8")

    def run(f):
        return subprocess.run(
            [BASH, str(hook)],
            input=json.dumps({"tool_input": {"file_path": str(f)}}),
            env=dict(os.environ, OBSIDIAN_VAULT_PATH=str(tmp_path)),
            capture_output=True, text=True,
        )

    r_leaky = run(leaky)
    assert r_leaky.returncode == 0, r_leaky.stderr
    leaky_out = json.loads(r_leaky.stdout)
    assert "secret material" in leaky_out["systemMessage"]
    assert leaky_out["decision"] == "block"
    assert "secret material" in leaky_out["reason"]
    assert "secret material" in leaky_out["hookSpecificOutput"]["additionalContext"]
    assert "secret material" in r_leaky.stderr
    r_clean = run(clean)
    assert r_clean.returncode == 0, r_clean.stderr
    assert not r_clean.stdout.strip()

    # The bg-agent prompt must carry the sensitive-content staging constraint.
    bg = (REPO_ROOT / "hooks/obsidian-bg-agent.sh").read_text(encoding="utf-8")
    assert "SENSITIVE CONTENT" in bg
    assert "NEVER" in bg and "staging" in bg.lower()


def test_validate_hook_accepts_vscode_extension_payload(tmp_path):
    """VS Code Claude Code writes via create_file + tool_input.filePath.
    Without that alias the hook fires, finds no path, and exits 0 silently -
    so the AI-first rule enforces nothing in the extension (claude-code owner).

    Warnings must be exit-0 JSON: systemMessage for the user, decision/reason
    + additionalContext for the model. Plain stderr + exit 1 only hits the
    extension hook log as NonBlockingError and never surfaces in chat."""
    hook = REPO_ROOT / "hooks/validate-ai-first.sh"
    bad = tmp_path / "bad.md"
    bad.write_text("# bad note\njust a test\n", encoding="utf-8")

    def run(payload: dict):
        return subprocess.run(
            [BASH, str(hook)],
            input=json.dumps(payload),
            env=dict(os.environ, OBSIDIAN_VAULT_PATH=str(tmp_path)),
            capture_output=True,
            text=True,
        )

    def assert_warn(result):
        assert result.returncode == 0, result.stderr
        assert "AI-first warning" in result.stderr
        assert "frontmatter" in result.stderr
        out = json.loads(result.stdout)
        assert "AI-first warning" in out["systemMessage"]
        assert "frontmatter" in out["systemMessage"]
        assert out["decision"] == "block"
        assert "AI-first warning" in out["reason"]
        ctx = out["hookSpecificOutput"]["additionalContext"]
        assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
        assert "AI-first warning" in ctx
        assert "frontmatter" in ctx

    assert_warn(run({"tool_name": "Write", "tool_input": {"file_path": str(bad)}}))
    assert_warn(run({"tool_name": "create_file", "tool_input": {"filePath": str(bad)}}))


def test_validate_hook_accepts_the_callout_preamble(tmp_path):
    """Rule 2 accepts the Obsidian callout form of the preamble as well as the
    heading (#237): `> [!info]- For future agent` is plain text, needs no
    plugin, and folds so a human sees the note content first. The hook used to
    match the heading only, so every such note raised a false warning on every
    write. A bold line or a paragraph without the title is still not a preamble."""
    hook = REPO_ROOT / "hooks/validate-ai-first.sh"
    vault = tmp_path / "vault"
    vault.mkdir()
    fm = "---\ntype: note\ndate: 2026-09-04\ntags: [t]\nai-first: true\n---\n\n"

    def run(name, body):
        note = vault / name
        note.write_text(fm + body, encoding="utf-8")
        return subprocess.run(
            [BASH, str(hook)],
            input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(note)}}),
            env=dict(os.environ, OBSIDIAN_VAULT_PATH=str(vault)),
            capture_output=True, text=True,
        )

    for body in (
        "> [!info]- For future agent\n> A folded callout preamble, two sentences long.\n\nBody.\n",
        "> [!note]+ For future agent\n> An expanded callout of another type.\n",
        ">[!abstract] For future Claude\n> Legacy label, still valid.\n",
        "## For future agent\nThe heading form keeps working.\n",
    ):
        r = run("ok.md", body)
        assert r.returncode == 0, r.stderr
        assert r.stdout == "", f"a valid preamble must be silent, got: {r.stdout[:200]}"

    for body in (
        "**For future agent**\nBold is not a preamble.\n",
        "For future agent: a bare paragraph is not one either.\n",
        "> A callout without the title.\n",
    ):
        r = run("bad.md", body)
        assert r.returncode == 0, r.stderr
        assert "preamble" in json.loads(r.stdout)["systemMessage"], body


def test_validate_hook_is_loud_when_the_payload_has_no_known_path_key(tmp_path):
    """The matcher fired, so a write happened; a payload whose path sits under a
    key the hook does not read (a new editor, a renamed field) used to exit 0,
    indistinguishable from "not a vault file", and the write went unchecked
    (#171). Now: one stderr line naming the tool and the keys, exit 1, still
    non-blocking. Input with no tool_name stays silent, and a NotebookEdit
    payload is read through notebook_path and dropped by the .md gate."""
    hook = REPO_ROOT / "hooks/validate-ai-first.sh"
    vault = tmp_path / "vault"
    vault.mkdir()
    bad = vault / "bad.md"
    bad.write_text("# no frontmatter\n", encoding="utf-8")
    env = dict(os.environ, OBSIDIAN_VAULT_PATH=str(vault))

    def run(payload):
        return subprocess.run(
            [BASH, str(hook)], input=json.dumps(payload), env=env,
            capture_output=True, text=True,
        )

    r = run({"tool_name": "create_file", "tool_input": {"path": str(bad)}})
    assert r.returncode == 1
    assert r.stdout == ""
    assert "found no file path" in r.stderr and "create_file" in r.stderr and "path" in r.stderr
    assert "NOT validated" in r.stderr

    r = run({"tool_input": {"path": str(bad)}})  # no tool_name: nothing fired
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""

    r = run({"tool_name": "NotebookEdit", "tool_input": {"notebook_path": str(vault / "n.ipynb")}})
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""

    r = run({"tool_name": "Write", "tool_input": {"file_path": str(bad)}})  # the known shape still warns
    assert r.returncode == 0
    assert "frontmatter" in json.loads(r.stdout)["systemMessage"]

    # A path key one level up is named, not reported as "none".
    r = run({"tool_name": "Write", "file_path": str(bad)})
    assert r.returncode == 1
    assert "payload keys: file_path)" in r.stderr


def test_validate_hook_guards_around_the_payload_keys_fix(tmp_path):
    """Regression guards, not proof of the top-level-key fix in 0f30b4e: both
    cases pass on the hook before that commit too (#171). An empty tool_input
    still reports "none", and a NotebookEdit naming an .md inside the vault gets
    past every gate and is validated like any other write."""
    hook = REPO_ROOT / "hooks/validate-ai-first.sh"
    vault = tmp_path / "vault"
    vault.mkdir()
    bad = vault / "bad.md"
    bad.write_text("# no frontmatter\n", encoding="utf-8")
    env = dict(os.environ, OBSIDIAN_VAULT_PATH=str(vault))

    def run(payload):
        return subprocess.run(
            [BASH, str(hook)], input=json.dumps(payload), env=env,
            capture_output=True, text=True,
        )

    r = run({"tool_name": "Write", "tool_input": {}})
    assert r.returncode == 1
    assert "payload keys: none)" in r.stderr

    r = run({"tool_name": "NotebookEdit", "tool_input": {"notebook_path": str(bad)}})
    assert r.returncode == 0
    assert "frontmatter" in json.loads(r.stdout)["systemMessage"]


def test_mcp_validate_note_accepts_the_callout_preamble(tmp_path, monkeypatch):
    """The MCP validator and the hook must agree on rule 2 (#237)."""
    vault_ops = _load_vault_ops()
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    fm = "---\ntype: note\ndate: 2026-09-04\ntags:\n  - x\nai-first: true\n---\n\n"
    (vault / "Callout.md").write_text(
        fm + "> [!info]- For future agent\n> A folded callout preamble.\n\nBody.\n", encoding="utf-8"
    )
    (vault / "Empty.md").write_text(fm + "> [!info]- For future agent\n>\n\n## Body\n", encoding="utf-8")
    (vault / "Bold.md").write_text(fm + "**For future agent**\nNot a preamble.\n", encoding="utf-8")

    assert vault_ops.validate_note("Callout.md")["ok"] is True
    assert "future-agent preamble is empty" in vault_ops.validate_note("Empty.md")["issues"]
    assert any("preamble" in i for i in vault_ops.validate_note("Bold.md")["issues"])


def test_recall_hook_contract(tmp_path):
    """Bounded recall: inert without the double gate, injects a bounded brief
    on a relevant prompt, abstains (silently, exit 0) on an irrelevant one,
    and logs every decision to <vault>/.claude-runs/."""
    hook = REPO_ROOT / "hooks/obsidian-recall.py"
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Solar Panel Project.md").write_text(
        "---\ntype: project\n---\n# Solar Panel Project\n\nInstalling solar panels, budget 4000 EUR.\n",
        encoding="utf-8",
    )

    def run(prompt, enabled=True):
        env = dict(os.environ, OBSIDIAN_VAULT_PATH=str(vault))
        env.pop("OBSIDIAN_RECALL_ENABLED", None)
        if enabled:
            env["OBSIDIAN_RECALL_ENABLED"] = "1"
        return subprocess.run(
            [sys.executable, str(hook)],
            input=json.dumps({"prompt": prompt}),
            env=env, capture_output=True, text=True,
        )

    # Gate: disabled -> silent no-op.
    off = run("what is the status of the solar panel installation?", enabled=False)
    assert off.returncode == 0 and off.stdout == ""

    # Relevant prompt -> bounded brief with the note wikilinked.
    on = run("what is the status of the solar panel installation?")
    assert on.returncode == 0, on.stderr
    payload = json.loads(on.stdout)
    ctx = payload["hookSpecificOutput"]["additionalContext"]
    assert "[[Solar Panel Project]]" in ctx
    assert len(ctx) <= 900

    # Irrelevant prompt -> abstains with no output.
    miss = run("explain quantum chromodynamics lattice regularization")
    assert miss.returncode == 0 and miss.stdout == ""

    # Observability: both decisions logged.
    logs = list((vault / ".claude-runs").glob("recall-*.jsonl"))
    assert logs, "recall log missing"
    entries = [json.loads(l) for l in logs[0].read_text().splitlines()]
    assert any(e.get("abstained") is False for e in entries)
    assert any(e.get("abstained") is True for e in entries)


def test_recall_hook_abstention_gate_is_cjk_aware(tmp_path):
    """Regression for #192: the gate must not abstain on a CJK prompt whose top
    hit is genuinely relevant.

    #159 made search itself CJK-aware, but the hook kept a private
    `re.split(r"\\W+", ...)` copy for its abstention gate. `\\w` is Unicode-aware,
    so a Japanese phrase never split - it collapsed into a single token that had
    to appear verbatim in the top hit to clear MIN_TERM_OVERLAP. It never did, so
    the hook shipped permanently inert on CJK vaults, and silently: abstention is
    a normal outcome, indistinguishable in the log from a weak match."""
    hook = REPO_ROOT / "hooks/obsidian-recall.py"
    vault = tmp_path / "vault"
    (vault / "wiki").mkdir(parents=True)
    (vault / "wiki" / "設定ファイルの置き場所.md").write_text(
        "---\ntype: concept\n---\n# 設定ファイルの置き場所\n\n"
        "設定ファイルはリポジトリ直下に置く。\n",
        encoding="utf-8",
    )

    def run(prompt):
        env = dict(os.environ, OBSIDIAN_VAULT_PATH=str(vault), OBSIDIAN_RECALL_ENABLED="1")
        return subprocess.run(
            [sys.executable, str(hook)],
            input=json.dumps({"prompt": prompt}),
            env=env, capture_output=True, text=True,
        )

    hit = run("設定ファイルはどこに置くのが正しいですか")
    assert hit.returncode == 0, hit.stderr
    assert hit.stdout, (
        "CJK prompt with a relevant top hit still abstains - the gate is not "
        "sharing the CJK-aware tokenizer (#192)"
    )
    ctx = json.loads(hit.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "[[設定ファイルの置き場所]]" in ctx

    # The gate still has teeth: an unrelated CJK prompt must abstain, otherwise
    # the "fix" is just a gate that always passes.
    miss = run("量子色力学の格子正則化について説明してください")
    assert miss.returncode == 0 and miss.stdout == "", (
        "unrelated CJK prompt injected; the gate no longer discriminates"
    )


def test_relative_reference_citations_are_not_silent():
    """The relative-path class (issue #171, reported by the codex-cli owner).

    Six of the seven builds cite the AI-first spec by a path relative to the
    install root and ship no inline copy, so the pointer is the only route to
    the spec. Start the agent anywhere but that root and the read fails - and
    it fails silently, because an unreachable advisory reference does not stop
    the skill from running.

    `agent-skills` is exempt: it embeds the full spec in every SKILL.md ("so it
    applies even on a partial install"), so an unresolvable pointer there costs
    nothing. That is also why the fix for the other six is a recovery path plus
    a loud failure rather than inline embedding - embedding 25KB into 45 skills
    across 6 builds would buy the same guarantee at ~6.7MB of context.

    `conformance_report.py` cannot catch this: it asserts the cited file exists
    inside the build, which is true here. It has no concept of where the agent
    is standing when it reads.
    """
    subprocess.run(
        [BASH, "scripts/build.sh"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    )

    dist = REPO_ROOT / "dist"
    offenders = []
    checked = 0
    for path in sorted(dist.rglob("*.md")):
        rel = path.relative_to(dist)
        # The spec itself, and sibling reference docs, are the target of the
        # citation rather than agent instructions that follow it.
        if "references/" in rel.as_posix() or rel.name == "ai-first-rules.md":
            continue
        raw = path.read_text(encoding="utf-8", errors="ignore")
        if "ai-first-rules.md" not in raw:
            continue
        # Builds that embed the spec inline cannot fail this way.
        if "AI-first vault rule (embedded)" in raw:
            continue
        checked += 1
        # Collapse whitespace: these clauses are prose and wrap across lines at
        # whatever width the emitting heredoc happens to use.
        text = " ".join(raw.split())
        has_recovery = "search upward" in text
        has_loud_failure = "say so before writing" in text
        states_precondition = "load-bearing" in text
        if not (has_recovery and has_loud_failure) and not states_precondition:
            offenders.append(rel.as_posix())

    assert checked, "no pointer-only file cited the spec - the sweep is vacuous"
    assert not offenders, (
        f"{len(offenders)} of {checked} pointer-only files cite the AI-first spec "
        "by a relative path with no recovery and no loud failure, so an agent "
        "outside the install root skips the rule silently:\n  "
        + "\n  ".join(offenders[:15])
    )


def test_validate_hook_flags_tags_obsidian_renders_broken(tmp_path):
    """Check 7 (#221): digits-only, dotted and spaced tags render struck through in
    Obsidian with no error anywhere, so the hook must be the thing that says so.
    Valid tags - Unicode letters, nested paths, digits mixed with letters - stay
    silent. Inline, scalar and block forms are all read."""
    hook = REPO_ROOT / "hooks/validate-ai-first.sh"
    head = "---\ntype: note\ndate: 2026-08-27\n"
    tail = "ai-first: true\n---\n\n## For future agent\n\nbody\n"

    def run(f):
        return subprocess.run(
            [BASH, str(hook)],
            input=json.dumps({"tool_input": {"file_path": str(f)}}),
            env=dict(os.environ, OBSIDIAN_VAULT_PATH=str(tmp_path)),
            capture_output=True, text=True,
        )

    bad_inline = tmp_path / "bad_inline.md"
    bad_inline.write_text(head + "tags: [project, 33, 2.0, q3 2026]\n" + tail, encoding="utf-8")
    r = run(bad_inline)
    assert r.returncode == 0, r.stderr
    msg = json.loads(r.stdout)["systemMessage"]
    assert "render broken" in msg
    assert "tag `33` is digits only" in msg and "store-33" in msg
    assert "tag `2.0` contains `.`" in msg
    assert "tag `q3 2026` contains whitespace" in msg
    assert "`project`" not in msg

    bad_block = tmp_path / "bad_block.md"
    bad_block.write_text(head + "tags:\n  - person\n  - 033\n" + tail, encoding="utf-8")
    r = run(bad_block)
    msg = json.loads(r.stdout)["systemMessage"]
    assert "tag `033` is digits only" in msg

    good = tmp_path / "good.md"
    good.write_text(head + "tags: [project, store-33, v2-0, area/sub-topic, ideas_2026, знания, 学习]\n" + tail,
                    encoding="utf-8")
    r = run(good)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "", r.stdout


def test_validate_hook_skips_claude_dir(tmp_path):
    """#249: slash-command files copied into a vault's .claude/commands/ (the
    Windows and project-scoped install layout) carry `description:` frontmatter
    and no AI-first preamble by design. The hook used to warn on each of them -
    47 warnings per refresh. Anything under .claude/ is skipped like templates/."""
    hook = REPO_ROOT / "hooks/validate-ai-first.sh"
    cmd = tmp_path / ".claude" / "commands" / "obsidian-ingest.md"
    cmd.parent.mkdir(parents=True)
    cmd.write_text("---\ndescription: a command\n---\n\nNo preamble here.\n", encoding="utf-8")
    note = tmp_path / "Knowledge" / "Note.md"
    note.parent.mkdir()
    note.write_text("---\ndescription: not a note schema\n---\n\nNo preamble here.\n", encoding="utf-8")

    def run(f):
        return subprocess.run(
            [BASH, str(hook)],
            input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(f)}}),
            env=dict(os.environ, OBSIDIAN_VAULT_PATH=str(tmp_path)),
            capture_output=True, text=True,
        )

    skipped = run(cmd)
    assert skipped.returncode == 0, skipped.stderr
    assert not skipped.stdout.strip(), skipped.stdout
    # The same content outside .claude/ still warns: the skip is by path, not by shape.
    checked = run(note)
    assert checked.returncode == 0, checked.stderr
    assert "AI-first" in checked.stdout or "warning" in checked.stdout.lower(), checked.stdout


def test_validate_hook_skips_claude_memory_dir(tmp_path):
    """#311: with autoMemoryDirectory inside the vault, Claude Code writes its
    auto-memory files to .claude-memory/. They follow Claude Code's schema
    (name, description, metadata.type), not the vault's, so every write came back
    as decision: block. The #249 skip needs the literal /.claude/ segment and
    never matched .claude-memory/."""
    hook = REPO_ROOT / "hooks/validate-ai-first.sh"
    mem = tmp_path / ".claude-memory" / "some-memory.md"
    mem.parent.mkdir(parents=True)
    mem.write_text(
        "---\nname: some-memory\ndescription: a memory\nmetadata:\n  type: feedback\n---\n\nBody.\n",
        encoding="utf-8",
    )
    r = subprocess.run(
        [BASH, str(hook)],
        input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(mem)}}),
        env=dict(os.environ, OBSIDIAN_VAULT_PATH=str(tmp_path)),
        capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    assert not r.stdout.strip(), r.stdout


def test_every_build_ships_vault_ops_beside_scripts(tmp_path):
    """scripts/ imports vault_ops from integrations/obsidian-mcp-server/ beside
    it: the research vault scan (vault_terms.topic_terms, used by /research-deep
    and /notebooklm) and the eval scripts. Builds copied scripts/ without it, so
    on every platform but a repo checkout those commands died with
    ModuleNotFoundError (#332). Runs the import from inside each built tree."""
    subprocess.run(
        [BASH, "scripts/build.sh"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    )

    probe = (
        "import sys; sys.path.insert(0, '.')\n"
        "from scripts.research.lib.vault_terms import topic_terms\n"
        "assert topic_terms('local search index'), 'no terms'\n"
        "sys.path.insert(0, 'integrations/obsidian-mcp-server')\n"
        "import vault_ops; vault_ops.search\n"
    )
    roots = sorted(p.parents[3] for p in (REPO_ROOT / "dist").rglob("vault_terms.py"))
    platforms = {r.relative_to(REPO_ROOT / "dist").parts[0] for r in roots}
    assert len(platforms) == 8, platforms
    failures = []
    for root in roots:
        r = subprocess.run(
            [sys.executable, "-c", probe], cwd=root,
            env=dict(os.environ, OBSIDIAN_VAULT_PATH=str(tmp_path)),
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            failures.append(f"{root.relative_to(REPO_ROOT)}: {r.stderr.strip().splitlines()[-1]}")
    assert not failures, "\n".join(failures)
