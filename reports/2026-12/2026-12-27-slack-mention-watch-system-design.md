# slack-mention-watch: how is it built, and where does its complexity sit?

- **Date:** 2026-12-27
- **Report type:** Technical investigation
- **Keywords:** slack-mention-watch, system design, trust boundaries, cyclomatic complexity, state files, RelaDraw
- **Data collected:** 2026-12-27. Source read at version 2.21.0 (commit `7d2c014`); measurement and race test run the same day with Python 3.14.7; Slack, Tailscale, npm and RelaDraw pages fetched the same day.

## Abstract

**Background.** slack-mention-watch tells you when someone mentions you in Slack, can start a background agent to review a pull request, and shows it all on a dashboard you can open from your phone [1]. It is now at version 2.21.0.
**Objective.** To show how the parts fit together, where the trust boundaries are, which part of the complexity is needed, and what to simplify first.
**Methods.** One reader read all six Python files at version 2.21.0. A script counted lines, branches, settings and subprocess calls. A second script tested whether two processes can lose each other's data. Four diagrams were drawn with RelaDraw 0.40.0.
**Results.** The skill has 3,475 lines of Python code and a 1,951-line web page. 12 of 275 functions (4%) hold 22% of all branches. The review session table has two writing processes and no lock, and the test lost a row in both overlap cases. Threads of more than 200 messages give the LLM old replies in place of the latest. Five statements in the docs do not match the code.
**Conclusions.** The design is sound at its edges and tangled in the middle: Slack access, remote access and file writes are strict, but the modules pass data to each other as text that others parse again. Fix two small defects first (the lost row and the long threads), then replace the text formats with JSON.

## 1. Introduction

The skill started as one script that searched Slack. It now has a review agent, a dashboard, remote access and a control script. This report is for the person who has to change it next. It covers `skills/slack/slack-mention-watch` only. The separate `slack-todo-bot` in this repository is a different tool: it summarises the day's Slack on demand and writes an inbox file.

- **RQ1.** What are the parts, and how do they talk to each other?
- **RQ2.** Where are the trust boundaries, and what can each side do?
- **RQ3.** Where does the complexity sit, and which part of it is needed?
- **RQ4.** What should be simplified first?

## 2. Methods

### 2.1 Sources

The main source is the code itself: `watch_mentions.py`, `review_spawn.py`, `dashboard.py`, `dashboard_ctl.py`, `dashboard_remote.py` and `make_icons.py`, all read in full. The exception is the web page inside `dashboard.py`: its JavaScript was counted, not reviewed. The skill's own documents [1, 2] were compared with the code. Outside facts come from the Slack API reference [3], the Tailscale Serve documentation [4] and RelaDraw's README [5].

### 2.2 Evidence classification

