---
name: slack-mention-watch dashboard
description: "Indigo dusk": a low-glare page of cool matte grounds inked in colour (indigo accent on graphite), for watching Slack mentions, bot replies and the cron bot's state.
colors:
  light:
    paper: "#ebedf1"
    band: "#e2e4e9"
    wash: "#dadde2"
    rule: "#cccfd5"
    edge: "#787c84"
    track: "#757981"
    ink: "#23262e"
    ink-2: "#535660"
    accent: "#4149a8"
    accent-hi: "#363c93"
    on-accent: "#f0f2f7"
    fill: "#4149a8"
    fill-hi: "#363c93"
    on-fill: "#f0f2f7"
    ask: "#764c12"
    follow: "#873460"
    ok: "#246540"
    err: "#91312f"
    info: "#116171"
    accent-t: "#d3daf7"
    ask-t: "#edd7c0"
    follow-t: "#f1d1df"
    ok-t: "#c8e4d0"
    err-t: "#f5d2ce"
    info-t: "#bfe3ec"
    mute-t: "#d2d5db"
    follow-fill: "#873460"
    follow-fill-hi: "#742952"
  dark:
    paper: "#24262c"
    band: "#2b2e35"
    wash: "#31343c"
    rule: "#3e4149"
    edge: "#7e818c"
    track: "#7c808a"
    ink: "#d5d7de"
    ink-2: "#a9acb6"
    accent: "#acb9fb"
    accent-hi: "#c1ccff"
    on-accent: "#1d1f25"
    fill: "#3d468c"
    fill-hi: "#414a92"
    on-fill: "#d5d7de"
    ask: "#e1b581"
    follow: "#e8a8c5"
    ok: "#91cea6"
    err: "#f0a9a2"
    info: "#7acce0"
    accent-t: "#373c52"
    ask-t: "#4b3926"
    follow-t: "#4d3440"
    ok-t: "#2c4334"
    err-t: "#503532"
    info-t: "#22434a"
    mute-t: "#3c3e45"
    follow-fill: "#753556"
    follow-fill-hi: "#7b385a"
typography:
  ui:
    fontFamily: "-apple-system, BlinkMacSystemFont, Helvetica Neue, sans-serif"
    fontSize: "0.9375rem"
    lineHeight: 1.55
  read:
    fontFamily: "Charter, Iowan Old Style, Georgia, serif"
    fontSize: "1rem"
    lineHeight: 1.5
  mono:
    fontFamily: "ui-monospace, Menlo, Consolas, monospace"
    fontSize: "0.8125rem"
  state-sentence:
    fontFamily: "ui"
    fontSize: "1.375rem"
    fontWeight: 600
    lineHeight: 1.3
  small:
    fontSize: "0.8125rem"
  avatar:
    fontSize: "0.6875rem"
    fontWeight: 600
  caps:
    fontSize: "0.75rem"
    fontWeight: 600
    letterSpacing: "0.04em"
    textTransform: uppercase
rounded:
  control: "6px"
  code: "3px"
  skeleton: "2px"
  segment: "4px"
  pill: "999px"
spacing:
  side-desktop: "48px"
  side-mobile: "16px"
  breakpoint-mobile: "640px"
motion:
  state: "150ms ease-out"
  progress: "200ms ease-out"
  pulse: "1.6s ease-in-out infinite (opacity only, the dot of a running state)"
  reduced: "none"
---

# slack-mention-watch dashboard: Indigo dusk

The page served by `scripts/dashboard.py`. It is a working tool (Operate mode) opened a few times a
day, often in the evening, so the whole system aims for low glare: cool matte grounds (a grey that
is not white, a slate graphite that is not black) and soft ink. The world is indigo on graphite:
one indigo accent for links, focus and the primary button, and since 2.14.0 colour carries meaning
(state, source, sender) through small tinted chips, pills and avatars. It follows macOS light/dark
through `prefers-color-scheme`. There is no manual toggle.

This file documents this page only. The repo-root `DESIGN.md` covers the docs site.

## Colour

Both themes avoid `#000` and `#fff`. Dark mode is slate graphite, not near-black, and its ink is a
cool off-white at reduced luminance. Regions are told apart by flat tinted fields (paper, band,
wash), never by boxes or cards.

