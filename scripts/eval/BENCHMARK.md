# The vault retrieval benchmark

A reproducible measurement of how well a tool finds the right note in a personal
knowledge vault. Runs on a synthetic 300-note corpus that anyone can generate,
against four query sets that fail for four different reasons.

Nothing here touches a real vault. Every note, name and term is composed from
invented vocabulary in `corpus.py`, and every generated note carries
`synthetic: true` in its frontmatter.

## Why it exists

This project has a standing rule that no retrieval change ships without
before-and-after numbers. That rule produced a lot of numbers and one problem:
they were all measured against the maintainer's own vault, whose case files are
gitignored because they contain real notes. So every figure was a claim nobody
outside could check, reproduce, or beat.

A benchmark other people can run is a different kind of asset. It is also the
one thing a better-resourced competitor cannot copy without conceding that you
defined the measurement.

## Run it

```bash
uv run python scripts/eval/corpus.py --out /tmp/bench-vault

OBSIDIAN_VAULT_PATH=/tmp/bench-vault \
  uv run python scripts/eval/retrieval_eval.py \
  --cases /tmp/bench-vault/_cases/paraphrase.jsonl --mode lexical
```

`--mode lexical` needs nothing installed. `--mode default` adds the semantic arm
and needs an embedding backend (Ollama with `bge-m3`, or any OpenAI-compatible
endpoint). Build its index first with
`uv run python scripts/eval/semantic_search.py --path /tmp/bench-vault --build`.
Repeat for `keyword.jsonl`, `multilingual.jsonl` and `hop.jsonl`.

Confirm you have the same corpus as everyone else:

```bash
uv run python scripts/eval/corpus.py --manifest
```

The seed is fixed, so the hash is the same on every machine. If yours differs,
your numbers are not comparable to the table below.

## What makes it hard

A corpus of 300 unrelated notes is trivially searchable and measures nothing.
The difficulty here is the shape real vaults actually fail on, and the one this
project's own evaluation kept running into: for every topic there is **one short
canonical note** and **several longer derivative notes** - two daily logs, a
meeting, a research write-up - that each mention the topic more often than the
canonical note does.

Term-frequency ranking prefers the derivatives. Recovering the canonical note is
the test. The generator asserts at least three such rivals per topic.

Gold answers are known by construction rather than hand-labelled, because the
generator created the canonical note itself. There are no judgement calls.

## The four sets

| set | what it asks | why it is separate |
|---|---|---|
| `keyword` (12) | the distinctive term, alone | Pure ranking. Every engine can find these; the question is whether the canonical note or a log comes back first. |
| `paraphrase` (12) | the topic described without using its title words | Needs meaning, not matching. Deliberately shares almost no vocabulary with the answer. |
| `multilingual` (24) | the same descriptions in Spanish and Russian, against English notes | The lexical arm contributes nothing here, so it isolates the semantic arm completely. |
| `hop` (12) | a task the note applies to, such as a request for a nightly script that sends money back to double-charged customers, against a note whose rule is that refunds are never automated | The query shares no content word with its note and never describes the topic. Only a step of world knowledge links them. Each case carries a `bridge` field that names that step. |

## Baseline

obsidian-second-brain v0.20.0, corpus `c9d937446137cd26`, 300 notes,
`bge-m3` embeddings via Ollama, measured 2026-11-30. "hybrid" is
`--mode default`, what the MCP connector serves.

| set | engine | recall@1 | recall@10 | MRR |
|---|---|---|---|---|
| keyword | lexical | 25.0% | 100.0% | 0.500 |
| keyword | hybrid | 25.0% | 100.0% | 0.500 |
| paraphrase | lexical | 25.0% | 58.3% | 0.375 |
| paraphrase | hybrid | **66.7%** | **83.3%** | **0.706** |
| multilingual | lexical | 4.2% | 8.3% | 0.062 |
| multilingual | hybrid | **54.2%** | **83.3%** | **0.619** |
| hop | lexical | 0.0% | 8.3% | 0.012 |
| hop | hybrid | 0.0% | 8.3% | 0.028 |

