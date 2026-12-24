"""POV pages: one page per point of view, with every objection kept.

When several models ("voices") answer from one POV, a merge model writes a page:
positions, recommendation, pros and cons, dissent. The judge then reads the pages. This
module holds the prompts, the schemas, the checks that stop a run, and the final report.
It makes no model calls, so ``panel.py`` (Hermes) and ``run_panel.py`` share all of it.

What the checks can and cannot do:

* Code can prove that every voice is accounted for, that every voice marked disagreed has
  a dissent entry, and that the judge carried every dissent ID.
* Code cannot prove the merge model read a voice correctly. So each voice also closes with
  its own OBJECTIONS line. Code copies that line into the report word for word, and turns
  it into a dissent entry when the merge listed none for that voice.
"""

from __future__ import annotations

import json
import re

if __package__:
    from .citations import CitationError, extract_citations, format_sources, verify_citations
else:
    from citations import CitationError, extract_citations, format_sources, verify_citations

ONE_MODEL_NOTE = "one model, no dissent possible."
ENGINE_NOTE = (
    "one voice from an outside engine that merges internally; its inner dissent is not visible."
)
PAGES_OFF_NOTE = "POV pages are off, so dissent between models was not checked."
LEGACY_NOTE = (
    "The judge did not say where each POV stands, so disagreement between POVs was not checked."
)
JUDGE_MERGES_NOTE = "No merge model was set, so the judge model did the merging."
QUESTION_TYPES = {"decision": ("pros", "cons"), "research": ("findings", "weak_spots")}
HEADINGS = {"pros": "Pros", "cons": "Cons", "findings": "Findings", "weak_spots": "Weak spots"}
# OpenRouter's Fusion slugs: openrouter/fusion, openrouter/fusion-flash, plus ":variant".
_FUSION_RE = re.compile(r"^openrouter/fusion(?:$|[-:])", re.IGNORECASE)
_EMPTY = {"", "n/a", "na", "none", "-", "--", "...", "tbd", "unknown", "not stated", "see above"}


class PageError(RuntimeError):
    """A run-stopping POV page or verdict failure with a stable code."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


# --- settings and voices ---------------------------------------------------------------


def read_settings(source: dict) -> tuple[bool, str]:
    """(pages_on, question_type) from a panel file or tool arguments."""
    pages_on = source.get("pov_pages", True)
    if pages_on is None:
        pages_on = True
    if not isinstance(pages_on, bool):
        raise PageError(f"pov_pages must be true or false, not {pages_on!r}", "bad_arguments")
    kind = source.get("question_type") or "decision"
    if kind not in QUESTION_TYPES:
        raise PageError(
            f"question_type must be one of {sorted(QUESTION_TYPES)}, not {kind!r}", "bad_arguments"
        )
    merge = source.get("merge")
    if merge and not (isinstance(merge, dict) and merge.get("model")):
        raise PageError("merge must be an object with a model", "bad_arguments")
    return pages_on, kind


def is_engine(slot: dict) -> bool:
    """True for a slot that merges several models out of STORM's sight."""
    return bool(
        slot.get("engine") is True
        or str(slot.get("provider") or "").strip().lower() == "moa"
        or _FUSION_RE.match(str(slot.get("model") or "").strip())
    )


def expand_voices(lineup: list[dict]) -> list[dict]:
    """Every model that answers for one POV, in order, labeled Voice A, Voice B, ...

    A ``moa`` block in the lineup is STORM's own fanout, so each reference model is a
    voice. An outside engine is one voice, because its inner answers never reach us.
    """
    voices = []
    if sum(len((s.get("moa") or {}).get("reference_models") or [s]) for s in lineup) > 26:
        raise PageError("a POV can have at most 26 voices", "bad_arguments")
    for index, slot in enumerate(lineup):
        refs = (slot.get("moa") or {}).get("reference_models")
        for member in refs or [slot]:
            voices.append(
                {
                    "voice": f"Voice {chr(ord('A') + len(voices))}",
                    "slot": member,
                    "slot_index": index,
                    "engine": is_engine(member),
                }
            )
    return voices