Colour strategy: restrained grounds, a full palette of small marks. A colour role is a pair: an
**ink** (`--x`: text, outline, dot) and a soft **tint** (`--x-t`: the background of a chip, pill,
avatar or count). Colour appears only at chip size; the two filled buttons are the largest
coloured areas of the page. Nothing is neon, nothing is a gradient, and no state is carried by
colour alone: every chip is a word, every avatar sits beside the name.

| Role | Light | Dark | Use |
|---|---|---|---|
| paper | #ebedf1 | #24262c | page ground |
| band | #e2e4e9 | #2b2e35 | header band, raw-output and inline-code tint |
| wash | #dadde2 | #31343c | hovered/focused row |
| rule | #cccfd5 | #3e4149 | 1px hairline dividers only |
| edge | #787c84 | #7e818c | outlines of buttons and inputs |
| track | #757981 | #7c808a | pause-progress track |
| ink / ink-2 | #23262e / #535660 | #d5d7de / #a9acb6 | text / secondary text |
| accent (indigo) | #4149a8 | #acb9fb | links, focus ring, active tab underline, channel pill, selected scope, checkboxes |
| accent-hi / on-accent | #363c93 / #f0f2f7 | #c1ccff / #1d1f25 | hovered accent / text on an accent ground (`::selection`) |
| fill / fill-hi / on-fill | #4149a8 / #363c93 / #f0f2f7 | #3d468c / #414a92 / #d5d7de | the filled primary button (Pause / Resume now) and its hover |
| ask (amber) | #764c12 | #e1b581 | needs you: "Asks you" chip, Paused state, progress fill and tick, Missed |
| follow (rose) | #873460 | #e8a8c5 | follow-ups and agents: AGENT chip, Kind chip, Follow-ups count, Linear pill, session link chips, a "Follow up" button with an open follow-up |
| auto | = follow on follow-t, plus a 1px ring in the ink | same | AUTO chip (`.t-auto`): a session the watcher started on its own. No new colour, so the contrast is that of AGENT; the ring and the word tell it apart |
| ok (green) | #246540 | #91cea6 | Running state, running / answered / started / Sent chips, Jira pill |
| err (red) | #91312f | #f0a9a2 | errors: Error and failed chips, error text |
| info (cyan) | #116171 | #7acce0 | ASK chip, the Ask button outline, DM pill |
| follow-fill / follow-fill-hi | #873460 / #742952 | #753556 / #7b385a | the "Send to agent" filled button (on-fill text) and its hover |

