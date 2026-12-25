# Use the panel without Hermes

You can run your first panel right now with any chat assistant and no install. Hermes gives
you a tool that runs the fanout for you. Everything else (the seats, the judge, the four human gates) works anywhere. Pick the
path that matches how you work.

`run_panel.py` carries the same grounding as the Hermes tool. With `--retrieval on` each
voice picks its own searches, reads only its own results, must cite `[S#]`, and `citations.py` rejects the
report if a marker or URL does not resolve to a retrieved source. A quote that is not in its
source loses its quotation marks and is tagged `(unverified)`. In the copy-paste
path you are the verifier: the prompt asks for sources, and you open them.

| Path | You need | Best for |
|------|----------|----------|
| A. Copy and paste | Any chat assistant | Trying the method, one-off decisions |
| B. `run_panel.py` | Python 3.9+, an OpenAI-compatible endpoint | Real multi-model fanout, repeatable runs |
| C. Your own agent | An agent framework | Wiring the panel into an existing workflow |

In every path, **you choose the models**. This repo never ships a default lineup, because
lineups go stale. See `skills/storm-fusion-research/references/storm-method.md` for how to
choose one.

## Path A: copy and paste

This is mode 1 (solo) or mode 2 (one chat per seat). It gives you viewpoint diversity but
not model diversity, which is still a real upgrade over asking one question one way.

**Step 1. Cast (gate 1).** Paste this, then edit the cast before moving on:

```
Question under review: <your question>

Propose the seats this question deserves. Size the panel to the problem: two seats for a
narrow technical call, up to a dozen for a broad societal issue. Include one skeptic and one
practitioner. For each seat give: name, what they care about, their 3 to 5 sharpest
questions, and why the seat matters. Do not answer the questions yet.
```

Approve, cut, or add seats. Seats you add yourself are the cast gate working, not failing.

**Step 2. Interview.** For each seat, in a fresh chat if you can (that is mode 2), paste:

```
You are the <seat name> seat on a perspective panel.
Seat brief: <what they care about>
Topic: <your question>
Answer these questions from this seat's viewpoint only:
- <question 1>
- <question 2>
Ground factual claims in retrievable sources and list them. Mark anything unsourced as
unverified. End with 3 to 5 key findings.
```

For mode 1, run the seats one after another in the same chat and say "now answer as the
next seat, ignoring what the previous seat concluded."

**Step 3. Validate (gate 2).** Read each seat report yourself. Correct what is wrong, add
what is missing. Anything that is neither sourced nor confirmed by you stays `unverified`.

**Step 4. Judge (gate 3).** Paste the validated reports into a chat, ideally with a
different and stronger model than the seats, and use:

```
You are the panel judge. Recommend, do not decide: the human makes the call.
Topic: <your question>

Seat reports:
<paste every report, labeled by seat>

Synthesize: consensus first, then contradictions WITH weights (which seats, what evidence,
never averaged away), then what stays unresolved or unverified. Ties and value calls go to
the human with the trade stated plainly.
```

You make the call.

If you ran more than one model, label every answer (P1-A is the first model's answer from the first
seat), leave the model names out, and add this to the judge prompt:

```
Compare each answer with your recommendation. List every answer once: agrees, agrees with
conditions, or disagrees, with one full sentence copied exactly from it. Do not paraphrase a
position, rebut it, or say who was right.
```

Check that every answer is there and that each quote is really in it. In this path you are the one
who stops the run.

**Step 5. Audit (gate 4).** Before you write anything up, paste the draft into a fresh chat:

```
You are an independent moderator auditing this draft. Check for: source-bias transfer
(leaning on one biased source), red herrings (connecting facts that are not related),
missing seats (viewpoints nobody consulted), and contradictions left unresolved. List
findings only. Do not rewrite.
```

Fix what it finds, then polish.

## Path B: the standalone script

`run_panel.py` runs mode 3 against any OpenAI-compatible chat endpoint. It uses the same
seat and judge prompts as the Hermes tool (it imports them from `panel.py`) and only the
Python standard library.

**1. Write the input file.** Same shape as the Hermes tool:

```json
{
  "topic": "Should a small DC add a second packing station before peak?",
  "seats": [
    {"name": "associate", "brief": "You pack boxes every shift.",
     "questions": ["Where does packing actually bottleneck?"]},
    {"name": "supervisor", "brief": "You own the shift plan and labor hours.",
     "questions": ["Does a second station pay back in one season?"]}
  ],
  "lineup": [{"model": "<model-a>"}, {"model": "<model-b>"}],
  "judge": {"model": "<judge-model>"}
}
```

Every seat runs across every model in `lineup`, then one judge call reads every answer. Use the
model IDs your provider documents.

**2. Point it at an endpoint and run it.**

```bash
export STORM_API_KEY=...        # or the env var named by --api-key-env
python run_panel.py panel.json --base-url https://<your-provider>/v1 --out result.json
```

