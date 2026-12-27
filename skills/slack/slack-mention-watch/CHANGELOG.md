# Changelog — slack-mention-watch

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Bump `version:` in SKILL.md and add a matching section; the release workflow publishes it.

## [2.21.2] - 2026-12-27

### Fixed
- `go build` failed in review sessions ("error obtaining VCS status"): the guard refused the
  `git -c log.showsignature=false log` that Go runs to stamp a binary. That one setting is now
  allowed; every other `-c` is still refused.

## [2.21.1] - 2026-12-27

### Security
- The git/gh guard of the review sessions checked the command but not its options. A session could
  still start another program, write a file, change a local branch or tag, or send a write to
  GitHub through `gh api`. Now every option must be on the list of its command and everything else
  is refused, including `-c`, `--config-env`, `--output`, `--upload-pack`, fetching into a local
  branch, and `gh api` with a field or any method but GET.
- A repository's own config or attributes could make a read-only git command start a program. The
  guard now switches those settings off, and takes the ssh command and credential helpers from
  your own config only.
- A call of `/usr/bin/git` by its full path still goes around the guard. The real protection is a
  read-only GitHub token (SKILL.md, "Write guarantee").
- Briefs and logs of review sessions hold Slack text and were readable by other users of the
  machine. New ones are readable by you only, and the default directory is closed to others.

### Fixed
- When a digest tick and a dashboard follow-up started agents at the same time, one of the two
  could be missing from the session table and the Reviews tab. Both are now recorded, and a
  session is never resumed twice at once.
- Threads of more than 200 messages: the digest and follow-up context now hold the latest replies.

### Changed
- The guard no longer runs `git` rev-list, ls-remote, describe, shortlog, for-each-ref, show-ref,
  range-diff, name-rev, help and `remote show`, nor `gh` repo list, repo clone, workflow, status,
  help and code search.
- The guard needs git 2.26 or newer. If a clone sets `core.sshCommand` in its own config, move it to
  `~/.gitconfig`.
- `review: failed (session table not available: ...)` is new: another run held the table for 10 s,
  and nothing was started.

## [2.21.0] - 2026-12-27

### Added
- The dashboard page has its own icon, a light @ on indigo. Safari on an iPhone shows it for a
  bookmark or a Home Screen icon in place of the letter "S", and browser tabs show a small version.
  To get it, run `dashboard_ctl.py stop`, then `remote start` (or `start`). If the old icon stays,
  delete the bookmark and add it again.
- `scripts/make_icons.py` draws both icon files (Python stdlib only).

### Changed
- The dashboard and the gate serve two more paths, `/apple-touch-icon.png` and `/favicon.ico`.
  The gate asks for your Tailscale login there too. The page's content policy now allows images
  from the dashboard itself, which browsers need for the icons, and from nowhere else.

## [2.20.1] - 2026-12-27

### Fixed
- `remote start` said "remote access on" when another program on the Mac, for example a local web
  server, already used the HTTPS port. Requests could then reach that program and fail. It now
  refuses, starts nothing, shows how to find the program and names a free port to use. A program
  that listens only on 127.0.0.1 is not in the way.
- The port suggested when Tailscale already serves something, or when Funnel is on, is now one
  that is free: 8443, then 10443. Before, it was always 8443.

### Changed
- SKILL.md says what remote access was tried on: Tailscale 1.106.7 on macOS and an iPhone,
  2026-12-27, port 10443.

## [2.20.0] - 2026-12-26

