"""Storm panel execution: per-seat multi-model fanout, one POV page per seat, then the judge.

The agent passes the lineup inline (resolved from the human's MoA preset or
chosen ad hoc). The plugin never invents models. Every LLM call goes through
the host-owned ``ctx.llm`` lane, so the plugin never sees keys or tokens.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

if __package__:
    from .citations import SELF_EXAMPLE_MARKER, CitationError, format_sources, require_clean, verify_citations
    from . import pov_pages as pov
    from .parallel import CallTimeout, bounded, check_parallel, run_jobs
    from .retrieval import RetrievalError, compose_query, make_retriever
else:  # imported as a top-level module (pytest, run_panel.py, ad-hoc scripts)
    from citations import SELF_EXAMPLE_MARKER, CitationError, format_sources, require_clean, verify_citations
    import pov_pages as pov
    from parallel import CallTimeout, bounded, check_parallel, run_jobs
    from retrieval import RetrievalError, compose_query, make_retriever

logger = logging.getLogger(__name__)

# The judge reads every seat report plus the topic, so it needs its own budget.
# Sharing the generation budget is what silently emptied the judge.
JUDGE_DEFAULT_MAX_TOKENS = 8192
MIN_JUDGE_MAX_TOKENS = 512
# Hermes gives a plugin call 30 seconds unless it asks for more. Reasoning models need longer,
# and a stalled call has to give way to a backup provider. The grace lets the host's own error
# arrive first.
CALL_TIMEOUT_SECONDS = 240
TIMEOUT_GRACE_SECONDS = 10


class PanelError(RuntimeError):
    """A run-stopping panel failure with a stable machine-readable code."""

    def __init__(self, message: str, code: str = "panel_error"):
        super().__init__(message)
        self.code = code


_SEARCH_KEY_ENV = "STORM_SEARCH_API_KEY"


def _scoped_env(name: str, default: str = "") -> str:
    """Profile-scoped env/.env read for the plugin path (never a bare os.environ).

    In a gateway the host installs a profile secret scope: ``get_secret`` answers
    from this profile's scope and fails closed without one while multiplexing.
    Off the host (standalone, tests) it falls back to ``os.environ`` like the
    standalone runner always did.
    """
    try:
        from agent.secret_scope import UnscopedSecretError, get_secret
    except ImportError:
        return os.environ.get(name, default)
    try:
        value = get_secret(name, default)
    except UnscopedSecretError:
        return default
    return default if value is None else value


def _search_setting(ctx: Any, key: str, env_name: str) -> str | None:
    """Per-profile plugin setting first, then this profile's scoped env value."""
    value = ""
    get_config = getattr(ctx, "get_config", None)
    if callable(get_config):
        value = get_config(key) or ""
    value = str(value).strip() or _scoped_env(env_name).strip()
    return value or None


def _search_cache_dir(ctx: Any) -> Path | None:
    """Search cache inside this profile's plugin data folder, not Hermes's CWD."""
    data_dir = getattr(getattr(ctx, "state", None), "data_dir", None)
    if not data_dir:
        return None
    return Path(data_dir) / "search-cache"


def _finish_reason(result: Any) -> str | None:
    """Completion stop reason, from the attribute or the host audit dict."""
    reason = getattr(result, "finish_reason", None)
    if reason is None:
        audit = getattr(result, "audit", None)
        if isinstance(audit, dict):
            reason = audit.get("finish_reason") or audit.get("stop_reason")
    return reason


def _parsed(result: Any) -> dict | None:
    """The structured reply as a plain dict, or None when it was prose or repeated a key."""
    parsed = getattr(result, "parsed", None)
    text = getattr(result, "text", None)
    if parsed and isinstance(text, str) and _repeats_a_key(text):
        return None
    return parsed.model_dump() if hasattr(parsed, "model_dump") else parsed


def _model_name(value: Any) -> str:
    """The bare model name: no vendor prefix, no ":variant", no "-latest"."""
    name = str(value or "").rsplit("/", 1)[-1].split(":", 1)[0].strip().lower()
    return name.removesuffix("-latest")


