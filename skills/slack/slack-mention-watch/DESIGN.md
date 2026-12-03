---
name: slack-mention-watch dashboard
description: A low-glare "matte e-ink page, inked in colour" for watching Slack mentions, bot replies and the cron bot's state.
colors:
  light:
    paper: "#e9e6df"
    band: "#e1ddd4"
    wash: "#dcd7cc"
    rule: "#cdc8bd"
    edge: "#7d786d"
    track: "#817b6f"
    ink: "#2e2c29"
    ink-2: "#5b574f"
    accent: "#3d5a80"
    accent-hi: "#334c6d"
    on-accent: "#f3f1ec"
    fill: "#3d5a80"
    fill-hi: "#334c6d"
    on-fill: "#f3f1ec"
    ask: "#6f510f"
    follow: "#60437e"
    ok: "#3f6247"
    err: "#8c3b2f"
    info: "#1e6066"
    accent-t: "#c5d9f3"
    ask-t: "#e8d4b9"
    follow-t: "#ddd0ee"
    ok-t: "#c4dfc9"
    err-t: "#f1cec5"
    info-t: "#b8e0e2"
    mute-t: "#d5d1c9"
    follow-fill: "#60437e"
    follow-fill-hi: "#543772"
  dark:
    paper: "#2b2a27"
    band: "#33322e"
    wash: "#3a3833"
    rule: "#47453f"
    edge: "#8a8579"
    track: "#807c72"
    ink: "#d9d4c9"
    ink-2: "#ada79b"
    accent: "#8fa9c9"
    accent-hi: "#a3b9d4"
    on-accent: "#23221f"
    fill: "#3e5878"
    fill-hi: "#425d7e"
    on-fill: "#d9d4c9"
    ask: "#d0a85a"
    follow: "#cab0ea"
    ok: "#8db592"
    err: "#dc9585"
    info: "#77cfd3"
    accent-t: "#2b3a4e"
    ask-t: "#463621"
    follow-t: "#3e344a"
    ok-t: "#2a3f2e"
    err-t: "#4c322b"
    info-t: "#1d4041"
    mute-t: "#3d3b36"
    follow-fill: "#5d4678"
    follow-fill-hi: "#634b7e"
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

# slack-mention-watch dashboard: matte e-ink page, inked in colour

The page served by `scripts/dashboard.py`. It is a working tool (Operate mode) opened a few times a
day, often in the evening, so the whole system aims for low glare: it should read like an
e-reader page, with matte paper and soft ink. Since 2.14.0 the page is inked in colour: the grounds
stay matte and neutral, and colour carries meaning (state, source, sender) through small tinted
chips, pills and avatars. It follows macOS light/dark through `prefers-color-scheme`. There is no
manual toggle.

This file documents this page only. The repo-root `DESIGN.md` covers the docs site.

## Colour

Both themes avoid `#000` and `#fff`. Dark mode is graphite, not near-black, and its ink is a warm
off-white at reduced luminance. Regions are told apart by flat tinted fields (paper, band, wash),
never by boxes or cards.

Colour strategy: restrained grounds, a full palette of small marks. A colour role is a pair: an
**ink** (`--x`: text, outline, dot) and a soft **tint** (`--x-t`: the background of a chip, pill,
avatar or count). Colour appears only at chip size; the two filled buttons are the largest
coloured areas of the page. Nothing is neon, nothing is a gradient, and no state is carried by
colour alone: every chip is a word, every avatar sits beside the name.

| Role | Light | Dark | Use |
|---|---|---|---|
| paper | #e9e6df | #2b2a27 | page ground |
| band | #e1ddd4 | #33322e | header band, raw-output and inline-code tint |
| wash | #dcd7cc | #3a3833 | hovered/focused row |
| rule | #cdc8bd | #47453f | 1px hairline dividers only |
| edge | #7d786d | #8a8579 | outlines of buttons and inputs |
| track | #817b6f | #807c72 | pause-progress track |
| ink / ink-2 | #2e2c29 / #5b574f | #d9d4c9 / #ada79b | text / secondary text |
| accent | #3d5a80 | #8fa9c9 | links, focus ring, active tab underline, channel pill, selected scope |
| fill / on-fill | #3d5a80 / #f3f1ec | #3e5878 / #d9d4c9 | the filled primary button (Pause / Resume now) |
| ask | #6f510f | #d0a85a | needs you: "Asks you" chip, Paused state, progress fill and tick, Missed |
| follow | #60437e | #cab0ea | follow-ups and agents: AGENT chip, Follow-ups count, Linear pill, session link chips |
| auto | = follow on follow-t, plus a 1px ring in the ink | same | AUTO chip (`.t-auto`): a session the watcher started on its own. No new colour, so the contrast is that of AGENT; the ring and the word tell it apart |
| ok | #3f6247 | #8db592 | Running state, running / answered / started / Sent chips, Jira pill |
| err | #8c3b2f | #dc9585 | errors: Error and failed chips, error text |
| info | #1e6066 | #77cfd3 | ASK chip, the Ask button outline, DM pill |
| follow-fill | #60437e | #5d4678 | the "Send to agent" filled button (on-fill text) |

