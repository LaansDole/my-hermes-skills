---
name: shipping-sprint-tickets
description: Use when asked to work through, implement, or ship the user's in-progress tickets in the active sprint, or one named ticket (e.g. "ship PROJ-123"), unattended, with PRs against the integration branch and demo videos attached to the tickets; also when another agent session holds the shared local dev stack and a demo must wait for it.
version: 1.0.0
author: Do Le Long An (LaansDole), Hermes Agent
license: MIT
platforms: [macos, linux]
metadata:
  hermes:
    tags: [jira, sprint, tickets, pull-requests, demo, unattended, subagents, parallel-sessions, queue]
    related_skills: [demo-runbook]
---

# Shipping Sprint Tickets

Run in-progress tickets from plan to PR to demo, fully unattended.

Fill these from the project's own instructions file before starting: the **tracker skill** (reads/updates tickets), the **in-progress status** name, the **integration branch** PRs target, the **conventions skills** per repo, and the **local-setup skill** that starts the dev stack and lists its ports.

## Mode

| Request | Mode |
|---|---|
| Names exactly one ticket key, or the sprint query returns one ticket | **Single** — one TODO list for that ticket, implement in this session (no per-ticket fan-out), release the stack after the demo (TODO 7). |
| Otherwise | **Sprint** — one subagent per ticket. |

## Gate: clarify first

Before running anything unattended:

1. Fetch the ticket(s) (TODO 1) and restate the TODOs in your own words.
2. Ask every clarifying question in one batch (ambiguous tickets, which repos each touches, demo expectations, anything blocking).
3. Once answered, reply exactly: **"I am ready to run fully unattended"** — then run without further check-ins.

## TODOs (one todo per item; per ticket in Sprint mode)

1. **Fetch** — with the tracker skill. Single: fetch that key. Sprint: `sprint in openSprints() AND status = "<in-progress status>" AND assignee = currentUser()` (adapt to the tracker).
2. **Plan** — write an implementation plan per ticket (`writing-plans`).
3. **Implement** — worktree under `<repo>/.worktrees/<branch>/`, branched from the integration branch. Name the repo's conventions skills in each subagent's task. Sprint: one subagent per ticket (`subagent-driven-development`).
4. **Review** — `requesting-code-review` per ticket; address findings.
5. **PR** — open a PR **against the integration branch** per ticket; attach its URL to the ticket.
6. **Demo** — acquire the stack (below), then run `demo-runbook` one ticket at a time; attach **only the demo video**.
7. **Release** — Single: stop the stack, then release the queue row; no question to the user. Sprint: release the queue row after the last demo.

## Shared stack queue

Parallel sessions running this skill share one local stack (app servers, webhook forwarder, mail catcher, seed data). `scripts/stack-queue.sh` keeps a FIFO of agent sessions in a SQLite file (`STACK_QUEUE_DB`, default `~/.local/state/stack-queue/queue.db`); the head row owns the stack, and rows of dead session processes drop out. Inside omp it reads the session id and pid itself; elsewhere set `STACK_QUEUE_SESSION` and `STACK_QUEUE_PID`. Requires `sqlite3`.

| Step | Command |
|---|---|
| Before TODO 6 | `bash <skill dir>/scripts/stack-queue.sh acquire <ticket>` as an **async** `bash` call with a 1-hour timeout. It prints `WAITING behind: …` and returns `ACQUIRED` once this session is head, then writes a claim file (`STACK_QUEUE_CLAIM`) naming this session as stack owner. While waiting, finish other TODOs or end the turn; the result starts the next one. |
| Stop the stack (Single) | Kill every app server the demo used (`lsof -ti:<port> \| xargs -r kill` per port from the local-setup skill), the webhook forwarder, and your capture services and browser. Shared containers (databases, mail catcher, object storage) stay up. This replaces any shutdown question the local-setup skill asks. |
| After the last demo, or when the run ends early | `bash <skill dir>/scripts/stack-queue.sh release` — always, on success, failure or blocker, or every waiting session stalls. |
| Who holds it | `bash <skill dir>/scripts/stack-queue.sh status` |

Until `ACQUIRED`, this session and its subagents never start, stop or restart the app servers or forwarder, and never change mail-catcher or database data. A held stack means wait, not skip: the demo is never reported as blocked because another session is recording.

## Hard rules

| Rule | Detail |
|---|---|
| Never merge | Nothing into the integration or release branch. PRs stay open. |
| PR base | Always the integration branch. |
| Demo attachments | Video file only — no runbooks, captions, screenshots, zips, or scripts. |
| Demos are sequential | One demo at a time on this machine, enforced by the queue. |
| Unattended after the gate | No mid-run questions, including the stack shutdown question; resolve with repo/tool context, record assumptions in the PR description. |

## Final report

Per ticket: key, PR URL, review outcome, demo attached (yes/no), blockers. Last line: `stack-queue.sh status` output showing this session's row gone.
