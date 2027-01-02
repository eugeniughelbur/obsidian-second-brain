"""upgrade_check.py: install detection, dirty refusal, no fetch by default, template diff."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import upgrade_check as uc  # noqa: E402

GIT = ["git", "-c", "user.name=Ada", "-c", "user.email=ada@example.invalid"]


def git(cwd: Path, *args: str) -> str:
    out = subprocess.run([*GIT, *args], cwd=cwd, capture_output=True, text=True, check=True)
    return out.stdout.strip()


def make_origin_and_clone(tmp_path: Path) -> tuple[Path, Path]:
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "a.txt").write_text("one\n")
    git(origin, "add", ".")
    git(origin, "commit", "-q", "-m", "first")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    return origin, clone


def test_detects_plugin_by_env_and_by_path(tmp_path):
    home = tmp_path / "home"
    root = tmp_path / "anywhere"
    root.mkdir()
    assert uc.detect_install_type(root, None, home, {"CLAUDE_PLUGIN_ROOT": "/x"}) == "plugin"
    cached = home / ".claude" / "plugins" / "cache" / "osb"
    cached.mkdir(parents=True)
    assert uc.detect_install_type(cached, None, home, {}) == "plugin"
    report = uc.install_report(cached, None, False, home, {})
    assert report["can_update"] is False
    assert report["update_path"] == "/plugin update obsidian-second-brain"


def test_detects_plugin_under_claude_config_dir(tmp_path):
    home = tmp_path / "home"
    config = tmp_path / "claude-config"
    cached = config / "plugins" / "cache" / "osb"
    cached.mkdir(parents=True)
    assert uc.detect_install_type(cached, None, home, {}) == "unknown"
    env = {"CLAUDE_CONFIG_DIR": str(config)}
    assert uc.detect_install_type(cached, None, home, env) == "plugin"
    report = uc.install_report(cached, None, False, home, env)
    assert report["update_path"] == "/plugin update obsidian-second-brain"


def test_detects_clone_and_reports_commit(tmp_path):
    _, clone = make_origin_and_clone(tmp_path)
    report = uc.install_report(clone, None, False, tmp_path / "home", {})
    assert report["type"] == "clone"
    assert report["commit"] == git(clone, "rev-parse", "HEAD")
    assert report["update_path"] == "bash update.sh"
    assert report["dirty"] is False
    assert report["can_update"] is True


def test_detects_copied_dist_inside_vault(tmp_path):
    vault = tmp_path / "vault"
    dist = vault / ".agents" / "skills" / "obsidian-core"
    dist.mkdir(parents=True)
    report = uc.install_report(dist, vault, False, tmp_path / "home", {})
    assert report["type"] == "copied_dist"
    assert "update-vault-integration.sh" in report["update_path"]
    assert report["can_update"] is True


def test_unknown_install_refuses(tmp_path):
    root = tmp_path / "loose"
    root.mkdir()
    report = uc.install_report(root, None, False, tmp_path / "home", {})
    assert report["type"] == "unknown"
    assert report["can_update"] is False
    assert report["refuse_reason"]


def test_dirty_clone_refuses(tmp_path):
    _, clone = make_origin_and_clone(tmp_path)
    (clone / "a.txt").write_text("edited\n")
    report = uc.install_report(clone, None, False, tmp_path / "home", {})
    assert report["dirty"] is True
    assert report["can_update"] is False
    assert "uncommitted" in report["refuse_reason"]


def test_clone_with_local_commits_refuses(tmp_path):
    _, clone = make_origin_and_clone(tmp_path)
    (clone / "b.txt").write_text("local\n")
    git(clone, "add", ".")
    git(clone, "commit", "-q", "-m", "local")
    report = uc.install_report(clone, None, False, tmp_path / "home", {})
    assert report["ahead"] == 1
    assert report["can_update"] is False


def test_no_fetch_means_no_git_fetch_and_stale_answer(tmp_path, monkeypatch):
    origin, clone = make_origin_and_clone(tmp_path)
    (origin / "b.txt").write_text("new\n")
    git(origin, "add", ".")
    git(origin, "commit", "-q", "-m", "second")
    seen: list[tuple] = []
    real = subprocess.run

    def spy(cmd, *a, **kw):
        seen.append(tuple(cmd))
        return real(cmd, *a, **kw)

    monkeypatch.setattr(uc.subprocess, "run", spy)
    quiet = uc.install_report(clone, None, False, tmp_path / "home", {})
    assert not any("fetch" in c for c in seen)
    assert quiet["fetched"] is False
    assert quiet["behind"] == 0

    loud = uc.install_report(clone, None, True, tmp_path / "home", {})
    assert any("fetch" in c for c in seen)
    assert loud["fetched"] is True
    assert loud["behind"] == 1
    assert loud["has_newer_commits"] is True


def template_text() -> str:
    return (ROOT / uc.TEMPLATE_REL).read_text(encoding="utf-8")


def test_template_sections_parse_the_real_template():
    headings = [h for h, _ in uc.template_sections(template_text())]
    assert "Vault Identity" in headings
    assert "Folder Map" in headings
    assert "Section 0.5 - Verify Live State Before Acting" in headings
    assert "First Brain Protection" not in headings
    assert len(headings) >= 10


SYNTHETIC_TEMPLATE = """# Template

