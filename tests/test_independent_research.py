"""Every voice does its own research, sees only what it found, and the overlap is reported."""

from __future__ import annotations

import json
import re
import threading
import urllib.request

import pytest
from helpers import FakeCtx, LLMResult, RecordingOpener
from retrieval import RetrievalError, Source
from test_brief import verdict

import panel
import research
import run_panel

SEATS = [{"name": "ops", "brief": "You run the floor.", "questions": ["Does it hold?"]}, {"name": "hr", "brief": "You hire."}]


class Host:
    """A Hermes with web tools, and models that search for different things."""

    def __init__(self, *, plan=None, answer=None, judged=None, search=None, extract=None):
        self.calls, self.web, self.lock = [], [], threading.Lock()
        self.plan, self.answer, self.judged, self.search, self.extract = plan, answer, judged, search, extract
        self.llm = self

    def complete(self, messages, **kw):
        text, model = messages[0]["content"], kw["model"]
        seat = text.split("You are the ")[1].split(" seat on")[0]
        kind = "plan" if "about to do your own research" in text else "answer"
        with self.lock:
            self.calls.append((kind, seat, model, text))
        if kind == "plan":
            return LLMResult(self.plan(seat, model) if self.plan else f"SEARCH: {seat} {model} evidence\nSEARCH: common topic", model=model)
        if self.answer:
            return LLMResult(self.answer(seat, model, text), model=model)
        own = re.findall(rf"\[S(\d+)\] About {seat} {model}", text)[0]
        return LLMResult(f"The plan holds up well enough [S{own}].\nBOTTOM LINE: Yes.\nOBJECTIONS: none", model=model)

    def complete_structured(self, **kw):
        self.calls.append(("judge", "", kw["model"], kw["instructions"]))
        out = (self.judged or verdict(pros=[{"point": "Orders stop late.", "source": ""}]))(kw["instructions"])
        return LLMResult(json.dumps(out), parsed=out, model=kw["model"])

    def dispatch_tool(self, tool, args):
        with self.lock:
            self.web.append((tool, args))
        if tool == "web_search":
            if self.search:
                return self.search(args)
            q = args["query"]
            return json.dumps({"success": True, "data": {"web": [
                {"title": f"About {q}", "url": f"https://x.test/{q.replace(' ', '-')}", "description": f"short {q}"}]}})
        if self.extract:
            return self.extract(args)
        return json.dumps({"results": [{"url": u, "content": f"Full page of {u.rsplit('/', 1)[1]}. " + "word " * 300} for u in args["urls"]]})

    def of(self, kind):
        return [c for c in self.calls if c[0] == kind]


def go(host, **extra):
    args = {"topic": "Add a second packing station?", "seats": SEATS, "lineup": [{"model": "m-a"}, {"model": "m-b"}],
            "judge": {"model": "judge-model"}, **extra}
    return json.loads(panel.make_panel_handler(host)(args))


def test_research_is_off_when_retrieval_is_omitted():
    host = Host(answer=lambda s, m, t: "Fine.\nBOTTOM LINE: Yes.\nOBJECTIONS: none")
    res = go(host)
    assert res["success"], res
    assert res["retrieval"]["mode"] == "off"
    assert not host.web and not host.of("plan")
    assert "unverified" in host.of("answer")[0][3]


def test_on_hermes_every_voice_researches_when_asked():
    host = Host()
    res = go(host, retrieval=True)
    assert res["success"], res
    assert len(host.of("plan")) == len(host.of("answer")) == 4 and len(host.of("judge")) == 1
    asked = {a["query"] for t, a in host.web if t == "web_search"}
    assert {"ops m-a evidence", "ops m-b evidence", "hr m-a evidence", "hr m-b evidence"} <= asked
    assert sum(t == "web_extract" for t, _ in host.web) == 4


def test_the_tool_description_says_research_is_opt_in():
    described = panel.PANEL_TOOL_SCHEMA["parameters"]["properties"]["retrieval"]["description"]
    assert "Off by default" in described
    assert "2-4" in described and "one model call per answer" in described
    assert "configured search provider" in described and "snippets only" in described
    assert "unverified" in described


def test_a_voice_never_sees_what_another_voice_found():
    host = Host()
    go(host, retrieval=True)
    for _, seat, model, text in host.of("answer"):
        titles = re.findall(r"\[S\d+\] About (.+?) \u2014", text)
        assert sorted(titles) == sorted([f"{seat} {model} evidence", "common topic"])
        assert f"Full page of {seat}-{model}-evidence" in text  # it read the page, not just the snippet


