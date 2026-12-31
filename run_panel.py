#!/usr/bin/env python3
"""Run a storm panel without Hermes, against any OpenAI-compatible chat endpoint.

Same input shape as the ``storm_run_panel`` tool (topic, seats, lineup, judge) and the same
seat and judge prompts, imported from panel.py so the two never drift apart. Standard
library only.

There is no "active model" outside Hermes, so every model is named explicitly: either in
the input file (``lineup`` and ``judge``) or with ``--model`` for one model everywhere.
This script never picks a model for you.

Examples:
    python run_panel.py panel.json --base-url https://openrouter.ai/api/v1
    python run_panel.py panel.json --base-url http://localhost:11434/v1 --model <local-model>
    python run_panel.py panel.json --dry-run     # print the prompts, call nothing

A lineup slot can also be a mini mixture-of-agents (nested fanout). Instead of one model,
give it reference models and an aggregator, mirroring Hermes MoA naming:

    {"moa": {"reference_models": [{"model": "<a>"}, {"model": "<b>"}],
             "aggregator": {"model": "<merge-model>"}}}

The script asks every reference model the seat's question, and each one is a separate voice.
The aggregator is only used with the brief off. One level only, like Hermes MoA. This is a
local stand-in: it does not call Hermes presets (run the Hermes plugin for those).

The decision brief (on by default): one judge call reads every answer and writes a brief:
answer, pros and cons, one section per point of view, who disagreed and why, what nobody
knows. The judge never sees model names. The run stops if an answer is not accounted for.
--importance quick|standard|deep sets the length. For a research question, set
"question_type": "research" to get findings and weak spots in place of pros and cons. Turn the
brief off with "brief": false or --no-brief.

--out FILE.json also writes FILE-brief.md and FILE-appendix.md. The appendix holds every
answer in full, every objection and the sources.

--answers FILE replays the raw answers saved in an earlier run_panel.py result, so only the
judge call is made.

Endpoint and key come from --base-url / STORM_BASE_URL and the env var named by
--api-key-env (default STORM_API_KEY). The env var name must start with STORM_
(anything else is rejected) so a panel file can never name an unrelated secret
like OPENAI_API_KEY or AWS_SECRET_ACCESS_KEY and have its value sent to a
third-party endpoint.

A lineup slot can override either with its own "base_url" and "api_key_env"
(same STORM_ rule), which lets one panel span several providers -- but slot
endpoints are DISABLED by default and must be unlocked by the operator with
--allow-slot-endpoints (optionally narrowed with repeatable --allow-endpoint
prefixes). A non-empty key is only ever sent to an endpoint it is bound to:
the default pair (default endpoint <-> default key env) plus explicit
--endpoint-key PREFIX=ENV bindings. In particular a slot that points at a
different endpoint without its own explicit api_key_env is refused, so the
default key can never silently follow a slot's base_url somewhere unexpected.

> [!WARNING]
> A slot's `base_url` receives that slot's key as a Bearer token. Only run
> panel files you trust, and only point slots at endpoints you trust.

Transport hygiene: only https:// endpoints are accepted, except plain http://
to loopback hosts (localhost / 127.x / ::1) with --allow-http-loopback.
URLs with embedded credentials (userinfo) and non-http schemes (file:// and
friends) are refused. Authorization is sent as an unredirected header and the
client refuses redirects instead of replaying the request elsewhere, so a key
is never forwarded to a redirect target.

Runs are capped at 12 seats x 4 slots (4 reference models per MoA slot).
A run has one limit for its whole length, 20 minutes unless --max-minutes says otherwise.
--dry-run prints every prompt plus the planned model/endpoint/key-var table and calls nothing.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

if __package__:
    from . import brief as pov
    from . import research as own
    from .parallel import CallTimeout, Clock, RunTimeout, bounded, check_parallel, run_jobs
    from .panel import (
        JUDGE_DEFAULT_MAX_TOKENS,
        JUDGE_TIMEOUT_SECONDS,
        MIN_JUDGE_MAX_TOKENS,
        SEAT_SCHEMA,
        PanelError,
        _judge_prompt,
        _seat_prompt,
        check_answer,
        check_answers,
        check_seconds,
        check_shape,
        finish_panel,
        judge_budget,
        parse_panel_json,
        resolve_budgets,
    )
    from .retrieval import RetrievalError, Source, check_top_k, compose_query, make_retriever, redact
else:  # run as a script (python run_panel.py) or imported top-level by tests
    import brief as pov
    import research as own
    from parallel import CallTimeout, Clock, RunTimeout, bounded, check_parallel, run_jobs
    from panel import (
        JUDGE_DEFAULT_MAX_TOKENS,
        JUDGE_TIMEOUT_SECONDS,
        MIN_JUDGE_MAX_TOKENS,
        SEAT_SCHEMA,
        PanelError,
        _judge_prompt,
        _seat_prompt,
        check_answer,
        check_answers,
        check_seconds,
        check_shape,
        finish_panel,
        judge_budget,
        parse_panel_json,
        resolve_budgets,
    )
    from retrieval import RetrievalError, Source, check_top_k, compose_query, make_retriever, redact



def json_hint(schema):
    return (
        "\n\nReturn ONLY one JSON object, with no prose and no code fences, matching this "
        "schema:\n" + json.dumps(schema)
    )


JSON_HINT = json_hint(SEAT_SCHEMA)

KEY_ENV_PREFIX = "STORM_"
USER_AGENT = "storm-panel/0.5"
COMMANDCODE_SESSION_HEADER = "CommandCode-Session-Id"
# One stable id per run: CommandCode's Provider API requires the header on every request.
_PANEL_SESSION_ID = f"moa-{uuid.uuid4().hex}"


def _commandcode_session_headers(base_url):
    """Send a session id to CommandCode's own hosts; nowhere else (the destination decides)."""
    host = (urllib.parse.urlsplit(base_url).hostname or "").strip().lower()
    if host == "commandcode.ai" or host.endswith(".commandcode.ai"):
        return {COMMANDCODE_SESSION_HEADER: _PANEL_SESSION_ID}
    return {}


