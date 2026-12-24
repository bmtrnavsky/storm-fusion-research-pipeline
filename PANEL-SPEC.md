# Storm Panel Spec v2: Human-in-the-Loop Perspective Panel

**Status:** implemented in v0.4.0 (skill plus `storm_run_panel` tool); grounded runs since
v0.6.0. Retrieval and a citation verifier are part of the loop: each seat retrieves its own
sources, cites them as `[S#]`, and the verifier checks every marker, URL, and quote
against retrieved sources before you see the report. **Parent:** Stanford STORM (Shao et al., NAACL 2024)
and Co-STORM (EMNLP 2024); the results in their papers are theirs, not this repo's.
**Repo:** `bmtrnavsky/storm-fusion-research-pipeline`. **Version:** 0.7.0.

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
aggregator synthesizes inside the engine, so STORM sees one voice. STORM's own merge writes
the POV page across voices. The panel judge synthesizes across POVs.

**Nested fanout.** Mode 3 can fan out twice. The outer fanout is seats x lineup slots. A
slot may itself be a Fusion or MoA call, which fans out again to its own models and merges
them before returning one answer. That answer is one voice, and its inner dissent is not
visible. Calls per run: seats x slots x inner models, plus one inner merge per engine slot,
plus one POV merge per seat with more than one voice, plus the judge. Hermes MoA allows one inner level only (a preset's
aggregator cannot be another MoA preset). A MoA preset as a slot
(`provider: moa`) is unverified on the plugin path, so list the preset's
reference models as separate slots.

A `moa` block in a `run_panel.py` panel file is different: STORM runs it, so each reference
model is its own voice on the POV page and nothing is hidden. Its aggregator is only used with
POV pages off. The Hermes tool refuses a `moa` block when pages are off.

**Cap and dry-run gate.** Max 12 seats x 4 slots per run (48 seat calls before inner models). Run `python run_panel.py <panel.json> --dry-run` first (on the plugin path, count by hand: seats x slots x inner models, plus a merge per engine slot, plus one POV merge per seat with more than one voice, plus the judge) and state the call count to the human before any live run.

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

## POV pages

Goal: when several models answer from one POV, no objection disappears before the human
reads the report. Code lives in `pov_pages.py` and is shared by both paths.

**Voices.** Every model that answers for a seat is a voice, labeled Voice A, Voice B, and so
on in lineup order. The merge and judge prompts carry labels only. Model IDs that a voice
writes are swapped for placeholders in those prompts, unless the question names that model, and
code puts the original words back in the replies. Two
slots with the same model are two voices.

**Merge.** One call per seat with more than one voice. It returns positions, recommendation,
pros and cons (or findings and weak spots), and dissent. Code assigns dissent IDs: `P2-B1` is
POV 2, Voice B, first objection. A claim with no valid `[S#]` marker is marked unverified by
code, whatever the merge wrote.

**Judge.** Reads the pages, or the raw answer for a POV with one voice. Same order. It
returns `carried_dissent` (IDs) and `pov_dissent` (POVs that disagree with its
recommendation, which get IDs like `P3-POV1`). Code restores the original dissent text by ID.

**Stops the run** (code in the result):

| Code | Cause |
|---|---|
| `missing_voice`, `unknown_voice`, `duplicate_voice` | positions do not list each voice exactly once |
| `missing_dissent` | a voice or POV disagreed with no dissent entry |
| `empty_dissent` | a dissent entry has no alternative or no reason |
| `missing_pov`, `unknown_pov`, `duplicate_pov` | the judge's positions do not list each POV exactly once |
| `dropped_dissent`, `unknown_dissent` | the judge's IDs do not match the pages |
| `citation_mismatch` | a page or verdict fails the marker, URL or quote check |
| `invalid_page`, `invalid_judge_json` | the reply is not a usable page or verdict, or repeats a JSON key |

A stopped run still returns every complete raw answer and finished page. An answer that failed
the citation check is marked `rejected`. An answer cut off by its token limit is not kept. Save the JSON from
`run_panel.py` and pass it back with `--answers` to retry the merge and judge without paying again,
once every voice has answered.

**What code cannot check.** Whether the merge model read a voice correctly. The backstop is
each voice's own closing `OBJECTIONS:` line, copied to the report word for word and turned
into a dissent entry if the merge listed none for that voice. A voice that skips the line is
named, and its whole answer is quoted at the end of the report. What is left: a voice that
writes "none" while objecting in its body, and a merge that misses it.

**One voice.** One model: "one model, no dissent possible." Outside engine: one voice, inner
dissent not visible. Neither is ever reported as agreement. If that voice stated an objection,
it gets an ID like any other. If the judge answers such a run in
the old format, the run is accepted and the report says POV disagreement was not checked.

**Swapped models.** Hermes can answer with a fallback model after an error. That answer is thrown
away. A slot, the merge and the judge can each list `backups`: the same model through other
providers, tried in order when a call fails, stalls past `timeout` (300 seconds), or comes back
from a different model. If every route fails the run stops with `model_swapped`,
`call_timeout` or `model_unavailable`. A date stamp after the same name is not a swap. Outside
engines are exempt, because they choose their own models. `run_panel.py` calls your endpoint
directly and does not check which model a router used.

**Speed.** All answers run together, then all merges, then the judge, `max_parallel` at a time
(default 6). After a failure, calls still waiting are not started.

**Quotes that do not check out.** In a voice's answer, code takes the quote marks off and changes
no word. A phrase pinned on a source that does not contain it is tagged `(unverified)`, and the
merge and judge see that tag. The original is kept in `original`, the phrases in `failed_quotes`,
and the report gives the count. No model is asked to rewrite an answer, because a rewrite can
drop an objection. An invented source or URL still stops the run, and so does a bad quote in a
POV page or the verdict.

**Off switch.** `pov_pages: false` or `--no-pov-pages` restores the previous judge prompt
unchanged, and the report says dissent was not checked.

## Judge rules (the piece Stanford lacks)

- The judge **recommends, the human decides.** The judge never closes a contested call.
- Every dissent ID is carried forward. The judge never softens, rebuts or rules on a dissent.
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
- Status: [x] plugin scaffold and tool shipped in v0.4.0. [ ] `hermes plugins validate` pass.
  [ ] tagged release. [ ] catalog PR (category: tools). Tick these off as they land.
- Not on Hermes: `docs/use-without-hermes.md` covers a copy-paste path and a standalone
  script (`run_panel.py`) that works with any OpenAI-compatible endpoint.

## Credits

Based on STORM by Shao et al., Stanford Oval Lab, NAACL 2024. Co-STORM, EMNLP 2024.
Reference implementation: `github.com/stanford-oval/storm` (31.5k stars). This adaptation:
`github.com/bmtrnavsky/storm-fusion-research-pipeline`. MIT.