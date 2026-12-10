"""Cross-platform conformance for the adapter build pipeline.

The existing smoke tests build four platforms individually and assert that a few
paths exist. That left three ways for a build to ship broken while CI stayed
green, all three of which had actually happened:

  1. `bash scripts/build.sh` with no --platform (the all-platforms loop) was
     never exercised, and three adapters were never built at all. A sabotaged
     adapter could emit an empty tree and the suite still passed 198/198.
  2. The SKILL_ROOT placeholder is a Claude Code affordance. Five of seven builds
     shipped it unresolved, so every Python-backed command tried to cd into a
     directory literally named SKILL_ROOT.
  3. `rewrite_platform_paths()` only matched `.claude/`, which appears in no
     command or reference file. Every bare `references/...` path shipped
     unrewritten, so the AI-first write spec was unreachable on four platforms.

These tests are parametrized over the adapters directory, so a new adapter is
covered the day it lands rather than the day someone remembers to add a test.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from _bash import BASH

REPO_ROOT = Path(__file__).resolve().parents[1]
DIST = REPO_ROOT / "dist"

# Discovered rather than hardcoded: a new adapter is covered automatically.
PLATFORMS = sorted(p.name for p in (REPO_ROOT / "adapters").iterdir() if (p / "adapter.sh").is_file())

# Claude Code is the identity build. It is the one harness that supplies a real
# "Skill root" at session start, so the placeholder is correct there and only
# there.
SKILL_ROOT_EXEMPT = {"claude-code"}

CITED_REFERENCE = re.compile(r"[^\s`(\"']*references/[a-z0-9-]+\.md")

# OpenClaw's picker (openclaw/openclaw#184724) uses this same shape: the first
# line that is a single-hash ATX heading. "## ..." does not count.
_SHARED_RULES_H1 = "# AI-First Note Rules"


def _human_skill_title(name: str) -> str:
    """Match skill_display_title in adapters/lib.sh. ASCII, so a locale cannot
    turn a leading "i" into a non-ASCII capital."""
    words: list[str] = []
    for part in name.split("-"):
        if not part:
            continue
        first = part[0]
        if "a" <= first <= "z":
            first = chr(ord(first) - 32)
        words.append(first + part[1:])
    return " ".join(words)


def _first_body_h1(text: str) -> str | None:
    """First ATX H1 after YAML frontmatter, trailing hash marks stripped."""
    body = text
    if text.startswith("---"):
        lines = text.splitlines()
        if lines and lines[0].strip() == "---":
            for index, line in enumerate(lines[1:], start=1):
                if line.strip() == "---":
                    body = "\n".join(lines[index + 1 :])
                    break
    for line in body.splitlines():
        # A single hash plus whitespace. "## Setup" is a lower heading.
        if len(line) < 2 or line[0] != "#" or not line[1].isspace():
            continue
        return line[1:].strip().rstrip("#").strip()
    return None


def _tree_relative(cited: str) -> str:
    """Map a citation onto a path inside the built tree. Kept in step with
    scripts/conformance_report.py, which the CI report runs from."""
    if cited.startswith(("/", "~", "$")):
        return "references/" + cited.split("references/", 1)[1]
    return cited.removeprefix("./")


@pytest.fixture(scope="module")
def built() -> Path:
    """Build every platform once, the way a release actually does it."""
    result = subprocess.run(
        [BASH, "scripts/build.sh"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0, f"all-platforms build failed:\n{result.stderr}"
    return DIST


def test_every_adapter_is_discovered():
    """Guards the parametrization itself: if this drops to a handful, the rest of
    the file silently stops covering the platforms it claims to."""
    assert len(PLATFORMS) >= 7, f"expected 7+ adapters, found {PLATFORMS}"


@pytest.mark.parametrize("platform", ["agent-skills", "codex-cli"])
def test_first_brain_variant_ships_agent_initialization_and_ownership_rules(built, platform):
    """Verify the installed instructions; this does not execute an agent."""
    tree = built / platform
    init = next(p for p in tree.rglob("SKILL.md") if p.parent.name == "obsidian-init")
    ingest = next(p for p in tree.rglob("SKILL.md") if p.parent.name == "obsidian-ingest")
    init_text = init.read_text(encoding="utf-8")
    ingest_text = ingest.read_text(encoding="utf-8")
    for marker in ("First-Brain/", "First Brain Protection", "filesystem tools"):
        assert marker in init_text
    for marker in ("First-Brain/", "source_path"):
        assert marker in ingest_text


@pytest.mark.parametrize("platform", PLATFORMS)
def test_directory_ingestion_helper_and_spec_ship(built: Path, platform: str) -> None:
    tree = built / platform
    helper = next(tree.rglob("ingest_batch.py"))
    assert helper.stat().st_size > 0
    rules = next(tree.rglob("ai-first-rules.md")).read_text(encoding="utf-8")
    assert "source_file_hash:" in rules
    # Command bodies are translated; the public flags and script name must survive.
    ingests = [p for p in tree.rglob("*.md") if p.stem == "obsidian-ingest"
               or (p.name == "SKILL.md" and p.parent.name == "obsidian-ingest")]
    assert ingests
    for path in ingests:
        text = path.read_text(encoding="utf-8")
        assert "ingest_batch.py" in text
        assert "--batch-size" in text
        assert "ingest-complete" in text


@pytest.mark.parametrize("platform", PLATFORMS)
def test_build_emits_a_non_empty_tree(built: Path, platform: str) -> None:
    """A build that exits 0 with an empty output tree is the failure mode CI
    could not see. Assert content, not just that the directory exists."""
    tree = built / platform
    assert tree.is_dir(), f"{platform} produced no output directory"

    markdown = list(tree.rglob("*.md"))
    assert len(markdown) >= 20, (
        f"{platform} emitted only {len(markdown)} markdown files; "
        "an adapter that silently produces a near-empty tree is the bug this catches"
    )


@pytest.mark.parametrize("platform", PLATFORMS)
def test_skill_root_placeholder_is_resolved(built: Path, platform: str) -> None:
    """SKILL_ROOT must be rewritten to a real path on every harness that does not
    supply one. Shipping the literal string breaks every Python-backed command.

    Scoped to markdown, because markdown is what the agent reads as instructions.
    Python sources under scripts/ are shipped verbatim and may legitimately name
    the placeholder in a comment; scripts/conformance_report.py does exactly
    that, and an all-files scan flagged the checker's own source as a defect."""
    offenders = [
        p.relative_to(built).as_posix()
        for p in (built / platform).rglob("*.md")
        if "SKILL_ROOT" in p.read_text(encoding="utf-8", errors="ignore")
    ]

    if platform in SKILL_ROOT_EXEMPT:
        assert offenders, (
            f"{platform} is the identity build and is expected to keep SKILL_ROOT; "
            "if it no longer does, this exemption is stale"
        )
        return

    assert not offenders, (
        f"{platform} ships an unresolved SKILL_ROOT in {len(offenders)} file(s): "
        f"{offenders[:5]}"
    )


