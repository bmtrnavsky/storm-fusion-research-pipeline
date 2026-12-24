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
  it into a dissent entry when the merge listed none for that voice. When a voice skips the line,
  the report names it and quotes its whole answer.
"""

from __future__ import annotations

import json
import re
from difflib import SequenceMatcher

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
MAX_REFS = 4  # reference models per moa block, on both paths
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
    if not isinstance(kind, str) or kind not in QUESTION_TYPES:
        raise PageError(
            f"question_type must be one of {sorted(QUESTION_TYPES)}, not {kind!r}", "bad_arguments"
        )
    for slot in source.get("lineup") or []:
        for member in [slot, *((slot.get("moa") or {}).get("reference_models") or [])]:
            if not isinstance(member.get("engine", False), bool):
                raise PageError(f"engine must be true or false, not {member['engine']!r}", "bad_arguments")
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
    for slot in lineup:
        refs = (slot.get("moa") or {}).get("reference_models") or []
        if len(refs) > MAX_REFS:
            raise PageError(f"Too many MoA reference models: {len(refs)} > cap of {MAX_REFS}.", "bad_arguments")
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
    """(slot, chosen_by, note). The user's pick, else the judge model, and the note says so."""
    if merge:
        return merge, "you", ""
    note = JUDGE_MERGES_NOTE
    if any((s.get("moa") or {}).get("aggregator") for s in lineup):
        note += " A moa aggregator is only used when POV pages are off."
    return judge, "judge", note


# --- what a voice says about itself -----------------------------------------------------

CLOSING_LINES = (
    "\nThen close with exactly these two lines, in your own words:\n"
    "BOTTOM LINE: what you would do, in one sentence.\n"
    "OBJECTIONS: what you would refuse to sign off on and the specific reason, or none."
)
_LEAD = r"^[ \t>*_#\-]*(?:\d+[.)][ \t]*)?[ \t*_]*"
_TAIL = r"\b[ \t*_]*(?:\([^)\n]{0,40}\))?[ \t*_]*(?:[:\uff1a]|[-\u2013\u2014](?=\s)|$)[ \t*_]*"
_OBJECTIONS_RE = re.compile(_LEAD + r"OBJECTIONS?" + _TAIL, re.I | re.M)
_BOTTOM_RE = re.compile(_LEAD + r"BOTTOM LINE" + _TAIL, re.I | re.M)
# A bare "none", alone or followed by a "Key findings:" or "Sources:" heading. Any other text
# after it counts as an objection: a spare dissent is cheap, a lost one is not.
_NONE_RE = re.compile(
    r"^\W*(?:none|no objections?|nothing|n/?a)(?: identified| noted| to raise| at this time| from me)?"
    r"[ \t.*_!]*(?:$|\n[\s#*_]*(?:key findings|sources)[ \t*_]*:?[ \t*_]*(?:\n|$))",
    re.I,
)


def _means_none(raw: str) -> bool:
    return bool(_NONE_RE.match(raw.strip()))


def _line(value) -> str:
    """One line of text: model output cannot forge headings or list items in the report."""
    return " ".join(str(value).split()) if value is not None else ""


def _last(pattern: re.Pattern, text: str):
    match = None
    for match in pattern.finditer(text):
        pass
    return match


def own_words(text: str) -> dict:
    """The voice's closing lines, word for word. ``objections`` is None when it wrote none.

    ``objects`` is False only when the line plainly says there is no objection.
    """
    bottom = _last(_BOTTOM_RE, text)
    # The first header after BOTTOM LINE, so a list of "Objection:" lines is kept whole.
    objections = _OBJECTIONS_RE.search(text, bottom.end()) if bottom else None
    objections = objections or _last(_OBJECTIONS_RE, text)

    def section(match, other):
        if match is None:
            return ""
        end = other.start() if other is not None and other.start() > match.start() else len(text)
        return text[match.end() : end]

    raw = section(objections, bottom)
    return {
        "bottom_line": _line(section(bottom, objections)),
        "objections": _line(raw) or None,
        "objects": bool(raw.strip()) and not _means_none(raw),
    }


# --- one chance to fix quote marks ----------------------------------------------------------

QUOTE_RULE = (
    "\nUse quotation marks only around words copied exactly from a source above, with its [S#] in "
    "the same sentence. Write your own suggested wording and your emphasis without quotation marks."
)
# How much of the objection's wording has to survive a fix that should only touch quote marks.
SAME_ANSWER = 0.6