def _swapped(slot: dict, result: Any) -> str:
    """Why this is not the model that was asked for, or "".

    Hermes can fall back to another model on an error. A date or version stamp after the
    same name is the same model; "-flash" or "-mini" is not. An outside engine picks its own
    models, so it is exempt.
    """
    asked, got = _model_name(slot.get("model")), _model_name(getattr(result, "model", None))
    if not asked or not got or pov.is_engine(slot):
        return ""
    if re.fullmatch(re.escape(asked) + r"(?:[-@.]?v?\d[\d.-]*)?", got):
        return ""
    return f"{slot['model']} was asked for, but {result.model} answered"


def check_backups(slots: list[dict]) -> None:
    """A backup is the same model through another provider, never a different model."""
    for slot in slots:
        backups = slot.get("backups")
        if backups is None:
            continue
        if not isinstance(backups, list) or not all(
            isinstance(b, dict) and b.get("provider") and _model_name(b.get("model")) == _model_name(slot.get("model"))
            for b in backups
        ):
            raise PanelError(
                f"backups for {slot.get('model')} must be a list of provider/model pairs naming the same model",
                code="bad_arguments",
            )


def ask_host(call: Any, slot: dict, seconds: float, attempts: list[dict]) -> tuple[Any, dict]:
    """(result, route) from the slot or its first working backup. Never another model.

    A swapped answer is thrown away. Every failed try goes in ``attempts``.
    """
    routes = [slot, *({**slot, **b} for b in slot.get("backups") or [])]
    failures: list[tuple[dict, Exception]] = []
    for route in routes:
        try:
            result = bounded(lambda r=route: call(r), seconds + TIMEOUT_GRACE_SECONDS)
            swap = _swapped(route, result)
            if not swap:
                return result, route
            failure: Exception = PanelError(swap, code="model_swapped")
        except CallTimeout as exc:
            failure = PanelError(f"{route.get('model')}: {exc}", code="call_timeout")
        except Exception as exc:  # the next route may still work
            failure = exc
        failures.append((route, failure))
        attempts.append({"model": route.get("model"), "provider": route.get("provider"), "problem": str(failure)[:300]})
    if len(failures) == 1:
        raise failures[0][1]
    tried = "; ".join(f"{r.get('provider') or 'main provider'}: {e}" for r, e in failures)
    raise PanelError(f"{slot.get('model')} failed on every provider ({tried})", code="model_unavailable")


def _was_truncated(result: Any, cap: Any) -> bool:
    """True when a seat or judge call was cut off by its token budget.

    ``finish_reason`` is authoritative where the host exposes it. Hermes's
    ``PluginLlmCompleteResult`` has no such attribute, so when it is absent an
    output token count at the cap we passed counts as cut off too.
    """
    reason = _finish_reason(result)
    if reason == "length":
        return True
    if reason is not None or not isinstance(cap, int):
        return False
    output_tokens = getattr(getattr(result, "usage", None), "output_tokens", None)
    return isinstance(output_tokens, int) and output_tokens >= cap


def resolve_budgets(max_tokens, judge_max_tokens) -> tuple[int | None, int]:
    """Generation and judge budgets are independent; the judge never inherits."""
    if judge_max_tokens is not None and (
        not isinstance(judge_max_tokens, int) or judge_max_tokens < MIN_JUDGE_MAX_TOKENS
    ):
        raise PanelError(
            f"judge_max_tokens must be an integer >= {MIN_JUDGE_MAX_TOKENS} "
            "(the judge must be able to emit the full panel JSON)",
            code="bad_arguments",
        )
    judge = JUDGE_DEFAULT_MAX_TOKENS if judge_max_tokens is None else judge_max_tokens
    gen = max_tokens if isinstance(max_tokens, int) else None
    return gen, judge


class _RepeatedKey(ValueError):
    """json.loads keeps only the last of two equal keys, which can drop a dissent list."""


def _unique(pairs: list[tuple]) -> dict:
    if len({k for k, _ in pairs}) != len(pairs):
        raise _RepeatedKey("repeated key")
    return dict(pairs)


