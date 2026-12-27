---
name: slack-mention-watch
description: Use when the user asks about Slack pings, mentions or what they missed, wants @mention alerts or a triaged digest while away, or asks to start/stop/open the mention dashboard (local UI server, or on a phone over Tailscale); can opt-in auto-react (:eyes: to questions, :raised_hands: to thanks) and opt-in start a background read-only review agent for PRs it is asked to review.
version: 2.21.2
author: LaansDole
license: MIT
metadata:
  hermes:
    tags: [slack, notifications, monitoring, cron]
    category: slack
    requires_toolsets: [terminal]
---

# Slack @mention watch

Lists Slack messages that `@`-mention the user, on demand or as background alerts. Reads only,
apart from one opt-in write: `--react` adds an emoji to each new mention (see "Auto-react"). Not
for: summarizing a day of Slack (use `slack-scan`), replying, keyword watches, or
`@here`/`@channel` pings.

The script lives at `~/.hermes/skills/slack/slack-mention-watch/scripts/watch_mentions.py`. If the
skill is installed elsewhere, `skill_view` returns its `skill_dir`; use `<skill_dir>/scripts/watch_mentions.py`.

## On demand: what pinged me?

When the user asks "any notifications?", "who pinged me?", "what did I miss?" or similar, run the
script with the **`execute_code` tool** (preferred -- it has no background/foreground options to
get wrong, and returns the full output):

```python
import os, subprocess
r = subprocess.run(["python3", os.path.expanduser(
    "~/.hermes/skills/slack/slack-mention-watch/scripts/watch_mentions.py"), "--recent", "24"],
    capture_output=True, text=True, timeout=120)
print(r.stdout or r.stderr)
```

Only if `execute_code` is unavailable, use ONE `terminal` call with `command` only:
`python3 ~/.hermes/skills/slack/slack-mention-watch/scripts/watch_mentions.py --recent 24`
-- and if it returns "notify/heartbeat only apply to background commands", do NOT retry it
unchanged; switch to `execute_code`.

- Hours match the question: "last hour" = `1`, floats are fine, "today" = `24` (don't compute
  midnight with extra commands).
- Relay the output as-is. It lists every mention in the window, newest first (max 50), and
  never touches the background job's state. With none it prints `No @<name> mentions in the last N h.`
- **Never claim you can't see Slack** -- this script is how you see it.
- After a longer absence ("what did I miss since Friday?"): `--since 2026-12-04` (or
  `--since 2026-12-04T18:00`, or epoch seconds; local time) lists every mention since then,
  newest first, at most 200. Add `--dms` (also with `--recent`) to include direct-message and
  group-DM conversations still waiting for your answer. Both are read only and never touch the
  background job's state.

## On demand: start the dashboard (local UI server)

When the user asks to run / start / open / launch the dashboard, UI, web UI or local server (from
the CLI or from Slack), run `scripts/dashboard_ctl.py start` -- never `dashboard.py` directly: that
one blocks forever and dies with the calling tool/gateway process. `dashboard_ctl.py` starts the
server detached (own session, survives the caller), waits until it listens, prints the URL and
returns. It is idempotent: a running dashboard is reused, not started twice.

```python
import os, subprocess
r = subprocess.run(["python3", os.path.expanduser(
    "~/.hermes/skills/slack/slack-mention-watch/scripts/dashboard_ctl.py"), "start"],
    capture_output=True, text=True, timeout=30)
print(r.stdout or r.stderr)
```

- `status` / `stop` work the same way ("is the dashboard up?", "stop the dashboard").
- `--port N` if 8090 is taken by something else (the script says so); `--open` also opens the
  browser -- only add it when the user asks from the CLI on the Mac, not from Slack.
- Relay the printed URL. `start` gives a loopback URL (`127.0.0.1`): it opens on the Mac running
  Hermes only. When the user wants it on a phone, or asks from Slack while away from the Mac,
  run `dashboard_ctl.py remote start` instead and relay the `https://...ts.net` URL and the
  mode it prints (see "Remote access from a phone"). If it prints `ERROR:`, relay the whole
  message as it is: it names the next step and can hold a link the user must open. Never install
  Tailscale, turn on Funnel or change `tailscale serve` config yourself.
