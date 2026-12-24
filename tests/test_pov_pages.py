"""POV pages: no objection may disappear before the human reads the final report.

Every rule runs through both paths: ``cli`` is run_panel.py against a fake endpoint,
``hermes`` is the storm_run_panel handler against a fake ``ctx.llm`` lane.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import signal
import threading
import time
import urllib.request

import pytest
from helpers import FakeCtx, LLMResult, RecordingOpener
from retrieval import Source

import panel
import run_panel

PATHS = ("cli", "hermes")
SOURCES = [
    Source(title="Throughput study", url="https://ops.example.test/t", snippet="pack rate rose 12 percent"),
    Source(title="Ergo", url="https://safety.example.test/e", snippet="reach limits"),
]
WHY = "The dock door is the bottleneck, so a second station only moves the queue."


def spec(models=("model-a", "model-b"), **extra):
    return {
        "topic": "Add a second packing station?",
        "seats": [{"name": "associate", "brief": "You pack boxes."}],
        "lineup": [{"model": m} for m in models],
        "judge": {"model": "judge-model"},
        **extra,
    }


def page(**over):
    base = {
        "positions": [
            {"voice": "Voice A", "stance": "agreed", "reason": "Capacity is short."},
            {"voice": "Voice B", "stance": "disagreed", "reason": "Wrong constraint."},
        ],
        "recommendation": "Add the station.",
        "pros": [{"point": "More capacity", "source": ""}],
        "cons": [{"point": "Costs floor space", "source": ""}],
        "dissent": [{"voice": "Voice B", "instead": "Fix the dock door first.", "why": WHY}],
    }
    base.update(over)
    return base


def verdict(**over):
    base = {
        "positions": [{"pov": "P1", "stance": "agreed", "reason": "Same call."}],
        "recommendation": "Add the station after a dock check.",
        "pros": [{"point": "Capacity", "source": ""}],
        "cons": [{"point": "Space", "source": ""}],
        "carried_dissent": ["P1-B1"],
        "pov_dissent": [],
        "synthesis": "Most voices back the station.",
    }
    base.update(over)
    return base


class Retriever:
    def search(self, query, top_k=5):
        return SOURCES[:top_k]


def run(path, tmp_path, monkeypatch, capsys, sp, *, voices=None, pages=None, judged=None,
        retrieval=False, argv=()):
    """Run one path. ``voices`` maps model -> text; ``pages`` is one page or a list."""
    voices = voices or {}
    page_list = pages if isinstance(pages, list) else [pages if pages is not None else page()]
    judged = verdict() if judged is None else judged
    calls = []

    def reply(kind, model, prompt):
        calls.append({"kind": kind, "model": model, "prompt": prompt})
        if kind == "voice":
            return voices.get(model, "Answer from the seat [S1]." if retrieval else "Answer from the seat.")
        if kind == "merge":
            n = sum(c["kind"] == "merge" for c in calls)
            return page_list[min(n, len(page_list)) - 1]
        return judged

    def classify(prompt):
        if "merging" in prompt[:200]:
            return "merge"
        return "judge" if "panel judge" in prompt[:200] else "voice"

    if path == "cli":
        def factory(body):
            prompt = body["messages"][0]["content"]
            out = reply(classify(prompt), body["model"], prompt)
            return {"choices": [{"message": {"content": out if isinstance(out, str) else json.dumps(out)},
                                 "finish_reason": "stop"}], "usage": {"total_tokens": 7}}

        opener = RecordingOpener(factory)
        monkeypatch.setattr(urllib.request, "build_opener", lambda *a, **k: opener)
        monkeypatch.setattr(run_panel, "make_retriever", lambda **k: Retriever())
        f = tmp_path / "panel.json"
        f.write_text(json.dumps(sp), encoding="utf-8")
        code = run_panel.main([str(f), "--base-url", "https://api.example.test",
                               "--retrieval", "on" if retrieval else "off", *argv])
        res = json.loads(capsys.readouterr().out)
        assert (code == 0) is res["success"]
        return res, calls

    class LLM:
        def complete(self, messages, **kw):
            return LLMResult(text=reply("voice", kw.get("model"), messages[0]["content"]),
                             model=kw.get("model") or "active")

        def complete_structured(self, **kw):
            prompt = kw["instructions"]
            out = reply(classify(prompt), kw.get("model"), prompt)
            if isinstance(out, str):
                return LLMResult(text=out, parsed=None, model=kw.get("model"))
            return LLMResult(text=json.dumps(out), parsed=copy.deepcopy(out), model=kw.get("model"))

    args = dict(sp)
    if retrieval:
        args["retriever"] = Retriever()
    return json.loads(panel.make_panel_handler(FakeCtx(LLM()))(args)), calls


@pytest.fixture(params=PATHS)
def go(request, tmp_path, monkeypatch, capsys):
    def _go(sp, **kw):
        return run(request.param, tmp_path, monkeypatch, capsys, sp, **kw)

    _go.path = request.param
    return _go


def kinds(calls):
    return [c["kind"] for c in calls]


# --- 1. one merge call per POV when more than one model answers ---------------------


def test_one_merge_call_per_multi_voice_pov(go):
    sp = spec()
    sp["seats"].append({"name": "supervisor", "brief": "You own the plan."})
    judged = verdict(
        positions=[{"pov": "P1", "stance": "agreed", "reason": "x"},
                   {"pov": "P2", "stance": "agreed", "reason": "y"}],
        carried_dissent=["P1-B1", "P2-B1"],
    )
    res, calls = go(sp, judged=judged)
    assert res["success"], res
    # Voices run together, then the merges, then the judge. Never out of that order.
    assert kinds(calls) == ["voice"] * 4 + ["merge"] * 2 + ["judge"]
    assert [p["pov"] for p in res["pov_pages"]] == ["P1", "P2"]


# --- 2. anonymous voices, mapped back by code ----------------------------------------


def test_merge_and_judge_never_see_model_names(go):
    res, calls = go(spec(), voices={"model-a": "As model-a I say yes.", "model-b": "Fix the door."})
    assert res["success"], res
    for call in calls:
        if call["kind"] in ("merge", "judge"):
            assert "Voice A" in call["prompt"] and "Voice B" in call["prompt"]
            assert "model-a" not in call["prompt"] and "model-b" not in call["prompt"]
    models = [p["model"] for p in res["pov_pages"][0]["positions"]]
    assert [m.split("/")[-1] for m in models] == ["model-a", "model-b"]
    assert res["panel"]["dissent"][0]["model"].endswith("model-b")


def test_a_model_the_question_is_about_is_not_blanked(go):
    sp = spec(topic="Should we move from model-a to something else?")
    _, calls = go(sp, voices={"model-a": "Leave model-a now.", "model-b": "Stay."})
    merge = next(c for c in calls if c["kind"] == "merge")
    assert "Leave model-a now." in merge["prompt"]


def test_same_model_twice_is_two_voices(go):
    res, _ = go(spec(("model-a", "model-a")))
    assert res["success"], res
    positions = res["pov_pages"][0]["positions"]
    assert [p["voice"] for p in positions] == ["Voice A", "Voice B"]
    assert [p["model"].split("/")[-1] for p in positions] == ["model-a", "model-a"]
    assert [r["voice"] for r in res["seat_reports"]] == ["Voice A", "Voice B"]


# --- 3. page shape and order ----------------------------------------------------------


def test_page_fields_in_order_with_ids_and_unverified_marks(go):
    res, calls = go(spec())
    pg = res["pov_pages"][0]
    order = [k for k in pg if k in ("positions", "recommendation", "pros", "cons", "dissent")]
    assert order == ["positions", "recommendation", "pros", "cons", "dissent"]
    assert pg["pros"][0]["source"] == "unverified"
    assert pg["dissent"][0]["id"] == "P1-B1"
    assert pg["dissent"][0]["why"] == WHY
    prompt = next(c for c in calls if c["kind"] == "merge")["prompt"]
    for rule in ("Do not soften", "rebut", "who was right"):
        assert rule in prompt


def test_unsourced_claim_cannot_pass_as_sourced(go):
    pg = page(pros=[{"point": "More capacity", "source": "industry report"}])
    res, _ = go(spec(), pages=pg)
    assert res["pov_pages"][0]["pros"][0]["source"] == "unverified"


# --- 4. research questions ------------------------------------------------------------


def test_research_question_uses_findings_and_weak_spots(go):
    def swap(d):
        d = dict(d)
        d["findings"], d["weak_spots"] = d.pop("pros"), d.pop("cons")
        return d

    res, calls = go(spec(question_type="research"), pages=swap(page()), judged=swap(verdict()))
    assert res["success"], res
    assert "findings" in res["pov_pages"][0] and "pros" not in res["pov_pages"][0]
    assert "weak_spots" in res["panel"]
    assert "Weak spots" in res["report"] and "Cons" not in res["report"]
    assert "weak_spots" in next(c for c in calls if c["kind"] == "judge")["prompt"]


def test_unknown_question_type_is_refused(go):
    res, calls = go(spec(question_type="vibes"))
    assert not res["success"] and res["code"] == "bad_arguments" and not calls


# --- 5. the judge ---------------------------------------------------------------------


def test_judge_reads_pages_and_original_dissent_survives_verbatim(go):
    res, calls = go(spec(), voices={"model-a": "RAWTEXT-A", "model-b": "RAWTEXT-B"})
    prompt = calls[-1]["prompt"]
    assert WHY in prompt and "P1-B1" in prompt
    assert "RAWTEXT-A" not in prompt
    entry = res["panel"]["dissent"][0]
    assert (entry["id"], entry["instead"], entry["why"]) == ("P1-B1", "Fix the dock door first.", WHY)


def test_judge_adds_a_pov_that_disagrees_with_it(go):
    judged = verdict(
        positions=[{"pov": "P1", "stance": "disagreed", "reason": "Different call."}],
        pov_dissent=[{"pov": "P1", "instead": "Wait a season.", "why": "Demand is unproven."}],
    )
    res, _ = go(spec(), judged=judged)
    assert res["success"], res
    assert [d["id"] for d in res["panel"]["dissent"]] == ["P1-B1", "P1-POV1"]
    assert "Demand is unproven." in res["report"]


# --- 6. display order -----------------------------------------------------------------


def test_report_reads_recommendation_then_pros_cons_then_dissent(go):
    res, _ = go(spec())
    text = res["report"]
    marks = ["## Recommendation", "## Pros", "## Cons", "## Dissent"]
    spots = [text.index(m) for m in marks]
    assert spots == sorted(spots)
    assert WHY in text and "P1-B1" in text and "model-b" in text
    assert list(res).index("report") < list(res).index("panel")


# --- 7. every raw answer --------------------------------------------------------------


MOA = {"moa": {"reference_models": [{"model": "ref-1"}, {"model": "ref-2"}],
               "aggregator": {"model": "agg"}}}


def one(tmp_path, monkeypatch, capsys, sp, **kw):
    return run("cli", tmp_path, monkeypatch, capsys, sp, **kw)


def test_inner_answers_become_voices(tmp_path, monkeypatch, capsys):
    res, calls = one(tmp_path, monkeypatch, capsys, spec(lineup=[MOA]),
                     voices={"ref-1": "INNER ONE", "ref-2": "INNER TWO"})
    assert res["success"], res
    assert [r["findings"] for r in res["seat_reports"]] == ["INNER ONE", "INNER TWO"]
    assert [c["model"] for c in calls] == ["ref-1", "ref-2", "judge-model", "judge-model"]
    assert res["merge"]["chosen_by"] == "judge" and "aggregator" in res["merge"]["note"]


def test_inner_answers_saved_with_pages_off(tmp_path, monkeypatch, capsys):
    legacy = {"seat_reports": [{"seat": "associate", "model": "m", "findings": "f"}], "synthesis": "ok"}
    res, _ = one(tmp_path, monkeypatch, capsys, spec(lineup=[MOA], pov_pages=False), judged=legacy,
                 voices={"ref-1": "INNER ONE", "ref-2": "INNER TWO", "agg": "MERGED"})
    assert res["success"], res
    (report,) = res["seat_reports"]
    assert report["findings"] == "MERGED"
    assert [a["findings"] for a in report["inner_answers"]] == ["INNER ONE", "INNER TWO"]


def test_paid_answers_and_pages_survive_a_stopped_run(go):
    res, _ = go(spec(), judged=verdict(carried_dissent=[]))
    assert not res["success"]
    assert len(res["seat_reports"]) == 2 and len(res["pov_pages"]) == 1


# --- 8. one model ---------------------------------------------------------------------


def test_single_model_pov_says_no_dissent_possible(go):
    judged = verdict(carried_dissent=[])
    res, calls = go(spec(("model-a",)), judged=judged)
    assert res["success"], res
    assert kinds(calls) == ["voice", "judge"]
    assert "one model, no dissent possible." in res["report"]
    assert "agreed" not in res["report"].split("## Dissent")[1].split("##")[0]
    assert res["pov_pages"][0]["note"] == "one model, no dissent possible."


def test_legacy_judge_on_single_model_run_is_accepted_but_flagged(go, valid_panel):
    res, _ = go(spec(("model-a",)), judged=valid_panel)
    assert res["success"], res
    assert res["panel"] == valid_panel
    assert "not checked" in res["report"]


# --- 9. outside engines ---------------------------------------------------------------


@pytest.mark.parametrize("slot", [
    {"provider": "moa", "model": "my-preset"},
    {"provider": "openrouter", "model": "openrouter/fusion"},
    {"model": "openrouter/fusion-flash:free"},
    {"model": "custom-blend", "engine": True},
])
def test_outside_engine_is_one_labeled_voice(go, slot):
    judged = verdict(carried_dissent=[])
    res, calls = go(spec(lineup=[slot]), judged=judged)
    assert res["success"], res
    assert "merge" not in kinds(calls)
    assert "inner dissent is not visible" in res["report"]
    assert "one model, no dissent possible" not in res["report"]
    assert res["seat_reports"][0]["engine"] is True


def test_engine_beside_a_model_is_labeled_in_the_page(go):
    res, calls = go(spec(lineup=[{"model": "model-a"}, {"model": "openrouter/fusion"}]))
    assert kinds(calls) == ["voice", "voice", "merge", "judge"]
    assert res["pov_pages"][0]["positions"][1]["engine"] is True
    assert "inner dissent is not visible" in res["report"]


# --- 10. settings ---------------------------------------------------------------------


OLD_JUDGE_SHA = "615abca7232a9bdeb1008eb770b12a6aec50d953c5ca77b43c262f684db1a999"


def test_pages_off_uses_the_old_judge_prompt_unchanged(go, valid_panel):
    res, calls = go(spec(pov_pages=False), judged=valid_panel)
    assert res["success"], res
    assert kinds(calls) == ["voice", "voice", "judge"]
    assert "pov_pages" not in res
    assert res["panel"] == valid_panel
    assert "POV pages are off" in res["report"]
    fixed = [{"seat": "s", "model": "m", "findings": "f"}]
    old = panel._judge_prompt("t", fixed) + panel._judge_prompt("t", fixed, SOURCES)
    assert hashlib.sha256(old.encode()).hexdigest() == OLD_JUDGE_SHA


def test_non_boolean_setting_is_refused(go):
    res, calls = go(spec(pov_pages="false"))
    assert not res["success"] and res["code"] == "bad_arguments" and not calls


def test_user_picks_the_merge_model(go):
    res, calls = go(spec(merge={"model": "merge-model"}))
    assert [c["model"] for c in calls if c["kind"] == "merge"] == ["merge-model"]
    assert res["merge"]["chosen_by"] == "you"


def test_no_merge_model_falls_back_to_the_judge_and_says_so(go):
    res, calls = go(spec())
    assert [c["model"] for c in calls if c["kind"] == "merge"] == ["judge-model"]
    assert "No merge model was set" in res["merge"]["note"]
    assert "No merge model was set" in res["report"]


def test_cli_flags_and_merge_endpoint_protection(tmp_path, monkeypatch, capsys, valid_panel):
    _, calls = one(tmp_path, monkeypatch, capsys, spec(), argv=("--merge-model", "picked"))
    assert [c["model"] for c in calls if c["kind"] == "merge"] == ["picked"]
    _, calls = one(tmp_path, monkeypatch, capsys, spec(), judged=valid_panel, argv=("--no-pov-pages",))
    assert "merge" not in kinds(calls)
    res, calls = one(tmp_path, monkeypatch, capsys,
                     spec(merge={"model": "m", "base_url": "https://evil.example.test"}))
    assert not res["success"] and not calls and "slot endpoints are disabled" in res["error"]


# --- 11. dry run ----------------------------------------------------------------------


def dry(tmp_path, capsys, sp, *argv):
    f = tmp_path / "p.json"
    f.write_text(json.dumps(sp), encoding="utf-8")
    assert run_panel.main([str(f), "--dry-run", *argv]) == 0
    return capsys.readouterr().out


def test_dry_run_counts_merge_calls(tmp_path, capsys):
    sp = spec()
    sp["seats"].append({"name": "supervisor", "brief": "b"})
    out = dry(tmp_path, capsys, sp)
    assert "Total calls: 7 = 4 voice answers + 2 POV merges + 1 judge" in out
    assert out.count("[POV merge]") == 2
    assert "No merge model was set" in out
    assert "Total calls: 5 = 4 voice answers + 0 POV merges + 1 judge" in dry(
        tmp_path, capsys, sp, "--no-pov-pages")


def test_dry_run_total_matches_the_calls_a_run_makes(tmp_path, monkeypatch, capsys):
    for sp in (spec(), spec(lineup=[MOA]), spec(("model-a",))):
        out = dry(tmp_path, capsys, sp)
        total = int(out.split("Total calls: ")[1].split()[0])
        judged = verdict() if len(sp["lineup"]) > 1 or "moa" in sp["lineup"][0] else verdict(carried_dissent=[])
        res, calls = one(tmp_path, monkeypatch, capsys, sp, judged=judged)
        assert res["success"] and len(calls) == total


# --- stop the run ---------------------------------------------------------------------


@pytest.mark.parametrize(("pg", "code"), [
    (page(positions=page()["positions"][:1]), "missing_voice"),
    (page(positions=page()["positions"] + [{"voice": "Voice C", "stance": "agreed", "reason": "x"}]), "unknown_voice"),
    (page(positions=page()["positions"] + [{"voice": "Voice B", "stance": "agreed", "reason": "x"}]), "duplicate_voice"),
    (page(dissent=[]), "missing_dissent"),
    (page(dissent=[{"voice": "Voice A", "instead": "x y", "why": "z w"}]), "missing_dissent"),
    (page(dissent=page()["dissent"] + [{"voice": "Voice Z", "instead": "x", "why": "y"}]), "unknown_voice"),
    (page(dissent=[{"voice": "Voice B", "instead": "Fix the door", "why": " "}]), "empty_dissent"),
    (page(dissent=[{"voice": "Voice B", "instead": "Fix the door", "why": "N/A"}]), "empty_dissent"),
    (page(positions=[page()["positions"][0], {"voice": "Voice B", "stance": "mostly", "reason": "x"}]), "invalid_page"),
    (page(recommendation=""), "invalid_page"),
    ("prose, not a page", "invalid_page"),
])
def test_bad_page_stops_the_run_before_the_judge(go, pg, code):
    res, calls = go(spec(), pages=pg)
    assert res["success"] is False and res["code"] == code, res
    assert "judge" not in kinds(calls)
    assert "panel" not in res


@pytest.mark.parametrize(("over", "code"), [
    ({"carried_dissent": []}, "dropped_dissent"),
    ({"carried_dissent": ["P1-B1", "P9-Z1"]}, "unknown_dissent"),
    ({"positions": []}, "missing_pov"),
    ({"positions": [{"pov": "P7", "stance": "agreed", "reason": "x"}]}, "unknown_pov"),
    ({"positions": [{"pov": "P1", "stance": "disagreed", "reason": "x"}]}, "missing_dissent"),
])
def test_bad_verdict_stops_the_run(go, over, code):
    res, _ = go(spec(), judged=verdict(**over))
    assert res["success"] is False and res["code"] == code, res
    assert "panel" not in res


def test_legacy_judge_reply_cannot_skip_the_dissent_check(go, valid_panel):
    res, _ = go(spec(), judged=valid_panel)
    assert res["success"] is False


CITED = dict(
    pros=[{"point": "Pack rate rose", "source": "[S1]"}],
    cons=[{"point": "Reach limits", "source": "[S2]"}],
)


def test_clean_cited_page_passes(go):
    res, _ = go(spec(), pages=page(**CITED), judged=verdict(**CITED), retrieval=True)
    assert res["success"], res
    assert res["pov_pages"][0]["pros"][0]["source"] == "[S1]"


@pytest.mark.parametrize("bad", [
    {"pros": [{"point": "Doubles output", "source": "[S9]"}]},
    {"recommendation": "Add it, see https://invented.example.test/x."},
    {"dissent": [{"voice": "Voice B", "instead": "Wait", "why": 'The study says "output fell by half" [S1].'}]},
])
def test_page_failing_citation_or_quote_check_stops_the_run(go, bad):
    res, calls = go(spec(), pages=page(**{**CITED, **bad}), retrieval=True)
    assert res["success"] is False and res["code"] == "citation_mismatch", res
    assert "judge" not in kinds(calls)


def test_judge_fields_are_citation_checked_too(go):
    judged = verdict(**{**CITED, "cons": [{"point": "Space", "source": "[S9]"}]})
    res, _ = go(spec(), pages=page(**CITED), judged=judged, retrieval=True)
    assert res["success"] is False and res["code"] == "citation_mismatch"


# --- the merge model gets it wrong: code still shows the objection --------------------


OBJECTING = ("Long answer.\n**BOTTOM LINE:** Do not add it.\n"
             "**OBJECTIONS:** The floor load rating fails at two stations.\nI will not sign that.")


def test_voices_are_asked_to_state_their_own_objections(go):
    _, calls = go(spec())
    assert "OBJECTIONS:" in calls[0]["prompt"]


def test_objection_the_merge_missed_is_added_by_code(go):
    """The merge marks everyone agreed. The voice's own words still reach the report."""
    pg = page(positions=[{"voice": v, "stance": "agreed", "reason": "Same."} for v in ("Voice A", "Voice B")],
              dissent=[])
    res, calls = go(spec(), pages=pg, voices={"model-b": OBJECTING})
    assert res["success"], res
    (entry,) = res["pov_pages"][0]["dissent"]
    assert entry["id"] == "P1-B1" and entry["added_by"] == "code"
    assert "floor load rating fails" in calls[-1]["prompt"]
    assert "The floor load rating fails at two stations. I will not sign that." in res["report"]
    # ... and the judge has to carry it like any other dissent.
    res, _ = go(spec(), pages=pg, voices={"model-b": OBJECTING}, judged=verdict(carried_dissent=[]))
    assert res["code"] == "dropped_dissent"