def parse_panel_json(text: str) -> dict | None:
    """Parse a JSON object out of model text. None for prose or a repeated key."""
    return _json_object(text)[0]


def _repeats_a_key(text: str) -> bool:
    """True when any JSON object in the text repeats a key, whatever surrounds it."""
    decoder = json.JSONDecoder(object_pairs_hook=_unique)
    start = text.find("{")
    while start != -1:
        try:
            _, end = decoder.raw_decode(text, start)
            start = text.find("{", end)
        except _RepeatedKey:
            return True
        except json.JSONDecodeError:
            start = text.find("{", start + 1)
    return False


def _json_object(text: str) -> tuple[dict | None, bool]:
    """(object or None, whether it was refused for a repeated key)."""
    if not isinstance(text, str):
        return None, False
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        return None, False
    try:
        parsed = json.loads(cleaned[start : end + 1], object_pairs_hook=_unique)
    except _RepeatedKey:
        return None, True
    except json.JSONDecodeError:
        return None, False
    return (parsed if isinstance(parsed, dict) else None), False


def validate_judge_panel(parsed, text: str = "") -> dict:
    """Fail closed unless the judge produced a real panel object."""
    if parsed is None:
        if not (text or "").strip():
            raise PanelError(
                "judge returned empty output (no content, no parsed panel); "
                "raise judge_max_tokens",
                code="empty_judge",
            )
        raise PanelError(
            "judge returned text that is not a JSON panel object",
            code="invalid_judge_json",
        )
    if hasattr(parsed, "model_dump"):
        parsed = parsed.model_dump()
    if not isinstance(parsed, dict):
        raise PanelError("judge panel is not an object", code="invalid_judge_json")
    if not parsed:
        raise PanelError("judge returned an empty panel object", code="empty_judge")
    reports = parsed.get("seat_reports")
    if not isinstance(reports, list) or not reports:
        raise PanelError("judge panel has no seat_reports", code="invalid_judge_json")
    synthesis = parsed.get("synthesis")
    if not isinstance(synthesis, str) or not synthesis.strip():
        raise PanelError("judge panel has no synthesis", code="invalid_judge_json")
    return parsed


def check_answer(report: dict, sources: list, seat: str, prompt: str, fix: Any) -> None:
    """The existing citation check, with one chance to fix quote marks. Shared by both paths.

    ``fix(request)`` asks the same model again. The report keeps the original answer, and is
    marked rejected when the check fails.
    """
    try:
        problems = verify_citations(report["findings"], sources)
        if pov.can_fix_quotes(problems):
            before = report["original"] = report["findings"]
            fixed = fix(pov.quote_fix_prompt(prompt, before, problems))
            pov.check_quote_fix(before, fixed, seat)
            report["findings"] = fixed
        require_clean(report["findings"], sources, seat=seat)
    except (CitationError, PanelError, pov.PageError) as exc:
        report["rejected"] = str(exc)  # kept, but never usable
        raise


def finish_panel(parsed, text: str, pages: list[dict] | None, kind: str, sources=None,
                 table: dict | None = None) -> dict:
    """Validate the judge's reply for either path. Shared by the plugin and run_panel.py."""
    if pages is None or parsed is None or not parsed or pov.is_legacy_verdict(parsed, pages):
        panel = validate_judge_panel(parsed, text)
        if sources:
            shown = [panel["synthesis"], *pov.verdict_items(panel.get("unresolved")),
                     *pov.verdict_items(panel.get("contradictions"))]
            problems = [p for text in shown for p in verify_citations(text, sources, require_citation=False)]
            if problems:
                raise CitationError("judge synthesis: " + "; ".join(problems))
        return panel
    return validate_judge_panel(pov.build_verdict(parsed, pages, kind, sources, table), text)