Tints (chip, pill, avatar and count backgrounds; `mute-t` is the neutral one for PR and "Bot
reply" pills, MIXED, Silent, "Nothing new", plain counts, and everything in a done row):

| Tint | Light | Dark |
|---|---|---|
| accent-t | #d3daf7 | #373c52 |
| ask-t | #edd7c0 | #4b3926 |
| follow-t | #f1d1df | #4d3440 |
| ok-t | #c8e4d0 | #2c4334 |
| err-t | #f5d2ce | #503532 |
| info-t | #bfe3ec | #22434a |
| mute-t | #d2d5db | #3c3e45 |

The values are derived in OKLCH and written as hex (chroma is lowered until the colour is inside
sRGB). Hues: accent 275, ask 70, follow 350, ok 155, err 25, info 215; none sits within 45 degrees
of the indigo, and the rose follow and the red err are 35 degrees apart and never share a shape
without a word.

- Grounds, light: paper oklch(0.945 0.006 265), band L 0.918, wash L 0.897, rule L 0.855, the
  same hue with chroma under 0.01. Dark: paper oklch(0.27 0.012 270), band L 0.30, wash L 0.325,
  rule L 0.375.
- Ink: light oklch(0.27 0.015 270) and ink-2 L 0.455; dark oklch(0.88 0.01 270) and ink-2 L 0.745.
- Light role inks all sit at L 0.455; chroma follows what the hue needs to read as itself: ask and
  ok 0.09, info 0.075, follow 0.125, err 0.13, accent 0.15. Light tints: L 0.892 C 0.04.
- Dark role inks: L 0.80 C 0.085 (accent 0.095). Dark tints: L 0.36 C 0.04.
- mute-t is oklch(0.872 0.009 268) / oklch(0.365 0.012 270).

One lightness per family keeps the six hues equally quiet.

In dark mode the two fills are deep (indigo oklch(0.425 0.115 275), rose oklch(0.425 0.10 350))
with ink text instead of pale fills. A pale fill was the brightest area of the page and caused
glare.

### Contrast (WCAG 2.x, computed from the tokens)

Light (on paper / band / wash):
- ink 12.91 / 11.89 / 11.11
- ink-2 6.25 / 5.76 / 5.38
- accent 6.53 / 6.02 / 5.62
- ask 6.37 / 5.87 / 5.48
- follow 6.66 / 6.14 / 5.73
- info 6.03 / 5.55 / 5.19
- ok 5.95 / 5.48 / 5.12
- err 6.67 / 6.15 / 5.75
- edge 3.57 / 3.29 / 3.08 (UI boundary, 3:1)
- track 3.73 / 3.43 (sits on the band)
- on-fill on fill 6.83; on fill-hi 8.43; on follow-fill 6.97; on follow-fill-hi 8.59
- on-accent on accent 6.83 (`::selection`)
- ink on its own tint: accent 5.52, ask 5.36, follow 5.55, ok 5.14, err 5.59, info 5.19
- on mute-t: ink-2 4.98, ink 10.29; ink on any tint is at least 10.75

Dark (on paper / band / wash):
- ink 10.52 / 9.45 / 8.66
- ink-2 6.67 / 6.00 / 5.49
- accent 7.98 / 7.18 / 6.57
- ask 8.01 / 7.20 / 6.60
- follow 7.81 / 7.02 / 6.42
- info 8.31 / 7.47 / 6.84
- ok 8.34 / 7.50 / 6.87
- err 7.85 / 7.06 / 6.46
- edge 3.89 / 3.50 / 3.20
- track 3.83 / 3.44
- on-fill on fill 5.95; on fill-hi 5.58; on follow-fill 6.09; on follow-fill-hi 5.71
- on-accent on accent 8.70 (`::selection`)
- ink on its own tint: accent 5.74, ask 5.82, follow 5.76, ok 5.91, err 5.75, info 5.86
- on mute-t: ink-2 4.71, ink 7.42; ink on any tint is at least 7.41

Every text pair passes AA 4.5:1, and every UI boundary passes 3:1. Hover on the dark fills only
goes one small step lighter, so the ink text stays well above 4.5:1. The lowest text pair is
ink-2 on mute-t: 4.98 in light and 4.71 in dark. `tests/test_dashboard.py` checks that the CSS
custom properties in `dashboard.py` equal the frontmatter of this file.

## Type

- One system UI sans carries everything: chrome, state, tabs, labels and data. Body text is
  0.9375rem with line height 1.55.
- A system serif (Charter, Iowan Old Style, Georgia) is used only for mention text and bot-reply
  bodies, at 1rem with line height 1.5, so messages read like book text.
- Mono is used only for raw script output (live fetch) and inline code in replies. It is never
  decoration.
- Steps: 0.75rem (caps chips, pills, counts, table heads), 0.8125rem small text, 0.9375rem body
  and headings, 1rem reading text, and the 1.375rem/600 state sentence, which is the largest text
  on the page. One exception below the ramp: avatar initials are 0.6875rem/600 to fit two letters
  in a 24px circle; they are decoration (aria-hidden), the name beside them is the text.
- Rank comes from weight and case rather than size. Times and counts use tabular numerals.
- Dates in rows, runs, follow-ups and turns are relative: "14:19" today, "Yesterday 14:19", else
  "Mon 30 Nov, 14:19". The full date and time are in the title. Header sentences and the Activity
  table keep full dates.
- No webfonts or external assets: the page is served by a stdlib script under a nonce CSP.

## Layout

- Full width. There are no max-width or reading-measure caps on containers or prose, by the
  owner's rule.
- Side padding is 48px on desktop and 16px at 640px or narrower, and never less than the
  device's safe-area insets (`viewport-fit=cover`): the header clears the notch, the bottom
  lines clear the home indicator.
- One text column. A notification row is a grid with fixed tracks: the "Follow up" button (88px),
  the sender (`clamp(12rem, 18vw, 16rem)`), the text, the time line. A long sender name or source
  pill wraps inside its track and never moves the text. Bot reply and follow-up bodies have no
  sender cell, so they start after the Follow up column (88px and one 24px gap), not at the
  notification text column, under the time that follows the button in the head line.
- At 900px or narrower, list rows reflow into stacked records (sender and time, then source and
  actions, then text) and the inset is 0. At 640px or narrower header actions wrap below the
  state sentence, the tab strip scrolls sideways with the open tab kept in view, and the
  Activity and Reviews tables become stacked records (each cell on its own line behind its
  column label).
- Touch (640px or narrower, or a coarse pointer): every control is a 44px target and every
  field is 16px text, so iOS does not zoom into it. A session chip keeps its size; its tap area
  reaches 12px above and below. Links inside running text keep the height of their line.
- Nothing scrolls horizontally at any width: `overflow-wrap: anywhere` is set on the body, so a
  long name, model or command wraps.

## Components

- **Header band** (one per watched job): the job name and schedule in small text (the job id is
  the name's tooltip, not on the page), the state sentence ("Paused until Wed 25 Nov, 08:00" /
  "Paused" / "Running · next check HH:MM"), and a last-check line. While a job is paused, its
  stale next run time is never shown. Actions sit on the right. A duration in brackets never
  breaks across lines.
- **Actions:** exactly one filled primary for the action that matters now (Resume now while
  paused, Pause while running), then "What's waiting?" and Cancel scheduled resume when they
  apply, then the datetime-local input and "Pause until" as one group that wraps together. All
  other controls are quiet 1px edge outlines with a 6px radius. A disabled button has the
  not-allowed cursor, a busy one the progress cursor.
- **Away line:** one small line at the foot of the header band, never a box: "Away Wed
  03:45–08:37 · 2 not done · Show · Dismiss" (both dates when the window spans days; the full
  window is the tooltip). "Show" and "Dismiss" are text buttons. The line goes away when it is
  dismissed, when every notification of the catch-up is done, or 24 hours after the window
  ended; the "Away" scope stays.