def test_softened_dissent_sits_beside_the_voices_own_words(go):
    soft = page(dissent=[{"voice": "Voice B", "instead": "Consider options", "why": "Some mild concerns."}])
    res, _ = go(spec(), pages=soft, voices={"model-b": OBJECTING})
    assert "floor load rating fails" in res["report"].split("## Dissent")[1].split("\n## ")[0]


def test_none_is_not_an_objection_and_a_missing_line_is_flagged(go):
    pg = page(positions=[{"voice": v, "stance": "agreed", "reason": "Same."} for v in ("Voice A", "Voice B")],
              dissent=[])
    res, _ = go(spec(), pages=pg, judged=verdict(carried_dissent=[]),
                voices={"model-a": "x\nBOTTOM LINE: Add it.\nOBJECTIONS: None."})
    assert res["success"], res
    assert res["pov_pages"][0]["dissent"] == []
    assert "Voice B" in res["report"] and "gave no OBJECTIONS line" in res["report"]


def test_every_line_of_a_multi_line_objection_is_kept():
    import pov_pages

    said = pov_pages.own_words(
        "## Objections\nearly heading\nBOTTOM LINE: Wait.\nOBJECTIONS:\nObjection: no permit.\nObjection: no budget."
    )
    assert said["bottom_line"] == "Wait."
    assert said["objections"] == "Objection: no permit. Objection: no budget."
    assert pov_pages.own_words("OBJECTIONS: No fire exit.\nBOTTOM LINE: Stop.")["objections"] == "No fire exit."