def test_one_number_means_one_page_to_everyone():
    host = Host()
    res = go(host, retrieval=True)
    urls = {}
    for _, _, _, text in [*host.of("answer"), *host.of("judge")]:
        for n, url in re.findall(r"\[S(\d+)\] About .+? \u2014 (\S+)", text):
            assert urls.setdefault(n, url) == url
    listed = {str(s["number"]): s["url"] for s in res["retrieval"]["sources"]}
    assert urls.items() <= listed.items()
    cited = re.search(r"\[S(\d+)\]\((\S+?)\)", res["appendix"] + res["report"])
    assert cited is None or listed[cited.group(1)] == cited.group(2)


def test_citing_a_page_it_never_found_is_refused():
    def answer(seat, model, text):
        mine = {int(n) for n in re.findall(r"\[S(\d+)\] About", text)}
        other = next(n for n in range(1, 6) if n not in mine)
        return f"It holds [S{other}].\nBOTTOM LINE: Yes.\nOBJECTIONS: none"
    res = go(Host(answer=answer), retrieval=True)
    assert res["code"] == "citation_mismatch" and "never shown" in res["error"]


def test_a_quote_from_someone_elses_page_loses_its_marks():
    def answer(seat, model, text):
        own = re.findall(rf"\[S(\d+)\] About {seat} {model}", text)[0]
        return f'It says "Full page of hr-m-b-evidence" [S{own}].\nBOTTOM LINE: Yes.\nOBJECTIONS: none'
    res = go(Host(answer=answer), retrieval=True)
    kept = {(r["seat"], r["model"].split("/")[-1]): bool(r.get("failed_quotes")) for r in res["seat_reports"]}
    assert kept == {("ops", "m-a"): True, ("ops", "m-b"): True, ("hr", "m-a"): True, ("hr", "m-b"): False}


def test_the_judge_sees_only_cited_sources_in_short():
    host = Host()
    go(host, retrieval=True)
    prompt = host.of("judge")[0][3]
    assert prompt.count("] About ") == 4 and "About common topic" not in prompt
    assert "word word word" not in prompt


def test_the_judge_cannot_cite_a_page_no_answer_used():
    def judged(prompt):
        unused = next(n for n in range(1, 6) if f"[S{n}] About" not in prompt)
        return verdict(pros=[{"point": "Orders stop late.", "source": f"[S{unused}]"}])(prompt)
    res = go(Host(judged=judged), retrieval=True)
    assert res["code"] == "citation_mismatch" and "never shown" in res["error"]


def test_the_overlap_is_reported():
    res = go(Host(), retrieval=True)
    assert res["retrieval"]["overlap"] == {"voices": 4, "pages": 5, "read_by_more_than_one": 1, "found_by_one_voice_only": 4}
    assert "4 voices found 5 different pages" in res["appendix"]
    research_part = res["appendix"].split("## What each voice looked up")[1]
    assert "ops m-a evidence" in research_part and "https://x.test/hr-m-b-evidence" in research_part


def test_the_calls_are_counted():
    res = go(Host(), retrieval=True)
    assert "Model calls: 9." in res["appendix"]
    assert sum(u["tokens"] for u in res["usage"]) == 8 * 10


def test_page_text_does_not_flood_the_result():
    res = go(Host(), retrieval=True)
    assert "word word word" not in json.dumps(res["retrieval"]) and "word word word" not in json.dumps(res["seat_reports"])


def test_what_the_human_said_reaches_every_voice_and_can_be_cited():
    def answer(seat, model, text):
        assert "5-6 hours a week" in text
        return "He has little time [S1].\nBOTTOM LINE: Yes.\nOBJECTIONS: none"
    host = Host(answer=answer)
    res = go(host, retrieval=True, context="Brad has 5-6 hours a week.")
    assert res["success"], res
    assert all("5-6 hours a week" in c[3] for c in host.calls)
    assert res["retrieval"]["overlap"]["pages"] == 5  # his facts are not research


def test_a_voice_that_plans_nothing_is_told_about():
    res = go(Host(plan=lambda s, m: "I would rather not." if m == "m-a" else f"SEARCH: {s} {m} evidence",
                  answer=lambda s, m, t: f"Fine [S{re.findall(r'.S(\d+). About', t)[0]}].\nBOTTOM LINE: Yes.\nOBJECTIONS: none"),
             retrieval=True)
    assert res["success"], res
    assert "gave no searches, so code searched the topic" in res["appendix"]


