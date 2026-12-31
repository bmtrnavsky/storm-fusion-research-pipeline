# How the terminal demo was made

`docs/terminal-demo.gif` is a drawing of real output. Nothing in it is typed by hand.

- **Command:** `python run_panel.py panel.json --dry-run | tail -n 16`
- **Captured:** 2026-12-31 on Windows with Python 3.14, version 0.7.0 plus the byte-order-mark fix.
- **The panel file** is the packing-station example from `docs/use-without-hermes.md`, with three seats
  (associate, supervisor, finance), three placeholder models (`model-a`, `model-b`, `model-c`) and a placeholder judge.
  The endpoint `https://api.example.com/v1` is a placeholder too. A dry run calls nothing and prints no keys.
- **Trimmed:** only the last 16 lines of the dry run are shown, the planned-calls table and the totals. The
  prompts printed above them are left out.

To make your own, run the same command on your own panel file and copy what it prints.
