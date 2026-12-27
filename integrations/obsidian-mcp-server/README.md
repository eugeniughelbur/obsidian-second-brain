# Obsidian Second Brain MCP server

An MCP server that turns an Obsidian vault into a set of tools any MCP client can call - [Hermes Agent](https://github.com/NousResearch/hermes-agent) (via `discover_mcp_tools()`), Claude Desktop, Claude Code, or Cursor.

This is the connector half of [Issue #60](https://github.com/eugeniughelbur/obsidian-second-brain/issues/60): the agent gets a doorway to **use** your vault as a knowledge second brain (search it, read it, add to it) **without** the vault becoming the agent's own behavioral memory. Those stay two distinct things, as requested.

## Status

v0, live-tested at the protocol level. The vault logic (`vault_ops.py`) is pure stdlib and unit-tested, and the full MCP round-trip (a real client connecting over stdio, discovering tools, and calling search / read / save) passes via `live_test.py`. The one thing not yet done is driving it from an actual Hermes instance - see "Testing" below.

## Tools exposed

Data tools (deterministic primitives):

| Tool | What it does |
|---|---|
| `obsidian_search(query, limit=6)` | Ranked keyword search across vault notes; returns snippets + paths |
| `obsidian_read_note(path)` | Read a full note by vault-relative path (path-traversal guarded) |
| `obsidian_save_note(title, content, type, tags)` | Save a new AI-first note to the vault `Inbox/`; the result also reports validation, the index entry, the log line and the post-write command (see Bookkeeping) |
| `obsidian_capture(text, tags)` | Quick-capture an idea as a lightweight `type: idea` note, with the same bookkeeping |

Curator tools (guarded mutation + graph + health, per Issue #79):

| Tool | What it does |
|---|---|
| `obsidian_update_note(path, append, heading, set_fields)` | Append a section or edit frontmatter on an existing note. Every edit stamps `updated`. Replacing an inline list requires another flat inline list. The whole edit is refused if it would overwrite a block list, mapping or multiline value. |
| `obsidian_validate_note(path)` | Check a note for AI-first compliance (frontmatter keys, `## For future agent` preamble) and unresolved `[[wikilinks]]` |
| `obsidian_backlinks(target)` | List every note that links to `target` via `[[wikilink]]` |
| `obsidian_query(type, tags, status, fields, date_from, date_to, changed_since, folder, sort, limit, include_faded)` | Filter notes by frontmatter instead of words. Filters combine; faded statuses (superseded, archived, done...) are hidden unless `status` names one or `include_faded` is true; `limit` max 100. Recently changed notes: `obsidian_query(changed_since="2026-12-01")` returns them newest first. Same skip set as search (`_export/`, `.trash/`, backups never appear) |
| `obsidian_read_notes(paths)` | Read up to 20 notes in one call, with the same path guard as `obsidian_read_note` per path. One bad path reports its own error. Capped at 8000 characters per note and 60000 per call; a cut note returns `next_offset` |
| `obsidian_path(source, target, max_hops=6)` | Shortest chain of links between two notes (path, title or alias). Links count both ways, each step reports its real direction and any typed `relations:` edge. An ambiguous name returns candidates. The link graph is cached and rebuilt when the vault changes |
| `obsidian_neighbors(note, limit=50)` | Everything directly linked to one note: `outgoing`, `dangling` (no note yet), `incoming` and `typed` (`relations:` edges, each marked out or in), with full totals in `counts`. Each list is capped at `limit` (max 200). A name matching several notes returns candidates; with shared names only folder-qualified links count as incoming. Uses the same cached link graph as `obsidian_path` |
| `obsidian_daily_note(date="")` | Read today's daily note (or `"yesterday"`, or `YYYY-MM-DD`) in one call, for phone and remote clients. Returns `date`, `path`, `exists` and `content` (capped at 8000 characters, with `truncated`). A missing note returns the path `/obsidian-daily` would create and never creates it. Folder follows the vault folder map (`wiki/daily/` or `Daily/`) |
| `obsidian_vault_health()` | Bounded structural summary: orphans, wanted notes (linked but unwritten - a wishlist, not errors), notes missing frontmatter (counts + capped samples) |

Skill tools (the higher-level behaviors, per Issue #60 - "use the skills, not just file search"):

| Tool | What it does |
|---|---|
| `obsidian_list_skills(query="")` | List the obsidian-second-brain commands available as skills (name + description). Pass a few words as `query` (e.g. `"youtube"`) to get only the matching skills, best first, with `matched` and `total` counts |
| `obsidian_get_skill(name)` | Return a command's playbook (step-by-step instructions) for the agent to execute, using the data tools above for actual vault I/O |

The skill tools expose the command playbooks (e.g. `obsidian-ingest`, `idea-discovery`, `obsidian-find`) so the connecting agent runs the real skill behavior with its own model - ingest, for instance, is multi-step (it rewrites and links existing pages), so it runs as an agent-executed skill rather than a single function. Niche / agent-only / Claude-only commands (challenge, health, the scheduled agents, and the Google Calendar commands) are excluded from the exposed set. Override the commands source with `OBSIDIAN_COMMANDS_DIR` if the server is deployed away from the repo.

Saved notes follow `references/ai-first-rules.md` (frontmatter, `## For future agent` preamble, `source: mcp` marker) so connector-written notes are distinguishable from hand-authored ones.

## Skills through the MCP Skills extension

The server also serves the same skills through the [MCP Skills extension](https://github.com/modelcontextprotocol/ext-skills) (`io.modelcontextprotocol/skills`). A host that implements it finds the skills on its own, with no knowledge of the tool names above. As of 2026-12, those hosts include the Claude apps, Claude Code and VS Code with GitHub Copilot (the [implementations list](https://github.com/modelcontextprotocol/ext-skills/blob/main/docs/implementations.md) has the rest).

- `skills/list` returns every exposed skill, and `skills/get` returns one by URI. An unknown URI gets error `-32602`.
- Each skill is one file, `skill://<name>/SKILL.md`, read with `resources/read`. It holds frontmatter with `name` and `description`, then the playbook `obsidian_get_skill` returns. The listing carries the file's SHA-256 digest and size, which the host checks before loading it.
- The skill files stay out of `resources/list` (they are served from a resource template), so they do not crowd a host's resource picker.

Claude Code is left out by default. The plugin already gives it every skill as a slash command, so the extension would list each skill twice there. Claude Code gets an empty `skills/list`, which the spec allows. `OBSIDIAN_MCP_SKILLS=on` lists the skills to every client, and `off` does not declare the extension at all.

On the Claude Team and Enterprise plans, Claude Code loads skills from an MCP server it connects to directly only when an administrator turns them on in managed settings (as of Claude Code 2.1.337). On Pro and Max it loads them by default. Tested on 2026-12-05: with `OBSIDIAN_MCP_SKILLS=on`, Claude Code on a Pro account listed all 42 skills under `/skills`.

Skills need mcp 2.x. Hosts read them only over MCP protocol 2026-07-28, and mcp 1.x speaks 2025-11-25 at most. The launch commands here pin `mcp>=2.3,<3`. A server started with the older `mcp<2` command still runs every tool, but serves no skills. `skills_ext.py` uses the SDK's public hooks (`add_request_handler` and the `extensions` map), so no SDK internals are patched.

## Bookkeeping after writes

Every successful write (`save_note`, `capture`, `update_note`, `replace_text`, `move_note`) is followed by the vault's own bookkeeping, done by the server so an agent that may only write to `Inbox/` (any agent working from another project) still leaves the vault consistent:

- **validation** - the note is checked with the same rules as `obsidian_validate_note`; reported as `"validation": {"ok": true, "issues": []}`.
- **index** - a new note gets `- [[note]] - summary` under `index.md`'s section for its folder (`## Inbox/` for captures). Index layouts differ per vault, so a missing section is reported (`"index.md has no '## Inbox/' section; no entry added"`), never guessed.
- **log** - one line in the vault's operation-log convention: `**HH:MM** - capture | Title -> [[Inbox/...]] (tags: ...)` in `Logs/YYYY-MM-DD.md` when that folder exists (as `/obsidian-init` creates it, with the log frontmatter on a new day), otherwise `## [YYYY-MM-DD] capture | ...` appended to `log.md`. Reported as `"log": "Logs/2026-09-05.md"`.
- **post_write** - optional. Set `OBSIDIAN_POST_WRITE_CMD` to a command and the server runs it after the bookkeeping as `<cmd> <vault-path> <note-path> <action>`, from the vault directory, bounded by `OBSIDIAN_POST_WRITE_TIMEOUT` (seconds, default 45). This is where a git commit-and-push belongs: the server never touches git itself. Reported as `"post_write": {"ran": true, "ok": true, "detail": "ok"}`; a failure or timeout is reported, never raised, and the note stays saved. The command string is split shell-style (`shlex`); on Windows prefer a path without spaces or a small wrapper script.

Each part has its own key so `saved` alone never implies the others happened. Writes to `Logs/`, `log.md` and `index.md` themselves are never logged (no loops). `OBSIDIAN_BOOKKEEPING=0` switches validation, index and log off; the post-write command is independent of that switch.

## Run it

Requires the vault path in the environment and the `mcp` package:

```bash
export OBSIDIAN_VAULT_PATH="/path/to/your/vault"
uv run --no-project --with 'mcp>=2.3,<3' python integrations/obsidian-mcp-server/server.py
```

## Wire it into a client

Hermes Agent and most MCP clients take a launch command. Example client config entry:

```json
{
  "mcpServers": {
    "obsidian-second-brain": {
      "command": "uv",
      "args": ["run", "--no-project", "--with", "mcp>=2.3,<3", "python", "/abs/path/integrations/obsidian-mcp-server/server.py"],
      "env": { "OBSIDIAN_VAULT_PATH": "/path/to/your/vault" }
    }
  }
}
```

For Hermes specifically, add the server to its MCP config; Hermes picks the tools up through `discover_mcp_tools()` with zero Hermes-specific code. The same server works unchanged in Claude Desktop / Claude Code / Cursor.

## Testing

`vault_ops.py` is covered by a standalone harness (search / read / save / path-guard) - no `mcp` install needed. `live_test.py` runs the full MCP round-trip with a real client:

```bash
# read-only (safe against a real vault)
OBSIDIAN_VAULT_PATH=/path/to/vault uv run --no-project --with 'mcp>=2.3,<3' python live_test.py "your query"
# also write one test note to Inbox/
OBSIDIAN_VAULT_PATH=/path/to/vault uv run --no-project --with 'mcp>=2.3,<3' python live_test.py --save "your query"
```

Live-test checklist:
  - [x] Server starts and an MCP client completes the handshake.
  - [x] Client lists the three tools.
  - [x] Client calls `obsidian_search` (results), `obsidian_read_note` (content), `obsidian_save_note` (writes a valid AI-first note to `Inbox/`). Verified 2026-06-06 via `live_test.py` against both a throwaway vault and a real vault (read-only).
  - [ ] Connect from a real Hermes instance and confirm the tools appear via `discover_mcp_tools()`.

## Notes

- Search is a bounded linear scan (good for small/medium vaults; large vaults want an index).
- `vault_ops.py` is intentionally dependency-free and overlaps with the memory-provider integration; the two are separate artifacts and can later share a common module if both are kept.
- `OSB_SEARCH_LOG=1` (environment or toolkit config) logs each `obsidian_search` query, result count and top paths to a local file outside the vault. Off by default, never stores note content. See `scripts/eval/README.md`.