@pytest.mark.parametrize("platform", PLATFORMS)
def test_every_cited_reference_path_resolves(built: Path, platform: str) -> None:
    """A command that cites `references/ai-first-rules.md` at a path which does
    not exist in its own build leaves the agent unable to open the one spec the
    project calls non-negotiable."""
    tree = built / platform
    unresolved: list[str] = []

    for md in tree.rglob("*.md"):
        text = md.read_text(encoding="utf-8", errors="ignore")
        for cited in set(CITED_REFERENCE.findall(text)):
            # The identity build deliberately keeps the SKILL_ROOT placeholder,
            # so a path rooted at it cannot be resolved on disk here.
            if platform in SKILL_ROOT_EXEMPT and cited.startswith("SKILL_ROOT/"):
                continue

            # removeprefix, not lstrip: lstrip strips characters, so a genuine
            # ".pi/..." path would lose its leading dot and never resolve.
            # Shared with scripts/conformance_report.py::_tree_relative - a build
            # whose agent runs outside the install root has to name that root
            # absolutely (#191), and no absolute path resolves against dist/, so
            # only the tail from `references/` onward is checkable there.
            rel = _tree_relative(cited)

            candidates = [
                tree / rel,        # rewritten, install-relative path
                md.parent / rel,   # genuine sibling reference
                # agent-skills writes post-install paths (.agents/skills/...);
                # the dist tree stores that same content under skills/.
                tree / rel.replace(".agents/skills/", "skills/", 1),
            ]
            # A doc nested inside a skill may cite relative to that skill's root
            # (the nearest ancestor holding a SKILL.md) rather than to itself.
            for ancestor in md.parents:
                if ancestor == tree.parent:
                    break
                if (ancestor / "SKILL.md").is_file():
                    candidates.append(ancestor / rel)
                    break
            if any(c.is_file() for c in candidates):
                continue
            unresolved.append(f"{md.relative_to(tree).as_posix()} -> {cited}")

    assert not unresolved, (
        f"{platform} cites {len(unresolved)} reference path(s) that do not exist "
        f"in its own build:\n  " + "\n  ".join(sorted(unresolved)[:8])
    )


