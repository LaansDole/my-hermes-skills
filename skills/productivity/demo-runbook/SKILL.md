---
name: demo-runbook
description: "Use when asked for a runbook demo. Real runs, video, Pages."
version: 0.2.0
author: Do Le Long An (LaansDole), Hermes Agent
license: MIT
platforms: [macos, linux]
metadata:
  hermes:
    tags: [demo, runbook, walkthrough, screencast, video, captions, github-pages, cdp, headless-chrome]
    related_skills: []
---

# Demo Runbook Skill

Turns a working app feature into a demo package that a stranger can follow and watch:
a markdown runbook with real-run screenshots, ONE continuous captioned video of the runbook journey,
a `demo.html` page (video plus clickable runbook steps), and a GitHub Pages deploy of that page.
Every video frame shows a browser address bar with the live URL and the mouse pointer, so a viewer
always knows which page they are on and what is being clicked.
Everything shown comes from real runs; nothing is staged, mocked or forced. Proven on the
DynaClinic 3D demo (`templates/captions.example.json` and `templates/page.example.json` are that demo).

## When to Use

- "give me a runbook", "runbook demo", "record the whole workflow", "capture it in the UI", "deploy the demo to GitHub Pages".
- Re-recording after UI or model changes (the package must be regenerated, not patched).
- Don't use for: unit-level docs, slide decks (use a slides skill), or demos where the user wants scripted/mock output.

## Prerequisites

- Google Chrome (real Chrome renders WebGL/WebGPU; some automation browsers capture a blank canvas), `ffmpeg` with libx264.
- Python deps in a venv, with Hermes' own `PYTHONPATH` removed (it points at Hermes' packages, built for another Python, and breaks Pillow): `unset PYTHONPATH PYTHONHOME; python3 -m venv <tmp>/venv && <tmp>/venv/bin/pip install websocket-client Pillow`. The `unset` lasts for that `terminal` session; repeat it in a new one. Run every script below with `<tmp>/venv/bin/python3`.
- `gh` authenticated with push access, for the Pages deploy.
- The app's servers runnable locally; the model/provider env vars present (names only in docs, never values).
- Scripts in this skill: `scripts/cdp.py` (nav/eval/shot/click/clickel/type/typeinto/key/enter), `scripts/record_screencast.py`, `scripts/caption_video.py`, `scripts/build_demo_page.py`, `scripts/shots_widths.py`. Templates: `templates/record-journey.sh`, `templates/captions.example.json`, `templates/page.example.json`, `templates/demo.html`, `templates/pages.yml`. Structure: `references/runbook-structure.md`.

## Procedure

