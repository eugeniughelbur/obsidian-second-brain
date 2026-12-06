"""The `osb` terminal command: opens Claude Code in the vault, resumes the last chat.

Every test runs against a temp HOME and a fake `claude` that records its argv and
working folder. Nothing here starts a real Claude Code session or reads a real
vault. The launcher decides resume-or-new by looking for transcript files in
${CLAUDE_CONFIG_DIR:-~/.claude}/projects/<vault path, non-alphanumerics -> "-">/,
so the tests build that folder by hand with their own copy of the encoding rule.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from _bash import BASH

REPO_ROOT = Path(__file__).resolve().parents[1]
OSB = REPO_ROOT / "bin" / "osb"

# The fixtures build POSIX paths, symlinks and a /bin/sh stub claude. Windows
# keys conversations by the C:\ form of the path, which these fixtures do not
# model, so the suite runs on macOS and Linux only.
pytestmark = pytest.mark.skipif(os.name == "nt", reason="fixtures are POSIX paths and symlinks")

# Tools the launcher and the installer helper need. The "no claude" tests give
# bash a PATH made only of these, so a real claude on the developer's machine
# cannot leak in.
_TOOLS = ("dirname", "readlink", "tr", "uname", "cat", "grep", "chmod", "mkdir", "ln", "rm",
          "sed", "cygpath")


def _encode(path: Path) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def _fake_claude(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stub = directory / "claude"
    stub.write_text(
        '#!/bin/sh\n'
        '{ printf "cwd=%s\\n" "$(pwd -P)"; for a in "$@"; do printf "arg=%s\\n" "$a"; done; }'
        ' > "$FAKE_CLAUDE_OUT"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return stub


def _tools_only(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name in _TOOLS:
        for base in os.environ["PATH"].split(os.pathsep):
            found = Path(base) / name
            if found.is_file() and os.access(found, os.X_OK):
                link = directory / name
                if not link.exists():
                    link.symlink_to(found)
                break
    wrapper = directory / "python3"
    wrapper.write_text(f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "$@"\n',
                       encoding="utf-8")
    wrapper.chmod(0o755)
    return directory


class Rig:
    """A temp HOME, a temp vault and a fake claude, plus a way to run osb."""

    def __init__(self, tmp_path: Path, vault_name: str = "Jane's Vault"):
        self.home = (tmp_path / "home").resolve()
        self.home.mkdir()
        self.vault = (tmp_path / vault_name)
        self.vault.mkdir()
        self.vault = self.vault.resolve()
        self.bin = tmp_path / "fakebin"
        _fake_claude(self.bin)
        self.out = tmp_path / "claude-record.txt"
        self.elsewhere = tmp_path / "elsewhere"
        self.elsewhere.mkdir()

    def env(self, vault: str | Path | None = "default", **extra: str) -> dict[str, str]:
        env = dict(os.environ)
        for name in ("OBSIDIAN_VAULT_PATH", "OBSIDIAN_ENV_FILE", "CLAUDE_CONFIG_DIR"):
            env.pop(name, None)
        env.update(HOME=str(self.home), USERPROFILE=str(self.home),
                   PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                   FAKE_CLAUDE_OUT=str(self.out))
        if vault == "default":
            env["OBSIDIAN_VAULT_PATH"] = str(self.vault)
        elif vault is not None:
            env["OBSIDIAN_VAULT_PATH"] = str(vault)
        env.update(extra)
        return env

    def history(self, vault: Path | None = None, config_dir: Path | None = None) -> Path:
        root = config_dir or (self.home / ".claude")
        folder = root / "projects" / _encode(vault or self.vault)
        folder.mkdir(parents=True)
        (folder / "0b1c.jsonl").write_text("{}\n", encoding="utf-8")
        return folder

    def run(self, *args: str, env: dict[str, str] | None = None):
        return subprocess.run([BASH, str(OSB), *args], env=env or self.env(),
                              cwd=self.elsewhere, capture_output=True, text=True, timeout=60)

    def record(self) -> tuple[str, list[str]]:
        lines = self.out.read_text(encoding="utf-8").splitlines()
        cwd = next(line[4:] for line in lines if line.startswith("cwd="))
        return cwd, [line[4:] for line in lines if line.startswith("arg=")]


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_resumes_when_a_conversation_exists_for_the_vault(rig):
    rig.history()
    r = rig.run()
    assert r.returncode == 0, r.stderr
    assert rig.record()[1] == ["--continue"]


def test_starts_new_when_the_vault_has_no_conversation(rig):
    # Another folder's history must not count.
    rig.history(vault=rig.elsewhere)
    r = rig.run()
    assert r.returncode == 0, r.stderr
    assert rig.record()[1] == []


def test_a_folder_without_jsonl_files_is_not_history(rig):
    folder = rig.home / ".claude" / "projects" / _encode(rig.vault)
    folder.mkdir(parents=True)
    (folder / "notes.txt").write_text("x", encoding="utf-8")
    r = rig.run()
    assert r.returncode == 0, r.stderr
    assert rig.record()[1] == []


def test_new_flag_forces_a_new_conversation(rig):
    rig.history()
    r = rig.run("--new")
    assert r.returncode == 0, r.stderr
    assert rig.record()[1] == []


def test_new_flag_still_passes_the_rest_through(rig):
    rig.history()
    rig.run("--new", "--model", "opus")
    assert rig.record()[1] == ["--model", "opus"]


def test_where_reports_resume_and_never_starts_claude(rig):
    rig.history()
    r = rig.run("--where")
    assert r.returncode == 0, r.stderr
    assert f"vault: {rig.vault}" in r.stdout
    assert "would resume" in r.stdout
    assert not rig.out.exists(), "--where started claude"


def test_where_reports_new_when_there_is_no_history(rig):
    r = rig.run("--where")
    assert r.returncode == 0, r.stderr
    assert f"vault: {rig.vault}" in r.stdout
    assert "would start a new one" in r.stdout
    assert not rig.out.exists()


def test_where_with_new_says_new(rig):
    rig.history()
    r = rig.run("--new", "--where")
    assert "would start a new one" in r.stdout


def test_where_works_without_claude_installed(rig):
    tools = _tools_only(rig.home.parent / "tools")
    r = rig.run("--where", env=rig.env(PATH=str(tools)))
    assert r.returncode == 0, r.stderr
    assert f"vault: {rig.vault}" in r.stdout


def test_help_exits_zero_and_names_the_flags(rig):
    for flag in ("-h", "--help"):
        r = rig.run(flag)
        assert r.returncode == 0, r.stderr
        for word in ("--new", "--where"):
            assert word in r.stdout
    assert not rig.out.exists()


def test_arguments_pass_through_unchanged_with_spaces_and_quotes(rig):
    awkward = ["--append-system-prompt", "two words", "it's \"quoted\"", "$HOME *", ""]
    r = rig.run(*awkward)
    assert r.returncode == 0, r.stderr
    assert rig.record()[1] == awkward


def test_continue_comes_before_the_users_arguments(rig):
    rig.history()
    rig.run("-p", "say hi")
    assert rig.record()[1] == ["--continue", "-p", "say hi"]


def test_osb_flags_only_count_at_the_front(rig):
    r = rig.run("-p", "--new")
    assert r.returncode == 0, r.stderr
    assert rig.record()[1] == ["-p", "--new"]


def test_the_users_own_session_flag_means_no_second_continue(rig):
    rig.history()
    for flag in (["--resume", "abc"], ["-c"], ["--continue"], ["--session-id", "abc"]):
        rig.run(*flag)
        assert rig.record()[1] == flag, flag


def test_claude_runs_inside_the_vault_even_with_a_space_and_apostrophe(rig):
    assert " " in rig.vault.name and "'" in rig.vault.name
    rig.history()
    r = rig.run()
    assert r.returncode == 0, r.stderr
    assert rig.record()[0] == str(rig.vault)


def test_new_conversation_also_runs_inside_the_vault(rig):
    r = rig.run()
    assert r.returncode == 0, r.stderr
    assert rig.record()[0] == str(rig.vault)


def test_no_vault_configured_is_one_clear_line_and_exit_one(rig):
    r = rig.run(env=rig.env(vault=None))
    assert r.returncode == 1
    assert "OBSIDIAN_VAULT_PATH" in r.stderr
    assert "no vault set" in r.stderr
    assert len(r.stderr.strip().splitlines()) == 1
    assert not rig.out.exists()


def test_empty_vault_variable_counts_as_not_configured(rig):
    r = rig.run(env=rig.env(vault=""))
    assert r.returncode == 1
    assert "OBSIDIAN_VAULT_PATH" in r.stderr
    assert "no vault set" in r.stderr


def test_vault_folder_missing_is_one_clear_line_and_exit_one(rig):
    gone = rig.vault.parent / "not-here"
    r = rig.run(env=rig.env(vault=gone))
    assert r.returncode == 1
    assert "OBSIDIAN_VAULT_PATH" in r.stderr and str(gone) in r.stderr
    assert len(r.stderr.strip().splitlines()) == 1
    assert not rig.out.exists()


def test_claude_missing_is_one_clear_line_and_exit_one(rig):
    tools = _tools_only(rig.home.parent / "tools")
    r = rig.run(env=rig.env(PATH=str(tools)))
    assert r.returncode == 1
    assert "claude not found" in r.stderr
    assert len(r.stderr.strip().splitlines()) == 1


def test_vault_is_read_from_the_config_file_when_the_variable_is_unset(rig):
    config = rig.home / ".config" / "obsidian-second-brain"
    config.mkdir(parents=True)
    (config / ".env").write_text(f'OBSIDIAN_VAULT_PATH="{rig.vault}"\n', encoding="utf-8")
    rig.history()
    r = rig.run(env=rig.env(vault=None))
    assert r.returncode == 0, r.stderr
    assert rig.record() == (str(rig.vault), ["--continue"])


def test_obsidian_env_file_is_honoured(rig):
    other = rig.home.parent / "other.env"
    other.write_text(f"export OBSIDIAN_VAULT_PATH={rig.vault}\n", encoding="utf-8")
    r = rig.run("--where", env=rig.env(vault=None, OBSIDIAN_ENV_FILE=str(other)))
    assert r.returncode == 0, r.stderr
    assert f"vault: {rig.vault}" in r.stdout


def _settings(root: Path, body: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "settings.json").write_text(body, encoding="utf-8")


def test_plugin_installs_find_the_vault_in_claude_settings(rig):
    # The plugin README puts the vault in the env block of settings.json, which
    # a terminal never sees.
    _settings(rig.home / ".claude",
              '{"env": {"OBSIDIAN_VAULT_PATH": ' + f'"{rig.vault.as_posix()}"' + "}}")
    rig.history()
    r = rig.run(env=rig.env(vault=None))
    assert r.returncode == 0, r.stderr
    assert rig.record() == (str(rig.vault), ["--continue"])


def test_settings_json_is_read_from_claude_config_dir(rig):
    custom = rig.home.parent / "claude-elsewhere"
    _settings(custom, '{"env": {"OBSIDIAN_VAULT_PATH": ' + f'"{rig.vault.as_posix()}"' + "}}")
    r = rig.run("--where", env=rig.env(vault=None, CLAUDE_CONFIG_DIR=str(custom)))
    assert r.returncode == 0, r.stderr
    assert f"vault: {rig.vault}" in r.stdout


def test_guard_toolkit_config_file_wins_over_claude_settings(rig):
    decoy = rig.home.parent / "decoy"
    decoy.mkdir()
    _settings(rig.home / ".claude",
              '{"env": {"OBSIDIAN_VAULT_PATH": ' + f'"{decoy.as_posix()}"' + "}}")
    config = rig.home / ".config" / "obsidian-second-brain"
    config.mkdir(parents=True)
    (config / ".env").write_text(f'OBSIDIAN_VAULT_PATH="{rig.vault}"\n', encoding="utf-8")
    r = rig.run("--where", env=rig.env(vault=None))
    assert r.returncode == 0, r.stderr
    assert f"vault: {rig.vault}" in r.stdout


@pytest.mark.parametrize("body", ["{not json", '{"env": []}', '{"env": {}}', "[]"])
def test_guard_unreadable_claude_settings_mean_no_vault_set(rig, body):
    _settings(rig.home / ".claude", body)
    r = rig.run(env=rig.env(vault=None))
    assert r.returncode == 1
    assert "no vault set" in r.stderr
    assert len(r.stderr.strip().splitlines()) == 1


def test_tilde_in_the_vault_path_expands_to_home(rig):
    r = rig.run("--where", env=rig.env(vault="~/" + rig.vault.name))
    assert r.returncode == 1, "the vault is not under home, so it must be reported missing"
    home_vault = rig.home / "Notes"
    home_vault.mkdir()
    r = rig.run("--where", env=rig.env(vault="~/Notes"))
    assert r.returncode == 0, r.stderr
    assert f"vault: {home_vault}" in r.stdout


def test_claude_config_dir_is_honoured(rig):
    custom = rig.home.parent / "claude-elsewhere"
    rig.history(config_dir=custom)
    r = rig.run(env=rig.env(CLAUDE_CONFIG_DIR=str(custom)))
    assert r.returncode == 0, r.stderr
    assert rig.record()[1] == ["--continue"]


def test_claude_config_dir_replaces_the_default_location(rig):
    # History under the default ~/.claude does not count once the variable
    # points somewhere else.
    rig.history()
    custom = rig.home.parent / "claude-elsewhere"
    custom.mkdir()
    r = rig.run(env=rig.env(CLAUDE_CONFIG_DIR=str(custom)))
    assert r.returncode == 0, r.stderr
    assert rig.record()[1] == []


def test_symlinked_vault_encodes_the_resolved_path(rig, tmp_path):
    link = tmp_path / "shortcut"
    link.symlink_to(rig.vault)
    rig.history()  # keyed by the real path
    r = rig.run(env=rig.env(vault=link))
    assert r.returncode == 0, r.stderr
    assert rig.record() == (str(rig.vault), ["--continue"])


def test_history_keyed_by_the_symlink_path_does_not_count(rig, tmp_path):
    link = tmp_path / "shortcut"
    link.symlink_to(rig.vault)
    rig.history(vault=link)  # a folder Claude Code would never use for this vault
    r = rig.run(env=rig.env(vault=link))
    assert r.returncode == 0, r.stderr
    assert rig.record()[1] == []


def test_non_ascii_characters_become_one_dash_each(tmp_path):
    rig = Rig(tmp_path, vault_name="Caf\u00e9 Notes")
    folder = rig.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(rig.vault))
    folder.mkdir(parents=True)
    (folder / "a.jsonl").write_text("{}\n", encoding="utf-8")
    r = rig.run()
    assert r.returncode == 0, r.stderr
    assert rig.record()[1] == ["--continue"]


def test_guard_encoding_rule_matches_real_claude_folder_names():
    """The rule the launcher relies on, checked against the shape of folders
    Claude Code itself creates: every character outside A-Za-z0-9 is a dash."""
    assert _encode(Path("/Users/jane/My Vault")) == "-Users-jane-My-Vault"
    assert _encode(Path("/Users/jane/Jane's Vault")) == "-Users-jane-Jane-s-Vault"
    assert _encode(Path("/srv/a_b.c")) == "-srv-a-b-c"


def test_the_launcher_works_through_a_symlink_on_path(rig):
    """~/.local/bin/osb is a symlink: it must still find the toolkit's scripts."""
    link_dir = rig.home / ".local" / "bin"
    link_dir.mkdir(parents=True)
    (link_dir / "osb").symlink_to(OSB)
    rig.history()
    r = subprocess.run([BASH, str(link_dir / "osb")], env=rig.env(), cwd=rig.elsewhere,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert rig.record() == (str(rig.vault), ["--continue"])


def test_the_launcher_is_executable_and_has_the_author_credit():
    assert os.access(OSB, os.X_OK)
    text = OSB.read_text(encoding="utf-8")
    assert text.isascii()
    assert "# SPDX-License-Identifier: MIT" in text


# -- install ---------------------------------------------------------------

def _link(rig: Rig, path_dirs: str | None = None, skill_dir: Path = REPO_ROOT):
    script = (
        f'. "{REPO_ROOT}/scripts/platform-home.sh"; osb_platform_home; '
        f'. "{REPO_ROOT}/scripts/link-launcher.sh"; osb_link_launcher "{skill_dir}"'
    )
    env = rig.env()
    if path_dirs is not None:
        env["PATH"] = path_dirs
    return subprocess.run([BASH, "-c", script], env=env, capture_output=True, text=True,
                          timeout=60)


def test_install_links_the_launcher_into_local_bin_and_creates_the_folder(rig):
    dest = rig.home / ".local" / "bin" / "osb"
    assert not dest.parent.exists()
    r = _link(rig)
    assert r.returncode == 0, r.stderr
    assert dest.is_symlink()
    assert dest.readlink() == OSB
    assert "linked" in r.stdout


def test_install_twice_is_safe(rig):
    _link(rig)
    r = _link(rig)
    assert r.returncode == 0, r.stderr
    assert "already linked" in r.stdout
    assert (rig.home / ".local" / "bin" / "osb").readlink() == OSB


def test_install_leaves_a_foreign_file_untouched(rig):
    dest = rig.home / ".local" / "bin" / "osb"
    dest.parent.mkdir(parents=True)
    dest.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
    r = _link(rig)
    assert r.returncode == 0, r.stderr
    assert not dest.is_symlink()
    assert dest.read_text(encoding="utf-8") == "#!/bin/sh\necho mine\n"
    assert "not ours" in r.stdout


def test_install_leaves_a_foreign_symlink_untouched(rig):
    dest = rig.home / ".local" / "bin" / "osb"
    dest.parent.mkdir(parents=True)
    other = rig.home / "somebody-elses-tool"
    other.write_text("#!/bin/sh\n", encoding="utf-8")
    dest.symlink_to(other)
    r = _link(rig)
    assert r.returncode == 0, r.stderr
    assert dest.readlink() == other
    assert "not ours" in r.stdout


def test_install_repoints_our_own_link_from_a_moved_clone(rig):
    dest = rig.home / ".local" / "bin" / "osb"
    dest.parent.mkdir(parents=True)
    dest.symlink_to(rig.home / "old-clone" / "bin" / "osb")  # dangling
    r = _link(rig)
    assert r.returncode == 0, r.stderr
    assert dest.readlink() == OSB


def test_install_prints_the_path_line_when_local_bin_is_not_on_path(rig):
    tools = _tools_only(rig.home.parent / "tools")
    r = _link(rig, path_dirs=str(tools))
    assert r.returncode == 0, r.stderr
    expected = f'export PATH="{rig.home}/.local/bin:$PATH"'
    assert expected in r.stdout


def test_guard_install_prints_no_path_line_when_local_bin_is_on_path(rig):
    tools = _tools_only(rig.home.parent / "tools")
    on_path = f"{rig.home}/.local/bin{os.pathsep}{tools}"
    r = _link(rig, path_dirs=on_path)
    assert r.returncode == 0, r.stderr
    assert "export PATH" not in r.stdout


def test_install_sh_and_update_sh_link_the_launcher():
    for name in ("install.sh", "update.sh"):
        text = (REPO_ROOT / name).read_text(encoding="utf-8")
        assert "scripts/link-launcher.sh" in text, name
        assert 'osb_link_launcher "$SKILL_DIR"' in text, name


def test_install_sh_end_to_end_creates_the_link(rig):
    env = rig.env()
    r = subprocess.run([BASH, str(REPO_ROOT / "install.sh")], input="N\n", env=env,
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    dest = rig.home / ".local" / "bin" / "osb"
    assert dest.is_symlink() and dest.readlink() == OSB
    assert "Done." in r.stdout


# -- plugin build ----------------------------------------------------------

def test_claude_code_build_ships_the_launcher_beside_its_scripts():
    r = subprocess.run([BASH, "scripts/build.sh", "--platform", "claude-code"], cwd=REPO_ROOT,
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    dist = REPO_ROOT / "dist" / "claude-code"
    assert os.access(dist / "bin" / "osb", os.X_OK)
    for needed in ("platform-home.sh", "python-interpreter.sh", "osb_env.py"):
        assert (dist / "scripts" / needed).is_file(), needed