@pytest.mark.parametrize("platform", PLATFORMS)
def test_python_toolkit_ships_with_its_project(built: Path, platform: str) -> None:
    """`uv run --directory <root>` needs a pyproject.toml beside the scripts to
    resolve both the module path and its dependencies. One adapter shipped the
    scripts without it, so every Python command failed on that platform."""
    tree = built / platform
    script_dirs = [d for d in tree.rglob("scripts") if d.is_dir() and (d / "vault_health.py").is_file()]
    if not script_dirs:
        pytest.skip(f"{platform} does not ship the Python toolkit")

    for scripts in script_dirs:
        assert (scripts.parent / "pyproject.toml").is_file(), (
            f"{platform} ships {scripts.relative_to(tree).as_posix()} with no "
            "pyproject.toml beside it"
        )


@pytest.mark.parametrize("platform", PLATFORMS)
def test_standalone_search_runs_from_built_tree(built, platform, tmp_path):
    """The shell entry point must retain its real vault_ops dependency."""
    import json
    import os
    import sys

    scripts = list((built / platform).rglob("vault_search.py"))
    assert scripts, f"{platform} did not ship vault_search.py"
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Synthetic.md").write_text("# Orchid\nSynthetic orchid project.\n", encoding="utf-8")
    for script in scripts:
        result = subprocess.run(
            [sys.executable, str(script), "orchid", "--lexical"],
            cwd=tmp_path,
            env={"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path),
                 "USERPROFILE": str(tmp_path), "OBSIDIAN_VAULT_PATH": str(vault),
                 "OBSIDIAN_ENV_FILE": str(tmp_path / "missing.env")},
            capture_output=True, text=True, check=False, timeout=15,
        )
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)[0]["path"] == "Synthetic.md"


@pytest.mark.parametrize("platform", PLATFORMS)
def test_check_notes_ships_validator_without_claude_hook_registrations(built, platform):
    """Every build that ships scripts/check_notes.py must also ship
    hooks/validate-ai-first.sh beside it, without leaking Claude Code's hook
    registration files to non-Claude builds (#421)."""
    tree = built / platform
    scripts = list(tree.rglob("check_notes.py"))
    assert scripts, f"{platform} did not ship check_notes.py"

    for script in scripts:
        hooks_dir = script.resolve().parents[1] / "hooks"
        assert (hooks_dir / "validate-ai-first.sh").is_file(), (
            f"{platform} ships {script.relative_to(tree).as_posix()} "
            "without hooks/validate-ai-first.sh beside it"
        )
        if platform != "claude-code":
            for claude_only in (
                "hooks.json",
                "load_vault_context.sh",
                "load_vault_context.py",
                "obsidian-bg-agent.sh",
                "obsidian-recall.py",
            ):
                assert not (hooks_dir / claude_only).exists(), (
                    f"{platform} leaked Claude-only hook file {claude_only}"
                )


@pytest.mark.skipif(BASH == "bash", reason="needs bash on PATH for the hook")
@pytest.mark.parametrize("platform", PLATFORMS)
def test_check_notes_flags_bad_note_from_built_tree(built, platform, tmp_path):
    """Running check_notes.py from every built tree must catch a missing-frontmatter
    note rather than silently passing (#421)."""
    import json
    import os
    import sys

    scripts = list((built / platform).rglob("check_notes.py"))
    assert scripts, f"{platform} did not ship check_notes.py"

    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "bare.md").write_text("# Bare\n\nNo frontmatter.\n", encoding="utf-8")
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"AI_FIRST_SKIP_CHECKS", "OBSIDIAN_VAULT_PATH"}
    }
    clean_env["OBSIDIAN_ENV_FILE"] = str(tmp_path / "missing.env")

    for script in scripts:
        result = subprocess.run(
            [sys.executable, str(script), "--path", str(vault), "bare.md"],
            cwd=tmp_path,
            env=clean_env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            check=False, timeout=15,
        )
        assert result.returncode == 1, result.stdout + result.stderr
        payload = json.loads(result.stdout)
        assert payload["failed"] and payload["failed"][0]["path"] == "bare.md"
        assert "frontmatter" in " ".join(payload["failed"][0]["issues"]).lower()


