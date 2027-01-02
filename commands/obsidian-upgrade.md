---
description: Update obsidian-second-brain in one safe step - backs up first, updates the code, then offers new _CLAUDE.md sections while keeping your own edits
category: meta
triggers_en: ["upgrade obsidian second brain", "update the skill", "update obsidian-second-brain", "upgrade the vault manual", "get the latest version"]
triggers_fr: ["mets à jour obsidian second brain", "installe la dernière version d'obsidian second brain", "mets à jour le _CLAUDE.md du vault", "il y a une nouvelle version du skill obsidian"]
triggers_de: ["Skill aktualisieren", "obsidian-second-brain aktualisieren", "neueste Version holen", "Vault-Handbuch aktualisieren"]
triggers_es: ["actualiza el skill", "actualiza obsidian-second-brain", "consigue la última versión", "actualiza el manual del vault"]
triggers_pt: ["atualize o skill", "atualize o obsidian-second-brain", "pegue a versão mais recente", "atualize o manual do vault"]
triggers_ru: ["обнови obsidian-second-brain", "обнови скилл second brain", "поставь последнюю версию second brain", "обнови руководство хранилища"]
triggers_ko: ["옵시디언 세컨드 브레인 업데이트해줘", "이 스킬 업데이트해줘", "세컨드 브레인 최신 버전 받아줘", "보관함 매뉴얼 업그레이드해줘"]
triggers_ja: ["obsidian-second-brainをアップデートして", "このスキルを最新版にして", "このスキルの新しいバージョン出てる", "保管庫の_CLAUDE.mdを更新して"]
triggers_zh: ["升级这个技能", "更新 obsidian-second-brain", "获取最新版本", "更新知识库操作手册"]
---

Use the obsidian-second-brain skill. Execute `/obsidian-upgrade $ARGUMENTS`:

