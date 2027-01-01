# STORM Panel: A Research Team for Your Hardest Questions

![Terminal demo: a dry run shows the whole panel, 9 voice calls and 1 judge call, before anything is spent](docs/terminal-demo.gif)

![STORM Panel AI citation verifier](docs/social-preview.png)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Hermes Plugin](https://img.shields.io/badge/Hermes-Plugin-teal.svg)](https://hermes-agent.nousresearch.com/docs)
[![Version](https://img.shields.io/badge/version-0.7.1-orange.svg)](CHANGELOG.md)
[![Tests](https://img.shields.io/badge/tests-856%20passing-brightgreen.svg)](tests)
[![Emerging in Awesome AI Agents](https://img.shields.io/badge/Emerging_in-Awesome_AI_Agents-0969da)](https://github.com/NipunaRanasinghe/awesome-ai-agents/blob/main/EMERGING.md)

**Ask one AI a hard question and you get one confident answer. STORM gets you a room full of
people who see it differently, and a decision brief you can read in a few minutes.**

You pick the points of view, such as the customer, the supervisor, the skeptic and the person paying
for it. You pick the AI models. With research turned on, every one of them does its own research, reads
its own sources and makes its own call. Then a separate judge model weighs all of it and hands you a
recommendation, the pros and cons, and who disagreed and why.

You make the decision. STORM makes sure you have heard the whole room first.

## Why people use it

- **Independent research, not an echo.** Each voice picks its own searches and reads its own pages. In one
  real run, 9 voices found 86 pages, and 82 of them were found by only one voice.
- **Disagreement you can use.** The brief tells you who disagreed and why, in the model's own words. In
  that same run the panel split 5 to 4, which is worth knowing before you commit.
- **Citations that get checked.** Code checks every source tag, link and quote against the pages that voice
  read. A report with an invented source is rejected before it reaches the judge.
- **A brief, not a book.** The answer comes first, and the length scales with how much the question matters.
  The full answers and sources wait in an appendix for when you want to dig.
- **Your models, your keys.** Use any lineup you like, from one model to four per seat. Nothing is hardcoded, and
  the models you pick are the models that answer.
- **Fast enough to use.** That 9-voice run, with all of its research, took just under 7 minutes.

## Install

In Hermes:

```bash
hermes plugins install bmtrnavsky/storm-fusion-research-pipeline
hermes plugins enable storm-fusion-research
```

STORM is also in the Hermes plugin catalog. `hermes plugins install storm-fusion-research` installs the
release reviewed there, and the command above gets you the latest version.

To let the panel use the models you choose for each seat, add this once to your `config.yaml`:

```yaml
plugins:
  entries:
    storm-fusion-research:
      llm:
        allow_provider_override: true
        allow_model_override: true
```

**Not on Hermes?** You can start with nothing but a chat window. The
[copy-and-paste version](docs/use-without-hermes.md) works in any AI assistant, and `run_panel.py` runs the
full panel against any OpenAI-compatible endpoint. There is also a guide for
[Claude Code, Codex, OpenCode, OpenWork and Pi](docs/use-in-other-tools.md).

## Run your first panel

Ask your agent in plain words:

> Run a storm panel on whether we should add a second packing station before peak. Seat an associate, the
> shift supervisor and a skeptic.

It proposes the seats, you approve or change them, and the panel goes to work. If you would rather write it
yourself, a panel is one small file:

```json
{
  "topic": "Should a small DC add a second packing station before peak?",
  "context": "Two packers per shift. Peak starts in ten weeks.",
  "seats": [
    {"name": "associate", "brief": "You pack boxes every shift.",
     "questions": ["Where does packing actually bottleneck?"]},
    {"name": "supervisor", "brief": "You own the shift plan and labor hours.",
     "questions": ["Does a second station pay back in one season?"]}
  ],
  "importance": "standard"
}
```

Use `context` for facts only you know. Every voice gets them, so leave out names and anything you would not
type into a search engine.

## What you get back

Every brief comes in the same order, so you always know where to look:

1. **The answer.** A recommendation, how confident the judge is, and what only you can decide.
2. **Pros and cons** that could change the decision, each with its source or marked unverified.
3. **Each point of view**, with every model's own closing line.
4. **Who disagreed and why**, quoted from their answers.
5. **What nobody knows yet**, and what would settle it.

## Questions worth a panel

- **Work decisions:** Should we add a shift or automate the line? Seat the associate, the supervisor, safety and
  the customer.
- **Money and strategy:** Is this the right market, price or hire? Seat the buyer, the competitor and the
  person who has to run it.
- **Software and architecture:** Build or buy? Seat the maintainer, the security reviewer and the user.
- **Writing and research:** Does this claim hold up? Set it as a research question and get findings and
  weak spots in place of pros and cons.

## Pick your size

| Panel | Good for | Model calls |
|---|---|---|
| 2 points of view, 1 model | a second angle on an everyday question | 5 |
| 3 points of view, 3 models | the working panel for a real decision | 19 |
| 4 points of view, 4 models | strategy, money, or a public claim | 33 |
| 12 points of view, 4 models | the big one, where a missed angle is expensive | 97 |

Points of view add angles, and models add independence. Use a different model as the judge so no model
grades its own work. Research is off by default in the Hermes tool: pass `retrieval: true` and every voice
runs a few searches of its own through your search provider. With
`run_panel.py`, `--dry-run` shows you the plan and the call count for free before you spend anything.

There are lighter ways to run it too:

| Mode | How it works | Extra keys |
|------|-------|------|
| 1 Solo | One model takes each seat in turn | None |
| 2 Native panel | One subagent per seat, in parallel | None |
| 3 Full panel | Every seat answered by every model you pick, then judged | Your model providers |

The full panel goes up to 12 seats x 4 slots per run.

## How it works

```mermaid
flowchart LR
    Q([Your question]) --> C((You approve<br/>the seats))
    C --> V1[Voice 1<br/>own searches<br/>own pages]
    C --> V2[Voice 2<br/>own searches<br/>own pages]
    C --> VN[Voice N<br/>own searches<br/>own pages]
    V1 --> K[Citations<br/>checked]
    V2 --> K
    VN --> K
    K --> J[Judge reads<br/>every answer]
    J --> B[Decision brief]
    B --> D((You<br/>decide))
    style C fill:#00C896,color:#0A0F1E
    style D fill:#00C896,color:#0A0F1E
    style J fill:#0099FF,color:#0A0F1E
```

The green circles are you. AI does the reading and the arguing, and the person who has to live with the
decision makes it.

## What the verifier enforces

With retrieval on, every answer cites its sources as `[S#]`, and code does the checking so you are not taking a
model's word for it:

- Every `[S#]` marker has to match a page that voice actually read. If one does not, the answer raises
  `CitationError` and is not used.
- Every link has to come from the pages that were found.
- Every quote has to match its source word for word. One that does not loses its quotation marks and is
  tagged `(unverified)`.
- Every answer has to be accounted for in the brief, or the run stops.

## Go deeper

| Guide | What is in it |
|---|---|
| [Reference](docs/reference.md) | Every setting, search setup, brief lengths, engines and backups |
| [Use it without Hermes](docs/use-without-hermes.md) | Copy-and-paste prompts and the standalone script |
| [Use it in other tools](docs/use-in-other-tools.md) | Claude Code, Codex, OpenCode, OpenWork and Pi |
| [Panel spec](PANEL-SPEC.md) | The full design, for people who want to know why |
| [Changelog](CHANGELOG.md) | What changed in each version |

STORM Panel is inspired by Stanford's STORM (Shao et al., NAACL 2024, "Assisting in Writing Wikipedia-like
Articles from Scratch with Large Language Models"). Stanford's asks how to write the article. This one asks how
to make the call. It is a separate build, not an implementation of theirs.

## More in this suite

Four public MIT projects, each usable on its own:

| Project | What it gives you |
|---|---|
| [storm-fusion-research-pipeline](https://github.com/bmtrnavsky/storm-fusion-research-pipeline) | This repo: a research panel where every voice does its own research and every citation is checked. |
| [spec-driven-data-analysis](https://github.com/bmtrnavsky/spec-driven-data-analysis) | Data analysis that shows its work: the question is locked before the data opens, evidence is append-only, a fresh reviewer checks it. |
| [scire-sensus](https://github.com/bmtrnavsky/scire-sensus) | Personal knowledge RAG on Postgres/pgvector: hybrid search where every hit carries its file path and page. |
| [deepseek-whale](https://github.com/bmtrnavsky/deepseek-whale) | DeepSeek peak/off-peak pricing in the Hermes desktop titlebar, so you never pay full price by accident. |

## Built by

The STORM Research Panel was built by [Brad Trnavsky](https://bradtrnavsky.com), an operations leader and
solutions architect who designs AI systems that hold up in real operations. The
[project page](https://bradtrnavsky.com/projects/storm/) tells the story behind it, and the rest of my
open-source work is on the [Projects page](https://bradtrnavsky.com/projects/).

Tried it on a question of your own? [Open an issue](https://github.com/bmtrnavsky/storm-fusion-research-pipeline/issues)
and tell me how it went. If it helped, a star helps other people find it.

## License

MIT
