---
description: Web research with citations - Perplexity's Agent API when an API key is set, free key-less sources (Wikipedia, HackerNews, arXiv, Reddit, and more) otherwise. Deep dossier with summary, facts, timeline, players, contrarian views, open questions
category: research
triggers_en: ["research this", "look up", "find information about", "perplexity research"]
triggers_fr: ["fais une recherche sur", "renseigne-toi sur", "trouve-moi des infos sur", "cherche sur le web"]
triggers_de: ["recherchiere das", "schlag das nach", "finde Informationen über", "Perplexity-Recherche"]
triggers_es: ["investiga esto", "búscalo", "busca información sobre", "investigación con perplexity"]
triggers_pt: ["pesquise isto", "procure", "encontre informações sobre", "pesquisa perplexity"]
triggers_ru: ["исследуй это", "поищи информацию о", "найди информацию про", "погугли про"]
triggers_ko: ["이거 조사해줘", "웹에서 찾아 정리해줘", "에 대한 정보 찾아줘", "검색해서 알아봐줘", "이 주제 자료 조사해줘", "근거 모아서 비교 조사해줘"]
triggers_ja: ["これについて調べて", "ネットで調べて", "出典付きで調べて", "最新の情報を集めて"]
triggers_zh: ["研究一下这个问题", "帮我查资料", "搜索关于这个主题的信息", "做一份带引用的网络研究"]
---

Use the obsidian-second-brain skill. Execute `/research [topic]`:

1. Resolve the topic from the user's argument. Multi-word topics fine ("AI memory tools", "vector databases for RAG"). If no topic, ask: "What topic should I research?"

2. Run the script from the skill root (its absolute path was given at session start as **Skill root**; substitute it for `SKILL_ROOT`):
   ```bash
   uv run --directory "SKILL_ROOT" -m scripts.research.research "<topic>"
   ```
   The script auto-selects its mode. If `PERPLEXITY_API_KEY` is set, it uses Perplexity's Agent API at medium effort (paid). Otherwise it falls back to free, key-less sources. Pass `--free` to force free mode even when a key is set, or `--academic` (free mode only) to restrict to scholarly sources (arXiv, Semantic Scholar, OpenAlex, CrossRef). If `TAVILY_API_KEY` or `BRAVE_API_KEY` is set, that source joins the free-mode pool as an extra web source, and `RESEARCH_KEENABLE=1` adds Keenable the same way (no key needed; the query text goes to Keenable); never require any of these keys. Context.dev is a paid, opt-in source: it joins only when `RESEARCH_CONTEXTDEV=1` and a nonblank `CONTEXT_DEV_API_KEY` are both set, in `--free` and the automatic fallback when no Perplexity key is set, never with `--academic` or `/research-deep`. A cache miss sends the query to Context.dev and may be billed at 1 credit per 10 web results, so never set it up or suggest it on your own.

   When `RESEARCH_KEENABLE=1` is set and you know them, add `--objective "<two or three plain sentences on the facts a useful page would state, which sources count, and which public facts are already settled>"` and `--client-model "<your own model id>"` to the command. Only Keenable reads them. The objective is public task context only, at most 1,000 characters: no personal or confidential details, and never the conversation. Leave either flag out when unsure; the script sends nothing for a missing flag. `RESEARCH_KEENABLE_CONTEXT=off` makes it drop both, and the random per-run session id too.

3. Handle the output by mode:
   - **Paid mode** - the script prints a finished dossier (Summary, Key Facts with recency markers, Timeline, Key Players, Contrarian Views, Further Reading, Open Questions, Sources) and saves the AI-first note itself to `Research/Web/` plus a log line. Show the dossier verbatim, then surface the saved file path. Nothing else to do.
   - **Free mode** - the script prints a JSON block with `"mode": "free-sources"`, containing `results` (raw items per source: title, url, snippet/abstract, authors, year, points, comments, posted_at), `stats`, and `warnings`. YOU synthesize the dossier from it:
     a. Read the JSON. If `stats.success` is false (fewer than 3 sources returned results), say so plainly and flag the thin coverage in Open Questions - do not pad.
     b. Write a dossier with the same structure as paid mode. Every Key Fact carries a recency marker and the source domain/URL it came from. Never invent facts to fill a section; if the sources are thin, the section is short or empty (see the anti-fabrication rule below).
     c. Save it yourself as an AI-first note at `Research/Web/YYYY-MM-DD - <slug>.md` per `references/ai-first-rules.md` (preamble, frontmatter with `type: research`, `ai-first: true`, a `sources` list of every result URL verbatim, tags). Append a one-line entry to the operation log (`Logs/YYYY-MM-DD.md` if it exists, else `log.md`).
     d. Show the dossier to the user and surface the saved path.

4. Plain English triggers: "research [topic]", "look up [topic]", "deep research on [topic]" (note: "do deep research" or "research deep" should route to `/research-deep` instead - the chained version), "find me info on [topic]".

5. If the user wants ALSO X discourse on the same topic, suggest running `/x-pulse [topic]` after this. If they want full vault-aware synthesis with propagation, suggest `/research-deep [topic]`.

6. Errors handled inside the script with auto-retry on transient failures. Surface fatal errors verbatim.

---

**AI-first rule:** Every note created or updated by this command MUST follow `references/ai-first-rules.md` - `## For future agent` preamble, rich frontmatter (`type`, `date`, `tags`, `ai-first: true`, plus type-specific fields), recency markers per external claim, mandatory `[[wikilinks]]` for every person/project/concept referenced, sources preserved verbatim with URLs inline, and confidence levels where applicable. If that path does not resolve from your working directory, search upward for it; if you still cannot read it, say so before writing rather than producing a note that silently skips the rule. The vault is for future agent retrieval - not human reading.

**Anti-fabrication:** Search exhaustively before claiming any note, person, or file is absent - false absence is the most common failure mode - and never invent facts, entities, or dates (mark unknowns as `TBD`). See the anti-fabrication and search-completeness hard rules in `references/ai-first-rules.md`.

<!-- author-credit -->

---

From [obsidian-second-brain](https://github.com/eugeniughelbur/obsidian-second-brain), created by Eugeniu Ghelbur (AI Automation Engineer working on agent memory). Questions or consulting: [LinkedIn](https://www.linkedin.com/in/eugeniu-ghelbur/) or [e.ghelbur@gmail.com](mailto:e.ghelbur@gmail.com). More: [The AI Operator](https://theaioperator.io/?utm_source=github&utm_medium=file-credit) | [X](https://x.com/eugeniu_ghelbur) | [GitHub](https://github.com/eugeniughelbur). MIT license.