def can_fix_quotes(problems: list[str]) -> bool:
    """True when every problem is formatting. An invented source or URL is never sent back."""
    return bool(problems) and all(p.startswith(("quote ", "unrecognized citation marker")) for p in problems)


def quote_fix_prompt(prompt: str, answer: str, problems: list[str]) -> str:
    listed = "\n".join(f"- {p}" for p in problems)
    return (
        f"{prompt}\n\n=== YOUR ANSWER ===\n{answer}\n\n=== PROBLEMS ===\n{listed}\n\n"
        "Return your full answer again with only these problems fixed. Keep every position, "
        "objection, number and reason in the same words. Use quotation marks only around words "
        "copied exactly from a source, with its [S#] in the same sentence. For your own wording, "
        "emphasis or a paraphrase, remove the quotation marks. Write markers only as [S1] or "
        "[S1, S2]. Keep the closing lines. Return only the answer."
    )


def _words(text: str | None) -> list[str]:
    return re.findall(r"\w+", (text or "").lower())


def check_quote_fix(before: str, after: str, who: str) -> None:
    """Stop the run when a quote fix dropped or reworded what the voice objected to."""
    old, new = own_words(before), own_words(after)
    kept = old["objections"] is None or (
        old["objects"] <= new["objects"]
        and SequenceMatcher(None, _words(old["objections"]), _words(new["objections"]), False).ratio() >= SAME_ANSWER
    )
    same = SequenceMatcher(None, _words(before), _words(after), False).ratio()
    if not kept or same < SAME_ANSWER:
        raise PageError(f"{who}: the quote fix changed the answer, not only its quote marks",
                        "quote_fix_changed_answer")


def fixes_note(reports: list[dict]) -> str:
    count = sum("original" in r for r in reports)
    if not count:
        return ""
    some = "1 answer was sent back once to fix its" if count == 1 else f"{count} answers were sent back once to fix their"
    return f"{some} quote marks. The originals are saved in seat_reports."


def _hide_names(text: str, names: set[str], question: str, table: dict[str, str]) -> str:
    """Swap the lineup's model IDs for placeholders, and remember what each one stood for.

    ``table`` maps "[model 1]" to the exact words it replaced, so ``restore_names`` can put
    them back: an ID like "r1" may also be the rack an objection is about. A model that the
    question itself is about is left alone.
    """
    def swap(match):
        word = match.group(0)
        for token, original in table.items():
            if original == word:
                return token
        table[f"[model {len(table) + 1}]"] = word
        return f"[model {len(table)}]"

    names = {n for n in names if n.lower() not in question.lower()}
    if not names:
        return text
    pattern = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.sub(rf"(?<![\w.-])(?:{pattern})(?![\w-])", swap, text, flags=re.I)


def restore_names(value, table: dict[str, str]):
    """Undo ``_hide_names`` anywhere inside a merge or judge reply."""
    if isinstance(value, str):
        for token, original in table.items():
            value = re.sub(re.escape(token), lambda _m, o=original: o, value, flags=re.I)
        return value
    if isinstance(value, list):
        return [restore_names(v, table) for v in value]
    if isinstance(value, dict):
        return {k: restore_names(v, table) for k, v in value.items()}
    return value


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
    return " ".join([str(topic), str(seat["name"]), str(seat.get("brief") or ""), *map(str, seat.get("questions") or [])])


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


def merge_prompt(topic: str, seat: dict, reports: list[dict], kind: str, sources=None,
                 table: dict | None = None) -> str:
    """``table`` is filled with the hidden names, for ``build_page`` to restore."""
    question = _question_text(topic, seat)
    table = {} if table is None else table
    names = _model_names(reports)
    answers = "\n\n".join(
        f"=== {r['voice']} ===\n{_hide_names(r['findings'], names, question, table)}" for r in reports
    )
    asked = "\n".join(f"- {q}" for q in seat.get("questions") or []) or "- (none given)"
    labels = ", ".join(r["voice"] for r in reports)
    return (
        "You are merging several answers given from one point of view on a perspective panel. "
        "Report what each voice said. You are not a voice and you do not decide.\n"
        f"Point of view: {seat['name']}. {seat.get('brief') or ''}\n"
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
        "Refer to voices only by their labels. Copy any [model N] placeholder exactly."
    )


