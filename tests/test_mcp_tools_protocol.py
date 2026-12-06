"""Every vault tool works over a real MCP connection, on mcp 1.x and 2.x.

Moving the plugin to mcp 2.x must not change what a tool does or returns.
CI runs this file on the latest 2.x (the plugin's range) and again on the
latest 1.x (installs registered by the older `mcp<2` launch command).
"""

import json

import pytest
from _mcp_harness import load_server, run

TOOLS = {
    "obsidian_search", "obsidian_read_note", "obsidian_save_note", "obsidian_capture",
    "obsidian_update_note", "obsidian_replace_text", "obsidian_move_note",
    "obsidian_validate_note", "obsidian_backlinks", "obsidian_vault_health",
    "obsidian_list_skills", "obsidian_get_skill",
    "obsidian_query", "obsidian_read_notes", "obsidian_path",
    "obsidian_neighbors", "obsidian_daily_note",
}


@pytest.fixture(scope="module")
def server():
    return load_server()


def test_all_seventeen_tools_are_listed(server):
    async def body(conn):
        return await conn.tools()

    assert set(run(server, "test-client", body)) == TOOLS


def test_every_vault_tool_round_trips(server, tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    monkeypatch.delenv("OBSIDIAN_POST_WRITE_CMD", raising=False)

    async def body(conn):
        out = {}

        async def call(tool, **args):
            out[tool] = json.loads(await conn.call(tool, args))
            return out[tool]

        saved = await call(
            "obsidian_save_note", title="Parser notes",
            content="The lexer splits tokens. See [[Grammar]].",
            tags=["dev"], summary="lexer facts",
        )
        path = saved["saved"]
        await call("obsidian_read_note", path=path)
        await call("obsidian_search", query="lexer", limit=3)
        captured = await call("obsidian_capture", text="remember the tokenizer bug", tags=["dev"])
        await call("obsidian_update_note", path=path, append="Added line.",
                   set_fields={"status": "draft"})
        await call("obsidian_replace_text", path=path, old_text="splits tokens",
                   new_text="splits input")
        await call("obsidian_move_note", source=captured["saved"],
                   destination="wiki/Tokenizer bug.md")
        await call("obsidian_validate_note", path=path)
        await call("obsidian_backlinks", target="Grammar")
        await call("obsidian_vault_health")
        await call("obsidian_query", type="note", fields={"status": "draft"})
        await call("obsidian_read_notes", paths=[path, "nope.md"])
        await call("obsidian_path", source="Parser notes", target="Tokenizer bug")
        await call("obsidian_neighbors", note=path)
        await call("obsidian_daily_note", date="2026-01-02")
        await call("obsidian_list_skills", query="youtube")
        await call("obsidian_get_skill", name="obsidian-save")
        return path, out

    path, out = run(server, "test-client", body)
    assert path.startswith("Inbox/") and path.endswith("parser-notes.md")
    assert "The lexer splits tokens." in out["obsidian_read_note"]["content"]
    assert out["obsidian_search"]["results"][0]["path"] == path
    assert out["obsidian_capture"]["saved"].startswith("Inbox/")
    assert out["obsidian_update_note"]["appended"] is True
    assert "status" in out["obsidian_update_note"]["set"]
    assert out["obsidian_replace_text"]["replacements"] == 1
    assert out["obsidian_move_note"]["destination"] == "wiki/Tokenizer bug.md"
    assert (vault / "wiki" / "Tokenizer bug.md").is_file()
    assert out["obsidian_validate_note"]["issues"] == ["unresolved wikilink: [[Grammar]]"]
    assert out["obsidian_backlinks"]["backlinks"] == [path]
    assert out["obsidian_vault_health"]["notes_scanned"] >= 2
    assert out["obsidian_query"]["results"][0]["path"] == path
    assert [n["path"] for n in out["obsidian_read_notes"]["notes"]] == [path, "nope.md"]
    assert "error" in out["obsidian_read_notes"]["notes"][1]
    assert out["obsidian_path"]["found"] is False  # the two notes share no link
    assert out["obsidian_neighbors"]["note"] == path
    assert out["obsidian_neighbors"]["dangling"] == ["Grammar"]
    assert out["obsidian_daily_note"]["exists"] is False
    assert out["obsidian_daily_note"]["path"] == "wiki/daily/2026-01-02.md"
    assert out["obsidian_list_skills"]["skills"][0]["name"] == "youtube"
    assert "instructions" in out["obsidian_get_skill"]
    text = (vault / path).read_text(encoding="utf-8")
    assert "splits input" in text and "Added line." in text and "status: draft" in text