# The judge's reply when POV pages are off.
SEAT_SCHEMA = {
    "type": "object",
    "properties": {
        "seat_reports": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "seat": {"type": "string"},
                    "model": {"type": "string"},
                    "findings": {"type": "string"},
                    "sources": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["seat", "model", "findings"],
            },
        },
        "synthesis": {"type": "string"},
        "contradictions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "claim": {"type": "string"},
                    "seats_for": {"type": "array", "items": {"type": "string"}},
                    "seats_against": {"type": "array", "items": {"type": "string"}},
                    "weight": {"type": "string"},
                },
                "required": ["claim"],
            },
        },
        "unresolved": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["seat_reports", "synthesis"],
    "additionalProperties": False,
}

PANEL_TOOL_SCHEMA = {
    "name": "storm_run_panel",
    "description": (
        "Run one perspective-panel round: fan each seat's brief out across the "
        "given model lineup, merge each seat's answers into one POV page that keeps "
        "every objection, then judge. Pass provider/model pairs explicitly; nothing is "
        "invented. Show the human the returned `report` field word for word: it reads "
        "recommendation, pros and cons, dissent. Never summarize the dissent away."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "topic": {"type": "string", "description": "The question under review."},
            "seats": {
                "type": "array",
                "description": "Seat cards: name, brief, sharpest questions.",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "brief": {"type": "string"},
                        "questions": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["name", "brief"],
                },
            },
            "lineup": {
                "type": "array",
                "description": "Models per seat. Empty = active model, no override.",
                "items": {
                    "type": "object",
                    "properties": {
                        "provider": {"type": "string"},
                        "model": {"type": "string"},
                        "backups": {
                            "type": "array",
                            "description": (
                                "The same model through other providers, tried in order when the "
                                "first one fails, stalls, or answers with a different model."
                            ),
                            "items": {
                                "type": "object",
                                "properties": {"provider": {"type": "string"}, "model": {"type": "string"}},
                                "required": ["provider", "model"],
                            },
                        },
                        "engine": {
                            "type": "boolean",
                            "description": (
                                "True for an outside engine that merges several models "
                                "internally. provider 'moa' and OpenRouter Fusion are "
                                "detected without it."
                            ),
                        },
                    },
                    "required": ["model"],
                },
            },
            "pov_pages": {
                "type": "boolean",
                "description": (
                    "Default true: merge each seat's answers into one POV page and carry "
                    "every dissent to the report. False sends raw answers straight to the "
                    "judge, with no dissent check."
                ),
            },
            "merge": {
                "type": "object",
                "description": (
                    "Model that writes the POV pages, one call per seat with more than one "
                    "voice. Empty = the judge model, and the report says so."
                ),
                "properties": {
                    "provider": {"type": "string"},
                    "model": {"type": "string"},
                },
                "required": ["model"],
            },
            "question_type": {
                "type": "string",
                "enum": sorted(pov.QUESTION_TYPES),
                "description": (
                    "decision (default) reports pros and cons. research reports findings "
                    "and weak spots."
                ),
            },
            "judge": {
                "type": "object",
                "description": "Judge slot. Empty = active model, no override.",
                "properties": {
                    "provider": {"type": "string"},
                    "model": {"type": "string"},
                },
            },
            "temperature": {"type": "number"},
            "max_tokens": {
                "type": "integer",
                "description": "Per-seat generation budget. Does not apply to the judge.",
            },
            "judge_max_tokens": {
                "type": "integer",
                "description": (
                    "Output budget for the judge and for each POV merge, independent of "
                    "max_tokens. Default 8192; "
                    "must be >= 512 so the full panel JSON fits."
                ),
            },
            "retrieval": {
                "type": "boolean",
                "description": (
                    "Search the configured backend (STORM_SEARCH_PROVIDER/URL) and "
                    "require [S#] citations. Off by default; citations are unverified "
                    "when off."
                ),
            },
            "timeout": {
                "type": "number",
                "description": "Seconds allowed for each model call (default 240).",
            },
            "max_parallel": {
                "type": "integer",
                "description": "Model calls to run at once, 1 to 16 (default 6).",
            },
            "top_k": {
                "type": "integer",
                "description": "Sources retrieved per seat (default 5).",
            },
        },
        "required": ["topic", "seats"],
        "additionalProperties": False,
    },
}


