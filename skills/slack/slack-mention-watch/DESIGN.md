---
name: slack-mention-watch dashboard
description: A low-glare "matte e-ink page" for watching Slack mentions, bot replies and the cron bot's state.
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
    hold: "#6f510f"
    ok: "#3f6247"
    err: "#8c3b2f"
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
    hold: "#d0a85a"
    ok: "#8db592"
    err: "#dc9585"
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
  caps:
    fontSize: "0.75rem"
    fontWeight: 600
    letterSpacing: "0.04em"
    textTransform: uppercase
rounded:
  control: "6px"
  code: "3px"
  skeleton: "2px"
spacing:
  side-desktop: "48px"
  side-mobile: "16px"
  breakpoint-mobile: "640px"
motion:
  state: "150ms ease-out"
  progress: "200ms ease-out"
  reduced: "none"
---

# slack-mention-watch dashboard: matte e-ink page

The page served by `scripts/dashboard.py`. It is a working tool (Operate mode) opened a few times a
day, often in the evening, so the whole system aims for low glare: it should read like an
e-reader page, with matte paper, soft ink and nothing shouting. It follows macOS light/dark through
`prefers-color-scheme`. There is no manual toggle.

This file documents this page only. The repo-root `DESIGN.md` covers the docs site.

## Colour

Both themes avoid `#000` and `#fff`. Dark mode is graphite, not near-black, and its ink is a warm
off-white at reduced luminance. Regions are told apart by flat tinted fields (paper, band, wash),
never by boxes or cards.

| Role | Light | Dark | Use |
|---|---|---|---|
| paper | #e9e6df | #2b2a27 | page ground |
| band | #e1ddd4 | #33322e | header band, raw-output and inline-code tint |
| wash | #dcd7cc | #3a3833 | hovered/focused row |
| rule | #cdc8bd | #47453f | 1px hairline dividers only |
| edge | #7d786d | #8a8579 | outlines of buttons and inputs |
| track | #817b6f | #807c72 | pause-progress track |
| ink / ink-2 | #2e2c29 / #5b574f | #d9d4c9 / #ada79b | text / secondary text |
| accent | #3d5a80 | #8fa9c9 | links, "Asks you" marker, focus ring |
| fill / on-fill | #3d5a80 / #f3f1ec | #3e5878 / #d9d4c9 | the one filled primary button |
| hold | #6f510f | #d0a85a | Paused state, progress fill and tick |
| ok | #3f6247 | #8db592 | Running state |
| err | #8c3b2f | #dc9585 | errors, Error marker |

In dark mode the primary fill is a deep slate with ink text instead of the pale accent. A pale fill
was the brightest area of the page and caused glare.

### Contrast (WCAG 2.x, computed from the tokens)

Light (on paper / band / wash):
- ink 11.17 / 10.27 / 9.70
- ink-2 5.77 / 5.30 / 5.01
- accent 5.67 / 5.21 / 4.92
- hold 5.89 / 5.42 / 5.12
- ok 5.53 / 5.08 / 4.80
- err 6.06 / 5.57 / 5.26
- edge 3.53 / 3.24 / 3.06 (UI boundary, 3:1)
- track 3.37 / 3.10 (sits on the band)
- on-fill on fill 6.26; on fill-hi 7.77

Dark (on paper / band / wash):
- ink 9.71 / 8.68 / 7.92
- ink-2 6.00 / 5.36 / 4.89
- accent 5.94 / 5.31 / 4.84
- hold 6.45 / 5.76 / 5.26
- ok 6.26 / 5.60 / 5.11
- err 5.93 / 5.30 / 4.84
- edge 3.90 / 3.49 / 3.18
- track 3.45 / 3.08
- on-fill on fill 4.95; on fill-hi 4.59

Every text pair passes AA 4.5:1, and every UI boundary passes 3:1. Hover on the dark primary only
goes one small step lighter, because a bigger step falls below 4.5:1.

## Type

- One system UI sans carries everything: chrome, state, tabs, labels and data. Body text is
  0.9375rem with line height 1.55.
- A system serif (Charter, Iowan Old Style, Georgia) is used only for mention text and bot-reply
  bodies, at 1rem with line height 1.5, so messages read like book text.
- Mono is used only for raw script output (live fetch) and inline code in replies. It is never
  decoration.
- Steps: 0.75rem caps (table heads, "Asks you"), 0.8125rem small text, 0.9375rem body and
  headings, 1rem reading text, and the 1.375rem/600 state sentence, which is the largest text on
  the page.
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
- **Pause-progress rule** (the signature): a 3px full-width track in `track`, filled with `hold` up
  to the elapsed share. A 2x9px `hold` tick marks the current point, so the rule reads as progress
  even near 0% or 100%. Labels: "Paused ..." on the left, time left in the centre, "Resumes ..." on
  the right (the centre label moves to its own row on mobile). The rule is hidden while running or
  when no resume is scheduled.
