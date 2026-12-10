# obsidian-second-brain - architecture

How the layers fit together. This document describes the system: its components, how they connect, and how data flows from a slash command to a vault note. For the per-command operating manual see `SKILL.md`; for the contributor rules see `CLAUDE.md`.

Last reviewed against commit `ff0319c` (2026-06-05).

---

## System overview

obsidian-second-brain is a cross-CLI **skill** (not a plugin, not a hosted service) that turns any Obsidian vault into an AI-first second brain. One platform-neutral command source compiles to eight AI CLIs - Claude Code, Codex CLI, Gemini CLI, OpenCode, Antigravity, Hermes, Pi, Grok Bot - through a build-time adapter pattern. At runtime a slash command reads and writes the user's vault as plain markdown; commands shell out to Python helpers for anything deterministic (vault health, research fetches, codebase scans).

- **53 commands**, grouped by `category:` frontmatter: vault 19, thinking 14, research 8, meta 12.
- **48 commands are cross-platform.** Only `/obsidian-calendar` carries `exclude: [codex-cli, gemini-cli, opencode, hermes, pi, agent-skills, grok-bot]` because it depends on the Google Calendar MCP, so it ships on Claude Code only. The Codex / Gemini / OpenCode / Hermes / Pi / Agent Skills / Grok Bot builds ship 48.
- A research toolkit that is key-less by default (free public sources) and uses Grok + Perplexity + Gemini when keys are present.
- An opt-in background agent plus optional user-scheduled agents.
- MIT licensed.

The AI-first vault rule ties it all together: every note a command writes is designed for future agent retrieval, not human reading. The canonical spec is `references/ai-first-rules.md`, referenced from `_CLAUDE.md` Section 0 and from every command that writes to the vault.

---

## The adapter pattern (the core idea)

`commands/` is the single source of truth. The build compiles it per platform instead of maintaining eight command sets.

- `commands/<name>.md` uses Claude Code's slash-command shape and declares `description:`, `category:`, `triggers_en:`, and optional `exclude:` frontmatter.
- `scripts/build.sh` orchestrates the `adapters/` layer. `bash scripts/build.sh` builds all platforms; `--platform <name>` builds one.
- The **Claude Code adapter is an identity copy**. The other seven adapters translate per platform: `codex-cli`, `hermes`, `agent-skills`, and `grok-bot` emit **native skills** (one `SKILL.md` per command; `agent-skills` is a single spec-compliant `.agents/skills/` tree that Codex CLI, OpenCode, and Google Antigravity all read, with a shared `obsidian-core` engine skill; `grok-bot` emits Grok Bot / Sand skills that use the `user-obsidian-second-brain` MCP server for vault I/O), `pi` emits a Pi package (`.pi/prompts/` + `.pi/skills/`), and `gemini-cli` / `opencode` emit a dispatcher file (`GEMINI.md` / `AGENTS.md`) with an auto-generated routing table built from each command's `description:`, grouped by `category:` then language, plus the command bodies under `.gemini/` / `.opencode/`.
- Claude-specific wording is neutralized for the other CLIs (for example `Read tool` becomes `read files`).
- Output lands in `dist/<platform>/`, which is gitignored and regenerated - never hand-edited.

**Consequence for contributors:** to add or change a command, edit only `commands/<name>.md`. The adapters pick it up on the next build. No adapter change is needed.

---

## Repo layout

| Path | Role |
|---|---|
| `commands/` | 53 slash-command definitions, one `.md` each. The platform-neutral source and the product surface. |
| `references/` | Shared specs the commands link to. `ai-first-rules.md` is the canonical, non-negotiable vault-write spec. |
| `scripts/` | Python and Shell engine: build orchestrator, vault tooling, research toolkit, codebase scanner. |
| `adapters/` | Platform translation layer. `lib.sh` plus one `adapter.sh` per CLI. |
| `hooks/` | Claude Code hooks: AI-first write validation, session-start context injection, opt-in background agent. |
| `dist/` | Build output, one tree per platform. Gitignored. Regenerate with `scripts/build.sh`. |
| `tests/` | Smoke tests and fixtures, run in CI. |
| `examples/sample-vault/` | Fictional AI-first notes that show what good output looks like. |
| `SKILL.md` | Full operating manual loaded when the skill activates. |
| `architecture.md` | This document. |
| `README.md` | Public-facing docs on github.com. |
| `pyproject.toml` | Python dependencies, managed via `uv`. |