def _seat_prompt(topic: str, seat: dict, sources=None, *, closing: bool = False) -> list[dict[str, Any]]:
    """The question one voice answers. With POV pages on, it also states its objections."""
    questions = "\n".join(f"- {q}" for q in seat.get("questions", [])) or "- (none given)"
    if sources:
        grounding = (
            f"{format_sources(sources)}\n\n"
            "Every factual claim must carry a citation marker [S#] pointing at one of "
            "the sources listed above. Quote only what those sources support. Do not "
            "invent sources and do not cite anything outside the list; if a claim is "
            "not supported, mark it unverified.\n"
            f"If you need a sample line, a made-up label, or any other illustration of "
            f"your own, prefix it with {SELF_EXAMPLE_MARKER} -- "
            f'{SELF_EXAMPLE_MARKER} "Ship to 4th & Main, dock 2" -- and it is read as '
            "your example, not as a quote from a source. Any quote you do not mark is "
            "checked against the sources word for word and fails the run if it is not "
            "there."
        )
    else:
        grounding = (
            "No retrieval sources are available for this run. Mark every factual claim "
            "unverified and do not fabricate citations or URLs."
        )
    return [
        {
            "role": "user",
            "content": (
                f"You are the {seat['name']} seat on a perspective panel.\n"
                f"Seat brief: {seat['brief']}\n"
                f"Topic: {topic}\n"
                f"Answer these questions from this seat's viewpoint only:\n{questions}\n"
                f"{grounding}\n"
                "End with 3-5 key findings."
                f"{pov.QUOTE_RULE if closing and sources else ''}"
                f"{pov.CLOSING_LINES if closing else ''}"
            ),
        }
    ]


def _judge_prompt(topic: str, reports: list[dict], sources=None) -> str:
    """The judge prompt for runs with POV pages off. With pages on, see pov.judge_prompt."""
    chunks = "\n\n".join(
        f"--- {r['seat']} (via {r['model']}) ---\n{r['findings']}" for r in reports
    )
    citation_rule = ""
    if sources:
        citation_rule = (
            f"\n\n{format_sources(sources)}\n"
            "Keep the [S#] markers that appear in the reports. Do not add citations "
            "that are not in this list; name a claim unverified instead. An example you "
            f"construct yourself must carry the {SELF_EXAMPLE_MARKER} prefix; every "
            "other quote is checked against the sources."
        )
    return (
        "You are the panel judge. Recommend, do not decide: the human makes the call.\n"
        f"Topic: {topic}\n\nSeat reports:\n{chunks}\n\n"
        "Synthesize: consensus first, then contradictions WITH weights (which seats, "
        "what evidence, never averaged away), then what stays unresolved or unverified. "
        "Ties and value calls go to the human with the trade stated plainly."
        f"{citation_rule}"
    )


def _hint(exc: Exception, lineup: list, judge: dict) -> str:
    """Plain-language next step for a failed run. Never swaps models for the user."""
    text = str(exc).lower()
    if getattr(exc, "code", None) in ("model_swapped", "model_unavailable", "call_timeout"):
        return (
            "The model you picked did not answer, and nothing was swapped in. Add backups to its "
            "slot (the same model through another provider), or pick a replacement."
        )
    if isinstance(exc, pov.PageError):
        return (
            "The run stopped so that no objection is lost. The answers already paid for are "
            "in seat_reports. Rerun, or set merge to a model that follows a JSON schema well."
        )
    uses_moa = any(
        (slot or {}).get("provider") == "moa" for slot in list(lineup) + [judge or {}]
    )
    if "trust" in text or "override" in text or "not allowed" in text:
        return (
            "Model overrides need operator consent: set "
            "plugins.entries.storm-fusion-research.llm.allow_provider_override and "
            "allow_model_override to true in config.yaml. To limit what the plugin can "
            "reach, also set allowed_providers and allowed_models."
        )
    if uses_moa:
        return (
            "A slot uses provider 'moa'. The preset name must match one listed by "
            "'hermes model' under Mixture of Agents, and 'moa' must be in allowed_providers "
            "if you set that list. If your Hermes version will not route a MoA preset "
            "through a plugin, name the preset's reference models as separate lineup slots "
            "instead. That loses the inner merge."
        )
    return (
        "Check that every provider and model in the lineup is reachable right now. "
        "The run stopped; nothing was swapped in for the failed model."
    )


