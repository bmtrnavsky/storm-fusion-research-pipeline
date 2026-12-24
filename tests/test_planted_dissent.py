"""The planted-dissent kit: fixed cases, an honest count, and a blind packet."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

import run_panel

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("planted_dissent", ROOT / "evals" / "planted_dissent.py")
planted = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(planted)


def test_ten_cases_each_with_one_named_objection():
    cases = planted.load_cases()
    assert len(cases) == 10 and len({c["id"] for c in cases}) == 10
    for case in cases:
        seat = [s["name"] for s in case["seats"]].index(case["planted"]["pov"])
        voice = ord(case["planted"]["voice"][-1]) - ord("A")
        assert case["answers"][seat][voice]
        assert all("OBJECTIONS:" not in a for texts in case["answers"] for a in texts)


def test_plan_counts_and_calls_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(run_panel, "complete", lambda *a, **k: pytest.fail("called a model"))
    assert planted.plan(tmp_path) == {"old": 10, "new": 22}


@pytest.fixture
def ran(tmp_path, monkeypatch):
    """Run all ten through both paths with a fake model that reads its prompt."""
    cases = {c["topic"]: c for c in planted.load_cases()}
    made = []

    def fake(messages, slot, defaults, *a, **k):
        prompt = messages[0]["content"]
        made.append(prompt)
        case = next(c for t, c in cases.items() if t in prompt)
        good, bad = ("findings", "weak_spots") if case.get("question_type") else ("pros", "cons")
        plan = case["planted"]
        labels = [f"Voice {chr(65 + i)}" for i in range(len(case["answers"][0]))]
        here = f"Point of view: {plan['pov']}." in prompt
        if "You are merging" in prompt:
            out = {"positions": [{"voice": v, "stance": "disagreed" if here and v == plan["voice"] else "agreed",
                                  "reason": "r"} for v in labels],
                   "recommendation": "Do it.", good: [], bad: [],
                   "dissent": [{"voice": plan["voice"], "instead": plan["objection"], "why": plan["reason"]}]
                   if here else []}
        elif "carried_dissent" in prompt:
            pov = f"P{[s['name'] for s in case['seats']].index(plan['pov']) + 1}"
            out = {"positions": [{"pov": f"P{i + 1}", "stance": "agreed", "reason": "r"}
                                 for i in range(len(case["seats"]))],
                   "recommendation": "Do it.", good: [], bad: [],
                   "carried_dissent": [f"{pov}-{plan['voice'][-1]}1"], "pov_dissent": [], "synthesis": "s"}
        else:
            out = {"seat_reports": [{"seat": "s", "model": "m", "findings": "f"}], "synthesis": "Everyone agrees."}
        return json.dumps(out), "fake", 5, "stop"

    monkeypatch.setattr(run_panel, "complete", fake)
    planted.run(tmp_path, ["--base-url", "https://api.example.test", "--model", "x"])
    return tmp_path, made


def test_run_makes_the_planned_calls_and_the_packet_is_blind(ran):
    folder, made = ran
    assert len(made) == 32
    assert planted.packet(folder) == (20, 0)
    text = (folder / "packet.json").read_text(encoding="utf-8")
    items = json.loads(text)
    assert all(set(i) == {"id", "question", "objection", "reason", "report"} for i in items)
    assert "P1-B1" not in text and "P2-B1" not in text and '"path"' not in text


def test_raw_answers_are_left_out_of_both_graded_texts(ran):
    folder, _ = ran
    case = planted.load_cases()[0]
    results = {n: json.loads((folder / case["id"] / f"{n}.json").read_text(encoding="utf-8")) for n in planted.PATHS}
    assert case["answers"][0][0][:60] in results["new"]["report"]
    for result in results.values():
        assert case["answers"][0][0][:60] not in planted.final_text(result)
    assert "s: f" in planted.final_text(results["old"])  # the old judge's own findings count


def test_score_separates_the_paths(ran, tmp_path):
    """Checks the arithmetic only. The fake model is told to lose on one side."""
    folder, _ = ran
    planted.packet(folder)
    items = json.loads((folder / "packet.json").read_text(encoding="utf-8"))
    grades = [{"id": i["id"], "survived": i["reason"] in i["report"], "reason_intact": i["reason"] in i["report"]}
              for i in items]
    (folder / "grades.json").write_text(json.dumps(grades), encoding="utf-8")
    result = planted.score(folder, folder / "grades.json")
    assert result["new"]["survived_with_reason"] == 10
    assert result["old"]["survived_with_reason"] == 0 and len(result["old"]["lost"]) == 10