```
obsidian-second-brain/
|-- commands/            # 53 command .md files (the source)
|-- references/          # ai-first-rules.md (canonical) + schemas + templates + bases/
|-- scripts/             # build.sh, lib.sh, vault tooling, research/, architect_scan.py, ...
|-- adapters/            # lib.sh + {claude-code,codex-cli,gemini-cli,opencode,hermes,pi,agent-skills,grok-bot}/adapter.sh
|-- hooks/               # validate-ai-first.sh, load_vault_context.py, obsidian-bg-agent.sh
|-- dist/                # build output per platform (gitignored)
|-- tests/               # smoke tests + CI fixtures
|-- examples/sample-vault/
|-- SKILL.md  architecture.md  README.md  pyproject.toml
```

---

## Architecture diagram

```mermaid
graph TD
  REF["references/<br/>specs (ai-first-rules.md = canonical)"]
  CMD["commands/<br/>53 .md, platform-neutral source"]
  SCR["scripts/<br/>engine + research toolkit + build.sh"]
  ADP["adapters/<br/>lib.sh + 8 platform adapters"]
  HK["hooks/<br/>validate-ai-first, context loader, bg-agent"]
  DIST["dist/&lt;platform&gt;/<br/>build output (gitignored)"]
  VAULT["User's Obsidian vault<br/>(AI-first markdown notes)"]

  REF -. spec referenced by .-> CMD
  CMD -- "scripts/build.sh + adapters/" --> ADP
  ADP -- "compile per platform" --> DIST
  CMD -- "invoke (deterministic work)" --> SCR
  SCR -- "write notes" --> VAULT
  CMD -- "write notes" --> VAULT
  HK -- "validate writes / inject context" --> VAULT
```

---

## Command categories

Commands are grouped by `category:` frontmatter, not by folder. Counts reflect the current `commands/` source. `/obsidian-calendar` is excluded from the Codex / Gemini / OpenCode / Hermes / Pi / Agent Skills / Grok Bot builds (it needs the Google Calendar MCP), so it ships on Claude Code only.

### Vault (16)
Vault management: saving, organizing, searching, scheduling, maintaining.

`/obsidian-save` `/obsidian-daily` `/obsidian-log` `/obsidian-task` `/obsidian-person` `/obsidian-capture` `/obsidian-catchup` `/obsidian-find` `/obsidian-recap` `/obsidian-board` `/obsidian-board-hygiene` `/obsidian-project` `/obsidian-projects` `/obsidian-recurring` `/obsidian-world` `/obsidian-calendar` (Claude Code + Pi only)

### Thinking (14)
Use vault history to generate insight, challenge assumptions, surface patterns, and record decisions.

`/obsidian-challenge` `/obsidian-emerge` `/obsidian-connect` `/obsidian-graduate` `/obsidian-decide` `/obsidian-distill` `/obsidian-reconcile` `/obsidian-review` `/obsidian-synthesize` `/obsidian-learn` `/obsidian-panel` `/obsidian-brainstorm` `/idea-discovery` `/vault-deep-synthesis`

### Research (8)
AI-powered research and ingestion; findings save to the vault following the AI-first rule.

`/research` `/research-deep` `/notebooklm` `/x-read` `/x-pulse` `/youtube` `/podcast` `/obsidian-ingest`

### Meta (10)
Bootstrap, audit, export, visualize, document, coordinate agents, and extend the system itself.

`/obsidian-init` `/obsidian-health` `/obsidian-export` `/obsidian-visualize` `/obsidian-retrieval-eval` `/obsidian-architect` `/obsidian-merge` `/obsidian-reindex` `/crew` `/create-command`

---

## The AI-first rule (non-negotiable)

Every command that writes to a vault must follow `references/ai-first-rules.md`. Notes are built for future agent retrieval:

- A `## For future agent` preamble at the top of every note.
- Rich frontmatter: `type`, `date`, `tags`, `ai-first: true`, plus type-specific fields.
- `[[wikilinks]]` for every person, project, idea, decision, and concept referenced.
- External claims carry recency markers like `(as of 2026-04, source.com)` with the source URL inline.
- Confidence levels (`stated | high | medium | speculation`) where applicable.
- Anti-fabrication and search-completeness are hard rules: never invent facts, never claim absence without an exhaustive search, mark unknowns as `TBD`.

