---
description: Log a wrong answer the agent gave from the vault - fixes the note, records the wrong and right answer, turns it into a search test that reruns every time, and proposes a dated rule when the same mistake repeats
category: vault
triggers_en: ["log this wrong answer", "you got that fact wrong", "correct the vault", "add this to the corrections log", "check old corrections"]
triggers_fr: ["tu t'es trompé dans ta réponse", "ce que tu as dit est faux", "corrige cette erreur dans le vault", "garde une trace de cette erreur", "revérifie les anciennes erreurs"]
triggers_de: ["diese falsche Antwort festhalten", "das hast du falsch, merk dir die richtige Antwort", "korrigiere das im Vault", "ins Korrekturprotokoll aufnehmen"]
triggers_es: ["registra esta respuesta incorrecta", "te equivocaste en ese dato", "corrige esto en el vault", "añádelo al registro de correcciones"]
triggers_pt: ["registre esta resposta errada", "você errou esse dado", "corrija isso no vault", "adicione ao registro de correções"]
triggers_ru: ["запиши неверный ответ", "ты ошибся в факте", "исправь ошибку в заметке", "добавь в журнал исправлений", "проверь старые исправления"]
triggers_ko: ["틀린 답 기록해줘", "너 사실을 잘못 말했어", "노트에 잘못된 내용 고쳐줘", "정정 기록에 추가해줘", "지난 정정 내역 확인해줘"]
triggers_ja: ["さっきの答え間違ってるよ", "それ事実と違う", "間違えた答えを記録して", "ノートの間違いを直して", "前に間違えたところを再チェックして"]
triggers_zh: ["记录这个错误回答", "你说错了，记住正确答案", "在知识库里改正这个", "加到纠错记录里"]
---

Use the obsidian-second-brain skill. Execute `/obsidian-correct $ARGUMENTS`:

The argument says what was wrong (e.g. "you said the invoice is due on the 15th, it's the 20th"). With no argument, use the last correction the owner made in this conversation. The argument `check` skips to step 6 and reruns every past correction.

Fixing a note fixes today. The same mistake comes back after the next search change, model change or note rewrite, and nobody notices. This command keeps every wrong answer next to the right one and reruns all of them as search tests. An old mistake that returns shows up as a failed case.

Run scripts from the skill root (its absolute path was given at session start as **Skill root**; substitute it for `SKILL_ROOT`).

1. Read `_CLAUDE.md` first if it exists in the vault root.

2. Pin the mistake in 3 parts:
   - **Question**: what was asked, in the words used.
   - **Wrong answer**: what the agent said, in one line.
   - **Right answer**: in the owner's words. If the owner said only "that's wrong", ask once for the right answer. Never guess it. If the right answer comes from a source (an email, a document, a page), keep the source inline with its URL or path.

3. Find the cause. Search the vault for the right answer and for the note the wrong answer came from. Pick one cause and apply its fix. Every edit follows `references/ai-first-rules.md`.
   - `note-wrong`: a note states the wrong fact. Change the claim to the right answer with a recency marker such as `(as of YYYY-MM-DD, stated by owner)`, and `confidence: stated` where the note uses confidence levels. Keep the old value on a dated line (`Was: <old value> until YYYY-MM-DD`) so the change stays visible. Search for the wrong value in other notes and fix each one.
   - `search-miss`: a note held the right answer, but search did not surface it. Leave the fact alone. If the question used a name the note lacks, add it to the note's `aliases:` only when it is a real alias. Step 6 shows whether search finds the note now.
   - `misread`: the agent found the right note and read it wrong. Rewrite the claim as one plain sentence near the top of its section.
   - `missing`: no note held the fact. Add it to the best existing note with a recency marker and its source. Create a note only if none fits, following the matching command's conventions (a person goes in a person note per `/obsidian-person`).

   The note that now holds the right answer is the **gold note**.

4. Log the correction:
   ```bash
   uv run --directory "SKILL_ROOT" python scripts/corrections.py add --vault "<vault>" \
     --question "<question>" --wrong "<wrong answer>" --right "<right answer>" \
     --cause <cause> --gold "<vault-relative path of the gold note>"
   ```
   The log note is `Corrections Log.md` in the concepts folder, resolved per `references/folder-map.md` (wiki-style `wiki/concepts/`, Obsidian-style `Knowledge/`). If `_CLAUDE.md` maps that folder elsewhere, pass `--log "<folder>/Corrections Log.md"`. The script creates the note on first use (`type: corrections-log`, schema in `references/ai-first-rules.md`), refuses a gold note that does not exist, and skips an exact duplicate.

5. Check for a repeat. If the JSON shows `corrections_for_this_note` of 2 or more, or `corrections.py list --vault "<vault>"` shows an earlier entry about the same fact, person or habit, the mistake repeats. Draft one rule for the `## Corrections` section of `_CLAUDE.md`: one imperative line ending in `(added YYYY-MM-DD)`. Show the exact line and write it only after the owner says yes. If the section is missing, create it with the wording in `references/claude-md-template.md`.

6. Rerun every correction as a search test:
   ```bash
   uv run --directory "SKILL_ROOT" python scripts/corrections.py cases --vault "<vault>" --out "<scratch dir>/corrections-cases.jsonl"
   uv run --directory "SKILL_ROOT" python scripts/eval/retrieval_eval.py --cases "<scratch dir>/corrections-cases.jsonl" --json
   ```
   The eval reads the vault from `OBSIDIAN_VAULT_PATH`. Each case asks one past question and checks the rank of its gold note. The log itself is skipped, because it quotes every question. Report:
   - whether the new question now finds its gold note in the top 3;
   - every older correction that misses or ranks below 3, with the note that ranked first instead.
   A failing old case means an old mistake can come back. Say so plainly. Never claim a fix worked without this run.

7. Append one line to today's daily note. Append to the operation log: if `Logs/` exists write `**HH:MM** - correct | <entry title> (<cause>)` to `Logs/YYYY-MM-DD.md`; otherwise append `## [YYYY-MM-DD] correct | <entry title> (<cause>)` to `log.md`.

8. Report in 4 short lines: what was wrong, what changed and in which note, the search test result, and whether a rule was proposed.

---

**AI-first rule:** Every note created or updated by this command MUST follow `references/ai-first-rules.md` - `## For future agent` preamble, rich frontmatter (`type`, `date`, `tags`, `ai-first: true`, plus type-specific fields), recency markers per external claim, mandatory `[[wikilinks]]` for every person/project/concept referenced, sources preserved verbatim with URLs inline, and confidence levels where applicable. If that path does not resolve from your working directory, search upward for it; if you still cannot read it, say so before writing. Never produce a note that silently skips the rule. The vault is for future agent retrieval - not human reading.

**Anti-fabrication:** Search exhaustively before claiming any note, person, or file is absent - false absence is the most common failure mode - and never invent facts, entities, or dates (mark unknowns as `TBD`). See the anti-fabrication and search-completeness hard rules in `references/ai-first-rules.md`.

<!-- author-credit -->

---

From [obsidian-second-brain](https://github.com/eugeniughelbur/obsidian-second-brain), created by Eugeniu Ghelbur (AI Automation Engineer working on agent memory). Questions or consulting: [LinkedIn](https://www.linkedin.com/in/eugeniu-ghelbur/) or [e.ghelbur@gmail.com](mailto:e.ghelbur@gmail.com). More: [The AI Operator](https://theaioperator.io/?utm_source=github&utm_medium=file-credit) | [X](https://x.com/eugeniu_ghelbur) | [GitHub](https://github.com/eugeniughelbur). MIT license.