To give every voice live research, set `STORM_SEARCH_PROVIDER` and `STORM_SEARCH_URL` first
([search setup](reference.md#search-setup)).

Any provider that speaks the OpenAI chat-completions format works, including hosted
routers and local servers. Local servers usually need no key, and the script then sends no
auth header.

With `--out result.json` the script saves the JSON, writes `result-brief.md` and
`result-appendix.md` beside it, and prints the brief. Without it, the JSON goes to the screen with
the brief in `report` and the appendix in `appendix`.

**The decision brief.** On by default. Settings go in the panel file, and most have flags:

```json
{"importance": "standard", "question_type": "decision", "max_minutes": 20, "brief": true}
```

- `--importance quick|standard|deep` sets the length. Over the target is a warning, not a stop.
- `--max-minutes N` limits the whole run (default 20). Answers already paid for are kept.
- `--accept-model ASKED=ANSWERED` accepts your endpoint's other name for a model. Without it, an answer
  that names a different model stops the run. A judge under another name is a warning, and an endpoint that
  names no model is noted in the appendix.
- `--no-brief` returns the judge's free-form synthesis, with no dissent check.
- `"question_type": "research"` reports findings and weak spots in place of pros and cons.
- `"engine": true` on a slot marks an endpoint that merges several models internally. It
  counts as one voice. OpenRouter Fusion is detected without it.
- `--max-parallel N` sets how many calls run at once (default 6, or a quarter of the
  answers when that is more, up to 16). Lower it if your provider
  returns rate-limit errors.
- With retrieval on, a quote that is not in its source loses its quote marks and is tagged
  `(unverified)`. An invented source still stops the run.
- `--answers result.json` reuses the raw answers from an earlier `run_panel.py` result, so only the judge
  call is made. The topic, seats and lineup have to match.

**Nested fanout (a mini mixture of agents).** A lineup slot can ask several reference
models. Each one is its own voice:

```json
{"moa": {"reference_models": [{"model": "<a>"}, {"model": "<b>"}],
         "aggregator": {"model": "<merge-model>"}}}
```

The aggregator is only used with the brief off. Then it merges its slot in prose as before, and the inner answers are
saved under `inner_answers`.

This is the script's own stand-in for Hermes MoA. It does not call Hermes presets (those are
presets under the top-level `moa` key, used as `provider: moa` with the preset name as `model`, plugin path only). One level
only, and the aggregator should be a different model from the judge when you can.

**Useful options**

- `--dry-run` prints every prompt, the planned model/endpoint/key-var table,
  and the call count. Run this first to see what each seat will be asked,
  where each key goes, and to catch typos in the cast before you spend money.
- `--model <id>` uses one model for every seat and the judge (a mode 2 style run).
- A lineup slot can carry its own `base_url` and `api_key_env`, so one panel
  can span several providers -- but slot endpoints are **disabled by default**.
  Unlock them with `--allow-slot-endpoints`, optionally narrowed with
  repeatable `--allow-endpoint PREFIX` (also `STORM_ALLOW_ENDPOINTS`,
  comma-separated). The `api_key_env` name must start with `STORM_` (anything
  else is refused), so a panel file can never point at an unrelated secret
  such as `OPENAI_API_KEY` or `AWS_SECRET_ACCESS_KEY`.
- A key is only sent to an endpoint it is bound to: the default pair (default
  endpoint <-> default key) plus explicit `--endpoint-key PREFIX=ENV` bindings
  (also `STORM_ENDPOINT_KEYS`, comma-separated). A slot that points at a
  different endpoint without its own explicit `api_key_env` is refused, so the
  default key never silently follows a slot's `base_url` somewhere unexpected.
- Transport hygiene is enforced: only `https://` endpoints, except plain
  `http://` to loopback hosts (`localhost` / `127.x` / `::1`) with
  `--allow-http-loopback`. URLs with embedded credentials and non-http schemes
  (`file://` etc.) are refused, auth headers are never forwarded across
  redirects, and redirects themselves are refused instead of followed.

> [!WARNING]
> A slot's `base_url` receives that slot's key as a Bearer token. Only run
> panel files you trust, and only point slots at endpoints you trust.
- `--temperature`, `--max-tokens`, `--timeout` pass through as expected.

**What it does not do.** It runs the interview and the judge only. You still hold the gates:
approve the cast before you run it, read the raw seat reports (the result's
`seat_reports`) before you trust the verdict, and run the audit
step from Path A on whatever you write up. If a model call fails or an answer is not accounted for, the script stops
with a clear error, writes no `--out` file, and prints the raw answers it already has as JSON. It never swaps in another model for you.

## Path C: your own agent

If you already run an agent framework, you do not need either path above. Reuse the pieces:

- `brief.py` has the judge prompt, its JSON schema, the checks that stop a run, the brief and the
  appendix. It makes no model calls.
- `panel.py` has the seat prompt, and the older judge prompt used when the brief is off.
  Only `make_panel_handler` touches Hermes (`ctx.llm`). The prompts and schema are plain
  Python.
- `skills/storm-fusion-research/SKILL.md` is the procedure. Most agent frameworks can load
  a markdown skill as instructions as-is, since it names tools generically.
- Keep the gates. The method falls apart without a human at the cast, validation, verdict,
  and audit steps.

## Costs, in plain terms

With retrieval on, a mode 3 run makes two calls per answer (`seats x models` answers) and one judge call.
Two seats and three models is thirteen calls. Twelve seats and four models is ninety-seven. With retrieval off
it is seven and forty-nine. Twelve by four is the cap for plain slots: max
12 seats x 4 slots per run. Run `--dry-run`, count the calls it prints, and state the count
before any live run.

If a slot points at a Fusion or MoA style endpoint, that slot fans out again behind the
scenes. Multiply by the inner model count, and add the engine's own merge call per slot.
`--dry-run` counts that slot as one call, because it cannot see inside the engine.