def resolve_key_env(name):
    """Validate an api_key_env name and return the key value."""
    if not isinstance(name, str) or not name.startswith(KEY_ENV_PREFIX):
        raise ValueError(
            f"Refusing api_key_env {name!r}: the env var name must start with "
            f"{KEY_ENV_PREFIX!r} (e.g. STORM_API_KEY). Rename your key and retry."
        )
    return os.environ.get(name, "")


MAX_SEATS = 12
MAX_SLOTS = 4
MAX_REFS = pov.MAX_REFS


def is_loopback_host(host):
    """True for localhost / 127.x / ::1 (anything else counts as remote)."""
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_endpoint(url, *, allow_http_loopback=False):
    """Endpoint hygiene for panel-file-supplied URLs. Returns normalized URL.

    Only https:// is accepted, except plain http:// to a loopback host when
    the operator passed --allow-http-loopback. Embedded credentials
    (userinfo) and non-http schemes (file:// etc.) are always refused.
    """
    if not isinstance(url, str) or not url.strip():
        raise ValueError("No endpoint. Pass --base-url or set STORM_BASE_URL.")
    url = url.strip()
    if re.search(r"[\x00-\x20\x7f]", url):
        raise ValueError("Refusing an endpoint with a space or control character in it.")
    parts = urllib.parse.urlparse(url)
    path = parts.path
    for _ in range(4):  # "%252e%252e" is ".." after two rounds
        path = urllib.parse.unquote(path)
    if re.search(r"[\\;]", path) or any(p in (".", "..") for p in path.split("/")) or "%2f" in parts.path.lower():
        raise ValueError(f"Refusing endpoint {redact(url)!r}: '.', '..' and encoded separators are not allowed in the path.")
    if parts.query or parts.fragment:
        raise ValueError(f"Refusing endpoint {redact(url.split('?')[0])!r}: it cannot have a query or a fragment.")
    if parts.scheme not in ("https", "http"):
        raise ValueError(
            f"Refusing endpoint {redact(url)!r}: scheme {parts.scheme!r} is not allowed. "
            "Only https:// endpoints are accepted"
            + ("" if parts.scheme != "http" else " (http:// needs a loopback host plus --allow-http-loopback)")
            + "."
        )
    if parts.username or parts.password or "@" in parts.netloc:
        raise ValueError(
            f"Refusing endpoint {redact(url)!r}: credentials embedded in the URL "
            "(userinfo) are not allowed."
        )
    host = parts.hostname
    if not host:
        raise ValueError(f"Refusing endpoint {redact(url)!r}: no hostname.")
    if parts.scheme == "http" and not (allow_http_loopback and is_loopback_host(host)):
        raise ValueError(
            f"Refusing endpoint {redact(url)!r}: plain http is only allowed for loopback "
            "hosts (localhost / 127.x / ::1) with --allow-http-loopback; "
            "everything else must be https://."
        )
    return url.rstrip("/")


def parse_endpoint_key(spec):
    """Parse one --endpoint-key PREFIX=ENV binding (operator config, trusted)."""
    prefix, sep, env = spec.partition("=")
    prefix, env = prefix.strip().rstrip("/"), env.strip()
    if not sep or not prefix or not env:
        raise ValueError(
            f"Bad --endpoint-key {spec!r}: expected PREFIX=ENV, e.g. "
            "--endpoint-key https://openrouter.ai/=STORM_OR_KEY."
        )
    if not env.startswith(KEY_ENV_PREFIX):
        raise ValueError(
            f"Refusing --endpoint-key {spec!r}: the env var name must start with "
            f"{KEY_ENV_PREFIX!r}."
        )
    return prefix, env


def build_bindings(defaults, extra):
    """Key env name -> endpoint prefixes it may be sent to.

    Starts with the default pair (default endpoint <-> default key env);
    explicit --endpoint-key entries add more. A slot's own pairing is NOT
    implicit: it must be declared here to receive a non-empty key.
    """
    table = {}
    if defaults.get("base_url") and defaults.get("api_key_env"):
        table.setdefault(defaults["api_key_env"], []).append(defaults["base_url"])
    for prefix, env in extra:
        table.setdefault(env, []).append(prefix)
    return table


def check_key_binding(base_url, key_env, key_value, bindings):
    """A non-empty key is only sent to an endpoint it is bound to."""
    if not key_value:
        return  # no key, no Authorization header, nothing to leak
    for prefix in bindings.get(key_env, []):
        norm = prefix.rstrip("/")
        if base_url == norm or base_url.startswith(norm + "/"):
            return
    raise ValueError(
        f"Refusing to send key {key_env} to {base_url!r}: not bound. Declare it "
        f"with --endpoint-key {base_url}={key_env} (or fix the slot's api_key_env)."
    )