`ai-first-rules.md` also holds the per-type frontmatter schemas (daily, project, person, task, decision, devlog, review, research, adr, the thinking-tool types, agenda-snapshot, meeting, recurring-task, workflow, corrections-log, architecture-overview, architecture-module).

---

## Research toolkit

Lives under `scripts/research/`. One Python entry point per research command plus a `lib/` layer.

- **Keyed mode:** Perplexity's Agent API for web research, Grok (xAI Agent Tools API, default grok-4) for X and live search, Gemini File Search for vault-grounded NotebookLM queries. The Sonar model names in `.env` map to Perplexity effort levels in `lib/perplexity.py`.
- **Free key-less mode:** when no Perplexity key is set, `/research` and `/research-deep` fall back to roughly ten free public sources (Wikipedia, HackerNews, arXiv, Reddit, Lobsters, dev.to, OpenAlex, Semantic Scholar, CrossRef, DuckDuckGo), plus Tavily/Brave when keyed via `scripts/research/lib/`, and Claude synthesizes the dossier. This removed the project's single biggest adoption barrier - the toolkit no longer hard-errors without a paid key.
- **Other ingest:** `/youtube` (transcript via `youtube-transcript-api`), `/podcast` (RSS via `feedparser`).

Configuration is read from the environment or `~/.config/obsidian-second-brain/.env`; `OBSIDIAN_VAULT_PATH` is required so notes save to the right vault on any machine.

Python dependencies (`pyproject.toml`, managed via `uv`): `openai`, `requests`, `python-dotenv`, `youtube-transcript-api`, `google-api-python-client`, `google-genai`, `feedparser`.

---

## Crew (shared agent logbook)

Crew is the one command that runs without a vault. `scripts/crew.py` is a single standard-library Python file, so it needs no `uv` environment.

- **Storage.** One markdown file per day (`YYYY-MM-DD.md`, one line per job: time, agent, area, outcome, evidence) and one `lessons.md` table. The folder is `--dir`, then `CREW_DIR`, then the saved setup, then the vault's `wiki/team/`, then `~/crew`.
- **Writes.** Every write takes a sidecar lock (`.crew.lock`) and replaces the file atomically. Inputs are cleaned to one line, `|` is replaced, and `<` / `>` are escaped so a record cannot forge a marker.
- **Reads.** `show --new` keeps a cursor per agent and session under `.crew-readers/`. It returns the newest 50 job records from other agents, then open lessons for the reader, and counts older job records. Kept and dropped lessons stay out of `--new`. Hook reads stay under the host size limit (9,000 characters for Claude Code and Cursor, 5,000 for Codex) and print nothing when there is nothing new. Cursor prints `{}` in that case, because it parses hook stdout as JSON and empty output does not parse. Open lessons that do not fit are named by ID, and `show --id` prints one in full. Once a day a hook read deletes cursors that no read has used for 30 days. Every read starts with a records-not-instructions header.
- **Setup.** `/crew setup` copies the helper to `~/.config/crew/`, then merges read hooks: Claude Code and Codex on `SessionStart` + `UserPromptSubmit`, Cursor on `sessionStart` + `postToolUse` (`additional_context` JSON). It replaces only hook commands it recorded itself and only its own marked rules sections. Grok Bot gets a profile block to paste.
- **Lessons.** A lesson stays `open` until a human runs `keep` or `drop`. `keep` writes a marked section into that agent's rules file (`CLAUDE.md`, `AGENTS.md`, `crew.mdc`, or the Grok Bot profile draft). `archive` moves decided lessons to `lessons-archive.md`. New IDs count both files, so an ID is never reused.
- **No loop.** Crew starts no scheduler, daemon, or message sender. Agents read the log when their own hooks fire.

---

## Hooks (Claude Code)

Hooks enforce the rules mechanically instead of relying on the model to remember them. `hooks/hooks.json` registers them for Claude Code. Codex has the same `PreToolUse` / `PostToolUse` events: `scripts/setup_codex_hooks.py` registers the validator (after `apply_patch`) and the vault-first reminder (before `Bash`) in `~/.codex/hooks.json`. Cursor runs Claude Code hooks, the plugin's `hooks/hooks.json` included, while its Third-Party Imports setting is on (the default), mapping `Bash` to `Shell` and `Write`/`Edit` to `Write`; the reminder reads `Shell` like `Bash`. Without the plugin, `scripts/setup_cursor_hooks.py` registers the validator (after `Write`) and the reminder (before `Shell`) in Cursor's own `~/.cursor/hooks.json`; it writes nothing when the plugin is installed, as Cursor would then run both. On hosts with no hook wiring, the AI-first rule rests on the in-body command instructions and `scripts/check_notes.py`.

