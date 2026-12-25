# STORM Fusion Spec: Grounded AI Research Panel with AI Citation Verifier (v0.7.0)

Human-gated perspective panel. One question, several seats, one judge, one human.
Stanford STORM asks how to write the article; this multi-model research panel asks
how to make the call. An AI citation verifier grounds every report in retrieved
sources, and the human keeps every decision.

No model names appear here by design: you pick engines and lineups every run.

## Modes

**Mode 1 Solo:** 2-4 seats, one model role-plays sequentially. Diversity from POV only.
No keys. Routine questions and established territory.

**Mode 2 Native panel:** 2-12 seats, one `delegate_task` subagent per seat in parallel.
Diversity from POV only. No keys. Your model pick runs throughout.

**Mode 3 Full panel:** 2-12 seats, each seat its own fanout (OpenRouter Fusion or Hermes
MoA: presets under the top-level `moa` key, used as `provider: moa` with the preset name as
`model`; lineup chosen by you). Diversity from POV times models. Engine key required.
Pillar pieces, ambitious claims, shared-blind-spot risk. Cap 12 seats x 4 slots; `--dry-run`
prints the plan and the call count first.

## The decision brief

One judge call reads every answer from every seat and writes the brief: answer, pros and cons, one
section per point of view, who disagreed and why, what nobody knows. Each answer is marked agrees,
agrees with conditions, or disagrees, and code quotes the model's own words. An answer that is not
accounted for stops the run. So does an answer that names a model you did not pick. Length follows the
number of points of view and `importance`. Full answers go in an appendix file. An outside engine
is one voice with its inner dissent not visible. On by default; `brief: false` turns it off.
Details: `PANEL-SPEC.md`.

## Gates (you decide, judge recommends)

1. Cast: orchestrator proposes seats and count from complexity, you approve or amend.
2. Validation: seat answers checked pre-curation, only validated findings proceed.
3. Verdict: judge recommends and accounts for every answer, you make the call.
4. Audit: moderator sweeps bias transfer, red herrings, missing seats, open contradictions.

## Grounding

With retrieval on, each voice picks its own searches, reads its own pages and cites them as
`[S#]`. Voices never share a source list. The verifier checks each report before you see it: markers resolve to
retrieved sources, URLs come from the retrieved set, and quotes align to retrieved
text word for word. It advises on grounding; you make the call.

## Pipeline

Cast -> retrieve -> interview (per mode) -> validation -> decision brief (mode 3) -> outline -> draft writing ->
moderator audit -> polish. Thin sections say `needs more research`. Full procedure:
`skills/storm-fusion-research/SKILL.md`. Design spec: `PANEL-SPEC.md`.

## Native cross-references

Citations: `grounded-citations`. Papers: `arxiv`.
Fanout mechanics: Hermes MoA docs. Prior thinking first: your memory or notes recall tool,
if you have one.

## License

MIT.

## Credits

Based on STORM by Shao et al., Stanford Oval Lab, NAACL 2024.
Co-STORM collaborative extension, EMNLP 2024.
Reference implementation: github.com/stanford-oval/storm
Adaptation: github.com/bmtrnavsky/storm-fusion-research-pipeline
