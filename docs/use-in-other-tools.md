# Use it in Claude Code, Codex, ChatGPT, Google Antigravity, OpenCode, OpenWork, and Pi

The method is a folder of plain markdown plus one optional script. Any agent that can load a
`SKILL.md` skill can run modes 1 and 2. Any agent that can run a shell command can run mode 3
through `run_panel.py`. You pick the models in every tool; this repo never ships a lineup.

STORM was built in Hermes and runs there. The setup below follows each tool's own docs (linked at the
end). If your version puts skills somewhere else, open an issue and I will update the guide.

## The same three steps everywhere

1. **Install the skill.** Copy the folder `skills/storm-fusion-research/` into the tool's skills
   directory (table below). It holds `SKILL.md` and its `references/`.
2. **Tell the agent which tools you have.** `SKILL.md` names Hermes tools (`delegate_task`,
   `storm_run_panel`, `web_search`). Other tools call these things something else. Say it once
   at the start of a run: "Use your own web search. For mode 2 use your own subagents. For
   mode 3 run `python run_panel.py panel.json` instead of `storm_run_panel`."
3. **Keep the gates.** You still approve the cast, validate the seat reports, make the call,
   and approve the audit. No human at the gates means mode 1 only.

## Where things live

| Tool | Skills folder | Project instructions | Mode 2 (parallel seats) | Mode 3 |
|------|---------------|----------------------|--------------------------|--------|
| Claude Code | `~/.claude/skills/` or `.claude/skills/` | `CLAUDE.md` | Subagents, one per seat | `run_panel.py` |
| Codex | `.agents/skills/` in the repo or `~/.agents/skills/` globally | `AGENTS.md` | One session per seat, or mode 3 | `run_panel.py` |
| ChatGPT | `.agents/skills/` or `~/.agents/skills/` (local desktop/Codex filesystem); Skills sidebar and workspace Skills | Project instructions | Separate chats, or mode 3 | `run_panel.py` |
| Google Antigravity | `.agents/skills/` in the workspace; `~/.gemini/config/skills/` or `~/.agents/skills/` globally (CLI also reads `~/.gemini/antigravity-cli/skills/` and `~/.gemini/skills/`) | `AGENTS.md` | One session per seat, or mode 3 | `run_panel.py` |
| OpenCode | `.opencode/skills/`, `~/.config/opencode/skills/`, and it also reads the Claude and `.agents` paths | `AGENTS.md` | Subagents, but parallel runs are only documented for the built-in general one | `run_panel.py` |
| OpenWork | Built on OpenCode, so use the OpenCode paths. Teams can also publish skills through OpenWork Den. | Same as OpenCode | Same as OpenCode | `run_panel.py` |
| Pi | `~/.agents/skills/` or `.agents/skills/` | `AGENTS.md` under `~/.pi/agent/` | No native subagents; run mode 1, or use mode 3 | `run_panel.py` |

## Claude Code

- Copy the skill folder to `~/.claude/skills/storm-fusion-research/` (all projects) or
  `.claude/skills/storm-fusion-research/` (one repo). Run it with `/storm-fusion-research`, or
  just say "run a storm panel on ...".
- Mode 2: ask for "one subagent per seat, each given only its seat card." Subagents run in
  their own context and return summaries, which is what a seat report should be.
- For a real multi-model fanout across seats, use `run_panel.py` (see below).

## Codex

- Put the skill folder in `.agents/skills/` in your repo, or `~/.agents/skills/` for everywhere.
  Codex scans `.agents/skills` from the working directory up to the repository root, supports
  symlinked skill folders, and also reads admin skills from `/etc/codex/skills`. Put
  "use the storm-fusion-research skill for panel research" in `AGENTS.md` if you want it picked
  up without asking.
- Mode 2: OpenAI's build-skills page does not document per-seat subagents. Run one session per
  seat, or use `run_panel.py` below for a real multi-model fanout.