- **Pause-progress rule** (the signature): a 3px full-width track in `track`, filled with `ask` up
  to the elapsed share. A 2x9px `ask` tick marks the current point, so the rule reads as progress
  even near 0% or 100%. Labels: "Paused ..." on the left, time left in the centre, "Resumes ..." on
  the right (the centre label moves to its own row on mobile). The rule is hidden while running or
  when no resume is scheduled.
- **Chips** (state): a caps word on its role tint, 999px radius: "Asks you" (ask), Error / failed
  (err), running / answered / started / Sent (ok), ASK (info), AGENT (follow), AUTO (auto:
  follow with a 1px ink ring), idle / unknown / MIXED / Silent /
  "Nothing new" (mute), Missed (ask). A running chip starts with a 6px dot that pulses; the header
  state sentence starts with a 10px dot in its state colour (ok Running, ask Paused), pulsing
  while running.
- **Session link chips:** a link in chip shape on the follow tint, mixed case: "omp review
  01a2374c" (kind + the first 8 characters of the id). It sits on its own line under the row
  text; the id inside the text is an underlined link to the same place. Its accessible name is
  "Open in Follow-ups: omp review session 01a2374c".
- **Pills** (source): rounded (999px), sentence case, weight 600. A channel "#name" is accent, a
  DM is info, "Jira KEY" is ok, "Linear KEY" is follow, "PR repo#N" and "Bot reply" are mute. The
  Jira, Linear and PR pills are read from the mention text (at most three) and sit under the
  sender's name, after the source pill. A label shows once: a source that is itself "Jira
  OPS-12" and that key in the text are one pill. A long channel name is cut with an ellipsis;
  the full name is in the title.
- **Avatars:** a 24px circle with the sender's initials before the name, in one of six role
  tints chosen by a hash of the name, so a sender always has the same colour. It is aria-hidden.
  Used in notification rows, a run's mentions line and a follow-up's source line.
