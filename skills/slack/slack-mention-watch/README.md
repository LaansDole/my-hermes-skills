# slack-mention-watch

A [Hermes Agent](https://hermes-agent.nousresearch.com/) skill for the Slack gateway: ask "who
pinged me?" and get every Slack message that `@`-mentions you, or get a DM from your Hermes bot
for each new mention while you're away. Python stdlib only.

## Setup

1. Copy or symlink this folder to `~/.hermes/skills/slack/slack-mention-watch`.
2. https://api.slack.com/apps -> your Hermes bot's app -> OAuth & Permissions -> User Token
   Scopes -> add `search:read`.
3. Reinstall the app to the workspace, approving as yourself.
4. Put the `xoxp-` User OAuth Token in `~/.hermes/.env` as `SLACK_USER_READ_TOKEN=xoxp-...`.
   (Without it the script falls back to the bot token and only sees channels the bot was
   `/invite`d to.)
5. `python3 ~/.hermes/skills/slack/slack-mention-watch/scripts/watch_mentions.py --check` ->
   expect `mode: search`.

## Use

- Ask Hermes "any Slack pings today?" -- it runs `watch_mentions.py --recent 24`.
- After a break: `watch_mentions.py --since 2026-12-04 --dms` lists every mention since then
  plus the direct messages still waiting for an answer (read only, no state).
- `/pings`: a `quick_commands` exec entry in `~/.hermes/config.yaml` that runs the script without
  the LLM (snippet in `SKILL.md`).
- Away alerts: a `hermes cron create "every 5m" ... --no-agent --deliver slack` job; silent when
  nothing is new (wrapper + command in `SKILL.md`).
- Away catch-up: the first tick after a pause or a powered-off machine (4 h without a tick,
  `SLACK_MENTION_CATCHUP_MINS`) pages the search wider, adds unanswered direct messages
  (`SLACK_MENTION_DMS`), prints an `AWAY: <from> -> <to> (<duration>)` line and records the
  window; the dashboard names it in an "Away" line under the header (details in `SKILL.md`).
- Triage digest: instead of verbatim alerts, `watch_mentions.py --digest` feeds new mentions plus
  their threads (each line dated with weekday) to an LLM cron agent that sorts them into action
  plan / review / reply / no action; no LLM run when nothing is new. Thread context needs the user
  scopes `channels:history`, `groups:history`, `im:history`, `mpim:history` (wrapper, prompt,
  command, model/provider and tool-restriction notes in `SKILL.md`).
- Auto-react (opt-in): `--react` or `SLACK_MENTION_REACT=1` adds `:raised_hands:` to thanks, `:memo:`
  to a clear FYI (fyi, done, merged, lgtm, ...), and `:eyes:` to every other ping, as you, on each new mention of a tick, never sooner than 60 s
  after the mention was posted (`SLACK_MENTION_REACT_DELAY_SECS`). Needs the user scope
  `reactions:write`; skipped if you already reacted to or replied to it; `--dry-run` previews it
  (rules and setup in `SKILL.md`).
- Background review agent (opt-in): `scripts/review_spawn.py` wraps the digest; with
  `SLACK_REVIEW_AGENT=omp|claude|custom` each new mention that names a GitHub PR (optionally a
  ticket key) starts a detached, headless, read-only review session in `SLACK_REVIEW_WORKDIR`,
  and the digest item gets a `review: <id> (...) -> cd <workdir> && <agent> --resume <id>` line.
  Merged/closed/approved/already-reviewed PRs and thanks/FYI mentions are skipped; 24 h dedupe,
  max 3 spawns per tick; `--dry-run` previews. Off = digest unchanged (setup interview, config
  and skip rules in `SKILL.md`). `git` and `gh` go through a guard that runs only listed read-only
  commands with listed options. It is not a sandbox: a call of `/usr/bin/git` goes around it, so
  give the reviews a read-only GitHub token ("Write guarantee" in `SKILL.md`).
- Dashboard: `python3 ~/.hermes/skills/slack/slack-mention-watch/scripts/dashboard.py --open`
  serves a local page (`http://127.0.0.1:8090`) with the mentions the bot received, its replies,
  run activity and review sessions, plus Pause / Resume / "Pause until" for the cron job. Each
  notification and each bot reply has a "Follow up" button, a "Done" checkbox and a follow-up panel: "Ask" gets a
  quick answer from a small model, "Send to agent" hands it, the Slack thread and its images to a
  read-only coding-agent session; a Follow-ups tab lists them all. A session the watcher started
  itself (e.g. a PR review) shows as a chip on its notification and bot reply that opens its
  AUTO thread on Follow-ups, with status and final report from the sessions hook
  (`SLACK_DASHBOARD_SESSIONS_CMD`, default `review_spawn.py --sessions --json`). One time scope
  shared by the list tabs: 24h / 3d / 7d / 2w. Tab badges count what needs you (asks, replies and
  threads not done, errors, running reviews). `j` / `k` / `x` / `f` work the notification rows,
  "Mark all done" clears a group, and every tick has an "Undo". Nothing older than 14 days is shown or kept
  (`SLACK_DASHBOARD_RETENTION_DAYS`, `0` = off): the dashboard prunes the watched jobs' old cron
  sessions with `hermes sessions prune` and drops old follow-ups (controls and guarantees in
  `SKILL.md`).
- Dashboard in the background: ask Hermes "start the Slack dashboard" (CLI or Slack) and it runs
  `scripts/dashboard_ctl.py start`, which starts the page detached, waits until it is up and
  replies with the URL; `status` / `stop` likewise. Optional `/dashboard` and `/dashboard-stop`
  quick commands (`/hermes /dashboard` on Slack) skip the LLM (snippet in `SKILL.md`).
- Dashboard on a phone: `scripts/dashboard_ctl.py remote start` shares the page over Tailscale
  Serve and prints an `https://<mac>.<tailnet>.ts.net` address that works only on devices signed
  in to your own tailnet (no public URL, no Funnel). A gate in front of the dashboard lets in
  only your own Tailscale login, on any device signed in with it. Default mode is view + Done;
  `SLACK_DASHBOARD_REMOTE_ACTIONS=1` also allows follow-ups and Pause / Resume. `remote status` /
  `remote stop`, or the `/dashboard-remote` quick command. Needs Tailscale on the Mac and the
  phone (setup in `SKILL.md`, "Remote access from a phone").

## System design

### Components

| Component | Where | Role |
| --- | --- | --- |
| `watch_mentions.py` | this skill, `scripts/` | Stdlib-only Slack client. Finds new mentions, dedupes, renders output; GET to an allowlisted read method, plus `reactions.add` when auto-react is on. |
| `review_spawn.py` | this skill, `scripts/` | Opt-in digest wrapper: runs `watch_mentions.py --digest --react`, starts a read-only review agent per new PR mention, annotates the digest. `--followup` is the dashboard's follow-up hook. No Slack calls. |
| `review_guard.py` | this skill, `scripts/` | The guard behind the `git` and `gh` wrappers of a review session: checks the command and every option against a read-only list, then becomes the real program or refuses. |
| `dashboard.py` | this skill, `scripts/` | Local page on `127.0.0.1:8090`: mentions, bot replies, follow-ups, run activity, review sessions; pauses and resumes the cron job through `hermes cron`; keeps "dealt with" marks and follow-ups in `~/.hermes/scripts/.slack-dashboard-triage.json` (600). Reads the Hermes databases read-only. Reads a Slack thread and its images only for a follow-up; never writes to Slack. |
| `dashboard_ctl.py` | this skill, `scripts/` | `start` / `status` / `stop` for `dashboard.py` as a detached background server that outlives its caller (agent, quick command). Idempotent; pid/port in `~/.hermes/scripts/.slack-dashboard.json`, log in `~/.hermes/logs/slack-dashboard.log`. `remote start` / `remote status` / `remote stop` do the same for the gate. |
| `dashboard_remote.py` | this skill, `scripts/` | The gate for phone access: listens on its own loopback port behind a foreground `tailscale serve` child, checks Host, Funnel and the Tailscale login on every request and `Origin` on every POST, refuses API calls from other sites, forwards a fixed list of routes to `dashboard.py`. State in `~/.hermes/scripts/.slack-dashboard-remote.json`, audit log in `~/.hermes/logs/slack-dashboard-remote.log` (both 600). No Slack calls. |
| Cron wrapper(s) | `~/.hermes/scripts/slack_mention_{watch,digest}_cron.py` | Real files (cron rejects symlinks) that `runpy` the skill script; the digest wrapper injects `--digest` because cron passes no args. |
| Hermes cron job | `~/.hermes/cron/jobs.json` | Runs the wrapper on a schedule (`every 5m`), optionally wakes an LLM, delivers to Slack. |
| State file | `~/.hermes/scripts/.slack-mention-watch.json` (600) | `last_ts` high-water mark + last 500 `channel:ts` keys. No message text. |
| Hermes gateway | launchd/systemd service | Owns the bot's Socket Mode connection; the scheduler that runs cron jobs lives inside it. |
| Slack app | api.slack.com/apps | One app, two tokens: `xoxp-` user token (read: search + history) and `xoxb-` bot token (names, delivery). |

### Data flow (digest mode)

```
 every 5 min (Hermes gateway scheduler)
        |
        v
 slack_mention_digest_cron.py --runpy--> watch_mentions.py --digest
        |
        |  1. config(): watched user = SLACK_MENTION_USER_ID
        |       > owner of SLACK_USER_READ_TOKEN (auth.test) > first SLACK_ALLOWED_USERS id
        |  2. search.messages "<@USER>" since last_ts - 10 min      (xoxp, search:read)
        |       (no user token -> conversations.history on channels the bot is in)
        |  3. drop: home DM channel, bot's own posts, SLACK_MENTION_IGNORE_USERS
        |  4. dedupe against state.seen
        |  5. per new mention: conversations.replies -> thread context (xoxp, *:history)
        |     users.info -> display names (xoxb, users:read); chat.getPermalink
        |     --react: classify(text) -> reactions.add (xoxp, reactions:write)
        |  6. save new last_ts + seen                              (state advances HERE,
        |                                                           before the LLM runs)
        v
 stdout
   nothing new / offline / rate-limited  -> {"wakeAgent": false}  -> no LLM, nothing sent
   new mentions -> "NEW MENTIONS: N ... now: <weekday date>" + dated threads
        |
        v
 LLM cron agent (pinned model/provider; toolsets = todo,no_mcp -> cannot message anyone)
   triage prompt -> ACTION PLAN | REVIEW | REPLY | NO ACTION
        |
        v
 Hermes delivers final reply -> SLACK_HOME_CHANNEL (your DM with the bot)  <- delivery write
```

Alert mode (`--no-agent`) is the same pipeline minus thread context and the LLM: stdout is posted verbatim,
empty stdout posts nothing. Run one mode or the other, never both -- they share the state file.

### Design decisions

- **Polling, not events.** The bot only receives events for channels it's in and for its own
  `@bot` mentions; a user's mentions everywhere are only reachable via `search.messages`, which
  needs a *user* token. Hence cron polling.
- **Script gate before the LLM.** The script decides whether there is anything to say; the model
  never fetches data or runs commands. Idle ticks cost zero tokens, and models that misuse tools
  can't break the pipeline.
- **Least-privilege everywhere.** Read scopes only unless you grant `reactions:write`, `api()`
  refuses non-allowlisted methods and `api_write()` accepts exactly one, and the agent's toolsets
  are pinned to `todo,no_mcp` (an empty list would mean the default toolset, including messaging
  as the bot). Delivery is done by the scheduler, not the model.
- **Rules, not an LLM, pick the emoji.** The digest agent stays toolless; classification runs in
  the same tick and is unit-tested.
- **Overlap + dedupe.** Each tick re-scans 10 minutes behind `last_ts` because search indexing lags;
  `seen` keys prevent duplicates.
- **Self-loop guard.** Alerts quote the mention, so search would find them again; the home channel
  and bot user are always filtered out.
- **Dated context.** Every line carries weekday + date and a `now:` header, so the model never
  infers days.
- **One item per thread, four buckets.** ACTION PLAN only for new, unstarted work; REVIEW for
  PRs/verification; REPLY for direct questions; NO ACTION for thanks/FYI/resolved.

### Failure modes

| Failure | Behaviour |
| --- | --- |
| Slack 429 / offline (`URLError`) | Tick skipped, state not advanced, `{"wakeAgent": false}`; next tick catches up. |
| Slack read timeout on wake from sleep (`TimeoutError`) | Not caught as a network error: script exits 1 and the agent is woken with the traceback. Next tick recovers. Known gap. |
| Thread fetch fails | Mention kept with `(thread context unavailable: <error>)`. |
| LLM provider error (403/5xx, exhausted key) | State already advanced at step 6, so those mentions are **not** retried. Recover with `--recent`, or rewind `last_ts`/remove keys from `seen` and `hermes cron run <id>`. Clear a stuck credential with `hermes auth reset <provider>`. |
| Machine asleep / logged out | Nothing runs (user services start only after login; disk encryption usually blocks auto-login); on wake the gateway reconnects Socket Mode and the first tick picks up everything since `last_ts`. |

## Privacy

Reads only: GET requests to an 8-method allowlist (search, history, thread, user/permalink
lookups). The one write is opt-in auto-react (`reactions.add`, POST, the only method `api_write()`
accepts); without `--react`/`SLACK_MENTION_REACT` nothing is written at all. It never posts, marks
read or joins channels. The cron alert itself is sent by Hermes to your own bot DM. State
(`~/.hermes/scripts/.slack-mention-watch.json`, mode 600) holds timestamps and message keys, no
message text.

Opt-in Jev shadow mode (`SLACK_MENTION_JEV_SHADOW=1` + `TYPESAFE_API_KEY`) is the only non-Slack
request the script itself makes: each new mention and its thread go to `api.typesafe.ai`, and a
local log (`~/.hermes/scripts/.slack-mention-jev.jsonl`, mode 600) **does** hold message text.
Off by default; changes no output or reaction.