@pytest.mark.skipif(BASH == "bash", reason="needs bash on PATH for the hook")
def test_hermes_install_instructions_ship_validator_and_run_check_notes(built, tmp_path):
    """Hermes INSTALL.md Option A copies directories individually; following those
    exact copy steps must include hooks/validate-ai-first.sh so check_notes.py
    works from a fresh install (#421)."""
    import json
    import os
    import shutil
    import sys

    hermes = built / "hermes"
    install_doc = (hermes / "INSTALL.md").read_text(encoding="utf-8")
    assert "hooks/validate-ai-first.sh" in install_doc

    installed = tmp_path / "installed-hermes"
    installed.mkdir()
    for name in ("references", "scripts", "integrations"):
        shutil.copytree(hermes / name, installed / name)
    (installed / "hooks").mkdir()
    shutil.copy2(hermes / "hooks/validate-ai-first.sh", installed / "hooks/validate-ai-first.sh")
    shutil.copy2(hermes / "pyproject.toml", installed / "pyproject.toml")

    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "bare.md").write_text("# Bare\n\nNo frontmatter.\n", encoding="utf-8")
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"AI_FIRST_SKIP_CHECKS", "OBSIDIAN_VAULT_PATH"}
    }
    clean_env["OBSIDIAN_ENV_FILE"] = str(tmp_path / "missing.env")

    result = subprocess.run(
        [sys.executable, str(installed / "scripts/check_notes.py"), "--path", str(vault), "bare.md"],
        cwd=tmp_path,
        env=clean_env,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=False, timeout=15,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["failed"] and payload["failed"][0]["path"] == "bare.md"
    assert "frontmatter" in " ".join(payload["failed"][0]["issues"]).lower()


@pytest.mark.parametrize("platform", PLATFORMS)
def test_skill_title_is_not_the_shared_rules_heading(built: Path, platform: str) -> None:
    """A picker that titles a skill from its first body H1 must not show the
    embedded write spec's heading.

    agent-skills and grok-bot append references/ai-first-rules.md, which opens
    with "# AI-First Note Rules". That heading has to stay, word for word, and
    it has to come after the skill's own title. Other builds do not embed the
    spec; they pass as long as they do not lead with that heading either.
    """
    tree = built / platform
    skills = sorted(tree.rglob("SKILL.md"))
    if not skills:
        pytest.skip(f"{platform} emits no SKILL.md")

    shared: list[str] = []
    for path in skills:
        text = path.read_text(encoding="utf-8")
        title = _first_body_h1(text)
        rel = path.relative_to(tree).as_posix()
        assert title != "AI-First Note Rules", (
            f"{platform}/{rel} leads with the shared rules heading, so a skill "
            "picker would give it that title"
        )
        if _SHARED_RULES_H1 not in text:
            continue
        expected = _human_skill_title(path.parent.name)
        assert title == expected, (
            f"{platform}/{rel} embeds the rules spec but its first heading is "
            f"{title!r}, not {expected!r}"
        )
        assert text.index(f"# {title}") < text.index(_SHARED_RULES_H1), (
            f"{platform}/{rel} places the shared rules heading above its own title"
        )
        # The command that already carried this title must not gain a second copy.
        if title == "Crew":
            assert text.count("\n# Crew\n") == 1, f"{platform}/{rel} duplicates its title"
        shared.append(rel)

    if platform in {"agent-skills", "grok-bot"}:
        assert shared, f"{platform} no longer embeds the AI-first spec in any skill"


# --- the vault manual must not promise a write check the host does not run (#456) ---

TEMPLATE_NAME = "claude-md-template.md"
VALIDATOR = "validate-ai-first.sh"
# The one line of the manual an agent copies, placeholders and all.
MANUAL_CHECK = (
    'uv run --directory "<skill root>" scripts/check_notes.py --path "<vault>" "<note>"'
)
# Files a host reads to learn its hooks. Shell helpers and markdown also name the
# validator, and so does the platform-neutral spec, but none of those registers it.
HOOK_CONFIG_SUFFIXES = {".json", ".toml", ".yaml", ".yml", ".js", ".mjs", ".ts"}
HOOK_SPEC = "validate-ai-first.hook.yaml"

GOOD_NOTE = (
    "---\ndate: 2026-01-01\ntype: log\ntags:\n  - log\nai-first: true\n---\n\n"
    "## For future Claude\n\nA complete note used by the build conformance test.\n"
)
BARE_NOTE = "# Bare\n\nNo frontmatter.\n"
# Frontmatter present, two of the four required fields missing.
PARTIAL_NOTE = (
    "---\ndate: 2026-01-01\ntype: log\n---\n\n"
    "## For future Claude\n\nA note with no tags and no ai-first flag.\n"
)


def _registers_the_write_hook(tree: Path) -> list[str]:
    """Config files in the build that wire the validator into the host.

    The validator script ships in every build, as the dependency check_notes.py
    shells out to. Only a config file naming it makes the host run it on write."""
    return sorted(
        p.relative_to(tree).as_posix()
        for p in tree.rglob("*")
        if p.is_file()
        and p.suffix in HOOK_CONFIG_SUFFIXES
        and p.name != HOOK_SPEC
        and VALIDATOR in p.read_text(encoding="utf-8", errors="ignore")
    )


def _write_check_section(template_text: str) -> str:
    """From the sentence naming the four fields to the next section of the template."""
    at = template_text.index("These four are the frontmatter fields the AI-first write check requires")
    return template_text[at : template_text.index("Note types:", at)]


def _printed_command(section: str) -> str:
    """The command exactly as the manual prints it: the one line of its bash block."""
    block = section.split("```bash", 1)[1].split("```", 1)[0]
    lines = [line for line in block.splitlines() if line.strip()]
    assert len(lines) == 1, f"expected one command in the manual's bash block, found {lines}"
    return lines[0]


def _check_env(tmp_path: Path) -> dict[str, str]:
    import os

    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"AI_FIRST_SKIP_CHECKS", "OBSIDIAN_VAULT_PATH"}
    }
    env["OBSIDIAN_ENV_FILE"] = str(tmp_path / "missing.env")
    return env