### Added
- Remote access from a phone over Tailscale Serve. `dashboard_ctl.py remote start` prints an
  `https://<mac>.<tailnet>.ts.net` address that opens the dashboard on devices signed in to
  your own tailnet; `remote status` and `remote stop` go with it. No public URL, no Funnel.
  Needs Tailscale on the Mac and the phone (setup and troubleshooting in SKILL.md, "Remote
  access from a phone").
- A gate in front of the dashboard for remote requests. It lets in only your own Tailscale
  login on this Mac's ts.net name, refuses anything that came through Funnel, forwards a fixed
  list of routes and stops if Funnel is turned on for its port or Tailscale drops its share. It
  never changes Tailscale serve config it did not create.
- `remote stop` says "stopped" only when no `tailscale serve` process of the gate is left, also
  behind a wrapper script or after the gate was killed. Otherwise it names the process and
  exits 1. `remote start`, `remote stop` and `stop` run one at a time.
- `remote start` uses the dashboard that is already running, on any port, and starts it again if
  it crashed.
- Two remote modes. View + Done (default): read every tab, tick "Done", fetch live. Full
  (`SLACK_DASHBOARD_REMOTE_ACTIONS=1`): also follow-ups and Pause / Resume. The page shows a
  "Remote" chip.
- Settings: `SLACK_DASHBOARD_REMOTE_ACTIONS`, `SLACK_DASHBOARD_REMOTE_USERS`,
  `SLACK_DASHBOARD_REMOTE_PORT`, `SLACK_DASHBOARD_REMOTE_HOURS` (time asleep counts),
  `SLACK_DASHBOARD_TAILSCALE_BIN`. None is required.
- Audit log `~/.hermes/logs/slack-dashboard-remote.log` (600): start, stop and refused
  requests, without Slack text, tokens or logins.
- Optional quick commands `dashboard-remote` and `dashboard-remote-stop`
  (`/hermes /dashboard-remote` on Slack).
- "Cannot reach" message with "Try again" when the page loses the dashboard (Mac asleep, or
  Tailscale off on the phone). Loaded content stays readable and the 30 s refresh no longer
  stacks errors.
- Phone layout: no sideways scroll at 360 px, 44 px touch targets, 16 px inputs, safe-area
  insets. The desktop page looks the same.

### Changed
- `dashboard_ctl.py stop` also stops remote access. `start` now ends with a pointer to
  `remote start`.
- While remote access is on, macOS does not idle-sleep on AC power (`caffeinate -s`). A closed
  lid still sleeps.
- The dashboard refuses requests to `/api/` that a browser marks as coming from another site, so
  a web page you have open cannot make it start processes. A link to the page still opens, and
  curl works as before.
- The dashboard no longer drops connections when many arrive at once.

## [2.19.0] - 2026-12-17

### Added
- Undo. Ticking "Done" (a row, a bot reply, a thread or a whole group) shows "Marked done. Undo"
  in a message line stuck to the bottom of the window; "Undo" unticks everything that tick
  changed, also when "Hide done" already took the row away. A message leaves after 10 s.
- Mark all done. Each Notifications group heading ("Asks you", "Everything else", "Follow up")
  has a quiet "Mark all done" button.
- Keyboard triage on Notifications: `j` / `k` move down / up the rows, `x` ticks "Done" on the
  focused row, `f` opens its follow-up panel, Escape closes the panel and returns to its button.
  A small line under the list names the keys.
- Resume commands in bot replies. A `cd <dir> && omp --resume <id>` (or `claude --resume <id>`)
  in a reply or a mention is shown in mono with a "Copy" button, as on Follow-ups.
- API: `away.retired` on `/api/status`; `open` on `/api/replies`; `total`, `errors` and an
  optional `hours` on `/api/activity`; `running` and `setup` on `/api/reviews`.

### Changed
- Tab badges count what needs you, not how many items the tab lists, and are absent at zero:
  asks not done (Notifications), replies not done (Bot replies), threads not done (Follow-ups),
  runs that ended in an error (Activity), all inside the time scope, and running sessions
  (Reviews). Each badge has a tooltip that says what it counts. The item count stays in the
  filter bar's tally.
- One time scope. 24h / 3d / 7d / 2w is shared by Notifications, Bot replies and Follow-ups:
  changing it on one tab changes all three, and it no longer shows as a filter chip. The saved
  per-tab scopes are migrated (the scope of the tab that was open is kept). "Away" stays a view
  of Notifications only.
- The away box is one line at the foot of the header: "Away Wed 03:45–08:37 · 2 not done · Show
  · Dismiss". It goes away once every notification of the catch-up is done, or 24 hours after
  the window ended (was: 7 days).
- One text column. Notification text starts at the same x on every row; the source pills sit
  under the sender's name. Rows stack at 900px or narrower (was 640px, with overlapping columns
  between 641 and 760px).
