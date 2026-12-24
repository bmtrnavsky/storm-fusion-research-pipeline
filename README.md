# STORM Panel: AI Citation Verifier for Grounded Multi-Model Research Panels

![STORM Panel AI citation verifier](docs/social-preview.png)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Hermes Plugin](https://img.shields.io/badge/Hermes-Plugin-teal.svg)](https://hermes-agent.nousresearch.com/docs)
[![Version](https://img.shields.io/badge/version-0.7.0-orange.svg)](CHANGELOG.md)
[![Tests](https://img.shields.io/badge/tests-850%20passing-brightgreen.svg)](tests)
[![Emerging in Awesome AI Agents](https://img.shields.io/badge/Emerging_in-Awesome_AI_Agents-0969da)](https://github.com/NipunaRanasinghe/awesome-ai-agents/blob/main/EMERGING.md)

A grounded AI research panel: one question, several seats, one judge, one human.
You pick the engine every run. No hardcoded models.

Every seat's answer is grounded in retrieved sources and cited as `[S#]`. Before
you see the report, the built-in citation verifier checks every marker, URL, and
quoted passage against those sources, at the quote level. An invented source never gets through to the
report. A quote that is not in its source loses its quotation marks and is tagged.
You decide what it means.

One judge call reads every answer and writes a decision brief you can read in a few minutes:
the answer, pros and cons, each point of view, who disagreed and why, and what nobody knows.
Code prints dissent in the model's own words and stops the run if any answer goes missing.

Inspired by: Shao et al., NAACL 2024, "Assisting in Writing Wikipedia-like Articles
from Scratch with Large Language Models". This is not a STORM implementation.

## Install

```bash
hermes plugins install storm-fusion-research
```

The skill loads namespaced as `storm-fusion-research:storm-fusion-research`. Modes 1 and
2 need no keys. Mode 3 needs one fanout engine (OpenRouter Fusion or Hermes MoA) and a
lineup you choose.

**Not on Hermes?** Nothing in the method needs it. [docs/use-without-hermes.md](docs/use-without-hermes.md)
covers the copy-paste prompts and `run_panel.py` against any OpenAI-compatible endpoint;
[docs/use-in-other-tools.md](docs/use-in-other-tools.md) covers Claude Code, Codex, OpenCode,
OpenWork, and Pi.

One-time consent for per-call model picks:

```yaml
plugins:
  entries:
    storm-fusion-research:
      llm:
        allow_provider_override: true
        allow_model_override: true
        # Optional: limit what the plugin can reach.
        # allowed_providers: [openrouter, moa]
        # allowed_models: ["*"]
```

Hermes MoA slots use presets under the top-level `moa` key, referenced as `provider: moa`
with the preset name as `model`:

```json
{"provider": "moa", "model": "<preset>"}
```

Full procedure: `skills/storm-fusion-research/SKILL.md`.

## Use

Cast the panel, then run it. Two seats on your active model:

```json
{
  "topic": "Should a small DC add a second packing station before peak?",
  "seats": [
    {"name": "associate", "brief": "You pack boxes every shift.",
     "questions": ["Where does packing actually bottleneck?"]},
    {"name": "supervisor", "brief": "You own the shift plan and labor hours.",
     "questions": ["Does a second station pay back in one season?"]}
  ]
}
```

Result: the associate flagged flow and layout, the supervisor ran the capacity math, and
the judge recommended the station only with handoff fixes after validating peak demand.
Seats report, judge weighs, you decide.

To use a search backend of STORM's own (the command line, or a host with no web tools), set it per profile:

```bash
hermes plugins settings storm-fusion-research
```

or in the profile's `config.yaml`:

```yaml
plugins:
  entries:
    storm-fusion-research:
      settings:
        search_provider: searx          # searx | brave | ddg
        search_url: https://search.example.com   # SearXNG base or Brave endpoint
```

The Brave key is the secret setting `search_api_key`, saved to this profile's `.env`
as `STORM_SEARCH_API_KEY` and read through the profile secret scope. The provider
and URL fall back to this profile's `STORM_SEARCH_PROVIDER` / `STORM_SEARCH_URL`
when the setting is empty; the standalone `run_panel.py` keeps reading the plain
environment. `--retrieval auto` (the default) turns retrieval on as soon as a provider
is set. Each seat gets the top `--top-k` sources (default 5), and results are cached
in this profile's plugin data folder (`plugin-data/.../search-cache`) so a repeated
query costs one search.

### Every voice does its own research

A panel is only as diverse as what it reads. On Hermes, each model in each seat picks its own searches, reads
its own pages with Hermes' `web_search` and `web_extract`, and answers from those alone. It never sees what
another voice found, and it may not cite it. No setup is needed beyond the web tools you already use in Hermes.

- **Calls:** two per answer (choose searches, then answer) plus one judge. A 3 x 3 panel is 19 calls. A
  12 x 4 panel is 97. Each voice also makes up to four searches and reads up to five pages, which your search
  provider may charge for.
- **Overlap is reported.** The appendix says how many pages only one voice found, and lists what every voice
  searched for and read.
- **Facts from you** go in `context`. Every voice and the judge get them, with research on or off, and they do not
  count as research. Voices are told to keep private details out of their searches, but code cannot guarantee it,
  so leave out client names and anything you would not type into a search engine.
- `retrieval: false` turns research off. Every claim is then unverified.

There is no shared list, on either path, and no setting that makes one. On the command line each model picks its
own searches too, through the backend you configure. It gets that backend's search results, not whole pages.
With one model on the panel, code writes one search per seat instead, and each seat sees only its own results.
That query is a search string, not the panel prose: the topic first, then the words
that make that seat distinct, inside a hard character budget (`retrieval.compose_query`).

## What the verifier enforces

What every retrieval run is checked for:

Every run with retrieval on is checked before you see it. Each `[S#]` marker
resolves to a retrieved source, each URL comes from the retrieved set, and each
quoted passage is word-aligned to retrieved text.

Marker spacing, page locators, markdown emphasis around URLs, and dash spelling
variants all resolve to the source the model meant. A `[example]`-marked passage
reads as the seat's own illustration, not a source claim.

The verifier decides whether a report is grounded; you decide what it means. A seat
report that cites an unknown source or URL, or none at all, raises `CitationError` naming the seat and
every mismatch, and that report is never used. The Hermes tool asks that model once more; after a second failure, or the first
in `run_panel.py`, the run stops. The verifier
holds precision and recall at 1.0 on a closed labeled ledger plus an independent
held-out set from another domain.

## The decision brief

Each seat is one point of view (POV), and each model that answers from it is one voice. One
judge call reads every answer in full, without model names, and writes the brief. The order
never changes:

1. **Answer.** Recommendation, confidence, and what only you can decide. Under 150 words.
2. **Pros and cons** that could change the decision, each with its source or marked unverified.
   Research questions (`"question_type": "research"`) get findings and weak spots instead.
3. **One section per POV**, with each model's own closing line and where it stood: agrees, agrees
   with conditions, or disagrees.
4. **Who disagreed and why.** The model's own closing line, plus the sentence with its strongest
   reason.
5. **What we don't know**, and what would settle it.

Full answers, every objection and the sources go in a separate appendix file.

**Length follows the question, not the number of models.** `importance` is `quick`, `standard`
or `deep`. Going over the target is a warning, never a stop.

| Panel | Quick | Standard | Deep |
|---|---|---|---|
| 3 POV, one model | 300 to 500 words | 500 to 800 | 750 to 1,200 |
| 4 POV, several models | 700 to 900 | 1,200 to 1,500 | 1,800 to 2,250 |
| 8 POV, several models | 1,200 to 1,800 | 2,000 to 3,000 | 3,000 to 4,500 |
| 12 POV, several models | 1,700 to 2,700 | 2,800 to 4,500 | 4,200 to 6,750 |

**Dissent is quoted, not paraphrased.** Code looks for each quote in the saved answer and shows
the whole sentence, so a quote cannot lose the "not" in front of it. A quote that is not there is
left out, and the model's own closing line is shown instead. Dissent the judge thinks could change
the decision is quoted in the brief. Every other disagreement is named there and quoted in the
appendix.

**The run stops** if any answer is missing, unknown or counted twice, or if the judge's own text
fails the citation and quote checks. A judge that ignores the format is accepted only when there is
one answer per POV, none of them objects, and its reply names every seat (with one POV, the name is not checked). The report then says
disagreement was not checked.

**One model is not a consensus.** When one model gives every answer, the brief reports where its
points of view conflict. The run stops if the judge writes consensus, unanimous, or common phrasings
such as "the panel agrees". A wording the check does not know can get through. An outside engine
that merges internally (OpenRouter Fusion, a Hermes MoA preset, or a slot marked
`"engine": true`) is one voice, with its inner dissent not visible.

**The limit.** Code proves every answer was counted and every quote is real. It cannot prove the
judge put an answer in the right group, and the same answers can be grouped differently on a second
run. So the brief shows every model's own closing line whatever its group, and code copies every
`OBJECTIONS:` line into the appendix. An answer marked "agrees" that still objects is named in the
brief, and a later "none" never cancels an earlier objection.

| Setting | Panel file or tool argument | `run_panel.py` flag |
|---|---|---|
| Length | `"importance": "standard"` | `--importance standard` |
| Limit for the whole run, searches included | `"max_minutes": 20` | `--max-minutes 20` |
| Calls to run at once | `"max_parallel": 6` | `--max-parallel 6` |
| Research question | `"question_type": "research"` | panel file only |
| Backup provider for a model | `"backups": [{"provider": "...", "model": "..."}]` on a slot | Hermes tool only |
| Go past 12 x 4, if you asked for it | `"allow_large": true` | Hermes tool only |
| Turn the brief off | `"brief": false` | `--no-brief` |

The result reports the time for each stage, the word count and the number of calls. With no
`max_parallel`, a big panel runs a quarter of its answers at once, up to 16.

**The models you pick are the models that answer.** Hermes can fall back to another model when
one fails. STORM throws that answer away and tries the backup provider you listed for the same
model. With no backup, a stalled or swapped call is tried once more, then the run stops. A reply that
names no model is refused too. `run_panel.py` compares the name your endpoint returns: a different
model's answer stops the run, unless you accept its name with `--accept-model ASKED=ANSWERED`. For the
judge, it warns instead. When an endpoint names no model, the appendix says so.

Some gateways cut off an answer that sends nothing back for about two minutes. The Hermes tool streams
its calls to avoid that. `run_panel.py` does not stream yet, so use the Hermes tool for slow models behind
such a gateway.

A quote in a model's answer that is not in its source no longer stops the run by itself. Code
takes off the quote marks, tags it `(unverified)`, and changes no other word. An invented source,
or a citation the check cannot read, does more: the Hermes tool asks the same model the same question once
more, says so in the appendix and keeps the first answer in the result. A second failure stops the run, and so does running out of extra tries: a quarter of the answers, at least two.
`run_panel.py` stops at the first one.

`evals/planted_dissent.py` tests dissent on real models: ten cases with one planted objection
each, the same answers through the old path and the new one, and a blind packet for a grader. It
has not been run on real models yet.

## The three modes

```mermaid
flowchart LR
    subgraph M1[Mode 1 Solo]
        A1[One model<br/>sequential roleplay]
    end
    subgraph M2[Mode 2 Native]
        A2[subagents<br/>one seat each]
    end
    subgraph M3[Mode 3 Full]
        A3[fanout per seat<br/>Fusion or MoA]
    end
    M1 --> D[POV diversity only<br/>no keys]
    M2 --> D
    M3 --> E[POV x models<br/>engine key]
```

| Mode | Seats | Brains | Diversity | Keys |
|------|-------|--------|-----------|------|
| 1 Solo | 2-4 | One model, sequential | POV only | None |
| 2 Native panel | 2-12, parallel subagents | Your model pick | POV only | None |
| 3 Full panel | 2-12, fanout per seat | OpenRouter Fusion or Hermes MoA | POV times models | Engine key |

In mode 3 a lineup slot can itself be a Fusion or MoA call, so the fanout nests: each seat
fans out across the lineup, and each slot can fan out again inside the engine. The engine is
one voice in the brief. Cap: 12
seats x 4 slots per run; `--dry-run` prints the plan and the call count. See
`PANEL-SPEC.md` for the cost math.

## Sizing the panel

A storm can be as small as 2 POV on 1 model, with 1 judge on a different model.
That is the floor, and it is the right size for a narrow, low-stakes question.

From there, size to the importance of the call:

| Panel | Use when |
|---|---|
| 2 POV x 1 model, judge on another model | a narrow, low-stakes question; you want a second angle and an independent read |
| 3-4 POV x 2 models | the usual working panel; a decision or claim where one model's blind spots are the risk |
| 4 POV x 4 models | a call that matters: strategy, money, a public claim |
| 8 POV x 4 models | a big, many-sided call where a missed angle is expensive; cap 12 x 4 |

More POV adds angles. More models adds independence. Keep the judge on a different
model from the seats when you can: a family grading its own output tends to agree
with it. With research on, cost is seats x models x 2 calls, plus one judge: each voice picks
its searches, then answers. 4 POV x 4 models is 32 + 1 = 33 calls, and the largest panel, 12 x 4, is 97.
With research off it is half that. Extra tries add a few. `--dry-run` prints the count.
You approve or amend the cast.

## Architecture

```mermaid
flowchart TD
    Q([Question]) --> RET[Retrieve sources<br/>per seat]
    RET --> CAST[Cast seats<br/>orchestrator proposes,<br/>human approves]
    CAST --> S1[Seat 1<br/>associate]
    CAST --> S2[Seat 2<br/>supervisor]
    CAST --> S3[Seat 3<br/>safety]
    CAST --> SN[Seat N<br/>...]
    S1 --> F1{Fanout}
    S2 --> F2{Fanout}
    S3 --> F3{Fanout}
    SN --> FN{Fanout}
    F1 --> R1[Answers<br/>verified,<br/>saved whole]
    F2 --> R2[Answers<br/>verified,<br/>saved whole]
    F3 --> R3[Answers<br/>verified,<br/>saved whole]
    FN --> RN[Answers<br/>verified,<br/>saved whole]
    R1 --> HV((Human<br/>validation))
    R2 --> HV
    R3 --> HV
    RN --> HV
    HV --> J[Judge<br/>writes the brief,<br/>recommends]
    J --> HD((Human<br/>decides))
    HD --> M[Moderator<br/>audit]
    M --> OUT([Report])
    style HV fill:#00C896,color:#0A0F1E
    style HD fill:#00C896,color:#0A0F1E
    style J fill:#0099FF,color:#0A0F1E
```

Green nodes are human gates. The judge recommends, you decide, the moderator audits.

## How it works

Cast -> retrieve -> interview -> validation -> decision brief -> outline -> draft writing ->
moderator audit. Four gates stay with you: cast, validation, verdict, audit. The judge recommends
and accounts for every answer; you make the call. The diagram shows the method. In mode 3 one tool
call runs the seats and the judge together, so you validate the answers in the appendix when it
returns.

## Run it without Hermes

The prompts work anywhere. Paste them into any chat assistant, or run `run_panel.py`
against any OpenAI-compatible endpoint for real multi-model fanout. Standard library
only; `--dry-run` to preview.

```bash
python run_panel.py panel.json --model <model> --dry-run
python run_panel.py panel.json --base-url https://<provider>/v1 --model <model> --retrieval on --out result.json
```

You pick every model. Per-slot endpoints are opt-in (`--allow-slot-endpoints`, narrowed
with `--allow-endpoint PREFIX`), keys go only to the endpoints they are bound to, and only
`https://` endpoints are accepted. See `docs/use-without-hermes.md`.

Claude Code, Codex, OpenCode, OpenWork, and Pi can all load the skill:
`docs/use-in-other-tools.md`.

## Upstream results (Co-STORM paper, not this repo)

Automatic evaluation on WildSeek with simulated users (Table 3, Jiang et al., Co-STORM,
EMNLP 2024). Scores are rubric means on a 1-5 scale:

| Metric | RAG Chatbot | STORM+QA | Co-STORM |
|--------|-------------|----------|----------|
| Report Relevance | 3.57 | 3.61 | **3.78** |
| Report Breadth | 3.50 | 3.61 | **3.79** |
| Report Depth | 3.26 | 3.43 | **3.77** |
| Report Novelty | 2.44 | 2.50 | **3.05** |
| Unique URLs | 2.94 | 2.89 | **6.04** |

Key finding from the paper: removing the moderator hurts performance more than reducing
the number of experts.

## Implementation Notes

- Reference implementation: [stanford-oval/storm](https://github.com/stanford-oval/storm)
- Mixture of Agents: [Hermes MoA docs](https://hermes-agent.nousresearch.com/docs/user-guide/features/mixture-of-agents)
- This repo: [bmtrnavsky/storm-fusion-research-pipeline](https://github.com/bmtrnavsky/storm-fusion-research-pipeline)

## More in this suite

Four public MIT projects, each usable on its own:

| Project | What it gives you |
|---|---|
| [storm-fusion-research-pipeline](https://github.com/bmtrnavsky/storm-fusion-research-pipeline) | This repo: multi-model research panel, seats retrieve and cite, a verifier checks every quote, a human holds the gates. |
| [spec-driven-data-analysis](https://github.com/bmtrnavsky/spec-driven-data-analysis) | Data analysis that shows its work: the question is locked before the data opens, evidence is append-only, a fresh reviewer checks it. |
| [scire-sensus](https://github.com/bmtrnavsky/scire-sensus) | Personal knowledge RAG on Postgres/pgvector: hybrid search where every hit carries its file path and page. |
| [deepseek-whale](https://github.com/bmtrnavsky/deepseek-whale) | DeepSeek peak/off-peak pricing in the Hermes desktop titlebar, so you never pay full price by accident. |

_README checked 2026-12-24: in-repo doc links and the example commands. Test count is the pytest run on 2026-12-24 (850 passed)._

## Built by

The STORM Research Panel was built by [Brad Trnavsky](https://bradtrnavsky.com), an operations leader and solutions architect who designs AI systems that hold up in real operations. The [project page on bradtrnavsky.com](https://bradtrnavsky.com/projects/storm/) tells the story behind it, including how it evolved and why each design choice was made, and the rest of my open-source work is on the [Projects page](https://bradtrnavsky.com/projects/).

## License

MIT
