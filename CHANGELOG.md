# Changelog

All notable changes to this project. Newest first.

## Unreleased (0.7.1)

- The Hermes tool now honors the configured search provider (`search_provider`, `search_url`, `search_api_key`)
  even when Hermes provides `dispatch_tool`. With no provider configured it keeps using Hermes' `web_search` and
  `web_extract`. A misconfigured provider still fails closed without calling Hermes.
- Web research is now opt-in in the Hermes tool. Pass `retrieval: true` to turn it on; absent or false means no
  research, and every claim is marked unverified. `run_panel.py --retrieval auto` is unchanged.
- `run_panel.py` now reads a panel file or `--answers` file saved with a byte-order mark. Windows PowerShell and
  older Notepad add one, and it used to stop the run with a raw traceback.
- The README opens with a terminal demo. Every line is real output (see `docs/terminal-demo.md`).

## 0.7.0 (2026-12-24)

**Every voice does its own research again.** The method always said each seat runs its own searches. Since
November 2026 the tool had pooled every search into one list and shown it to every model, so four models
answered from the same pages. On both paths, each voice now picks its own searches, reads its own pages and cites
only those. The appendix shows what each one looked up and how much their reading overlapped. This adds one
model call per answer. `context` carries facts from the human. There is no option for a shared list.

**The decision brief.** Minor version, because the judge prompt and the default report changed. Panel
files, tool arguments and result fields from 0.6 still work.

- One judge call reads every answer and writes the whole brief, always in this order: answer, pros and
  cons, one section per point of view, who disagreed and why, what nobody knows. Both paths use the
  same code, `brief.py`. The call count is seats x models x 2 + 1 with research on, and seats x models + 1 without.
- Every answer is marked agrees, agrees with conditions, or disagrees. The run stops if one is missing,
  unknown or counted twice.
- Dissent is quoted, never paraphrased. Code finds each quote in the saved answer and prints the whole
  sentence, after the model's own closing line. Every model's closing line is in the brief, whatever
  group the judge put it in. Dissent that could change the decision is in the brief.
  The rest is named there and quoted in the appendix.
- With one model, the brief reports where the points of view conflict. Calling that consensus stops the
  run. Fusion, Hermes MoA presets and slots marked `engine: true` count as one voice with inner dissent
  not visible.
- `importance` (`quick`, `standard`, `deep`) and the number of points of view set the length. Over the
  target is a warning.
- Full answers, every objection and the sources go in an appendix file. The Hermes tool saves it in the
  profile's plugin data folder. `run_panel.py --out` writes it beside the result.
- One time limit for the whole run, `max_minutes` (default 20). The result has the time per stage, the
  word count and the calls.
- Every voice closes with its own `BOTTOM LINE:` and `OBJECTIONS:` lines.
- Research questions (`question_type: research`) get findings and weak spots.
- New settings: `brief`, `importance`, `max_minutes`, `max_parallel`, `question_type`, `backups`, `engine`,
  and flags `--no-brief`, `--importance`, `--max-minutes`, `--max-parallel`, `--answers`.
- New result fields: `report`, `brief_path`, `appendix_path` or `appendix`, `length`, `accounting`,
  `timing`, `warnings`, `attempts`, `topic`, `synthesis_usage`, and `pov`, `voice`, `engine` on each seat
  report. Failed runs keep every complete answer, and mark one that failed the citation check `rejected`.
- `run_panel.py --answers FILE` replays raw answers saved by `run_panel.py`.
- `--dry-run` prints one total, the time limit and the length target. That line changed from "Calls this
  run" to "Total calls".
- The default judge budget grows by 1,024 tokens for each answer after the fourth.
- Fixed: a `moa` slot in `run_panel.py` failed every run with "not enough values to unpack",
  after paying for the calls. Its reference models are now voices, and their answers are saved.
- Fixed: Hermes gives a plugin call 30 seconds by default, too short for reasoning models. The tool now
  asks for 480 (`timeout` changes it), and 600 for the judge.
- Hermes may fall back to another model on an error. That answer is now thrown away. Slots can list
  `backups`, the same model through other providers. With none, a stalled or swapped call is tried once
  more, then the run stops.
- Long answers are streamed on Hermes. In a live 12 x 4 run, a provider's gateway cut off six answers
  that had sent nothing back for about two minutes (HTTP 524). `run_panel.py` does not stream yet, so a
  gateway like that can still cut off its long answers.
- On Hermes, an answer that fails the citation check is asked for once more before the run stops. One stray
  bracket had stopped a live run of 48. The check itself is unchanged, the first answer never reaches the
  judge, and it is kept in `refused_answers`. `run_panel.py` still stops at the first failure.
