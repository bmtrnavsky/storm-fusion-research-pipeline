"""Each voice does its own research: it picks its searches, reads what they turn up, and answers from that.

The panel is only as diverse as what it reads. When every model answers from one shared list, four
models agree because they read the same pages. So a voice sees the pages it found and no others, and
code reports how much the voices' reading overlapped.

Nothing here calls a model. ``panel.py`` makes the calls and hands the text in.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

if __package__:
    from .citations import CitationError, extract_citations, normalize_url
    from .parallel import CallTimeout, bounded
    from .retrieval import RetrievalError, Source, compose_query, redact
else:
    from citations import CitationError, extract_citations, normalize_url
    from parallel import CallTimeout, bounded
    from retrieval import RetrievalError, Source, compose_query, redact

MAX_QUERIES = 4  # searches one voice may ask for
RESULTS_PER_QUERY = 5
MAX_PAGES = 5  # pages one voice reads in full; Hermes' web_extract takes five at a time
MAX_FOUND = 10  # sources one voice is shown
PAGE_CHARS = 6000
JUDGE_CHARS = 400
SEARCH_SECONDS = 180  # all of one voice's searching and reading
EVIDENCE = (
    "Prefer first-hand evidence: original studies and data, official documents, and people describing what "
    "they did themselves. A page that sells something is weak evidence for the thing it sells."
)
CONTEXT_TITLE = "What the human told every voice"


class HermesWeb:
    """Hermes' own web_search and web_extract, with whatever providers the human set up there."""

    def __init__(self, ctx: Any):
        self.dispatch = ctx.dispatch_tool

    def _call(self, tool: str, args: dict) -> dict:
        raw = self.dispatch(tool, args)
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise RetrievalError(f"{tool} did not return a result")
        if data.get("error") or data.get("success") is False:
            raise RetrievalError(redact(f"{tool}: {data.get('error') or 'failed'}")[:300])
        return data

    def search(self, query: str, top_k: int = RESULTS_PER_QUERY) -> list[Source]:
        block = self._call("web_search", {"query": query, "limit": top_k}).get("data")
        rows = block.get("web") if isinstance(block, dict) else None
        return [Source(title=str(r.get("title") or r["url"])[:300], url=str(r["url"]),
                       snippet=str(r.get("description") or "")[:2000])
                for r in rows or [] if isinstance(r, dict) and _is_web(r.get("url"))][:top_k]

    def read(self, urls: list[str]) -> dict[str, str]:
        rows = self._call("web_extract", {"urls": urls, "char_limit": PAGE_CHARS}).get("results")
        pages = {}
        for url, row in zip(urls, rows if isinstance(rows, list) else []):  # results keep the order asked for
            if isinstance(row, dict) and not row.get("error") and str(row.get("content") or "").strip():
                pages[url] = str(row["content"])[: PAGE_CHARS + 500]
        return pages


def _is_web(url: Any) -> bool:
    return isinstance(url, str) and url.lower().startswith(("https://", "http://")) and len(url) <= 2000


def plan_prompt(topic: str, seat: dict, context: str) -> str:
    """Asks one voice what it wants to look up. It is not shown anyone else's searches."""
    questions = "\n".join(f"- {q}" for q in seat.get("questions") or []) or "- (none given)"
    told = f"What the human told you:\n{context}\n" if context else ""
    private = (
        "What the human told you is private. Never put names, figures or other private details from it into a "
        "search, unless the topic itself names them.\n" if context else ""
    )
    return (
        f"You are the {seat['name']} seat on a perspective panel. You are about to do your own research.\n"
        f"Seat brief: {seat.get('brief') or ''}\n"
        f"Topic: {topic}\n{told}"
        f"You will have to answer these from this seat's viewpoint:\n{questions}\n\n"
        f"Choose 2 to {MAX_QUERIES} web searches that this seat would run to make a good decision. Between them, "
        f"look for the pros and the cons as this seat sees them. Where you look is up to you. {EVIDENCE} Each one is a short "
        f"search, under 15 words, and never private details about a person.\n{private}"
        "Reply with only the searches, one per line, each starting with SEARCH:"
    )


def told(context: str) -> str:
    """The human's facts, for a run with no research. With research they are source S1."""
    return f"\nWhat the human told you:\n{context}" if context else ""