def check_slot(slot, defaults, bindings, args, *, require_endpoint=True):
    """Fail-fast gate for one slot (or judge, ref, aggregator) dict.

    Enforces endpoint hygiene, the --allow-slot-endpoints flag gate plus the
    --allow-endpoint allowlist, explicit key pairing for foreign endpoints,
    and the key<->endpoint binding. Returns (base_url, key_env).
    """
    raw = (slot.get("base_url") or defaults["base_url"] or "").strip()
    if not raw:
        if require_endpoint:
            raise ValueError("No endpoint. Pass --base-url or set STORM_BASE_URL.")
        base_url = ""
    else:
        base_url = validate_endpoint(raw, allow_http_loopback=args.allow_http_loopback)
    slot_base = (slot.get("base_url") or "").strip().rstrip("/")
    default_base = (defaults["base_url"] or "").strip().rstrip("/")
    if slot_base and slot_base != default_base:
        if not args.allow_slot_endpoints:
            raise ValueError(
                f"Slot base_url {slot_base!r} differs from the default endpoint: "
                "slot endpoints are disabled by default. Re-run with "
                "--allow-slot-endpoints (and only point slots at endpoints you "
                "trust; each slot's key is sent there as a Bearer token)."
            )
        if args.allow_endpoint and not any(
            slot_base == p or slot_base.startswith(p.rstrip("/") + "/")
            for p in args.allow_endpoint
        ):
            raise ValueError(
                f"Slot base_url {slot_base!r} is not in the --allow-endpoint "
                "allowlist. Add it explicitly or remove the override."
            )
        if not slot.get("api_key_env"):
            raise ValueError(
                f"Slot base_url {slot_base!r} has no explicit api_key_env: "
                f"refusing to send the default key ({defaults['api_key_env']}) "
                "to a different endpoint. Set an explicit \"api_key_env\" on "
                "this slot and bind it with --endpoint-key PREFIX=ENV."
            )
    key_env = slot.get("api_key_env") or defaults["api_key_env"]
    if key_env and not key_env.startswith(KEY_ENV_PREFIX):
        raise ValueError(
            f"Refusing api_key_env {key_env!r}: the env var name must start with "
            f"{KEY_ENV_PREFIX!r} (e.g. STORM_API_KEY). Rename your key and retry."
        )
    key_value = os.environ.get(key_env, "") if key_env else ""
    if base_url:
        check_key_binding(base_url, key_env, key_value, bindings)
    return base_url, key_env


def iter_slot_dicts(lineup, judge):
    """Every slot-like dict that can carry base_url/api_key_env/model."""
    for slot in lineup:
        yield slot
        moa = slot.get("moa") or {}
        for ref in moa.get("reference_models") or []:
            yield ref
        if moa.get("aggregator"):
            yield moa["aggregator"]
    yield judge


def check_caps(seats, lineup):
    """Enforce the 12 seats x 4 slots (+4 refs) cap before spending anything."""
    if len(seats) > MAX_SEATS:
        raise ValueError(
            f"Too many seats: {len(seats)} > cap of {MAX_SEATS}. Split the panel."
        )
    if len(lineup) > MAX_SLOTS:
        raise ValueError(
            f"Too many lineup slots: {len(lineup)} > cap of {MAX_SLOTS}."
        )
    for slot in lineup:
        moa = slot.get("moa") or {}
        if not slot.get("moa"):
            continue
        refs = moa.get("reference_models") or []
        if not refs or not moa.get("aggregator"):
            raise ValueError(
                "A moa slot needs reference_models and an aggregator, each with a model. "
                "This script never picks a model for you."
            )
        if len(refs) > MAX_REFS:
            raise ValueError(
                f"Too many MoA reference models: {len(refs)} > cap of {MAX_REFS}."
            )


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects instead of replaying the request (and its key) elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            newurl,
            code,
            f"Refusing redirect ({code}) to {newurl}: the endpoint redirected; "
            "update --base-url / the slot base_url instead of following.",
            headers,
            fp,
        )


