"""The MCP server serves its skills through the MCP Skills extension.

The pure tests check the skill entries against the bytes a read returns. The
protocol tests talk to the real server over an in-memory MCP connection. They
need the `mcp` package and skip without it. CI runs them on the latest 2.x,
where the skills are served, and on the latest 1.x, where they must not be.
"""

import hashlib
import sys

import pytest
from _mcp_harness import SERVER_DIR, load_server, mcp_major, run

sys.path.insert(0, str(SERVER_DIR))

import skills_ext  # noqa: E402

EXT = "io.modelcontextprotocol/skills"


def _commands(tmp_path, monkeypatch, skills):
    cmds = tmp_path / "commands"
    cmds.mkdir()
    for name, desc in skills.items():
        (cmds / f"{name}.md").write_text(
            f'---\ndescription: "{desc}"\n---\n\nSteps for {name}.\n', encoding="utf-8"
        )
    monkeypatch.setenv("OBSIDIAN_COMMANDS_DIR", str(cmds))


# -- pure: no mcp needed ---------------------------------------------------


def test_entry_digest_and_size_cover_the_served_bytes():
    entries = skills_ext.skill_entries()
    assert len(entries) >= 40
    for entry in entries:
        name = entry["frontmatter"]["name"]
        data = skills_ext.read_skill(name).encode("utf-8")
        (res,) = entry["resources"]
        assert res["uri"] == entry["uri"] == f"skill://{name}/SKILL.md"
        assert res["digest"] == "sha256:" + hashlib.sha256(data).hexdigest()
        assert res["size"] == len(data)


def test_entry_frontmatter_matches_the_served_yaml():
    yaml = pytest.importorskip("yaml")
    for entry in skills_ext.skill_entries():
        text = skills_ext.read_skill(entry["frontmatter"]["name"])
        assert text.startswith("---\n")
        assert yaml.safe_load(text.split("---\n")[1]) == entry["frontmatter"]


def test_frontmatter_survives_yaml_special_characters(tmp_path, monkeypatch):
    """No shipped description holds a colon-space or a hash today; a future one
    must still produce a SKILL.md header that parses back to the same object."""
    yaml = pytest.importorskip("yaml")
    _commands(tmp_path, monkeypatch, {"good": "Merge notes: keep #tags and 'quotes' intact"})
    (entry,) = skills_ext.skill_entries()
    text = skills_ext.read_skill("good")
    assert yaml.safe_load(text.split("---\n")[1]) == entry["frontmatter"]


def test_entries_skip_bad_names_empty_descriptions_and_excluded_skills(tmp_path, monkeypatch):
    _commands(tmp_path, monkeypatch, {
        "good": "Save a note",
        "Bad_Name": "Breaks the Agent Skills naming rule",
        "nodesc": "",
        "obsidian-health": "Excluded from MCP",
    })
    assert [e["frontmatter"]["name"] for e in skills_ext.skill_entries()] == ["good"]


def test_get_result_answers_only_skill_md_uris_of_served_skills(tmp_path, monkeypatch):
    _commands(tmp_path, monkeypatch, {"good": "Save a note", "obsidian-health": "Excluded"})
    (listed,) = skills_ext.list_result()["skills"]
    assert skills_ext.get_result("skill://good/SKILL.md")["skill"] == listed
    for bad in (
        "skill://obsidian-health/SKILL.md",
        "skill://missing/SKILL.md",
        "skill://good/other.md",
        "skill://good/SKILL.md?x=1",
        "skill://../good/SKILL.md",
        "file:///good/SKILL.md",
        "",
    ):
        assert skills_ext.get_result(bad) is None, bad


def test_results_carry_the_fields_the_spec_requires(tmp_path, monkeypatch):
    _commands(tmp_path, monkeypatch, {"good": "Save a note"})
    for result in (skills_ext.list_result(), skills_ext.get_result("skill://good/SKILL.md")):
        assert result["resultType"] == "complete"
        assert result["ttlMs"] > 0
        assert result["cacheScope"] == "public"


def test_enabled_for_skips_claude_code_unless_forced(monkeypatch):
    monkeypatch.delenv("OBSIDIAN_MCP_SKILLS", raising=False)
    assert skills_ext.enabled_for("claude-ai")
    assert not skills_ext.enabled_for("claude-code")
    monkeypatch.setenv("OBSIDIAN_MCP_SKILLS", "on")
    assert skills_ext.enabled_for("claude-code")
    monkeypatch.setenv("OBSIDIAN_MCP_SKILLS", "off")
    assert not skills_ext.enabled_for("claude-ai")


# -- protocol: the real server over an in-memory MCP connection ------------


@pytest.fixture(scope="module")
def server():
    return load_server()


needs_2x = pytest.mark.skipif(
    "mcp_major() < 2", reason="hosts read skills only over protocol 2026-07-28 (mcp 2.x)"
)


@needs_2x
def test_extension_served_over_the_protocol(server, monkeypatch):
    from mcp.shared.exceptions import MCPError

    monkeypatch.delenv("OBSIDIAN_MCP_SKILLS", raising=False)
    uri = "skill://obsidian-save/SKILL.md"

    async def body(conn):
        listed = await conn.request("skills/list", {})
        got = await conn.request("skills/get", {"uri": uri})
        read = await conn.read(uri)
        try:
            await conn.request("skills/get", {"uri": "skill://nope/SKILL.md"})
            missing = None
        except MCPError as e:
            missing = e.code
        return conn.capabilities(), listed, got, read, missing

    caps, listed, got, (text, mime), missing = run(server, "vscode", body)
    assert caps["extensions"] == {EXT: {}}
    assert caps["resources"] is not None
    assert listed["skills"] == skills_ext.skill_entries()
    assert (listed["resultType"], listed["cacheScope"]) == ("complete", "public")
    entry = got["skill"]
    assert entry["uri"] == uri
    assert entry["resources"][0]["digest"] == (
        "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    )
    assert mime == "text/markdown"
    assert missing == -32602


@needs_2x
def test_claude_code_gets_an_empty_listing_unless_forced(server, monkeypatch):
    async def body(conn):
        return (await conn.request("skills/list", {}))["skills"]

    monkeypatch.delenv("OBSIDIAN_MCP_SKILLS", raising=False)
    assert run(server, "claude-code", body) == []
    monkeypatch.setenv("OBSIDIAN_MCP_SKILLS", "on")
    assert len(run(server, "claude-code", body)) == len(skills_ext.skill_entries())


def test_skill_files_stay_out_of_the_resource_list(server):
    async def body(conn):
        return [str(r.uri) for r in (await conn.client.list_resources()).resources]

    assert not [uri for uri in run(server, "vscode", body) if uri.startswith("skill://")]


def test_extension_only_declared_on_mcp_2x(server):
    async def body(conn):
        return conn.capabilities().get("extensions") or {}

    declared = EXT in run(server, "vscode", body)
    assert declared is (mcp_major() >= 2)


@needs_2x
def test_off_declares_nothing(monkeypatch):
    from mcp.server.mcpserver import MCPServer

    monkeypatch.setenv("OBSIDIAN_MCP_SKILLS", "off")
    fresh = MCPServer("fresh")
    assert skills_ext.install(fresh) is False
    assert EXT not in fresh._lowlevel_server.extensions
