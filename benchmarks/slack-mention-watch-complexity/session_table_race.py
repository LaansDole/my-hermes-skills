#!/usr/bin/env python3
"""Can two writers of the review session table lose a row? Runs review_spawn.py's own code with a
fake launcher and a temp file: no agent, no Slack, no GitHub, nothing under ~/.hermes.

`review_spawn.process` (the cron tick) and `review_spawn.followup` (a child of the dashboard) each
read the table, start an agent, then write the whole table back. Here the second writer runs while
the first is starting its agent, which in real use takes up to 30 s.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

for key in [k for k in os.environ if k.startswith(("SLACK_", "HERMES_", "TYPESAFE_"))]:
    del os.environ[key]  # settings of this machine must not leak in
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills/slack/slack-mention-watch/scripts"))
import review_spawn as rs  # noqa: E402

BLOCK = ("### Mention 1 -- #dev -- from Ann at Fri 2026-01-02 10:00\n"
         "Mention: please review https://github.com/acme/app/pull/7")


def followup(key, session, launcher=None):
    return rs.followup({"key": key, "block": "a notification", "note": "look"},
                       launcher=launcher or (lambda *a, **k: session))


def table(path):
    return sorted(e["session"] for e in json.loads(Path(path).read_text()).values())


def main():
    with tempfile.TemporaryDirectory() as d:
        os.environ.update(HERMES_DOTENV=os.devnull, SLACK_REVIEW_AGENT="omp",
                          SLACK_REVIEW_WORKDIR=d)

        def fresh(name):
            os.environ["SLACK_REVIEW_STATE"] = path = os.path.join(d, name)
            return path

        path = fresh("one-after-the-other.json")
        followup("first-key-1", "session-a")
        followup("second-key", "session-b")
        print("one after the other:          ", table(path))

        path = fresh("two-followups.json")

        def slow(*a, **k):
            followup("second-key", "session-b")
            return "session-a"
        followup("first-key-1", "session-a", slow)
        print("follow-up during a follow-up: ", table(path))

        path = fresh("tick.json")

        def spawner(block, targets, now):
            followup("second-key", "session-b")
            return "session-a"
        rs.process("NEW MENTIONS: 1\n\n" + BLOCK, spawner=spawner, checker=lambda t: None)
        print("follow-up during a cron tick: ", table(path))


if __name__ == "__main__":
    main()