def test_a_voice_that_finds_nothing_stops_the_run():
    empty = Host(search=lambda a: json.dumps({"success": True, "data": {"web": []}}))
    res = go(empty, retrieval=True)
    assert res["code"] == "retrieval_failed" and not empty.of("answer")


def test_no_search_provider_says_so_before_any_answer():
    host = Host(search=lambda a: json.dumps({"success": False, "error": "No web search provider configured."}))
    res = go(host, retrieval=True)
    assert not res["success"] and "No web search provider" in res["error"] and not host.of("answer")
    assert "retrieval" in res["hint"]


def test_one_failed_search_or_unreadable_page_is_reported_not_hidden():
    def search(args):
        if args["query"] == "common topic":
            return json.dumps({"success": False, "error": "rate limited"})
        return json.dumps({"success": True, "data": {"web": [{"title": f"About {args['query']}", "url": f"https://x.test/{args['query'].replace(' ', '-')}", "description": "d"}]}})
    res = go(Host(search=search, extract=lambda a: json.dumps({"success": False, "error": "extract down"})), retrieval=True)
    assert res["success"], res
    assert "rate limited" in res["appendix"] and "extract down" in res["appendix"]


def test_research_can_be_off():
    host = Host(answer=lambda s, m, t: "Fine.\nBOTTOM LINE: Yes.\nOBJECTIONS: none")
    assert go(host, retrieval=False)["success"] and not host.web and not host.of("plan")


def test_with_the_brief_off_every_voice_still_researches():
    host = Host(judged=lambda p: {"seat_reports": [{"seat": "ops", "findings": "f"}], "synthesis": "ok", "contradictions": [], "unresolved": []})
    res = go(host, retrieval=True, brief=False)
    assert res["success"], res
    assert len(host.of("plan")) == 4 and res["retrieval"]["overlap"]["pages"] == 5


def test_there_is_no_way_to_ask_for_one_shared_list():
    assert not {"research", "retriever", "sources"} & set(panel.PANEL_TOOL_SCHEMA["parameters"]["properties"])
    host = Host()
    res = go(host, retrieval=True, top_k=3)
    assert res["success"] and len(host.of("plan")) == 4 and res["retrieval"]["overlap"]["voices"] == 4


class PerQuery:
    """A search backend that finds a different page for every query."""

    def __init__(self):
        self.queries = []

    def search(self, query, top_k=5):
        self.queries.append(query)
        return [Source(f"About {query}", f"https://x.test/{query.replace(' ', '-')}", f"short {query}")]


def test_host_code_with_its_own_search_gets_no_shared_list_either():
    search, host = PerQuery(), Host()
    host.dispatch_tool = None
    res = go(host, retriever=search)
    assert res["success"], res
    for _, seat, model, text in host.of("answer"):
        assert sorted(re.findall(r"\[S\d+\] About (.+?) \u2014", text)) == sorted([f"{seat} {model} evidence", "common topic"])


def test_one_model_still_gives_each_seat_its_own_pages():
    search = PerQuery()
    host = Host(answer=lambda s, m, t: f"Fine [S{re.findall(r'.S(\d+). About', t)[0]}].\nBOTTOM LINE: Yes.\nOBJECTIONS: none")
    host.dispatch_tool = None
    res = go(host, retriever=search, lineup=[{"model": "m-a"}])
    assert res["success"] and not host.of("plan") and len(set(search.queries)) == 2
    shown = [set(re.findall(r"\[S(\d+)\] About", c[3])) for c in host.of("answer")]
    assert shown[0].isdisjoint(shown[1])


