#!/usr/bin/env python3
"""Planted dissent: does a specific objection survive to the final report, old path vs new?

Ten cases with fixed answers (planted_cases.json). In each, one voice holds a strong,
specific objection. The same answers go through both paths of run_panel.py:

    old = --no-pov-pages (raw answers straight to the judge, the pre-0.7 prompt unchanged)
    new = POV pages

Steps:
    python evals/planted_dissent.py plan                       # call count, calls nothing
    python evals/planted_dissent.py run DIR -- --base-url URL --model MODEL
    python evals/planted_dissent.py packet DIR                 # blind packet for a grader
    python evals/planted_dissent.py score DIR grades.json

``packet`` shuffles the reports under neutral IDs and writes the key to a separate file.
Give the grader packet.json only. Grades: [{"id": "...", "survived": true, "reason_intact": true}].
The two paths do lay their reports out differently, so the grader is blind to which path
made a report but could notice there are two styles.
"""

from __future__ import annotations

import argparse
import io
import json
import random
import re
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import pov_pages  # noqa: E402
import run_panel  # noqa: E402

PATHS = {"old": ["--no-pov-pages"], "new": []}


def load_cases() -> list[dict]:
    return json.loads((HERE / "planted_cases.json").read_text(encoding="utf-8"))["cases"]


def write_inputs(case: dict, folder: Path) -> list[str]:
    """The panel file and the saved answers for one case, as run_panel.py arguments."""
    folder.mkdir(parents=True, exist_ok=True)
    count = len(case["answers"][0])
    models = [f"planted-{i + 1}" for i in range(count)]
    spec = {"topic": case["topic"], "seats": case["seats"], "lineup": [{"model": m} for m in models]}
    if case.get("question_type"):
        spec["question_type"] = case["question_type"]
    reports = [
        {"seat": seat["name"], "pov": f"P{n}", "voice": f"Voice {chr(65 + i)}", "model": models[i], "findings": text}
        for n, (seat, texts) in enumerate(zip(case["seats"], case["answers"]), 1)
        for i, text in enumerate(texts)
    ]
    panel_file, answers_file = folder / "panel.json", folder / "answers.json"
    panel_file.write_text(json.dumps(spec), encoding="utf-8")
    answers_file.write_text(
        json.dumps({"topic": case["topic"], "seat_reports": reports, "retrieval": {"mode": "off"}}),
        encoding="utf-8",
    )
    return [str(panel_file), "--answers", str(answers_file)]


def call(argv: list[str]) -> str:
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        run_panel.main(argv)
    return buffer.getvalue()


def plan(folder: Path) -> dict:
    totals = dict.fromkeys(PATHS, 0)
    for case in load_cases():
        argv = write_inputs(case, folder / case["id"])
        for name, flags in PATHS.items():
            totals[name] += int(re.search(r"Total calls: (\d+)", call([*argv, *flags, "--dry-run"])).group(1))
    return totals


def run(folder: Path, extra: list[str]) -> None:
    for case in load_cases():
        argv = write_inputs(case, folder / case["id"])
        for name, flags in PATHS.items():
            started = time.monotonic()
            result = json.loads(call([*argv, *flags, *extra]))
            result["wall_seconds"] = round(time.monotonic() - started, 1)
            (folder / case["id"] / f"{name}.json").write_text(
                json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            print(f"{case['id']} {name}: {'ok' if result['success'] else 'STOPPED ' + str(result.get('code'))}")


def final_text(result: dict) -> str:
    """What the human reads, with raw answers left out for both paths.

    Old: the judge's whole panel, its own per-seat findings included. New: the report, minus
    the raw answers it quotes for voices with no OBJECTIONS line. No planted answer has that
    line, so leaving them in would hand the new path a free pass.
    """
    if not result.get("success"):
        return ""
    if "pov_pages" in result:
        text = result["report"].split(f"## {pov_pages.QUOTED_HEADING}")[0]
    else:
        panel = result["panel"]
        text = "\n\n".join(
            [panel["synthesis"],
             *(f"{r.get('seat')}: {r.get('findings')}" for r in panel["seat_reports"] if isinstance(r, dict)),
             *(json.dumps(c, ensure_ascii=False) for c in panel.get("contradictions") or []),
             *map(str, panel.get("unresolved") or [])]
        )
    text = re.sub(r"\bP\d+-(?:POV|[A-P])\d+\b:? ?", "", text)
    return re.sub(r"^#+ ", "", text, flags=re.MULTILINE)


def packet(folder: Path, seed: int = 7) -> tuple[int, int]:
    items, key = [], {}
    pairs = [(c, p) for c in load_cases() for p in PATHS]
    random.Random(seed).shuffle(pairs)
    stopped = 0
    for number, (case, name) in enumerate(pairs, 1):
        result = json.loads((folder / case["id"] / f"{name}.json").read_text(encoding="utf-8"))
        item = f"R{number:02d}"
        key[item] = {"case": case["id"], "path": name, "stopped": not result["success"]}
        if not result["success"]:
            stopped += 1  # a stopped run lost nothing silently, but it is not a survival either
            continue
        items.append({"id": item, "question": case["topic"], "objection": case["planted"]["objection"],
                      "reason": case["planted"]["reason"], "report": final_text(result)})
    (folder / "packet.json").write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    (folder / "key.json").write_text(json.dumps(key, indent=2), encoding="utf-8")
    return len(items), stopped


def score(folder: Path, grades_file: Path) -> dict:
    key = json.loads((folder / "key.json").read_text(encoding="utf-8"))
    grades = {g["id"]: g for g in json.loads(grades_file.read_text(encoding="utf-8"))}
    ungraded = [i for i, k in key.items() if not k["stopped"] and i not in grades]
    if ungraded:
        raise SystemExit(f"no grade for: {', '.join(ungraded)}")
    out = {}
    for name in PATHS:
        mine = {i: k for i, k in key.items() if k["path"] == name}
        good = [i for i in mine if i in grades and grades[i]["survived"] and grades[i]["reason_intact"]]
        out[name] = {
            "cases": len(mine),
            "stopped": sum(k["stopped"] for k in mine.values()),
            "survived_with_reason": len(good),
            "lost": sorted(k["case"] for i, k in mine.items() if i not in good and not k["stopped"]),
        }
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("step", choices=["plan", "run", "packet", "score"])
    ap.add_argument("folder", nargs="?", default=".planted", type=Path)
    ap.add_argument("grades", nargs="?", type=Path)
    argv = list(sys.argv[1:] if argv is None else argv)
    cut = argv.index("--") if "--" in argv else len(argv)
    args, extra = ap.parse_args(argv[:cut]), argv[cut + 1 :]
    if args.step == "plan":
        totals = plan(args.folder)
        print(f"Calls: old path {totals['old']}, new path {totals['new']}, total {sum(totals.values())}")
    elif args.step == "run":
        run(args.folder, extra)
    elif args.step == "packet":
        print("%d reports to grade, %d stopped runs" % packet(args.folder))
    else:
        if args.grades is None:
            ap.error("score needs a grades file")
        print(json.dumps(score(args.folder, args.grades), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
