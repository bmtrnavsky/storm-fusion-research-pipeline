# STORM Panel: AI Citation Verifier for Grounded Multi-Model Research Panels

![STORM Panel AI citation verifier](docs/social-preview.png)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Hermes Plugin](https://img.shields.io/badge/Hermes-Plugin-teal.svg)](https://hermes-agent.nousresearch.com/docs)
[![Version](https://img.shields.io/badge/version-0.6.4-orange.svg)](CHANGELOG.md)
[![Tests](https://img.shields.io/badge/tests-287%20passing-brightgreen.svg)](tests)
[![Emerging in Awesome AI Agents](https://img.shields.io/badge/Emerging_in-Awesome_AI_Agents-0969da)](https://github.com/NipunaRanasinghe/awesome-ai-agents/blob/main/EMERGING.md)

A grounded AI research panel: one question, several seats, one judge, one human.
You pick the engine every run. No hardcoded models.

Every seat's answer is grounded in retrieved sources and cited as `[S#]`. Before
you see the report, the built-in citation verifier checks every marker, URL, and
quoted passage against those sources, at the quote level. A seat that fails the
check stops the run. You decide what it means.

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

Turn on retrieval for the same run. Settings are per profile:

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

Each seat's query is a search string, not the panel prose: the topic first, then the words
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
report that fails these checks raises `CitationError` naming the seat and every
mismatch, and the run fails closed instead of handing you the report. The verifier
holds precision and recall at 1.0 on a closed labeled ledger plus an independent
held-out set from another domain.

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
fans out across the lineup, and each slot can fan out again inside the engine. Cap: 12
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
with it. Cost is seats x models calls plus one judge; `--dry-run` prints the count.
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
    F1 --> R1[Seat report<br/>verified]
    F2 --> R2[Seat report<br/>verified]
    F3 --> R3[Seat report<br/>verified]
    FN --> RN[Seat report<br/>verified]
    R1 --> HV((Human<br/>validation))
    R2 --> HV
    R3 --> HV
    RN --> HV
    HV --> J[Judge<br/>recommends]
    J --> HD((Human<br/>decides))
    HD --> M[Moderator<br/>audit]
    M --> OUT([Report])
    style HV fill:#00C896,color:#0A0F1E
    style HD fill:#00C896,color:#0A0F1E
    style J fill:#0099FF,color:#0A0F1E
```

Green nodes are human gates. The judge recommends, you decide, the moderator audits.

## How it works

Cast -> retrieve -> interview -> validation -> outline -> draft writing -> moderator
audit. Four gates stay with you: cast, validation, verdict, audit. The judge recommends
with weighted contradictions; you make the call.

## Run it without Hermes

The prompts work anywhere. Paste them into any chat assistant, or run `run_panel.py`
against any OpenAI-compatible endpoint for real multi-model fanout. Standard library
only; `--dry-run` to preview.

```bash
python run_panel.py --dry-run --panel panel.json --model <model>
python run_panel.py --panel panel.json --model <model> --retrieval on --out result.json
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

_README checked 2026-12-23: install command and in-repo doc links. Test count is the pytest run on 2026-12-23 (287 passed)._

## Built by

The STORM Research Panel was built by [Brad Trnavsky](https://bradtrnavsky.com), an operations leader and solutions architect who designs AI systems that hold up in real operations. The [project page on bradtrnavsky.com](https://bradtrnavsky.com/projects/storm/) tells the story behind it, including how it evolved and why each design choice was made, and the rest of my open-source work is on the [Projects page](https://bradtrnavsky.com/projects/).

## License

MIT