1. **Freeze the code first.** Finish and verify every code change (and stop any coding agent that runs its own servers on the same ports) before capturing. Done when: tests green, tree clean, no other process on the capture ports.
2. **Pick inputs per path.** For every route the demo must show (cheap path, normal path, escalation path), take an existing case known to take it; if none does, write a clearly labelled demo input and PRE-FLIGHT it headless through the same entry point (SDK/CLI). Never lower thresholds or script outputs to force a path. Done when: each scenario has an input file and a pre-flight result.
3. **Start servers and a sandbox browser.** Servers in the background with health checks; restart any backend started without auto-reload after code changes. Chrome: `"<chrome>" --headless=new --remote-debugging-port=9333 --user-data-dir=<fresh dir> --no-first-run --window-size=1600,1000 about:blank`. Done when: health checks return 200 and a first `cdp.py shot` is not blank.
4. **Write the runbook** at `docs/<feature>/runbook/README.md` following `references/runbook-structure.md`, with stills captured per scenario (`cdp.py shot` during a run). Done when: every number quoted is traceable to a run output file.
5. **Record the journey.** Copy `templates/record-journey.sh`, fill the steps in runbook order (one `log` line per runbook step; sleeps sized for a viewer to read, taken from the step-2 pre-flight runtimes). Every click goes through `cdp.py clickel`/`click` (the template's `click_text` already does): the recorder logs real mouse events to `frames/pointer.txt` and the URL of every frame to `frames/times.txt`, and a JS `.click()` is invisible to it. With `SKILL_SCRIPTS=<skill_dir>/scripts PY=<tmp>/venv/bin/python3 APP_URL=<url>`, run `bash record-journey.sh <dir> shots` first (stills, and a dry run that catches dead selectors; it performs the steps for real), reset the app state, then record once with `bash record-journey.sh <dir>`. Done when: `frames/times.txt` and `frames/pointer.txt` exist (one `down` line per scripted click), `steps.log` lists every step, the backend shows exactly one run per scenario for the recording pass.
6. **Write captions.** Copy `templates/captions.example.json`. One caption per runbook step and per meaningful backend event: `at` = wall time from `steps.log` or the backend log (node entry, route, result), `label` = runbook step id, `line1`/`line2` = what is on screen, quoting the run's own numbers; `chapter` starts a chapter; `list` = short label for the page's step list. Check every quoted number against the run's output files. Done when: no caption states a value you have not seen in an output file.
7. **Render and frame-check.** `terminal(command="<tmp>/venv/bin/python3 <skill_dir>/scripts/caption_video.py <frames> captions.json <out>")`. It paints the address bar (live URL, SPA route changes included), the pointer (glides to each click, blue ring on press) and the caption on every frame, and refuses frames recorded without URL or pointer logs (re-record those). Then extract a frame at each caption's video time (`ffmpeg -ss`) and look at them (`vision_analyze`). Auto-opening result modals often appear BEFORE the scripted click; move those captions to the real appearance time. Done when: sampled frames match their captions, each shows the address bar with the page's URL, and the pointer sits on the element each click step names.
8. **Build the page.** Copy `templates/page.example.json`, fill title/subtitle/evidence table/run commands (repo-relative, no machine-local paths, link `.md` files by GitHub blob URL), then `python3 scripts/build_demo_page.py page.json <out> docs/<feature>/runbook/demo.html`, and copy the MP4 next to it. Check layout with `scripts/shots_widths.py` at 1871, 1440, 1280 and 390 px, and test seeking over `file://`. Done when: no early line breaks or overflow, and a step click seeks to its time and highlights it.
9. **Deploy.** Copy `templates/pages.yml` to `.github/workflows/pages.yml` (set `DEMO_DIR` and branches). Enable Pages for Actions with `gh api -X POST repos/<o>/<r>/pages -f build_type=workflow`; if deploying from a non-default branch, add it: `gh api -X POST repos/<o>/<r>/environments/github-pages/deployment-branch-policies -f name=<branch> -f type=branch`. Push, then watch the run with `gh run watch <id> -R <o>/<r>`. Done when: the run succeeds, the live URL returns 200 with the page title, the MP4 returns `accept-ranges: bytes`, and a chapter click seeks in real Chrome.
10. **Report.** Live URL, what the video shows per scenario, the variance table for model-driven paths, and what is not fixed. Done when: the user can follow the link and the runbook alone.
11. **Delete the local demo files, only AFTER delivery is verified.** Delivery is verified when step 9's checks passed (run green, live URL 200 with the title, MP4 `accept-ranges: bytes`), or, for a ticket, when the tracker returned an attachment id for the MP4 and the runbook zip. Then delete every local video demo file this run created: rendered and captioned MP4s outside the repo, `frames/`, extracted check frames, zips, capture dirs under `/tmp` or `/private/tmp`, working copies under `~/.hermes/cache/<project>-dispatches/`, the fresh Chrome `--user-data-dir` (check `pgrep -f <dir>` is empty first) and any demo venv. Before deleting, print the list with sizes. Keep: the MP4 and `demo.html` committed under `docs/<feature>/runbook/` (Pages serves those), the runbook `README.md`, and anything the user said to keep. If the deploy or attachment failed or cannot be verified, delete nothing and say which files remain and why. Done when: the report lists each deleted path with its size and the total freed, and `ls` on the deleted paths returns no such file.

## Pitfalls

- **Real runs only, and say how often.** When a model-driven path (an escalation, a switch) does not fire on a re-run, do not retry until it does. Explain why from the run outputs, keep earlier real captures with their commit, and publish the rate over all runs.
- **Stale browser state.** Apps that persist config in localStorage keep old values (an old default model) in the user's browser forever; a fresh capture profile will not reproduce it. Reproduce by seeding the old stored shape, and fix with a store version/migration plus a resync from the backend.
- **Timing.** Switch log panels to their live view BEFORE starting a run; completion modals open by themselves and cover the screen afterwards. Insert text once, screenshot, then send Enter separately (insert-plus-Enter helpers duplicate input when called twice).
- **Clicks that do nothing.** Radix/headless-UI menus open on pointerdown, so a JS `.click()` misses them and never moves the painted pointer. Use `cdp.py clickel '<js expr>'` (real mouse events at the element's centre). Clicks inside iframes are not logged, so the pointer stays put.
- **Typed text that React ignores.** Setting `input.value` from JS skips React state. Use `cdp.py typeinto '<css>' '<text>'`.
- **Secrets in the address bar.** The full URL, query string included, is painted into the video. Sign in before recording, and never record a page whose URL holds a token or magic link.
- **Moving targets.** Under Vite dev, page code can import the app's live store modules (`await import("/<base>/src/.../store.ts")`) to select or reset; better still, add a real UI entry button and use it.
- **Approval prompts.** A one-shot `execute_code` screenshot loop can sit on an approval prompt the user never sees; run capture loops as shell scripts through `terminal`.
- **ffmpeg quirks.** Some builds lack `drawtext`/`subtitles`; `caption_video.py` draws with Pillow instead. Concat lists need absolute paths. Cap idle gaps (`max_gap`, default 4 s) and say so on the page.
- **Testing the page.** Python's `http.server` has no Range support, so video seeking fails there; test over `file://` or the live site.
- **Disk cleanup.** Demo rounds left 4.3 GB in `~/.hermes/cache/dynaclinic-dispatches` and 2.4 GB in `/private/tmp` and `.superpowers/recordings`. Step 11 is not optional; deleting before the live URL or attachment id is confirmed loses the only copy.
- **Publishing.** Pages serves `.md` as raw text: link the runbook by GitHub blob URL. Remove `max-width` caps on header text (early line breaks on wide screens). `gh run list` in a fork defaults to the upstream repo: pass `-R owner/repo`.

## Verification

- [ ] Runbook: every scenario has real screenshots, quoted live outputs, and a variance row if its path is model-driven
- [ ] Video: every frame has the address bar with the current URL and the pointer; the pointer lands on each clicked element
- [ ] Video: one continuous take, captions checked against sampled frames, edit rule stated
- [ ] Page: steps generated from `steps.json`, no unfilled placeholders, clean at 1871/1440/1280/390 px, seek works over `file://`
- [ ] No machine-local paths, secrets or env values in anything published
- [ ] Pages run green, live URL 200 with the title, MP4 `accept-ranges: bytes`, chapter seek works live
- [ ] Local demo files (MP4 copies, frames, zips, /tmp and cache capture dirs, capture Chrome profile) deleted only after the live Pages checks or attachment ids were confirmed; deleted paths and sizes reported