def pick_merge(lineup: list[dict], merge: dict | None, judge: dict) -> tuple[dict, str, str]:
    """(slot, chosen_by, note). The user's pick, else a shared aggregator, else the judge."""
    if merge:
        return merge, "you", ""
    aggregators = [s["moa"]["aggregator"] for s in lineup if (s.get("moa") or {}).get("aggregator")]
    if aggregators and all(a == aggregators[0] for a in aggregators):
        return aggregators[0], "aggregator", (
            "No merge model was set, so the lineup's aggregator did the merging."
        )
    note = JUDGE_MERGES_NOTE
    if aggregators:
        note += " The lineup names different aggregators, and none of them was used."
    return judge, "judge", note


# --- what a voice says about itself -----------------------------------------------------

CLOSING_LINES = (
    "\nThen close with exactly these two lines, in your own words:\n"
    "BOTTOM LINE: what you would do, in one sentence.\n"
    "OBJECTIONS: what you would refuse to sign off on and the specific reason, or none."
)
_OBJECTIONS_RE = re.compile(r"^[ \t>*_#\-]*OBJECTIONS?[ \t*_]*(?::|$)[ \t*_]*", re.I | re.M)
_BOTTOM_RE = re.compile(r"^[ \t>*_#\-]*BOTTOM LINE[ \t*_]*(?::|$)[ \t*_]*", re.I | re.M)
_NO_OBJECTION_RE = re.compile(r"^\W*(?:none|no objections?|nothing|n/?a)\W*$", re.I)


def _line(value) -> str:
    """One line of text: model output cannot forge headings or list items in the report."""
    return " ".join(str(value).split()) if value is not None else ""


def _last(pattern: re.Pattern, text: str):
    match = None
    for match in pattern.finditer(text):
        pass
    return match


def own_words(text: str) -> dict:
    """The voice's closing lines. ``objections`` is None when it never stated any line."""
    bottom = _last(_BOTTOM_RE, text)
    # The first header after BOTTOM LINE, so a list of "Objection:" lines is kept whole.
    objections = _OBJECTIONS_RE.search(text, bottom.end()) if bottom else None
    objections = objections or _last(_OBJECTIONS_RE, text)

    def section(match, other):
        if match is None:
            return ""
        end = other.start() if other is not None and other.start() > match.start() else len(text)
        return _line(text[match.end() : end])

    said = section(objections, bottom)
    if _NO_OBJECTION_RE.match(said):
        said = "none"
    return {"bottom_line": section(bottom, objections), "objections": said or None}


