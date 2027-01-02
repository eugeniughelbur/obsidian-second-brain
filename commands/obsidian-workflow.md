---
description: Write down how you do one repeated job - asks one question at a time for what comes in, the steps, what goes out and where a person checks the work, then saves a workflow note any agent can follow
category: vault
triggers_en: ["map this workflow", "write down how I do this", "document my process", "write this workflow down", "map how I do this job"]
triggers_fr: ["mets ma méthode par écrit", "écris la procédure avec moi", "documente ma façon de faire", "décris comment je fais ce travail"]
triggers_de: ["diesen Ablauf festhalten", "schreib auf, wie ich das mache", "meinen Prozess dokumentieren", "diesen Workflow speichern"]
triggers_es: ["documenta este flujo de trabajo", "apunta cómo hago esto", "documenta mi proceso", "guarda este flujo de trabajo"]
triggers_pt: ["mapeie este fluxo de trabalho", "anote como eu faço isso", "documente meu processo", "salve este fluxo de trabalho"]
triggers_ru: ["опиши этот процесс", "опиши по шагам как я это делаю", "задокументируй мой процесс", "запиши этот рабочий процесс", "разложи эту работу по шагам"]
triggers_ko: ["이 업무 프로세스 정리해줘", "내가 이 일 하는 방식 적어줘", "작업 절차 문서화해줘", "워크플로 만들어줘"]
triggers_ja: ["この作業の手順を書き出して", "いつものやり方を手順書にして", "仕事の進め方を文書化して", "ワークフローをまとめて"]
triggers_zh: ["把这个流程记下来", "记录我是怎么做这件事的", "整理我的工作流程", "保存这个工作流"]
---

Use the obsidian-second-brain skill. Execute `/obsidian-workflow $ARGUMENTS`:

The argument names one job the owner repeats (e.g. "Friday client report", "invoice a new client"). With no argument, ask which job, and suggest one if the conversation shows a job done more than once.

An agent gets stuck on a job at the same places a new coworker would: wherever the steps live only in the owner's head. This command writes those steps down once, in the owner's words, so any agent (or person) can do the job from the note alone.

1. Read `_CLAUDE.md` first if it exists in the vault root.

2. Search before creating (see the anti-fabrication rule). Look for a `type: workflow` note on this job, and for the project, people and tools it touches. Workflow notes live in the workflows folder, resolved per `references/folder-map.md` (wiki-style `wiki/workflows/`, Obsidian-style `Workflows/`). If a workflow note exists, switch to update mode: show what it says, then ask only about gaps, changes and the `## Where it trips` lines.

3. Get the rough version first. Ask the owner to describe the job in about 2 minutes, in their own words, or take it from the conversation if they already did. Prefer the last real run ("walk me through last Friday's report") over a general description. Do not suggest tools or automation yet.

4. Interview, **one question per message**, until each of the 4 parts below is filled. Use the owner's words. Never fill a gap with a guess: an unanswered point is written as `TBD` and listed under `## Open questions`. Stop when the 4 parts are filled or the owner says stop.
   - **Input**: what starts the job (a date, an email, a request), what comes in, from where and from whom.
   - **Steps**: each step in order. For each step, ask whether it is a click (it could be written as fixed steps) or a decision (the answer is "it depends"). For each decision, capture the owner's default choice, what they check first, and the odd cases they have seen before.
   - **Output**: what comes out, in what format, who gets it and where it goes.
   - **Human checks**: after which steps a person looks before the next step runs, and what they look for. Each check should take about 1 minute. If a check takes longer than doing the step, split the step and check each half.

5. Gap test. Hand the drafted note, and nothing else, to a fresh subagent with this prompt: "You must do this job using only this note. List every question you would need answered first." If subagents are not available, answer that prompt yourself from the note alone, ignoring the conversation. For each question:
   - If the owner would answer it the same way every time, it is a missing line. Ask the owner, then add the answer to the right part.
   - If the answer changes case by case, add it to that step's judgment calls with the owner's default.
   Record the date and the number of questions the test raised in `## Where it trips`.

6. Write the note to the workflows folder as `<Job name>.md`. Use the vault's `templates/` version if one exists. Sections, in order:
   - `## For future agent`: what job this is and when to use the note. State the rule that a human check is a hard stop: wait for the person before the next step.
   - `## Trigger and input`
   - `## Steps`: numbered. Under each step: `Kind: click` or `Kind: decision`, the judgment calls for a decision, and `Check:` when a person checks after it.
   - `## Output`
   - `## Human checks`: one line per check: after which step, what to look at, what "good" looks like.
   - `## Where it trips`: dated lines, newest last, one per test or real run that went wrong, with the fix made.
   - `## Open questions`: every `TBD`, one per line.

   Frontmatter: `type: workflow`, `date`, `updated`, `status` (`draft` while any part has a `TBD`, `tested` once a fresh run worked end to end, `retired` when the job stops), `owner`, `cadence`, `trigger`, `inputs`, `outputs`, `tools`, `related` (wikilinks), `last-tested`, `tags: [workflow]`, `ai-first: true`. Schema in `references/ai-first-rules.md`.

7. Propagate:
   - Link the note from each related project note, and from the person note of whoever receives the output.
   - Add the note to `index.md` under a `Workflows` heading (create the heading if missing).
   - Append one line to today's daily note.
   - Append to the operation log: if `Logs/` exists write `**HH:MM** - workflow | <Job name> (<status>)` to `Logs/YYYY-MM-DD.md`; otherwise append `## [YYYY-MM-DD] workflow | <Job name> (<status>)` to `log.md`.

8. Report in 3 short lines: where the note is, how many of the 4 parts are complete, and how many open questions remain.

**When an agent later does this job:** read the workflow note first and follow it. Stop at every human check and wait for the person. When a step goes wrong, fix that step in the note, add a dated line to `## Where it trips`, and update `updated`. When the owner confirms a run worked end to end from the note alone, set `status: tested` and `last-tested` to today.

---

**AI-first rule:** Every note created or updated by this command MUST follow `references/ai-first-rules.md` - `## For future agent` preamble, rich frontmatter (`type`, `date`, `tags`, `ai-first: true`, plus type-specific fields), recency markers per external claim, mandatory `[[wikilinks]]` for every person/project/concept referenced, sources preserved verbatim with URLs inline, and confidence levels where applicable. If that path does not resolve from your working directory, search upward for it; if you still cannot read it, say so before writing. Never produce a note that silently skips the rule. The vault is for future agent retrieval - not human reading.

**Anti-fabrication:** Search exhaustively before claiming any note, person, or file is absent - false absence is the most common failure mode - and never invent facts, entities, or dates (mark unknowns as `TBD`). See the anti-fabrication and search-completeness hard rules in `references/ai-first-rules.md`.

<!-- author-credit -->

---

From [obsidian-second-brain](https://github.com/eugeniughelbur/obsidian-second-brain), created by Eugeniu Ghelbur (AI Automation Engineer working on agent memory). Questions or consulting: [LinkedIn](https://www.linkedin.com/in/eugeniu-ghelbur/) or [e.ghelbur@gmail.com](mailto:e.ghelbur@gmail.com). More: [The AI Operator](https://theaioperator.io/?utm_source=github&utm_medium=file-credit) | [X](https://x.com/eugeniu_ghelbur) | [GitHub](https://github.com/eugeniughelbur). MIT license.