Tints (chip, pill, avatar and count backgrounds; `mute-t` is the neutral one for PR and "Bot
reply" pills, MIXED, Silent, "Nothing new", plain counts, and everything in a done row):

| Tint | Light | Dark |
|---|---|---|
| accent-t | #c5d9f3 | #2b3a4e |
| ask-t | #e8d4b9 | #463621 |
| follow-t | #ddd0ee | #3e344a |
| ok-t | #c4dfc9 | #2a3f2e |
| err-t | #f1cec5 | #4c322b |
| info-t | #b8e0e2 | #1d4041 |
| mute-t | #d5d1c9 | #3d3b36 |

The values are derived in OKLCH and written as hex. Hues: accent 255, ask 75, follow 305, ok 150,
err 35, info 205. Light inks sit near L 0.44 C 0.10 and light tints at L 0.878 C 0.042; dark inks
at L 0.80 C 0.085 and dark tints at L 0.345 C 0.04; mute-t is oklch(0.862 0.012 85) /
oklch(0.352 0.008 85). One lightness and chroma per family keeps the six hues equally quiet.

In dark mode the two fills are deep (slate, deep violet) with ink text instead of pale fills. A
pale fill was the brightest area of the page and caused glare.

### Contrast (WCAG 2.x, computed from the tokens)

Light (on paper / band / wash):
- ink 11.17 / 10.27 / 9.70
- ink-2 5.77 / 5.30 / 5.01
- accent 5.67 / 5.21 / 4.92
- ask 5.89 / 5.42 / 5.12
- follow 6.48 / 5.96 / 5.63
- info 5.77 / 5.31 / 5.01
- ok 5.53 / 5.08 / 4.80
- err 6.06 / 5.57 / 5.26
- edge 3.53 / 3.24 / 3.06 (UI boundary, 3:1)
- track 3.37 / 3.10 (sits on the band)
- on-fill on fill 6.26; on fill-hi 7.77; on follow-fill 7.15; on follow-fill-hi 8.59
- ink on its own tint: accent 4.91, ask 5.09, follow 5.51, ok 4.84, err 5.17, info 5.07
- on mute-t: ink-2 4.72, ink 9.14; ink on any tint is at least 9.50

Dark (on paper / band / wash):
- ink 9.71 / 8.68 / 7.92
- ink-2 6.00 / 5.36 / 4.89
- accent 5.94 / 5.31 / 4.84
- ask 6.45 / 5.76 / 5.26
- follow 7.46 / 6.67 / 6.08
- info 7.96 / 7.12 / 6.50
- ok 6.26 / 5.60 / 5.11
- err 5.93 / 5.30 / 4.84
- edge 3.90 / 3.49 / 3.18
- track 3.45 / 3.08
- on-fill on fill 4.95; on fill-hi 4.59; on follow-fill 5.44; on follow-fill-hi 5.01
- ink on its own tint: accent 4.78, ask 5.21, follow 6.08, ok 4.95, err 4.83, info 6.26
- on mute-t: ink-2 4.68, ink 7.57; ink on any tint is at least 7.63

Every text pair passes AA 4.5:1, and every UI boundary passes 3:1. Hover on the dark fills only
goes one small step lighter, because a bigger step falls below 4.5:1. The pairs were also read
back from computed styles in the browser (light and dark): the lowest rendered pair is 4.72 in
light and 4.68 in dark (ink-2 on mute-t).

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
- Side padding is 48px on desktop and 16px at 640px or narrower.
- At 640px or narrower, list rows reflow into stacked records (sender and time, then source and
  actions, then text). Header actions wrap below the state sentence, and the tab strip scrolls
  sideways.
- Nothing scrolls horizontally at any width: `overflow-wrap: anywhere` is set on the body, so a
  long name, model or command wraps.

## Components

- **Header band** (one per watched job): the job name and schedule in small text, the state
  sentence ("Paused until Wed 25 Nov, 08:00" / "Paused" / "Running · next check HH:MM"), and a
  last-check line. While a job is paused, its stale next run time is never shown. Actions sit on the
  right.
- **Actions:** exactly one filled primary for the action that matters now (Resume now while
  paused, Pause while running). Pause until uses a datetime-local input. Cancel scheduled resume
  appears only when a helper job exists. All other controls are quiet 1px edge outlines with a 6px
  radius.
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
  Jira, Linear and PR pills are read from the mention text (at most three) and sit beside the
  channel pill. A long channel name is cut with an ellipsis; the full name is in the title.
- **Avatars:** a 24px circle with the sender's initials before the name, in one of six role
  tints chosen by a hash of the name, so a sender always has the same colour. It is aria-hidden.
  Used in notification rows, a run's mentions line and a follow-up's source line.
- **Tabs:** Notifications, Bot replies, Follow-ups, Activity, Reviews, each with a count pill in
  tabular numerals: ask tint on Notifications, follow tint on Follow-ups, mute elsewhere. They
  follow the ARIA tablist pattern, work from the keyboard, and keep their state in the URL hash.
  The active tab is ink at weight 600 with a 2px accent underline. On mobile, tabs have 10px
  horizontal padding so the focus ring clears the label. "Page refreshed HH:MM" sits at the right
  of the strip (the header's "Last check" is the bot's, not the page's).
- **Filter bar** (Notifications, Bot replies, Follow-ups, Activity): one flat field on the band
  tint, sticky under the tabs, full width, no box. Left to right:
  1. Search (Notifications and Bot replies): a drawn magnifier, a clear button when there is
     text, "/" focuses it, Escape clears it. The field is a control, capped at 340px.
  2. Time scope: a segmented control (ARIA radiogroup, one tab stop, arrow keys move), the same
     four segments on Notifications, Bot replies and Follow-ups: 24h / 3d / 7d / 2w (2w = the
     whole retention window). The selected segment is accent on accent tint.
  3. State filters: toggle chips (`aria-pressed`, 999px radius). A pressed chip takes its role
     tint, its role ink and a drawn check mark, so it is never colour alone. Notifications: Asks
     you only, Hide done. Bot replies: Show silent, Hide done, Has follow-up. Follow-ups: Hide
     done, Running only, Agent only. Activity: Errors only.
  4. The tally ("7 of 365", read out as "Showing 7 of 365 runs") and the tab's action ("Fetch
     live from Slack") flush right.
  Controls are 36px high. Defaults: 24h on every tab, every toggle off.
- **Active filters:** a second line in the bar, shown only when something differs from the
  defaults: one removable accent chip per filter ("Asks you only ×", the × is drawn), then a
  "Clear all" text button for the tab. Removing the last chip moves focus to the first control of
  the bar. When Bot replies has older runs outside the loaded page, "N older runs not loaded ·
  Show older" sits at the end of this line.
- **No match:** "Nothing matches Asks you only + Search: foo." with a "Clear all" button, in
  place of the list. An empty scope without filters keeps its own sentence, naming the span
  ("No mentions reached the bot in the last 3 days.").
- **Mobile (640px or narrower):** the bar is three rows: search; the scope filling the width;
  "Filters (n)" (n = pressed toggles, `aria-expanded`) with the tally on its right. The button
  opens the toggle chips and the tab's action as further rows. Chips are 36px high there.
- **Remembered:** every filter and the active tab are kept in localStorage (`smw-filters`,
  version 2: one object per tab) and applied before the first fetch; the URL hash wins for the
  tab. A version 1 value (2.13.1) is migrated: "Today only" and the Window become the scope. A
  saved scope that no longer exists becomes the nearest one (Today -> 24h, 30 days / All -> 2w).
- **Status line** (right of the tabs): "Keeps 14 days · Page refreshed 09:12" when retention is
  on; its tooltip names the last clean-up and what it deleted, or its error.
- **Dividers**, strongest first. A group heading: 36px above, 8px below, a 1px rule in the edge
  colour. An item (notification row, bot-reply run, follow-up thread): a 1px rule with 20 to
  24px of space on both sides. Inside an item: hairlines in tight spacing (8 to 12px), so the
  item reads as one unit.
- **Head band:** the head line of a run or a follow-up thread sits on the band tint, full width,
  with the item rule on its top edge, so the start of each one shows when scrolling. It is a
  flat field: no border box, no radius, no shadow. Notification rows are short and have no band.
- **Notifications:** groups in this order, each newest first under a plain h3 heading with a
  count pill: "Follow up" (only when something has an open follow-up; follow tint), "Asks you"
  (ask tint), "Everything else". There are no eyebrow labels. Rows use fixed columns: a native
  checkbox ("Dealt with", accent colour), avatar and sender (600), source pills, text (serif),
  and one right-aligned line "14:19 · Open · Follow up" (time in ink-2, ink-2 separators, a link
  and a text button). The "Asks you" chip sits on its own line above the text and is left out
  under the "Asks you" heading. Identical messages from the same minute collapse into one row
  with a "sent twice" note (Open 1 / Open 2). "(no comment)" rows fold into one `<details>`
  line, and dealt-with rows into a second one, "Done (n)", at the end. Done rows drop to ink-2
  as a whole (sender, text, links) and their chips, pills and avatar to ink-2 on the mute tint;
  they are never struck through.
- **Mention text:** built from DOM nodes. Slack `<url|label>` and `<url>` links and bare https
  URLs become underlined links, `code` sits on the band tint, a ``` fence becomes a mono block on
  the band tint, and any run of blank lines is one paragraph break. Text is clamped to four
  lines; a "Show more" / "Show less" text button (aria-expanded) shows only when the clamp cuts
  something, and its state survives the refresh. Bot replies and follow-up answers are never
  clamped. "Reacted:" names the reaction without colons and without an emoji.
- **Disclosure:** every `<summary>` is ink-2 with a drawn marker, a 6px border triangle that
  turns 90 degrees when open. It is never a glyph.
- **Follow-up panel:** opens inline under the row text, set off by one hairline; the same panel
  everywhere. A "Your follow-up" label over a full-width text field, an "Include Slack thread
  and images" checkbox, then two buttons: "Ask" (outline in the info colour, info tint on hover,
  weight 600) and "Send to agent" (filled in the follow violet; the one filled control of the
  panel). One quiet line
  says what each does. The row's last 3 follow-ups follow as hairline-separated lines: time, a
  status word, the question, an "Open in Follow-ups" text button.
- **Follow-ups:** threads laid out like bot replies. Head line: "Dealt with" checkbox, an ASK
  (info) / AGENT (follow) / MIXED (mute) chip, time, a status chip (running in ok with a pulsing
  dot, answered / started in ok, failed in err), the turn count and a "Follow up" text button
  flush right. Then one quiet line: "From", the source's avatar, underlined link and pill and,
  when every turn had the same, the context ("thread: 6
  messages, 2 images"); then the resume command in mono on the band tint with a Copy text
  button (a "Session" line only when there is no resume command). Turns read as a conversation,
  oldest first: in a thread of several turns each starts with a small ink-2 line "14:22 ·
  answered"; the question is the UI sans at weight 600 (the user's words), the answer or final
  report the reading serif from light markdown. An empty question reads "Default instruction:
  work out what is being asked" in ink-2 regular. A hairline separates turns, with 22px above
  and 10px below; the head-to-first-turn gap is 8px with no hairline. The source link switches
  tab, scrolls to the source (smooth unless reduced motion is asked for) and gives it a static
  2px accent outline for 2 s. A done thread drops to ink-2 as a whole.
  An auto thread has the AUTO chip, then the kind in ink-2 ("omp review"); its "From" line lists
  every source that names the session; under it the targets as mute pills and the run count; its
  first turn reads "Started by the watcher: omp review session" in ink-2, then the final report.
  A failed sessions hook is one ink-2 line above the list.
- **Bot replies:** a date and model line, then the reply body rendered from light markdown
  (paragraphs, lists, inline code on the band tint, bold, underlined https and Slack
  `<url|label>` links). It is built from DOM nodes only, never innerHTML. A leading `[TAG]` is
  stripped from the text and shown as the Error word marker. The head line starts with the run's
  "Dealt with" checkbox and ends with a "Follow up" text button flush right; the follow-up panel
  opens under the reply. A done run drops its date, reply, links and markers to ink-2. A run's
  mentions sit in a `<details>` whose summary names the senders with their avatars ("2 mentions:
  Bob, Eve"), as Notifications rows with the same controls.
- **Activity:** counts as plain figures with labels, an "Errors only" toggle chip, and a hairline
  table whose outcome column is a chip. Status is always a word plus a colour, never colour alone.
- **States:** loading shows skeleton lines (2px radius), not spinners. Empty and error states are
  explicit sentences, never blank areas.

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
