"""The OSB_HOME / OSB_WIN block (USERPROFILE on Windows shells, #242) lives in
scripts/platform-home.sh and is sourced by five scripts. Two files keep an
inline copy because they must stay standalone: hooks/validate-ai-first.sh
(copied into other harnesses' hook systems by hand) and scripts/quick-install.sh
(curl | bash before any checkout exists). This fence fails when a copy drifts,
the failure mode the tokenizer copies (#159/#188/#192) already demonstrated.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from _bash import BASH

REPO_ROOT = Path(__file__).resolve().parents[1]
HELPER = REPO_ROOT / "scripts" / "platform-home.sh"
INLINE_COPIES = ("hooks/validate-ai-first.sh", "scripts/quick-install.sh")
SOURCING = (
    "install.sh",
    "update.sh",
    "scripts/setup.sh",
    "scripts/run-command.sh",
    "integrations/telegram-journal/setup.sh",
)


def _case_block(text: str) -> list[str]:
    """The `case "$(uname -s)"` block that sets OSB_WIN, whitespace-normalized.
    The hook carries two other uname switches (path normalization), so the
    anchor is the OSB_WIN assignment that follows within two lines."""
    lines = text.splitlines()
    start = next(
        i for i, line in enumerate(lines)
        if line.strip().startswith('case "$(uname -s 2>/dev/null)" in')
        and any("OSB_WIN=1" in lines[j] for j in range(i, min(i + 3, len(lines))))
    )
    end = next(i for i in range(start, len(lines)) if lines[i].strip() == "esac")
    return [line.strip() for line in lines[start:end + 1]]


def test_the_inline_copies_match_the_helper():
    canonical = _case_block(HELPER.read_text(encoding="utf-8"))
    joined = "\n".join(canonical)
    assert "USERPROFILE" in joined and "cygpath -u" in joined, "helper lost its Windows arm"
    for rel in INLINE_COPIES:
        copy = _case_block((REPO_ROOT / rel).read_text(encoding="utf-8"))
        assert copy == canonical, f"{rel} drifted from scripts/platform-home.sh"


def test_the_inline_claude_dir_matches_the_helper():
    def body(path: Path) -> str:
        text = path.read_text(encoding="utf-8")
        start = text.index("osb_claude_dir() {")
        return text[start:text.index("\n}\n", start)]

    assert body(REPO_ROOT / "scripts" / "quick-install.sh") == body(HELPER)


def test_the_other_scripts_source_the_helper_instead_of_copying_it():
    for rel in SOURCING:
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "platform-home.sh" in text and "osb_platform_home" in text, (
            f"{rel} does not source scripts/platform-home.sh"
        )
        assert 'OSB_HOME="${USERPROFILE' not in text, f"{rel} still carries an inline copy"


def test_the_helper_resolves_home_on_this_platform(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path))
    env.pop("USERPROFILE", None)
    r = subprocess.run(
        [BASH, "-c", f'. "{HELPER}"; osb_platform_home; printf "%s|%s" "$OSB_WIN" "$OSB_HOME"'],
        env=env, capture_output=True, text=True, check=True,
    )
    win, home = r.stdout.split("|")
    if os.name == "nt":
        assert win == "1"
    else:
        assert (win, home) == ("0", str(tmp_path))


def test_every_sourcing_script_still_parses():
    for rel in SOURCING:
        r = subprocess.run([BASH, "-n", str(REPO_ROOT / rel)], capture_output=True, text=True)
        assert r.returncode == 0, f"{rel}: {r.stderr}"


@pytest.mark.parametrize("value, expected", [
    (None, "{home}/.claude"),
    ("  ", "{home}/.claude"),
    ("~", "{home}"),
    ("~/cfg", "{home}/cfg"),
    (" ~/my cfg ", "{home}/my cfg"),
    ("/opt/cfg", "/opt/cfg"),
])
def test_both_halves_resolve_the_same_claude_dir(tmp_path, value, expected):
    """One install must not land in two folders because bash and Python read
    CLAUDE_CONFIG_DIR differently."""
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path))
    env.pop("CLAUDE_CONFIG_DIR", None)
    if value is not None:
        env["CLAUDE_CONFIG_DIR"] = value
    python = subprocess.run(
        [sys.executable, "-c", "import osb_env; print(osb_env.claude_dir().as_posix())"],
        env=env, cwd=REPO_ROOT / "scripts", capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert python == expected.format(home=tmp_path.as_posix())
    if os.name == "nt":
        return  # Git Bash spells the drive /c/ and rewrites /opt; the next test covers it
    bash = subprocess.run(
        [BASH, "-c", f'set -eu; . "{HELPER}"; osb_claude_dir; printf "%s" "$OSB_CLAUDE_DIR"'],
        env=env, capture_output=True, text=True, check=True,
    ).stdout
    assert bash == python


@pytest.mark.parametrize("value", ["cfg", "./cfg", "~nosuchuser_osb/cfg"])
def test_a_relative_claude_config_dir_is_refused(tmp_path, value):
    """The hooks are registered by path and run from any folder, so a relative one only
    worked where the installer ran. `~name` used to become "{home}name"."""
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path), CLAUDE_CONFIG_DIR=value)
    for command in ([BASH, str(REPO_ROOT / "install.sh")],
                    [BASH, str(REPO_ROOT / "scripts" / "quick-install.sh")],
                    [sys.executable, str(REPO_ROOT / "scripts" / "setup_settings_hook.py")]):
        r = subprocess.run(command, env=env, cwd=tmp_path, input="N\n",
                           capture_output=True, text=True, timeout=60)
        assert r.returncode != 0 and "must be an absolute path" in r.stderr, command
        assert list(tmp_path.iterdir()) == []


def test_the_windows_arm_reads_a_native_claude_config_dir(tmp_path):
    r = subprocess.run(
        [BASH, "-c", f'. "{HELPER}"; OSB_WIN=1; OSB_HOME=/c/Users/me; '
         'CLAUDE_CONFIG_DIR=$1; osb_claude_dir; printf "%s" "$OSB_CLAUDE_DIR"',
         "_", "~\\claude cfg"],
        capture_output=True, text=True, check=True,
    )
    assert r.stdout == "/c/Users/me/claude cfg"