Read it as four separate findings:

- **Keyword is a ranking problem, and it is not solved.** Both engines put the
  right note in the top ten every time and get it first only a quarter of the
  time. The derivative notes win rank 1 on 9 of 12 topics, and adding the
  semantic arm changes nothing. This is the open problem.
- **Paraphrase is where semantics earns its keep**, worth +25 points of
  recall@10 and nearly doubling MRR.
- **Multilingual is entirely the semantic arm's job**, 8.3% to 83.3%. Lexical
  search across languages does approximately nothing, as expected.
- **Hop is the floor, and ranking cannot lift it.** Every engine, semantic-only
  included (MRR 0.021), finds 1 of the 12 gold notes in the top ten.
  `diagnose.py --gap` puts 11 of the 12 misses in the `pool` category: the gold
  note ranks between 115th and 284th of 300 on the semantic arm, so no
  reweighting or fusion change can reach it. The embedding model does not make
  the step from "send money back" to "refund". A fix has to supply that step,
  either when the note is written (the note names the situations it applies
  to) or when the query runs (the query is expanded before search). The
  write-time half is measured under "The applies-when field" below.

The hop misses also show what an agent would read instead. In hybrid mode, 5
of the 12 hop queries put some note about the right topic in the top ten, a
daily log or the canonical note. In 4 of those 5, the first such note is the
daily log holding the claim the corpus marks as superseded.

Asked to push a fixed launch back by a week, hybrid search ranks first the
log that says a Gallowsprint cycle can be extended when the deadline needs more
time. An agent that read only that note would extend the deadline with
confidence.

Nothing here is at ceiling except keyword recall@10. That is deliberate: a
benchmark everyone scores 95% on has stopped being a benchmark.

### What moved the numbers since the first table

The first table was published at 16381cb on corpus `a932e94f850830e9`. On
2026-11-30 that commit's code and today's code were each run against every
corpus since. The two code versions gave identical numbers on every corpus.
So all of the drift below comes from changes to the corpus text, and none
from changes to search. The lexical rows match the first table on every
corpus.