- `remote status` / `remote stop` likewise ("is remote access on?", "stop sharing the
  dashboard"). Plain `stop` also stops remote access.
- Log: `~/.hermes/logs/slack-dashboard.log`; pid/port: `~/.hermes/scripts/.slack-dashboard.json`.
  `stop` only stops an instance `dashboard_ctl.py` started (it has the pid).

## Quick command `/pings`

Most reliable option: a quick command runs the script directly and bypasses the LLM. Add to
`~/.hermes/config.yaml`, then `hermes gateway restart`:

```yaml
quick_commands:
  pings:
    type: exec
    command: python3 ~/.hermes/skills/slack/slack-mention-watch/scripts/watch_mentions.py --recent 24
```

Same for the dashboard (`/hermes /dashboard` on Slack, no LLM involved):

```yaml
  dashboard:
    type: exec
    command: python3 ~/.hermes/skills/slack/slack-mention-watch/scripts/dashboard_ctl.py start
  dashboard-stop:
    type: exec
    command: python3 ~/.hermes/skills/slack/slack-mention-watch/scripts/dashboard_ctl.py stop
  dashboard-remote:
    type: exec
    command: python3 ~/.hermes/skills/slack/slack-mention-watch/scripts/dashboard_ctl.py remote start
  dashboard-remote-stop:
    type: exec
    command: python3 ~/.hermes/skills/slack/slack-mention-watch/scripts/dashboard_ctl.py remote stop
```

`/hermes /dashboard-remote` on Slack answers with the phone URL (see "Remote access from a
phone"). The agent does not add these entries for you.

On Slack, quick commands are NOT in the app manifest, so typing `/pings` makes Slack itself reply
"not a valid command", and `!pings` is NOT rewritten either (the `!` prefix only maps built-in
commands). Use **`/hermes /pings`** -- the `/hermes` slash command forwards `/pings` to the
gateway, which runs the quick command (reply is ephemeral, "only visible to you"). Slack blocks
slash commands inside threads, so send it from a DM or channel. Telegram/Discord/CLI accept
`/pings` directly.

## Setup

Install: copy or symlink this folder to `~/.hermes/skills/slack/slack-mention-watch`.

1. https://api.slack.com/apps -> your Hermes bot's app -> **OAuth & Permissions** -> **User Token
   Scopes** -> add `search:read`.
2. **Reinstall to Workspace**, approving as the Slack user to watch.
3. Put the **User OAuth Token** (`xoxp-...`) in `~/.hermes/.env`:
   `SLACK_USER_READ_TOKEN=xoxp-...`
4. Verify:

   ```bash
   python3 ~/.hermes/skills/slack/slack-mention-watch/scripts/watch_mentions.py --check
   ```

   Expect `mode: search` and `watching: <@U...>` = your Slack user. Touches no state.

| Mode | Token | Coverage |
| --- | --- | --- |
| `search` (preferred) | `SLACK_USER_READ_TOKEN` (xoxp, `search:read`) | Every channel, DM and group DM the user can see, threads included. |
| `history` (fallback) | `SLACK_BOT_TOKEN` (xoxb) | Only channels the bot was `/invite`d to; top-level messages only, no DMs. |

Fallback without a user token: `/invite` your Hermes bot into each channel to watch.

Names resolve via `users.info` on `SLACK_BOT_TOKEN` (needs `users:read`), so no extra user scope.

## Background alerts

A Hermes cron job runs the script every 5 minutes with `--no-agent`. It prints one block per NEW
mention and nothing otherwise, so nothing is delivered when nothing is new. No LLM involved.

`--script` must be a real file under `~/.hermes/scripts/` (symlinks are rejected as path
traversal), so install a wrapper:

```bash
cat > ~/.hermes/scripts/slack_mention_watch_cron.py <<'EOF'
#!/usr/bin/env python3
import os, runpy, sys
TARGET = os.path.expanduser(
    "~/.hermes/skills/slack/slack-mention-watch/scripts/watch_mentions.py")
sys.argv[0] = TARGET
runpy.run_path(TARGET, run_name="__main__")
EOF
python3 ~/.hermes/skills/slack/slack-mention-watch/scripts/watch_mentions.py  # set baseline once
hermes cron create "every 5m" --name slack-mention-watch \
  --script slack_mention_watch_cron.py --no-agent --deliver slack
```

Alerts go to `SLACK_HOME_CHANNEL` (your Hermes bot's DM) -- the only write in the flow. `--dry-run`
runs a real tick without saving state.

## Triage digest (LLM)

Alternative to the verbatim alerts: an LLM cron agent sorts each new mention into action plan /
review / reply / no action, using the surrounding thread. Use it *instead of* the alert job, not beside
it -- both advance the same state file, so whichever runs first would hide mentions from the other.

`watch_mentions.py --digest` runs the same tick as the default mode (same filters, dedupe and state;
`--dry-run` still saves nothing), then:

- nothing new (or a rate-limited/offline tick) -> prints only `{"wakeAgent": false}`. Hermes treats
  that last stdout line as a gate and skips the agent run: no LLM call, nothing delivered.
- otherwise -> a plain-text context block, oldest mention first:

  ```
  NEW MENTIONS: N   (watched user: @name)   now: Tue 2026-10-13 08:30 +07
  ### Mention 1 -- #channel -- from <sender> at Mon 2026-10-12 14:49
  Permalink: <url>
  Mention: <text>
  Thread (k messages):
  [Mon 10-12 14:39] sender: text
  ```

  All times are local; every line carries its weekday and date, and `now:` gives the model
  "today", so it never has to infer days.

  The thread comes from `conversations.replies` (thread root + up to 19 latest replies, 600 chars
  per message, ~12k chars total; oldest thread lines are dropped first, mentions always stay). If
  the call fails the mention shows `(thread context unavailable: <error>)` and the tick goes on.

Thread context needs these extra **User Token Scopes** on the same app (reinstall after adding):
`channels:history`, `groups:history`, `im:history`, `mpim:history`. Without them the digest still
works, each mention just shows the `missing_scope` note.

Hermes runs cron scripts as `python <script>` with **no arguments** (`--script` takes a file path
only), so `--digest` goes into a second wrapper:

```bash
cat > ~/.hermes/scripts/slack_mention_digest_cron.py <<'EOF'
#!/usr/bin/env python3
import os, runpy, sys
TARGET = os.path.expanduser(
    "~/.hermes/skills/slack/slack-mention-watch/scripts/watch_mentions.py")
sys.argv = [TARGET, "--digest", *sys.argv[1:]]  # extra args (e.g. --dry-run) pass through
runpy.run_path(TARGET, run_name="__main__")
EOF
python3 ~/.hermes/scripts/slack_mention_digest_cron.py --dry-run  # preview, saves nothing
hermes cron create "every 5m" "$(cat ~/.hermes/scripts/slack_mention_digest_prompt.txt)" \
  --name slack-mention-digest --script slack_mention_digest_cron.py \
  --model <model> --provider <provider> --reasoning-effort high --deliver slack
```

Use `--reasoning-effort medium` or `high`, never `max`: on this short digest `max` made up ~88% of
the job's spend (about 9k output tokens per run).

`--model <model> --provider <provider>` pin the job's model. Anthropic-family models on a gateway
that exposes both OpenAI-chat and Anthropic-messages APIs may need the provider's Anthropic
variant: e.g. Claude models via Command Code use `--provider commandcode-anthropic`; with plain
`commandcode` they fail with HTTP 400 'must be called via /provider/v1/messages'.

Restrict the job's tools: the agent only needs the script output it is given. `hermes cron
create`/`edit` have no toolset flag, and a job without `enabled_toolsets` (or with an empty list)
gets the default cron toolset -- including `terminal`, which can reach Slack with the bot token in
`~/.hermes/.env` and post as the bot. Either create/update the job through the agent's cronjob tool
(`cronjob_manage`) with `enabled_toolsets=["todo","no_mcp"]`, or set
`"enabled_toolsets": ["todo", "no_mcp"]` on the job in `~/.hermes/cron/jobs.json`. (`no_mcp` keeps
MCP servers from being merged back in.)

Save the prompt below as `~/.hermes/scripts/slack_mention_digest_prompt.txt` first (or paste it
as the quoted prompt argument). The script output is injected into it on every run. No `--no-agent`:
the agent writes the delivered message. If an alert job already exists, remove it
(`hermes cron remove <id>`) once the digest job works.

Cron agent prompt:

```text
You receive new Slack @mentions of the user, each with its thread context, in the script output
above. Triage them into a short Slack-friendly digest (plain text). Sort each thread into exactly
one bucket:

1. ACTION PLAN -- ONLY when the user is asked to do new work that needs planning (build, document,
   investigate, decide) and the thread does not show it already done or in progress by the user.
   For each:
   - Goal (1 line)
   - Context (problem, current workaround, concrete numbers from the thread)
   - Questions to clarify (2-5, aimed at who to ask)
   - Tasks (3-6 concrete steps)
   - Where it could live (suggestion)
2. REVIEW -- review a PR or link, approve, check a fix or verify on staging; includes the user's own
   open PRs waiting on someone. One line: what + links.
3. REPLY -- a direct question that just needs an answer from the user (status, yes/no, "have you
   tested X?"). One line: who asked, what; add a short suggested answer only if the thread makes
   it obvious, marked "(suggestion)".
4. NO ACTION -- thanks, FYI, "approved", resolved, or already handled by the user. One line each.

Rules:
- Use the dates and weekdays exactly as given in the input (the first line has "now"). Never
  infer or compute a weekday.
- If the user already replied in the thread with a commitment ("will do", "on it"), it is not
  NO ACTION unless the thread shows it resolved.
- At most one item per thread: merge mentions from the same thread into one item.
- Order: ACTION PLAN, REVIEW, REPLY, NO ACTION. Include each item's permalink.
- Never invent facts not in the thread; mark assumptions.
- Output plain text only. Do not call tools.
- Even if every item is NO ACTION, still send the one-line list so nothing is hidden. Reply
  exactly [SILENT] only if the script output contains no mentions.
- Read-only: never suggest posting on the user's behalf. Reactions shown as `Reacted:` were
  applied by the script; do not mention adding more.
```

## Auto-react (opt-in)

`--react` (or `SLACK_MENTION_REACT=1`) makes the script add one emoji, as the user, to every NEW
mention of a default or `--digest` tick. Off by default; never in `--recent`, `--check` or history
mode. Rules are deterministic (no LLM), first match wins, and Slack link/user markup is stripped
before matching so a URL's `?` is not read as a question:

| Mention | Signal | Reaction |
| --- | --- | --- |
| Question or request | `?`, or can/could/would/will you, please, pls, review, check, take a look, help, need you, PTAL, any update, lmk, let me know, question* (question, questions, ...), let's/lets, can/could/should we, can/could I, is it ok(ay), are you able, wdyt, thoughts | `:eyes:` |
| Thanks | thanks, thank you, thx, ty, tks, cam on | `:raised_hands:` |
| Clear FYI | fyi, I've/I have/I commented, commented on/in, done, merged, deployed, released, approved, lgtm, resolved, nvm | `:memo:` |
| Anything else | a direct ping is a request by default (follow-ups like "one UX question. I expected..." or "Let's ... use X") | `:eyes:` |

Skipped (one `conversations.replies` call, checked after the wait below), output
`Reacted: none (...)`:

- `already reacted` -- the user's own emoji, any name, is already on the mention itself (a
  reaction on the thread root does not count, someone else's reaction does not count);
- `already replied` -- the user posted in that thread after the mention.

The lookup is `conversations.replies(ts=<thread root>, oldest=<mention ts>, inclusive=true)`.
`search.messages` matches never carry `thread_ts` -- the root is only in the permalink's
`?thread_ts=` -- and `conversations.replies` with a reply's own ts returns just that one message,
so passing the mention ts would never see the user's later replies.

A reaction is never sent sooner than 60 s after the mention was posted
(`SLACK_MENTION_REACT_DELAY_SECS`, `0` disables) -- an instant reply looks like a bot; the tick
sleeps out the remainder. Cron ticks every 5 min, so the usual delay is 1-5 min and most mentions
are already older than a minute, so nothing sleeps. `already_reacted` counts as success. A failed
write prints one stderr line `react failed on <channel>:<ts>: <error>`, the tick still advances
state, and the output line reads `Reacted: failed (...)` -- no retry storms, no duplicate digest.

Setup:

1. https://api.slack.com/apps -> your app -> **OAuth & Permissions** -> **User Token Scopes** ->
   add `reactions:write`, then **Reinstall to Workspace**.
2. `watch_mentions.py --check` now prints `react scope: yes`.
3. Preview without writing:
   `python3 ~/.hermes/scripts/slack_mention_digest_cron.py --dry-run --react`
   -> each mention shows `Reacted: :eyes: (dry run, not sent)`.
4. Enable in the cron wrapper: `sys.argv = [TARGET, "--digest", "--react", *sys.argv[1:]]`
   (or put `SLACK_MENTION_REACT=1` in `~/.hermes/.env`).

Reactions use `SLACK_USER_REACT_TOKEN` if set, else `SLACK_USER_READ_TOKEN`; a separate token lets
the read scope stay on a token you never grant writes to.

## Jev shadow (opt-in)

Logs TypeSafe Jev's view of each new mention beside the deterministic result, to collect the
data needed before Jev may ever decide anything. **No behaviour change**: the output, reactions
and skips are exactly as without it. Jev's probabilities are not calibrated on Slack mentions,
so bands get picked from this log, not guessed.

Per NEW mention of a default or `--digest` tick, one Jev call (`api.typesafe.ai/v1/systemone`)
answers five yes/no questions over the mention + its thread: `request`, `thanks`, `fyi` (the
emoji classes), `handled` (the user already committed to it or it is resolved) and `review`
(the same question the review gate asks, see "Background review agent"; logged only). Policy in
code: `request >= 0.9` -> `eyes`, else `thanks >= 0.9` -> `raised_hands`, else `fyi >= 0.9` ->
`memo`, else none (Jev unsure, regex decides).

Enable in `~/.hermes/.env`: `SLACK_MENTION_JEV_SHADOW=1` and `TYPESAFE_API_KEY=...`. It sends
the mention and thread text to a third party, which is why it is off by default. One JSON line
per mention goes to `~/.hermes/scripts/.slack-mention-jev.jsonl` (mode 600; `--dry-run` prints
rows to stderr instead): `regex_emoji`, `react_status`, `p` (five probabilities), `jev_emoji`,
`jev_model`, `ms`, `error`. A Jev failure is logged as an error row; a rejected key prints one
stderr line and stops Jev calls for that tick. The tick itself never fails because of Jev.

After ~2 weeks, see where Jev and the rules disagree, then label those rows by hand:

```bash
python3 -c "import json,os;[print(r['regex_emoji'],r['jev_emoji'],r['p'],r['mention'][:80]) for r in map(json.loads,open(os.path.expanduser('~/.hermes/scripts/.slack-mention-jev.jsonl'))) if r['jev_emoji'] and r['jev_emoji']!=r['regex_emoji']]"
```

## Background review agent (opt-in)

`scripts/review_spawn.py` wraps the digest: it runs `watch_mentions.py --digest --react <args>`,
and when `SLACK_REVIEW_AGENT` is set, each new mention that asks the user to review a GitHub PR
(`github.com/<owner>/<repo>/pull/<n>`, optionally also ticket keys) starts a detached,
headless, read-only coding-agent session that reviews it. A `review:` line with the session id
and resume command goes into that mention's block, so the digest shows it. Without
`SLACK_REVIEW_AGENT` the output is byte-identical to the plain digest. Reactions only stays the
default.

**Review gate.** Only the `Mention:` text (not the thread) decides whether it is a review ask:
PTAL, "take/have a look", review/re-review asked of the reader ("can you review", "please
review", "review this ..."), check/test/verify/approve with an object after "can you" /
"please" ("could you check this", "please test it on staging"), or a PR link plus a request
word. Not: "so I can review", "in review", "check and assign", "update the list", "edit your
message". Targets come from the mention text; if it has none, from the thread's first line (its
root) only, never the rest of the thread (max 5). A non-ask gets `review: skipped (not a review
request)`, an ask without a target `review: skipped (no target in mention or thread root)`.

**Jev second opinion (opt-in).** `SLACK_REVIEW_JEV=1` plus `TYPESAFE_API_KEY` sends each
regex-positive mention (plain text, thread lines, watched user) to TypeSafe Jev (`jev-latest`,
one POST to `api.typesafe.ai`) with the same `review` question as the Jev shadow log. p(review)
below `SLACK_REVIEW_JEV_MIN` (0.8; real asks score ~0.98 with thread context, a triage false
positive 0.68) -> `review: skipped (not a review request (jev 0.68))`. Errors -> the regex
decides; HTTP 401/403 turns Jev off for the tick with one stderr line (never the key). One JSON
row per call goes to `SLACK_REVIEW_JEV_LOG` (chmod 600; `--dry-run`: stderr). Off by default:
it sends Slack text to a third party.

**Session table.** `SLACK_REVIEW_STATE` keeps one entry per target: session id, agent, first
and last run, run count, reviewed PR head commit, pid and queued updates. Per target:

- PR whose head commit equals the reviewed one -> skipped as `already reviewed <id>`, any age;
- ticket, or PR head unknown (gh failed) -> skipped while its last run is less than
  `SLACK_REVIEW_DAYS` (7) days old;
- otherwise, if an omp/claude session of the current agent owns the target, that session is
  **resumed** with a follow-up brief: the new Slack block(s) and, for PRs, only the `old..new`
  diff. Other targets get one new session; a block can get both lines.
- A session still running (pid alive) is never started twice: the block is queued
  (`review: busy <id> (update queued)`) and delivered by the first tick after the run ends, also
  a tick without new mentions; that result goes to stderr as
  `[slack-review] queued update: review: ...`. If no queued target needs a review any more
  (merged, approved, ...) or `SLACK_REVIEW_AGENT` changed since, the update is dropped. A queued
  update gets one delivery attempt; a failed one is not retried.

Custom agents have no session id: once the dedupe lets a target through, it gets a new run.
Entries without a run for 30 days are pruned. A pre-2.7 state file (`{target: {session, at}}`)
is migrated on the next save; those entries dedupe but are never resumed (agent unknown).

The cron tick and the dashboard's follow-up may run at the same time. Each change locks
`<SLACK_REVIEW_STATE>.lock`, reads the table again and writes only its own entries, so no started
session gets lost. The lock is never held while an agent starts. If another process holds it for
10 s:

- before a start: nothing starts, `review: failed (session table not available: ...; nothing was
  started)`;
- after a start: the entry is saved without the lock and stderr has a warning.

If the save itself fails, stderr (or the answer of the follow-up hook) names the started session.
A session is never resumed by two processes. Two NEW sessions for one PR are still possible when a
tick and a follow-up start within the same few seconds, before either has a session id; both are
then in the table, the review under the PR and the follow-up under `followup:<session id>`.

`python3 scripts/review_spawn.py --sessions` prints the table, newest run first (read only: no
watcher run, no Slack call; add `--json` for the dashboard's sessions hook answer, see
"Dashboard"):

```
TARGET        AGENT  SESSION  RUNS  LAST RUN          REV      STATUS  RESUME
acme/api#812  omp    <id>     2     2026-11-10 09:30  5d6e7f8  idle    cd ~/code && omp --resume <id>
ABC-123       omp    <id>     1     2026-11-09 16:02  -        idle    cd ~/code && omp --resume <id>
```

STATUS is `running` while the recorded pid is alive.

**Follow-up hook.** `python3 scripts/review_spawn.py --followup` is what the dashboard's "Send to
agent" button runs when `SLACK_REVIEW_AGENT` is set (see "Dashboard"). It reads one JSON object
from stdin (`key`, `block`, `note`, `session`, `context`, `mode`, ...) and prints one JSON line
(with the `pid` and `log` of the run it started). It starts one session of the configured agent
on that Slack block, the thread and image context the dashboard gathered (`context`, when not
empty) and the note as its instruction, under the
same read-only rules and git/gh guard as a review. If `session` is given and owned by the current
omp/claude agent, that session is resumed instead; if its pid is still alive the answer is
`busy <id>` and nothing starts. Custom agents never resume. The run is recorded in the session
table under the first PR/ticket found in the block, or under `followup:<last 10 chars of the
key>` when the block names none or that target already has another session, so `--sessions` and
the Reviews tab list it. If the table cannot be saved after the start, `message` says so next to
the session id. No watcher run, no Slack call.

### Setup interview (ask, don't assume)

Before enabling it, ask the user, one question at a time:

1. Reactions only, or reactions + background review agent? Recommend reactions only if unsure.
   Warn: every review is an unattended agent run that costs tokens and reads the code of the
   PRs (up to `SLACK_REVIEW_MAX_SPAWNS` per tick).
2. Which agent: `omp` (Oh My Pi), `claude` (Claude Code), or a custom command?
3. Workdir: the directory the agent runs in, usually the folder holding the clones of the
   repos it will review.
4. Model (and for omp, thinking effort)? Unset = the agent's default.
5. PRs only, or ticket keys too? If tickets: a regex for the keys (e.g.
   `\b[A-Z][A-Z0-9]+-\d+\b`), and optionally Jira Cloud credentials so done tickets are skipped.
6. Optional: a text file with the user's own review rules (skills to follow, focus areas).

Then:

1. Write the answers into `~/.hermes/.env`, e.g.

   ```
   SLACK_REVIEW_AGENT=omp
   SLACK_REVIEW_WORKDIR=~/code
   SLACK_REVIEW_MODEL=<model>
   SLACK_REVIEW_TICKET_RE=\b[A-Z][A-Z0-9]+-\d+\b
   ```

2. Point the digest wrapper at the review script (it adds `--digest --react` itself):

   ```bash
   cat > ~/.hermes/scripts/slack_mention_digest_cron.py <<'EOF'
   #!/usr/bin/env python3
   import os, runpy, sys
   TARGET = os.path.expanduser(
       "~/.hermes/skills/slack/slack-mention-watch/scripts/review_spawn.py")
   sys.argv = [TARGET, *sys.argv[1:]]  # extra args (e.g. --dry-run) pass through
   runpy.run_path(TARGET, run_name="__main__")
   EOF
   ```

3. Add this rule to the cron prompt (`~/.hermes/scripts/slack_mention_digest_prompt.txt`):
   `- Copy any "review:" line from a mention verbatim into that mention's item.`
4. Preview: `python3 ~/.hermes/scripts/slack_mention_digest_cron.py --dry-run` -> eligible
   mentions show `review: (dry run, would spawn for: ...)`. Nothing is spawned or saved.

Going back to reactions only: remove `SLACK_REVIEW_AGENT` (the wrapper may stay).

### Agents

| Agent | Command | Session id | Resume |
| --- | --- | --- | --- |
| `omp` | `omp -p --mode json --config <dir>/omp-noresume.yml [--model M] [--thinking E] --cwd <workdir> @<brief>` | `id` of the first `type: session` JSON line | `cd <workdir> && omp --resume <id>` |
| `claude` | `claude -p <brief text> --output-format stream-json --verbose [--model M] --permission-mode default --allowedTools <read-only list> --disallowedTools Edit Write NotebookEdit` | `session_id` of the first `type: system`, `subtype: init` line | `cd <workdir> && claude --resume <id>` |
| `custom` | `SLACK_REVIEW_CMD`, shlex-split, `{brief}` (path) and `{workdir}` replaced | none | log path shown instead |

Resumed runs add `--resume <id>`: omp right after `--mode json`, claude right after the prompt
(`claude -p <follow-up text> --resume <id> --output-format ...`, same flags). Custom agents are
never resumed.

The claude allowlist is `Read Grep Glob "Bash(gh pr view:*)" "Bash(gh pr diff:*)"
"Bash(gh pr checks:*)" "Bash(git fetch:*)" "Bash(git show:*)" "Bash(git diff:*)"
"Bash(git log:*)"` (no `gh api`: it also allows POSTs). `omp-noresume.yml` holds exactly
`autoResume: false`: with `autoResume` on, `omp -p` would resume the user's latest session in
that directory instead of starting a fresh one.

Each run is detached (own session, stdin closed), started in the workdir. The brief, stdout and
stderr go to `SLACK_REVIEW_DIR` as `<time>-<targets>.md` / `.jsonl` (custom: `.log`) / `.err`
(follow-ups: `<time>-<targets>-followup.*`). They hold Slack text: new ones are readable by your
user only (0600), and the default directory is 0700. A directory you set yourself keeps its mode if
it exists. Files written before 2.21.1 keep theirs. The brief holds the Slack block verbatim, the
targets, read-only rules (gh pr view/diff/checks, git fetch + show/diff/log; never edit, commit,
checkout, push, comment, approve or post anywhere) and asks for P0/P1 findings only (severity,
file:line, problem, impact, fix), else "No P0/P1 findings"; a follow-up asks for new P0/P1
findings only. The `SLACK_REVIEW_INSTRUCTIONS` file is appended to the first brief under
"Additional instructions". The review result stays in the agent session; nothing is posted.

### Skip rules and output

No spawn and no `review:` line when the mention's `Reacted:` line says `already replied` /
`already reacted` or is `:raised_hands:` / `:memo:` (dry-run variants too). Per target, checks
fail open (any error = review it):

- PR merged / closed / approved, or reviewed by `SLACK_REVIEW_GH_LOGIN` at or after its last
  commit -> `merged` / `closed` / `approved` / `already reviewed by you` (via `gh pr view`);
- ticket in a done status category -> `done (<status>)`, only when `JIRA_URL`, `JIRA_EMAIL`
  and `JIRA_TOKEN` are set (`GET /rest/api/2/issue/<key>?fields=status`).

Dedupe and resume follow the session table above. Lines, inserted after `Reacted:` (a block
with new and resumed targets gets one line each):

```
review: <id> (acme/api#12) -> cd ~/code && omp --resume <id>
review: resumed <id> (acme/api#12, 1a2b3c4..5d6e7f8) -> cd ~/code && omp --resume <id>
review: busy <id> (update queued)
review: skipped (not a review request)
review: skipped (not a review request (jev 0.41))
review: skipped (no target in mention or thread root)
review: skipped (acme/api#9 merged)
review: skipped (acme/api#12 already reviewed <id>)
review: skipped (spawn cap reached)
review: failed (<reason>; log <path>)
review: (dry run, would spawn for: acme/api#12)
review: (dry run, would resume <id> for: acme/api#12)
review: started (log <path>)                          (custom agent)
```

A resumed line shows the reviewed and current head commit (`?` = unknown). Partly skipped
mentions get ` [skipped: <target> <reason>; ...]` appended. `SLACK_REVIEW_MAX_SPAWNS` counts new
and resumed runs. Any error in the review layer prints `[slack-review] error: ...` to stderr and
the raw digest; the exit code is always `watch_mentions.py`'s.

| Variable | Default |
| --- | --- |
| `SLACK_REVIEW_AGENT` | unset -> feature off; `omp` / `claude` / `custom` |
| `SLACK_REVIEW_WORKDIR` | required when on; directory the agent runs in |
| `SLACK_REVIEW_MODEL` | unset -> agent default; passed as `--model` |
| `SLACK_REVIEW_EFFORT` | unset; omp only, passed as `--thinking` |
| `SLACK_REVIEW_CMD` | custom agent command template |
| `SLACK_REVIEW_MAX_SPAWNS` | `3` runs (new + resumed) per tick |
| `SLACK_REVIEW_TICKET_RE` | unset -> PRs only; regex for ticket keys |
| `SLACK_REVIEW_INSTRUCTIONS` | unset; text file appended to the brief |
| `SLACK_REVIEW_STATE` | `~/.hermes/scripts/.slack-review-spawn.json` (chmod 600); the session table. An empty `<name>.lock` lies next to it |
| `SLACK_REVIEW_DAYS` | `7`; tickets and PRs with unknown head are not re-reviewed sooner |
| `SLACK_REVIEW_DIR` | `~/.hermes/cache/slack-review-spawns` (briefs + logs; files 0600, the default directory 0700) |
| `SLACK_REVIEW_ID_TIMEOUT` | `30` s to wait for the session id |
| `SLACK_REVIEW_GH` | `gh` on PATH, else `/opt/homebrew/bin/gh`, else `/usr/local/bin/gh` |
| `SLACK_REVIEW_GH_LOGIN` | `gh api user --jq .login` |
| `JIRA_URL`, `JIRA_EMAIL`, `JIRA_TOKEN` | unset -> tickets not checked (Jira Cloud API token, basic auth) |
| `SLACK_REVIEW_JEV` | unset -> off; `1` asks Jev about regex-positive mentions (needs `TYPESAFE_API_KEY`) |
| `SLACK_REVIEW_JEV_MIN` | `0.8`; lowest p(review) that still spawns |
| `SLACK_REVIEW_JEV_LOG` | `~/.hermes/scripts/.slack-review-jev.jsonl` (chmod 600) |
| `SLACK_REVIEW_GUARD` | on; `0` removes the git/gh guard wrappers (not recommended) |
| `SLACK_REVIEW_GUARD_DIR` | `<SLACK_REVIEW_DIR>/guard-bin`; rewritten on every run |

Agent binaries are looked up on PATH, then in `~/.local/bin`.

## Away catch-up

When the background job was paused or the machine was off, the first tick afterwards is a
**catch-up tick**: the state file exists and the last tick is at least
`SLACK_MENTION_CATCHUP_MINS` (default 240, `0` = off) old. Nothing has to be set up; pausing the
cron job and resuming it is enough.

A catch-up tick:

- pages the search wider (100 per page, up to 10 pages = 1000 results); if even that is cut it
  says so on stderr
  (`catch-up truncated at <n> results; older pings: use --since`),
- adds the direct-message and group-DM conversations that still wait for your answer
  (`SLACK_MENTION_DMS`: `catchup` = only on a catch-up tick (default), `always` = on every tick,
  `off` = never). Needs search mode (`SLACK_USER_READ_TOKEN`); messages from bots and apps, from
  ignored users and in the home channel are dropped, and a conversation where you wrote last is
  not waiting. One block per conversation: `Kind: direct message (<k> unanswered)` and the
  messages as `Thread (<k> messages):`,
- adds one line under the header of the digest (first line of the alert), only when there is
  something new: `AWAY: <from> -> <to> (<duration>)`, for example
  `AWAY: Thu 2026-12-03 19:35 -> Sun 2026-12-06 20:52 (3d 1h)`. A digest prompt can use it to
  open the reply with "While you were away" and to group by urgency,
- records the window in the state file: `catchups: [{from, to, mentions, dms, keys}]`, the last
  20. The dashboard reads it (banner, "Away" scope, labels); `--dry-run` records nothing.

A catch-up digest may carry up to 40000 characters of context instead of the usual cap.

## Dashboard

`scripts/dashboard.py` serves one local page with everything in one place: the mentions the bot
was given, every reply the cron agent produced, each run of the job, the review session table,
Pause / Resume buttons for the job, and a "Follow up" button, a "Done" checkbox and a follow-up panel (Ask, or
Send to agent) on every notification and every bot reply, with all follow-ups listed on their
own tab. Python stdlib only, no external assets.

```bash
python3 ~/.hermes/skills/slack/slack-mention-watch/scripts/dashboard.py --open
# slack-mention dashboard: http://127.0.0.1:8090
```

That runs in the foreground. To run it in the background (and from Slack / an agent), use
`scripts/dashboard_ctl.py start|status|stop` -- see "On demand: start the dashboard".

`--port N` (default 8090). It binds `127.0.0.1` only; `--host` accepts `127.0.0.1` or
`localhost` and refuses anything else. A phone reaches it through a separate gate, see "Remote
access from a phone". `--check` prints the detected jobs and each data source
(found / MISSING), then exits without starting a server.

Watched jobs are detected from `~/.hermes/cron/jobs.json`: script `slack_mention_digest_cron.py`
or `slack_mention_watch_cron.py`, or a name starting with `slack-mention`. `--job <id>`
(repeatable) replaces the auto-detection.

| Tab | Source | Shows |
| --- | --- | --- |
| Notifications | cron sessions in `~/.hermes/state.db` | Mentions the bot received in the last 24 h / 3 d / 7 d / 2 weeks, deduped by permalink, with their `Reacted:` and `review:` lines, a "Follow up" button at the start of the row (it opens the follow-up panel) and a "Done" checkbox at the end of its time line. Each row has the sender's initials avatar, a coloured source pill (`#channel`, `DM`, `Group DM`, and `Jira KEY` / `Linear KEY` / `PR repo#N` when the text names one) and an "Asks you" chip. A direct-message conversation has a "Direct message" chip and its count of unanswered messages; a block with any other `Kind: <what>` line (e.g. `Kind: Jira review on your ticket`, written by a digest add-on) gets a rose chip with that text minus a leading `Jira` / `Linear` / `Slack`, and counts as "Asks you" when it says `review`; an item of the newest catch-up has a "While away" chip. Slack links, `code` and code fences are rendered; text longer than four lines is cut with a "Show more" button. "Fetch live from Slack" runs `watch_mentions.py --recent <hours>` on click only (never on load or refresh) and shows its output. Filters: search, "Asks you only", "Hide done"; while a catch-up is recorded the time scope has a fifth segment, "Away": the items of the newest catch-up. |
| Bot replies | same sessions | Each run that woke the model: date, model, the reply sent to Slack (or a Silent chip) and the mentions that run was given ("2 mentions: Bob, Eve"). A run whose input had an `AWAY:` line has a "Catch-up" chip and its window. Each run has its own "Follow up" button (left of its head line) and "Done" checkbox (right), and so has every mention inside it. Search; "Show silent", "Hide done", "Has follow-up" filters. |
| Follow-ups | the triage file, plus the sessions named in notifications and bot replies | Every Ask and every agent session, grouped into threads (one per session; a follow-up of a follow-up joins its thread), newest activity first; the count is the threads that are not done. Each thread: a "Follow up" button, an ASK / AGENT / MIXED / AUTO chip, a status chip, one "Done" checkbox for all its turns, a link back to the root source, the resume command once, then the turns oldest first: your text, status, and the answer or final report. The Slack context that went along shows once per thread when every turn had the same, else per turn. A thread is in the time scope when any turn (for an auto thread, its session's last run) is. "Hide done", "Running only", "Agent only" filters. |
| Activity | `~/.hermes/cron/executions.db` | Counts and a table (Claimed, Finished, Outcome, Detail): nothing new (gate suppressed the run), sent, error, missed. The tally counts every run on record ("200 of 986"); "Show older" loads more. The run that made a catch-up tick is labelled "Catch-up" with its window. |
| Reviews | `review_spawn.py --sessions` | The review session table; without sessions, how to turn the review agent on (`SLACK_REVIEW_AGENT`). |

A tab's badge counts what needs you there and is absent at zero: Notifications = asks not done,
Bot replies = replies not done, Follow-ups = threads not done, Activity = runs that ended in an
error (all four inside the time scope), Reviews = sessions running. Hover a badge for its
meaning. How many items a tab lists is the tally in its filter bar ("12 of 12").

On Notifications, `j` / `k` move down / up the rows, `x` ticks "Done" on the focused row and `f`
opens its follow-up panel (Escape closes it). Each group heading has "Mark all done". Every tick
can be taken back with "Undo" in the message line at the bottom of the window. In a bot reply
the digest's section names show as small labels, sections that only say "None." as one closing
line, and a resume command (`cd <dir> && omp --resume <id>`) has a "Copy" button.

The status bar and the open tab refresh every 30 s. A mention only appears under Notifications
once a digest run carried it; in alert mode (`--no-agent`) there are no cron sessions, so use the
live fetch there.

Away catch-up on the page (see "Away catch-up"): one line at the foot of the header reads "Away
Wed 03:45–08:37 · 2 not done · Show · Dismiss". "Show" opens the "Away" scope. The line goes
away when you dismiss it, when every notification of the catch-up is done, or 24 hours after
the window ended; the "Away" scope and the "While away" chips stay. A paused job
shows "Paused since <time> (<duration>)" and a "What's waiting?" button: on a click only, it
runs the read-only `watch_mentions.py --since <paused at> --dms` and shows the output.
`GET /api/status` carries `away: {from, to, duration, mentions, dms, notifications, open,
dismissed, retired, key}` (or `null`; `retired`: the header no longer shows it),
`GET /api/mentions?away=1` its items, and `POST /api/waiting?job=<id>`
is the button.

Every tab has a sticky filter bar under the tabs: search, a time-scope segmented control,
toggle chips for the state filters, and on the right the tally ("7 of 365") and the tab's action.
Notifications, Bot replies and Follow-ups share one time scope: **24h**, **3d**, **7d**,
**2w** (now minus 24 / 72 / 168 / 336 hours; default 24h). Changing it on one tab changes all
three and the badges. 2w is the whole retention window. A search or a toggle that is on shows as a
removable chip on a second line with "Clear all" (per tab); when nothing matches, the page names
the filters and offers "Clear all". "/" focuses the search field. On a narrow screen the toggles
sit behind a "Filters (n)" button. All filters and the active tab are remembered by the browser
(localStorage key `smw-filters`: one scope, one set of filters per tab; a 2.14 to 2.18 value
keeps the scope of the tab that was open, a 2.13.1 value is migrated, and a scope that no
longer exists becomes the nearest one: Today -> 24h, 30 days / All -> 2w).

**Retention.** Nothing older than `SLACK_DASHBOARD_RETENTION_DAYS` (default 14, `0` = off) is
shown or kept. The API never returns older runs, mentions or follow-ups. Once at start (in a
background thread) and then every 6 hours the dashboard deletes, for each watched job name,
that job's cron sessions older than the window through the Hermes CLI:
`hermes sessions prune --older-than <N>d --source cron --title "<job name> · " --yes` (argv
list, no shell, 120 s). Hermes titles a cron session `<job name> · <Mon DD HH:MM>`, so the title
filter matches that job only. It then saves the triage file, which drops follow-ups (with
their image folders) and triage entries without activity inside the window. The result goes to
the dashboard log and to `GET /api/status` as `retention: {days, last_run, sessions_deleted,
followups_deleted, error}`; the status bar says "Keeps 14 days" and its tooltip names the last
run.

Colour carries meaning, always with a word: amber = needs you (Asks you, Paused), green =
running / answered / sent, red = error / failed, rose = follow-ups and agents, cyan = Ask and
DMs, indigo = channels and links. The dot before a running state pulses (not under
`prefers-reduced-motion`). `DESIGN.md` has the tokens and their contrast.

Controls, per watched job:

- **Pause** -> `hermes cron pause <id>`.
- **Resume** -> removes a scheduled resume if one exists, then `hermes cron resume <id>`.
- **Pause until** <date/time> -> `hermes cron pause <id>`, then a one-shot helper job:
  `hermes cron create "<iso time>" --name "resume-<job name>" --script
  slack_dashboard_resume_<id>.sh --no-agent --deliver local --catch-up on`. The helper script
  (`~/.hermes/scripts/slack_dashboard_resume_<id>.sh`, mode 700) runs `hermes cron resume <id>`.
  A helper job is needed because `hermes cron resume <id> --at <time>` rejects recurring jobs
  (re-arm is one-shot-only). `--catch-up on` runs it on return if the machine was off at that time.
- **Cancel scheduled resume** -> `hermes cron remove <helper id>`; the job stays paused.

A scheduled resume is any enabled `--no-agent` job whose script under `~/.hermes/scripts/`
contains the watched job's id, so a helper made by hand shows up too (and is removed by Resume,
Cancel and a new Pause until).

Triage, per notification (Notifications tab, and the same rows inside a run on Bot replies) and
per bot reply:

- **Done checkbox** ("Done: <sender>, <time>", at the end of the row's time line: "14:19 · Open ·
  [ ] Done"; the word is its label) -> marks the notification done. Done rows move
  into a folded "Done (n)" group at the end. A row that stands for the same message sent twice
  marks every copy. A notification ticked on one tab shows ticked on the other.
- **Bot reply checkbox** ("Done: bot reply, <time>", at the right end of the run's head line) -> marks that
  run done; silent runs can be marked too. Done runs stay in place in dimmer text; **Hide done**
  (next to "Show silent runs") leaves them out.
- **Done sync**: ticking a notification or a bot reply also ticks every follow-up under it
  (chained ones too); ticking the last open follow-up of a source ticks the source. Unticking
  never spreads: it changes only the row you untick.
- **Follow up** (the outlined button at the start of the row; rose while the row has an open
  follow-up) opens a panel under the row: a text field ("Your follow-up", prefilled with the
  default instruction "Look into the ticket and find its PRs for more context.", which you can
  edit or clear), the checkbox
  **Include Slack thread and images** (on by default) and two buttons. **Ask** (needs text) gets
  an answer from a small model in about a minute, shown on the Follow-ups tab. **Send to agent**
  runs the follow-up hook once with the Slack block and your text (empty text = the hook's
  default instruction: look into the ticket and find its PRs, read only, then report what is
  being asked) and starts a background agent session you can resume. The panel lists the last 3
  follow-ups of that row, each with its status and an "Open in Follow-ups" link. Rows with an
  open follow-up are listed first under "Follow up".
- Order of groups: Follow up, Asks you, Everything else, the "(no comment)" fold, Done (n).
- A bot reply has the same **Follow up** button and panel. There the reply text followed by the
  Slack blocks of the mentions that run was given is sent.
- **Follow-ups tab:** a thread's source link switches to the source's tab, scrolls to it and
  outlines it for 2 s. An agent thread shows the resume command, which holds the session id (with a Copy
  button) and, once the process has ended, each turn's final report. **Follow up** on a thread
  starts a follow-up of its newest turn (key `f:<id>`): it gets the earlier question and answer,
  and "Send to agent" resumes that thread's session.
- **Session links and auto threads:** a session the watcher started on its own (a `review:` /
  `omp <kind>: <id> (...) -> ... --resume <id>` line, or any `--resume <id>` in the text) shows
  on its notification and bot reply as a chip, e.g. `omp review 01a2374c`, and the id in the
  text is a link. Both open the session's thread on Follow-ups (`#followups/s:<id>`, a link you
  can bookmark; filters that would hide the thread are switched off). That thread has an AUTO
  chip, the kind (`omp review`, `omp fix`, `omp plan`, `omp resume`, `omp followup`, else
  `agent`), every notification and bot reply that names the session under "From", the targets
  (e.g. `acme/api#12`), the run count, the resume command and, once the process has ended, the
  final report. One session is one thread: your own follow-ups on it join it and resume that
  session. Its "dealt with" checkbox syncs like a follow-up's: ticking a source ticks its auto
  threads, ticking the last open one ticks the source.
- **Slack context** (checkbox on): for up to 5 threads of the source, the dashboard calls
  `conversations.replies` with `SLACK_USER_READ_TOKEN` (last 30 messages each, 12000 characters
  in total) and downloads up to 6 images (10 MB each, `files.slack.com` only, no redirects) into
  `~/.hermes/cache/slack-followup-files/<follow-up id>/`. Images need the `files:read` user
  scope; without it they are listed by name and link and the row says so. A failed thread read
  does not stop the follow-up: the row shows "thread unavailable: <reason>".
- The refresh (30 s; 3 s while a follow-up is running) keeps open panels and typed text, on all
  tabs.

The state lives in one JSON file, `SLACK_DASHBOARD_TRIAGE` (default
`~/.hermes/scripts/.slack-dashboard-triage.json`, mode 600, written to a temp file and renamed).
A missing or corrupt file counts as empty. A notification is keyed by its permalink (or a hash of
channel, sender, time and text when it has none), a bot reply by `run:<session id>`, a follow-up
by `f:<id>`. A follow-up holds up to 4000 characters of your text and 20000 of the answer; the
newest 300 follow-ups are kept (older ones go with their image folder), and entries and
follow-ups with no activity inside the retention window are dropped on the next save (and by
every retention run). Follow-up runs stored by 2.10 / 2.11 are
shown as agent follow-ups. Nothing is sent to Slack: "dealt with" is your own mark, it does not
mark anything read.

Ask command, first match wins: `SLACK_DASHBOARD_ASK_CMD` (your own command, split like a shell
command line, run without a shell; prompt on stdin, answer on stdout, 180 s), else `claude -p
--model haiku --allowedTools Read` when `claude` is on PATH, else Ask is disabled and the panel
says what to set. The prompt holds the source block, the gathered thread, the image file paths
and your question.

Follow-up hook, first match wins (process env, then `~/.hermes/.env`):

1. `SLACK_DASHBOARD_FOLLOWUP_CMD`: your own command, split like a shell command line and run
   without a shell.
2. `SLACK_REVIEW_AGENT` set: `review_spawn.py --followup` (see "Background review agent").
3. Neither: "Send to agent" is disabled; the panel says which variables to set.

Hook contract: the dashboard writes one JSON object to the command's stdin, `{key, permalink,
channel, sender, at, block, note, session, context, mode}` (`block` = the raw digest block;
`note` = your text; `session` = the session of the follow-up being followed up, else null;
`context` = the gathered Slack thread text and image file paths, `""` when the checkbox is off;
`mode` = `agent`), and waits up to 90 s.
For a bot reply the same fields are sent: `key` = `run:<session id>`, `permalink` = the first
permalink among the run's mentions (else `""`), `channel` = `bot reply`, `sender` = the cron job
name, `at` = the run's start time (ISO-8601), `block` = `Bot reply (<start time>):`, the reply,
then `Mentions given to this run:` and the raw digest blocks (or `(none)`).
The last non-empty stdout line must be one JSON object: `{"ok": true, "session": <id or null>,
"resume": <command or null>, "log": <path or null>, "pid": <process id or null>, "message":
"started <id>"}` or `{"ok": false, "message": "..."}`. Exit 0 for handled errors. Other output
or a non-zero exit is recorded as a failed follow-up with the end of stderr/stdout as its
message. `pid` tells the dashboard when the session has ended; it then reads the final report
(the last assistant message) from `log` when that is an omp `--mode json` log.

Sessions hook (status of the sessions named in notifications and bot replies), read-only:
`SLACK_DASHBOARD_SESSIONS_CMD` (process env, then `~/.hermes/.env`; your own command, split like
a shell command line, run without a shell and without stdin, 20 s), else `review_spawn.py
--sessions --json`. It runs only when some text names a session, at most once in 25 s. Stdout
must be one JSON object:

```json
{"sessions": [{"session": "01a2374c-1111-4222-8333-444455556666", "kind": "review",
  "targets": ["acme/api#12"], "agent": "omp", "first_run": "2026-12-03T08:01:00+07:00",
  "last_run": "2026-12-03T08:20:00+07:00", "runs": 2, "running": false, "pid": null,
  "log": "/abs/path/run.jsonl", "resume": "cd ~/code && omp --resume 01a2374c-..."}]}
```

Every field but `session` may be missing or null. `running` gives the status chip (`running` /
`idle`); the final report is read from `log` (absolute path, an omp `--mode json` log) once the
session is not running. The kind in the Slack text wins; the hook's `kind` is used when the
text only has a resume command. A session the hook does not list has status `unknown`. When the
hook fails (non-zero exit, no JSON, no answer in 20 s) the threads are built from the text alone
and the tab says `sessions hook failed: <reason>`.

API: `POST /api/triage` `{key, done?}` and `POST /api/followup` `{key, question, mode: "ask" |
"agent", thread: true | false}` (answers at once with the new follow-up, status `running`);
both accept only keys of notifications the bot was given inside the retention window (90 days
when retention is off), `run:<session
id>` keys of an existing bot reply, `f:<id>` keys of a follow-up and `s:<session id>` keys of
an auto thread (triage: `done` only; followup: resumes that session). `GET /api/followups`
gives `{items, open}` (and `note` when the sessions hook failed); each item has `id`, `kind`
(`followup` or `auto`), `source_key`, `source_label`, `at`, `mode`, `question`, `context`,
`status` (`running`, `answered`, `started`, `failed`), `answer`, `message`, `session`,
`resume`, `log`, `pid`, `done`, `running`. An auto item has `id` = `s:<session id>`, `mode` =
`auto`, `auto_kind`, `targets`, `sources` (the keys of every row that names the session) with
`source_labels`, `agent`, `runs`, `status` (`running`, `idle`, `unknown`), `running`, `resume`
and `answer` (the final report). `GET /api/mentions` items carry `key`, `triage`, `block` and
`sessions` (`[{id, kind}]`); `GET /api/replies` items and their mentions carry `key`, `triage`
and `sessions`, and the answer has `open` (the non-silent runs in `hours` that are not done,
whatever `q` says); `GET /api/activity` takes `limit` and `hours` and answers `total` (every run
on record) and `errors` (runs that ended in an error within `hours`; ever, without it);
`GET /api/reviews` answers `running` (rows with STATUS `running`) and `setup` (no session is
recorded); `GET /api/status` carries `followup_agent`, `ask_agent` and `retention`. `hours`
on `/api/mentions` and `/api/replies` is above 0 and at most 2160; the page sends 24, 72, 168 or
336, and nothing older than the retention window comes back whatever `hours` says.

Every request must carry a loopback `Host` header (DNS-rebinding guard); every POST also needs
the page's per-process CSRF token and a same-origin `Origin`. A request to `/api/` that a browser
marks as coming from another site (`Sec-Fetch-Site`) is refused; requests without that header,
such as curl, are not. There is no login: any program on the machine can use the page, also one
that runs under another user account. Remote requests never reach the dashboard directly; they
pass the gate in the next section first.

Env: `HERMES_HOME` (default `~/.hermes`), `HERMES_BIN` (default `hermes` on PATH, else
`~/.local/bin/hermes`), `SLACK_DASHBOARD_TRIAGE`, `SLACK_DASHBOARD_FOLLOWUP_CMD`,
`SLACK_DASHBOARD_ASK_CMD`, `SLACK_DASHBOARD_SESSIONS_CMD` and `SLACK_DASHBOARD_RETENTION_DAYS`
(above).

## Remote access from a phone

`dashboard_ctl.py remote start` shares the dashboard with your own phone over
[Tailscale Serve](https://tailscale.com/kb/1312/serve). The page gets an
`https://<mac>.<tailnet>.ts.net` address that works only on devices signed in to your tailnet.
There is no public URL, and Funnel is never used. Tried with Tailscale 1.106.7 on macOS and an
iPhone (2026-12-27, port 10443).

```
phone (Tailscale app) -> WireGuard -> tailscale serve on the Mac (HTTPS)
    -> dashboard_remote.py (the gate, own loopback port) -> dashboard.py (127.0.0.1:8090)
```

### One-time setup

On the Mac:

1. Install Tailscale (https://tailscale.com/download or the Mac App Store) and sign in.
2. In the Tailscale admin console, DNS page: turn on MagicDNS and HTTPS Certificates.
   Certificates put the Mac's name and your tailnet's name in a public log
   ([Tailscale docs](https://tailscale.com/kb/1153/enabling-https)). If the Mac's name says too
   much, rename it in Tailscale first.
3. The first `remote start` may end with an error that shows a link from Tailscale to allow
   Serve for the tailnet. Open the link once, then run the command again.

On the phone:

1. Install the Tailscale app and sign in with the same account as the Mac.
2. Switch Tailscale on. It must be on whenever you open the page.
3. Bookmark the page or add it to the Home Screen; its icon is a light @ on indigo. If an older
   bookmark keeps the letter "S", delete it and add it again.

### Quick commands

```bash
CTL=~/.hermes/skills/slack/slack-mention-watch/scripts/dashboard_ctl.py
python3 $CTL remote start     # starts the dashboard if needed, prints the URL and the mode
python3 $CTL remote status    # URL, since when, mode; exit 3 when off
python3 $CTL remote stop      # stops sharing; the dashboard on the Mac keeps running
```

From Slack, with the quick commands of "Quick command `/pings`" in place:
`/hermes /dashboard-remote` and `/hermes /dashboard-remote-stop`.

Without `--port`, `remote start` shares the dashboard that is already running, else it starts one
on 8090. When sharing is already on it checks the dashboard and starts it again if it crashed.

Remote access stays on until you stop it or the Mac restarts. It also ends by itself when
Tailscale no longer has the share (see "How it is protected").
`SLACK_DASHBOARD_REMOTE_HOURS=8` ends it 8 hours after the start. Time asleep counts: if the
8 hours pass while the Mac sleeps, sharing ends when it wakes.

`remote start`, `remote stop` and `stop` run one at a time. A command that has waited 10 s for
another one says so and does nothing; run it again.

Two modes:

- view + Done (default): read every tab, tick "Done", "Fetch live from Slack" and "What's
  waiting?". Follow-up panels, the `f` key and Pause / Resume are hidden, and the gate refuses
  those requests.
- full (`SLACK_DASHBOARD_REMOTE_ACTIONS=1` in `~/.hermes/.env`, then `remote stop` and
  `remote start`): also "Ask", "Send to agent" and Pause / Resume. A lost unlocked phone could
  then start agents on the Mac, so leave it off unless you need it.

The page shows a "Remote" chip in both modes. If the Mac cannot be reached it shows one message
with "Try again"; what was already loaded stays readable.

### How it is protected

- Tailnet only: Tailscale carries the traffic over WireGuard and ends TLS on the Mac. No third
  party sees the page.
- The gate refuses every request unless all of these hold: the `Host` is exactly this Mac's
  ts.net name, there is no `Tailscale-Funnel-Request` header, and there is exactly one
  `Tailscale-User-Login` header equal to the Mac's own Tailscale login. Tailscale sets that
  header itself and removes copies sent by a client. Other people and tagged or shared devices
  in the tailnet are refused. Every untagged device signed in with your login gets in, not only
  your phone. `SLACK_DASHBOARD_REMOTE_USERS` adds more exact logins.
- Every POST needs `Origin: https://<that host>` and the dashboard's CSRF token, so a web page
  open on the phone cannot press buttons for you. Requests to `/api/` that the browser marks as
  coming from another site are refused too, so such a page cannot start processes on the Mac. A
  link to the page itself, for example in Slack, still opens.
- Only a fixed list of routes is forwarded, matched on the raw path. Request headers are built
  from scratch, bodies are capped at 64 KiB, and `Transfer-Encoding` is refused.
- Funnel: the gate does not start when Funnel is on for its port. It checks again every 60 s and
  stops if Funnel appears, or if 3 checks in a row fail or no longer show its own share.
- It never runs `tailscale serve reset` or `tailscale funnel`, and leaves serve config it did
  not create alone. If Tailscale or another program already uses the HTTPS port it refuses and
  names `SLACK_DASHBOARD_REMOTE_PORT`.
- `tailscale serve` runs in the foreground as a child of the gate, and the gate ends it when it
  stops. A gate that is killed hard (SIGKILL) cannot do that. The address then stays and leads to
  a closed port on the Mac, which another program could open, so run `remote stop`.
- `remote stop` ends every `tailscale serve` process of the gate, also when the gate was killed or
  `tailscale` is a wrapper script. It says "stopped" only when none is left. If it cannot end one,
  it names the process and exits 1.
- Audit log `~/.hermes/logs/slack-dashboard-remote.log` (600): start, stop and why, refused
  requests (reason and route, at most 20 lines a minute). No Slack text, CSRF tokens or logins.
- Not covered: other programs on the Mac, also those of other user accounts (they can already use
  port 8090), and an unlocked phone in someone else's hands. Use the phone's screen lock.

### Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `ERROR: Tailscale is not installed on this Mac` | No `tailscale` CLI on PATH and no Tailscale app | Install Tailscale and sign in, or set `SLACK_DASHBOARD_TAILSCALE_BIN` to the CLI path. |
| `ERROR: Tailscale is stopped` / `signed out` | Tailscale is off on the Mac | Open the Tailscale app, connect or sign in, run `remote start` again. |
| `ERROR: HTTPS certificates are off` / `no Tailscale DNS name` | MagicDNS or HTTPS Certificates is off for the tailnet | Turn both on in the admin console, DNS page. |
| `ERROR: This Mac is a tagged Tailscale device` | Tagged devices send no user login, so the gate could not tell who asks | Remove the tags from the Mac in the admin console. |
| `ERROR: Tailscale already serves something on HTTPS port 443` | Another `tailscale serve` uses the port; it is left as it is | Set `SLACK_DASHBOARD_REMOTE_PORT` to the free port the message names; the URL then ends in that port. |
| `ERROR: Another program on this Mac already uses port 443` | A program such as a local web server listens on the port, so requests could reach it and not the dashboard | See which one with `lsof -nP -iTCP:443 -sTCP:LISTEN` (with `sudo` if it shows nothing). Set `SLACK_DASHBOARD_REMOTE_PORT` to the free port the message names, or stop that program. |
| `ERROR: Tailscale Funnel (public internet) is on` | Funnel is on for the port | Turn Funnel off yourself, or use another `SLACK_DASHBOARD_REMOTE_PORT`. |
| Phone: the page does not load, or "Cannot reach the Mac" | The Mac sleeps, or Tailscale is off on the phone | Wake the Mac; switch Tailscale on in the phone app; tap "Try again". |
| Phone: the address is not found although Tailscale is installed | Another VPN is active on the phone. A phone runs one VPN at a time, so the other one switched Tailscale off | Disconnect the other VPN and switch Tailscale on. |
| It worked, then stopped after a while | The Mac went to sleep. On power the gate keeps it awake (`caffeinate -s`); a closed lid or battery power still sleeps | Keep the Mac on power with the lid open, or wake it. Sharing resumes when it wakes if the gate is still running; otherwise run `remote start` again. |
| Phone: `forbidden` (403) | The phone is signed in to Tailscale as someone else, the device is tagged or shared, or the address was typed with another host name | Sign in on the phone with the Mac's Tailscale account; open the exact URL `remote start` printed. |
| "Follow-ups and pause / resume are off for remote access" | View + Done mode | Use the Mac, or set `SLACK_DASHBOARD_REMOTE_ACTIONS=1` and restart remote access. |
| `remote status` says a tailscale serve child was left behind | The gate was killed hard | `remote stop`. |
| `ERROR: could not end pid ...` | The process is not yours to end, for example because `tailscale` is a script that uses `sudo` | End it as the message says, then run `remote stop` again. |
| `ERROR: another ... is still working after 10 s` | Two commands at the same time | Wait a few seconds and run it again. |
| `ERROR: tailscale serve did not show the dashboard mapping in time` | On first use Tailscale waits until you allow Serve | Open the link in the message, then run `remote start` again. Without a link, look at `tailscale serve status`. |
| Remote access is off although nobody stopped it | The last line of the audit log names the reason: `expired` (the hours limit), `mapping-gone` (Tailscale no longer has the share), `funnel`, `check-failed` or `serve-exited` | Check that Tailscale is connected on the Mac, then run `remote start` again. For `funnel`, turn Funnel off first. |

Settings are in "Config" (`SLACK_DASHBOARD_REMOTE_*`, `SLACK_DASHBOARD_TAILSCALE_BIN`).

## Write guarantee

Reads go through `api()`: HTTP GET only, and `ValueError` for any method outside `READ_METHODS`
(`auth.test`, `search.messages`, `conversations.list`, `conversations.history`,
`conversations.info`, `conversations.replies`, `users.info`, `chat.getPermalink`). The single write
goes through `api_write()`: POST, and `ValueError` for any method outside
`WRITE_METHODS` = `{reactions.add}`, only when auto-react is enabled. It never posts, marks read,
joins or replies. Covered by `tests/test_watch_mentions.py` in the source repo.

Opt-in Jev shadow mode adds one non-Slack request per new mention: a POST of the mention and
thread text to `api.typesafe.ai`. It writes nothing to Slack and changes no output.

`review_spawn.py` makes no Slack calls; its own network use is `gh pr view` / `gh api user`, the
optional Jira GET and the optional Jev POST. Every agent (omp, claude, custom) runs with `PATH`
starting with a guard dir (`SLACK_REVIEW_GUARD_DIR`) whose `git` and `gh` wrappers call
`scripts/review_guard.py`. It runs the real program only for the commands below, and each command
only with the options on its list. Anything else is refused: other commands, aliases, extensions,
unknown, shortened and combined options.

- git: status, diff, log, show, blame, grep, rev-parse, merge-base, ls-files, ls-tree, cat-file,
  `branch` (listing only), `remote` (`-v`, `get-url`) and fetch. Before the command only
  `-C <dir>`, `--no-pager` and the `-c log.showsignature=false` of `go build`; no other `-c`, no
  `--config-env`.
- `git fetch` takes the name of a remote of the clone and refs without a destination:
  `git fetch origin pull/<n>/head`, then read `FETCH_HEAD`. No URL, no `<src>:<dst>`, no tags.
- gh: pr view/diff/checks/list/status, issue view/list/status, repo view, run view/list, search
  prs/issues, and `gh api` for one GET of a REST path (no field, input or host option, no
  GraphQL). No `--web`.

git also runs without the commands that a repository's own config or attributes can name (hooks,
pager, fsmonitor, external diff, textconv, filters, gpg) and only over https and ssh. An ssh
command or credential helper is taken from your own config (`~/.gitconfig`), not from the
repository's: move `core.sshCommand` there if a clone needs one. git and gh get a short list of
environment variables, with `HOME` and `PATH` as they were at the launch. The guard needs git 2.26
or newer.

The child also gets `GIT_TERMINAL_PROMPT=0` and `PI_BASH_NO_LOGIN=1` (omp's login shell would
otherwise let macOS `path_helper` put `/usr/bin` ahead of the guard). If the wrappers cannot be
written nothing is started (`review: failed (cannot write the git/gh guard: ...)`). `claude` is
also held to the read-only tool allowlist above. That list only looks at how a command starts, so
it relies on the guard for the options.

The guard checks arguments; it is not a sandbox. A program called by its full path
(`/usr/bin/git`), a changed `PATH` and everything else the agent's shell can do go around it, and
agents may write scratch files such as `/tmp`. The real protection is the token: log gh in with a
read-only GitHub token for the user that runs the reviews, so that GitHub itself refuses writes.
`SLACK_REVIEW_GUARD=0` removes the wrappers (not recommended); the options they refuse are then
open to `claude` too. Covered by `tests/test_review_spawn.py`.

`dashboard.py` never writes to Slack. Its own Slack calls are read-only and happen only when you
send a follow-up with "Include Slack thread and images" ticked: `conversations.replies` and
image downloads from `files.slack.com` with the user token (redirects refused, so the token goes
nowhere else). "Fetch live from Slack" runs the read-only `watch_mentions.py --recent`, and
"What's waiting?" the read-only `watch_mentions.py --since <paused at> --dms` (argv list, no
shell, 120 s, same CSRF and loopback checks as every POST). The watcher's state file is only
read. Dismissing the away line writes one "dealt with" mark to the triage file. It opens
`state.db` and `executions.db` read-only
(`file:<path>?mode=ro`) and never edits `jobs.json`. Its writes are `hermes cron
pause|resume|create|remove` (argv lists, no shell), only for a watched job or that job's
scheduled-resume helper, the helper script `~/.hermes/scripts/slack_dashboard_resume_<id>.sh`,
the triage file (`SLACK_DASHBOARD_TRIAGE`, mode 600, atomic rename, never through a symlink),
downloaded images under `~/.hermes/cache/slack-followup-files/` (deleted with their follow-up)
and the retention prune: `hermes sessions prune --older-than <N>d --source cron --title "<job
name> · " --yes` (argv list, no shell, 120 s), only for watched job names, never without
`--title`, only sessions older than `SLACK_DASHBOARD_RETENTION_DAYS`, never when it is `0`.
`dashboard_remote.py` makes no Slack calls and reads no Slack data itself: it forwards allowed
requests to the dashboard. The programs it runs, as argv lists without a shell: `tailscale
status --json`, `tailscale serve status --json`, one foreground `tailscale serve
--https=<port> http://127.0.0.1:<gate port>` and, on macOS, `caffeinate -s -w <gate pid>`. It
never runs `tailscale serve reset` or `tailscale funnel`. Its files: the state file
`~/.hermes/scripts/.slack-dashboard-remote.json` and the audit log
`~/.hermes/logs/slack-dashboard-remote.log`. `dashboard_ctl.py` adds an empty lock file next to
the state file and `~/.hermes/logs/slack-dashboard-remote.out`, the gate's own output since its
last start. All four are 600 and hold no Slack text, CSRF token or login.
Covered by `tests/test_dashboard_remote.py` and `tests/test_dashboard_ctl.py`.
A follow-up starts one process: the Ask command (180 s timeout) or the follow-up hook (90 s
timeout), as an argv list without a shell, only on that click, only for a notification the bot
was given, one of its replies or an earlier follow-up, and never two agent starts at once for
the same one. Ask sends the Slack block, the thread text and the images to the model behind the
Ask command. With the bundled hook (`review_spawn.py --followup`) the agent runs under the same
git/gh guard and read-only rules as a review session; a hook set through
`SLACK_DASHBOARD_FOLLOWUP_CMD` does whatever that command does.
The sessions hook (20 s timeout, argv list, no shell, no stdin) runs on a page refresh, only
when a notification or a bot reply names a session; the bundled one (`review_spawn.py --sessions
--json`) only reads the review state file, and the dashboard only reads the `log` it names.
Covered by `tests/test_dashboard.py`.

## Config

Settings come from the process env, then `~/.hermes/.env` directly.

| Variable | Default |
| --- | --- |
| `SLACK_USER_READ_TOKEN` | unset -> history mode |
| `SLACK_USER_REACT_TOKEN` | `SLACK_USER_READ_TOKEN`; the token `reactions.add` is sent with |
| `SLACK_MENTION_REACT` | unset -> no reactions; `1`/`true`/`yes` = same as `--react` |
| `SLACK_MENTION_REACT_DELAY_SECS` | `60`; a reaction waits until the mention is this old (`0` = send at once) |
| `SLACK_MENTION_USER_ID` | owner of `SLACK_USER_READ_TOKEN` (`auth.test`), else first id in `SLACK_ALLOWED_USERS` |
| `SLACK_MENTION_LOOKBACK_MINS` | `60` (first background run only) |
| `SLACK_MENTION_IGNORE_USERS` | empty; comma list of extra author ids to drop (bot user always dropped) |
| `SLACK_MENTION_CATCHUP_MINS` | `240`; a tick this many minutes after the last one is a catch-up tick (`0` = off) |
| `SLACK_MENTION_DMS` | `catchup`; unanswered direct messages on catch-up ticks only, `always` = every tick, `off` = never (search mode only) |
| `SLACK_HOME_CHANNEL` | alert channel; matches in it are dropped |
| `SLACK_MENTION_STATE_FILE` | `~/.hermes/scripts/.slack-mention-watch.json` (chmod 600) |
| `HERMES_DOTENV` | `~/.hermes/.env` |
| `SLACK_MENTION_JEV_SHADOW` | unset -> off; `1`/`true`/`yes` + `TYPESAFE_API_KEY` = Jev shadow log |
| `SLACK_MENTION_JEV_LOG` | `~/.hermes/scripts/.slack-mention-jev.jsonl` (chmod 600) |
| `TYPESAFE_API_KEY` | unset -> Jev shadow off |
| `SLACK_DASHBOARD_TRIAGE` | `~/.hermes/scripts/.slack-dashboard-triage.json` (chmod 600); dashboard "dealt with" / follow-up state |
| `SLACK_DASHBOARD_FOLLOWUP_CMD` | unset -> `review_spawn.py --followup` if `SLACK_REVIEW_AGENT` is set, else "Send to agent" is disabled |
| `SLACK_DASHBOARD_ASK_CMD` | unset -> `claude -p --model haiku --allowedTools Read` if `claude` is on PATH, else "Ask" is disabled |
| `SLACK_DASHBOARD_SESSIONS_CMD` | unset -> `review_spawn.py --sessions --json`; status of the sessions named in notifications and bot replies |
| `SLACK_DASHBOARD_RETENTION_DAYS` | `14`; days of notifications, bot replies and follow-ups the dashboard shows and keeps (older cron sessions of watched jobs are pruned through `hermes sessions prune`); `0` = off |
| `SLACK_DASHBOARD_REMOTE_ACTIONS` | unset -> remote access is view + Done; `1` = also follow-ups and Pause / Resume |
| `SLACK_DASHBOARD_REMOTE_USERS` | empty; more Tailscale logins allowed to use remote access, comma separated, exact addresses, no wildcards (the Mac's own login is always allowed) |
| `SLACK_DASHBOARD_REMOTE_PORT` | `443`; HTTPS port of the share; any other port shows in the URL |
| `SLACK_DASHBOARD_REMOTE_HOURS` | unset -> remote access runs until stopped; a number = hours after which it stops by itself, time asleep included |
| `SLACK_DASHBOARD_TAILSCALE_BIN` | `tailscale` on PATH, else `/Applications/Tailscale.app/Contents/MacOS/Tailscale` |

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `ERROR: search.messages: not_allowed_token_type` | An `xoxb-` bot token was pasted as `SLACK_USER_READ_TOKEN` | Use the `xoxp-` **User** OAuth Token. |
| `ERROR: ...: missing_scope` | `search:read` not granted | Add the user scope, reinstall. |
| Stderr `react failed on C...:...: reactions.add: missing_scope` | `reactions:write` user scope not granted (or the token predates it) | Add the scope, reinstall, re-check with `--check`; mentions themselves are unaffected. |
| `ERROR: ...: invalid_auth` / `token_revoked` | Token wrong or app reinstalled | Copy the current token into `~/.hermes/.env`. |
| `--check` says `member channels: 0` | History mode, bot invited nowhere | Add the user token, or `/invite` your bot. |
| Same mention re-alerts every tick / alert quotes its own alert | Self-alert loop: search sees the bot's alert DM as a new mention | Set `SLACK_HOME_CHANNEL` and `SLACK_BOT_TOKEN` in `~/.hermes/.env`; add other relaying ids to `SLACK_MENTION_IGNORE_USERS`. |
| `notify/heartbeat only apply to background commands`, then `identical_call_streak_halt` | The model passes background-only args on a foreground call and retries it | Use `/pings`, or a different model. |
| Names show as `U...` | `users.info` failed: no `SLACK_BOT_TOKEN` or no `users:read` | Check the bot token in `~/.hermes/.env`. |
| `$SLACK_BOT_TOKEN` empty in the terminal | Hermes strips gateway `SLACK_*` vars from subprocesses | Nothing; the script reads `~/.hermes/.env` itself. |
| Only one of several close pings got an emoji | Not a queue/timing bug (every new mention of a tick is processed oldest first); the others were skipped -- check their `Reacted:` line (`none (already reacted/replied)` = you had already handled it) | Expected; every ping now gets `:eyes:`, `:raised_hands:` or `:memo:` unless already handled. Run `classify()` on the text to check the emoji. |
| Mention in a thread never alerts | History mode skips thread replies | Use the user token. |
| Stderr `rate limited` / `network error` | 429 after one retry, or offline | Tick skipped, state not advanced; next tick catches up. |
| A review continued the user's own latest omp session | omp `autoResume` on: `omp -p` resumes the last session in that directory | `review_spawn.py` passes `--config <SLACK_REVIEW_DIR>/omp-noresume.yml` (`autoResume: false`) and rewrites it on every spawn; check the dir is writable and the omp version honours `--config`. |
| Claude review log shows permission denials | Headless claude only runs the allowlisted read-only tools (no `gh api`); `--permission-mode default` denies the rest | Expected for writes and other commands; the brief only needs `gh pr view/diff/checks` and git reads. |
| `slack-review guard: 'git ...' is blocked` / `'gh ...' is blocked` in a review log | The command or one of its options is not on the guard's read-only list; the brackets say which (see "Write guarantee") | Expected for writes; reviews are read-only. `its config cannot be read`: update git to 2.26 or newer, or check the clone with `git config --list`. |
| `git fetch` in a review log fails with `Permission denied (publickey)`, but works in your terminal | The clone's own config sets `core.sshCommand`; the guard ignores it there | Set it in `~/.gitconfig` (`includeIf` works) or in `~/.ssh/config`. |
| `review: failed (session table not available: ...)` | Another run held the session table for 10 s, or its directory is not writable | Nothing was started for this mention. Start it with "Send to agent" in the dashboard, or ping again. |
| Merged/approved PRs still get reviewed, or `review: failed (cannot start omp: ...)` | Cron runs with a minimal PATH, so `gh` or the agent is not found (checks fail open), or gh is not logged in for the gateway user | Set `SLACK_REVIEW_GH` to the full gh path; put the agent on the gateway's PATH or in `~/.local/bin`; run `gh auth status` as the gateway user. |
| `review: failed (no session id within timeout ...)` | Agent slow to start (login prompt, update check) | Read the log path in the line; raise `SLACK_REVIEW_ID_TIMEOUT`. The agent is left running. |
| `[slack-review] error: ValueError: ...` on stderr, digest without `review:` lines | `SLACK_REVIEW_AGENT` not omp/claude/custom, or `SLACK_REVIEW_WORKDIR` / `SLACK_REVIEW_CMD` missing | Fix `~/.hermes/.env`. |
| A review was spawned for a ping that asks something else ("update the list", "check and assign") | Before 2.7 any PR link or ticket key in the block, thread included, started one | 2.7 gates on the Mention text (`review: skipped (not a review request)`); for a remaining false positive set `SLACK_REVIEW_JEV=1`. |
| The same PR is reviewed again from scratch | Before 2.7: 24 h all-or-nothing dedupe. Now: a new head commit resumes the same session; a new session only when none of the current agent owns the target (other agent, custom, pre-2.7 entry) | `review_spawn.py --sessions` shows each target's session, runs and REV. |