- Source: [Build skills](https://learn.chatgpt.com/docs/build-skills) (ChatGPT and Codex).

## ChatGPT

- ChatGPT uses the same `SKILL.md` skill folder. For local use in the ChatGPT desktop app, copy
  the folder to `.agents/skills/storm-fusion-research/` in the project or
  `~/.agents/skills/storm-fusion-research/` for every project, then open **Skills** in the
  sidebar. On the web, package it as a plugin so it can reach ChatGPT on web, desktop, and mobile.
- Invoke it with `@storm-fusion-research` or ask for a storm panel. Standalone skills are for
  the desktop app; bundled plugin skills are what travel to the web and mobile.
- Mode 2: OpenAI's build-skills page does not document per-seat subagent fanout. Use separate
  chats, or mode 3 with `run_panel.py` for a real multi-model run.
- Source: [Build skills](https://learn.chatgpt.com/docs/build-skills).

## Google Antigravity

- Put the skill folder at `.agents/skills/storm-fusion-research/` in the workspace, or under
  `~/.gemini/config/skills/storm-fusion-research/` for every workspace; Antigravity also reads
  the cross-tool global path `~/.agents/skills/storm-fusion-research/`. The CLI additionally
  reads `~/.gemini/antigravity-cli/skills/` and `~/.gemini/skills/`, and plugin skills come from
  `~/.gemini/config/plugins/<plugin-folder>/skills/`.
- Invoke it with `/storm-fusion-research` or let the agent pick it from the skill list.
  Antigravity scans `.agents/skills/` in each parent folder up to the repository root and keeps
  `.agent/skills/` as a legacy fallback.
- Mode 2: the Antigravity skills page does not document parallel seat subagents; run one
  session per seat, or use mode 3 with `run_panel.py`. Keep the skill split as `SKILL.md` plus
  `references/` to stay inside its per-read and preload size limits.
- Source: [Agent skills](https://antigravity.google/docs/skills).

## OpenCode

- Put the skill at `.opencode/skills/storm-fusion-research/SKILL.md` (this repo), or
  `~/.config/opencode/skills/` (global). OpenCode also reads `.claude/skills/` and
  `.agents/skills/`, so a copy you already made for Claude Code works.
- The skill loads on demand through its `skill` tool. The `name` in the frontmatter must match
  the folder name (`storm-fusion-research` does).
- Seat subagents: a markdown file in `.opencode/agents/` with `mode: subagent` and an optional
  `model: provider/model-id`. A subagent uses the calling agent's model if you leave `model` out.
- Parallel subagents are not clearly documented, so for mode 2 expect the seats may run one at a
  time. Mode 3 through `run_panel.py` does not depend on subagents, because it is a plain script.

## OpenWork

- OpenWork is a desktop app built on OpenCode, so OpenCode's skill and agent rules apply.
  Its docs did not give local install steps, so start with the OpenCode paths and check the
  OpenWork docs if the skill does not show up.
- Teams can publish skills to an org or team through OpenWork Den, and the OpenWork MCP exposes
  `list_skills` and `get_skill`. That is the easy way to hand this skill to a whole team.

## Pi

- Put the skill in `~/.agents/skills/storm-fusion-research/` or `.agents/skills/`. Pi lists skill
  names in its prompt and loads one when the task matches. Force it with
  `/skill:storm-fusion-research`. Run `/reload` after editing.
- Pi has no built-in subagents (they exist as example extensions). Use mode 1 for a quick
  panel, or mode 3 with `run_panel.py` for a real multi-model run.
- Pi can switch models mid-session with `/model`, which suits mode 1 if you want a different
  brain per seat by hand.

## Convert the repo to another tool's plugin format

STORM ships as a Hermes plugin, but the portable part is the skill folder. To package the method for another tool:

1. **Keep the skill folder.** Copy `skills/storm-fusion-research/` (`SKILL.md` and `references/`) as-is and keep the folder name matching the `name:` in the frontmatter.
2. **Swap the Hermes tool names** in the instructions (`delegate_task`, `storm_run_panel`, `web_search`) for the tool's own equivalents. Keep the method, the gates, and the cast rules unchanged.
3. **Get the mode 3 script.** `run_panel.py` is not in the skill folder. Clone the full repo, or copy `run_panel.py` together with every Python file it imports, directly or through another file: `run_panel.py`, `brief.py`, `citations.py`, `panel.py`, `parallel.py`, `research.py`, and `retrieval.py`. Write `panel.json` from the approved cast and run `python run_panel.py panel.json --dry-run`, then rerun with `--out`. Tested: `--dry-run` works from a clean folder holding only those seven files. This works in any tool that can run a shell command, even without subagents.
4. **Wrap, don't fork.** Put that folder into the tool's plugin or skill format. The Hermes `plugin.yaml`, hooks, and settings are Hermes-specific and can be left out. Converting this repo to another tool's plugin format has not been tested.

## Mode 3 from any tool: `run_panel.py`

Ask the agent to write the panel file from the approved cast, run `--dry-run` first, then run
it with `--out` and show you the printed brief word for word, dissent included. The appendix file holds every full
answer. Nested fanout
works here too: give a lineup slot `reference_models` plus an `aggregator` under a `moa` key,
and each reference model becomes its own voice (a local stand-in, not Hermes presets). Cap: 12 seats x 4 slots and 48 answers per run, `moa` models included; state the dry-run call count before the
live run. See `docs/use-without-hermes.md` for the file format, flags, and cost math.

## Sources

- Claude Code: [Extend Claude Code](https://code.claude.com/docs/en/features-overview)
- ChatGPT and Codex: [Build skills](https://learn.chatgpt.com/docs/build-skills)
- Google Antigravity: [Agent skills](https://antigravity.google/docs/skills)
- OpenCode: [Skills](https://opencode.ai/docs/skills), [Agents](https://opencode.ai/docs/agents)
- OpenWork: [README](https://github.com/different-ai/openwork)
- Pi: [Skills](https://pi.dev/docs/latest/skills), [overview](https://urandom.io/blog/2026-03-07-pi-dev-deep-dive)