- **Code:** read in the source, given as `file:line` at commit `7d2c014`.
- **Measured:** printed by a script in [benchmarks/slack-mention-watch-complexity](https://github.com/LaansDole/my-hermes-skills/tree/main/benchmarks/slack-mention-watch-complexity).
- **Documented:** stated by a cited source, not tested here.

Where the code and the documents disagree, the code counts and the difference is listed in Table 5.

### 2.3 Experimental setup

`measure.py` parses the files with Python's `ast` and `tokenize`. It does not run them. `session_table_race.py` runs the real `process()` and `followup()` of `review_spawn.py` with a fake agent launcher and a temporary table. While the first writer starts its agent, the second writer runs from start to end. No Slack, GitHub or agent call is made.

The diagrams were drawn with RelaDraw 0.40.0, theme `print`. The sources and the render command are [next to this report](https://github.com/LaansDole/my-hermes-skills/tree/main/reports/2026-12/assets/slack-mention-watch-system-design).

### 2.4 Analysis

Cyclomatic complexity of a function = 1 + the number of `if`, `elif`, conditional expressions, `for`, `while`, `except`, comprehension `for` and `if`, `match` cases, and `and` / `or` operands after the first. A nested function counts on its own.

Share of branches = complexity of the group / complexity of all functions. Test ratio = test code lines / code lines. The cut-offs of 10 and 20 are used here only to sort functions into groups.

Complexity is called **needed** when it goes away only if a feature or a safety rule goes away. It is called **accidental** when the same behaviour could be had with less.

## 3. Results

### 3.1 The parts (RQ1)

![Diagram of the system. The Hermes gateway runs review_spawn.py every 5 minutes, which runs watch_mentions.py and starts review agents. dashboard.py reads Hermes data and calls review_spawn.py. A phone reaches the dashboard through tailscale serve and dashboard_remote.py. dashboard_ctl.py starts the dashboard and the gate.](assets/slack-mention-watch-system-design/1-system.svg)

Figure 1. The parts and how they talk. Arrows go from the caller to the called. Without the review agent the job runs `watch_mentions.py` directly. Left out: `review_spawn.py` checks PR and ticket status itself, and the dashboard can read Slack threads and call `hermes cron` to pause or resume the job.

Only two parts stay running: the dashboard and the gate. The watcher starts, does one tick and exits. All parts are Python standard library scripts, and none of them has a database of its own.

![Flow of one mention in ten steps: search, drop seen messages, react, add the thread, save the state, check for a review request, start an agent, LLM summary, post to the DM, show on the dashboard. Side boxes show where it can stop.](assets/slack-mention-watch-system-design/2-mention.svg)

Figure 2. The life of one mention, and where it can stop. Grey boxes show what happens instead.

Step 5 comes before step 8. If the LLM call fails, the mention is already marked as seen and is not tried again (`watch_mentions.py:732`). The README lists this case and how to recover by hand [2].

### 3.2 Trust boundaries (RQ2)

![Remote access from the phone through tailscale serve to the gate, with its ten checks in order and the status code of each refusal, then the dashboard with its three checks. Programs on the Mac reach the dashboard directly without a login.](assets/slack-mention-watch-system-design/3-remote-access.svg)

Figure 3. Remote access: each boundary and the checks in the order the code runs them (`dashboard_remote.py:156-220`, `dashboard.py:1518-1537`).

Tailscale Serve fills in the login header, and its documentation advises a backend to listen on localhost only, because anyone who can reach the backend directly could send that header themselves [4]. The gate does listen on `127.0.0.1` only, on a random port.

Table 1. What each side can do, and what limits it.

| Side | Can do | Limit | What is left (documented in [1]) |
| --- | --- | --- | --- |
| Watcher, with your Slack user token | 8 read methods, 1 write (`reactions.add`) | Method lists checked before each call (`watch_mentions.py:69-73`) | The token reads every channel and DM you can see |
| Digest LLM | Write the summary | Job set up with almost no tools | A job without a tool list could post as the bot |
| Review agent | Read code and PRs as you | Wrappers for `git` and `gh`; `claude` also gets a tool list | The wrappers check arguments, they are not a sandbox |
| Phone with your login | Read all tabs, tick Done | The gate in Figure 3; starting agents and pausing are off unless you turn them on | An unlocked phone; every untagged device with your login gets in |
| Any program on the Mac | Everything the dashboard can do | None: no login | Also programs of other user accounts |
| Another website in your browser | Nothing | `Host`, CSRF token, `Origin` and `Sec-Fetch-Site` checks | None listed |

### 3.3 State files

![Which process writes and reads each of the five state files. Only the review session table has two writing processes, the cron tick and the follow-up child, and it has no lock.](assets/slack-mention-watch-system-design/4-state-files.svg)

Figure 4. State files, writers and readers. The review session table is the only one with two writing processes, and it has no lock.

`process()` reads the table at `review_spawn.py:781` and writes it back at lines 840 and 932. `followup()` reads at line 1038 and writes at line 1063. Between the two, each starts an agent and waits up to 30 seconds for its session id. The last writer wins.

Table 2. Rows left in the table after two sessions were started (measured, one run each; the order is forced by the script).

| Order | Rows expected | Rows left |
| --- | ---: | ---: |
| One after the other | 2 | 2 |
| Follow-up during another follow-up | 2 | 1 |
| Follow-up during a cron tick | 2 | 1 |

The agent whose row is lost keeps running, but the Reviews tab does not list it, and a later request for the same PR can start a second review. How often this happens in real use was not measured.

### 3.4 Where the complexity sits (RQ3)

Table 3. Size and complexity by module (measured). Test code lines are those of `tests/test_<module>.py`. The page is the HTML, CSS and JavaScript inside `dashboard.py`.

| Module | Code lines | Functions | Complexity | Share | Over 10 | Over 20 | Test code lines |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `dashboard.py` (Python) | 1,262 | 110 | 704 | 43% | 20 | 5 | 1,909 |
| `review_spawn.py` | 848 | 56 | 362 | 22% | 9 | 3 | 1,240 |
| `watch_mentions.py` | 623 | 52 | 298 | 18% | 6 | 2 | 1,215 |
| `dashboard_remote.py` | 454 | 36 | 191 | 12% | 4 | 2 | 932 |
| `dashboard_ctl.py` | 248 | 18 | 82 | 5% | 1 | 0 | 367 |
| `make_icons.py` | 40 | 3 | 11 | 1% | 0 | 0 | 0 |
| **All Python** | **3,475** | **275** | **1,648** | **100%** | **40** | **12** | **5,663** |
| Page in `dashboard.py` | 1,951 | | | | | | |

The page has 1,423 lines of JavaScript, 457 of CSS and 71 of HTML. The test ratio is 1.63, with 445 test methods. The code has 51 settings, all of them named in SKILL.md, 17 places that start a subprocess, and 14 HTTP routes.

The most complex functions are `process` (47) and `followup` (38) in `review_spawn.py`, `Gate._handle` (38) in `dashboard_remote.py`, `_gather` (36) in `dashboard.py` and `run` (33) in `watch_mentions.py`. `process` is also the longest, with 160 lines.

Table 4. Needed and accidental complexity (code).

| Where | Kind | Reason |
| --- | --- | --- |
| Polling with a 10-minute overlap and a list of seen keys | Needed | Mentions of a user are found with search, and search results can arrive late |
| Waiting 60 seconds before a reaction | Needed | An instant reaction looks like a bot, and you may answer first |
| The gate's ten checks | Needed | It is the only thing between the tailnet and a page with no login. Its score of 38 is a flat list, one check after another |
| Process matching and a file lock in `dashboard_ctl.py` | Needed | Two starts at once could lose track of a running gate |
| Queue, resume and limits in `process()` | Needed, but in one place | The rules are wanted. One 160-line function with 7 nested functions is not |
| The digest as an interface | Accidental | `digest()` writes text, `review_spawn.py:110` and `dashboard.py:263` parse it again with their own patterns. A change of wording can break both |
| The Reviews tab | Accidental | `dashboard.py:1291-1293` splits a text table on double spaces, although `--sessions --json` exists |
| The page inside a Python string | Accidental | 30% of all script lines are not Python, so editors and linters see one long string |
| Settings and process checks | Accidental | The `.env` file is parsed in two places (`watch_mentions.py:115`, `dashboard.py:99`) and "is this pid alive" is written three times |

### 3.5 Where code and documents disagree

Table 5. Differences found while reading (code).

| Document says | Code does |
| --- | --- |
| Thread context is the root and "up to 19 latest replies" (SKILL.md:199) | `thread()` reads one page of 200 messages (`watch_mentions.py:392`). Slack returns the earliest messages first [3], so above 200 messages it takes replies near number 200, not the latest. The dashboard's `_gather` does the same (`dashboard.py:887`) |
| Every POST needs a same-origin `Origin` (SKILL.md:829) | The dashboard accepts a POST with no `Origin` (`dashboard.py:1525-1527`). The CSRF token is still required, and the gate does require `Origin` |
| The dashboard's own Slack calls are `conversations.replies` and image downloads (SKILL.md:995) | It also calls `users.info` for names (`dashboard.py:875`) |
| "One call per tick" (`watch_mentions.py:8`) | Search reads up to 5 pages, or 10 after a long gap, and names, threads and reactions add calls |
| The state file holds the last time and 500 keys (README.md:89) | It also holds up to 20 catch-up records (`watch_mentions.py:88`) |

One more inconsistency has no document to compare with: the dashboard and the control script follow `HERMES_HOME`, but the watcher and `review_spawn.py` do not. With another home folder the parts read different files.

## 4. Discussion

### 4.1 Principal findings

**The parts are simple, the text between them is not (RQ1, RQ3).** Five scripts with files and subprocesses are easy to follow. The hard part is that a digest is written as text, read by a wrapper, given to an LLM, stored by Hermes, and read back by the dashboard with regular expressions.

**The outer boundaries are strict (RQ2).** Slack methods, routes, logins and headers are all allowlists. The weak spots that are left are named in the skill's own documents. The main one is that the local dashboard has no login.

**High numbers are not always a problem (RQ3).** `Gate._handle` and `followup` have the same score. The first is a list you read from top to bottom. The second mixes reading the table, choosing a session, starting a process and saving. The score cannot tell them apart, so Table 4 gives reasons, not only numbers.

### 4.2 Comparison with prior work

An earlier report here tested RelaDraw 0.19.0 and advised committing rendered SVG files next to the sources, because GitHub does not draw RelaDraw blocks [6]. This report does that. Three things changed for this use since then:

- RelaDraw went from 0.19.0 to 0.40.0 in 63 days [7]. Its README still says the language changes often [5], so the version is pinned next to the sources.
- The package grew from 1.1 MB to 2.8 MB unpacked [7], still with no dependencies.
- Tables inside a diagram, used in Figure 3, came in 0.32.0 [8].

`check` found 8 overlapping labels in the first draft of Figure 1. In the next draft it did not report a line that ran through a container title, so looking at the picture is still needed. A check takes about 0.1 seconds.

### 4.3 Practical implications

Two defects to fix first. Both are small:

1. **Lock the review session table.** When saving, take a file lock, read the table again and change only your own rows. `dashboard_ctl.py:203` already uses such a lock to run one remote command at a time. Do not hold the lock while an agent starts.
2. **Read the end of long threads.** Follow Slack's cursor to the last page, in `thread()` and in `_gather()`.

Then simplify, in this order:

Table 6. Simplifications ranked by value against risk.

| Rank | Change | Value | Risk |
| ---: | --- | --- | --- |
| 1 | Reviews tab reads `--sessions --json` | Removes one text parser | Low. The JSON leaves out custom agents and joins targets of one session, so both need a decision |
| 2 | One settings reader and one process check, shared | Removes copies, and fixes the `HERMES_HOME` difference | Low |
| 3 | Give the digest a JSON form next to the text | Removes the parsing between watcher, wrapper and dashboard, the largest source of hidden coupling | Medium. The dashboard reads the digest from Hermes sessions, so old sessions still need the text parser until they expire (14 days by default) |
| 4 | Move the page to its own HTML file | Editors and linters can read 1,951 lines | Low. One more file to ship and to read at start |
| 5 | Split `process()` into decide, start and save | Makes the most complex function testable in parts | High. Queue and resume rules depend on order. Do it after rank 3 |

Leave the gate's checks, the overlap window and the seen keys as they are. Also correct the five statements in Table 5; for the first one, correct the code.

## 5. Limitations

- **Static reading.** No production traffic, logs or timings were looked at. Table 2 proves that a row can be lost, not how often.
- **One reader.** The split into needed and accidental is a judgement by one reader. No second reader checked it.
- **Not independent.** The model that wrote this report also helped to build parts of this system.
- **The metric.** Complexity counts branches in Python only. The page's JavaScript has line counts and no complexity score.
- **One version.** Line numbers are valid for commit `7d2c014` only.

## 6. Conclusion

The skill has five working scripts, strict outer boundaries and more test code than code. Its weak points are inside: text used as an interface, and one table with two writers and no lock. Fix the table and the long threads, then move the internal formats to JSON.

## Data and code availability

The scripts and raw output are in [benchmarks/slack-mention-watch-complexity](https://github.com/LaansDole/my-hermes-skills/tree/main/benchmarks/slack-mention-watch-complexity). The diagram sources and render command are in [assets/slack-mention-watch-system-design](https://github.com/LaansDole/my-hermes-skills/tree/main/reports/2026-12/assets/slack-mention-watch-system-design).

## References

[1] slack-mention-watch SKILL.md, version 2.21.0: <https://github.com/LaansDole/my-hermes-skills/blob/7d2c0146c9289309aa09dc0ca076c5a3181f6d41/skills/slack/slack-mention-watch/SKILL.md>
[2] slack-mention-watch README: <https://github.com/LaansDole/my-hermes-skills/blob/7d2c0146c9289309aa09dc0ca076c5a3181f6d41/skills/slack/slack-mention-watch/README.md>
[3] Slack API, conversations.replies (fetched 2026-12-27): <https://docs.slack.dev/reference/methods/conversations.replies>
[4] Tailscale Serve, identity headers (fetched 2026-12-27): <https://tailscale.com/kb/1312/serve>
[5] RelaDraw README, version 0.40.0 (read 2026-12-27): <https://github.com/reladraw/reladraw>
[6] Should Reladraw replace Mermaid for README diagrams?: <https://github.com/LaansDole/my-hermes-skills/blob/main/reports/2026-10/2026-10-24-mermaid-vs-reladraw.md>
[7] npm registry, reladraw versions, dates and sizes (fetched 2026-12-27): <https://registry.npmjs.org/reladraw>
[8] RelaDraw release 0.32.0 (read 2026-12-27): <https://github.com/reladraw/reladraw/releases/tag/v0.32.0>