- One run may ask again for at most a quarter of its answers (at least 2), so a hostile page cannot double
  the bill.
- A heading under an `OBJECTIONS` line no longer hides the objection, and early objections are not cut short.
- A quote from a list, a nested list or a block quote comes with the line it hangs from, colon or not.
- Everything the Hermes tool returns is cleaned of characters that hide or reorder text.
- Voices are told that square brackets are only for `[S#]` markers.
- Answers run side by side. `max_parallel` sets the limit (default 6, or a quarter of the answers when
  that is more, up to 16).
- Changed: a quote in a seat answer that is not in its source used to stop the run. Code now takes the
  quote marks off, tags it `(unverified)` when it was pinned on a source, and changes no other word.
  Invented sources, URLs and missing citations are still never accepted, and neither is a bad quote in the
  judge's own text.
- Changed: a judge reply that repeats a JSON key is refused, on both paths.
- Changed: `run_panel.py` stops on an empty seat answer, as the Hermes path already did.
- Security, from an independent review of this build:
  - An `--answers` file can no longer turn the citation check off, and every replayed answer is checked
    again. Malformed files are refused.
  - Model and web text in the brief and appendix cannot carry control characters, hidden or reversed text,
    links, images or HTML. The only links are to the run's own sources.
  - The Hermes tool now enforces the 12 x 4 cap before any call. `allow_large` lifts it for one run.
  - Up to three backups per slot, provider and model only. Backups stop once the run is lost.
  - Errors, logs and `attempts` have tokens and URL passwords removed. Endpoints with control characters or
    `..`, and search URLs with a user name, are refused.
  - Crafted text can no longer stall the closing-line reader, and source text is normalized once per run.
- From a second review of this build:
  - A quote is never cut from the words that turn it around: line breaks, abbreviations and list items no
    longer drop a leading "never" or "do not".
  - An objection followed later by "none" is kept, and an answer counted as agreeing that also objected is
    named in the brief.
  - `run_panel.py` refuses an answer that names a different model (`--accept-model` allows an alias), and
    a reply that names no model: `run_panel.py` says so in the appendix, and the Hermes tool refuses it.
  - "The panel agrees" and similar wording count as false consensus. An old-format judge reply must name
    every seat exactly once. With one seat there is only one answer it can mean, so the name is not checked.
  - The answers file cannot switch the citation check off under `--retrieval auto` either.
  - Hidden characters, forged sections and fake answer blocks are blocked in source addresses, model names,
    seat cards and titles. Error text drops more kinds of key.
  - A `moa` fanout counts toward the 48-answer cap on both paths. Search results are bounded, web addresses only, and cached per
    service. Searches count against the time limit. Malformed panel files are refused before any call.
  - Saved files are private to your user and never replace an existing file.
- Fixed: a site name that starts like a marker, such as `[s2bianalytics.com]`, was read as a broken citation.
- Fixed: `produce[s]`, an editor's bracket inside a word, was read as a broken citation and stopped the run.
- README: the two example commands used a `--panel` flag that does not exist.
- `evals/planted_dissent.py`: ten planted-objection cases, old path against new, blind packet.

## 0.6.4 (2026-12-23)

