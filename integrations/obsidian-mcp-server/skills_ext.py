# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Serve the skills through the MCP Skills extension (`io.modelcontextprotocol/skills`).

Before this module, a client reached the skills only through the
`obsidian_list_skills` and `obsidian_get_skill` tools, so it had to know this
server's own tool names. Hosts that implement the extension (Claude, VS Code
with GitHub Copilot and Claude Code, as of 2026-12) find skills with
`skills/list` and read each one as a `skill://<name>/SKILL.md` resource, with a
SHA-256 digest they check before loading it. The spec:
https://github.com/modelcontextprotocol/ext-skills (SEP-2640, Final).

Every skill is one file. Its SKILL.md is generated from the command file:
frontmatter with `name` and `description`, then the same playbook text that
`obsidian_get_skill` returns. The digest covers exactly the bytes a read
returns, so the listing and the read always agree.

Needs mcp 2.x. The extension is defined on MCP protocol 2026-07-28, and hosts
read skills only over it: Claude Code 2.1.337 refuses `skills/get` unless the
connection negotiated 2026-07-28 ("protocolEra" modern), and mcp 1.x speaks
2025-11-25 at most. mcp 2.3 speaks 2026-07-28 and has public hooks for this
(`Server.add_request_handler` and `Server.extensions`), so no SDK internals
are patched. The SDK's own skills helper (python-sdk#3485) is merged but not
released as of 2026-12; it can replace these handlers once it ships. On mcp
1.x, `install()` declares nothing and the vault tools work as before.

Claude Code is left out by default: the plugin already gives it every skill
as a slash command, so the extension would list each skill twice. It gets an
empty `skills/list`, which the spec allows. `OBSIDIAN_MCP_SKILLS=on` lists
the skills to every client; `off` does not declare the extension at all.
"""

import hashlib
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

import vault_ops

EXTENSION = "io.modelcontextprotocol/skills"
MODE_ENV = "OBSIDIAN_MCP_SKILLS"
# Skills change only when the command files change, so 5 minutes is a safe
# freshness hint; the digest, not the TTL, is what a host trusts.
_TTL_MS = 300_000
# Agent Skills naming rule: lowercase letters, digits, single hyphens, 1-64 chars.
_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_URI_RE = re.compile(r"^skill://([^/?#]+)/SKILL\.md$")
_SKIPPED_CLIENTS = {"claude-code"}


def skill_uri(name: str) -> str:
    return f"skill://{name}/SKILL.md"


def build_skill(name: str) -> Optional[Tuple[Dict[str, str], str]]:
    """Return (frontmatter, SKILL.md text) for a servable skill, else None."""
    if not _NAME_RE.match(name or "") or len(name) > 64:
        return None
    skill = vault_ops.get_skill(name)
    if "instructions" not in skill or not skill.get("description"):
        return None
    frontmatter = {"name": name, "description": skill["description"]}
    # A JSON string is a valid YAML double-quoted scalar, so any description
    # round-trips to the same text a YAML parser reads back.
    text = (
        f"---\nname: {name}\ndescription: {json.dumps(skill['description'])}\n---\n\n"
        f"{skill['instructions']}\n"
    )
    return frontmatter, text


def _entry(name: str) -> Optional[Dict[str, Any]]:
    built = build_skill(name)
    if built is None:
        return None
    frontmatter, text = built
    data = text.encode("utf-8")
    uri = skill_uri(name)
    return {
        "uri": uri,
        "frontmatter": frontmatter,
        "resources": [
            {"uri": uri, "digest": "sha256:" + hashlib.sha256(data).hexdigest(), "size": len(data)}
        ],
    }


def skill_entries() -> List[Dict[str, Any]]:
    entries = (_entry(s["name"]) for s in vault_ops.list_skills())
    return [e for e in entries if e is not None]


def _name_from_uri(uri: str) -> Optional[str]:
    m = _URI_RE.match(uri or "")
    return m.group(1) if m else None


def list_result() -> Dict[str, Any]:
    return {
        "resultType": "complete",
        "skills": skill_entries(),
        "ttlMs": _TTL_MS,
        "cacheScope": "public",
    }


def get_result(uri: str) -> Optional[Dict[str, Any]]:
    name = _name_from_uri(uri)
    entry = _entry(name) if name else None
    if entry is None:
        return None
    return {"resultType": "complete", "skill": entry, "ttlMs": _TTL_MS, "cacheScope": "public"}


def read_skill(name: str) -> str:
    built = build_skill(name)
    if built is None:
        raise ValueError(f"unknown skill: {name}")
    return built[1]


def enabled_for(client_name: str) -> bool:
    mode = os.environ.get(MODE_ENV, "").strip().lower()
    if mode == "off":
        return False
    if mode == "on":
        return True
    return (client_name or "") not in _SKIPPED_CLIENTS


def _skip(reason: str) -> bool:
    print(f"obsidian-second-brain: skills extension not served ({reason})", file=sys.stderr)
    return False


def _client_name(ctx: Any) -> str:
    """The calling client's name: from the request's `_meta` on protocol
    2026-07-28, else from the session's initialize params."""
    meta = getattr(ctx, "meta", None)
    if isinstance(meta, dict):
        info = meta.get("io.modelcontextprotocol/clientInfo")
        if isinstance(info, dict) and info.get("name"):
            return str(info["name"])
    params = getattr(getattr(ctx, "session", None), "client_params", None)
    return str(getattr(getattr(params, "client_info", None), "name", "") or "")


def install(server: Any) -> bool:
    """Serve the extension from `server` (an mcp 2.x MCPServer). True if served."""
    try:
        import importlib.metadata

        version = importlib.metadata.version("mcp")
        if int(version.split(".")[0]) < 2:
            # Hosts read skills only over protocol 2026-07-28, which 1.x lacks.
            return False
        if os.environ.get(MODE_ENV, "").strip().lower() == "off":
            return False
        import mcp.types as t
        from mcp.shared.exceptions import MCPError

        low = getattr(server, "_lowlevel_server", None)
        if not hasattr(low, "add_request_handler") or not isinstance(
            getattr(low, "extensions", None), dict
        ):
            return _skip(f"mcp {version} has no add_request_handler or extensions map")

        class GetSkillParams(t.RequestParams):
            uri: str

        async def handle_list(ctx: Any, params: Any) -> Dict[str, Any]:
            result = list_result()
            if not enabled_for(_client_name(ctx)):
                result["skills"] = []
            return result

        async def handle_get(ctx: Any, params: Any) -> Dict[str, Any]:
            result = get_result(params.uri)
            if result is None:
                raise MCPError(t.INVALID_PARAMS, f"unknown skill: {params.uri}")
            return result

        low.add_request_handler("skills/list", t.PaginatedRequestParams, handle_list)
        low.add_request_handler("skills/get", GetSkillParams, handle_get)
        # A template, not one resource per skill: reads work, and the 42 skills
        # stay out of resources/list, which Claude Code shows in its @ menu.
        server.resource("skill://{name}/SKILL.md", mime_type="text/markdown")(read_skill)
        low.extensions[EXTENSION] = {}
        return True
    except Exception as e:  # never let the extension take the vault tools down
        return _skip(f"{type(e).__name__}: {e}")
