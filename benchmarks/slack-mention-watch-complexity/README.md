# How big and how complex is slack-mention-watch?

This is the measurement behind the report [slack-mention-watch: system design and complexity](../../reports/2026-12/2026-12-27-slack-mention-watch-system-design.md). Both scripts use the Python standard library only.

| File | What it is |
| --- | --- |
| `measure.py` | Reads the skill's scripts and tests, prints sizes, complexity, routes, settings, locks and subprocess calls as JSON. Imports and runs none of them. |
| `results.json` | Its output for version 2.21.0. |
| `session_table_race.py` | Runs `review_spawn.py`'s own code with a fake agent launcher in a temp folder, to see if two writers of the review session table can lose a row. No agent, Slack or GitHub call. |
| `session-table-race.txt` | Its output for version 2.21.0. |

## Run

```bash
cd benchmarks/slack-mention-watch-complexity
python3 measure.py > results.json
python3 session_table_race.py > session-table-race.txt
```

## The rules

- **Code line:** a line that holds code. Blank lines, comment lines and docstrings do not count. All lines of any other multi-line string do (28 of them are blank in `review_spawn.py`). The page in `dashboard.py` (one string with HTML, CSS and JavaScript) is counted apart.
- **Cyclomatic complexity:** 1 per function, plus 1 for each `if`, `elif`, conditional expression, `for`, `while`, `except`, `for` and `if` of a comprehension, `match` case, and each `and` / `or` operand after the first. A nested function counts on its own, a lambda counts in the function around it. `measure.py` checks the rule on one function counted by hand at every run.
- **Setting:** a name starting with `SLACK_`, `HERMES_`, `JIRA_` or `TYPESAFE_` that is passed to one of the lookup helpers or to `os.environ.get`.
- **Subprocess call:** a call of `subprocess.run` or `subprocess.Popen` in the source, not the number of processes at run time.

## What the numbers do not show

Complexity counts branches. It does not see how hard a rule is to understand, how modules depend on each other's text formats, or what happens when two processes run at once. The JavaScript of the page has line counts only.
