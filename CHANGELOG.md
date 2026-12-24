# Changelog

All notable changes to this project. Newest first.

## 0.7.0 (proposed, not released)

**POV pages: no objection disappears before you read the report.** Minor version, because new
runs make extra calls by default and the judge prompt changed. Panel files, tool arguments and
result fields from 0.6 still work.

- When more than one model answers from a seat, one merge call writes a POV page: positions,
  recommendation, pros and cons, dissent. Research questions get findings and weak spots. Both
  paths use the same code, `pov_pages.py`.
- The merge and judge see "Voice A, Voice B". Code maps model names back afterward.
- The judge reads the pages, carries every dissent ID, and adds any POV that disagrees with it.
  Code restores the original dissent wording.
- The run stops on a missing, unknown or repeated voice, a disagreement with no dissent entry,
  an empty dissent, a dropped dissent ID, or a page that fails the citation and quote checks.
- Every voice is asked to close with its own `OBJECTIONS:` line. Code copies it to the report,
  and adds a dissent entry when the merge listed none for that voice. A voice that skips the
  line is named, and its whole answer is quoted in the report.
- A judge or merge reply that repeats a JSON key is refused, on both paths.
- New `report` field, readable text in the order recommendation, pros and cons, dissent.
  `run_panel.py --out` prints it.
- One model in a seat reports "one model, no dissent possible." Fusion, Hermes MoA presets and
  slots marked `engine: true` count as one voice with inner dissent not visible.
- Settings: `pov_pages`, `merge`, `question_type`, `--no-pov-pages`, `--merge-model`.
- `run_panel.py --answers FILE` replays raw answers saved by `run_panel.py`.
- `--dry-run` counts merge calls and prints one total. That line changed from "Calls this run"
  to "Total calls".
- New result fields: `pov_pages`, `merge`, `topic`, `synthesis_usage` (merge and judge tokens
  and seconds), and `pov`, `voice`, `engine` on each seat report. Failed runs keep every complete
  answer, and mark one that failed the citation check `rejected`.
- Fixed: a `moa` slot in `run_panel.py` failed every run with "not enough values to unpack",
  after paying for the calls. Its reference models are now voices, and their answers are saved.
- Fixed: Hermes gives a plugin call 30 seconds by default, too short for reasoning models. The
  tool now asks for 240 (`timeout` changes it).
- Hermes may fall back to another model on an error. That answer is now thrown away. Slots can
  list `backups`, the same model through other providers. If none works, the run stops.
- Calls run side by side: all answers, then all merges, then the judge. `max_parallel` and
  `--max-parallel` set the limit (default 6).
- Changed: a quote in a seat answer that is not in its source used to stop the run. Code now takes
  the quote marks off, tags it `(unverified)` when it was pinned on a source, and changes no other
  word. Invented sources, URLs and missing citations still stop the run, and so does a bad quote
  in a POV page or the verdict.
- Changed: `run_panel.py` stops on an empty seat answer, as the Hermes path already did.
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
