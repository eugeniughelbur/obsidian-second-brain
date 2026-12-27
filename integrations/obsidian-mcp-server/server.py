# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Obsidian Second Brain MCP server.

Exposes the vault as a set of MCP tools so any MCP client - Hermes Agent (via
`discover_mcp_tools()`), Claude Desktop, Claude Code, Cursor - can search, read,
and add notes to an Obsidian vault. This is the "second brain as a tool" connector
(GitHub Issue #60): it does NOT touch the agent's own memory; it gives the agent a
doorway into the knowledge vault.

Run:
    OBSIDIAN_VAULT_PATH=/path/to/vault uv run --no-project --with 'mcp>=2.3,<3' python server.py

or wire it into a client's MCP config (see README.md).
"""

# DO NOT add `from __future__ import annotations` to this module.
#
# Symptom if you do: the server dies during startup and the client lists zero
# vault tools, with "issubclass() arg 1 must be a class" in the logs.
#
# Cause: PEP 563 turns every annotation in this module into a plain string.
# fastmcp inspects each tool's signature at registration time and calls
# `issubclass(param.annotation, Context)` to find the context parameter.
# `issubclass` needs a real class, so a string annotation raises TypeError on
# the FIRST @mcp.tool() it walks, which aborts registration for all of them.
#
# This is a fastmcp limitation, not a defect in this file. Annotations below
# are therefore evaluated eagerly at import time, so every name used in an
# annotation on a decorated function must be importable at module scope
# (no `if TYPE_CHECKING:` guarded names in those positions).
#
# The plugin pins `mcp>=2.3,<3` (since 2026-12): 2.3 speaks MCP protocol
# 2026-07-28, which the skills extension needs (see skills_ext.py). On 2.3 all 17 tools register with the import absent. The
# server must still run on every 1.x too: installs registered by the older
# `mcp<2` launch command (scripts/setup.sh before 2026-12) keep resolving 1.x,
# and a resolver that lands on an old 1.x such as 1.9.4 hits the issubclass
# path above. Leaving the import out keeps both lines working. Recheck the
# issubclass path before ever bringing it back.

import json
import sys
from pathlib import Path

# Make `vault_ops` importable regardless of the working directory the client
# launches us from.
sys.path.insert(0, Path(__file__).parent.as_posix())

import skills_ext  # noqa: E402
import vault_ops  # noqa: E402

sys.path.insert(0, (Path(__file__).resolve().parents[2] / "scripts").as_posix())
import search_log  # noqa: E402,I001

# MCP SDK moved the server class between major versions: it is `FastMCP` in
# mcp v1 (`mcp.server.fastmcp`) and was renamed to `MCPServer`
# (`mcp.server.mcpserver`) in mcp v2. Both expose the same `.tool()` decorator
# and `.run()` entrypoint, so we select whichever the installed SDK ships and
# keep the rest of this module version-agnostic.
try:  # mcp v2+
    from mcp.server.mcpserver import MCPServer as _MCPServerClass  # noqa: E402
except ModuleNotFoundError:  # mcp v1
    from mcp.server.fastmcp import FastMCP as _MCPServerClass  # noqa: E402

mcp = _MCPServerClass("obsidian-second-brain")


@mcp.tool()
def obsidian_search(query: str, limit: int = 6) -> str:
    """Search the Obsidian vault for relevant notes.

    Returns ranked matches with a snippet and the vault-relative path of each
    note (pass that path to obsidian_read_note to read the whole note).
    """
    results = vault_ops.search(query, limit=limit)
    search_log.log_search("mcp", query, results)
    return json.dumps({"results": results})


@mcp.tool()
def obsidian_read_note(path: str, offset: int = 0, limit: int = 20_000) -> str:
    """Read a vault note by path with explicit pagination.

    If `truncated` is true, call again with the returned `next_offset` until it
    is null. This avoids silently losing the newest part of large dossiers.
    """
    return json.dumps(vault_ops.read_note(path, offset=offset, limit=limit))


@mcp.tool()
def obsidian_save_note(
    title: str,
    content: str,
    type: str = "note",
    tags: list[str] | None = None,
    path: str | None = None,
    summary: str | None = None,
) -> str:
    """Save a new AI-first note.

    `path` is an optional vault-relative markdown path such as
    `wiki/entities/Ada Lovelace.md`. Omit it for a dated Inbox capture.
    `summary` becomes the platform-neutral `## For future agent` preamble. If
    content already begins with a legacy or generic future-agent heading, the
    server normalizes it and never duplicates it.

    If content begins with its own YAML frontmatter block (`---` lines), the
    server merges it into the note's one block rather than writing a second:
    every key in it is kept as written, and only missing `type`, `date`,
    `tags`, `ai-first` and `source` are filled in from the arguments, so a
    `type:` or `tags:` in the block wins over `type` and `tags`. Use this to
    set fields the arguments do not cover, such as `status` or `sources`.

    The result reports the write and its bookkeeping separately: `saved`,
    `validation` (ok, issues), `index` (what happened in index.md), `log` (the
    operation-log file written), and `post_write` when OBSIDIAN_POST_WRITE_CMD
    is set. "saved" alone never implies the rest happened.
    """
    return json.dumps(
        vault_ops.save_note(
            title, content, note_type=type, tags=tags, path=path, summary=summary
        )
    )


@mcp.tool()
def obsidian_capture(text: str, tags: list[str] | None = None) -> str:
    """Quick-capture an idea or thought as a lightweight note (type: idea) in the vault.

    Bookkeeping is done by the server and reported alongside `saved`: validation,
    an index.md entry when the catalog has an `## Inbox/` section, the operation-log
    line, and the outcome of OBSIDIAN_POST_WRITE_CMD when it is configured.
    """
    return json.dumps(vault_ops.capture_idea(text, tags=tags))


@mcp.tool()
def obsidian_update_note(
    path: str,
    append: str | None = None,
    heading: str | None = None,
    set_fields: dict[str, str] | None = None,
) -> str:
    """Guarded edit of an EXISTING vault note (curator mode).

    Appends a section (`append`, optionally under a `## heading`) and/or sets
    frontmatter fields (`set_fields`, e.g. {"owner": "alex"}). Stamps `updated`
    with today's date, even on append. Replacing an inline list requires
    another flat inline list. If any edit would overwrite a block list, mapping
    or multiline value, the entire update is refused. For those edits use
    obsidian_replace_text. Paths must stay inside the vault. To create a new
    note, use obsidian_save_note.

    `status` is not a free-form label: the values superseded, declined,
    rejected, archived, obsolete, cancelled, closed, parked, inactive and done
    fade the note in every future vault search. Setting one is closer to
    archiving than to labelling, so only set it when the note genuinely no
    longer holds. The response echoes a `faded` field when it happens.
    """
    return json.dumps(
        vault_ops.update_note(path, append=append, heading=heading, set_fields=set_fields)
    )


@mcp.tool()
def obsidian_replace_text(path: str, old_text: str, new_text: str) -> str:
    """Guarded exact patch of an existing note.

    The old block must occur exactly once. The operation is atomic and refuses
    protected directories, path escapes, missing anchors, and ambiguous matches.
    """
    return json.dumps(vault_ops.replace_text(path, old_text, new_text))


@mcp.tool()
def obsidian_move_note(source: str, destination: str) -> str:
    """Move a markdown note inside the vault without overwriting a destination.

    Use to graduate Inbox captures into canonical entity/project folders. The
    result reminds callers to repair any path-qualified links to the old path.
    """
    return json.dumps(vault_ops.move_note(source, destination))


@mcp.tool()
def obsidian_validate_note(path: str) -> str:
    """Check a note for AI-first compliance and unresolved wikilinks.

    Returns {path, ok, issues}: missing frontmatter or required keys
    (type/date/tags/ai-first), a missing/empty future-agent preamble, and
    any `[[wikilink]]` whose target note does not exist. Use before/after a
    write to keep the vault self-consistent.
    """
    return json.dumps(vault_ops.validate_note(path))


@mcp.tool()
def obsidian_backlinks(target: str) -> str:
    """List every note that links to `target` via [[wikilink]].

    `target` is a note title/stem or vault-relative path. Use to understand how
    a note is referenced before editing or to navigate the knowledge graph.
    A name that matches several notes returns `candidates`; retry with one path.
    """
    return json.dumps(vault_ops.backlinks(target))


@mcp.tool()
def obsidian_query(
    type: str | None = None,
    tags: list[str] | None = None,
    status: str | None = None,
    fields: dict[str, str] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    changed_since: str | None = None,
    folder: str | None = None,
    sort: str = "updated",
    limit: int = 20,
    include_faded: bool = False,
) -> str:
    """Filter notes by frontmatter instead of words. All filters combine (AND).

    `tags`: note must carry all. `fields`: scalar field equals value, any case.
    `date_from`/`date_to`: on `date:`. `changed_since` (YYYY-MM-DD): last
    updated: > date: > file mtime. Recently changed notes: call with only
    changed_since, newest first. `folder`: path prefix. `sort`: updated (newest
    first), date, title. `limit` max 100. Faded statuses (superseded, archived,
    done...) are hidden unless `status` names one or include_faded is true.
    Returns rows plus `total` and `truncated`.
    """
    return json.dumps(
        vault_ops.query_notes(
            type=type, tags=tags, status=status, fields=fields, date_from=date_from,
            date_to=date_to, changed_since=changed_since, folder=folder, sort=sort,
            limit=limit, include_faded=include_faded,
        )
    )


@mcp.tool()
def obsidian_read_notes(paths: list[str]) -> str:
    """Read up to 20 notes in one call. One bad path does not fail the batch.

    Each note is capped at 8000 characters and the call at 60000; a cut note
    has `truncated` and `next_offset` for obsidian_read_note.
    """
    return json.dumps(vault_ops.read_notes(paths))


@mcp.tool()
def obsidian_path(source: str, target: str, max_hops: int = 6) -> str:
    """Shortest chain of links between two notes: how is X connected to Y.

    `source`/`target`: vault-relative path, title or alias. Links count both
    ways; each step reports its real direction and any typed relation. An
    ambiguous name returns candidates instead of guessing.
    """
    return json.dumps(vault_ops.link_path(source, target, max_hops=max_hops))


@mcp.tool()
def obsidian_neighbors(note: str, limit: int = 50) -> str:
    """Everything directly linked to one note, in one call. Read-only.

    `note`: vault-relative path, title or alias. Returns `outgoing` (notes it
    links to), `dangling` (link names with no note yet), `incoming` (notes that
    link to it) and `typed` (`relations:` frontmatter edges in both directions,
    each with path, type and direction out/in), plus `counts` with the full
    totals. Each list is capped at `limit` (max 200); `truncated` says if a
    cap bit. When several notes share a name, only folder-qualified links
    count as incoming. An ambiguous name returns `candidates`; retry with one
    path. For a chain between two notes use obsidian_path.
    """
    return json.dumps(vault_ops.neighbors(note, limit=limit))


@mcp.tool()
def obsidian_daily_note(date: str = "") -> str:
    """Read today's daily note, or another day's, in one call. Read-only.

    `date`: "" or "today" (local date), "yesterday", or YYYY-MM-DD. Returns
    {date, path, exists, content, truncated}; content is capped at 8000
    characters. If the note does not exist, `exists` is false and `path` is
    where /obsidian-daily would create it; this tool never creates or changes
    a note. The folder follows the vault's folder map (wiki/daily or Daily).
    """
    return json.dumps(vault_ops.daily_note(date))


@mcp.tool()
def obsidian_vault_health() -> str:
    """Bounded structural health check of the vault.

    Returns counts plus capped samples of orphan notes (no links in or out),
    wanted notes (a link exists but its target note does not yet - a wishlist,
    not an error), and notes with no frontmatter. Use to decide what to curate.
    """
    return json.dumps(vault_ops.vault_health())


@mcp.tool()
def obsidian_list_skills(query: str = "") -> str:
    """List the obsidian-second-brain skills (commands) available to run.

    Use this to discover higher-level behaviors beyond raw search/read/save -
    e.g. ingest a source, capture and graduate ideas, reconcile contradictions.
    Pass a few words as `query` (e.g. "youtube" or "fix contradictions") to get
    only the matching skills, best first, instead of the full list.
    Then call obsidian_get_skill(name) to get the steps.
    """
    return json.dumps(vault_ops.skills_listing(query))


@mcp.tool()
def obsidian_get_skill(name: str) -> str:
    """Get a skill's playbook (step-by-step instructions) by name.

    Returns instructions you should then execute yourself, using the other
    obsidian_* tools for the actual vault reads and writes. Example names:
    'obsidian-ingest', 'idea-discovery', 'obsidian-find', 'obsidian-save'.
    """
    return json.dumps(vault_ops.get_skill(name))


# Also serve the skills through the MCP Skills extension, for hosts that
# discover skills natively. A failed patch leaves the tools above untouched.
skills_ext.install(mcp)


if __name__ == "__main__":
    mcp.run()