- **`vault-first-nudge.sh`** (`PreToolUse` on Grep/Glob/Bash). Reminds the agent to use OSB search over plain grep in the vault, and, when a shell command writes a note, that the write-time check did not run on it. Warn-only.
- **`validate-ai-first.sh`** (`PostToolUse` on Write/Edit; `apply_patch` in Codex). Warns when a vault markdown write is missing AI-first frontmatter or the `## For future agent` preamble. Check 5 is the substitution-character gate (em-dash, curly quotes, Unicode math).
- **`load_vault_context.py`** (`SessionStart`). Injects `_CLAUDE.md` / `index.md` / recent log once per session so commands do not re-read the operating manual every turn.
- **`obsidian-bg-agent.sh`** (`PostCompact`, opt-in). On context compaction it spawns a headless `claude -p` in the vault to propagate the session summary into notes. Ships inert; arms only with `OBSIDIAN_BG_AGENT_ENABLED=1`. It only adds or updates - never deletes, archives, or merges.
- **`obsidian-idle-save.sh`** (`Stop` + `SessionEnd`, opt-in). After a reply, if the chat stays quiet for 5 minutes, or when the chat ends, it spawns a headless `claude -p` in the vault that saves the new turns since the last save, the way `/obsidian-save` would. Only what was said reaches the model, redacted. Ships inert; arms only with `OBSIDIAN_IDLE_SAVE_ENABLED=1`. Same tool limits as the PostCompact agent.

---

## Scheduled agents

Scheduled maintenance is a usage pattern, not a set of bundled cron files. The skill does not ship `.plist` or crontab artifacts; instead the user tells Claude which commands to run on what cadence and Claude Code's scheduling system runs them autonomously. Typical uses: a morning daily-note + overdue-task pull, a nightly end-of-day summary, a weekly review, a periodic `/obsidian-health` audit.

Headless gotcha (documented in `SKILL.md`): custom slash commands do not expand in non-interactive mode. A cron or launchd job must point at the underlying command logic or a wrapper rather than relying on slash-command expansion, and launchd jobs must set an explicit `PATH` because launchd strips the environment.

---

## Runtime data flow (a command run, end to end)

```
User runs /obsidian-save (or any command)
        |
        v
Command body (from dist/<platform>/, compiled from commands/)
        |
        |-- references references/ai-first-rules.md (how to write)
        |-- invokes scripts/* for deterministic work (scan, fetch, health, build)
        v
Writes AI-first markdown notes to the vault
        |
        |-- validate-ai-first.sh checks the write (Claude Code)
        |-- propagation: updates index.md, the operation log, linked notes, daily note
        v
Vault is updated; future /obsidian-world and load_vault_context.py read that state back
```

Background path: on context compaction the opt-in PostCompact hook runs a headless `claude -p` that propagates the session summary into the vault silently.

---

## Key design principles

1. **One source, many platforms.** `commands/` is canonical; adapters compile, never fork.
2. **AI-first or it does not ship.** `ai-first-rules.md` is non-negotiable and enforced at write time.
3. **Deterministic work goes to scripts.** Commands describe intent; Python does the parsing, fetching, and scanning, then hands structured output back for synthesis.
4. **Search before create.** Never create a duplicate; never claim absence from memory.
5. **Propagate everything.** Every write updates linked notes, the index, and the operation log.
6. **Safe by default.** The background agent is opt-in and additive-only; `dist/` is regenerated, not edited; refresh-style commands (`/obsidian-architect`) use sentinel markers so re-runs never clobber hand edits.
7. **The vault compounds.** More writing means more context, which makes the AI a more capable partner over time.

<!-- author-credit -->

---

From [obsidian-second-brain](https://github.com/eugeniughelbur/obsidian-second-brain), created by Eugeniu Ghelbur (AI Automation Engineer working on agent memory). Questions or consulting: [LinkedIn](https://www.linkedin.com/in/eugeniu-ghelbur/) or [e.ghelbur@gmail.com](mailto:e.ghelbur@gmail.com). More: [The AI Operator](https://theaioperator.io/?utm_source=github&utm_medium=file-credit) | [X](https://x.com/eugeniu_ghelbur) | [GitHub](https://github.com/eugeniughelbur). MIT license.
