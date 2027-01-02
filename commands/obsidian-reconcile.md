---
description: Find and resolve contradictions in the vault - the vault maintains its own truth
category: thinking
triggers_en: ["find contradictions", "reconcile vault", "fix conflicts", "vault contradictions"]
triggers_fr: ["trouve les contradictions dans mes notes", "mes notes se contredisent", "règle les contradictions du vault", "quelle note dit vrai"]
triggers_de: ["Widersprüche finden", "Vault abgleichen", "Konflikte lösen", "Widersprüche im Vault"]
triggers_es: ["busca contradicciones", "concilia el vault", "resuelve los conflictos", "contradicciones en el vault"]
triggers_pt: ["encontre contradições", "reconcilie o vault", "corrija conflitos", "contradições do vault"]
triggers_ru: ["найди противоречия", "устрани противоречия", "заметки спорят друг с другом", "сведи заметки к одной правде"]
triggers_ko: ["모순 찾아줘", "노트끼리 충돌하는 거 해결해줘", "서로 안 맞는 내용 바로잡아줘", "보관함 내용 일관되게 맞춰줘", "볼트 내 모순되는 내용 정리해줘", "충돌하는 노트들 맞춰줘", "오래된 사실이랑 새 기록 정합성 맞춰줘"]
triggers_ja: ["ノートの矛盾を探して", "ノート同士で言ってることが違う", "どっちのノートが正しいの", "矛盾してる内容を直して"]
triggers_zh: ["找出知识库里的矛盾", "解决笔记之间的冲突", "核对相互矛盾的说法", "让知识库里的事实保持一致"]
---

Use the obsidian-second-brain skill. Execute `/obsidian-reconcile $ARGUMENTS`:

The optional argument is a topic or entity to focus on. If not provided, scan the whole vault.

**Report-only mode.** `/obsidian-reconcile --report-only [topic]` finds and proves contradictions, prints them, and leaves every file in the vault as it was. The flag is not part of the topic. A request in words counts too ("only report", "do not change anything"), and so do `--preview` and `--dry-run`. Without one of these, it is a normal run. In report-only mode:

- Run steps 1, 2, 3 and 4. Skip 2b, 5, 6 and 6b: no checkpoint, no rewrite, no conflict note, no `index.md` rebuild, no operation-log entry, no daily note. Then go to **Report-only output** in step 7.
- Create, edit, move or delete nothing inside the vault, scratch files included. Tell every subagent the same: read, return findings, write nothing.
- This beats any standing rule in `_CLAUDE.md` to log each operation or save each run.
- Do not offer to apply the fixes inside this run. Applying them is a separate `/obsidian-reconcile` run that the user starts.

1. Read `_CLAUDE.md` first if it exists in the vault root
2. Read `index.md` to understand the full vault landscape (when it is over about 20 KB, search first and read only the sections this step needs)

2b. **Checkpoint (before the first write; not in report-only mode).** Take a checkpoint so the run can be undone: `uv run --directory "SKILL_ROOT" scripts/vault_checkpoint.py --vault <vault> begin --label obsidian-reconcile`, and keep the `id` from its JSON. If it prints `"skipped": true` or `"ok": false`, carry on without one: a checkpoint failure never blocks this command.

3. Spawn parallel subagents to find contradictions:
   - **Claims agent**: scan the concepts and projects folders (resolved per `references/folder-map.md`) for factual claims - find pairs that contradict each other
   - **Entity agent**: scan the entities folders (resolved per `references/folder-map.md`, which gives Obsidian-style vaults a separate folder for some entity kinds) for outdated roles, companies, or descriptions that conflict with newer sources
   - **Decisions agent**: scan the decisions folder (resolved per `references/folder-map.md`) and project Key Decisions for reversed or superseded decisions that were never updated
   - **Source freshness agent**: compare `raw/` source dates against `wiki/` page dates - flag wiki pages that reference old sources when newer ones exist on the same topic

   The claims, entity and decisions agents return each contradiction as two claims, one per side. Each claim has the note's vault-relative `path`, the `line` number, and a `quote`: one line copied character for character from that note, at least 12 characters long. A contradiction without both quotes is not a finding. Pass this format to every subagent.

