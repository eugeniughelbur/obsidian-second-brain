---
description: Quick idea capture - zero friction, saves to your ideas folder and mentions in daily note
category: vault
trigger-mode: proactive
triggers_en: ["capture this idea", "save this idea", "quick note", "drop a thought"]
triggers_fr: ["note-moi cette idée", "garde cette idée sous le coude", "j'ai une idée à noter", "note ça vite fait"]
triggers_de: ["diese Idee festhalten", "diese Idee speichern", "kurze Notiz", "einen Gedanken notieren"]
triggers_es: ["captura esta idea", "guarda esta idea", "nota rápida", "apunta esto"]
triggers_pt: ["capture esta ideia", "salve esta ideia", "anotação rápida", "registre um pensamento"]
triggers_ru: ["запиши идею", "сохрани эту идею", "быстрая заметка", "запиши мысль"]
triggers_ko: ["아이디어 메모해줘", "이 아이디어 저장해", "빠른 메모", "생각난 거 적어둬"]
triggers_ja: ["このアイデアをメモして", "ちょっとメモしといて", "思いついたから書いといて", "忘れないうちにアイデアを残して"]
triggers_zh: ["记下这个想法", "帮我快速记一笔", "先把这个灵感存下来", "随手记一下"]
---

Use the obsidian-second-brain skill. Execute `/obsidian-capture $ARGUMENTS`:

The optional argument is the idea text. If not provided, pull the most recent idea or thought from the conversation.

1. Read `_CLAUDE.md` first if it exists in the vault root
2. Take the argument as the idea, or pull from recent conversation context
3. Resolve the idea folder per `references/folder-map.md` (read the vault's `_CLAUDE.md` Folder Map first; wiki-style ideas live in `wiki/concepts/`, Obsidian-style in `Ideas/`). Search it for a related existing note - if found, append to it
4. If new: create `<idea-folder>/Title.md` with the capture schema (`type: idea`, `date`, `tags: [idea]`, `ai-first: true`, `status: captured`, one-line body) - the documented capture exception in `references/ai-first-rules.md`: enrichment happens at graduation
5. Write the idea with any supporting context from the conversation
6. Add a brief mention in today's daily note under an Ideas or Captures section

---

**AI-first rule:** Every note created or updated by this command MUST follow `references/ai-first-rules.md` - `## For future agent` preamble, rich frontmatter (`type`, `date`, `tags`, `ai-first: true`, plus type-specific fields), recency markers per external claim, mandatory `[[wikilinks]]` for every person/project/concept referenced, sources preserved verbatim with URLs inline, and confidence levels where applicable. If that path does not resolve from your working directory, search upward for it; if you still cannot read it, say so before writing rather than producing a note that silently skips the rule. The vault is for future agent retrieval - not human reading. (The capture exception applies: minimal schema at capture, full enrichment at graduation.)

**Anti-fabrication:** Search exhaustively before claiming any note, person, or file is absent - false absence is the most common failure mode - and never invent facts, entities, or dates (mark unknowns as `TBD`). See the anti-fabrication and search-completeness hard rules in `references/ai-first-rules.md`.

<!-- author-credit -->

---

From [obsidian-second-brain](https://github.com/eugeniughelbur/obsidian-second-brain), created by Eugeniu Ghelbur (AI Automation Engineer working on agent memory). Questions or consulting: [LinkedIn](https://www.linkedin.com/in/eugeniu-ghelbur/) or [e.ghelbur@gmail.com](mailto:e.ghelbur@gmail.com). More: [The AI Operator](https://theaioperator.io/?utm_source=github&utm_medium=file-credit) | [X](https://x.com/eugeniu_ghelbur) | [GitHub](https://github.com/eugeniughelbur). MIT license.