def complete(messages, slot, defaults, temperature, max_tokens, timeout, args, bindings, notes=None, judging=False):
    """One chat completion. Returns (text, model, total_tokens_or_None, finish_reason).

    An answer from a different model is refused. A judge from a different model, and an endpoint
    that names no model, are written to ``notes`` for the report.
    """
    model = slot.get("model") or defaults["model"]
    base_url, key_env = check_slot(slot, defaults, bindings, args)
    if not model:
        raise ValueError(
            "No model given. Set a model on each lineup slot and on judge, or pass --model. "
            "This script never picks a model for you."
        )

    key = resolve_key_env(key_env) if key_env else ""
    body = {"model": model, "messages": messages}
    if temperature is not None:
        body["temperature"] = temperature
    if max_tokens is not None:
        body["max_tokens"] = max_tokens

    headers = {"Content-Type": "application/json"}
    if key:  # local servers often need no key, so the header is optional
        headers["Authorization"] = f"Bearer {key}"

    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT,
                 **_commandcode_session_headers(base_url)},
        method="POST",
    )
    if key:  # local servers often need no key, so the header is optional
        # Unredirected: sent on the first request, never forwarded elsewhere.
        # Belt and braces with NoRedirect below, which refuses redirects outright.
        req.add_unredirected_header("Authorization", f"Bearer {key}")
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as resp:
            data = json.load(resp)
        if not isinstance(data, dict):
            raise RuntimeError(f"{model}: unexpected response shape")
    except urllib.error.HTTPError as exc:
        # Our own NoRedirect refusal carries the explanation in the message
        # (there is no response body to read); surface it, don't bury it.
        detail = (exc.read().decode(errors="replace")[:300] if exc.fp else "") or exc.msg or ""
        raise RuntimeError(f"{model} at {base_url}: HTTP {exc.code}: {redact(detail, key)}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(redact(f"{model} at {base_url}: {exc.reason}", key)) from None

    try:
        choice = data["choices"][0]
        text = choice["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise RuntimeError(f"{model}: unexpected response shape") from None
    answered = data.get("model")
    answered = answered.strip() if isinstance(answered, str) else ""  # anything else names no model
    swap = pov.swapped({**slot, "model": model}, answered) if answered else ""
    if swap and f"{model}={answered}" not in (getattr(args, "accept_model", None) or []):
        note = f"{swap}. If they are the same model, pass --accept-model {model}={answered}"
        if judging:
            if notes is not None:
                notes.append(note)
        else:
            raise PanelError(note, code="model_swapped")
    elif not answered and notes is not None:
        notes.append(f"The endpoint did not say which model answered for {model}.")
    finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None
    tokens = (data.get("usage") or {}).get("total_tokens")
    if finish_reason == "length":
        raise PanelError(
            f"{model}: output was cut off by max_tokens={max_tokens} "
            "(finish_reason=length); nothing was accepted. Raise the budget and rerun.",
            code="truncated",
        )
    return text, model, tokens, finish_reason


MERGE_PROMPT = (
    "You are the aggregator for one seat on a perspective panel. Several advisor models "
    "answered the same question from the same seat. Merge their answers into one seat view.\n"
    "Keep every source an advisor cited. Where advisors disagree, say so and name who said "
    "what; never average a disagreement away. Keep anything an advisor marked unverified "
    "marked unverified. End with 3-5 key findings."
)


def run_slot(messages, slot, defaults, temperature, max_tokens, timeout, args, bindings,
             inner=None, ask=None):
    """Run one lineup slot with the brief off. Returns (text, label, tokens, finish_reason).

    A plain slot is one model call. A slot with a "moa" block fans out again: every
    reference model answers, then the aggregator merges them in prose. Each reference
    answer is appended to ``inner`` so nothing paid for is discarded. ``ask(position,
    slot)`` answers for a model instead of calling it (used to replay saved answers).
    """
    def call(position, member):
        if ask is not None:
            return ask(position, member)
        return complete(messages, member, defaults, temperature, max_tokens, timeout, args, bindings)

    moa = slot.get("moa")
    if not moa:
        return call(0, slot)

    refs = moa.get("reference_models") or []
    agg = moa.get("aggregator")
    if not refs or not agg:
        raise ValueError(
            "A moa slot needs reference_models and an aggregator, each with a model. "
            "This script never picks a model for you."
        )
    answers, labels, total = [], [], 0
    for position, ref in enumerate(refs):
        text, model, tokens, _ = call(position, ref)
        answers.append((model, text))
        labels.append(model)
        total += tokens or 0
        if inner is not None:
            inner.append({"model": model, "findings": text})
    question = messages[0]["content"]
    advisors = "\n\n".join(f"--- advisor {m} ---\n{t}" for m, t in answers)
    merged, agg_model, tokens, finish_reason = complete(
        [{"role": "user", "content": f"{MERGE_PROMPT}\n\nQuestion:\n{question}\n\n{advisors}"}],
        agg, defaults, temperature, max_tokens, timeout, args, bindings,
    )
    total += tokens or 0
    return merged, f"moa({'+'.join(labels)} -> {agg_model})", total or None, finish_reason


def load_answers(path, topic, seats, voices, defaults, retrieval="auto"):
    """Raw answers from an earlier result, keyed by (POV, voice), plus its sources.

    Refuses a file from a different question, cast or lineup: replaying it would put
    words in the wrong voice's mouth. The file is untrusted: it cannot turn the citation check
    off, and every answer goes through that check again.
    """
    with open(path, encoding="utf-8-sig") as fh:
        saved = json.load(fh)
    try:
        return _read_answers(saved, topic, seats, voices, defaults, retrieval)
    except (AttributeError, KeyError, TypeError) as exc:
        raise PanelError(f"the answers file is not a saved result: {exc!r}", code="bad_answers_file") from None


def _read_answers(saved, topic, seats, voices, defaults, retrieval):
    if not isinstance(saved, dict):
        raise PanelError("the answers file is not a saved result", code="bad_answers_file")
    past = saved.get("retrieval") or {}
    mode, sources = past.get("mode") or "off", [Source.from_dict(s) for s in past.get("sources") or []]
    if mode not in ("on", "off"):
        raise PanelError(f"the answers file has an unknown retrieval mode {mode!r}", code="bad_answers_file")
    if mode == "off" and (retrieval == "on" or sources):
        raise PanelError(
            "the answers file has the citation check off, but "
            + ("this run has it on. Pass --retrieval off to replay without it" if retrieval == "on"
               else "it lists sources"), code="bad_answers_file")
    if mode == "on" and not sources:
        raise PanelError("the answers file has the citation check on but lists no sources", code="bad_answers_file")
    found, shelves = {}, {}
    for report in saved.get("seat_reports") or []:
        for answer in report.get("inner_answers") or [report]:
            shelves[(report.get("pov"), answer.get("voice"))] = (
                answer.get("sources") or report.get("sources"), answer.get("searches") or report.get("searches"))
            text = answer.get("original") or answer.get("findings")
            if mode == "off" and (report.get("rejected") or answer.get("rejected")):
                text = None  # nothing would check it again
            found[(report.get("pov"), answer.get("voice"))] = (report.get("seat"), answer.get("model"), text)
    problems = [] if saved.get("topic") == topic else ["the topic differs"]
    answers, owned, looked = {}, {}, {}
    for number, seat in enumerate(seats, 1):
        for voice in voices:
            key = (f"P{number}", voice["voice"])
            name, model, text = found.get(key, (None, None, None))
            if (name, model) != (seat["name"], voice["slot"].get("model") or defaults["model"]) or not (
                isinstance(text, str) and text
            ):
                problems.append(f"no matching answer for {key[0]} {seat['name']}, {key[1]}")
            answers[key] = (text, model)
            shelf, searches = shelves.get(key) or (None, None)
            numbers = [s.get("number") for s in shelf or [] if isinstance(s, dict)]
            # A file from before each voice had its own pages has no numbers: every page was shared then.
            owned[key] = [n for n in numbers if type(n) is int and 1 <= n <= len(sources)] or list(range(1, len(sources) + 1))
            looked[key] = [q for q in searches if isinstance(q, str)] if isinstance(searches, list) else []
    if problems:
        raise PanelError("cannot replay these answers: " + "; ".join(problems), code="bad_answers_file")
    return answers, sources, mode, (owned, looked)


def plan_calls(seats, lineup, voices, judge, *, brief_on, replay, research=False):
    """Every call a run would make, as (kind, label, slot). --dry-run counts these."""
    calls = []
    for seat in seats:
        if not replay and research:
            calls += [("research", f"{seat['name']} [{v['voice']}] picks its searches", v["slot"]) for v in voices]
        if not replay:
            calls += [("voice", f"{seat['name']} [{v['voice']}]", v["slot"]) for v in voices]
        if not brief_on:
            calls += [("slot merge", f"{seat['name']} [slot merge]", s["moa"]["aggregator"])
                      for s in lineup if s.get("moa")]
    return [*calls, ("judge", "judge", judge)]


def parse_json(text):
    """Parse the judge's JSON object, tolerating a code fence.

    Returns None when the text is not a JSON object. There is no raw-text
    fallback: an unparsed judge is a failed run, not a panel.
    """
    return parse_panel_json(text)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("input", help="JSON file: topic, seats, optional lineup and judge")
    ap.add_argument("--base-url", default=os.environ.get("STORM_BASE_URL"))
    ap.add_argument("--api-key-env", default="STORM_API_KEY")
    ap.add_argument("--model", help="one model for every seat and the judge")
    ap.add_argument("--temperature", type=float)
    ap.add_argument("--max-tokens", type=int, help="generation budget per seat call")
    ap.add_argument(
        "--judge-max-tokens",
        type=int,
        help=f"output budget for the judge, independent of --max-tokens (default "
        f"{JUDGE_DEFAULT_MAX_TOKENS} plus 1024 for each answer after the fourth; minimum {MIN_JUDGE_MAX_TOKENS})",
    )
    ap.add_argument("--timeout", type=float, default=180, help="seconds per answer (the judge gets at least 600)")
    ap.add_argument(
        "--retrieval",
        choices=["auto", "on", "off"],
        default="auto",
        help="web retrieval for mandatory [S#] citations. auto = on when "
        "STORM_SEARCH_PROVIDER is set, else off. On requires a working backend.",
    )
    ap.add_argument("--search-provider", default=None, help="searx|brave (env STORM_SEARCH_PROVIDER)")
    ap.add_argument("--search-url", default=None, help="search endpoint (env STORM_SEARCH_URL)")
    ap.add_argument("--top-k", type=int, default=5, help="sources retrieved per seat")
    ap.add_argument(
        "--cache-dir",
        default=None,
        help="retrieval cache dir (default .storm-cache; 'none' disables)",
    )
    ap.add_argument("--out", help="write the JSON result here, the brief and appendix beside it, and print the brief")
    ap.add_argument(
        "--no-brief",
        action="store_true",
        help="return the judge's free-form synthesis, with no dissent check",
    )
    ap.add_argument("--importance", choices=list(pov.IMPORTANCE), help="sets the brief's length (default standard)")
    ap.add_argument("--max-minutes", type=float, help="limit for the whole run (default 20)")
    ap.add_argument(
        "--answers",
        metavar="FILE",
        help="reuse the raw answers saved in an earlier run_panel.py result; only the judge call is made",
    )
    ap.add_argument(
        "--accept-model", action="append", metavar="ASKED=ANSWERED",
        help="accept an endpoint's other name for the model you asked for; repeatable",
    )
    ap.add_argument("--max-parallel", type=int, help="model calls to run at once, 1 to 16 (default 6, or a quarter of the answers when that is more)")
    ap.add_argument("--dry-run", action="store_true", help="print prompts, call nothing")
    ap.add_argument(
        "--allow-slot-endpoints",
        action="store_true",
        default=os.environ.get("STORM_ALLOW_SLOT_ENDPOINTS") == "1",
        help="allow lineup slots to override base_url (off by default; each "
        "slot's key is sent to its endpoint as a Bearer token)",
    )
    ap.add_argument(
        "--allow-endpoint",
        action="append",
        default=None,
        metavar="PREFIX",
        help="allowlist prefix for slot base_url overrides; repeatable "
        "(also STORM_ALLOW_ENDPOINTS, comma-separated)",
    )
    ap.add_argument(
        "--endpoint-key",
        action="append",
        default=None,
        metavar="PREFIX=ENV",
        help="bind a STORM_* key env to an endpoint prefix so it may be sent "
        "there; repeatable (also STORM_ENDPOINT_KEYS, comma-separated)",
    )
    ap.add_argument(
        "--allow-http-loopback",
        action="store_true",
        default=os.environ.get("STORM_ALLOW_HTTP_LOOPBACK") == "1",
        help="allow plain http:// only for loopback hosts "
        "(localhost / 127.x / ::1); everything else must be https://",
    )
    args = ap.parse_args(argv)

    with open(args.input, encoding="utf-8-sig") as fh:
        spec = json.load(fh)
    try:
        topic, seats = spec["topic"], spec["seats"]
    except KeyError as exc:
        sys.exit(f"Input is missing {exc}. Expected topic and seats.")
    except TypeError:
        sys.exit("Input must be a JSON object with topic and seats.")

    defaults = {
        "model": args.model,
        "base_url": args.base_url,
        "api_key_env": args.api_key_env,
    }
    lineup = spec.get("lineup") or [{}]
    judge = spec.get("judge") or {}

    try:
        gen_max_tokens, judge_max_tokens = resolve_budgets(
            args.max_tokens, args.judge_max_tokens
        )
        if not isinstance(judge, dict):
            raise PanelError("judge must be one model slot", code="bad_arguments")
        check_shape(seats, lineup)
        if args.importance:
            spec["importance"] = args.importance
        brief_on, kind, importance = pov.read_settings(spec)
        brief_on = brief_on and not args.no_brief
        args.timeout = check_seconds(args.timeout)
        try:
            workers = check_parallel(
                spec.get("max_parallel") if args.max_parallel is None else args.max_parallel,
                len(seats) * sum(len((s.get("moa") or {}).get("reference_models") or [s]) for s in lineup),
            )
            clock = Clock(spec.get("max_minutes") if args.max_minutes is None else args.max_minutes)
            args.top_k = check_top_k(args.top_k)
        except ValueError as exc:
            raise PanelError(str(exc), code="bad_arguments") from None
    except (PanelError, pov.BriefError) as exc:
        print(json.dumps({"success": False, "error": str(exc), "code": exc.code}, indent=2))
        return 1

    # Operator config (trusted): allowlist + key bindings, CLI or env.
    allow_endpoints = list(args.allow_endpoint or [])
    for chunk in os.environ.get("STORM_ALLOW_ENDPOINTS", "").split(","):
        if chunk.strip():
            allow_endpoints.append(chunk.strip())
    args.allow_endpoint = [p.rstrip("/") for p in allow_endpoints]
    if defaults["base_url"]:
        try:
            defaults["base_url"] = validate_endpoint(
                defaults["base_url"], allow_http_loopback=args.allow_http_loopback
            )
        except ValueError as exc:
            sys.exit(f"error: {exc}")
    try:
        extra_keys = [parse_endpoint_key(s) for s in (args.endpoint_key or [])]
        for chunk in os.environ.get("STORM_ENDPOINT_KEYS", "").split(","):
            if chunk.strip():
                extra_keys.append(parse_endpoint_key(chunk.strip()))
        check_caps(seats, lineup)
        bindings = build_bindings(defaults, extra_keys)
        for slot in iter_slot_dicts(lineup, judge):
            check_slot(
                slot, defaults, bindings, args,
                require_endpoint=not args.dry_run,
            )
    except ValueError as exc:
        if args.dry_run:
            sys.exit(f"error: {exc}")
        print(json.dumps({"success": False, "error": str(exc)}, indent=2))
        return 1

    retrieval_mode = args.retrieval
    if retrieval_mode == "auto":
        configured = (args.search_provider or os.environ.get("STORM_SEARCH_PROVIDER") or "none").lower()
        retrieval_mode = "off" if configured in {"", "none", "off"} else "on"
    try:
        voices = pov.expand_voices(lineup)
        check_answers(len(seats) * len(voices), None)
    except (pov.BriefError, PanelError) as exc:
        print(json.dumps({"success": False, "error": str(exc), "code": exc.code}, indent=2))
        return 1
    if brief_on:
        judge_max_tokens = judge_budget(
            judge_max_tokens, args.judge_max_tokens is not None, len(seats) * len(voices)
        )
    saved_answers, saved_sources, saved_mode, saved_owned = {}, [], None, ({}, {})
    if args.answers:
        try:
            saved_answers, saved_sources, saved_mode, saved_owned = load_answers(
                args.answers, topic, seats, voices, defaults, retrieval_mode
            )
        except (OSError, ValueError, PanelError) as exc:
            code = getattr(exc, "code", None) or "bad_answers_file"
            print(json.dumps({"success": False, "error": str(exc), "code": code}, indent=2))
            return 1

    # Several models in one seat would all get the same search from code, so each one picks its own.
    planning = retrieval_mode == "on" and len(voices) > 1 and not args.answers

    if args.dry_run:
        if not args.answers:
            for seat in seats:
                print(f"=== seat: {seat['name']} ===")
                print(_seat_prompt(topic, seat, closing=brief_on)[0]["content"], end="\n\n")
        print("=== judge (reports are filled in at run time) ===")
        if brief_on:
            print(pov.judge_prompt(topic, seats, [], kind, importance) + json_hint(pov.judge_schema(kind)))
        else:
            print(_judge_prompt(topic, []) + JSON_HINT)
        print("=== planned calls (models, endpoints, key vars -- keys are never printed) ===")
        calls = plan_calls(seats, lineup, voices, judge, brief_on=brief_on, replay=bool(args.answers), research=planning)
        for _, name, slot in calls:
            endpoint = (slot.get("base_url") or defaults["base_url"] or "").strip().rstrip("/") or "(unset)"
            print(f"- {name}: model={slot.get('model') or defaults['model'] or '(none)'} endpoint={endpoint} "
                  f"key_env={slot.get('api_key_env') or defaults['api_key_env'] or '(none)'}")
        count = {k: sum(c[0] == k for c in calls) for k in ("voice", "slot merge", "research")}
        picks = f" + {count['research']} to pick searches" if count["research"] else ""
        slot_merges = f" + {count['slot merge']} slot merges" if count["slot merge"] else ""
        print(f"\nTotal calls: {len(calls)} = {count['voice']} voice answers{slot_merges}{picks} + 1 judge")
        print(f"Calls run {workers} at once. The whole run stops at {clock.limit / 60:g} minutes.")
        if brief_on:
            one = len({pov.model_name(v["slot"].get("model") or defaults["model"]) for v in voices}) == 1
            low, high = pov.target_words(len(seats), one, importance)
            print(f"Brief: {low} to {high} words ({importance}).")
        else:
            print(pov.BRIEF_OFF_NOTE)
        if any(v["engine"] for v in voices):
            print("An outside engine counts as one call here. It makes more calls of its own.")
        if args.answers:
            print(f"Retrieval: {saved_mode} (sources come from the saved answers)")
        else:
            print(f"Retrieval: {args.retrieval} (run without --dry-run to search; "
                  "ON requires every seat report to cite [S#] from real results)")
        return 0

    retriever = None
    if args.answers:
        retrieval_mode = saved_mode
    elif retrieval_mode == "on":
        try:
            retriever = make_retriever(
                provider=args.search_provider,
                url=args.search_url,
                cache_dir=args.cache_dir,
            )
        except RetrievalError as exc:
            print(json.dumps({"success": False, "error": redact(exc), "code": exc.code}, indent=2))
            return 1
        if retriever is None:
            print(json.dumps({
                "success": False,
                "code": "retrieval_not_configured",
                "error": "retrieval is on but STORM_SEARCH_PROVIDER/URL are not set",
            }, indent=2))
            return 1
    grounded = retrieval_mode == "on"
    context = " ".join(str(spec.get("context") or "").split())
    # Every voice has its own shelf of pages. No voice ever sees another's.
    readers = [(n, seat, voice) for n, seat in enumerate(seats, 1) for voice in voices]
    desk = own.Desk(topic, [(seat, str(v["slot"].get("model") or defaults["model"] or "")) for _, seat, v in readers],
                    context, retriever, None, args.top_k)
    if args.answers:
        desk.everything = saved_sources
        desk.owned = [saved_owned[0][(f"P{n}", v["voice"])] for n, _, v in readers]
        for (n, _, v), note in zip(readers, desk.notes):
            note["queries"] = saved_owned[1][(f"P{n}", v["voice"])]
    reports, usage, synthesis_usage = [], [], []
    judge_timeout = max(args.timeout, JUDGE_TIMEOUT_SECONDS)

    retried, model_notes, planned = [], [], []

    def timed(messages, slot, max_tokens, seconds, judging=False):
        """One call that cannot outlast its own limit or the run's."""
        for last in (False, True):
            allowed = clock.allow(seconds, judge=judging)
            try:
                return bounded(lambda: complete(messages, slot, defaults, args.temperature, max_tokens,
                                                allowed, args, bindings, model_notes, judging), allowed + 5)
            except Exception as exc:  # a stall gets one more try; any other error stops the run
                if last or clock.doomed or not (isinstance(exc, (CallTimeout, TimeoutError)) or "timed out" in str(exc)):
                    raise
                retried.append(slot.get("model") or defaults["model"])

    def ask(pov_id, voice, messages):
        """One voice's answer: a live call, or the saved one."""
        if args.answers:
            text, model = saved_answers[(pov_id, voice["voice"])]
            return text, model, 0, "stop"
        return timed(messages, voice["slot"], gen_max_tokens, args.timeout)

    def ask_judge(prompt):
        """The one judge call. Returns (parsed_or_None, text)."""
        started = time.monotonic()
        text, model, tokens, _ = timed(
            [{"role": "user", "content": prompt}], judge, judge_max_tokens, judge_timeout, judging=True
        )
        synthesis_usage.append({"step": "judge", "model": model, "tokens": tokens,
                                "seconds": round(time.monotonic() - started, 1)})
        return parse_panel_json(text), text

    # One place per answer, so order never depends on who finishes first.
    asked = [(n, seat, item) for n, seat in enumerate(seats, 1) for item in (voices if brief_on else lineup)]
    slots, spent = [None] * len(asked), [None] * len(asked)

    def look_up(index):
        """One voice picks its searches and reads the results. Nobody else sees them."""
        _, seat, voice = readers[index]

        def plan(prompt):
            text, model, tokens, _ = timed([{"role": "user", "content": prompt}], voice["slot"], gen_max_tokens, args.timeout)
            planned.append({"seat": seat["name"], "model": model, "tokens": tokens, "step": "pick searches"})
            return text

        clock.allow(1)
        desk.look_up(index, plan if planning else None, lambda: clock.allow(own.SEARCH_SECONDS))

    def question(seat, indexes, closing):
        """The seat's question with only these voices' own pages under it."""
        if not grounded:
            return _seat_prompt(topic, seat, closing=closing, context=context)
        numbers = sorted({n for i in indexes for n in desk.owned[i]})
        listed = pov._fenced(own.listing(desk.everything, numbers, full=True))
        return _seat_prompt(topic, seat, listed, closing=closing, listed=listed)

    def record(index, answer, indexes, **extra):
        """Keep the answer first, then check it, so nothing paid for is lost."""
        numbers = sorted({n for i in indexes for n in desk.owned[i]}) if grounded else []
        number, seat, _ = asked[index]
        text, model, tokens, _ = answer
        report = slots[index] = {
            "seat": seat["name"],
            "model": model,
            "findings": text,
            "sources": own.brief_list(desk.everything, numbers),
            **({"searches": [q for i in indexes for q in desk.notes[i]["queries"]]} if grounded else {}),
            "pov": f"P{number}",
            **extra,
        }
        spent[index] = {"seat": seat["name"], "model": model, "tokens": tokens}
        if not text.strip():
            report["rejected"] = "empty answer"
            raise PanelError(f"seat '{seat['name']}' returned an empty report", code="empty_seat_report")
        if grounded:
            check_answer(report, own.only(desk.everything, numbers), seat["name"], numbers)

    def guarded(job, index):
        try:
            job(index)
        except Exception:
            clock.doomed = True
            raise

    def answer_voice(index):
        number, seat, voice = asked[index]
        messages = question(seat, [index], True)
        record(index, ask(f"P{number}", voice, messages), [index], voice=voice["voice"], engine=voice["engine"])

    def answer_slot(index):
        """Brief off: one report per lineup slot, merged in prose when it is a moa slot."""
        number, seat, slot = asked[index]
        pov_id = f"P{number}"
        members = [v for v in voices if v["slot_index"] == index % len(lineup)]
        mine = [(number - 1) * len(voices) + voices.index(v) for v in members]
        messages = question(seat, mine, False)  # only the merge sees what all of its own models found
        inner = []
        try:
            answer = run_slot(
                messages, slot, defaults, args.temperature, gen_max_tokens, args.timeout, args, bindings,
                inner, ask=lambda i, _slot: ask(pov_id, members[i], question(seat, [mine[i]], False)),
            )
        except Exception as exc:
            if inner:  # the slot merge failed, but these answers are paid for
                slots[index] = {"seat": seat["name"], "model": None, "findings": "", "pov": pov_id,
                                "voice": None, "inner_answers": inner, "rejected": str(exc)}
            raise
        finally:
            for member, text in zip(members, inner):
                text["voice"] = member["voice"]
                if grounded:
                    text["sources"] = own.brief_list(desk.everything, desk.owned[mine[members.index(member)]])
        record(index, answer, mine, voice=None if inner else members[0]["voice"],
               engine=pov.is_engine(slot), **({"inner_answers": inner} if inner else {}))

    documents = {}
    try:
        if grounded and not args.answers:
            try:
                run_jobs([lambda i=i: guarded(look_up, i) for i in range(len(readers))], workers)
            finally:
                usage.extend(planned)
                clock.done("retrieval")
            desk.close()
        else:
            clock.done("retrieval")
        job = answer_voice if brief_on else answer_slot
        try:
            run_jobs([lambda i=i: guarded(job, i) for i in range(len(asked))], workers)
        finally:
            reports.extend(filter(None, slots))
            usage.extend(filter(None, spent))
            clock.done("answers")
        hidden = {}
        cited = desk.cited(reports) if grounded else []
        sources = own.only(desk.everything, cited) if grounded else None
        listed = own.listing(desk.everything, cited, full=False) if grounded else ""
        if brief_on:
            prompt = pov.judge_prompt(topic, seats, reports, kind, importance, sources, hidden, listed)
            prompt += json_hint(pov.judge_schema(kind))
        else:
            prompt = _judge_prompt(topic, reports, sources, listed) + JSON_HINT
        reply = ask_judge(prompt + ("" if grounded else own.told(context)))
        clock.done("judge")
        panel = finish_panel(*reply, topic, seats, reports, kind, sources, hidden, brief_on)
        for text in own.texts(panel) if grounded else []:
            own.check_own(text, cited, "judge's brief")
        planned = plan_calls(seats, lineup, voices, judge, brief_on=brief_on, replay=bool(args.answers), research=planning)
        stem = os.path.splitext(args.out)[0] if args.out else ""
        documents = pov.finish(
            topic, panel, seats, reports, kind, importance, desk.everything, brief_on=brief_on,
            appendix_name=os.path.basename(f"{stem}-appendix.md") if stem else "",
            timing=clock.report(), calls=len(planned) + len(retried),
            notes=[own.overlap_note(desk.overlap()) if grounded else "", f"Asked again after a stall: {', '.join(retried)}." if retried else "", pov.quotes_note(reports), *dict.fromkeys(model_notes)],
        )
        if grounded and not args.answers:
            per_slot = [[(n - 1) * len(voices) + voices.index(v) for v in voices if v["slot_index"] == s]
                        for n in range(1, len(seats) + 1) for s in range(len(lineup))]
            groups = [[i] for i in range(len(readers))] if brief_on else per_slot
            documents["appendix"] += own.log(reports, [
                {k: [x for i in group for x in desk.notes[i][k]] for k in ("queries", "sources", "problems")} for group in groups])
        documents["warnings"] += [n for n in dict.fromkeys(model_notes) if "was asked for" in n]
    except Exception as exc:  # any failure still returns the answers already paid for
        code = getattr(exc, "code", None) or "run_failed"
        print(
            json.dumps(
                {
                    "success": False,
                    "error": redact(exc),
                    "code": code,
                    "topic": topic,
                    "seat_reports": reports,
                    "timing": clock.report(),
                    "retrieval": {"mode": retrieval_mode, "sources": [s.to_dict() for s in desk.everything]},
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 1

    result = {
        "success": True,
        "report": documents["report"],
        **({"brief_path": f"{stem}-brief.md", "appendix_path": f"{stem}-appendix.md"}
           if stem else {"appendix": documents["appendix"]}),
        "warnings": documents["warnings"],
        **{k: documents[k] for k in ("length", "accounting") if k in documents},
        "timing": clock.report(),
        "topic": topic,
        "panel": panel,
        "seat_reports": reports,  # raw reports, so you can validate before trusting the verdict
        "usage": usage,
        "synthesis_usage": synthesis_usage,
        "budgets": {"generation": gen_max_tokens, "judge": judge_max_tokens},
        "retrieval": {
            "mode": retrieval_mode,
            **({"overlap": desk.overlap()} if grounded else {}),
            "top_k": args.top_k if grounded and not args.answers else None,
            "sources": [s.to_dict() for s in desk.everything],
        },
    }
    output = json.dumps(result, indent=2, ensure_ascii=False)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(output + "\n")
        for key, path in (("report", result["brief_path"]), ("appendix", result["appendix_path"])):
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(documents[key])
        print(f"Wrote {args.out}, {result['brief_path']} and {result['appendix_path']}\n")
        print(result["report"])
    else:
        print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
