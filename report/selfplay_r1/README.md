# Self-play r1: numbers for report Section 4

Everything in Section 4 (Table 2, Figure 3) comes from the packed sessions on `main`
(`backend/data/selfplay/r1/`, 406 of the 420 planned; shard-03 holds 56 of 70).

| File | Made by |
|---|---|
| `check_r1.txt` | `cd backend && uv run python -m selfplay check r1 --complete` |
| `report_r1.txt`, `report_r1.json` | `uv run python -m selfplay report r1` (and `--json`) |
| `sessions.json` | `python3 report/selfplay_r1/collect.py backend/data/selfplay/r1 report/selfplay_r1/sessions.json` (one row per session: engine, players, ending, turns, guard verdicts of the first draft, rewrites, generated beats, narration words) |
| `leak_sample.json` | `python3 report/selfplay_r1/leak_sample.py backend/data/selfplay/r1 report/selfplay_r1/leak_sample.json` (seed 566: 20 of the 355 first-draft `premature_leak` verdicts on the Claude and Codex engines) |
| `r1_endings_by_engine.pdf` | Figure 3: ending shares by engine, from `sessions.json` |

Definitions follow `backend/tools/selfplay_report.py`: a guard rewrite is a turn whose guard ran more than once;
a generated beat is a turn with `generated`; turns per session is `selfplay.json` `turns` (player turns, without
the opening). The engine `all-gpt` (56 sessions) has the same seven roles as `codex` (`codex_cli:default`) and
is counted with it.
