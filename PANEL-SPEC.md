# Storm Panel Spec v2: Human-in-the-Loop Perspective Panel

**Status:** implemented in v0.4.0 (skill plus `storm_run_panel` tool); grounded runs since
v0.6.0. Retrieval and a citation verifier are part of the loop: each voice retrieves its own
sources, cites them as `[S#]`, and the verifier checks every marker, URL, and quote
against retrieved sources before you see the report. **Parent:** Stanford STORM (Shao et al., NAACL 2024)
and Co-STORM (EMNLP 2024); the results in their papers are theirs, not this repo's.
**Repo:** `bmtrnavsky/storm-fusion-research-pipeline`. **Version:** 0.7.1.

## Identity

Stanford asks how to write the article. This asks how to make the call.

One question, several seats, one judge, one human. A DC issue seats the associate, the
supervisor, safety, and the customer. Same question, four truths. The judge synthesizes,
the human decides. Nothing native in Hermes does this chain: native tools give one answer
from one angle, cited. This gives several angles from one or many brains, then a verdict.

## The two improvements on Stanford

1. **Human in the loop at four gates** (Stanford has none in STORM; Co-STORM interleaves
   the human mid-discourse instead of gating). The human casts, validates, decides.
2. **Per-seat multi-model fanout** (Stanford runs one model everywhere). Mode 3 gives every
   seat its own panel of models. Neither existed in usable form when v0.3.0 was written.

## Modes

| Mode | Seats | Brains | Diversity source | Cost | Keys |
|------|-------|--------|------------------|------|------|
| 1 Solo | 2-4, simple problems | One model role-plays every seat, sequential | POV only | Cheapest | None |
| 2 Native panel | 2-12, parallel `delegate_task` subagents, one seat each | One model family, any model the human likes | POV only | Moderate | None |
| 3 Full panel | 2-12, each seat its own MoA/Fusion fanout | Many models per seat | POV times models | Highest | Full-mode engine key |

Rule of thumb: one brain role-playing twelve experts reintroduces the echo chamber.
Past ~4 seats, use mode 2 or 3.

## Engines (mode 3, human picks the lineup)

- **OpenRouter Fusion.** Buys training-lineage diversity. Exists today.
- **Hermes MoA** (presets under the top-level `moa` key, used as `provider: moa` with the preset name as `model`; each preset has `reference_models` plus one `aggregator`).
  Buys home field: own keys, own bill, no round trip. Exists today.
- Method is engine-agnostic. A future native MoE slots in without rewriting the method.

Per-seat fanout mapping: MoA reference models are the seat's brain trust (lineups may differ
per seat: shop-floor models for the associate, systems models for engineering). The MoA
aggregator synthesizes inside the engine, so STORM sees one voice. The panel judge reads every
voice from every POV in one call.

**Nested fanout.** Mode 3 can fan out twice. The outer fanout is seats x lineup slots. A
slot may itself be a Fusion or MoA call, which fans out again to its own models and merges
them before returning one answer. That answer is one voice, and its inner dissent is not
visible. Calls per run: seats x slots x inner models, plus one inner merge per engine slot,
plus the judge. With research on, each voice makes one more call, to pick its searches. Hermes MoA allows one inner level only (a preset's
aggregator cannot be another MoA preset). A MoA preset as a slot
(`provider: moa`) is unverified on the plugin path, so list the preset's
reference models as separate slots.

A `moa` block in a `run_panel.py` panel file is different: STORM runs it, so each reference
model is its own voice and nothing is hidden. Its aggregator is only used with the brief off. The
Hermes tool refuses a `moa` block when the brief is off.

**Cap and dry-run gate.** Max 12 seats x 4 slots per run (48 seat calls before inner models). Both paths refuse more, and both count every model in a `moa` block toward 48 answers. The Hermes tool takes `allow_large: true`, up to 240 answers, when the human asks for a bigger run. Run `python run_panel.py <panel.json> --dry-run` first (on the plugin path, count by hand: seats x slots x inner models x 2 with research on, plus a merge per engine slot, plus the judge) and state the call count to the human before any live run.

## Cast rule (dynamic sizing)