def _hide_names(text: str, names: set[str], question: str) -> str:
    """Blank the lineup's model IDs, unless the question itself is about that model."""
    for name in sorted(names, key=len, reverse=True):
        if name.lower() not in question.lower():
            text = re.sub(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", "[a voice]", text, flags=re.I)
    return text


def _model_names(reports: list[dict]) -> set[str]:
    names = set()
    for report in reports:
        full = str(report["model"])
        # "provider/model:variant" also hides "model:variant" and "model".
        for name in (full, full.split("/", 1)[-1], full.rsplit("/", 1)[-1]):
            for form in (name, name.split(":", 1)[0]):
                if re.search(r"[\d/-]", form):  # a bare word like "auto" is just prose
                    names.add(form)
    return names


def _question_text(topic: str, seat: dict) -> str:
    return " ".join([topic, seat["name"], seat.get("brief", ""), *map(str, seat.get("questions") or [])])


# --- schemas ----------------------------------------------------------------------------


def _obj(**props) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _list(item: dict) -> dict:
    return {"type": "array", "items": item}


_STR = {"type": "string"}
_STANCE = {"type": "string", "enum": ["agreed", "disagreed"]}


def page_schema(kind: str) -> dict:
    """What the merge returns. Code adds the dissent IDs and the model names."""
    good, bad = QUESTION_TYPES[kind]
    claims = _list(_obj(point=_STR, source=_STR))
    return _obj(
        positions=_list(_obj(voice=_STR, stance=_STANCE, reason=_STR)),
        recommendation=_STR,
        **{good: claims, bad: claims},
        dissent=_list(_obj(voice=_STR, instead=_STR, why=_STR)),
    )


def judge_schema(kind: str) -> dict:
    good, bad = QUESTION_TYPES[kind]
    claims = _list(_obj(point=_STR, source=_STR))
    schema = _obj(
        positions=_list(_obj(pov=_STR, stance=_STANCE, reason=_STR)),
        recommendation=_STR,
        **{good: claims, bad: claims},
        carried_dissent=_list(_STR),
        pov_dissent=_list(_obj(pov=_STR, instead=_STR, why=_STR)),
        synthesis=_STR,
        contradictions=_list(
            {
                "type": "object",
                "properties": {
                    "claim": _STR,
                    "seats_for": _list(_STR),
                    "seats_against": _list(_STR),
                    "weight": _STR,
                },
                "required": ["claim"],
            }
        ),
        unresolved=_list(_STR),
    )
    schema["required"] = [k for k in schema["required"] if k not in ("contradictions", "unresolved")]
    return schema


# --- prompts ----------------------------------------------------------------------------


def _claims_rule(kind: str, sources) -> str:
    good, bad = QUESTION_TYPES[kind]
    source = (
        "source is the [S#] marker that backs it, or unverified"
        if sources
        else "source is unverified, because this run has no retrieved sources"
    )
    return f"- {good} and {bad}: one claim per entry; {source}.\n"


def _sources_rule(sources) -> str:
    if not sources:
        return ""
    return (
        f"\n{format_sources(sources)}\n"
        "Keep the [S#] markers from the answers. Cite nothing outside this list. Use quotation "
        "marks only for words copied from a source, with its [S#] marker in the same sentence.\n"
    )


def merge_prompt(topic: str, seat: dict, reports: list[dict], kind: str, sources=None) -> str:
    question = _question_text(topic, seat)
    names = _model_names(reports)
    answers = "\n\n".join(
        f"=== {r['voice']} ===\n{_hide_names(r['findings'], names, question)}" for r in reports
    )
    asked = "\n".join(f"- {q}" for q in seat.get("questions") or []) or "- (none given)"
    labels = ", ".join(r["voice"] for r in reports)
    return (
        "You are merging several answers given from one point of view on a perspective panel. "
        "Report what each voice said. You are not a voice and you do not decide.\n"
        f"Point of view: {seat['name']}. {seat.get('brief', '')}\n"
        f"Topic: {topic}\nQuestions:\n{asked}\n\n"
        f"{answers}\n{_sources_rule(sources)}\n"
        "Fill in the page in this order:\n"
        f"- positions: every voice exactly once ({labels}), agreed or disagreed with the "
        "recommendation below, with a one-line reason. A voice that agrees only in part, or "
        "agrees with a condition or an objection, is disagreed.\n"
        "- recommendation: one or two sentences.\n"
        f"{_claims_rule(kind, sources)}"
        "- dissent: one entry per objection, each from one voice. Give the voice, what it would "
        "do instead, and why, keeping its specific numbers, mechanisms and conditions. Every "
        "disagreed voice needs at least one entry. Do not soften it, do not rebut it, and do "
        "not say who was right.\n"
        "Refer to voices only by their labels."
    )


def _page_for_judge(page: dict, reports: list[dict], question: str) -> str:
    head = f"=== {page['pov']}: {page['seat']} ==="
    names = _model_names(reports)
    if page["merged"]:
        shown = {
            k: ([{f: v for f, v in e.items() if f != "model"} for e in val] if isinstance(val, list) else val)
            for k, val in page.items()
            if k not in ("pov", "seat", "merged", "note")
        }
        body = json.dumps(shown, ensure_ascii=False, indent=1)
    else:
        body = f"({page['note']})\n{reports[0]['findings']}"
    return f"{head}\n{_hide_names(body, names, question)}"


def judge_prompt(topic: str, seats: list[dict], pages: list[dict], reports: list[dict], kind: str,
                 sources=None) -> str:
    chunks = "\n\n".join(
        _page_for_judge(p, [r for r in reports if r["pov"] == p["pov"]], _question_text(topic, s))
        for s, p in zip(seats, pages)
    )
    povs = ", ".join(f"{p['pov']} ({p['seat']})" for p in pages)
    ids = ", ".join(d["id"] for p in pages for d in p.get("dissent", [])) or "(none)"
    return (
        "You are the panel judge. Recommend, do not decide: the human makes the call.\n"
        f"Topic: {topic}\n\nOne page per point of view (POV):\n\n{chunks}\n{_sources_rule(sources)}\n"
        "Fill in the verdict in this order:\n"
        f"- positions: every POV exactly once ({povs}), by its P number, agreed or disagreed "
        "with your recommendation, with a one-line reason. Partial agreement is disagreed.\n"
        "- recommendation: one or two sentences.\n"
        f"{_claims_rule(kind, sources)}"
        f"- carried_dissent: every dissent ID on the pages. The full list is: {ids}. Leaving one "
        "out fails the run, even if you think it is wrong or already covered.\n"
        "- pov_dissent: one entry for each POV that disagrees with your recommendation: the POV, "
        "what it would do instead, and why. Do not soften it, do not rebut it, and do not say "
        "who was right.\n"
        "- synthesis: a short summary. Consensus first, then contradictions with weights (which "
        "POVs, what evidence, never averaged away), then what stays unresolved or unverified. "
        "Ties and value calls go to the human with the trade stated plainly."
    )


# --- checks -----------------------------------------------------------------------------


def _text(entry: dict, key: str, where: str) -> str:
    value = entry.get(key) if isinstance(entry, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise PageError(f"{where}: {key} is empty or not text", "invalid_page")
    return _line(value)


def _entries(parsed: dict, key: str, where: str) -> list[dict]:
    value = parsed.get(key)
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise PageError(f"{where}: {key} is missing or not a list of entries", "invalid_page")
    return value


def _stance(entry: dict, where: str) -> str:
    value = _text(entry, "stance", where).lower()
    for stance, forms in (
        ("agreed", ("agreed", "agree", "agrees")),
        ("disagreed", ("disagreed", "disagree", "disagrees")),
    ):
        if value in forms:
            return stance
    raise PageError(f"{where}: stance must be agreed or disagreed, not {value!r}", "invalid_page")


def _positions(parsed, key, resolve, expected, where, noun) -> dict:
    """Every expected voice (or POV) exactly once, and nobody else."""
    seen = {}
    for entry in _entries(parsed, "positions", where):
        who = resolve(entry.get(key), where)
        if who in seen:
            raise PageError(f"{where}: {who} appears twice in positions", f"duplicate_{noun}")
        seen[who] = {"stance": _stance(entry, where), "reason": _text(entry, "reason", where)}
    missing = [e for e in expected if e not in seen]
    if missing:
        raise PageError(f"{where}: missing from positions: {', '.join(missing)}", f"missing_{noun}")
    return seen


def _dissent(parsed, field, key, resolve, where) -> list[dict]:
    out = []
    for entry in _entries(parsed, field, where):
        who = resolve(entry.get(key), where)
        item = {key: who}
        for part in ("instead", "why"):
            text = _line(entry.get(part))
            if text.lower().strip(" .") in _EMPTY:
                raise PageError(f"{where}: dissent from {who} has no {part!r}", "empty_dissent")
            item[part] = text
        out.append(item)
    return out


def _require_dissent(positions: dict, dissent: list[dict], key: str, where: str) -> None:
    covered = {d[key] for d in dissent}
    silent = [w for w, p in positions.items() if p["stance"] == "disagreed" and w not in covered]
    if silent:
        raise PageError(f"{where}: disagreed but has no dissent entry: {', '.join(silent)}", "missing_dissent")


def _claims(parsed: dict, kind: str, sources, where: str) -> tuple[dict, list[str]]:
    """The pros/cons (or findings/weak spots), each with a real marker or 'unverified'."""
    out, checked = {}, []
    for key in QUESTION_TYPES[kind]:
        rows = []
        for entry in _entries(parsed, key, where):
            point, source = _text(entry, "point", where), _line(entry.get("source"))
            checked.append(f"{point.rstrip(' .')} {source}.")
            markers = sorted(extract_citations(f"{point} {source}")) if sources else []
            rows.append({"point": point, "source": " ".join(f"[S{m}]" for m in markers) or "unverified"})
        out[key] = rows
    return out, checked


def _check_citations(texts: list[str], sources, where: str, require: bool) -> None:
    if not sources:
        return
    problems = [p for t in texts for p in verify_citations(t, sources, require_citation=False)]
    if require and not any(extract_citations(t) for t in texts):
        problems.append("page has no citation markers [S#]")
    if problems:
        raise CitationError(f"{where}: " + "; ".join(problems))


def _voice_resolver(labels: list[str]):
    def resolve(value, where):
        match = re.fullmatch(r"(?:voice\s*)?([a-z])", _line(value).strip(" .:*[]()"), re.I)
        label = f"Voice {match.group(1).upper()}" if match else None
        if label not in labels:
            raise PageError(f"{where}: unknown voice {_line(value)!r}", "unknown_voice")
        return label

    return resolve


def single_page(pov: str, seat: dict, report: dict) -> dict:
    """A POV with one voice: nothing to merge, and never reported as agreement."""
    return {
        "pov": pov,
        "seat": seat["name"],
        "merged": False,
        "note": ENGINE_NOTE if report["engine"] else ONE_MODEL_NOTE,
        "positions": [],
        "dissent": [],
    }


def build_page(parsed, pov: str, seat: dict, reports: list[dict], kind: str, sources=None) -> dict:
    """Check the merge's output, then add IDs, model names and the voices' own words."""
    where = f"POV page {pov} ({seat['name']})"
    if not isinstance(parsed, dict):
        raise PageError(f"{where}: the merge model did not return a page", "invalid_page")
    labels = [r["voice"] for r in reports]
    resolve = _voice_resolver(labels)
    positions = _positions(parsed, "voice", resolve, labels, where, "voice")
    recommendation = _text(parsed, "recommendation", where)
    claims, checked = _claims(parsed, kind, sources, where)
    dissent = _dissent(parsed, "dissent", "voice", resolve, where)
    _require_dissent(positions, dissent, "voice", where)
    _check_citations(
        [recommendation, *checked, *(p["reason"] for p in positions.values()),
         *(d[k] for d in dissent for k in ("instead", "why"))],
        sources, where, require=True,
    )

    by_voice = {r["voice"]: r for r in reports}
    said = {r["voice"]: own_words(r["findings"]) for r in reports}
    covered = {d["voice"] for d in dissent}
    for label in labels:
        objections = said[label]["objections"]
        if label not in covered and objections not in (None, "none"):
            dissent.append(
                {
                    "voice": label,
                    "instead": said[label]["bottom_line"] or "(see its own words)",
                    "why": objections,
                    "added_by": "code",
                }
            )
    counts: dict[str, int] = {}
    numbered = []
    for entry in sorted(dissent, key=lambda d: labels.index(d["voice"])):
        letter = entry["voice"][-1]
        counts[letter] = counts.get(letter, 0) + 1
        numbered.append(
            {
                "id": f"{pov}-{letter}{counts[letter]}",
                "voice": entry["voice"],
                "model": by_voice[entry["voice"]]["model"],
                "instead": entry["instead"],
                "why": entry["why"],
                "added_by": entry.get("added_by", "merge"),
            }
        )
    return {
        "pov": pov,
        "seat": seat["name"],
        "merged": True,
        "note": "",
        "positions": [
            {
                "voice": label,
                "model": by_voice[label]["model"],
                "engine": by_voice[label]["engine"],
                **positions[label],
                **said[label],
            }
            for label in labels
        ],
        "recommendation": recommendation,
        **claims,
        "dissent": numbered,
    }


def is_legacy_verdict(parsed, pages: list[dict]) -> bool:
    """An old-style judge reply, acceptable only when no POV had anything to merge."""
    return (
        isinstance(parsed, dict)
        and not any(p["merged"] for p in pages)
        and not any(k in parsed for k in ("positions", "recommendation", "carried_dissent", "pov_dissent"))
    )


def build_verdict(parsed, pages: list[dict], kind: str, sources=None) -> dict:
    """Check the judge's output and put the original dissent text back in by ID."""
    where = "judge verdict"
    if not isinstance(parsed, dict):
        raise PageError(f"{where}: the judge did not return a verdict", "invalid_judge_json")
    povs = [p["pov"] for p in pages]
    names = [p["seat"].strip().lower() for p in pages]

    def resolve(value, _where):
        text = _line(value).strip(" .:*[]()")
        match = re.match(r"P(\d+)\b", text, re.I)
        if match and f"P{int(match.group(1))}" in povs:
            return f"P{int(match.group(1))}"
        if names.count(text.lower()) == 1:
            return povs[names.index(text.lower())]
        raise PageError(f"{where}: unknown POV {text!r}", "unknown_pov")

    positions = _positions(parsed, "pov", resolve, povs, where, "pov")
    recommendation = _text(parsed, "recommendation", where)
    claims, checked = _claims(parsed, kind, sources, where)

    known = {d["id"]: {"pov": p["pov"], "seat": p["seat"], **d} for p in pages for d in p["dissent"]}
    carried = parsed.get("carried_dissent")
    if not isinstance(carried, list):
        raise PageError(f"{where}: carried_dissent is missing", "dropped_dissent")
    carried = {_line(i).strip(" .:*[]()").upper() for i in carried}
    if carried - set(known):
        raise PageError(f"{where}: unknown dissent ID: {', '.join(sorted(carried - set(known)))}", "unknown_dissent")
    if set(known) - carried:
        raise PageError(f"{where}: dropped dissent ID: {', '.join(sorted(set(known) - carried))}", "dropped_dissent")

    added = _dissent(parsed, "pov_dissent", "pov", resolve, where)
    _require_dissent(positions, added, "pov", where)
    _check_citations(
        [recommendation, *checked, _line(parsed.get("synthesis")), *(p["reason"] for p in positions.values()),
         *(d[k] for d in added for k in ("instead", "why"))],
        sources, where, require=False,
    )
    seat_of = {p["pov"]: p["seat"] for p in pages}
    counts: dict[str, int] = {}
    dissent = list(known.values())
    for entry in added:
        counts[entry["pov"]] = counts.get(entry["pov"], 0) + 1
        dissent.append(
            {
                "pov": entry["pov"],
                "seat": seat_of[entry["pov"]],
                "id": f"{entry['pov']}-POV{counts[entry['pov']]}",
                "voice": None,
                "model": None,
                "instead": entry["instead"],
                "why": entry["why"],
                "added_by": "judge",
            }
        )
    rest = {k: parsed[k] for k in ("synthesis", "contradictions", "unresolved") if k in parsed}
    by_pov = {p["pov"]: p for p in pages}
    return {
        "positions": [{"pov": p, "seat": seat_of[p], **positions[p]} for p in povs],
        "recommendation": recommendation,
        **claims,
        "dissent": dissent,
        **rest,
        # Kept for readers of the older output shape. Raw answers are in the top-level seat_reports.
        "seat_reports": [
            {
                "seat": seat_of[p],
                "model": " + ".join(v["model"] for v in by_pov[p]["positions"]) or "one voice",
                "findings": by_pov[p].get("recommendation") or positions[p]["reason"],
            }
            for p in povs
        ],
    }


# --- the report the human reads -----------------------------------------------------------


def _own(position: dict) -> str:
    if position["objections"] is None:
        return ""
    return f"{position['bottom_line']} Objections: {position['objections']}".strip()


def _claims_md(block: dict, kind: str, level: str) -> list[str]:
    out = []
    for key in QUESTION_TYPES[kind]:
        out += [f"{level} {HEADINGS[key]}", ""]
        out += [f"- {c['point']} ({c['source']})" for c in block[key]] or ["- None listed."]
        out.append("")
    return out


def _dissent_md(panel: dict, pages: list[dict]) -> list[str]:
    out = []
    voices = {(p["pov"], v["voice"]): v for p in pages for v in p["positions"]}
    for d in panel.get("dissent", []):
        who = f"{d['seat']}, {d['voice']} ({d['model']})" if d["voice"] else f"{d['seat']}, the whole POV"
        out += [f"**{d['id']}: {who}**", "", f"- Would do instead: {d['instead']}", f"- Why: {d['why']}"]
        if d["added_by"] == "code":
            out.append("- Note: the merge did not list this. It comes from the voice's own closing lines.")
        elif d["voice"] and _own(voices[(d["pov"], d["voice"])]):
            out.append(f"- In its own words: {_own(voices[(d['pov'], d['voice'])])}")
        out.append("")
    status = []
    for p in pages:
        who = f"- {p['seat']} ({p['pov']}): "
        if not p["merged"]:
            status.append(who + p["note"])
            continue
        if not p["dissent"]:
            status.append(who + f"the merge read all {len(p['positions'])} voices as agreed.")
        if len({v["model"] for v in p["positions"]}) == 1:
            status.append(who + "every voice is the same model, so agreement here is weak evidence.")
        for v in p["positions"]:
            if v["engine"]:
                status.append(who + f"{v['voice']} ({v['model']}) is {ENGINE_NOTE}")
        heard = {d["voice"] for d in p["dissent"]}
        quiet = [f"{v['voice']} ({v['model']})" for v in p["positions"]
                 if v["objections"] is None and v["voice"] not in heard]
        if quiet:
            status.append(
                who + f"{', '.join(quiet)} did not state its objections in a closing line, so only the "
                "merge's reading says it agreed. Its raw answer is in seat_reports."
            )
    return out + status + [""]


def render_report(topic: str, panel: dict, pages: list[dict] | None, kind: str, merge_note: str = "",
                  sources=None) -> str:
    """Recommendation, pros and cons, dissent, then the detail behind them."""
    out = [f"# {_line(topic)}", ""]
    if pages is None or "positions" not in panel:
        out += [PAGES_OFF_NOTE if pages is None else LEGACY_NOTE, "", "## Judge's synthesis", "",
                panel["synthesis"], ""]
        if pages:
            out += ["## Dissent", "", *_dissent_md({}, pages)]
    else:
        out += ["## Recommendation", "", panel["recommendation"], "", *_claims_md(panel, kind, "##")]
        out += ["## Dissent", "", *_dissent_md(panel, pages)]
        out += ["## Where each POV stood", ""]
        out += [f"- {p['seat']} ({p['pov']}): {p['stance']}. {p['reason']}" for p in panel["positions"]]
        out.append("")
        for p in pages:
            if not p["merged"]:
                continue
            out += [f"## POV page: {p['seat']} ({p['pov']})", "", p["recommendation"], ""]
            out += _claims_md(p, kind, "###")
            out += ["### Voices", ""]
            for v in p["positions"]:
                out.append(f"- {v['voice']} ({v['model']}): {v['stance']}. {v['reason']}")
                if _own(v):
                    out.append(f"  - In its own words: {_own(v)}")
            out += ["", "Dissent: " + (", ".join(d["id"] for d in p["dissent"]) or "none listed"), ""]
        out += ["## Judge's synthesis", "", _line(panel.get("synthesis")), ""]
    if panel.get("unresolved"):
        out += ["## Unresolved", "", *(f"- {_line(u)}" for u in panel["unresolved"]), ""]
    if merge_note:
        out += ["## About this run", "", merge_note, ""]
    if sources:
        out += ["## Sources", "", *(f"- [S{i}] {_line(s.title)}: {s.url}" for i, s in enumerate(sources, 1)), ""]
    return "\n".join(out)
