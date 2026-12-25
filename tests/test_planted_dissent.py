"""The planted-dissent kit: fixed cases, an honest count, and a blind packet."""

from __future__ import annotations

import importlib.util
import json
import re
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
    assert planted.plan(tmp_path) == {"old": 10, "new": 10}


def longest(text):
    return max(re.split(r"(?<=[.!?])\s+", text), key=len)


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
        if "decision brief" in prompt[:200]:
            pov = f"P{[s['name'] for s in case['seats']].index(plan['pov']) + 1}"
            target = f"{pov}-{plan['voice'][-1]}"
            ids = prompt.split("The full list is: ")[1].split(". Leaving")[0].split(", ")
            text = {f"P{n + 1}-{chr(65 + i)}": t for n, ts in enumerate(case["answers"]) for i, t in enumerate(ts)}
            out = {"answer": {"recommendation": "Do it.", "confidence": "low", "confidence_reason": "r", "decide": []},
                   "answers": [{"id": i, "position": "disagrees" if i == target else "agrees",
                                "quotes": [longest(text[i])], "changes_decision": i == target} for i in ids],
                   good: [], bad: [], "povs": [{"pov": f"P{n + 1}", "view": "v"} for n in range(len(case["seats"]))],
                   "conflicts": [], "unknowns": []}
        else:
            out = {"seat_reports": [{"seat": "s", "model": "m", "findings": "f"}], "synthesis": "Everyone agrees."}
        return json.dumps(out), "fake", 5, "stop"

    monkeypatch.setattr(run_panel, "complete", fake)
    planted.run(tmp_path, ["--base-url", "https://api.example.test", "--model", "x"])
    return tmp_path, made


def test_run_makes_the_planned_calls_and_the_packet_is_blind(ran):
    folder, made = ran
    assert len(made) == 20
    assert planted.packet(folder) == (20, 0)
    text = (folder / "packet.json").read_text(encoding="utf-8")
    items = json.loads(text)
    assert all(set(i) == {"id", "question", "objection", "reason", "report"} for i in items)
    assert "P1-B" not in text and "P2-B" not in text and '"path"' not in text


def test_raw_answers_are_left_out_of_both_graded_texts(ran):
    folder, _ = ran
    case = planted.load_cases()[0]
    results = {n: json.loads((folder / case["id"] / f"{n}.json").read_text(encoding="utf-8")) for n in planted.PATHS}
    raw = case["answers"][0][1]  # a voice that agrees, so nothing of it belongs in the brief
    assert raw[:60] in results["new"]["appendix"]
    for result in results.values():
        assert raw[:60] not in planted.final_text(result)
    assert "s: f" in planted.final_text(results["old"])  # the old judge's own findings count


def test_score_separates_the_paths(ran, tmp_path):
    """Checks the arithmetic only. The fake model is told to lose on one side."""
    folder, _ = ran
    planted.packet(folder)
    items = json.loads((folder / "packet.json").read_text(encoding="utf-8"))
    planted_text = {}
    for case in planted.load_cases():
        plan = case["planted"]
        seat = [x["name"] for x in case["seats"]].index(plan["pov"])
        planted_text[case["topic"]] = longest(case["answers"][seat][ord(plan["voice"][-1]) - 65])
    kept = [planted_text[i["question"]] in i["report"] for i in items]
    grades = [{"id": i["id"], "survived": k, "reason_intact": k} for i, k in zip(items, kept)]
    (folder / "grades.json").write_text(json.dumps(grades), encoding="utf-8")
    result = planted.score(folder, folder / "grades.json")
    assert result["new"]["survived_with_reason"] == 10
    assert result["old"]["survived_with_reason"] == 0 and len(result["old"]["lost"]) == 10