# --- replay ---------------------------------------------------------------------------


def test_saved_answers_replay_through_both_paths(tmp_path, monkeypatch, capsys, valid_panel):
    first, _ = one(tmp_path, monkeypatch, capsys, spec(), voices={"model-a": "ONE", "model-b": "TWO"})
    saved = tmp_path / "saved.json"
    saved.write_text(json.dumps(first), encoding="utf-8")
    argv = ("--answers", str(saved))
    new, calls = one(tmp_path, monkeypatch, capsys, spec(), argv=argv)
    assert kinds(calls) == ["merge", "judge"]
    assert [r["findings"] for r in new["seat_reports"]] == ["ONE", "TWO"]
    old, calls = one(tmp_path, monkeypatch, capsys, spec(), judged=valid_panel, argv=(*argv, "--no-pov-pages"))
    assert kinds(calls) == ["judge"]
    assert "ONE" in calls[0]["prompt"] and "TWO" in calls[0]["prompt"]
    out = dry(tmp_path, capsys, spec(), *argv)
    assert "Total calls: 2 = 0 voice answers + 1 POV merge + 1 judge" in out


def test_out_prints_the_readable_report(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(run_panel, "complete", lambda messages, slot, *a, **k: (
        json.dumps(page()) if "merging" in messages[0]["content"][:200]
        else json.dumps(verdict()) if "panel judge" in messages[0]["content"][:200] else "Answer.",
        slot["model"], 1, "stop"))
    f, out = tmp_path / "p.json", tmp_path / "out.json"
    f.write_text(json.dumps(spec()), encoding="utf-8")
    assert run_panel.main([str(f), "--base-url", "https://api.example.test", "--out", str(out)]) == 0
    shown = capsys.readouterr().out
    assert shown.index("## Recommendation") < shown.index("## Dissent") and WHY in shown
    assert json.loads(out.read_text(encoding="utf-8"))["seat_reports"]


def test_saved_answers_from_another_cast_are_refused(tmp_path, monkeypatch, capsys):
    first, _ = one(tmp_path, monkeypatch, capsys, spec())
    saved = tmp_path / "saved.json"
    saved.write_text(json.dumps(first), encoding="utf-8")
    res, calls = one(tmp_path, monkeypatch, capsys, spec(("model-a", "other")), argv=("--answers", str(saved)))
    assert not res["success"] and res["code"] == "bad_answers_file" and not calls


# --- findings from the independent review: ways a dissent was lost on a successful run -----


BLUE = page(dissent=[{"voice": "Voice B", "instead": "Use a blue label.", "why": "It reads better."}])


def test_trivial_dissent_cannot_hide_a_severe_one(go):
    res, _ = go(spec(), pages=BLUE, voices={
        "model-a": "BOTTOM LINE: Yes.\nOBJECTIONS: none",
        "model-b": "# Heading\nThe floor cannot carry it and will collapse. Also use a blue label."})
    assert res["success"], res
    assert "Voice B" in res["report"].split("gave no OBJECTIONS line")[0].splitlines()[-1]
    assert "floor cannot carry it and will collapse" in res["report"]
    assert "\n# Heading" not in res["report"]  # quoted, so it cannot pose as a report section


@pytest.mark.parametrize("field", ["dissent", "pov_dissent"])
def test_duplicate_json_keys_stop_the_run(tmp_path, monkeypatch, capsys, field):
    def twice(d):
        return json.dumps(d)[:-1] + f', "{field}": []}}'

    kw = {"pages": twice(page())} if field == "dissent" else {"judged": twice(verdict())}
    res, _ = one(tmp_path, monkeypatch, capsys, spec(), **kw)
    assert not res["success"]
    # Hermes parses for us, so the plugin rereads the text it was given.
    body = json.loads(json.dumps(page()))
    fake = LLMResult(text=json.dumps(page())[:-1] + ', "dissent": []}', parsed=body)
    assert panel._parsed(fake) is None
    assert panel._parsed(LLMResult(text=json.dumps(page()), parsed=body)) == body


def two_povs(**extra):
    sp = spec(("model-a",), **extra)
    sp["seats"].append({"name": "safety", "brief": "Stop-work call."})
    return sp


AGREE2 = [{"pov": p, "stance": "agreed", "reason": "Same."} for p in ("P1", "P2")]


def test_single_voice_objection_reaches_the_report(go):
    res, calls = go(two_povs(), voices={"model-a": OBJECTING},
                    judged=verdict(positions=AGREE2, carried_dissent=["P1-A1", "P2-A1"]))
    assert res["success"], res
    assert "OBJECTIONS:" in calls[0]["prompt"]
    assert "floor load rating fails" in res["report"].split("## Dissent")[1].split("\n## ")[0]
    assert "one model, no dissent possible." in res["report"]
    res, _ = go(two_povs(), voices={"model-a": OBJECTING}, judged=verdict(positions=AGREE2, carried_dissent=[]))
    assert res["code"] == "dropped_dissent"


def test_legacy_judge_reply_cannot_drop_a_single_voice_objection(go, valid_panel):
    res, _ = go(spec(("model-a",)), voices={"model-a": OBJECTING}, judged=valid_panel)
    assert not res["success"]


def test_single_voice_without_the_line_is_quoted_in_full(go):
    res, _ = go(spec(("model-a",)), voices={"model-a": "No. The floor will collapse."},
                judged=verdict(carried_dissent=[]))
    assert "The floor will collapse." in res["report"]


@pytest.mark.parametrize(("line", "objects"), [
    ("None.", False), ("None identified.", False), ("No objections to raise.", False),
    ("None.\n\nKey findings:\n1. Door width", False),
    # Anything else after "none" counts: a spare dissent is cheap, a lost one is not.
    ("None \u2014 the plan is sound.", True), ("None. The permit has expired.", True),
    ("None, the permit has expired.", True), ("No objections to raise. Stop; the permit expired.", True),
    ("none.\n\nKey findings aside, I refuse to sign off.", True), ("None.\nSources of danger: the rack.", True),
    ("None, but I refuse to sign for line 4.", True), ("None if the floor is rated.", True),
    ("None.\nActually the floor will collapse.", True), ("No fire exit.", True),
    ("Nothing holds the rack up.", True),
])
def test_what_counts_as_no_objection(line, objects):
    import pov_pages

    said = pov_pages.own_words(f"x\nBOTTOM LINE: y\nOBJECTIONS: {line}")
    assert said["objects"] is objects
    assert said["objections"] == " ".join(line.split())  # shown word for word either way


@pytest.mark.parametrize("head", ["5. OBJECTIONS:", "OBJECTIONS -", "OBJECTIONS (blocking):",
                                  "**Objections** \u2014", "OBJECTIONS\uff1a", "## Objections\n"])
def test_other_spellings_of_the_line(head):
    import pov_pages

    assert pov_pages.own_words(f"BOTTOM LINE: y\n{head} no permit")["objections"] == "no permit"


@pytest.mark.parametrize("seat", [{"name": "associate", "brief": None}, {"name": 7, "brief": "b"}])
def test_odd_seat_values_still_run(go, seat):
    res, _ = go(spec(seats=[seat]))
    assert res["success"], res


def test_unexpected_error_keeps_paid_answers(tmp_path, monkeypatch, capsys):
    import pov_pages

    monkeypatch.setattr(pov_pages, "build_page", lambda *a, **k: 1 / 0)
    res, _ = one(tmp_path, monkeypatch, capsys, spec())
    assert not res["success"] and len(res["seat_reports"]) == 2


def test_blanked_names_come_back_in_the_page(go):
    """The merge copies the placeholder. The report shows the word the voice wrote."""
    sp = spec(("b/r1", "gpt-4o"))
    pg = page(dissent=[{"voice": "Voice A", "instead": "Move it", "why": "Rack [model 1] will collapse"},
                       page()["dissent"][0]])
    res, calls = go(sp, voices={"b/r1": "Rack R1 will collapse", "gpt-4o": "As gpt-4o, fine."}, pages=pg,
                    judged=verdict(carried_dissent=["P1-A1", "P1-B1"], synthesis="See [model 1]."))
    merge = next(c for c in calls if c["kind"] == "merge")["prompt"]
    assert "Rack [model 1] will collapse" in merge and "gpt-4o" not in merge
    assert res["success"], res
    assert res["panel"]["dissent"][0]["why"] == "Rack R1 will collapse"
    assert res["panel"]["synthesis"] == "See R1."
    assert "R1" not in calls[-1]["prompt"]


def test_markup_cannot_hide_the_dissent(go):
    res, _ = go(spec(), judged=verdict(recommendation="``` Add it <!-- <details>"))
    assert "<!--" not in res["report"] and "<details" not in res["report"] and "```" not in res["report"]


def test_unresolved_items_are_citation_checked(go):
    judged = verdict(**CITED, unresolved=["See https://fabricated.example.test/z"])
    res, _ = go(spec(), pages=page(**CITED), judged=judged, retrieval=True)
    assert res["code"] == "citation_mismatch"


def test_engine_must_be_a_boolean(go):
    res, calls = go(spec(lineup=[{"model": "x", "engine": "true"}]))
    assert res["code"] == "bad_arguments" and not calls


# --- second review pass -----------------------------------------------------------------


def test_legacy_run_still_shows_the_voices_own_line(go, valid_panel):
    res, _ = go(spec(("model-a",)), judged=valid_panel,
                voices={"model-a": "BOTTOM LINE: Yes.\nOBJECTIONS: none\n\nKey findings:\n1. Permit expired"})
    assert res["success"] and "Permit expired" in res["report"]


def test_an_answer_that_fails_the_citation_check_is_kept_and_marked(go):
    res, _ = go(spec(), voices={"model-b": "Triples [S9]."}, retrieval=True)
    assert res["code"] == "citation_mismatch"
    assert [r["findings"] for r in res["seat_reports"]] == ["Answer from the seat [S1].", "Triples [S9]."]
    assert "rejected" not in res["seat_reports"][0] and "S9" in res["seat_reports"][1]["rejected"]


@pytest.mark.parametrize("agg", ["Triples [S9].", None])
def test_inner_answers_survive_a_failed_slot_merge(tmp_path, monkeypatch, capsys, agg):
    voices = {"ref-1": "ONE [S1]", "ref-2": "TWO [S1]", "agg": agg}
    if agg is None:  # the aggregator call itself fails
        real = run_panel.complete

        def flaky(messages, slot, *a, **k):
            if slot["model"] == "agg":
                raise RuntimeError("agg is down")
            return real(messages, slot, *a, **k)

        monkeypatch.setattr(run_panel, "complete", flaky)
    res, _ = one(tmp_path, monkeypatch, capsys, spec(lineup=[MOA], pov_pages=False), voices=voices, retrieval=True)
    assert not res["success"]
    assert [a["findings"] for a in res["seat_reports"][0]["inner_answers"]] == ["ONE [S1]", "TWO [S1]"]


@pytest.mark.parametrize("value", [5, "none", {"a": 1}, None])
def test_odd_unresolved_values_do_not_crash(go, valid_panel, value):
    for sp, judged in ((spec(pov_pages=False), dict(valid_panel, unresolved=value)),
                       (spec(), verdict(unresolved=value, contradictions=value))):
        res, _ = go(sp, judged=judged)
        assert res["success"], res
        assert "\n- n\n" not in res["report"]


@pytest.mark.parametrize("kind", [["research"], {"a": 1}])
def test_question_type_must_be_text(go, kind):
    res, calls = go(spec(question_type=kind))
    assert res["code"] == "bad_arguments" and not calls


def test_reference_model_cap_holds_on_both_paths(go):
    big = {"moa": {"reference_models": [{"model": f"r{i}"} for i in range(5)], "aggregator": {"model": "g"}}}
    res, calls = go(spec(lineup=[big]))
    assert not res["success"] and not calls and "cap of 4" in res["error"]


def test_hermes_refuses_a_moa_block_with_pages_off(tmp_path, monkeypatch, capsys):
    """It used to call the active model and ask none of the listed ones."""
    res, calls = run("hermes", tmp_path, monkeypatch, capsys, spec(lineup=[MOA], pov_pages=False))
    assert res["code"] == "bad_arguments" and not calls


def test_repeated_key_is_seen_behind_leading_prose():
    text = "Page for {seat}:\n" + json.dumps(page())[:-1] + ', "dissent": []}'
    assert panel._parsed(LLMResult(text=text, parsed=page())) is None


def test_placeholder_case_is_forgiven():
    import pov_pages

    assert pov_pages.restore_names("The [Model 1] rack", {"[model 1]": "R1"}) == "The R1 rack"


def test_a_less_than_sign_is_left_alone(go):
    res, _ = go(spec(), judged=verdict(recommendation="Hold until latency <p95 target."))
    assert "latency <p95 target" in res["report"]


def test_contradictions_are_shown(go, valid_panel):
    clash = [{"claim": "Payback in one season", "seats_for": ["a"], "seats_against": ["b"], "weight": "high"}]
    for sp, judged in ((spec(pov_pages=False), dict(valid_panel, contradictions=clash)),
                       (spec(), verdict(contradictions=clash))):
        res, _ = go(sp, judged=judged)
        assert "Payback in one season" in res["report"] and "high" in res["report"]


# --- third review pass --------------------------------------------------------------------


def test_inner_answers_survive_an_empty_slot_merge(tmp_path, monkeypatch, capsys):
    res, _ = one(tmp_path, monkeypatch, capsys, spec(lineup=[MOA], pov_pages=False),
                 voices={"ref-1": "ONE", "ref-2": "TWO", "agg": ""})
    assert res["code"] == "empty_seat_report"
    assert [a["findings"] for a in res["seat_reports"][0]["inner_answers"]] == ["ONE", "TWO"]


def test_unclosed_tag_at_the_start_of_a_line_is_escaped(go):
    res, _ = go(spec(), judged=verdict(recommendation="<style"))
    assert "\n<style" not in res["report"] and "&lt;style" in res["report"]


@pytest.mark.parametrize("extra", [{"unresolved": ["https://fabricated.example.test/z"]},
                                   {"contradictions": [{"claim": "Doubles output [S9]"}]}])
def test_old_format_verdict_lists_are_citation_checked(go, valid_panel, extra):
    for sp in (spec(pov_pages=False), spec(("model-a",))):
        res, _ = go(sp, judged=dict(valid_panel, **extra), retrieval=True)
        assert res["code"] == "citation_mismatch"


def test_repeated_key_is_seen_behind_another_object():
    text = "Schema: {}\n" + json.dumps(page())[:-1] + ', "dissent": []}'
    assert panel._parsed(LLMResult(text=text, parsed=page())) is None


# --- found on the live Hermes host --------------------------------------------------------


class HostLLM:
    """Hermes gives plugin calls 30 seconds by default and may fall back to another model."""

    def __init__(self, swap=None):
        self.swap, self.timeouts = swap or {}, []

    def complete(self, messages, **kw):
        self.timeouts.append(kw.get("timeout"))
        return LLMResult(text="Answer.\nBOTTOM LINE: Yes.\nOBJECTIONS: none",
                         model=self.swap.get(kw["model"], kw["model"]))

    def complete_structured(self, **kw):
        self.timeouts.append(kw.get("timeout"))
        out = page() if "merging" in kw["instructions"][:200] else verdict()
        return LLMResult(text=json.dumps(out), parsed=out, model=self.swap.get(kw["model"], kw["model"]))


def test_hermes_calls_ask_for_a_long_enough_timeout():
    llm = HostLLM()
    assert json.loads(panel.make_panel_handler(FakeCtx(llm))(spec()))["success"]
    assert llm.timeouts == [panel.CALL_TIMEOUT_SECONDS] * 4 and panel.CALL_TIMEOUT_SECONDS >= 300
    llm = HostLLM()
    panel.make_panel_handler(FakeCtx(llm))(spec(timeout=45))
    assert set(llm.timeouts) == {45}


@pytest.mark.parametrize("asked", ["model-b", "judge-model"])
def test_a_model_the_host_swapped_stops_the_run(asked):
    res = json.loads(panel.make_panel_handler(FakeCtx(HostLLM({asked: "stand-in-9"})))(spec()))
    assert not res["success"] and res["code"] == "model_swapped"
    assert asked in res["error"] and "stand-in-9" in res["error"]
    assert "stand-in-9" not in json.dumps(res["seat_reports"])


@pytest.mark.parametrize("got", ["model-b-flash", "model", "model-b-mini-2026-11-01"])
def test_a_smaller_or_shorter_name_is_still_a_swap(got):
    res = json.loads(panel.make_panel_handler(FakeCtx(HostLLM({"model-b": got})))(spec()))
    assert not res["success"] and res["code"] == "model_swapped"


def test_a_dated_or_prefixed_model_id_is_not_a_swap():
    swap = {"model-b": "model-b-2026-11-01", "judge-model": "vendor/judge-model"}
    res = json.loads(panel.make_panel_handler(FakeCtx(HostLLM(swap)))(spec()))
    assert res["success"], res


def test_a_voices_own_words_appear_once_under_dissent(go):
    """A real run repeated the same closing lines under every entry: 8,000 words nobody reads."""
    pg = page(dissent=[{"voice": "Voice B", "instead": f"Fix {n}", "why": f"Reason {n}"} for n in "123"])
    res, _ = go(spec(), pages=pg, voices={"model-b": OBJECTING},
                judged=verdict(carried_dissent=["P1-B1", "P1-B2", "P1-B3"]))
    section = res["report"].split("## Dissent")[1].split("\n## ")[0]
    assert section.count("The floor load rating fails") == 1
    for n in "123":
        assert f"P1-B{n}" in section and f"Fix {n}" in section and f"Reason {n}" in section


# --- backups, speed, and the one-time quote fix --------------------------------------------


class RouteLLM(HostLLM):
    """Answers depend on the provider: a dict of provider -> model name, or an exception."""

    def __init__(self, routes, sleep=0.0):
        super().__init__()
        self.routes, self.sleep, self.asked, self.live, self.peak = routes, sleep, [], 0, 0
        self.lock = threading.Lock()

    def _go(self, kw):
        with self.lock:
            self.asked.append((kw.get("provider"), kw["model"]))
            self.live += 1
            self.peak = max(self.peak, self.live)
        try:
            route = self.routes.get(kw.get("provider"))
            if callable(route):
                route()
            elif isinstance(route, Exception):
                raise route
            time.sleep(self.sleep)
            return route if isinstance(route, str) else kw["model"]
        finally:
            with self.lock:
                self.live -= 1

    def complete(self, messages, **kw):
        res = super().complete(messages, **kw)
        res.model, res.provider = self._go(kw), kw.get("provider") or "main"
        return res

    def complete_structured(self, **kw):
        res = super().complete_structured(**kw)
        res.model, res.provider = self._go(kw), kw.get("provider") or "main"
        return res


def hermes(llm, sp):
    return json.loads(panel.make_panel_handler(FakeCtx(llm))(sp))


def with_backup():
    sp = spec()
    sp["lineup"][1] = {"provider": "first", "model": "model-b",
                       "backups": [{"provider": "second", "model": "vendor/model-b"}]}
    return sp


@pytest.mark.parametrize("trouble", ["stand-in-9", RuntimeError("503 overloaded")])
def test_backup_provider_answers_with_the_same_model(trouble):
    llm = RouteLLM({"first": trouble})
    res = hermes(llm, with_backup())
    assert res["success"], res
    assert res["seat_reports"][1]["model"] == "second/vendor/model-b"
    assert "model-b did not answer through first" in res["report"]
    assert res["attempts"][0]["provider"] == "first"


def test_run_stops_when_every_route_fails():
    res = hermes(RouteLLM({"first": "stand-in-9", "second": RuntimeError("down")}), with_backup())
    assert not res["success"] and "first" in res["error"] and "second" in res["error"]
    assert res["code"] == "model_unavailable"


def test_a_stalled_call_moves_to_the_backup(monkeypatch):
    monkeypatch.setattr(panel, "TIMEOUT_GRACE_SECONDS", 0)
    started = time.monotonic()
    res = hermes(RouteLLM({"first": lambda: time.sleep(5)}), {**with_backup(), "timeout": 0.2})
    assert res["success"], res
    assert time.monotonic() - started < 3


@pytest.mark.parametrize("backups", [[{"provider": "x", "model": "other-model"}], [{"model": "model-b"}], "x"])
def test_a_backup_must_be_the_same_model_somewhere_else(backups):
    sp = spec()
    sp["lineup"][1]["backups"] = backups
    llm = RouteLLM({})
    res = hermes(llm, sp)
    assert res["code"] == "bad_arguments" and not llm.asked


def test_answers_run_together_up_to_the_limit():
    sp = spec(("m-1", "m-2", "m-3", "m-4"))
    sp["seats"] = [{"name": f"s{i}", "brief": "b"} for i in range(2)]
    for limit in (1, 4):
        llm = RouteLLM({}, sleep=0.03)
        hermes(llm, {**sp, "max_parallel": limit})
        assert llm.peak == limit
    assert hermes(RouteLLM({}), {**sp, "max_parallel": 0})["code"] == "bad_arguments"


def test_order_does_not_depend_on_who_answers_first(go, monkeypatch):
    """Voice A is the slowest, and still Voice A."""
    class Slow(dict):
        def get(self, model, default=None):
            time.sleep(0.08 if model == "model-a" else 0)
            return f"text of {model}"

    res, _ = go(spec(), voices=Slow(x=1))
    assert [r["findings"] for r in res["seat_reports"]] == ["text of model-a", "text of model-b"]


def test_a_failure_does_not_start_the_calls_still_waiting():
    sp = spec(("m-1", "m-2", "m-3", "m-4"), max_parallel=1)
    sp["lineup"][0]["provider"] = "down"
    llm = RouteLLM({"down": RuntimeError("no")})
    assert not hermes(llm, sp)["success"]
    assert len(llm.asked) == 1


BAD_QUOTE = (
    'I would call it "a rebuild" instead. It "doubles output" today [S1].\n'
    'BOTTOM LINE: Do not add it.\nOBJECTIONS: The "safe" floor rating fails at 1350, above the 1200 limit.'
)


def cited(**kw):
    return dict(pages=page(**CITED), judged=verdict(**CITED), retrieval=True, **kw)


def bare(text):
    """The words alone, without quote marks or the tag code adds."""
    return re.findall(r"\w+", text.replace("(unverified)", ""))


def test_a_bad_quote_is_flagged_by_code_and_no_word_changes(go):
    res, calls = go(spec(), **cited(voices={"model-b": BAD_QUOTE}))
    assert res["success"], res
    assert kinds(calls).count("voice") == 2  # nobody is asked to rewrite anything
    report = res["seat_reports"][1]
    assert report["original"] == BAD_QUOTE and bare(report["findings"]) == bare(BAD_QUOTE)
    # Pinned on a source it is not in: tagged. The voice's own phrase: only unquoted.
    assert "It doubles output (unverified) today [S1]." in report["findings"]
    assert "call it a rebuild instead." in report["findings"]
    assert report["failed_quotes"] == ["a rebuild", "doubles output", "safe"]
    assert "doubles output (unverified)" in calls[2]["prompt"]
    assert "3 quotes did not match a source" in res["report"]


def test_a_real_quote_keeps_its_marks(go):
    good = 'The study says "pack rate rose 12 percent" [S1]. Call it "ours".'
    res, _ = go(spec(), **cited(voices={"model-b": good}))
    assert '"pack rate rose 12 percent" [S1]' in res["seat_reports"][1]["findings"]
    assert res["seat_reports"][1]["failed_quotes"] == ["ours"]


def test_a_note_inside_a_marker_is_moved_out(go):
    res, _ = go(spec(), **cited(voices={"model-b": "Rate rose [S1, abstract only]."}))
    assert res["success"], res
    assert res["seat_reports"][1]["findings"] == "Rate rose [S1] (abstract only)."


@pytest.mark.parametrize("bad", ["Doubles output [S9].", "Huge gain [S1][S9999].", "Huge gain [S1, S9999].",
                                 "See https://invented.example.test/x [S1].", "No source at all."])
def test_an_invented_source_still_stops_the_run(go, bad):
    res, _ = go(spec(), **cited(voices={"model-b": bad + ' "x y z"'}))
    assert res["code"] == "citation_mismatch"
    assert res["seat_reports"][1]["rejected"]


def test_a_bad_quote_in_a_page_or_verdict_still_stops_the_run(go):
    res, _ = go(spec(), pages=page(**CITED), retrieval=True,
                judged=verdict(**CITED, synthesis='It "doubles output" [S1].'))
    assert res["code"] == "citation_mismatch"


def test_replay_keeps_the_original_and_calls_no_voice(tmp_path, monkeypatch, capsys):
    first, _ = one(tmp_path, monkeypatch, capsys, spec(), **cited(voices={"model-b": BAD_QUOTE}))
    saved = tmp_path / "saved.json"
    saved.write_text(json.dumps(first), encoding="utf-8")
    again, calls = one(tmp_path, monkeypatch, capsys, spec(), **cited(argv=("--answers", str(saved))))
    assert kinds(calls) == ["merge", "judge"]
    assert again["seat_reports"] == first["seat_reports"]


@pytest.mark.parametrize(("asked", "got", "same"), [
    ("glm-5", "glm-5.3", False), ("gpt-4", "gpt-4.1", False), ("claude-opus-4", "claude-opus-4-5", False),
    ("qwen3", "qwen3.5", False), ("o1", "o10", False), ("gpt-4", "gpt-45", False),
    ("llama3:70b", "llama3:8b", False), ("glm-5.3", "glm-5.3-flash", False),
    ("anthropic/claude-sonnet-4.5", "claude-sonnet-4-5-20250929", True), ("gpt-4", "gpt-4-0613", True),
    ("m-1", "vendor/m-1-2026-11-01", True), ("m-1:free", "m-1", True), ("llama3:70b", "llama3:70b", True),
    ("mimo-latest", "mimo", True),
])
def test_which_names_count_as_the_same_model(asked, got, same):
    assert (panel._swapped({"model": asked}, LLMResult(model=got)) == "") is same


def test_an_interrupt_starts_no_more_calls():
    import parallel

    started = []

    def job(n):
        started.append(n)
        time.sleep(0.5)

    timer = threading.Timer(0.05, lambda: signal.raise_signal(signal.SIGINT))
    timer.start()
    with pytest.raises(KeyboardInterrupt):
        parallel.run_jobs([lambda n=n: job(n) for n in range(6)], 1)
    time.sleep(0.7)
    assert started == [0]


def test_dry_run_states_how_many_calls_run_at_once(tmp_path, capsys):
    out = dry(tmp_path, capsys, spec(), "--max-parallel", "3")
    assert "3 at once" in out and "more calls" not in out