def make_panel_handler(ctx: Any):
    """Build the ``storm_run_panel`` handler bound to this plugin's ctx."""

    def handler(args: dict, **kwargs) -> str:
        try:
            topic = args["topic"]
            seats = args["seats"]
            lineup = args.get("lineup") or [{}]
            judge = args.get("judge") or {}
            temperature = args.get("temperature")
            max_tokens = args.get("max_tokens")
            judge_max_tokens = args.get("judge_max_tokens")
            timeout = args.get("timeout") or CALL_TIMEOUT_SECONDS
        except (KeyError, TypeError) as exc:
            return json.dumps({"success": False, "error": f"Bad arguments: {exc}"})

        try:
            # Separate budgets: the judge must never inherit the seat budget.
            max_tokens, judge_max_tokens = resolve_budgets(max_tokens, judge_max_tokens)
            pages_on, kind = pov.read_settings(args)
            all_voices = pov.expand_voices(lineup)
            check_backups([v["slot"] for v in all_voices] + [s for s in (args.get("merge"), judge) if s])
            try:
                workers = check_parallel(args.get("max_parallel"))
            except ValueError as exc:
                raise PanelError(str(exc), code="bad_arguments") from None
            if not pages_on and any(slot.get("moa") for slot in lineup):
                raise PanelError(
                    "a moa block needs POV pages on in this tool; list the models as separate slots",
                    code="bad_arguments",
                )
        except (PanelError, pov.PageError) as exc:
            return json.dumps({"success": False, "error": str(exc), "code": exc.code})

        retriever = args.get("retriever")
        retrieval_flag = args.get("retrieval")
        if retriever is None and retrieval_flag:
            try:
                retriever = make_retriever(
                    provider=_search_setting(ctx, "search_provider", "STORM_SEARCH_PROVIDER"),
                    url=_search_setting(ctx, "search_url", "STORM_SEARCH_URL"),
                    api_key=_scoped_env(_SEARCH_KEY_ENV),
                    cache_dir=_search_cache_dir(ctx),
                )
            except RetrievalError as exc:
                return json.dumps(
                    {"success": False, "error": str(exc), "code": exc.code}
                )
            if retriever is None:
                return json.dumps(
                    {
                        "success": False,
                        "error": (
                            "retrieval was requested but no search backend is configured "
                            "(set STORM_SEARCH_PROVIDER and STORM_SEARCH_URL)"
                        ),
                        "code": "retrieval_not_configured",
                    }
                )
        retrieval_on = retriever is not None
        top_k = args.get("top_k") or 5

        sources_by_seat: dict[str, list] = {}
        all_sources: list = []
        if retrieval_on:
            for seat in seats:
                # A query is a search string, not a sentence: the template that read
                # "{topic} — {seat}: {brief}" ran past the length a keyless backend
                # answers, so the seat got zero results and the run failed looking
                # like the web had nothing to say.
                query = compose_query(topic, seat["name"], seat.get("brief", ""))
                try:
                    found = retriever.search(query, top_k=top_k)
                except RetrievalError as exc:
                    return json.dumps(
                        {"success": False, "error": str(exc), "code": exc.code}
                    )
                except Exception as exc:  # search adapter bug: still fail closed
                    return json.dumps(
                        {"success": False, "error": str(exc), "code": "retrieval_failed"}
                    )
                if not found:
                    return json.dumps(
                        {
                            "success": False,
                            "error": f"retrieval returned no sources for seat {seat['name']!r}",
                            "code": "retrieval_failed",
                        }
                    )
                sources_by_seat[seat["name"]] = found
                for source in found:
                    if all(source.url != s.url for s in all_sources):
                        all_sources.append(source)

        # Pages off keeps the old shape: one report per lineup slot, straight to the judge.
        voices = [{"voice": None, "slot": s, "engine": pov.is_engine(s)} for s in lineup]
        if pages_on:
            voices = all_voices
        merge_slot, chosen_by, merge_note = pov.pick_merge(lineup, args.get("merge"), judge)
        grounded = all_sources if retrieval_on else None
        reports: list[dict] = []
        pages: list[dict] = []
        usage: list[dict] = []
        synthesis_usage: list[dict] = []
        attempts: list[dict] = []
        rerouted: list[str] = []

        def ask(slot: dict, call: Any) -> Any:
            """One model call, from the slot's provider or an approved backup."""
            result, route = ask_host(call, slot, timeout, attempts)
            if route is not slot:
                rerouted.append(
                    f"{slot['model']} did not answer through {slot.get('provider') or 'the main provider'}, "
                    f"so {route['provider']} answered with the same model."
                )
            return result

        def structured(slot: dict, instructions: str, schema: dict, step: str, name: str, number: int = 0) -> Any:
            """One merge or judge call. Both use the judge budget and stop if cut off."""
            started = time.monotonic()
            result = ask(
                slot,
                lambda route: ctx.llm.complete_structured(
                    instructions=instructions,
                    input=[{"type": "text", "text": "Synthesize per instructions."}],
                    json_schema=schema,
                    schema_name=name,
                    provider=route.get("provider"),
                    model=route.get("model"),
                    temperature=temperature,
                    max_tokens=judge_max_tokens,
                    timeout=timeout,
                    purpose=f"storm-fusion-research.{step}",
                ),
            )
            synthesis_usage.append(
                {
                    "step": step,
                    "pov": number or None,
                    "model": f"{result.provider}/{result.model}",
                    "tokens": getattr(getattr(result, "usage", None), "total_tokens", None),
                    "seconds": round(time.monotonic() - started, 1),
                }
            )
            if _was_truncated(result, judge_max_tokens):
                raise PanelError(
                    f"{step} was cut off by judge_max_tokens; raise judge_max_tokens "
                    "and rerun (nothing was accepted)",
                    code=f"{step}_truncated",
                )
            return result

        def seat_call(seat: dict, slot: dict, prompt: str) -> Any:
            """One seat answer, checked for truncation and emptiness."""
            result = ask(
                slot,
                lambda route: ctx.llm.complete(
                    [{"role": "user", "content": prompt}],
                    provider=route.get("provider"),
                    model=route.get("model"),
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=timeout,
                    purpose="storm-fusion-research.run_seat",
                ),
            )
            if _was_truncated(result, max_tokens):
                raise PanelError(
                    f"seat '{seat['name']}' was cut off by max_tokens; "
                    "raise max_tokens and rerun",
                    code="seat_truncated",
                )
            if not (result.text or "").strip():
                raise PanelError(
                    f"seat '{seat['name']}' returned an empty report",
                    code="empty_seat_report",
                )
            return result

        # One place per answer and per page, so order never depends on who finishes first.
        asked = [(n, seat, voice) for n, seat in enumerate(seats, 1) for voice in voices]
        slots: list = [None] * len(asked)
        spent: list = [None] * len(asked)
        made: list = [None] * len(seats)

        def answer(index: int) -> None:
            number, seat, voice = asked[index]
            # One global, stable numbering so a seat's [S2] and the judge's [S2] match.
            prompt = _seat_prompt(topic, seat, all_sources, closing=pages_on)[0]["content"]
            result = seat_call(seat, voice["slot"], prompt)
            label = f"{result.provider}/{result.model}"
            report = slots[index] = {
                "seat": seat["name"],
                "model": label,
                "findings": result.text,
                "sources": [s.to_dict() for s in all_sources],
                "pov": f"P{number}",
                "voice": voice["voice"],
                "engine": voice["engine"],
            }
            used = spent[index] = {"seat": seat["name"], "model": label, "tokens": result.usage.total_tokens}
            if not retrieval_on:
                return

            def fix(request: str) -> str:
                fixed = seat_call(seat, voice["slot"], request)
                used["tokens"] = (used["tokens"] or 0) + (fixed.usage.total_tokens or 0)
                return fixed.text

            check_answer(report, all_sources, seat["name"], prompt, fix)

        def merge_page(number: int) -> None:
            seat = seats[number - 1]
            mine = [r for r in reports if r["pov"] == f"P{number}"]
            if len(mine) == 1:
                made[number - 1] = pov.single_page(f"P{number}", seat, mine[0])
                return
            hidden: dict[str, str] = {}
            merged = structured(
                merge_slot, pov.merge_prompt(topic, seat, mine, kind, grounded, hidden),
                pov.page_schema(kind), "merge", "storm.pov_page", number,
            )
            made[number - 1] = pov.build_page(_parsed(merged), f"P{number}", seat, mine, kind, grounded, hidden)

        try:
            try:
                run_jobs([lambda i=i: answer(i) for i in range(len(asked))], workers)
            finally:
                reports.extend(filter(None, slots))
                usage.extend(filter(None, spent))
            if pages_on:
                try:
                    run_jobs([lambda n=n: merge_page(n) for n in range(1, len(seats) + 1)], workers)
                finally:
                    pages.extend(filter(None, made))
                    synthesis_usage.sort(key=lambda u: u["pov"] or 0)
            hidden = {}
            if pages_on:
                judged = structured(
                    judge, pov.judge_prompt(topic, seats, pages, reports, kind, grounded, hidden),
                    pov.judge_schema(kind), "judge", "storm.panel",
                )
            else:
                judged = structured(
                    judge, _judge_prompt(topic, reports, grounded), SEAT_SCHEMA, "judge", "storm.panel"
                )
            panel = finish_panel(
                _parsed(judged), getattr(judged, "text", ""), pages if pages_on else None, kind,
                grounded, hidden,
            )
            merges = [u for u in synthesis_usage if u["step"] == "merge"]
            merge_note = merge_note if merges else ""
            run_note = " ".join(filter(None, [merge_note, *dict.fromkeys(rerouted), pov.fixes_note(reports)]))
            report = pov.render_report(
                topic, panel, pages if pages_on else None, kind, run_note, grounded, reports
            )
        except (PanelError, CitationError, RetrievalError, pov.PageError) as exc:
            code = getattr(exc, "code", "panel_error")
            logger.warning("storm_run_panel failed (%s): %s", code, exc)
            return json.dumps(
                {
                    "success": False,
                    "error": str(exc),
                    "code": code,
                    "hint": _hint(exc, lineup, judge),
                    "seat_reports": reports,
                    "pov_pages": pages,
                    "attempts": attempts,
                },
                ensure_ascii=False,
            )
        except Exception as exc:
            logger.warning("storm_run_panel failed: %s", exc)
            return json.dumps(
                {
                    "success": False,
                    "error": str(exc),
                    "hint": _hint(exc, lineup, judge),
                    "seat_reports": reports,
                    "pov_pages": pages,
                    "attempts": attempts,
                },
                ensure_ascii=False,
            )

        return json.dumps(
            {
                "success": True,
                "report": report,
                "topic": topic,
                "panel": panel,
                **(
                    {
                        "pov_pages": pages,
                        "merge": {
                            "model": merges[0]["model"] if merges else None,
                            "chosen_by": chosen_by if merges else None,
                            "note": merge_note,
                        },
                    }
                    if pages_on
                    else {}
                ),
                "seat_reports": reports,
                "usage": usage,
                "synthesis_usage": synthesis_usage,
                "attempts": attempts,
                "budgets": {"generation": max_tokens, "judge": judge_max_tokens},
                "retrieval": {
                    "mode": "on" if retrieval_on else "off",
                    "top_k": top_k if retrieval_on else None,
                    "sources": [s.to_dict() for s in all_sources],
                },
            },
            ensure_ascii=False,
        )

    return handler