Catalog review follow-up (NousResearch/hermes-agent#173437). Search credentials
now resolve per profile: the plugin path reads `STORM_SEARCH_API_KEY` through
`agent.secret_scope.get_secret` instead of `os.environ`, and the search provider
and address come from the plugin's settings (`search_provider`, `search_url`)
with this profile's scoped env as fallback. `plugin.yaml` declares those settings
(the key as an optional secret) plus `llm.provider_override` next to
`llm.model_override`. The search cache moves into the profile's plugin data
folder instead of `.storm-cache` in the working directory. Truncation checks no
longer rely on a `finish_reason` attribute Hermes results do not carry: an output
token count at the passed cap counts as cut off too. 287 tests green.

## 0.6.3 (2026-11-08)

Packaging fix. Installed as a Hermes plugin, the package imported `citations`,
`panel`, and `retrieval` as bare top-level modules and failed registration with
`No module named 'citations'`. `panel.py` and `run_panel.py` now import
package-relative when loaded as a package and fall back to top-level imports when
run as scripts or from the test suite, the same pattern `__init__.py` already used.
0.6.2 shipped this defect. 261 tests green.

## 0.6.2 (2026-11-08)

Release of everything built since 0.6.1. Live runs now compose each seat query
topic-first through `retrieval.compose_query`, and a marker wrapped in brackets or
parentheses (`([S1])`) range-checks as the marker it is instead of failing on
delimiters alone. README leads with the verifier as advisor, keeps the install and
enforcement contract the label tests pin, and states the fail-closed rule: a seat
report that fails grounding raises `CitationError`. 261 tests green.

## 0.6.1 (2026-11-04)

Tighter quote grounding in the verifier: dash spelling variants resolve to one word,
markdown-wrapped URLs resolve to their source, and `www.` spellings match bare hosts.
Seat search queries now compose topic-first inside a 120-character budget, and the
keyless adapter retries a quiet page before it reports back. 253 tests green.

## 0.6.0 (2026-11-04)

**Grounded runs: retrieval in the loop, with an AI citation verifier guarding it.**

`citations.py` is the advisor. When retrieval is on, each seat report and judge synthesis
is checked against retrieved sources before you see it: markers, URLs, and quotes,
word-aligned.

- `retrieval.py` searches a real backend per seat -- SearXNG-compatible JSON, Brave, or
  DuckDuckGo -- with top-k per seat and an on-disk cache, so the same query costs one
  search. Standard library only. Configuration is environment-only
  (`STORM_SEARCH_PROVIDER`, `STORM_SEARCH_URL`, `STORM_SEARCH_API_KEY`, `STORM_CACHE_DIR`).
- Citation markers are read the way models actually write them: varied spacing, page
  locators, labels and `and`/`or` connectives all parse as citations and are then
  range-checked.
- URL extraction covers the forms models emit, including schemeless hosts, IDN spellings
  and protocol-relative paths; punctuation and filenames are not mistaken for hosts.
- Quote grounding is word-aligned: a quote must appear in the text a retrieved source
  carries, on word boundaries, so a partial-word coincidence does not count as support.
- Verifier evaluation is a closed labeled ledger plus an independent held-out set labeled
  from a different domain. Result: precision and recall 1.0.
- Endpoint and key hardening in `run_panel.py` (Opus audit). Slot `base_url` overrides are
  opt-in (`--allow-slot-endpoints`, narrowable with `--allow-endpoint PREFIX` or
  `STORM_ALLOW_ENDPOINTS`). Keys stay bound to their endpoints, `https://` only
  (loopback `http://` needs `--allow-http-loopback`), and `--dry-run` prints
  the planned model/endpoint/key-var table before any live run. Caps
  (12 seats x 4 slots, 4 MoA refs) apply on every path, live runs included.
- Suite: 199 tests, green.

## 0.5.0 (2026-10-12)

**Model-agnostic and usable outside Hermes.**

- The method doc is rewritten without model names. It now explains how to choose a lineup:
  spread lineages, strongest judge, judge different from the seat models, a pre-run checklist.
- Nested fanout is documented. A mode 3 lineup slot can itself be a Fusion or MoA call. The
  cost math is seats x slots x inner models, plus a merge per slot and one judge call.
- Cost docs carry a cap (12 seats x 4 slots per run) and a dry-run gate: count calls first.
- MoA judge documented as opt-in for pillar calls only; the default stays one strongest
  reasoner. MoA wording unified: presets under the top-level `moa` key, used as
  `provider: moa` with the preset name as `model`.
- `references/storm-operational-improvements.md` is marked PARKED.
- `run_panel.py` is new: a standard-library script that runs mode 3 against any
  OpenAI-compatible endpoint. Flags include `--dry-run` (prints prompts and the call count),
  `--model`, and `--out`.
- `run_panel.py` supports a mini-MoA slot (`reference_models` plus an `aggregator`, one level).
- The Hermes plugin gives clearer error hints: consent, MoA preset, or unreachable model.
  It never swaps in a different model on failure.
- Setup docs add the optional `allowed_providers` / `allowed_models` limits and the
  `provider: moa` slot.
- New guides: `docs/use-without-hermes.md` (chat paste, script, own agent) and
  `docs/use-in-other-tools.md` (Claude Code, Codex, OpenCode, OpenWork, Pi).
- Removed the LinkedIn post. Removed hardcoded model names from the sample research notes and
  the operational-improvements doc. Fixed stale status text and made `hindsight_recall` and
  `llm-wiki` optional or removed.

## 0.4.0 (2026-09-23)

**Panel v2.**

- Vocabulary changed: POV is now seat, tier is now mode, fuser is now judge.
- Added the `storm_run_panel` tool and the Hermes plugin scaffold.
- Added diagrams and a social preview card, plus an attribution fix.

## 0.3 and earlier

- A fixed four-model panel with a separate fusing model. The sample research reports in
  `sample-research/` were produced with this version.