def _page_for_judge(page: dict, reports: list[dict], names: set[str], question: str, table: dict) -> str:
    head = f"=== {page['pov']}: {page['seat']} ==="
    if page["merged"]:
        shown = {
            k: ([{f: v for f, v in e.items() if f != "model"} for e in val] if isinstance(val, list) else val)
            for k, val in page.items()
            if k not in ("pov", "seat", "merged", "note")
        }
        body = json.dumps(shown, ensure_ascii=False, indent=1)
    else:
        own = "".join(f"\nDissent {d['id']}: {d['why']}" for d in page["dissent"])
        body = f"({page['note']})\n{reports[0]['findings']}{own}"
    return f"{head}\n{_hide_names(body, names, question, table)}"


def judge_prompt(topic: str, seats: list[dict], pages: list[dict], reports: list[dict], kind: str,
                 sources=None, table: dict | None = None) -> str:
    """``table`` is filled with the hidden names, for ``build_verdict`` to restore."""
    table = {} if table is None else table
    names = _model_names(reports)
    question = " ".join(_question_text(topic, s) for s in seats)
    chunks = "\n\n".join(
        _page_for_judge(p, [r for r in reports if r["pov"] == p["pov"]], names, question, table) for p in pages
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


def _own_dissent(voice: str, said: dict) -> dict:
    """A dissent entry made by code from the voice's own closing lines."""
    return {
        "voice": voice,
        "instead": said["bottom_line"] or "(not stated)",
        "why": said["objections"],
        "added_by": "code",
    }


def single_page(pov: str, seat: dict, report: dict) -> dict:
    """A POV with one voice: nothing to merge, and never reported as agreement.

    Its own objection still gets an ID, because the judge may recommend against it.
    """
    said = own_words(report["findings"])
    dissent = []
    if said["objects"]:
        entry = _own_dissent(report["voice"], said)
        dissent = [{"id": f"{pov}-{report['voice'][-1]}1", "voice": report["voice"], "model": report["model"],
                    **{k: entry[k] for k in ("instead", "why", "added_by")}}]
    return {
        "pov": pov,
        "seat": str(seat["name"]),
        "merged": False,
        "note": ENGINE_NOTE if report["engine"] else ONE_MODEL_NOTE,
        "positions": [],
        "own_words": said,
        "dissent": dissent,
    }


def build_page(parsed, pov: str, seat: dict, reports: list[dict], kind: str, sources=None,
               table: dict | None = None) -> dict:
    """Check the merge's output, then add IDs, model names and the voices' own words."""
    where = f"POV page {pov} ({seat['name']})"
    if not isinstance(parsed, dict):
        raise PageError(f"{where}: the merge model did not return a page", "invalid_page")
    parsed = restore_names(parsed, table or {})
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
        if label not in covered and said[label]["objects"]:
            dissent.append(_own_dissent(label, said[label]))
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
        "seat": str(seat["name"]),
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


def verdict_items(value) -> list[str]:
    """The judge's free-form lists as lines of text, whatever type the model sent."""
    lines = []
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, dict):
            sides = [f"{label}: {', '.join(map(str, item[key]))}" for key, label in
                     (("seats_for", "for"), ("seats_against", "against")) if isinstance(item.get(key), list)]
            weight = [f"weight: {item['weight']}"] if item.get("weight") else []
            item = f"{item.get('claim') or json.dumps(item, ensure_ascii=False)}" + (
                f" ({'; '.join(sides + weight)})" if sides or weight else "")
        if item not in (None, ""):
            lines.append(_line(item))
    return lines


def is_legacy_verdict(parsed, pages: list[dict]) -> bool:
    """An old-style judge reply, acceptable only when no POV had anything to merge."""
    return (
        isinstance(parsed, dict)
        and not any(p["merged"] or p["dissent"] for p in pages)
        and not any(k in parsed for k in ("positions", "recommendation", "carried_dissent", "pov_dissent"))
    )