4. Prove each contradiction before acting on it. Send both claims to the checker (the skill root's absolute path was given at session start as **Skill root**; substitute it for `SKILL_ROOT`):

   ```bash
   uv run --directory "SKILL_ROOT" scripts/verify_quotes.py --path <vault> <<'EOF'
   [{"path": "<note path>", "line": 12, "quote": "<line copied from that note>"},
    {"path": "<other note path>", "line": 40, "quote": "<line copied from that note>"}]
   EOF
   ```

   - Both claims must come back `"ok": true`. If either fails, drop the contradiction: no rewrite, no conflict note. List it under **Dropped as unproven** with the `reason` the checker gave.
   - Use `found_line` from the output, not the line the subagent gave.
   - Source freshness findings compare dates, not claims, so they skip this step.

   For each proven contradiction, evaluate:
   - **Which source is newer?** (date comparison)
   - **Which source is more authoritative?** (peer-reviewed > blog post > transcript > opinion)
   - **Is this a genuine contradiction or an evolution?** (someone changing their mind is not a contradiction - it's growth)

5. Resolve each contradiction (not in report-only mode):
   - **Clear winner**: rewrite the outdated page with current info. Add a `## History` section noting what changed and why, with the proven quote it replaced: "Previously stated X (source: raw/articles/old-article.md, 2025-11-01). Updated to Y based on newer evidence (source: raw/articles/new-article.md, 2026-03-15)."
   - **Genuinely ambiguous**: create `Conflict - Topic.md` in the decisions folder (resolved per `references/folder-map.md`; `type: conflict`, schema in `references/ai-first-rules.md`) documenting both sides with their verbatim quotes and `path:line`, the evidence for each, and mark as `status: open` for the user to decide
   - **Evolution**: update the entity/concept page to reflect the current state and add the historical context

6. After all resolutions (not in report-only mode):
   - Rebuild affected sections of `index.md`
   - Append to the operation log: if `Logs/` exists write `**HH:MM** - reconcile | X contradictions reported, P proven, D dropped as unproven, Y auto-resolved, Z flagged for user` to `Logs/YYYY-MM-DD.md`; otherwise append `## [YYYY-MM-DD] reconcile | X contradictions reported, P proven, D dropped as unproven, Y auto-resolved, Z flagged for user` to `log.md`
   - Update today's daily note with a reconciliation summary

6b. **Checkpoint (after the last write; not in report-only mode).** Close the checkpoint (skip if you have no `id`): `uv run --directory "SKILL_ROOT" scripts/vault_checkpoint.py --vault <vault> end <id>`. Mention the id in the report so `/obsidian-undo` can roll the run back.

7. Report back:
   - **Auto-resolved** (list with old claim → new claim and why)
   - **Flagged for user** (genuinely ambiguous - needs human judgment)
   - **Stale pages updated** (pages rewritten with fresher sources)
   - **Dropped as unproven** (each claim, its `path`, and the checker's `reason`)

   **Report-only output.** Print this in the chat instead of the list above, and save it nowhere:
   - First line: `Report only: no vault files were changed.` Say this only if it is true. If anything was written, name the file and say so first.
   - **Would rewrite** (clear winner): both quotes, each with its `path:found_line` and date, which one holds and why, and the replacement text a normal run would write
   - **Needs your decision** (genuinely ambiguous): both quotes with `path:found_line`, and the evidence for each side
   - **Would update as evolution**: the old state, the new state, and the note that changes
   - **Stale pages**: each wiki page, the older source it cites, and the newer source it misses
   - **Dropped as unproven**: same as above
   - Last line: the counts, `X reported, P proven, D dropped as unproven`, and that running `/obsidian-reconcile` without the flag scans again and applies the fixes. The checker proves that each quote is in its note. It does not prove that the two claims conflict, so the user should read both quotes before running it.

The vault should never contain two pages that disagree without knowing they disagree. Contradictions are either resolved or explicitly documented as open questions. A contradiction nobody can quote is not resolved at all: rewriting a note to fix a disagreement that is not there puts a new error into the vault.

---

**AI-first rule:** Every note created or updated by this command MUST follow `references/ai-first-rules.md` - `## For future agent` preamble, rich frontmatter (`type`, `date`, `tags`, `ai-first: true`, plus type-specific fields), recency markers per external claim, mandatory `[[wikilinks]]` for every person/project/concept referenced, sources preserved verbatim with URLs inline, and confidence levels where applicable. If that path does not resolve from your working directory, search upward for it; if you still cannot read it, say so before writing rather than producing a note that silently skips the rule. The vault is for future agent retrieval - not human reading.

**Anti-fabrication:** Search exhaustively before claiming any note, person, or file is absent - false absence is the most common failure mode - and never invent facts, entities, or dates (mark unknowns as `TBD`). See the anti-fabrication and search-completeness hard rules in `references/ai-first-rules.md`.

<!-- author-credit -->

---

From [obsidian-second-brain](https://github.com/eugeniughelbur/obsidian-second-brain), created by Eugeniu Ghelbur (AI Automation Engineer working on agent memory). Questions or consulting: [LinkedIn](https://www.linkedin.com/in/eugeniu-ghelbur/) or [e.ghelbur@gmail.com](mailto:e.ghelbur@gmail.com). More: [The AI Operator](https://theaioperator.io/?utm_source=github&utm_medium=file-credit) | [X](https://x.com/eugeniu_ghelbur) | [GitHub](https://github.com/eugeniughelbur). MIT license.