- The four-line clamp cuts at a line edge, shows a code block as one line ("Code block, 16
  lines") until expanded, and ends in an ellipsis only when it cuts mid-sentence.
- Bot replies show the digest's section names as small sentence-case labels ("Action plan")
  and fold the sections that only say "None." into one closing line. The model is named only
  where it differs from the run before (always in the head line's tooltip).
- Wording: "Done" / "not done" everywhere ("Marked done.", "2 not done"); "dealt with" is gone.
- Header: the job id moved to the job name's tooltip; "Pause until" sits next to its date field
  as one group; a duration in brackets no longer breaks across lines.
- Activity: the tally counts every run on record ("200 of 986", with "Show older"); the Status
  column is gone (a status the outcome does not imply is in Detail).
- Reviews without sessions says how to turn the review agent on (`SLACK_REVIEW_AGENT`).
- The follow-up panel says "Type a question to Ask." while Ask is off; disabled buttons have the
  not-allowed cursor.

### Fixed
- A source pill no longer repeats: a source "Jira OPS-12" and the same key in the text are one
  pill.
- Phone: the Open link, the "Done" label and the text buttons of the header are 36px high.
- Bot replies and Follow-ups: the body under a run's head line starts after the Follow up column,
  not at the notification text column, so there is no empty column on the left.

## [2.18.0] - 2026-12-17

### Added
- Kind chip. A mention block with a `Kind: <what>` line other than a direct message (e.g. `Kind:
  Jira review on your ticket`, written by a digest add-on) shows that text as a chip on its
  notification row, minus a leading `Jira` / `Linear` / `Slack`; a kind that says `review` counts
  as "Asks you".

### Changed
- Row controls swapped. "Follow up" is now a real outlined button at the start of every
  notification row, bot-reply head line and follow-up thread head line (in the follow tint while
  the row has an open follow-up). The checkbox moved to the end of the time line with a visible
  label, "14:19 · Open · [ ] Done", and its accessible name is "Done: <sender>, <time>" (was
  "Dealt with: ..."). On a phone the record stacks: sender and time, source and "Open · Done",
  the Follow up button, then the text.
- Default follow-up message. The follow-up field is prefilled with "Look into the ticket and
  find its PRs for more context." so "Send to agent" (and "Ask") work with one click; a draft
  you typed or cleared on purpose is kept. An empty question is listed as "Default instruction:
  look into the ticket and find its PRs for more context", and the hook's default instruction
  (`NOTE_DEFAULT` in `review_spawn.py`) is "Follow up on this notification: look into the ticket
  and find its PRs (GitHub, read only) for more context, then report what is being asked".
- New colour palette, "Indigo dusk", replacing the warm e-ink one: cool grey paper and slate
  graphite grounds, an indigo accent and primary button, and the role hues moved off the indigo:
  amber = needs you, rose = follow-ups and agents, green = running / done, red = error, cyan =
  Ask and DMs. Same tokens, type, layout and motion; every text pair is WCAG AA in both themes
  (lowest: 4.98 light, 4.71 dark). `DESIGN.md` has the tokens and the recomputed contrast, and a
  test checks the CSS against it.

## [2.17.1] - 2026-12-07

### Fixed
- Channel messages were listed as group DMs. Slack has no `is:mpim` search modifier (that query
  returned ordinary channel messages), so the second search is gone; a result of `is:dm` counts
  as a direct message only when its channel object is a DM (`is_im`) or a group DM (`is_mpim`
  or an `mpdm-` name). Every other result is discarded.

## [2.17.0] - 2026-12-07

### Added
- Away catch-up. The first tick at least `SLACK_MENTION_CATCHUP_MINS` (default 240, `0` = off)
  after the last one is a catch-up tick: the search pages 100 x 10 (1000 results) instead of
  50 x 5, a cut list says so on stderr (`catch-up truncated at <n> results; older pings: use
  --since`), the digest gets an `AWAY: <from> -> <to> (<duration>)` line under its header (the
  alert as its first line) when there is something new and may be 40000 characters long, and
  the window is recorded in the state file as `catchups: [{from, to, mentions, dms, keys}]`
  (the last 20; not on `--dry-run`).
- Unanswered direct messages. `SLACK_MENTION_DMS` = `catchup` (default: on catch-up ticks),
  `always` or `off`. Search mode only (`is:dm` / `is:mpim` through `search.messages`, no new
  API method). One block per conversation, `Kind: direct message (<k> unanswered)`, source
  `DM` or `Group DM`; bots, apps, ignored users, the home channel and conversations you
  answered are left out.
- `--since WHEN` (epoch seconds or `YYYY-MM-DD[THH:MM]`, local time): every mention since then,
  newest first, at most 200. `--dms` adds the unanswered direct messages to `--since` and
  `--recent`. Both are read only and never touch the state.
- `--check` prints `catch-up after: <mins> min` and `dms: <mode>`.
- Dashboard: a "While you were away" line under the header for 7 days after a catch-up (window,
  notifications, how many are not dealt with, "Show what I missed", "Dismiss"); an "Away" time
  scope on Notifications; "While away" and "Direct message" chips and a `Group DM` pill on
  rows; a "Catch-up" chip with the window on Bot replies runs and Activity rows; "Paused since
  <time> (<duration>)" and a click-only "What's waiting?" button on a paused job.
- Dashboard API: `away` in `GET /api/status`, `GET /api/mentions?away=1`,
  `POST /api/waiting?job=<id>` (runs `watch_mentions.py --since <paused at> --dms`); `away` on
  runs, mentions and activity items, `dm` on mentions. `--check` lists the watcher state file.

### Changed
- The state file keeps keys it does not know when it is rewritten.
- Activity table: the last column is "Detail" (the error, and the catch-up window).

## [2.16.0] - 2026-12-03

### Added
- Dashboard: retention. Nothing older than `SLACK_DASHBOARD_RETENTION_DAYS` (default 14, `0` =
  off) is shown or kept. At start (background thread) and every 6 hours it runs
  `hermes sessions prune --older-than <N>d --source cron --title "<job name> · " --yes` for each
  watched job (argv list, no shell, 120 s; never another job, never without `--title`), then
  drops follow-ups (with their image folders) and triage entries with no activity in the window.
  The result is logged and shown in `GET /api/status` as `retention: {days, last_run,
  sessions_deleted, followups_deleted, error}`; the status line says "Keeps 14 days" with the
  last run as its tooltip.

### Changed
- Dashboard: one time scope on Notifications, Bot replies and Follow-ups (auto threads
  included): 24h / 3d / 7d / 2w, default 24h on every tab. Today, 30 days and All are gone; a
  saved scope that no longer exists becomes the nearest one (Today -> 24h, 30 days / All -> 2w).
  Empty states name the span ("in the last 3 days").
- `/api/mentions`, `/api/replies` and `/api/followups` never return anything older than the
  retention window, whatever `hours` says.

### Removed
- The 60-day rule for done triage entries: the retention window replaces it (the 300-newest
  follow-up cap stays).

## [2.15.0] - 2026-12-03

### Added
- Dashboard: session links. A notification or bot reply that names an agent session (a
  `review:` / `omp <kind>: <id> (...) -> ... --resume <id>` line, or any `--resume <id>`) gets a
  chip such as `omp review 01a2374c`, and the id in its text becomes a link. Both open that
  session's thread on Follow-ups; `#followups/s:<id>` works as a bookmark.
- Dashboard: auto threads. Every session the watcher started on its own is a thread on
  Follow-ups with an AUTO chip, its kind, all the rows that name it, targets, run count, resume
  command, a running / idle / unknown status and the final report. Your follow-ups on it join
  the same thread and resume the session; "dealt with" syncs with its sources.
- Sessions hook: `SLACK_DASHBOARD_SESSIONS_CMD` (default `review_spawn.py --sessions --json`),
  read-only, 20 s, one JSON object `{"sessions": [...]}` on stdout. On failure the threads are
  built from the text alone and the tab says why.
- `review_spawn.py --sessions --json`: the session table as that JSON object. New state rows
  record the run log path, and follow-up sessions the kind `followup`.
- API: `sessions` on `/api/mentions` and `/api/replies` items; `kind` on every `/api/followups`
  item, and auto items (`mode: "auto"`, `auto_kind`, `targets`, `sources`, `running`);
  `/api/triage` and `/api/followup` accept `s:<session id>` keys.

## [2.14.0] - 2026-12-01

### Added
- Dashboard: a colour system. Each role (accent, ask, follow, ok, err, info) is an ink plus a
  soft tint, in light and dark, all WCAG AA on their grounds (`DESIGN.md` lists the values).
  States are tinted chips (Asks you, Error, running, answered, failed, ASK, AGENT, Sent, Missed),
  sources are pills (`#channel`, `DM`, `Jira KEY`, `Linear KEY`, `PR repo#N`, Bot reply), senders
  get an initials avatar with a stable colour, tab and group counts are pills. A running state
  has a pulsing dot (still under `prefers-reduced-motion`). Every colour comes with a word.
- Dashboard: filter bar. Search with a clear button and the "/" shortcut; a time-scope
  segmented control (Today / 24 h / 7 days / 30 days; Today / 7 days / All on Follow-ups);
  toggle chips: "Asks you only", "Has follow-up", "Running only", "Agent only" are new. Active
  filters show as removable chips with "Clear all"; a search with no result names the filters.
  The bar stays under the tabs while scrolling. On a narrow screen the toggles sit behind
  "Filters (n)".
- `/api/replies` takes `hours` (the Bot replies time scope).

### Changed
- Dashboard: the Window dropdown and the "Today only" checkbox are one time scope per tab.
  Bot replies now defaults to the last 30 days (was: all runs, paged); "Last hour" is gone.
- Dashboard: filters are remembered per tab (`smw-filters` version 2; a 2.13.1 value is
  migrated). "Reset filters" is now "Clear all" and clears the open tab only. The pre-2.13.1
  `smw-today` key is no longer read.
- Dashboard: "Ask" is a teal outline and "Send to agent" a violet filled button; the active tab
  underline, hover and pressed states use the accent tint.
- Dashboard: the "Showing 7 of 365 runs" line is a tally in the bar ("7 of 365").

## [2.13.1] - 2026-12-01

### Changed
- Dashboard: a done bot reply, notification or follow-up thread recedes as a whole (head, body,
  question, source link and status words in the secondary ink).
- Dashboard: a notification row has its time and actions on one line ("14:19 · Open · Follow
  up"). Dates are relative everywhere: "14:19" today, "Yesterday 14:19", else "Mon 30 Nov, 14:19";
  the full date is in the tooltip.
- Dashboard: mention text renders Slack links (`<url|label>`, `<url>`, bare https URLs), inline
  code and code fences, collapses runs of blank lines, and is cut to four lines with a "Show
  more" / "Show less" button. "Reacted: :eyes:" reads "Reacted: eyes". Bot replies render
  `<url|label>` links too.
- Dashboard: the "Asks you" marker sits on its own line above the text and is left out under the
  "Asks you" heading.
- Dashboard: every tab has the same filter bar on the band tint under the tabs: search, scope
  (Window, Today only), state toggles, then the tab's action on the right. The line under it says
  what is shown and what is applied: "Showing 7 of 365 runs · today only · done hidden".
- Dashboard: every filter and the active tab are remembered across reloads (localStorage
  `smw-filters`; the old `smw-today` value is carried over) and applied before the first fetch.
  "Reset filters" puts the defaults back.
- Dashboard: items are separated more clearly. Rows have more space around their rule, the head
  line of a bot-reply run or follow-up thread sits on a full-width band, and group headings have
  more space above and a stronger rule.
- Dashboard: a run's mentions line names the senders ("2 mentions: Bob, Eve") and has a
  drawn disclosure marker, like the "Done (n)" fold.
- Dashboard: follow-up threads read as a conversation: each turn of a longer thread starts with
  "14:22 · answered", the question is in the UI sans, the answer in the serif. The Slack context
  line shows once per thread when all turns share it. The separate "Session" line is gone when
  a resume command (which holds the id) exists. An empty question reads "Default instruction:
  work out what is being asked".
- Dashboard: "Updated 14:26" is now "Page refreshed 14:26".

### Fixed
- Dashboard: a long model name, sender or command could widen the page past the viewport.

## [2.13.0] - 2026-12-01

### Added
- Dashboard: a "Today only" checkbox on Notifications, Bot replies and Follow-ups (one switch for
  the three, remembered by the browser) shows what is from the local day.

### Changed
- Dashboard: "dealt with" is kept in step between follow-ups and their source. Ticking a
  notification or bot reply ticks every follow-up under it; ticking the last open follow-up of a
  source ticks the source. Unticking changes only that row. `POST /api/triage` answers with
  `changed`, the keys it flipped.

## [2.12.1] - 2026-12-01

### Changed
- Dashboard: the Follow-ups tab groups follow-ups into threads, one card per session (a follow-up
  of a follow-up joins its thread; Ask chains group too): one checkbox, session id and resume
  line per thread, the turns listed oldest first.

## [2.12.0] - 2026-12-01

### Added
- Dashboard: the follow-up panel has two actions. "Ask" gets an answer from a small model in
  about a minute (`SLACK_DASHBOARD_ASK_CMD`, default `claude -p --model haiku`); "Send to agent"
  starts or resumes a background read-only agent session.
- Dashboard: "Include Slack thread and images" (on by default) adds the source's Slack thread
  and its images to a follow-up. Images need the `files:read` user scope; without it they are
  listed by name and link.
- Dashboard: a "Follow-ups" tab with every Ask and agent session: status, answer or session id,
  resume command and final report, a link back to the source, a "dealt with" checkbox and a
  "Follow up" button to continue from a follow-up.
- `GET /api/followups`. Hook contract: stdin gains `context` and `mode`, the result may carry
  `pid`; `review_spawn.py --followup` puts the context into the brief and returns `pid` and
  `log`.

### Changed
- `POST /api/followup` takes `{key, question, mode, thread}` and answers at once; the result
  arrives through `GET /api/followups`.
- The follow-up note with Save / Clear and the "Start agent" / "Resume agent" buttons are gone.
  Agent runs stored by 2.10 / 2.11 show up on the Follow-ups tab.
- The dashboard now makes read-only Slack calls of its own (`conversations.replies`, image
  downloads), only for a follow-up with the thread checkbox ticked.

## [2.11.0] - 2026-12-01

### Added
- Dashboard, Bot replies tab: the mentions inside a run have the same "dealt with" checkbox and
  "Follow up" panel as on Notifications, and share their state with it.
- Dashboard, Bot replies tab: every bot reply (silent runs included) has its own "dealt with"
  checkbox and "Follow up" panel, stored under the key `run:<session id>`. "Start agent" on a
  reply sends the reply text and the Slack blocks of the mentions that run was given, through the
  same hook contract. A "Hide done" filter leaves out the replies you ticked.
- `GET /api/replies`: runs and their mentions carry `key` and `triage`. `POST /api/triage` and
  `POST /api/followup` accept `run:<session id>` keys.

## [2.10.0] - 2026-12-01

### Added
- Dashboard: a "dealt with" checkbox on every notification. Done notifications move into a
  folded "Done (n)" group and stay done across reloads and restarts.
- Dashboard: a "Follow up" panel per notification with a saved note. Flagged notifications are
  listed first. "Start agent" (when an agent is configured) hands the Slack block and the note to
  a headless read-only agent session and shows its session id and resume command; "Resume agent"
  continues that session with a new note.
- `review_spawn.py --followup`: the follow-up hook behind "Start agent" when `SLACK_REVIEW_AGENT`
  is set (omp, claude or custom; same guard and read-only rules as a review). Sessions it starts
  appear in `--sessions` and the Reviews tab.
- `SLACK_DASHBOARD_FOLLOWUP_CMD` to use your own follow-up command, and `SLACK_DASHBOARD_TRIAGE`
  for the path of the triage file (default `~/.hermes/scripts/.slack-dashboard-triage.json`,
  mode 600).
- `dashboard.py --check` also prints the triage file and the follow-up agent.

## [2.9.0] - 2026-11-25

### Added
- `scripts/dashboard_ctl.py start|status|stop`: runs the dashboard as a detached background
  server that outlives its caller, so the agent (CLI or Slack) and quick commands can start it
  and get the URL back at once. Idempotent; refuses a port held by something else.
- Skill trigger + section "On demand: start the dashboard": asking the bot to run/open the
  dashboard now starts it via `dashboard_ctl.py`; optional `/dashboard` and `/dashboard-stop`
  quick commands (`/hermes /dashboard` on Slack).

## [2.8.1] - 2026-11-22

### Changed
- Dashboard redesigned as a low-glare "matte e-ink" page: warm grey paper (graphite in dark
  mode), soft ink with no pure black or white, hairlines instead of boxes, and a serif only for
  message and reply text. Every text colour passes WCAG AA in both themes. The visual system is
  documented in `DESIGN.md`.
- Notifications put pings that ask you something first; "(no comment)" notifications fold into
  one expandable line, and identical messages sent in the same minute show as one row
  ("sent twice").
- Bot replies render their markdown (paragraphs, lists, inline code, links) instead of raw text.
- A pause-progress line under the status shows how much of a "Pause until" window is left.
- While a job is paused, the page no longer shows its stale "next run" time.

### Fixed
- The Activity tab failed with `unable to open database file` under older SQLite builds (e.g.
  the macOS system Python) when the WAL database had no `-wal`/`-shm` files beside it. The
  read-only open now retries with `immutable=1`.

## [2.8.0] - 2026-11-22

### Added
- `scripts/dashboard.py`: a local web page (`http://127.0.0.1:8090`, stdlib only) with the
  mentions the bot received, every reply it sent, each cron run (nothing new / sent / error /
  missed) and the review session table. "Fetch live from Slack" runs `--recent` on click.
- Pause, Resume and "Pause until <date/time>" for the cron job from that page. Pause until
  creates a one-shot helper job that resumes it, because `hermes cron resume --at` rejects
  recurring jobs; "Cancel scheduled resume" removes the helper.
- `dashboard.py --check` prints the detected jobs and data sources without starting a server.

## [2.7.1] - 2026-11-13

### Fixed
- A queued review update is dropped when `SLACK_REVIEW_AGENT` changed since it was queued
  (`review: dropped queued update for <id> (...: agent is now <agent>)`), instead of being sent to
  the old agent's session.
- Queued targets that no longer need a review (merged, approved, ...) are no longer pulled into a
  follow-up run. A failed resume is not retried in the same tick; its update stays queued.
- Each target's PR/ticket status is checked once per tick, not once per use.
- A started review run is saved to `SLACK_REVIEW_STATE` right away, so a later error in the same
  tick no longer loses it and the target is not reviewed twice.
- PR review asks match whole words only: "looks", "checked" or "testing" alone no longer count as
  a review request.
- The read-only guard also allows `gh run`/`gh workflow` view/list, `gh search`, `gh status`,
  `gh issue status`, `git branch` listing flags and `git remote -v`/`show`/`get-url`.

## [2.7.0] - 2026-11-10

### Fixed
- Review agent: only explicit review asks in the `Mention:` text start a review (PTAL, "can you
  review", "please check this", ...), not any PR link or ticket key in the block. Targets come
  from the mention, else the thread root only. Other pings get
  `review: skipped (not a review request)`; asks without a target
  `review: skipped (no target in mention or thread root)`.
- Review dedupe is per target: one new target no longer re-reviews the others, and nothing is
  reviewed again just because 24 h passed (PRs: until the head commit changes; tickets:
  `SLACK_REVIEW_DAYS`, 7).
- Review runs are read-only for every agent: git/gh guard wrappers first on the agent's PATH
  run only an allowlist of read-only git/gh commands (gh api: GET only) and block the rest,
  aliases included; claude no longer allows `gh api` (it allowed POSTs, e.g. PR comments).
  Argv checks, not a sandbox (see "Write guarantee"). `SLACK_REVIEW_GUARD=0` turns them off.

### Added
- Follow-ups resume the target's existing omp/claude session (`review: resumed <id> (...,
  old..new)`) with a brief holding the new Slack block(s) and, for PRs, only the `old..new` diff.
  A session still running gets the update queued (`review: busy <id> (update queued)`), delivered
  on a later tick.
- `review_spawn.py --sessions` prints the session table (read only).
- Opt-in Jev second opinion for review asks (`SLACK_REVIEW_JEV=1` + `TYPESAFE_API_KEY`,
  `SLACK_REVIEW_JEV_MIN` 0.8, log in `SLACK_REVIEW_JEV_LOG`); the Jev shadow log asks the same
  `review` question.

### Changed
- `SLACK_REVIEW_STATE` holds a session table per target (session, agent, runs, reviewed head
  commit, pid, queued updates); entries are pruned after 30 days without a run. Pre-2.7 files are
  migrated on the next save; migrated entries are never resumed. The `review: already running`
  line is gone.

## [2.6.0] - 2026-11-07

### Added
- Opt-in Jev shadow mode (`SLACK_MENTION_JEV_SHADOW=1` + `TYPESAFE_API_KEY`): logs TypeSafe Jev's
  emoji verdict and already-handled probability for each new mention to
  `~/.hermes/scripts/.slack-mention-jev.jsonl` beside the regex result. Sends mention and
  thread text to `api.typesafe.ai`; off by default; changes no output or reaction.

### Changed
- Digest cron example uses `--reasoning-effort high`, not `max` (`max` was ~88% of the job's spend).

## [2.5.0] - 2026-11-07

- Initial tracked version.
