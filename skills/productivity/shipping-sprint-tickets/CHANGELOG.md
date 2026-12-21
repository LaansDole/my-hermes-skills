# Changelog — shipping-sprint-tickets

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Bump `version:` in SKILL.md and add a matching section; the release workflow publishes it.

## [1.0.0] - 2026-12-21

- Ships the user's in-progress sprint tickets unattended: one clarifying gate, then plan, implement in worktrees, review, PR against the integration branch, and a demo video attached to each ticket. Nothing is merged.
- Single-ticket mode: naming one ticket gives one TODO list for it, and the local stack is stopped after the demo without asking.
- `scripts/stack-queue.sh` queues parallel agent sessions for the shared local stack, so only one records a demo at a time. Waiting sessions resume when the holder releases; crashed sessions drop out. Queue file: `STACK_QUEUE_DB` (default `~/.local/state/stack-queue/queue.db`). Needs `sqlite3`.