def _vault(tmp_path: Path, name: str = "vault") -> Path:
    vault = tmp_path / name
    vault.mkdir()
    (vault / "bare.md").write_text(BARE_NOTE, encoding="utf-8")
    (vault / "good.md").write_text(GOOD_NOTE, encoding="utf-8")
    (vault / "partial.md").write_text(PARTIAL_NOTE, encoding="utf-8")
    return vault


def test_template_says_who_checks_a_write_and_who_does_not():
    """#456: the template said "a note missing any of them warns on every write"
    with no condition. `/obsidian-init` copies that into `_CLAUDE.md`, so Codex,
    Antigravity and every other hook-less host was told its writes were checked
    and had no reason to run a check itself."""
    section = _write_check_section(
        (REPO_ROOT / "references" / TEMPLATE_NAME).read_text(encoding="utf-8")
    )
    assert "warns on every write" not in section, (
        "the template again promises a warning on every write with no condition"
    )
    assert "runs by itself only in Claude Code" in section, (
        "the template no longer limits the automatic check to Claude Code"
    )
    assert "On any other host nothing runs on write" in section, (
        "the template no longer tells hook-less hosts that nothing checks their writes"
    )
    assert _printed_command(section) == MANUAL_CHECK, (
        "the manual's command changed; a trailing `...` or a renamed placeholder makes "
        "it fail when an agent runs it as printed"
    )
    assert "SKILL_ROOT" not in section, (
        "references/ is not rewritten by the adapters, so a SKILL_ROOT here ships "
        "unresolved to every non-Claude build"
    )


@pytest.mark.skipif(BASH == "bash", reason="needs bash on PATH for the hook")
def test_the_printed_manual_check_command_runs_as_printed(tmp_path):
    """Run the template's own line, split the way a shell splits it, through uv.

    Only the three placeholders are replaced. The vault path has a space in it,
    because the template quotes the placeholder and a real vault often has one."""
    import json
    import shlex
    import shutil

    if shutil.which("uv") is None:
        pytest.skip("uv is not on PATH")

    section = _write_check_section(
        (REPO_ROOT / "references" / TEMPLATE_NAME).read_text(encoding="utf-8")
    )
    printed = _printed_command(section)
    vault = _vault(tmp_path, "my vault")

    def run(note: str) -> subprocess.CompletedProcess:
        argv = [
            {"<skill root>": str(REPO_ROOT), "<vault>": str(vault), "<note>": note}.get(a, a)
            for a in shlex.split(printed)
        ]
        assert not any("<" in a for a in argv), f"a placeholder was left unfilled: {argv}"
        return subprocess.run(
            argv, cwd=tmp_path, env=_check_env(tmp_path),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            check=False, timeout=120,
        )

    bare = run("bare.md")  # a path inside the vault
    assert bare.returncode == 1, bare.stdout + bare.stderr
    assert json.loads(bare.stdout)["failed"][0]["path"] == "bare.md"

    partial = run("partial.md")
    assert partial.returncode == 1, partial.stdout + partial.stderr
    issues = " ".join(json.loads(partial.stdout)["failed"][0]["issues"])
    assert "tags" in issues and "ai-first" in issues, issues

    good = run(str(vault / "good.md"))  # an absolute path
    assert good.returncode == 0, good.stdout + good.stderr
    assert json.loads(good.stdout)["failed"] == []