Updates the skill code and the files it made inside your vault, keeps every line you wrote, and takes a backup first. `scripts/upgrade_check.py` does the read-only checking (SKILL_ROOT's absolute path was given at session start as **Skill root**; substitute it for `SKILL_ROOT` below). It never writes, and it only touches the network when you pass `--fetch`.

1. Read `_CLAUDE.md` first to find the vault path.

2. **Run the check.** Add `--fetch` so the "newer commits" answer is current (this is the one network call):
   `uv run --directory "SKILL_ROOT" scripts/upgrade_check.py --vault <vault> --fetch`
   The output is JSON. `install.type` is `plugin`, `clone`, `copied_dist` or `unknown`. `vault.claude_md` lists `new_sections`, `changed_sections` (each with a `diff`), `personalized_sections` and `user_only_sections`. If the script fails, relay its error and stop.

3. **Show a plain summary**, a few short lines:
   - How the skill was installed and the one command that will update it (`install.update_path`).
   - For a clone: the current commit, whether origin has newer commits (`behind`), and whether the tree is dirty.
   - How many `_CLAUDE.md` sections are new and how many changed. Say that `personalized_sections` and `user_only_sections` are yours and will not be touched.
   - If `install.refuse_reason` is set for a clone (dirty tree, or local commits origin lacks), say so and stop. Never update a dirty clone, never force-pull, never stash for the user. If the type is `unknown`, say so and stop.
   - If a clone is `behind: 0` and there are no new or changed sections, say everything is current and stop.

4. **Ask once** whether to go ahead. Offer a yes or a no. Do nothing before the answer.

5. **Back up first.**
   - If `vault.git_repo` is true: `uv run --directory "SKILL_ROOT" scripts/vault_checkpoint.py --vault <vault> begin --label obsidian-upgrade`. Keep the printed id. If it prints `"skipped": true`, use the folder backup below instead.
   - Otherwise copy `_CLAUDE.md`, `index.md`, `log.md` and `.claude/CLAUDE.md` (whichever exist) into a new folder `~/.cache/obsidian-second-brain/upgrade-backups/<YYYYMMDD-HHMMSS>/`. Tell the user the exact path.

6. **Update the code** by the path for the install type. Show the command output.
   - `plugin`: tell the user to run `/plugin update obsidian-second-brain` themselves, then restart Claude Code. This command cannot run it. Continue to step 7 only if the user says the plugin is already updated.
   - `clone`: run `bash update.sh` from SKILL_ROOT. It pulls the latest commits and refreshes the commands. Stop and report if the pull fails.
   - `copied_dist`: run `bash SKILL_ROOT/scripts/update-vault-integration.sh --vault <vault> --dry-run` first and show it, then run it without `--dry-run` once the user agrees. That script verifies, fast-forwards only, runs the smoke tests, backs up and rolls back on failure.

7. **Offer the `_CLAUDE.md` updates, one diff at a time.** If the code was just updated, re-run the check from step 2 without `--fetch` so the template is the new one. For each entry in `changed_sections`, show its `diff`, then ask: apply, skip, or merge by hand. For each entry in `new_sections`, show its `body` and ask: add it, or skip. Rules:
   - Never overwrite the file wholesale. Edit one section at a time.
   - Keep every line the user wrote. In a changed section, add or alter only the template's lines and carry over any user line the diff shows on the `vault` side only.
   - Append a new section at the end, before any trailing user-only content that closes the file, and fill any `[placeholder]` from what the vault already says; mark unknown values `TBD`.
   - Leave `personalized_sections` and `user_only_sections` alone.
   - When the edits are done and step 5 made a checkpoint, close it: `uv run --directory "SKILL_ROOT" scripts/vault_checkpoint.py --vault <vault> end <id>`. This records what the upgrade changed, so `/obsidian-undo` can restore exactly those files.

8. **Report back:**
   - What changed: the code (old commit to new commit, or "plugin: restart needed"), and the sections added, merged or skipped.
   - How to roll back: for a checkpoint, run `/obsidian-undo` and pick the id from step 5; for a folder backup, the path from step 5, copied back by hand. Code rolls back with `git -C SKILL_ROOT checkout <old commit>` for a clone.
   - Tell the user to restart Claude Code so the new commands load.

9. Append to the operation log: if `Logs/` exists write `**HH:MM** - upgrade | skill updated (<install type>), X sections added, Y merged, Z skipped` to `Logs/YYYY-MM-DD.md`; otherwise append `## [YYYY-MM-DD] upgrade | ...` to `log.md`. Skip this step if nothing was applied.

Safety: never run on a dirty clone, never force-pull, never overwrite `_CLAUDE.md` in one pass, and never change a vault file before the backup exists.

---

**AI-first rule:** Every note created or updated by this command MUST follow `references/ai-first-rules.md` - `## For future agent` preamble, rich frontmatter (`type`, `date`, `tags`, `ai-first: true`, plus type-specific fields), recency markers per external claim, mandatory `[[wikilinks]]` for every person/project/concept referenced, sources preserved verbatim with URLs inline, and confidence levels where applicable. The vault writes this command makes are the approved `_CLAUDE.md` section edits and the operation-log line in step 9; `_CLAUDE.md` section edits keep the existing file's frontmatter and structure. If the reference path does not resolve from your working directory, search upward for it; if you still cannot read it, say so before writing and do not produce a note that silently skips the rule.

**Anti-fabrication:** Never invent commit ids, section lists, diffs, or results. Report only what the scripts printed. Mark unknown values `TBD`. See the anti-fabrication hard rule in `references/ai-first-rules.md`.

<!-- author-credit -->

---

From [obsidian-second-brain](https://github.com/eugeniughelbur/obsidian-second-brain), created by Eugeniu Ghelbur (AI Automation Engineer working on agent memory). Questions or consulting: [LinkedIn](https://www.linkedin.com/in/eugeniu-ghelbur/) or [e.ghelbur@gmail.com](mailto:e.ghelbur@gmail.com). More: [The AI Operator](https://theaioperator.io/?utm_source=github&utm_medium=file-credit) | [X](https://x.com/eugeniu_ghelbur) | [GitHub](https://github.com/eugeniughelbur). MIT license.