def build_verdict(parsed, pages: list[dict], kind: str, sources=None, table: dict | None = None) -> dict:
    """Check the judge's output and put the original dissent text back in by ID."""
    where = "judge verdict"
    if not isinstance(parsed, dict):
        raise PageError(f"{where}: the judge did not return a verdict", "invalid_judge_json")
    parsed = restore_names(parsed, table or {})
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
         *(d[k] for d in added for k in ("instead", "why")),
         *verdict_items(parsed.get("unresolved")), *verdict_items(parsed.get("contradictions"))],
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
        return position["bottom_line"]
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
    last = None
    for d in panel.get("dissent", []):
        speaker = (d["pov"], d["voice"])
        if speaker != last:  # a voice's own words once, above all of its objections
            who = f"{d['voice']} ({d['model']})" if d["voice"] else "the whole POV"
            out += [""] if last else []
            out += [f"**{d['seat']}, {who}**", ""]
            if d["voice"] and d["added_by"] != "code" and speaker in voices and _own(voices[speaker]):
                out.append(f"- In its own words: {_own(voices[speaker])}")
            last = speaker
        out.append(f"- **{d['id']}.** Would do instead: {d['instead']} Why: {d['why']}")
        if d["added_by"] == "code":
            out.append("  - Note: these are the voice's own closing lines"
                       + (". The merge did not list this." if speaker in voices else ", from a POV with one voice."))
    out.append("")
    status = []
    for p in pages:
        who = f"- {p['seat']} ({p['pov']}): "
        if not p["merged"]:
            status.append(who + p["note"])
            if p["own_words"]["objections"] is None:
                status.append(who + "its voice gave no OBJECTIONS line. Its full answer is quoted at the end.")
            continue
        if not p["dissent"]:
            status.append(who + f"the merge read all {len(p['positions'])} voices as agreed.")
        if len({v["model"] for v in p["positions"]}) == 1:
            status.append(who + "every voice is the same model, so agreement here is weak evidence.")
        for v in p["positions"]:
            if v["engine"]:
                status.append(who + f"{v['voice']} ({v['model']}) is {ENGINE_NOTE}")
        quiet = [f"{v['voice']} ({v['model']})" for v in p["positions"] if v["objections"] is None]
        if quiet:
            status.append(
                who + f"{', '.join(quiet)} gave no OBJECTIONS line, so the merge may have missed or softened "
                "an objection. The full answer is quoted at the end."
            )
    return out + status + [""]


QUOTED_HEADING = "Full answers with no OBJECTIONS line"


def _quoted_answers(pages: list[dict], reports: list[dict]) -> list[str]:
    """Raw answers code could not find an objections line in: only a reader can check them."""
    out = []
    for p in pages:
        quiet = {v["voice"] for v in p["positions"] if v["objections"] is None}
        if not p["merged"] and p["own_words"]["objections"] is None:
            quiet = {r["voice"] for r in reports if r["pov"] == p["pov"]}
        for r in reports:
            if r["pov"] == p["pov"] and r["voice"] in quiet:
                out += [f"**{p['seat']} ({p['pov']}), {r['voice']} ({r['model']})**", ""]
                out += [f"> {line}".rstrip() for line in r["findings"].splitlines()] + [""]
    return [f"## {QUOTED_HEADING}", "", *out] if out else []


def _no_markup(text: str) -> str:
    """Model text cannot open a comment, a tag or a code fence that hides what follows."""
    text = re.sub(r"<(?=[!/?]|[a-zA-Z][^<\n]*>)|^<(?=[a-zA-Z])", "&lt;", text, flags=re.M)
    return text.replace("```", "\'\'\'").replace("~~~", "---")


def render_report(topic: str, panel: dict, pages: list[dict] | None, kind: str, merge_note: str = "",
                  sources=None, reports: list[dict] = ()) -> str:
    """Recommendation, pros and cons, dissent, then the detail behind them."""
    out = [f"# {_line(topic)}", ""]
    if pages is None or "positions" not in panel:
        out += [PAGES_OFF_NOTE if pages is None else LEGACY_NOTE, "", "## Judge's synthesis", "",
                panel["synthesis"], ""]
        if pages:
            out += ["## Dissent", "", *_dissent_md({}, pages)]
            out += [f"- {p['seat']} ({p['pov']}) in its own words: {_own(p['own_words'])}"
                    for p in pages if _own(p["own_words"])] + [""]
    else:
        out += ["## Recommendation", "", panel["recommendation"], "", *_claims_md(panel, kind, "##")]
        out += ["## Dissent", "", *_dissent_md(panel, pages)]
        own = {p["pov"]: _own(p["own_words"]) for p in pages if not p["merged"]}
        out += ["## Where each POV stood", ""]
        out += [f"- {p['seat']} ({p['pov']}): {p['stance']}. {p['reason']}"
                + (f" In its own words: {own[p['pov']]}" if own.get(p["pov"]) else "") for p in panel["positions"]]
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
    for key, heading in (("contradictions", "Contradictions"), ("unresolved", "Unresolved")):
        lines = verdict_items(panel.get(key))
        if lines:
            out += [f"## {heading}", "", *(f"- {line}" for line in lines), ""]
    if merge_note:
        out += ["## About this run", "", merge_note, ""]
    if sources:
        out += ["## Sources", "", *(f"- [S{i}] {_line(s.title)}: {s.url}" for i, s in enumerate(sources, 1)), ""]
    out += _quoted_answers(pages or [], list(reports))
    return _no_markup("\n".join(out))