def read_plan(text: str) -> list[str]:
    """The searches a voice asked for, in its order, without repeats."""
    found = re.findall(r"(?im)^[\s>*\-\d.)`]*SEARCH\s*:\**\s*(.+)$", text or "")
    queries = [" ".join(q.strip(" *`\"'\u201c\u201d").split())[:200] for q in found]
    return list(dict.fromkeys(q for q in queries if len(q) > 2))[:MAX_QUERIES]


def find(queries: list[str], searcher: Any, reader: Any, top_k: int = RESULTS_PER_QUERY) -> tuple[list[Source], list[str]]:
    """(sources, problems) for one voice. The best hits of each search are read in full."""
    ranked, problems, broken = [], [], None
    for query in queries:
        try:
            ranked.append(list(searcher.search(query, top_k=top_k) or []))
        except Exception as exc:  # one failed search is reported; the voice still has the others
            broken = exc
            problems.append(redact(f"search {query!r}: {exc}")[:300])
    found: dict[str, Source] = {}
    for place in range(top_k):  # first hit of every search, then the second hits
        for hits in ranked:
            if place < len(hits) and len(found) < max(MAX_FOUND, top_k):
                found.setdefault(normalize_url(hits[place].url), hits[place])
    sources = list(found.values())
    if not sources and broken is not None and not ranked:
        raise broken
    if not sources:
        raise RetrievalError("retrieval returned no sources")
    if reader is not None:
        try:
            pages = reader.read([s.url for s in sources[:MAX_PAGES]])
        except Exception as exc:
            pages = {}
            problems.append(redact(f"reading pages: {exc}")[:300])
        sources = [Source(title=s.title, url=s.url, snippet=s.snippet, content=pages.get(s.url) or s.content) for s in sources]
    return sources, problems


class Desk:
    """The research of one run. Every voice has its own shelf, and no voice sees another's."""

    def __init__(self, topic: str, asked: list[tuple[dict, str]], context: str, searcher: Any, reader: Any, top_k: int):
        self.topic, self.asked, self.context = topic, asked, context
        self.searcher, self.reader, self.top_k = searcher, reader, top_k
        self.notes = [{"queries": [], "sources": [], "problems": []} for _ in asked]
        self.everything: list[Source] = []
        self.owned: list[list[int]] = []

    def look_up(self, index: int, ask: Any, seconds: Any) -> None:
        """One voice's searches. ``ask`` puts the planning question to its model; ``seconds()`` is the time left."""
        seat, who = self.asked[index]
        mine = self.notes[index]
        fallback = compose_query(self.topic, seat["name"], seat.get("brief") or "")
        if ask is None:
            mine["queries"] = [fallback]
        else:
            mine["queries"] = read_plan(ask(plan_prompt(self.topic, seat, self.context)))
            if not mine["queries"]:
                mine["queries"] = [fallback]
                mine["problems"].append("gave no searches, so code searched the topic for it")
        allowed = seconds()
        try:
            mine["sources"], problems = bounded(
                lambda: find(mine["queries"], self.searcher, self.reader, self.top_k), allowed)
        except CallTimeout:
            seconds()  # says so itself when it was the run's own limit
            raise RetrievalError(f"searching took too long for seat {seat['name']!r}" + (f" ({who})" if who else "")) from None
        except RetrievalError as exc:
            raise RetrievalError(f"{exc} for seat {seat['name']!r}" + (f" ({who})" if who else "")) from None
        except Exception as exc:  # a bug in a search adapter still fails closed
            raise RetrievalError(redact(exc)) from None
        mine["problems"] += problems

    def close(self) -> None:
        """Number the pages. After this, every [S#] means one page."""
        self.everything, self.owned = number([m["sources"] for m in self.notes], self.context)

    def shown(self, index: int) -> str:
        return listing(self.everything, self.owned[index], full=True)

    def visible(self, index: int) -> list[Source]:
        return only(self.everything, self.owned[index])

    def cited(self, reports: list[dict]) -> list[int]:
        """What the judge may cite: the pages the answers used, and the human's own facts."""
        used = {n for r in reports for n in extract_citations(r["findings"])}
        return sorted({n for n in used if n <= len(self.everything)} | ({1} if self.context else set()))

    def overlap(self) -> dict:
        return overlap(self.owned, self.context)