def cli(tmp_path, monkeypatch, capsys, *argv, **extra):
    search, bodies = PerQuery(), []

    def factory(body):
        text, model = body["messages"][0]["content"], body["model"]
        if "panel judge" in text[:200]:
            kind = "judge"
            out = json.dumps(verdict(pros=[{"point": "Orders stop late.", "source": ""}])(text) if extra.get("brief", True) else
                             {"seat_reports": [{"seat": "ops", "findings": "f"}], "synthesis": "ok", "contradictions": [], "unresolved": []})
        else:
            seat = text.split("You are the ")[1].split(" seat on")[0] if "You are the aggregator" not in text[:80] else "merge"
            kind = "plan" if "about to do your own research" in text else "merge" if seat == "merge" else "answer"
            own = re.findall(rf"\[S(\d+)\] About {seat} {model}", text) or re.findall(r"\[S(\d+)\] About", text)
            out = f"SEARCH: {seat} {model} evidence" if kind == "plan" else (
                f"The plan holds up well enough{f' [S{own[0]}]' if own else ''}.\nBOTTOM LINE: Yes.\nOBJECTIONS: none")
        bodies.append((kind, model, text))
        return {"model": model, "choices": [{"message": {"content": out}, "finish_reason": "stop"}], "usage": {"total_tokens": 7}}

    monkeypatch.setattr(urllib.request, "build_opener", lambda *a, **k: RecordingOpener(factory))
    monkeypatch.setattr(run_panel, "make_retriever", lambda **k: search)
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"topic": "Add a second packing station?", "seats": SEATS, "lineup": [{"model": "m-a"}, {"model": "m-b"}],
                             "judge": {"model": "judge-model"}, **extra}), encoding="utf-8")
    run_panel.main([str(f), "--base-url", "https://api.example.test", "--retrieval", "on", *argv])
    out = capsys.readouterr().out
    return (out if "--dry-run" in argv else json.loads(out)), bodies


def test_the_command_line_gives_every_voice_its_own_research(tmp_path, monkeypatch, capsys):
    res, bodies = cli(tmp_path, monkeypatch, capsys, context="Brad has 5-6 hours a week.")
    assert res["success"], res
    assert [k for k, *_ in bodies].count("plan") == 4 and "Model calls: 9." in res["appendix"]
    for kind, _, text in bodies:
        if kind == "answer":
            assert len(re.findall(r"\[S\d+\] About", text)) == 1
        assert "5-6 hours a week" in text
    assert res["retrieval"]["overlap"] == {"voices": 4, "pages": 4, "read_by_more_than_one": 0, "found_by_one_voice_only": 4}
    assert "## What each voice looked up" in res["appendix"]


def test_the_dry_run_counts_the_research_calls(tmp_path, monkeypatch, capsys):
    out, bodies = cli(tmp_path, monkeypatch, capsys, "--dry-run")
    assert "Total calls: 9 = 4 voice answers + 4 to pick searches + 1 judge" in out and not bodies


def test_replay_keeps_each_voice_to_its_own_pages(tmp_path, monkeypatch, capsys):
    first, _ = cli(tmp_path, monkeypatch, capsys)
    saved = tmp_path / "saved.json"
    saved.write_text(json.dumps(first), encoding="utf-8")
    again, bodies = cli(tmp_path, monkeypatch, capsys, "--answers", str(saved))
    assert again["success"] and [k for k, *_ in bodies] == ["judge"]
    assert again["seat_reports"] == first["seat_reports"] and again["retrieval"]["overlap"] == first["retrieval"]["overlap"]
    mine = first["seat_reports"][0]["sources"][0]["number"]
    other = next(s["number"] for r in first["seat_reports"][1:] for s in r["sources"] if s["number"] != mine)
    first["seat_reports"][0]["findings"] = f"Stolen [S{other}].\nBOTTOM LINE: Yes.\nOBJECTIONS: none"
    saved.write_text(json.dumps(first), encoding="utf-8")
    bad, _ = cli(tmp_path, monkeypatch, capsys, "--answers", str(saved))
    assert bad["code"] == "citation_mismatch" and "never shown" in bad["error"]


def test_with_the_brief_off_models_inside_one_slot_do_not_share_pages(tmp_path, monkeypatch, capsys):
    slot = {"moa": {"reference_models": [{"model": "m-a"}, {"model": "m-b"}], "aggregator": {"model": "agg"}}}
    res, bodies = cli(tmp_path, monkeypatch, capsys, brief=False, lineup=[slot])
    assert res["success"], res
    for kind, _, text in bodies:
        if kind == "answer":
            assert len(re.findall(r"\[S\d+\] About", text)) == 1
    assert res["appendix"].count("evidence, https://x.test/") == 4


@pytest.mark.parametrize("text, want", [
    ("SEARCH: a b c\nSEARCH: a b c\nsearch: d e", ["a b c", "d e"]),
    ("1. SEARCH: \"quoted words\"\n- **SEARCH:** bold one", ["quoted words", "bold one"]),
    ("no plan", []), ("\n".join(f"SEARCH: query {n}" for n in range(9)), [f"query {n}" for n in range(4)]),
])
def test_reading_a_plan(text, want):
    assert research.read_plan(text) == want


