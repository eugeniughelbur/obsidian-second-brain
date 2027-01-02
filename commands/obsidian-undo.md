---
description: Undo the last vault-rewriting run - lists recent checkpoints, shows a dry run, restores only after you confirm
category: meta
triggers_en: ["undo that", "undo the last run", "roll back the vault", "restore the vault", "undo the save"]
triggers_fr: ["annule ce que tu viens de faire dans le vault", "annule les derniers changements du vault", "reviens en arrière dans le vault", "remets le vault comme avant"]
triggers_de: ["das rückgängig machen", "den letzten Lauf rückgängig machen", "Vault zurücksetzen", "Vault wiederherstellen"]
triggers_es: ["deshaz eso", "deshaz la última ejecución", "revierte el vault", "restaura el vault"]
triggers_pt: ["desfaça isso", "desfaça a última execução", "reverta o vault", "restaure o vault"]
triggers_ru: ["отмени последнее изменение заметок", "отмени последний запуск", "откати хранилище", "восстанови хранилище", "отмени сохранение"]
triggers_ko: ["방금 거 되돌려줘", "마지막 실행 취소해줘", "보관함 롤백해줘", "보관함 복원해줘", "저장한 거 취소해"]
triggers_ja: ["さっきの変更を元に戻して", "今の保存を取り消して", "保管庫を前の状態に戻して", "保管庫をロールバックして"]
triggers_zh: ["撤销刚才的操作", "撤销上一次运行", "回滚知识库", "恢复知识库"]
---

Use the obsidian-second-brain skill. Execute `/obsidian-undo $ARGUMENTS`:

Commands that rewrite many notes (`/obsidian-save`, `/obsidian-ingest`, `/obsidian-reconcile`, `/obsidian-synthesize`, `/obsidian-merge`) take a checkpoint before and after they run. This command puts the vault back to a checkpoint. `scripts/vault_checkpoint.py` does the work (SKILL_ROOT's absolute path was given at session start as **Skill root**; substitute it for `SKILL_ROOT` below). It only works when the vault is inside a git repo. Checkpoints live on private refs under `refs/osb/checkpoints/`, so taking one never touches your branches, index or working tree.

The optional argument is a checkpoint id. With no argument, list and ask.

1. Read `_CLAUDE.md` first to find the vault path.

2. **List recent checkpoints:**
   `uv run --directory "SKILL_ROOT" scripts/vault_checkpoint.py --vault <vault> list`
   The output is JSON, newest first: `id`, `label` (the command that ran), `time`, `has_after`, `files_changed`. Show it as a short table. If the result has `"skipped": true`, say once that the vault is not a git repo, suggest running `git init` inside the vault so checkpoints can work next time, and stop. If the list is empty, say nothing can be undone yet and stop.

3. **Pick one.** Use the id from `$ARGUMENTS` if given. Otherwise ask which run to undo, and suggest the newest one that has `has_after: true`.

4. **Show the dry run.** This changes nothing:
   `uv run --directory "SKILL_ROOT" scripts/vault_checkpoint.py --vault <vault> undo <id>`
   The result lists `restore` (files that go back to their old content, including deleted files that come back), `delete` (files the run created), and `refused` (files you edited after the run, each with a reason). Refused files stay as they are, on purpose. Show all three lists to the user in full. Do not summarize them away.
   - If `fallback` is true, the run never finished (no `end` snapshot), so the diff is against the current files. Say that first, loudly.
   - If `restore` and `delete` are both empty, report that nothing needs undoing and stop.

5. **Ask for explicit confirmation.** This rewrites and deletes files in the vault. Never apply on the strength of the dry run alone.

6. **Apply**, once confirmed, by re-running the same command with `--apply` appended:
   `uv run --directory "SKILL_ROOT" scripts/vault_checkpoint.py --vault <vault> undo <id> --apply`
   The script takes a fresh checkpoint labeled `undo-<id>` first, so this undo can itself be undone: run `/obsidian-undo` again and pick that checkpoint.

7. **Report back:** what was restored, what was deleted, what was refused and why, and the id of the safety checkpoint (`undo_checkpoint`).

8. Append to the operation log: if `Logs/` exists write `**HH:MM** - undo | <id> (<label>): X restored, Y deleted, Z refused` to `Logs/YYYY-MM-DD.md`; otherwise append `## [YYYY-MM-DD] undo | <id> (<label>): X restored, Y deleted, Z refused` to `log.md`. Skip this step if nothing was applied.

If the script prints `"ok": false`, relay its `error` text and stop. Do not retry blindly and do not restore files by hand.

---

**AI-first rule:** Every note created or updated by this command MUST follow `references/ai-first-rules.md` - `## For future agent` preamble, rich frontmatter (`type`, `date`, `tags`, `ai-first: true`, plus type-specific fields), recency markers per external claim, mandatory `[[wikilinks]]` for every person/project/concept referenced, sources preserved verbatim with URLs inline, and confidence levels where applicable. The only vault write this command makes itself is the operation-log line in step 8. The restore is done by the script and writes back the exact earlier bytes of each note. If the reference path does not resolve from your working directory, search upward for it; if you still cannot read it, say so before writing and do not produce a note that silently skips the rule.

**Anti-fabrication:** Never invent checkpoint ids, file lists, or results. Report only what the script printed. See the anti-fabrication hard rule in `references/ai-first-rules.md`.

<!-- author-credit -->

---

From [obsidian-second-brain](https://github.com/eugeniughelbur/obsidian-second-brain), created by Eugeniu Ghelbur (AI Automation Engineer working on agent memory). Questions or consulting: [LinkedIn](https://www.linkedin.com/in/eugeniu-ghelbur/) or [e.ghelbur@gmail.com](mailto:e.ghelbur@gmail.com). More: [The AI Operator](https://theaioperator.io/?utm_source=github&utm_medium=file-credit) | [X](https://x.com/eugeniu_ghelbur) | [GitHub](https://github.com/eugeniughelbur). MIT license.