def number(per_voice: list[list[Source]], context: str) -> tuple[list[Source], list[list[int]]]:
    """One list for the whole run, and which numbers belong to each voice.

    [S7] has to mean the same page to the voice, the judge, the checks and the reader. So the pages
    share one numbering, but each voice is only shown its own.
    """
    everything: list[Source] = []
    where: dict[str, int] = {}
    shared = []
    if context:
        everything.append(Source(title=CONTEXT_TITLE, url="", snippet=context, content=context))
        shared = [1]
    owned = []
    for sources in per_voice:
        mine = list(shared)
        for source in sources:
            key = normalize_url(source.url)
            if key not in where:
                everything.append(source)
                where[key] = len(everything)
            elif len(source.content) > len(everything[where[key] - 1].content):
                everything[where[key] - 1] = source
            if where[key] not in mine:
                mine.append(where[key])
        owned.append(mine)
    return everything, owned


def _flat(text: Any) -> str:
    return " ".join(str(text or "").split())


def listing(everything: list[Source], numbers: list[int], *, full: bool) -> str:
    """The numbered sources one reader may use: whole pages for a voice, a short line for the judge."""
    lines = ["Available sources, by number:"]
    for n in numbers:
        source = everything[n - 1]
        told = source.title == CONTEXT_TITLE and not source.url
        body = _flat(source.content or source.snippet) if full or told else _flat(source.snippet or source.content)[:JUDGE_CHARS]
        lines.append(f"- [S{n}] {_flat(source.title)}" + (f" \u2014 {_flat(source.url)}" if source.url else ""))
        if body:
            lines.append(f"    {body}")
    return "\n".join(lines)


def only(everything: list[Source], numbers: list[int]) -> list[Source]:
    """The same numbering with every other source blanked, so the checks see what this voice saw."""
    keep = set(numbers)
    return [s if n in keep else Source(title="", url="", snippet="") for n, s in enumerate(everything, 1)]


def check_own(text: str, numbers: list[int], who: str) -> None:
    """A voice may cite only what it found itself."""
    strange = sorted(extract_citations(text) - set(numbers))
    if strange:
        raise CitationError(f"{who}: cites " + ", ".join(f"[S{n}]" for n in strange) + ", which it was never shown")


def overlap(owned: list[list[int]], context: str) -> dict:
    """How independent the reading really was."""
    skip = {1} if context else set()
    counts = Counter(n for mine in owned for n in set(mine) - skip)
    shared = sum(c > 1 for c in counts.values())
    return {"voices": len(owned), "pages": len(counts), "read_by_more_than_one": shared,
            "found_by_one_voice_only": len(counts) - shared}


def overlap_note(stats: dict) -> str:
    return (f"Independent research: {stats['voices']} voices found {stats['pages']} different pages. "
            f"{stats['found_by_one_voice_only']} were found by one voice only, and "
            f"{stats['read_by_more_than_one']} by more than one.")


def brief_list(everything: list[Source], numbers) -> list[dict]:
    """Sources for the tool result. Page text stays out of it: 48 voices would return megabytes."""
    return [{"number": n, "title": everything[n - 1].title, "url": everything[n - 1].url,
             "snippet": _flat(everything[n - 1].snippet)[:JUDGE_CHARS], "read_in_full": bool(everything[n - 1].content)}
            for n in numbers]


def log(reports: list[dict], looked_up: list[dict]) -> str:
    """The appendix section on what each voice searched for, found and could not get."""
    def line(value):  # web text: one line, nothing that renders as a link, image or HTML
        return re.sub(r"[<>\[\]`|]", "", _flat(value))[:300]

    out = ["", "## What each voice looked up", ""]
    for report, mine in zip(reports, looked_up):
        out += [f"**{line(report['seat'])}, {line(report['model'])}**", ""]
        out += [f"- Searched: {line(q)}" for q in mine["queries"]]
        out += [f"- {'Read' if s.content else 'Found'}: {line(s.title)}, {line(s.url)}" for s in mine["sources"]]
        out += [f"- Problem: {line(p)}" for p in mine["problems"]]
        out.append("")
    return "\n".join(out)


def texts(value: Any) -> list[str]:
    """Every string inside a reply, on its own, so punctuation around one cannot hide a marker."""
    if isinstance(value, dict):
        return [t for v in value.values() for t in texts(v)]
    if isinstance(value, (list, tuple)):
        return [t for v in value for t in texts(v)]
    return [value] if isinstance(value, str) else []