def test_only_web_addresses_come_back():
    host = Host(search=lambda a: json.dumps({"success": True, "data": {"web": [
        {"title": "x", "url": "javascript:alert(1)"}, {"title": "y", "url": "file:///etc/passwd"}, {"title": "ok", "url": "https://x.test/a"}, "junk"]}}))
    assert [s.url for s in research.HermesWeb(host).search("q")] == ["https://x.test/a"]


@pytest.mark.parametrize("raw", ["not json", "[]", None])
def test_a_broken_tool_reply_is_an_error(raw):
    host = Host(search=lambda a: raw)
    with pytest.raises(RetrievalError):
        research.HermesWeb(host).search("q")


def test_a_plain_context_without_web_tools_is_unchanged():
    class LLM(Host):
        pass
    host = LLM(answer=lambda s, m, t: "Fine.\nBOTTOM LINE: Yes.\nOBJECTIONS: none")
    res = json.loads(panel.make_panel_handler(FakeCtx(host))({"topic": "t", "seats": SEATS, "lineup": [{"model": "m-a"}, {"model": "m-b"}], "judge": {"model": "j"}}))
    assert res["success"] and res["retrieval"]["mode"] == "off"


def test_a_voice_weighs_both_sides_of_its_own_view_and_makes_its_own_call():
    host = Host()
    go(host, retrieval=True)
    for _, _, _, text in host.of("plan"):
        assert "the pros and the cons as this seat sees them" in text and "against your first" not in text
    for _, _, _, text in host.of("answer"):
        assert "then make your own call" in text and "do not aim for a middle position" in text


def test_voices_are_asked_for_first_hand_evidence_but_not_told_where_to_look():
    host = Host()
    go(host, retrieval=True)
    for _, _, _, text in [*host.of("plan"), *host.of("answer")]:
        assert "first-hand" in text and "sells" in text
    assert all("Where you look is up to you" in c[3] for c in host.of("plan"))


# --- the final review: real problems in normal use ----------------------------------------


@pytest.mark.parametrize("brief", [True, False])
def test_the_humans_facts_reach_everyone_when_research_is_off(tmp_path, monkeypatch, capsys, brief):
    old = {"seat_reports": [{"seat": "ops", "findings": "f"}], "synthesis": "ok", "contradictions": [], "unresolved": []}
    host = Host(answer=lambda s, m, t: "Fine.\nBOTTOM LINE: Yes.\nOBJECTIONS: none", judged=None if brief else lambda p: old)
    assert go(host, retrieval=False, brief=brief, context="Hard limit: 5k dollars.")["success"]
    assert len(host.calls) == 5 and all("Hard limit: 5k dollars." in c[3] for c in host.calls)
    res, bodies = cli(tmp_path, monkeypatch, capsys, "--retrieval", "off", context="Hard limit: 5k dollars.", brief=brief)
    assert len(bodies) >= 4 and all("Hard limit: 5k dollars." in text for _, _, text in bodies)


def test_voices_are_told_to_keep_the_humans_private_facts_out_of_searches():
    host = Host()
    go(host, retrieval=True, context="Client Acme Health had an outage.")
    assert all("Never put names, figures or other private details from it into a search" in c[3] for c in host.of("plan"))
    told = panel.PANEL_TOOL_SCHEMA["parameters"]["properties"]["context"]["description"]
    assert "search" in told and "private" in told


def test_a_stuck_search_cannot_hold_the_run(monkeypatch):
    monkeypatch.setattr(research, "SEARCH_SECONDS", 0.2)
    done = threading.Event()
    res = go(Host(search=lambda a: done.wait(5) and "{}"), retrieval=True)
    done.set()
    assert res["code"] == "retrieval_failed" and "took too long" in res["error"] and res["timing"]["total"] < 3


def test_searching_stops_at_the_run_limit(tmp_path, monkeypatch, capsys):
    done = threading.Event()
    host = Host(search=lambda a: done.wait(5) and "{}")
    res = go(host, retrieval=True, max_minutes=0.01)  # 0.6 seconds, and the judge's share is kept back
    assert not res["success"] and res["timing"]["total"] < 2
    monkeypatch.setattr(PerQuery, "search", lambda self, query, top_k=5: done.wait(5) and [])
    res, _ = cli(tmp_path, monkeypatch, capsys, "--max-minutes", "0.01")
    done.set()
    assert not res["success"] and res["timing"]["total"] < 2
