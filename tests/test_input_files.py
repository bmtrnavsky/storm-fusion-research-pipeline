"""Input files saved by Windows tools still load.

Windows PowerShell and older Notepad add a byte-order mark (BOM) when they save UTF-8 text.
Reading that as plain UTF-8 used to stop run_panel.py with a raw traceback.
"""

from __future__ import annotations

import json

import run_panel

BOM = b"\xef\xbb\xbf"

SPEC = {
    "topic": "Should a small DC add a second packing station before peak?",
    "seats": [
        {"name": "associate", "brief": "You pack boxes every shift.", "questions": ["Where does packing bottleneck?"]},
    ],
    "lineup": [{"model": "model-a"}],
    "judge": {"model": "judge-model"},
}


def test_a_panel_file_with_a_byte_order_mark_loads(tmp_path, capsys):
    f = tmp_path / "panel.json"
    f.write_bytes(BOM + json.dumps(SPEC).encode("utf-8"))
    assert run_panel.main([str(f), "--dry-run"]) == 0
    assert "planned calls" in capsys.readouterr().out


def test_a_panel_file_without_one_still_loads(tmp_path, capsys):
    f = tmp_path / "panel.json"
    f.write_bytes(json.dumps(SPEC).encode("utf-8"))
    assert run_panel.main([str(f), "--dry-run"]) == 0
    assert "planned calls" in capsys.readouterr().out