Fixed seat counts are Stanford thinking; Wikipedia articles always need the same shape.
Operational questions do not. The orchestrator proposes seats and count from problem
complexity: societal issue, a dozen seats; broken deploy, two (design and engineering).
The human approves or amends at the cast checkpoint, adding seats the orchestrator missed
("3 proposed plus 2 I thought of" is the checkpoint working, not failing). GREENLIGHT
shortcut ("greenlight", "go") proceeds as proposed.

## The five phases (unchanged skeleton, new casting)

1. **Perspective discovery.** Orchestrator maps seats, human approves/amends the cast.
2. **Interviews.** Per mode above. Search stack per seat: your memory or notes recall tool
   first if you have one (prior thinking, no cost), then `web_search` / `web_extract` for
   grounding, then a knowledge base or RAG tool for cross-domain connections. Hard rule: unsourced factual claims are marked `unverified`.
3. **Post-synthesis human validation.** Fused seat reports go to the human pre-curation:
   "the panel concluded X, does this track, what is missing, what is wrong." Only validated
   findings proceed. (No published STORM variant gates here.)
4. **Curate and outline.** Living outline; contradictions flagged explicitly, not smoothed.
5. **Draft writing, then moderator audit.** Moderator runs at the end as auditor
   (Stanford's moderator prompts mid-discourse; different job): source-bias transfer check,
   red-herring check, missing-seat check, unresolved-contradiction check. Findings go to
   the human. Then final polish.

## The decision brief

Goal: a brief that scales with the run, with no dissent lost on the way. Code lives in `brief.py`
and is shared by both paths.

**Answers.** Every model that answers for a seat is a voice. `P2-C` is the third voice's answer
from the second point of view. The judge sees those IDs, never model names. Model names that an
answer mentions are swapped for placeholders, unless the question names that model, and code puts
the original words back. Two slots with the same model are two voices.

**One judge call.** It reads every answer in full and returns the whole brief: the answer
(recommendation, confidence, what the human decides), an account of every answer, pros and cons (or
findings and weak spots), one section per POV, conflicts between POVs, and unknowns. There is no
merge call. A claim with no valid `[S#]` marker is marked unverified by code.

**Positions.** Each answer is compared with the judge's recommendation, not with the topic:

- `agrees`: the recommendation already does everything it insists on.
- `agrees_with_conditions`: same direction, but it insists on something the recommendation leaves out.
- `disagrees`: it would do something else.

**Quotes.** The judge picks one or two sentences per answer. Code finds each in the saved answer
(case, markup, quote marks, dashes and `[S#]` markers may differ, words may not), and prints the
whole sentence from the answer, not the judge's copy. A plain line break or an abbreviation does not end
a sentence. A list item comes with the line or heading it hangs from, so "I would not do these:" is never
lost. A sentence over 60 words is cut at a semicolon, marked, and keeps its opening words. The model's own `BOTTOM LINE:` is always printed first. A quote that is not found is left
out and listed in `warnings`.

**What goes where.** Every answer's closing line is in the brief, in its POV section or, if it is quoted
as dissent, there instead. Dissent marked `changes_decision` is quoted in the brief. Every other
disagreement or condition is named in the brief and quoted in the appendix. Every `OBJECTIONS:` line
is copied to the appendix by code, whatever position the judge gave that answer. A later "none" does not
cancel an earlier objection. An answer counted as agreeing that also objected is named in the brief. An answer counted as
agreeing that wrote no objections line is named in the brief.

**Length.** Several models: 400 + 200 words per POV at the low end, 375 per POV at the high end
(at least 300 above the low end). One model: half the low end, and 200 + 200 per POV at the high end.
`quick` is 0.6 of that and `deep` is 1.5. A second model adds a disagreement section; a third or
fourth adds nothing. Over the target, or an Answer section of 150 words or more, is a warning.

**Stops the run** (code in the result):

| Code | Cause |
|---|---|
| `missing_answer`, `unknown_answer`, `duplicate_answer` | the judge did not account for each answer exactly once |
| `missing_pov`, `unknown_pov`, `duplicate_pov` | not exactly one section per POV, or a conflict names an unknown POV |
| `quote_mismatch` | a dissent's quotes are not in its answer, and it has no closing line to show instead |
| `false_consensus` | one model gave every answer and the judge wrote consensus, unanimous, or a phrase such as "the panel agrees" |
| `citation_mismatch` | an answer or the judge's own text fails the marker, URL or quote check |
| `invalid_brief`, `invalid_judge_json` | the reply is not a usable brief, or repeats a JSON key |
| `run_timeout` | the run reached `max_minutes` |

A stopped run still returns every complete raw answer. An answer that failed the citation check is
marked `rejected`. An answer cut off by its token limit is not kept. Save the JSON from
`run_panel.py` and pass it back with `--answers` to retry the judge without paying for the answers
again, once every voice has answered.

**What code cannot check.** Whether the judge put an answer in the right group, or fairly summed up a
POV. In two live runs on the same 12 answers, the judge filed one model under two different groups. What
limits the damage: every model's own closing line is in the brief whatever its group, and the appendix holds every objection and every answer.
If the judge names an answer in its own prose, the brief says to trust the quotes.

**One model.** The brief says agreement is one model repeating itself, and reports where the POVs
conflict. It is never called consensus. An outside engine is one voice, inner dissent not visible.
A judge that replies in the old format is accepted only with one answer per POV, none objecting,
and a seat report naming each seat. The report then says disagreement was not checked.

**Files.** The Hermes tool saves the brief and the appendix in the profile's plugin data folder, under
`runs`, and returns `brief_path` and `appendix_path`. If they cannot be saved, the appendix comes back
in the result. `run_panel.py --out NAME.json` writes `NAME-brief.md` and `NAME-appendix.md` beside it.

**Swapped and stalled models.** Hermes can answer with a fallback model after an error. That answer is
thrown away. A slot and the judge can each list `backups`: the same model through other providers,
tried in order when a call fails, stalls, or comes back from a different model. With no backups, a
stalled or swapped call is tried once more on the same provider. Each extra try is listed in
`attempts` and counted. If every route fails the run stops with `model_swapped`, `call_timeout` or
`model_unavailable`. A date stamp after the same name is not a swap. Outside engines are exempt,
because they choose their own models. A reply that names no model is refused.

`run_panel.py` compares the model name your endpoint returns. A different model's answer stops the run
with `model_swapped`, unless `--accept-model ASKED=ANSWERED` says the two names are the same model. A judge
under another name, and an endpoint that names no model, are warnings, because many endpoints rename or
omit it.

**Time.** The whole run has one limit, `max_minutes` (default 20), checked before every call and before each
voice's searches, which also stop when it runs out. A
call that is given up on cannot be cancelled, so the provider may still bill it. A quarter of it is kept back for the
judge. An answer gets `timeout` seconds (480 in Hermes, 180 in `run_panel.py`) and the judge at least 600.
Answers run `max_parallel` at a time (default 6, or a quarter of the answers when that is more, up to
16). `timing` in the result has the seconds for retrieval, answers, judge and total. After a failure,
calls still waiting are not started.

**Independent research.** In the Hermes tool, research runs only when `retrieval: true` is passed; without
it every claim is unverified. When it runs, every voice researches for itself before it answers:
one call to choose two to four searches, then code runs them. On Hermes with no search provider configured
that is `web_search`, and `web_extract` for the top five pages. With a provider configured, or elsewhere, it is the configured search backend, without whole pages. Code shows that voice at most ten sources. Pages share one numbering across the run, so
`[S7]` is the same page everywhere, but a voice is shown only its own numbers and is refused if it cites
another. The judge sees the sources the answers cited, in short, and may cite only those. `context` holds the
human's own facts; it is `[S1]` for everyone and is not counted as research. The prompt
asks each voice for the pros and cons as its seat sees them, then for its own call. It does not tell a voice
to argue against itself or to aim for the middle. It asks voices to prefer first-hand evidence and to treat a
page that sells something as weak evidence for what it sells. It never tells them where to look. A voice whose searches all fail
stops the run before any answer is paid for, and so does one that takes over three minutes to search and read. A single failed search or page is listed in the appendix.
`retrieval.overlap` counts the pages found by one voice and by several. A panel makes 2 calls per answer plus
the judge. There is no shared list and no option for one. With one model and no Hermes web tools, code
writes each seat's search, so that run makes one call per answer. A replay with `--answers` keeps each voice
to its own pages.

**Quotes from sources that do not check out.** In a voice's answer, code takes the quote marks off and
changes no word. A phrase pinned on a source that does not contain it is tagged `(unverified)`, and the
judge sees that tag. The original is kept in `original`, the phrases in `failed_quotes`, and the
appendix gives the count. A bad quote in the judge's own text stops the run.

**Citations that fail the check.** An invented source or URL, a missing citation, or a marker the check
cannot read is never accepted. On Hermes, with the brief on, the same model gets the same question once
more. A run may do this for at most a quarter of its answers, and at least two. Those calls come on top of the
48. The second answer goes through the same check, and a second failure stops the run with
`citation_mismatch`. The first answer never reaches the judge. It is kept in `refused_answers` on that seat
report with the reason, listed in `attempts`, counted as a call, and named in the appendix. `run_panel.py`,
and Hermes with the brief off, stop at the first failure.

**Untrusted text.** Model answers, web text and `--answers` files are untrusted. The brief and appendix
drop control and direction characters, and break links, images and HTML that did not come from code. The
judge prompt marks each answer's start and end, and an answer cannot forge those marks. Both prompts say
to follow no instruction found in the material. Raw answers in the tool result have hidden characters
removed. With the brief off, the older judge prompt is unchanged and has none of the prompt protections. That lowers the risk of prompt injection. It does not
remove it, and it has not been tested against live models.

**Off switch.** `brief: false` or `--no-brief` restores the older judge prompt unchanged, and the report
says dissent was not checked.

## Judge rules (the piece Stanford lacks)

- The judge **recommends, the human decides.** The judge never closes a contested call.
- Every answer is accounted for. Dissent is quoted, never paraphrased, softened or ruled on.
- Contradictions are reported with weights (which seats, what evidence), never averaged away.
- Anything neither sourced nor human-confirmed stays `unverified` in the final document.
- Ties and value judgments route to the human with the trade stated plainly.
- Thin sections say `needs more research`, never padding.

**MoA judge (opt-in, not the default).** The default judge is one model, the strongest
reasoner available. For pillar calls only, the human may make the judge a MoA preset
(`provider: moa`, preset name as `model`). Requirements: the preset's aggregator differs
from every seat model and slot aggregator; its merge prompt preserves contradiction weights
and `unverified` tags (no averaging); one inner level only. Cost: one call per reference
model plus the merge, on top of the panel. Hermes plugin path only and unverified there;
`run_panel.py` keeps the judge a single model.

## Native cross-references (defer, do not reimplement)

- Citation mechanics and `unverified` ledger: `grounded-citations` skill.
- Conference papers and BibTeX: `arxiv` skill.
- Multi-model fanout mechanics: MoA docs (`docs/user-guide/features/mixture-of-agents`).
- Parallel seats: `delegate_task`. Prior thinking: any memory or notes recall tool you run
  (optional).

## Cost guidance (mode picker)

- Every mode 3 run: cap 12 seats x 4 slots, dry-run and state the call count first.
- Pillar piece or ambitious claim where shared blind spots are the risk: mode 3.
- Cross-domain synthesis the expert has not connected before: mode 2 minimum.
- Time-sensitive, news-driven, established territory: mode 1.
- No human available for checkpoints: mode 1 only. Modes 2 and 3 require the human.

## Packaging

- Plugin scaffold: `plugin.yaml` (no `requires_env`; Full-engine keys stay skill-level
  prerequisites so Light/Native install clean), `__init__.py` with `ctx.register_skill`,
  skill at `skills/storm-fusion-research/SKILL.md`, method docs folded to references.
- SKILL.md to Hermes HARDLINE: short description, human-first author, native tool names
  in backticks, no hardcoded model picks, no personal names in checkpoints.
- Listed in the Hermes plugin catalog (category: tools). The catalog pins a reviewed commit, so each new version
  needs a catalog update. Installing by `owner/repo` gets the latest.
- Not on Hermes: `docs/use-without-hermes.md` covers a copy-paste path and a standalone
  script (`run_panel.py`) that works with any OpenAI-compatible endpoint.

## Credits

Based on STORM by Shao et al., Stanford Oval Lab, NAACL 2024. Co-STORM, EMNLP 2024.
Reference implementation: `github.com/stanford-oval/storm` (31.5k stars). This adaptation:
`github.com/bmtrnavsky/storm-fusion-research-pipeline`. MIT.