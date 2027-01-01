# Reference

Every setting and rule in one place. New here? Start with the [README](../README.md).

## Search setup

On Hermes, voices use the web tools you already have, so there is nothing to set up. If you set a
search provider below, STORM uses that backend for research on Hermes too, instead of Hermes' web tools.

To use a search backend of STORM's own (the command line, or on Hermes instead of its web tools), set it per profile:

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
environment. On the command line, `--retrieval auto` (the default) turns retrieval on as soon as a provider
is set. Each search returns up to `--top-k` results (default 5), and results are cached
in this profile's plugin data folder (`plugin-data/.../search-cache`) so a repeated
query costs one search.

## Every voice does its own research

On Hermes, research is off by default: pass `retrieval: true` to the tool to turn it on. Each model in each
seat then picks its own searches, reads its own pages, and answers from those alone. It never sees what
another voice found, and it may not cite it. With a search provider configured it searches through that
backend; otherwise it uses Hermes' `web_search` and `web_extract`.

- **Calls:** with Hermes' web tools, two per answer (choose searches, then answer) plus one judge. With a
  configured search provider and one model per seat, code writes the search, so one call per answer plus the
  judge. Each voice makes up to four searches (one when code writes it). With Hermes' web tools it also reads
  up to five pages; with a configured search provider it gets search snippets only. Your search provider may
  charge for its searches.
- **Overlap is reported.** The appendix says how many pages only one voice found, and lists what every voice
  searched for and read.
- **Facts from you** go in `context`. Every voice and the judge get them, with research on or off, and they do not
  count as research. Voices are told to keep private details out of their searches, but code cannot guarantee it,
  so leave out client names and anything you would not type into a search engine.
- `retrieval` is off by default. Pass `retrieval: true` to turn research on; absent or false means no
  research and every claim is unverified.

There is no shared list, on either path, and no setting that makes one. On the command line each model picks its
own searches too, through the backend you configure. It gets that backend's search results, not whole pages.
With one model on the panel, code writes one search per seat instead, and each seat sees only its own results.
That query is a search string, not the panel prose: the topic first, then the words
that make that seat distinct, inside a hard character budget (`retrieval.compose_query`).

## More on the verifier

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
such as "the panel agrees". The check matches known phrasings. An outside engine
that merges internally (OpenRouter Fusion, a Hermes MoA preset, or a slot marked
`"engine": true`) is one voice, with its inner dissent not visible.

**Read the voices yourself.** Code proves every answer was counted and every quote is real. Which group an
answer belongs in is the judge's reading. So the brief shows every model's own closing line whatever its group, and code copies every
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
its calls to avoid that. Use the Hermes tool for slow models behind such a gateway, because
`run_panel.py` does not stream.

A quote in a model's answer that is not in its source no longer stops the run by itself. Code
takes off the quote marks, tags it `(unverified)`, and changes no other word. An invented source,
or a citation the check cannot read, does more: the Hermes tool asks the same model the same question once
more, says so in the appendix and keeps the first answer in the result. A second failure stops the run, and so does running out of extra tries: a quarter of the answers, at least two.
`run_panel.py` stops at the first one.

## Engines and nested fanout

A lineup slot can be a single model, an OpenRouter Fusion call, or a Hermes MoA preset. Presets live under the
top-level `moa` key and are referenced as `provider: moa` with the preset name as `model`:

```json
{"provider": "moa", "model": "<preset>"}
```

An engine fans out to its own models inside the slot and comes back as one voice in the brief. To hear each model
separately, list them as separate slots. Cap: 12 seats x 4 slots per run. `PANEL-SPEC.md` has the cost math.

To limit what the plugin can reach, add these beside the two `allow_` settings in the README:

```yaml
        allowed_providers: [openrouter, moa]
        allowed_models: ["*"]
```

## The human gates

Cast, validation, verdict, audit. You approve the seats, check the answers, make the call, and sign off on the final
audit. In mode 3 one tool call runs the seats and the judge together, so you validate the answers in the appendix
when it returns. The full procedure is in `skills/storm-fusion-research/SKILL.md`.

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

## Links

- Reference implementation: [stanford-oval/storm](https://github.com/stanford-oval/storm)
- Mixture of Agents: [Hermes MoA docs](https://hermes-agent.nousresearch.com/docs/user-guide/features/mixture-of-agents)
- This repo: [bmtrnavsky/storm-fusion-research-pipeline](https://github.com/bmtrnavsky/storm-fusion-research-pipeline)
