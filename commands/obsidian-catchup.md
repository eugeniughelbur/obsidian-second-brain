---
description: Review and process everything captured on the go from the Telegram journal bot - voice, text, images, PDFs, links - waiting in the catchup queue. You pull it when you are back at the laptop; nothing is processed autonomously.
category: vault
triggers_en: ["catch up", "catchup", "what did I dump from telegram", "process my captures", "go through my telegram dumps", "anything new from the phone", "process my catchup", "review what I captured", "what did I capture on the go"]
triggers_fr: ["traite ce que j'ai envoyé sur telegram", "j'ai envoyé quoi sur telegram", "reprends mes messages telegram", "il y a du nouveau depuis mon téléphone"]
triggers_de: ["Rückstand aufarbeiten", "kurz auf den neuesten Stand bringen", "was habe ich aus Telegram gespeichert", "meine Notizen verarbeiten", "meine Telegram-Ablage durchgehen", "gibt es etwas Neues vom Handy", "meinen Rückstand verarbeiten", "durchsehen, was ich festgehalten habe", "was habe ich unterwegs festgehalten"]
triggers_es: ["ponme al día", "qué mandé por telegram", "procesa mis capturas", "revisa lo que capturé desde el móvil", "hay algo nuevo del móvil", "repasa mi cola de capturas"]
triggers_pt: ["coloque em dia", "catchup", "o que eu despejei do telegram", "processe minhas capturas", "passe pelas minhas capturas do telegram", "tem algo novo do telefone", "processe meu catchup", "revise o que capturei", "o que capturei na correria"]
triggers_ru: ["что я накидал с телефона", "разбери мои записи из телеграма", "что нового с телефона", "разбери входящие из телеграма", "разбери что я надиктовал", "что я записал на ходу"]
triggers_ko: ["텔레그램에 던져둔 거 처리해줘", "폰에서 보낸 거 정리해줘", "폰에서 새로 온 거 있어", "이동 중에 남긴 메모 확인하자", "밀린 캡처 처리해줘"]
triggers_ja: ["Telegramに送っといたやつを整理して", "Telegramに溜まってるメモを処理して", "スマホから送ったメモを見て", "出先で送ったメモを片付けよう"]
triggers_zh: ["看看我从手机记了什么", "处理 Telegram 收集箱", "整理我路上记的东西", "整理待处理的随手记录", "把最近随手记的内容过一遍"]
---

Use the obsidian-second-brain skill. Execute `/obsidian-catchup $ARGUMENTS`:

The optional argument is a timeframe filter: `today`, `week`, or `all` (default: `all` unprocessed).

This is the laptop-side companion to the Telegram journal bot (`integrations/telegram-journal/`). The bot captures on the go (voice / text / image / PDF / link) and appends each one to a `catchup.md` queue in the vault. This command is where those captures become real, integrated vault knowledge - on your schedule, with you driving. It is a PULL: nothing was processed automatically, so nothing surprises you.

1. Read `_CLAUDE.md` first if it exists in the vault root (for vault paths + conventions).
2. Read `catchup.md` in the vault root - the queue the bot fills. Each line is `- [ ] date time | kind | summary` plus, only when the bot saved the item somewhere, a trailing ` | -> where` link. An unchecked `- [ ]` is unprocessed; `- [x]` is already done.
3. Collect the unchecked items. Apply the timeframe filter if given (`today` = today's date; `week` = the last 7 days; `all` = every unchecked). If there are none, say "nothing to catch up on" and stop.
4. Show the user a tight list, grouped by age (**Today** / **This week** / **Older**): time, kind, summary, and the `[[link]]` to where it landed (when present). Flag stale ones explicitly (e.g. "captured 9 days ago - still relevant?"), since a capture that mattered on a walk may be dead now.
5. Process the items WITH the user (this is a together-review, never an autonomous sweep). For each item - or a sensible batch - open the linked note/entry (or work from the queue summary when there is no link), read the actual captured content, and propose one of:
   - **Integrate** - fold it into the right existing or new note (person / project / concept / decision), following `references/ai-first-rules.md`: update existing notes, fill and link, reconcile contradictions - exactly as `/obsidian-save` would. Prefer updating an existing note over creating a near-duplicate.
   - **Keep as-is** - it is already filed fine (e.g. a daily-note thought); just acknowledge it.
   - **Discard** - stale or junk; remove the stray entry from where it landed.
   Surface your proposal and let the user confirm or redirect before you write anything.
6. After an item is handled, check it off in `catchup.md`: change its `- [ ]` to `- [x]` and append ` (processed YYYY-MM-DD)`. Never delete queue history - it is the record of what came in.
7. End with a one-line summary: N integrated, M discarded, K left unprocessed.

The split this enforces: the phone is for fast, dumb capture; the laptop is where you think and integrate. Same brain, two speeds - not two silos.

---

**AI-first rule:** Every note created or updated by this command MUST follow `references/ai-first-rules.md` - `## For future agent` preamble, rich frontmatter (`type`, `date`, `tags`, `ai-first: true`, plus type-specific fields), recency markers per external claim, mandatory `[[wikilinks]]` for every person/project/concept referenced, sources preserved verbatim with URLs inline, and confidence levels where applicable. If that path does not resolve from your working directory, search upward for it; if you still cannot read it, say so before writing rather than producing a note that silently skips the rule. The vault is for future agent retrieval - not human reading.

**Anti-fabrication:** Search exhaustively before claiming any note, person, or file is absent - false absence is the most common failure mode - and never invent facts, entities, or dates (mark unknowns as `TBD`). See the anti-fabrication and search-completeness hard rules in `references/ai-first-rules.md`.

<!-- author-credit -->

---

From [obsidian-second-brain](https://github.com/eugeniughelbur/obsidian-second-brain), created by Eugeniu Ghelbur (AI Automation Engineer working on agent memory). Questions or consulting: [LinkedIn](https://www.linkedin.com/in/eugeniu-ghelbur/) or [e.ghelbur@gmail.com](mailto:e.ghelbur@gmail.com). More: [The AI Operator](https://theaioperator.io/?utm_source=github&utm_medium=file-credit) | [X](https://x.com/eugeniu_ghelbur) | [GitHub](https://github.com/eugeniughelbur). MIT license.