@pytest.mark.parametrize("platform", PLATFORMS)
def test_only_claude_code_registers_the_write_hook(built: Path, platform: str):
    """The template names Claude Code as the one host that checks writes itself.
    That is true only while no other build wires the validator into its host. The
    day one does, this fails and the template paragraph gets its new name."""
    configs = _registers_the_write_hook(built / platform)
    if platform == "claude-code":
        assert configs == ["hooks/hooks.json"], (
            f"claude-code registers the write hook in {configs}, not hooks/hooks.json; "
            "the template says the plugin install registers it"
        )
        import json

        hooks = json.loads((built / platform / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        matchers = [
            entry.get("matcher", "")
            for entry in hooks["hooks"].get("PostToolUse", [])
            if VALIDATOR in json.dumps(entry.get("hooks", []))
        ]
        assert matchers, "the validator is no longer a PostToolUse hook"
        for tool in ("Write", "Edit"):
            assert any(tool in m.split("|") for m in matchers), (
                f"the write hook no longer fires on {tool}, which the template names"
            )
        return
    assert not configs, (
        f"{platform} now wires the write hook in {configs}, but "
        "references/claude-md-template.md says it runs by itself only in Claude Code. "
        "Update that paragraph and this test together."
    )


@pytest.mark.skipif(BASH == "bash", reason="needs bash on PATH for the hook")
@pytest.mark.parametrize("platform", PLATFORMS)
def test_template_manual_check_resolves_in_the_built_tree(built, platform, tmp_path):
    """In every build the manual's `<skill root>` must be a real uv project that
    holds the script, and that script must fail a bare note and pass a complete
    one. The run through uv itself is covered once, on the source tree, above:
    eight more environment syncs would only test uv."""
    import json
    import sys

    templates = list((built / platform).rglob(TEMPLATE_NAME))
    assert templates, f"{platform} did not ship {TEMPLATE_NAME}"
    vault = _vault(tmp_path)

    for template in templates:
        section = _write_check_section(template.read_text(encoding="utf-8"))
        assert _printed_command(section) == MANUAL_CHECK, f"{platform}: the built command differs"

        # No .resolve(): a symlinked references/ must not borrow the repo's scripts/.
        skill_root = template.parent.parent
        where = skill_root.relative_to(built).as_posix()
        script = skill_root / "scripts" / "check_notes.py"
        assert script.is_file(), f"{platform}: no scripts/check_notes.py under {where}"
        assert (skill_root / "pyproject.toml").is_file(), (
            f"{platform}: {where} is not a uv project, so `uv run --directory` there "
            "falls back to whatever project sits above it"
        )
        import tomllib

        project = tomllib.loads(
            (skill_root / "pyproject.toml").read_text(encoding="utf-8")
        ).get("project", {})
        assert project.get("name") and project.get("requires-python"), (
            f"{platform}: {where}/pyproject.toml names no project or no Python floor, "
            "so uv cannot pick the interpreter the manual promises"
        )

        def run(note: str) -> subprocess.CompletedProcess:
            return subprocess.run(
                [sys.executable, str(script), "--path", str(vault), note],
                cwd=tmp_path, env=_check_env(tmp_path),
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                check=False, timeout=15,
            )

        bare = run("bare.md")
        assert bare.returncode == 1, bare.stdout + bare.stderr
        assert json.loads(bare.stdout)["failed"][0]["path"] == "bare.md"

        good = run("good.md")
        assert good.returncode == 0, good.stdout + good.stderr
        assert json.loads(good.stdout)["failed"] == []