| corpus | change | paraphrase MRR | multilingual r@1 | multilingual r@10 | multilingual MRR |
|---|---|---|---|---|---|
| `a932e94f850830e9` | first published table | 0.711 | 62.5% | 75.0% | 0.652 |
| `811cc66735a81d13` | preamble heading renamed from future-Claude to future agent (f9b8940) | 0.715 | 58.3% | 83.3% | 0.649 |
| `5773dc7f39b0c3b0` | one contradiction line added to each daily note (#223) | 0.706 | 54.2% | 83.3% | 0.619 |
| `c9d937446137cd26` | `hop` case set added; contradiction dates sorted, so 10 daily notes swap dates | 0.706 | 54.2% | 83.3% | 0.619 |

The rename row shows the semantic arm reads the preamble heading. Changing
one word in a heading moved one multilingual case off rank 1 and two
others into the top ten. Treat any edit to the generated note text as a
change that needs a re-measure.

The date fix moved only the hop set, from MRR 0.042 to 0.028 in hybrid mode.
Before it, 5 of the 12 contradiction pairs put the superseded claim on the
later date, which is the opposite of what the behavior eval's answer key
says.

## The applies-when field

The hop finding says search cannot make the step from a task to the note
that governs it. So the agent that saves a note now makes that step once, at
save time. A note that should change what a future agent does carries an
`applies-when` list: the situations it applies to, in the words a person
would use. The rules are in the AI-first spec in `references/`, under Rule 3.

Search reads the list in two places:

- The lexical arm reads it like any other frontmatter text.
- The semantic arm adds it to the identity header embedded with every chunk.
  Notes without the field get the same header as before.

### How the lists were made

A list written by someone who has read the hop queries would grade itself.
So the lists come from a separate model run that never sees them.

1. `gen_applies_when.py` gives a model two things: the field's rules, cut
   word for word from the spec, and one canonical note. Nothing else.
2. The model was Claude Sonnet through the `claude` CLI, with no tools, no
   hooks, no MCP servers and an empty working directory.
3. It ran once on 2026-11-30. The output is frozen in `applies_when.json`.
   The rules were written before the run and not changed after it.
4. A test checks that no query text from any set is in the prompt.

The model broke one rule twice. Two of its 49 items name the note's own
project, which the rules say not to do. They stay in, since that is what a
saving agent wrote.

Only the 12 canonical notes change. Build this corpus with
`corpus.py --applies-when`; its hash is `2b26144ec084fb28`.

### Results

Same code, same `bge-m3` index settings, measured 2026-11-30. The plain
corpus was re-measured with this code first, and it matches the baseline
table above on every row.

| set | engine | recall@1 | recall@10 | MRR |
|---|---|---|---|---|
| keyword | lexical | 25.0% → 25.0% | 100.0% → 100.0% | 0.500 → 0.500 |
| keyword | hybrid | 25.0% → 25.0% | 100.0% → 100.0% | 0.500 → 0.500 |
| paraphrase | lexical | 25.0% → 41.7% | 58.3% → 75.0% | 0.375 → 0.537 |
| paraphrase | hybrid | 66.7% → 83.3% | 83.3% → 91.7% | 0.706 → 0.861 |
| multilingual | lexical | 4.2% → 4.2% | 8.3% → 12.5% | 0.062 → 0.083 |
| multilingual | hybrid | 54.2% → 83.3% | 83.3% → 91.7% | 0.619 → 0.852 |
| hop | lexical | 0.0% → 16.7% | 8.3% → 25.0% | 0.012 → 0.181 |
| hop | hybrid | 0.0% → 8.3% | 8.3% → 33.3% | 0.028 → 0.169 |

What the numbers say:

- **Hop goes from 1 to 4 of 12 in the hybrid top ten.** Quillcast, Nettlecode
  and Sparrowfold are new hits. The other 8 are still `pool` misses.
- **Most of the misses moved, but not far enough.** On the semantic arm, 7
  of the 8 climbed. Calloway went from 260th to 99th, Hollowmere from 284th
  to 92nd, Gallowsprint from 120th to 57th. None reached the 25-deep fusion
  pool.
- **One got worse.** Tobek Marsh fell from 115th to 167th. Its list leads
  with sandbox and payment-integration situations, and only one of its four
  items is about refunds.
- **Paraphrase and multilingual gained more than hop.** The lists describe
  each note in plain words, and those two sets ask in plain words.
  Multilingual hybrid recall@1 went from 54.2% to 83.3%.
- **Keyword did not move in either shipped mode.** Semantic-only keyword
  recall@1 fell from 8.3% to 0.0%. No shipped path serves that, because
  one-word queries skip the semantic arm.

The lists also exposed a fusion limit. Lexical search alone now ranks
Marrowfen 1st and Hollowmere 6th on their hop queries, and hybrid misses
both. Fusion gives a lexical-only note at most 1/60. Every note in the
semantic top 25 gets at least 20/84, because the semantic arm is weighted
20 times. So a note only the lexical arm finds can never reach the hybrid top
ten. That predates this change, and it is the next `ordering` question.

## Public benchmark

OSB's search can also be scored on LongMemEval, a public benchmark of
long-term conversational memory, so the result can be compared with other
memory tools. Data: https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned
(MIT license). It is retrieval only: no LLM calls, no API keys, no cost.

```bash
uv run python scripts/eval/longmemeval_bench.py                 # S split, official scoring
uv run python scripts/eval/longmemeval_bench.py --split m       # M split, about 500 chats per question
uv run python scripts/eval/longmemeval_bench.py --protocol osb  # every turn, as OSB stores chats
uv run python scripts/eval/longmemeval_bench.py --limit 50      # quick check
uv run python scripts/eval/longmemeval_bench.py --json out.json
uv run python scripts/eval/longmemeval_bench.py --data my_copy.json
uv run python scripts/eval/longmemeval_bench.py --mode semantic  # meaning-based search only
uv run python scripts/eval/longmemeval_bench.py --mode default   # keywords fused with meaning, as shipped
```

`--mode` takes the same three labels as `retrieval_eval.py`. `lexical`, the
default, needs nothing installed. `semantic` and `default` need a local Ollama
with the embedding model (`OBSIDIAN_EMBED_MODEL`, default `bge-m3`). They embed
each note the way `semantic_search.py --build` does, and cache the vectors in
`vectors-<model>.jsonl` next to the dataset, keyed by model and text. A session
that recurs across questions is embedded once, and a second run reuses every
vector. The first S run took about an hour on a laptop; M is about ten times
bigger. In these two modes each note is named after a hash of its text, not its
position, so the cache can match it. A `default` run that falls back to keyword
search on any question says so and exits 1.

Two splits, each 500 questions:

- **S** (`longmemeval_s_cleaned.json`, about 277 MB): about 48 chat sessions per question. The default.
- **M** (`longmemeval_m_cleaned.json`, about 2.7 GB): about 500 sessions per question. The paper's own retrieval tables use this split.

Each split downloads once into `${XDG_CACHE_HOME:-~/.cache}/obsidian-second-brain/bench/`. The script reads it one question at a time, so M fits in normal memory. Each question gets a throwaway vault with one note per chat session, and the question text is the search query.

The default `--protocol official` scores the way LongMemEval's own retrieval code does:

- Each note holds only the user's turns.
- A session counts as evidence only when one of its user turns is marked `has_answer`.
- Questions with no such session are skipped, and so are the 30 abstention questions.
- The headline numbers are recall_all@k (every evidence session in the top k) and NDCG@10, with the official code's gain weights. recall_any@k (at least one in the top k) is printed after them.

`--protocol osb` keeps every turn in each note and counts every id in `answer_session_ids` as evidence, which is closer to how OSB stores a saved chat.

When you quote a number, name the split, the protocol and the metric. A recall_any figure and a recall_all figure are not comparable, and neither is an S figure with an M one. These are retrieval numbers: they say whether the right chats come back, not whether a model answers the question correctly.

## Reporting a result

Include the corpus hash, the engine, the embedding model, and all four sets.
A number for one set alone is not a result, because the sets trade off against
each other: several changes measured during development improved paraphrase and
degraded multilingual, and a single headline figure would have hidden that.

## Known limitations

Written down rather than left for someone else to discover.

- **Single gold answer per query.** Real vaults contain several defensible
  answers to one question, and single-gold scoring cannot express that. On the
  maintainer's real vault this was measurable: notes ranked above the target
  were often genuinely about the subject.
- **English notes only.** The multilingual set tests cross-language queries
  against English content, not a vault written in several languages.
- **Synthetic prose is more uniform than real notes.** Real vaults have
  half-finished notes, inconsistent frontmatter, and dead links. This corpus is
  tidier than reality, which likely makes it easier.
- **Hop cases are hand-written, and 12 is a small sample.** One person wrote
  each task and its bridge, so the set reflects one person's sense of what
  counts as common knowledge. One case moves recall by 8.3 points. The tests
  guarantee each query shares no content word with its note, but they cannot
  prove the bridge is fair; the `bridge` field is there so anyone can judge.
- **The applies-when lists come from one run of one model.** Claude Sonnet
  wrote them, and a Claude model also wrote the hop queries, so the two share
  habits of phrasing. Another model, or another run, would write different
  lists. Rerun `gen_applies_when.py` to see how much the numbers move.
- **300 notes is small.** Large-vault behaviour (scan caps, index size, latency)
  is not exercised. Pass `--notes` to scale it up, but the baseline above is
  defined at 300.