- **Tabs:** Notifications, Bot replies, Follow-ups, Activity, Reviews. A tab's badge counts what
  needs the owner there, in tabular numerals on the tab's tint, and is absent at zero:
  Notifications = asks not done in the scope (ask), Bot replies = replies not done in the scope
  (accent), Follow-ups = threads not done in the scope (follow), Activity = runs that ended in
  an error in the scope (err), Reviews = sessions running (ok). The badge's tooltip says what it
  counts ("6 asks not done in the last 24 hours"); the same words are part of the tab's
  accessible name. How many items a tab lists is the filter bar's tally, not the badge. Tabs
  follow the ARIA tablist pattern, work from the keyboard, and keep their state in the URL hash.
  The active tab is ink at weight 600 with a 2px accent underline. On mobile, tabs have 10px
  horizontal padding so the focus ring clears the label. "Page refreshed HH:MM" sits at the right
  of the strip (the header's "Last check" is the bot's, not the page's).
- **Filter bar** (Notifications, Bot replies, Follow-ups, Activity): one flat field on the band
  tint, sticky under the tabs, full width, no box. Left to right:
  1. Search (Notifications and Bot replies): a drawn magnifier, a clear button when there is
     text, "/" focuses it, Escape clears it. The field is a control, capped at 340px.
  2. Time scope: a segmented control (ARIA radiogroup, one tab stop, arrow keys move) with four
     segments, 24h / 3d / 7d / 2w (2w = the whole retention window). It is one scope: changing
     it on Notifications, Bot replies or Follow-ups changes all three and the badges. The
     selected segment is accent on accent tint. Notifications has a fifth segment, "Away", while
     a catch-up is recorded: a view of that catch-up that leaves the scope of the other tabs
     alone.
  3. State filters: toggle chips (`aria-pressed`, 999px radius). A pressed chip takes its role
     tint, its role ink and a drawn check mark, so it is never colour alone. Notifications: Asks
     you only, Hide done. Bot replies: Show silent, Hide done, Has follow-up. Follow-ups: Hide
     done, Running only, Agent only. Activity: Errors only.
  4. The tally ("7 of 365", read out as "Showing 7 of 365 runs") and the tab's action ("Fetch
     live from Slack") flush right.
  Controls are 36px high (44px on touch). Defaults: 24h, every toggle off.
- **Active filters:** a second line in the bar, shown only when a search or a toggle is on: one
  removable accent chip per filter ("Asks you only ×", the × is drawn), then a "Clear all" text
  button for the tab. The time scope has no chip: its control shows it. Removing the last chip
  moves focus to the first control of the bar. When Bot replies or Activity has older runs
  outside the loaded page, "N older runs not loaded · Show older" sits at the end of this line.
- **No match:** "Nothing matches Asks you only + Search: foo." with a "Clear all" button, in
  place of the list. An empty scope without filters keeps its own sentence, naming the span
  ("No mentions reached the bot in the last 3 days.").
- **Mobile (640px or narrower):** the bar is three rows: search; the scope filling the width;
  "Filters (n)" (n = pressed toggles, `aria-expanded`) with the tally on its right. The button
  opens the toggle chips and the tab's action as further rows. Chips are 44px high there.
- **Remembered:** the filters, the scope and the active tab are kept in localStorage
  (`smw-filters`, version 3: one scope, one object of search and toggles per tab) and applied
  before the first fetch; the URL hash wins for the tab. A version 2 value (one scope per tab)
  keeps the scope of the tab that was open. A version 1 value (2.13.1) is migrated: "Today only"
  and the Window become the scope. A saved scope that no longer exists becomes the nearest one
  (Today -> 24h, 30 days / All -> 2w).
- **Status line** (right of the tabs): "Keeps 14 days · Page refreshed 09:12" when retention is
  on; its tooltip names the last clean-up and what it deleted, or its error.
- **Message line:** what the last action did ("Marked done."), on the band tint with a 1px edge
  on top, stuck to the bottom of the window so it shows at any scroll position; absent when
  there is nothing to say. Ticking "Done" adds an "Undo" text button. A message leaves after
  10 s unless the pointer or the focus is on it; an error stays until the next message.
- **Cannot reach line:** while the server does not answer (network error, timeout, or the
  gate's 502), one line above the message line, same band and edge: "Cannot reach the Mac. It
  may be asleep, or Tailscale is off on this phone." (on the Mac itself: "Cannot reach the
  dashboard. Is it still running?") and a "Try again" button. It appears once, however many
  refreshes fail, and leaves on the first answer. Loaded content stays; a region that never
  loaded says "Not loaded yet.".
- **Remote chip:** a mute caps chip "Remote" at the top of the header band, only when the page
  came through the phone gate. Its tooltip names the mode: "Remote: view and mark done" or
  "Remote: all actions". In view mode the Follow up buttons and panels, the `f` key and the
  Pause / Resume controls are not built, and the row has no Follow up column.
- **Dividers**, strongest first. A group heading: 36px above, 8px below, a 1px rule in the edge
  colour. An item (notification row, bot-reply run, follow-up thread): a 1px rule with 20 to
  24px of space on both sides. Inside an item: hairlines in tight spacing (8 to 12px), so the
  item reads as one unit.
- **Head band:** the head line of a run or a follow-up thread sits on the band tint, full width,
  with the item rule on its top edge, so the start of each one shows when scrolling. It is a
  flat field: no border box, no radius, no shadow. Notification rows are short and have no band.
- **Notifications:** groups in this order, each newest first under a plain h3 heading with a
  count pill and a quiet "Mark all done" text button (undone from the message line): "Follow up"
  (only when something has an open follow-up; follow tint), "Asks you" (ask tint), "Everything
  else". There are no eyebrow labels. Rows use the fixed tracks of Layout: a "Follow up" button
  (a quiet 1px edge outline, 6px radius, 28px high, small text; it takes the follow tint and ink
  while the row has an open follow-up), the sender track (avatar, name at 600, the source pills
  under the name), text (serif), and one right-aligned line "14:19 · Open · [ ] Done" (time in
  ink-2, ink-2 separators, a link, then a native checkbox in the accent colour inside a
  `<label>` with the visible word "Done"; its accessible name is "Done: sender, time"). The
  "Asks you" chip sits on its own line above the text and is left out under the "Asks you"
  heading. Identical messages from the same minute collapse into one row with a "sent twice"
  note (Open 1 / Open 2). "(no comment)" rows fold into one `<details>` line, and done rows into
  a second one, "Done (n)", at the end. Done rows drop to ink-2 as a whole (sender, text, links)
  and their chips, pills and avatar to ink-2 on the mute tint; they are never struck through. At
  900px or narrower the record stacks: sender and time, source and "Open · Done", the Follow up
  button, then the text; on touch the button, the Open link and the Done label are 44px high.
- **Keys** (Notifications): j / k move the focus down / up the rows that show (the focused row
  has the accent focus ring), x ticks "Done" on it, f opens its follow-up panel; a small line
  under the list names them (hidden at 640px or narrower). They are off while a field has the
  caret.
- **Mention text:** built from DOM nodes. Slack `<url|label>` and `<url>` links and bare https
  URLs become underlined links, `code` sits on the band tint, a ``` fence becomes a mono block on
  the band tint, and any run of blank lines is one paragraph break. Text is clamped to four
  whole lines: the cut is at a line edge, never through a line, and paragraph gaps close while
  clamped. A code block shows as one line, "Code block, 16 lines", until the text is expanded.
  An ellipsis ends the fourth line only when the cut is mid-sentence. A "Show more" / "Show
  less" text button (aria-expanded) shows only when the clamp cuts something, and its state
  survives the refresh. Bot replies and follow-up answers are never clamped. "Reacted:" names
  the reaction without colons and without an emoji.
- **Disclosure:** every `<summary>` is ink-2 with a drawn marker, a 6px border triangle that
  turns 90 degrees when open. It is never a glyph.
- **Follow-up panel:** opens inline under the row text, set off by one hairline; the same panel
  everywhere. A "Your follow-up" label over a full-width text field, an "Include Slack thread
  and images" checkbox, then two buttons: "Ask" (outline in the info colour, info tint on hover,
  weight 600) and "Send to agent" (filled in the follow rose; the one filled control of the
  panel). The field starts with the default instruction, "Look into the ticket and find its PRs
  for more context.", as editable text (not a placeholder); a draft the owner typed, or cleared
  on purpose, is kept. While the field is empty, "Type a question to Ask." says why Ask is off
  (the button's description for a screen reader too). One quiet line says what each does. Escape
  closes the panel, keeps the draft and returns the focus to the "Follow up" button.
  The row's last 3 follow-ups follow as hairline-separated lines: time, a
  status word, the question, an "Open in Follow-ups" text button.
- **Follow-ups:** threads laid out like bot replies. Head line: the "Follow up" button, an ASK
  (info) / AGENT (follow) / MIXED (mute) chip, time, a status chip (running in ok with a pulsing
  dot, answered / started in ok, failed in err), the turn count and the "Done" checkbox with its
  label flush right. Then one quiet line: "From", the source's avatar, underlined link and pill and,
  when every turn had the same, the context ("thread: 6
  messages, 2 images"); then the resume command in mono on the band tint with a Copy text
  button (a "Session" line only when there is no resume command). Turns read as a conversation,
  oldest first: in a thread of several turns each starts with a small ink-2 line "14:22 ·
  answered"; the question is the UI sans at weight 600 (the user's words), the answer or final
  report the reading serif from light markdown. An empty question reads "Default instruction:
  look into the ticket and find its PRs for more context" in ink-2 regular. A hairline separates turns, with 22px above
  and 10px below; the head-to-first-turn gap is 8px with no hairline. The source link switches
  tab, scrolls to the source (smooth unless reduced motion is asked for) and gives it a static
  2px accent outline for 2 s. A done thread drops to ink-2 as a whole.
  An auto thread has the AUTO chip, then the kind in ink-2 ("omp review"); its "From" line lists
  every source that names the session; under it the targets as mute pills and the run count; its
  first turn reads "Started by the watcher: omp review session" in ink-2, then the final report.
  A failed sessions hook is one ink-2 line above the list.
- **Bot replies:** a head line (date; the model only where it differs from the run before, and
  always as the head line's tooltip), then the reply body rendered from light markdown
  (paragraphs, lists, inline code on the band tint, bold, underlined https and Slack
  `<url|label>` links). It is built from DOM nodes only, never innerHTML. The digest's section
  names (ACTION PLAN, REVIEW, REPLY, NO ACTION) show as small sentence-case labels in the UI
  sans at weight 600 ("Action plan"), never uppercase; the sections that only say "None." close
  the reply as one ink-2 line ("Review, Reply, No action: none"). A resume command in the text
  (`cd <dir> && omp --resume <id>`) is mono on the band tint with a "Copy" text button, as on
  Follow-ups. A leading `[TAG]` is
  stripped from the text and shown as the Error word marker. The head line starts with the run's
  "Follow up" button and ends with its "Done" checkbox and label flush right; the follow-up panel
  opens under the reply. A done run drops its date, reply, links and markers to ink-2. A run's
  mentions sit in a `<details>` whose summary names the senders with their avatars ("2 mentions:
  Bob, Eve"), as Notifications rows with the same controls.
- **Activity:** counts as plain figures with labels, an "Errors only" toggle chip, and a hairline
  table: Claimed, Finished, Outcome (a chip), Detail. There is no status column: the outcome says
  it, and a status the outcome does not imply is in Detail ("status timeout"). The tally counts
  every run on record ("200 of 986"), with "Show older" for the rest. Status is always a word
  plus a colour, never colour alone.
- **Reviews:** the review session table. Without sessions, one sentence says the review agent is
  opt-in and names the setting (`SLACK_REVIEW_AGENT` in `~/.hermes/.env`).
- **States:** loading shows skeleton lines (2px radius), not spinners. Empty and error states are
  explicit sentences, never blank areas.

## Icon

A light @ on an indigo tile: the sign people type to mention someone. One shape, two colours, both
from the light theme: the tile is `fill` (#4149a8), the mark `on-fill` (#f0f2f7), 6.83:1. The tile
is the same in light and dark, because the mark needs only its own tile to be readable.

- `scripts/apple-touch-icon.png`: 180x180, opaque, full bleed, square corners (iOS rounds them).
  The mark takes about two thirds of the width.
- `scripts/favicon.png`: 32x32, served as `/favicon.ico`, rounded tile with transparent corners.
  The mark is larger here, so it stays readable at 16px.
- Both are drawn by `scripts/make_icons.py` (Python stdlib only). Change the colours or the shape
  there, run it, look at the result at 16px, and commit the two files.
- Not the Slack logo or its colours, and no unread count or badge.

## Motion

Motion is used only for state: 150ms ease-out on background, border, colour and focus, and 200ms
on the progress width. One looping motion exists: the dot of a running state (the header sentence
and "running" chips) pulses its opacity, 1.6s ease-in-out, to say "live" at a glance. There are
no entrance animations. Under `prefers-reduced-motion: reduce`, every transition is off and the
dot is still.

## Browser surfaces

`::selection`, `caret-color`, `accent-color`, `scrollbar-color` and `:focus-visible` rings (2px
accent, 2px offset) all come from the palette.

## Bans in this world

- No `#000` or `#fff`, no neon, and no saturated colour block larger than a button.
- No gradients, no glass or blur, no shadows.
- No boxes or cards: hairlines and tinted fields only.
- No colour-only status: a chip is a word, a pressed toggle has a check mark, an avatar has a name.
- No eyebrow or kicker labels, no gradient text, and no glyph or emoji icons (icons are authored
  inline SVG: magnifier, check, cross).
- No coloured side stripes wider than 1px, and no hard offset shadows.
- No `max-width` on prose; no webfonts or external assets.
