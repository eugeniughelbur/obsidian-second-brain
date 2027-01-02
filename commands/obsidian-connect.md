---
description: Bridge two unrelated domains using your vault's link graph - forces creative friction to spark new ideas
category: thinking
triggers_en: ["connect domains", "cross-pollinate", "bridge ideas", "find an unexpected link"]
triggers_fr: ["fais le lien entre ces deux sujets", "trouve un lien inattendu entre", "rapproche ces deux domaines", "quel rapport entre ces deux idées"]
triggers_de: ["Themen verbinden", "Ideen kreuzen", "eine Brücke zwischen Ideen schlagen", "eine unerwartete Verbindung finden"]
triggers_es: ["conecta estos dos temas", "cruza ideas de distintos mundos", "busca una conexión inesperada", "conecta esto con algo que no tenga que ver"]
triggers_pt: ["conecte domínios", "cruze ideias", "crie pontes entre ideias", "encontre uma ligação inesperada"]
triggers_ru: ["свяжи две темы", "найди неожиданную связь", "соедини две идеи", "что общего между этими областями"]
triggers_ko: ["두 주제 연결해줘", "의외의 연결고리 찾아줘", "아이디어 두 개 엮어줘", "이 두 분야의 접점이 뭘까"]
triggers_ja: ["この2つのテーマをつなげて", "意外なつながりを見つけて", "関係なさそうな2つを結びつけて", "この2つの分野の共通点って何"]
triggers_zh: ["把这两个领域联系起来", "帮我找跨领域连接", "看看这些想法有什么意外联系", "用我的笔记做跨界联想"]
---

Use the obsidian-second-brain skill. Execute `/obsidian-connect $ARGUMENTS`:

Two arguments required: the two topics, domains, or note names to connect. If only one is given or none, ask the user for both.

1. Read `_CLAUDE.md` first if it exists in the vault root
2. Parse the two domains from arguments (e.g., `/obsidian-connect "distributed systems" "cooking"`)
3. For each domain, search the vault:
   - Find all notes related to that domain (by title, tags, content)
   - Map their backlinks and outgoing links to build a local cluster
4. Find the bridge:
   - Look for shared links, shared tags, or shared people between the two clusters
   - If a direct path exists in the link graph, trace it and explain each hop
   - If no direct path exists, find the closest semantic overlap - concepts, metaphors, or structural similarities
5. Generate creative connections:
   - **Structural analogy**: how a pattern in domain A maps to domain B (e.g., "load balancing is like mise en place - both are about distributing work before the rush")
   - **Transfer opportunities**: what works in A that could be applied to B
   - **Collision ideas**: new concepts that only exist at the intersection of both
6. Present 3-5 specific, actionable connections - not vague analogies but concrete ideas the user could act on
7. Offer to save the best connections to the ideas folder (resolved per `references/folder-map.md` - wiki-style `wiki/concepts/`, Obsidian-style `Ideas/`) with links to both source domains
8. Log the connection exercise in today's daily note

The value is in unexpected links. If the connection is obvious, dig deeper. The best output makes the user say "I never thought of it that way."

---

**AI-first rule:** Every note created or updated by this command MUST follow `references/ai-first-rules.md` - `## For future agent` preamble, rich frontmatter (`type`, `date`, `tags`, `ai-first: true`, plus type-specific fields), recency markers per external claim, mandatory `[[wikilinks]]` for every person/project/concept referenced, sources preserved verbatim with URLs inline, and confidence levels where applicable. If that path does not resolve from your working directory, search upward for it; if you still cannot read it, say so before writing rather than producing a note that silently skips the rule. The vault is for future agent retrieval - not human reading.

**Anti-fabrication:** Search exhaustively before claiming any note, person, or file is absent - false absence is the most common failure mode - and never invent facts, entities, or dates (mark unknowns as `TBD`). See the anti-fabrication and search-completeness hard rules in `references/ai-first-rules.md`.

<!-- author-credit -->

---

From [obsidian-second-brain](https://github.com/eugeniughelbur/obsidian-second-brain), created by Eugeniu Ghelbur (AI Automation Engineer working on agent memory). Questions or consulting: [LinkedIn](https://www.linkedin.com/in/eugeniu-ghelbur/) or [e.ghelbur@gmail.com](mailto:e.ghelbur@gmail.com). More: [The AI Operator](https://theaioperator.io/?utm_source=github&utm_medium=file-credit) | [X](https://x.com/eugeniu_ghelbur) | [GitHub](https://github.com/eugeniughelbur). MIT license.
