"""The skill installer must register the SessionStart context hook idempotently, so a
skill-installed command can locate the skill root the same way a plugin-installed one
does. Guards scripts/setup_settings_hook.py's pure register() (no real settings.json is
touched here)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _bash import BASH

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import setup_settings_hook as sh  # noqa: E402


def _commands(settings: dict) -> list[str]:
    return [
        h.get("command", "")
        for group in settings.get("hooks", {}).get("SessionStart", [])
        for h in group.get("hooks", [])
    ]


def test_adds_hook_to_empty_settings():
    settings, action = sh.register({})
    assert action == "added"
    assert sh.HOOK_CMD in _commands(settings)


def test_is_idempotent():
    settings, _ = sh.register({})
    settings, action = sh.register(settings)
    assert action == "unchanged"
    # Registered exactly once, never duplicated.
    assert _commands(settings).count(sh.HOOK_CMD) == 1


def test_refreshes_a_stale_path_without_duplicating():
    settings = {
        "hooks": {
            "SessionStart": [
                {"matcher": "", "hooks": [
                    {"type": "command", "command": "python3 /old/path/hooks/load_vault_context.py"}
                ]}
            ]
        }
    }
    settings, action = sh.register(settings)
    assert action == "refreshed"
    assert _commands(settings) == [sh.HOOK_CMD]


def test_preserves_unrelated_settings_and_hooks():
    settings = {
        "model": "claude-fable-5",
        "hooks": {
            "SessionStart": [
                {"matcher": "", "hooks": [{"type": "command", "command": "/other/peon.sh"}]}
            ],
            "Stop": [{"matcher": "", "hooks": [{"type": "command", "command": "/other/peon.sh"}]}],
        },
    }
    settings, action = sh.register(settings)
    assert action == "added"
    assert settings["model"] == "claude-fable-5"
    assert "Stop" in settings["hooks"]
    # The pre-existing SessionStart hook survives alongside ours.
    assert "/other/peon.sh" in _commands(settings)
    assert sh.HOOK_CMD in _commands(settings)


def test_the_registered_command_runs_in_the_shell_that_executes_it(tmp_path):
    """Claude Code hands a hook command to a shell, Git Bash on Windows. The command
    was str(HOOK_PATH): on Windows that is C:\\Users\\... unquoted, and Git Bash reads
    every backslash as an escape, so the hook failed with "No such file or directory"
    at every session start (#281); on any platform a home with a space in it split the
    path in two. The command is run here exactly as it would be registered."""
    hooks = tmp_path / "home with a space" / "hooks"
    hooks.mkdir(parents=True)
    marker = tmp_path / "ran"
    script = hooks / "load_vault_context.sh"
    script.write_text(f'#!/usr/bin/env bash\necho ran > "{marker.as_posix()}"\n', encoding="utf-8")
    script.chmod(0o755)

    r = subprocess.run([BASH, "-c", sh.hook_command(script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert marker.is_file(), "the registered command did not run the hook"
    assert "\\" not in sh.HOOK_CMD
    assert sh.HOOK_CMD == sh.hook_command(sh.HOOK_PATH)


# ── CLAUDE_CONFIG_DIR ────────────────────────────────────────────────────────

def test_settings_path_defaults_to_the_home_claude_folder():
    assert sh.settings_path({}) == Path.home() / ".claude" / "settings.json"
    assert sh.settings_path({"CLAUDE_CONFIG_DIR": "  "}) == Path.home() / ".claude" / "settings.json"


def test_settings_path_follows_claude_config_dir(tmp_path):
    """A session started with CLAUDE_CONFIG_DIR loads nothing from ~/.claude, so the
    hook registered there never ran."""
    config = tmp_path / "claude-config"
    assert sh.settings_path({"CLAUDE_CONFIG_DIR": str(config)}) == config / "settings.json"


def _run(script: str, home: Path, config: Path) -> subprocess.CompletedProcess:
    """A root script against a throwaway home, with CLAUDE_CONFIG_DIR set."""
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), CLAUDE_CONFIG_DIR=str(config))
    env.pop("OBSIDIAN_ENV_FILE", None)
    return subprocess.run([BASH, str(REPO_ROOT / script)], input="N\n", env=env,
                          capture_output=True, text=True, timeout=300)


def test_install_sh_puts_the_whole_install_under_claude_config_dir(tmp_path):
    """The hooks went to $CLAUDE_CONFIG_DIR while the commands and the skill link stayed
    in ~/.claude, so a session got the hooks without the commands or the skill."""
    home, config = tmp_path / "home", tmp_path / "claude config"
    home.mkdir()
    r = _run("install.sh", home, config)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]

    sources = {f.name for f in (REPO_ROOT / "commands").glob("*.md")}
    assert {f.name for f in (config / "commands").glob("*.md")} == sources
    hooks = json.loads((config / "settings.json").read_text(encoding="utf-8"))["hooks"]
    skill_hooks = config / "skills" / "obsidian-second-brain" / "hooks"
    for event, name in (("SessionStart", "load_vault_context.sh"),
                        ("PreToolUse", "vault-first-nudge.sh")):
        commands = [h["command"] for group in hooks[event] for h in group["hooks"]]
        # No skill link on Windows without Developer Mode: the checkout's own hooks then.
        folder = skill_hooks if skill_hooks.is_dir() else REPO_ROOT / "hooks"
        assert os.name == "nt" or folder == skill_hooks
        assert commands == [sh.hook_command(folder / name)]
        assert (folder / name).is_file()
    assert not (home / ".claude").exists()


def _checkout_without_git(tmp_path: Path) -> Path:
    """What update.sh needs, with no .git so that it pulls nothing."""
    repo = tmp_path / "repo"
    for folder in ("scripts", "commands", "bin"):
        shutil.copytree(REPO_ROOT / folder, repo / folder,
                        ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(REPO_ROOT / "update.sh", repo / "update.sh")
    return repo


def test_update_sh_refreshes_copied_commands_under_claude_config_dir(tmp_path):
    repo, home, config = _checkout_without_git(tmp_path), tmp_path / "home", tmp_path / "cfg"
    home.mkdir()
    (config / "commands").mkdir(parents=True)
    copied = config / "commands" / "obsidian-save.md"
    copied.write_text("old", encoding="utf-8")
    r = _run(str(repo / "update.sh"), home, config)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    assert copied.read_bytes() == (repo / "commands" / "obsidian-save.md").read_bytes()
    assert not (home / ".claude").exists()


def test_update_sh_leaves_a_commands_folder_without_the_skill_alone(tmp_path):
    """The folder can exist with only the user's own commands in it. update.sh replaced
    the ones that share a name with ours and copied in the rest."""
    repo, home, config = _checkout_without_git(tmp_path), tmp_path / "home", tmp_path / "cfg"
    home.mkdir()
    (config / "commands").mkdir(parents=True)
    own = config / "commands" / "research.md"
    own.write_text("my own command", encoding="utf-8")
    r = _run(str(repo / "update.sh"), home, config)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    assert "install.sh" in r.stdout
    assert own.read_text(encoding="utf-8") == "my own command"
    assert list((config / "commands").iterdir()) == [own]


def test_hooks_come_from_the_checkout_when_there_is_no_skill_link(tmp_path):
    """Windows without Developer Mode cannot create the link, and the hooks were
    registered under it anyway: missing files at every session start."""
    home, config = tmp_path / "home", tmp_path / "cfg"
    home.mkdir()
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), CLAUDE_CONFIG_DIR=str(config))
    subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "setup_settings_hook.py")],
                   env=env, check=True, capture_output=True)
    settings = json.loads((config / "settings.json").read_text(encoding="utf-8"))
    assert _commands(settings) == [sh.hook_command(REPO_ROOT / "hooks" / "load_vault_context.sh")]


def test_update_sh_names_install_sh_when_nothing_is_installed_there(tmp_path):
    """An install from before install.sh followed the variable has no commands folder
    under it. cp into a missing folder would end update.sh half way (set -e)."""
    repo, home, config = _checkout_without_git(tmp_path), tmp_path / "home", tmp_path / "cfg"
    home.mkdir()
    r = _run(str(repo / "update.sh"), home, config)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    assert "install.sh" in r.stdout and "Done." in r.stdout
    assert not config.exists()


@pytest.mark.skipif(shutil.which("jq") is None, reason="setup.sh needs jq")
def test_setup_sh_writes_settings_and_commands_under_claude_config_dir(tmp_path):
    """setup.sh wrote the vault path and registered the slash commands under ~/.claude
    whatever CLAUDE_CONFIG_DIR said."""
    home, config, vault = tmp_path / "home", tmp_path / "claude-config", tmp_path / "vault"
    for folder in (home, vault):
        folder.mkdir()
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), CLAUDE_CONFIG_DIR=str(config),
               OBSIDIAN_ENV_FILE=str(tmp_path / "osb.env"))
    r = subprocess.run([BASH, str(REPO_ROOT / "scripts" / "setup.sh"), str(vault)],
                       env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr
    assert "~/.claude/settings.json" not in r.stdout  # the hint names the file it wrote
    settings = json.loads((config / "settings.json").read_text(encoding="utf-8"))
    assert settings["env"]["OBSIDIAN_VAULT_PATH"] == str(vault)
    assert any((config / "commands").glob("*.md"))
    assert not (home / ".claude").exists()


@pytest.mark.skipif(shutil.which("jq") is None, reason="setup.sh needs jq")
@pytest.mark.parametrize("old_clone", [None, "/old/clone", "C:\\old\\clone"])
def test_setup_sh_quotes_the_hooks_of_a_skill_in_a_folder_with_a_space(tmp_path, old_clone):
    """quick-install.sh clones under CLAUDE_CONFIG_DIR. With a space in it, setup.sh
    replaced the quoted hook commands with bare paths, and no hook ran. Each hook keeps
    one entry, whatever path the earlier one has."""
    home, vault, config = tmp_path / "home", tmp_path / "vault", tmp_path / "it's my cfg"
    skill = config / "skills" / "obsidian-second-brain"
    for folder in (home, vault, skill):
        folder.mkdir(parents=True)
    for folder in ("scripts", "hooks", "commands"):
        shutil.copytree(REPO_ROOT / folder, skill / folder,
                        ignore=shutil.ignore_patterns("__pycache__"))
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), CLAUDE_CONFIG_DIR=str(config),
               OBSIDIAN_ENV_FILE=str(tmp_path / "osb.env"))
    names = {"SessionStart": "load_vault_context.sh", "PreToolUse": "vault-first-nudge.sh",
             "PostCompact": "obsidian-bg-agent.sh"}
    settings = config / "settings.json"
    # What an earlier setup.sh left behind: this clone's bare path, or another clone's.
    before = old_clone or str(skill)
    settings.write_text(json.dumps({"hooks": {
        event: [{"matcher": "", "hooks": [{"type": "command", "command": f"{before}/hooks/{name}"}]}]
        for event, name in names.items()}}), encoding="utf-8")
    for _ in range(2):  # the second run must change nothing
        r = subprocess.run([BASH, str(skill / "scripts" / "setup.sh"), str(vault)],
                           env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        assert r.returncode == 0, r.stderr
        hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
        for event, name in names.items():
            commands = [h["command"] for group in hooks[event] for h in group["hooks"]]
            assert len(commands) == 1, commands
            words = subprocess.run([BASH, "-c", f"printf '%s\\n' {commands[0]}"],
                                   capture_output=True, text=True, check=True).stdout.splitlines()
            assert len(words) == 1 and words[0].endswith(f"it's my cfg/skills/obsidian-second-brain/hooks/{name}")