```markdown
# Claude Operating Manual - [Your Name]'s Vault

## Rules

Always keep notes short.

---

## Fresh Section

Brand new rule for Tide Gateway.

---

## Owner

- **Owner:** [Full Name]

---

## Frozen

Never touch the Boards folder.
```
"""


def test_section_diff_finds_new_and_changed_and_ignores_user_sections():
    vault = (
        "# Claude Operating Manual - Ada's Vault\n\n"
        "## Rules\n\nAlways keep notes long.\n\n---\n\n"
        "## Owner\n\n- **Owner:** Ada\n\n---\n\n"
        "## Frozen\n\nNever touch the Boards folder.\n\n---\n\n"
        "## My Own Section\n\nPrivate rules about tea.\n"
    )
    result = uc.claude_md_report(vault, SYNTHETIC_TEMPLATE)
    assert [s["heading"] for s in result["new_sections"]] == ["Fresh Section"]
    assert "Tide Gateway" in result["new_sections"][0]["body"]
    assert [s["heading"] for s in result["changed_sections"]] == ["Rules"]
    assert "-Always keep notes long." in result["changed_sections"][0]["diff"]
    assert "+Always keep notes short." in result["changed_sections"][0]["diff"]
    assert result["personalized_sections"] == ["Owner"]
    assert result["user_only_sections"] == ["My Own Section"]


def test_identical_boilerplate_reports_nothing():
    vault = (
        "# Claude Operating Manual - Ada's Vault\n\n## Rules\n\nAlways keep notes short.\n\n"
        "## Fresh Section\n\nBrand new rule for Tide Gateway.\n\n"
        "## Owner\n\n- **Owner:** Ada\n\n## Frozen\n\nNever touch the Boards folder.\n"
    )
    result = uc.claude_md_report(vault, SYNTHETIC_TEMPLATE)
    assert result["new_sections"] == []
    assert result["changed_sections"] == []


def test_json_shape_is_stable(tmp_path, capsys, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "_CLAUDE.md").write_text("# Claude Operating Manual - Ada's Vault\n\n## Mine\n\nx\n")
    monkeypatch.delenv("OBSIDIAN_VAULT_PATH", raising=False)
    assert uc.main(["--vault", str(vault)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert list(data) == ["schema", "skill_root", "fetch_requested", "install", "vault"]
    assert data["schema"] == 1
    assert {"type", "update_path", "can_update", "refuse_reason"} <= set(data["install"])
    assert list(data["vault"]) == ["path", "exists", "git_repo", "claude_md"]
    assert list(data["vault"]["claude_md"]) == [
        "present", "new_sections", "changed_sections",
        "personalized_sections", "user_only_sections",
    ]
    assert data["vault"]["claude_md"]["user_only_sections"] == ["Mine"]


def test_missing_vault_and_missing_claude_md(tmp_path):
    none = uc.vault_report(None, ROOT)
    assert none["exists"] is False
    empty = tmp_path / "v"
    empty.mkdir()
    assert uc.vault_report(empty, ROOT)["claude_md"] == {"present": False}


def test_guard_command_declares_all_trigger_languages_and_ascii():
    text = (ROOT / "commands" / "obsidian-upgrade.md").read_text(encoding="utf-8")
    head = text.split("---")[1]
    for code in ("en", "de", "es", "pt", "ru", "zh", "ko", "fr", "ja"):
        assert re.search(rf"^triggers_{code}: \[.+\]", head, re.M)
    assert "category: meta" in head