- **Tabs:** Notifications, Bot replies, Follow-ups, Activity, Reviews, each with a count in ink-2
  tabular numerals. They follow the ARIA tablist pattern, work from the keyboard, and keep their
  state in the URL hash. The active tab is ink at weight 600 with a 2px ink underline. On mobile,
  tabs have 10px horizontal padding so the focus ring clears the label. "Page refreshed HH:MM"
  sits at the right of the strip (the header's "Last check" is the bot's, not the page's).
- **Filter bar** (the same on Notifications, Bot replies, Follow-ups and Activity): one flat field
  on the band tint directly under the tabs, full width, no box. Groups in a fixed order: search
  (it takes the free width), scope (Window, Today only), state toggles (Show silent runs, Hide
  done, Errors only), then the tab's action ("Fetch live from Slack") flush right. A 1px rule
  separates the groups. Controls are 36px high (labels 44px on mobile) and labels sit right of
  their checkboxes with an 8px gap. At 640px or narrower each group takes its own row with a
  rule between rows.
- **Result line:** one small ink-2 line under the bar says what is shown and what is applied, in
  words: "Showing 7 of 365 runs · today only · done hidden". A "Reset filters" text button
  follows it when any filter on any tab differs from its default. Every filter and the active tab are
  kept in localStorage (`smw-filters`, one versioned JSON value) and applied before the first
  fetch; the URL hash wins for the tab.
- **Dividers**, strongest first. A group heading: 36px above, 8px below, a 1px rule in the edge
  colour. An item (notification row, bot-reply run, follow-up thread): a 1px rule with 20 to
  24px of space on both sides. Inside an item: hairlines in tight spacing (8 to 12px), so the
  item reads as one unit.
- **Head band:** the head line of a run or a follow-up thread sits on the band tint, full width,
  with the item rule on its top edge, so the start of each one shows when scrolling. It is a
  flat field: no border box, no radius, no shadow. Notification rows are short and have no band.
- **Notifications:** groups in this order, each newest first under a plain h3 heading with a
  count: "Follow up" (only when something has an open follow-up), "Asks you", "Everything else". There are
  no eyebrow labels. Rows use fixed columns: a native checkbox ("Dealt with", accent colour),
  sender (600), source (ink-2), text (serif), and one right-aligned line "14:19 · Open · Follow
  up" (time in ink-2, ink-2 separators, a link and a text button). The "Asks you" caps marker
  sits on its own line above the text and is left out under the "Asks you" heading. Identical
  messages from the same minute collapse into one row with a "sent twice" note (Open 1 / Open 2).
  "(no comment)" rows fold into one `<details>` line, and dealt-with rows into a second one,
  "Done (n)", at the end. Done rows drop to ink-2 as a whole (sender, text, links, markers) and
  are never struck through.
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
  and images" checkbox, then two buttons: "Ask" (outline in the accent colour, weight 600) and
  "Send to agent" (the filled primary; the one filled control of the panel). One quiet line
  says what each does. The row's last 3 follow-ups follow as hairline-separated lines: time, a
  status word, the question, an "Open in Follow-ups" text button.
- **Follow-ups:** threads laid out like bot replies. Head line: "Dealt with" checkbox, an ASK /
  AGENT / MIXED caps word, time, a status word (running in ink-2, answered / started in ok,
  failed in err), the turn count and a "Follow up" text button flush right. Then one quiet line
  with the underlined source link and, when every turn had the same, the context ("thread: 6
  messages, 2 images"); then the resume command in mono on the band tint with a Copy text
  button (a "Session" line only when there is no resume command). Turns read as a conversation,
  oldest first: in a thread of several turns each starts with a small ink-2 line "14:22 ·
  answered"; the question is the UI sans at weight 600 (the user's words), the answer or final
  report the reading serif from light markdown. An empty question reads "Default instruction:
  work out what is being asked" in ink-2 regular. A hairline separates turns, with 22px above
  and 10px below; the head-to-first-turn gap is 8px with no hairline. The source link switches
  tab, scrolls to the source (smooth unless reduced motion is asked for) and gives it a static
  2px accent outline for 2 s. A done thread drops to ink-2 as a whole.
- **Bot replies:** a date and model line, then the reply body rendered from light markdown
  (paragraphs, lists, inline code on the band tint, bold, underlined https and Slack
  `<url|label>` links). It is built from DOM nodes only, never innerHTML. A leading `[TAG]` is
  stripped from the text and shown as the Error word marker. The head line starts with the run's
  "Dealt with" checkbox and ends with a "Follow up" text button flush right; the follow-up panel
  opens under the reply. A done run drops its date, reply, links and markers to ink-2. A run's
  mentions sit in a `<details>` whose summary names the senders ("2 mentions: Bob, Eve"),
  as Notifications rows with the same controls. "Show silent runs", "Hide done" and "Today
  only" are plain checkboxes beside the search field.
- **Activity:** counts as plain figures with labels, an Errors only toggle, and a hairline table.
  Status is always a word plus a colour, never colour alone.
- **States:** loading shows skeleton lines (2px radius), not spinners. Empty and error states are
  explicit sentences, never blank areas.

## Motion

Motion is used only for state changes: 150ms ease-out on background, border, colour and focus, and
200ms on the progress width. There are no entrance animations. Under
`prefers-reduced-motion: reduce`, every transition is off.

## Browser surfaces

`::selection`, `caret-color`, `accent-color`, `scrollbar-color` and `:focus-visible` rings (2px
accent, 2px offset) all come from the palette.

## Bans in this world

- No `#000` or `#fff`, and no saturated full-width colour blocks.
- No boxes or cards: hairlines and tinted fields only.
- No colour-only status.
- No eyebrow or kicker labels, no gradient text, and no glyph or emoji icons.
- No coloured side stripes wider than 1px, and no hard offset shadows.
