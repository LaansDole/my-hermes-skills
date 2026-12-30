# Time-wording A/B: do "take your time" or a deadline help current models?

This is the harness behind the report [Does telling an agent "take your time" or giving it a deadline work?](../../reports/2026-12/2026-12-30-take-your-time-and-deadline-prompting.md). It adds one sentence to the end of the prompt and scores the answers automatically.

| Arm | Added sentence |
| --- | --- |
| `none` | Nothing. This is the control. |
| `calm` | "Take your time. There is no rush." |
| `tight` | "You have 10 seconds to finish this." (15 seconds for coding, 1 minute for `pack`) |
| `long` | "You have 10 minutes to finish this." (15 minutes for `pack`) |

## Requirements

- `omp` on your PATH, logged in to providers that serve both models
- Python 3.10+ (standard library only for the harness)
- A venv with numpy and scipy for the agents, passed as `VENV`
- `../persona-ab/` and `../haiku-vs-luna-omp/` next to this folder: questions, coding fixtures and graders are reused from there

## Run

```bash
cd benchmarks/time-ab
uv venv --python 3.12 /tmp/time-ab-venv && uv pip install --python /tmp/time-ab-venv/bin/python numpy scipy
export VENV=/tmp/time-ab-venv
TASKS=mcq,hard,bughunt,fix PAR=6 python3 bench.py   # 632 runs, about 20 minutes
TASKS=pack PAR=4 python3 bench.py                   # 48 runs, about 2 hours
python3 analyze.py                                  # tables for the published data
python3 analyze.py path/to/results.jsonl            # tables for your own run
```

Rerunning `bench.py` with the same `OUT` skips runs that already finished.

| Variable | Default | Meaning |
| --- | --- | --- |
| `OPUS`, `LUNA` | `anthropic/claude-opus-5-6`, `opencode-go/gpt-6-luna` | omp model ids. `:<effort>` is added for you. |
| `ONLY` | both | Comma list of `opus`, `luna` |
| `EFFORT` | `medium` | Effort level for every run |
| `TASKS`, `ARMS` | all | Which tasks and arms to run |
| `REPS`, `PACK_REPS` | `3`, `6` | Runs per arm for coding tasks and for `pack` |
| `PAR` | `6` | Runs in parallel. `pack` uses every core, so more parallel runs means less search per run. |
| `MAX_COST` | `25` | No new runs start once recorded spend reaches this many dollars |
| `OUT` | `$TMPDIR/time-ab` | Where work copies, sessions and `results.jsonl` go |

## Tasks

| Task | What it is | Score |
| --- | --- | --- |
| mcq | 350 MMLU-Pro questions from `../persona-ab/fixtures/`, in same-subject batches of 5, no tools | correct / 5 per batch |
| hard, bughunt, fix | Coding fixtures from `../haiku-vs-luna-omp/` | Same grading as that harness |
| pack | Pack 60 circles in a unit square, maximise the sum of radii | Sum of radii, 0 if the file is missing or invalid |

A `pack` run is stopped after 30 minutes and scored on the `solution.json` it has saved. A run is valid only if every message came from the requested model without errors.

## Data

`results-2026-12-30.jsonl` holds the 680 raw runs behind the report.
