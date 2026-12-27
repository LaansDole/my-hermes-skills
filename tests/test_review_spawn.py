#!/usr/bin/env python3
"""Tests for skills/slack/slack-mention-watch/scripts/review_spawn.py (no network, no real agents).

Run:  python3 -m unittest -v tests.test_review_spawn
"""

import base64
import fcntl
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from datetime import datetime
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "skills/slack/slack-mention-watch/scripts/review_spawn.py"
_spec = importlib.util.spec_from_file_location("review_spawn_under_test", SCRIPT)
rs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rs)

HEADER = "NEW MENTIONS: 2   (watched user: @sam)   now: Fri 2026-11-06 10:30 +07"
B1 = "\n".join([
    "### Mention 1 -- #dev -- from Bob at Fri 2026-11-06 10:20",
    "Permalink: https://x.slack.com/archives/C1/p123?thread_ts=1.2",
    "Mention: @sam can you review <https://github.com/acme/api/pull/812|#812> for ABC-401?",
    "Reacted: :eyes:",
    "Thread (3 messages):",
    "[Fri 11-06 10:18] Bob: ABC-400 is ready",
    "    continuation lines are indented 4 spaces",
])
B2 = "\n".join([
    "### Mention 2 -- #qa -- from Eve at Fri 2026-11-06 10:25",
    "Mention: @sam please take a look at ABC-77",
    "    second line",
    "(thread context unavailable: ratelimited)",
])
SAMPLE = HEADER + "\n\n" + B1 + "\n\n" + B2 + "\n"
TICKET_RE = r"\b[A-Z][A-Z0-9]+-\d+\b"
WORKDIR = os.path.expanduser("~/code")
SUCCESS_LINE = "review: S1 (acme/api#812, ABC-401) -> cd ~/code && omp --resume S1"
ENV_KEYS = ("SLACK_REVIEW_AGENT", "SLACK_REVIEW_WORKDIR", "SLACK_REVIEW_MODEL",
            "SLACK_REVIEW_EFFORT", "SLACK_REVIEW_CMD", "SLACK_REVIEW_MAX_SPAWNS",
            "SLACK_REVIEW_TICKET_RE", "SLACK_REVIEW_INSTRUCTIONS", "SLACK_REVIEW_ID_TIMEOUT",
            "SLACK_REVIEW_GH_LOGIN", "JIRA_URL", "JIRA_EMAIL", "JIRA_TOKEN",
            "SLACK_REVIEW_JEV", "SLACK_REVIEW_JEV_MIN", "TYPESAFE_API_KEY", "SLACK_REVIEW_DAYS",
            "SLACK_REVIEW_GUARD", "SLACK_REVIEW_GUARD_DIR")
with open(Path(__file__).resolve().parent / "fixtures_review_intent.json") as _f:
    FX = json.load(_f)  # anonymised real digest blocks: review asks and look-alikes
A, B = "a" * 40, "b" * 40  # PR head revs
PR812 = "acme/api#812"


def entry(sid, at, agent="omp", rev=None, pid=None, **kw):
    """A session-table entry as process() records it."""
    return dict({"session": sid, "agent": agent, "created": at, "last_run": at, "runs": 1,
                 "rev": rev, "pid": pid, "pending": []}, **kw)


def dead_pid():
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def rev_checker(rev, reasons=None):
    """Checker that reports `rev` as every PR's head commit, like check_target via gh."""
    def check(t):
        if "#" in t and rev:
            rs.HEAD_REVS[t] = rev
        return (reasons or {}).get(t)
    return check


class Env(unittest.TestCase):
    """Isolated env: tmp state/spawn dirs, no dotenv file, gh unreachable, omp + tickets on."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state.json")
        self.dir = os.path.join(self.tmp, "spawns")
        env = {"SLACK_REVIEW_STATE": self.state, "SLACK_REVIEW_DIR": self.dir,
               "HERMES_DOTENV": os.path.join(self.tmp, "no.env"),
               "SLACK_REVIEW_GH": "/nonexistent/gh",  # missing binary fails open
               "SLACK_REVIEW_AGENT": "omp", "SLACK_REVIEW_WORKDIR": WORKDIR,
               "SLACK_REVIEW_TICKET_RE": TICKET_RE,
               "SLACK_REVIEW_JEV_LOG": os.path.join(self.tmp, "jev.jsonl")}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        for k in ENV_KEYS:
            if k not in env:
                os.environ.pop(k, None)
        rs._gh_login.cache_clear()
        rs.LAUNCHED.clear()
        rs.LOGS.clear()


# Parsing --------------------------------------------------------------------

class ParseTest(unittest.TestCase):
    def test_roundtrip_sample(self):
        header, blocks = rs.parse(SAMPLE)
        self.assertEqual(header, HEADER)
        self.assertEqual(blocks, [B1, B2 + "\n"])
        self.assertEqual(rs.assemble(header, blocks), SAMPLE)

    def test_no_blocks(self):
        t = '{"wakeAgent": false}\n'
        self.assertEqual(rs.parse(t), (t, []))
        self.assertEqual(rs.assemble(*rs.parse(t)), t)

    def test_empty_message_line_stays_in_block(self):
        b = B1 + "\n[Fri 11-06 10:19] Bob: para one\n    \n    para two"
        t = HEADER + "\n\n" + b + "\n\n" + B2
        header, blocks = rs.parse(t)
        self.assertEqual(blocks, [b, B2])
        self.assertEqual(rs.assemble(header, blocks), t)


class TargetsTest(Env):
    def test_sample(self):
        self.assertEqual(rs.targets(B1), ["acme/api#812", "ABC-401", "ABC-400"])
        self.assertEqual(rs.targets(B2), ["ABC-77"])

    def test_ticket_regex_off_by_default(self):
        os.environ.pop("SLACK_REVIEW_TICKET_RE")
        self.assertEqual(rs.targets(B1), ["acme/api#812"])
        self.assertEqual(rs.targets(B2), [])

    def test_dupes_suffix_and_ignored(self):
        b = ("ABC-1 ABC-1 https://GitHub.com/a/b.c/pull/9/files "
             "https://github.com/a/b.c/pull/9 https://github.com/a/b/issues/3 "
             "https://github.com/a/b ABC- abc-5")
        self.assertEqual(rs.targets(b), ["ABC-1", "a/b.c#9"])

    def test_max_five(self):
        b = " ".join(f"ABC-{i}" for i in range(8))
        self.assertEqual(rs.targets(b), [f"ABC-{i}" for i in range(5)])


class EligibleTest(Env):
    def test_rules(self):
        self.assertTrue(rs.eligible(B1))
        self.assertTrue(rs.eligible(B2))  # no Reacted line
        for r in (":eyes: (dry run, not sent)", "failed (ratelimited)"):
            self.assertTrue(rs.eligible(B1.replace(":eyes:", r)), r)
        for r in ("none (already replied)", "none (already reacted)", ":raised_hands:",
                  ":raised_hands: (dry run, not sent)", ":memo:", ":memo: (dry run, not sent)"):
            self.assertFalse(rs.eligible(B1.replace(":eyes:", r)), r)
        self.assertFalse(rs.eligible("### Mention 1 -- x\nMention: hi\nReacted: :eyes:"))


class IntentTest(Env):
    POS = ("can you review <https://github.com/o/r/pull/1|#1>?", "PTAL", "ptal when free",
           "pls re-review, I pushed fixes", "please review the auth change",
           "Hi, help me to review this", "could you take a look at ABC-1",
           "have a quick look when free", "Could you verify it on staging?",
           "would you approve this", "review this PR when you can", "re-review the fix pls",
           "<https://github.com/o/r/pull/1> ?", "<https://github.com/o/r/pull/9> check pls",
           "Hi could you help to review the hotfix?", "Could you review this one ?",
           "Can you check this?", "could you test it on staging", "can you check on staging",
           "could you verify the fix", "can you test the build pls", "can you check the PRs",
           "please check the pull request", "Could you review it so I can merge?")
    NEG = ("Review to move:\n◦ To dev → In dev",
           "Could you update the list based on what we discussed @sam",
           "Could you edit message to include today’s tickets in the section What i do: @sam",
           "could you edit your message", "can you edit the message?",
           "I reviewed with comment", "it is in review", "No need ticket for “Admin sidebar” @sam",
           "What are the items should be done today?", "thanks for abc-77",
           "Review items in the doc before standup",
           "deploy tomorrow, what items? <https://example.atlassian.net/browse/ABC-1|x>",
           "<https://github.com/o/r/pull/3> merged, see "
           "<https://x.slack.com/archives/C1/p1?thread_ts=1.2|thread>",
           "@sam There are many tickets in review, I’ve commented in some of them. Can you "
           "check and assign the remaining ones so I can review?",
           "Can you check and assign them?", "could you test and deploy it",
           "Could you assign ABC-1 so I can review?", "can you move it, then we will review",
           "pls move the tickets in review", "Could you assign ABC-2 so that I'll review it",
           "would you approve ABC-3",  # approve needs an object word, a bare key is not one
           "<https://github.com/o/r/pull/4> looks good to me",  # request words are whole words
           "<https://github.com/o/r/pull/5> reviewed, testing done")

    def block(self, mention):
        """The thread asks for a review too: only the Mention text may count."""
        return ("### Mention 1 -- #x -- from B at T\nMention: " + mention.replace("\n", "\n    ")
                + "\nReacted: :eyes:\nThread (2 messages):\n[T] B: could you review ABC-9 pls"
                + "\n[T] B: " + mention.split("\n")[0])

    def test_phrases_mention_only(self):
        for m in self.POS:
            self.assertTrue(rs.review_intent(self.block(m)), m)
        for m in self.NEG:
            self.assertFalse(rs.review_intent(self.block(m)), m)

    def test_fixture(self):
        for name, b in FX["negatives"].items():
            self.assertIsNone(rs.review_intent(b), name)
        for name, p in FX["positives"].items():
            self.assertTrue(rs.review_intent(p["block"]), name)
            self.assertEqual(rs.scoped_targets(p["block"]), p["targets"], name)

    def test_scoped_targets(self):
        self.assertEqual(rs.scoped_targets(B1), ["acme/api#812", "ABC-401"])  # not ABC-400
        self.assertEqual(rs.scoped_targets(B2), ["ABC-77"])
        root = ("### M\nMention: could you review this?\nReacted: :eyes:\nThread (3 messages):\n"
                "[T] Bob: root\n    links ABC-5\n[T] Bob: ABC-6 too\n[T] Eve: could you review this?")
        self.assertEqual(rs.scoped_targets(root), ["ABC-5"])  # root continuation counts
        self.assertEqual(rs.scoped_targets(root.replace("links ABC-5", "no key")), [])


# Target checks --------------------------------------------------------------

def fake_bin(tmp, name, out, rc=0):
    """Executable that records argv to <tmp>/<name>-argv and prints `out`."""
    data = os.path.join(tmp, name + ".out")
    with open(data, "w") as f:
        f.write(out)
    path = os.path.join(tmp, name)
    with open(path, "w") as f:
        f.write("#!/bin/sh\n" + f'printf "%s\\n" "$@" >> "{tmp}/{name}-argv"\n'
                + f'if [ "$1" = api ]; then echo Sam; exit 0; fi\ncat "{data}"\nexit {rc}\n')
    os.chmod(path, 0o755)
    return path


def pr_json(state="OPEN", decision="", reviews=(), commits=("2025-11-28T17:02:02Z",), oid=None):
    return json.dumps({
        "state": state, "reviewDecision": decision,
        "reviews": [{"author": {"login": a}, "state": "COMMENTED", "submittedAt": s}
                    for a, s in reviews],
        "commits": [{"committedDate": c, "oid": "x"} for c in commits], "headRefOid": oid})


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class CheckTargetTest(Env):
    PR = "acme/web#471"

    def gh(self, out, rc=0):
        os.environ["SLACK_REVIEW_GH"] = fake_bin(self.tmp, "gh", out, rc)

    def test_gh_state_and_decision(self):
        os.environ["SLACK_REVIEW_GH_LOGIN"] = "sam"
        for out, want in ((pr_json("MERGED", "APPROVED"), "merged"),
                          (pr_json("CLOSED"), "closed"),
                          (pr_json(decision="APPROVED"), "approved"),
                          (pr_json(decision="REVIEW_REQUIRED"), None)):
            self.gh(out)
            self.assertEqual(rs.check_target(self.PR), want, out)
        with open(os.path.join(self.tmp, "gh-argv")) as f:
            self.assertEqual(f.read().split("\n")[:7], [
                "pr", "view", "471", "-R", "acme/web", "--json",
                "state,reviewDecision,reviews,commits,headRefOid"])

    def test_head_rev_remembered(self):
        rs.HEAD_REVS.clear()
        self.gh(pr_json(oid=B))
        self.assertIsNone(rs.check_target(self.PR))
        self.assertEqual(rs.HEAD_REVS, {self.PR: B})
        self.gh(pr_json("MERGED", oid=A))
        self.assertEqual(rs.check_target(self.PR), "merged")
        self.assertEqual(rs.HEAD_REVS, {self.PR: A})

    def test_reviewed_by_you(self):
        os.environ["SLACK_REVIEW_GH_LOGIN"] = "sam"
        commits = ("2025-11-28T10:00:00Z", "2025-11-28T17:02:02Z")
        for reviews, want in (
                ([("sam", "2025-11-28T17:02:02Z")], "already reviewed by you"),
                ([("Sam", "2025-11-29T01:00:00Z")], "already reviewed by you"),
                ([("sam", "2025-11-28T17:02:01Z")], None),  # before last commit
                ([("bob", "2025-11-29T01:00:00Z")], None),
                ([("sam", None)], None)):  # pending review
            self.gh(pr_json(reviews=reviews, commits=commits))
            self.assertEqual(rs.check_target(self.PR), want, reviews)

    def test_login_from_gh_api(self):
        self.gh(pr_json(reviews=[("sam", "2025-11-29T01:00:00Z")]))
        self.assertEqual(rs.check_target(self.PR), "already reviewed by you")
        with open(os.path.join(self.tmp, "gh-argv")) as f:
            self.assertIn("api\nuser\n--jq\n.login\n", f.read())

    def test_gh_fail_open(self):
        os.environ["SLACK_REVIEW_GH_LOGIN"] = "sam"
        self.assertIsNone(rs.check_target(self.PR))  # missing binary
        for out, rc in ((pr_json("MERGED"), 1), ("not json", 0), ("[1]", 0), ("{}", 0)):
            self.gh(out, rc)
            self.assertIsNone(rs.check_target(self.PR), out)

    def test_ticket_without_jira_creds_not_checked(self):
        with mock.patch("urllib.request.urlopen") as u:
            self.assertIsNone(rs.check_target("ABC-402"))
        u.assert_not_called()

    def test_jira(self):
        os.environ.update(JIRA_URL="https://jira.example.com/", JIRA_EMAIL="me@example.com",
                          JIRA_TOKEN="tok")

        def st(name, key):
            return json.dumps({"fields": {"status": {"name": name,
                                                     "statusCategory": {"key": key}}}}).encode()
        reqs = []
        for body, want in ((st("Done", "done"), "done (Done)"),
                           (st("In Dev", "indeterminate"), None),
                           (b"<html>", None), (b'{"fields": null}', None), (None, None)):
            def fake(req, timeout=None, body=body):
                reqs.append(req)
                if body is None:
                    raise OSError("offline")
                return FakeResp(body)
            with mock.patch("urllib.request.urlopen", fake):
                self.assertEqual(rs.check_target("ABC-402"), want, body)
        req = reqs[0]
        self.assertEqual(req.full_url,
                         "https://jira.example.com/rest/api/2/issue/ABC-402?fields=status")
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.get_header("Authorization"),
                         "Basic " + base64.b64encode(b"me@example.com:tok").decode())


# Annotation and state -------------------------------------------------------

class AnnotateTest(unittest.TestCase):
    def test_after_reacted(self):
        out = rs.annotate(B1, "X").split("\n")
        self.assertEqual(out[3:5], ["Reacted: :eyes:", "X"])

    def test_after_mention_continuations(self):
        out = rs.annotate(B2 + "\n", "X")
        self.assertEqual(out, "\n".join([
            "### Mention 2 -- #qa -- from Eve at Fri 2026-11-06 10:25",
            "Mention: @sam please take a look at ABC-77",
            "    second line",
            "X",
            "(thread context unavailable: ratelimited)",
        ]) + "\n")

    def test_mention_last_line(self):
        self.assertEqual(rs.annotate("### M\nMention: a\n    b\n", "X"),
                         "### M\nMention: a\n    b\nX\n")


class StateTest(Env):
    def test_missing_and_corrupt(self):
        self.assertEqual(rs.load_state(self.state, 1000), {})
        with open(self.state, "w") as f:
            f.write("{nope")
        self.assertEqual(rs.load_state(self.state, 1000), {})

    def test_save_prune_mode(self):
        now = 100 * 86400.0
        rs.save_state(self.state, {"ABC-1": entry("a", now - 31 * 86400),
                                   "ABC-2": entry("b", now - 29 * 86400, rev=A)})
        self.assertEqual(stat.S_IMODE(os.stat(self.state).st_mode), 0o600)
        self.assertEqual(rs.load_state(self.state, now),
                         {"ABC-2": entry("b", now - 29 * 86400, rev=A)})

    def test_migrates_old_shape(self):
        now = 100000.0
        with open(self.state, "w") as f:  # pre-2.7: {target: {session, at}}, 24 h dedupe
            json.dump({"ABC-1": {"session": "a", "at": now - 90000.0}, "ABC-2": 3,
                       "ABC-3": {"at": 1.0}, "ABC-4": {"session": "", "at": now}}, f)
        self.assertEqual(rs.load_state(self.state, now),
                         {"ABC-1": entry("a", now - 90000.0, agent=None)})
        with open(self.state, "w") as f:
            f.write("[1]")
        self.assertEqual(rs.load_state(self.state, now), {})

    def test_default_path(self):
        os.environ.pop("SLACK_REVIEW_STATE")
        self.assertEqual(rs.state_path(),
                         os.path.expanduser("~/.hermes/scripts/.slack-review-spawn.json"))

    def test_dotenv_config(self):
        os.environ.pop("SLACK_REVIEW_STATE")
        with open(os.environ["HERMES_DOTENV"], "w") as f:
            f.write("SLACK_REVIEW_STATE=/tmp/x.json\n")
        self.assertEqual(rs.state_path(), "/tmp/x.json")


# Brief ----------------------------------------------------------------------

class BriefTest(Env):
    def test_contents(self):
        b = rs.build_brief(B1, ["acme/api#812", "ABC-401"])
        for s in (B1, "acme/api#812", "ABC-401", "READ ONLY", "P0", "P1", "No P0/P1 findings",
                  "gh pr diff", "gh pr checks", "git fetch", "NEVER edit", "push", "approve",
                  "Never post to Slack", "file:line"):
            self.assertIn(s, b)
        self.assertNotIn("Additional instructions", b)
        self.assertNotIn("gh api", b)  # claude may not run it; the gh guard only allows GET

    def test_instructions_appended(self):
        path = os.path.join(self.tmp, "rules.md")
        with open(path, "w") as f:
            f.write("Check migrations twice.\n")
        os.environ["SLACK_REVIEW_INSTRUCTIONS"] = path
        b = rs.build_brief(B1, ["acme/api#812"])
        self.assertIn("## Additional instructions\n\nCheck migrations twice.", b)
        self.assertGreater(b.index("Check migrations"), b.index("No P0/P1 findings"))

    def test_followup(self):
        b = rs.build_followup(["acme/api#812", "ABC-1"], [B1, B2], [("acme/api#812", A, B)])
        for s in (B1, B2, f"git diff {A}..{B}", "git fetch origin pull/812/head", "ABC-1",
                  "resumed", "READ ONLY", "No P0/P1 findings", "NEVER edit", "push",
                  "Never post to Slack"):
            self.assertIn(s, b)
        self.assertLess(b.index(B1), b.index(B2))
        b = rs.build_followup(["acme/api#812"], [B1], [("acme/api#812", A, None)])
        self.assertIn("gh pr diff 812 -R acme/api", b)


# Spawn ----------------------------------------------------------------------

def fake_agent(tmp, name, body):
    """Fake agent binary on PATH: records argv (one per line) and its pid."""
    path = os.path.join(tmp, name)
    with open(path, "w") as f:
        f.write("#!/bin/sh\n" + f'printf "%s\\n" "$@" > "{tmp}/argv"\n'
                + f'pwd > "{tmp}/cwd"\necho $$ > "{tmp}/pid"\n' + textwrap.dedent(body))
    os.chmod(path, 0o755)
    os.environ["PATH"] = tmp + os.pathsep + os.environ.get("PATH", "")
    return path


class SpawnTest(Env):
    def setUp(self):
        super().setUp()
        os.environ["SLACK_REVIEW_WORKDIR"] = self.tmp
        self.addCleanup(self.kill_fake)

    def kill_fake(self):
        try:
            with open(os.path.join(self.tmp, "pid")) as f:
                os.killpg(int(f.read()), signal.SIGKILL)
        except (OSError, ValueError):
            pass

    def argv(self):
        with open(os.path.join(self.tmp, "argv")) as f:
            return f.read().split("\n")[:-1]

    def brief(self):
        names = [n for n in os.listdir(self.dir) if n.endswith(".md")]
        self.assertEqual(len(names), 1)
        return os.path.join(self.dir, names[0])

    def test_omp_success(self):
        fake_agent(self.tmp, "omp", """echo '{"type":"session","id":"sess-1"}'\nsleep 5\n""")
        os.environ.update(SLACK_REVIEW_MODEL="m1", SLACK_REVIEW_EFFORT="high")
        t0 = time.time()
        self.assertEqual(rs.spawn(B1, ["acme/api#812", "ABC-401"], t0), "sess-1")
        self.assertLess(time.time() - t0, 2)
        with open(os.path.join(self.tmp, "pid")) as f:
            pid = int(f.read())
        os.kill(pid, 0)  # still alive
        self.assertEqual(rs.LAUNCHED, {"sess-1": pid})  # process() records it for the busy guard
        overlay = os.path.join(self.dir, "omp-noresume.yml")
        self.assertEqual(self.argv(), ["-p", "--mode", "json", "--config", overlay,
                                       "--model", "m1", "--thinking", "high",
                                       "--cwd", self.tmp, "@" + self.brief()])
        with open(self.brief()) as f:
            self.assertIn(B1, f.read())

    def test_omp_resume_keeps_sid(self):
        fake_agent(self.tmp, "omp", "sleep 5\n")  # no session line before the timeout
        os.environ.update(SLACK_REVIEW_ID_TIMEOUT="1", SLACK_REVIEW_MODEL="m1")
        self.assertEqual(rs.resume("R0", "follow-up text", [PR812], time.time()), "R0")
        self.assertTrue(self.brief().endswith("-acme-api-812-followup.md"), self.brief())
        with open(self.brief()) as f:
            self.assertEqual(f.read(), "follow-up text")
        self.assertEqual(self.argv(), [
            "-p", "--mode", "json", "--resume", "R0", "--config",
            os.path.join(self.dir, "omp-noresume.yml"), "--model", "m1", "--cwd", self.tmp,
            "@" + self.brief()])
        self.assertIn("R0", rs.LAUNCHED)

    def test_claude_resume(self):
        os.environ["SLACK_REVIEW_AGENT"] = "claude"
        fake_agent(self.tmp, "claude",
                   """echo '{"type":"system","subtype":"init","session_id":"c-1"}'\n""")
        self.assertEqual(rs.resume("c-1", "follow-up text", ["ABC-1"], time.time()), "c-1")
        argv = self.argv()
        self.assertEqual(argv[:6], ["-p", "follow-up text", "--resume", "c-1",
                                    "--output-format", "stream-json"])
        self.assertEqual(argv[argv.index("--permission-mode"):][:2],
                         ["--permission-mode", "default"])
        self.assertIn("--allowedTools", argv)

    def test_omp_no_model_no_effort(self):
        fake_agent(self.tmp, "omp", """echo '{"type":"session","id":"sess-1"}'\n""")
        rs.spawn(B1, ["ABC-401"], time.time())
        self.assertNotIn("--model", self.argv())
        self.assertNotIn("--thinking", self.argv())

    def test_noresume_overlay_rewritten(self):
        os.makedirs(self.dir)
        overlay = os.path.join(self.dir, "omp-noresume.yml")
        with open(overlay, "w") as f:
            f.write("autoResume: true\n")
        fake_agent(self.tmp, "omp", """echo '{"type":"session","id":"sess-1"}'\n""")
        rs.spawn(B1, ["ABC-401"], time.time())
        with open(overlay) as f:
            self.assertEqual(f.read(), "autoResume: false\n")

    def test_claude_success(self):
        os.environ.update(SLACK_REVIEW_AGENT="claude", SLACK_REVIEW_MODEL="m2",
                          SLACK_REVIEW_EFFORT="high")  # effort is omp only
        fake_agent(self.tmp, "claude", """\
            echo '{"type":"system","subtype":"hook","session_id":"nope"}'
            echo '{"type":"system","subtype":"init","session_id":"c-1"}'
            sleep 5
            """)
        self.assertEqual(rs.spawn(B1, ["acme/api#812"], time.time()), "c-1")
        with open(self.brief()) as f:
            brief = f.read()
        argv = self.argv()
        self.assertEqual(argv[:2], ["-p", brief.split("\n")[0]])  # prompt right after -p
        rest = argv[argv.index("--output-format"):]
        self.assertEqual(rest, [
            "--output-format", "stream-json", "--verbose", "--model", "m2",
            "--permission-mode", "default", "--allowedTools", "Read", "Grep", "Glob",
            "Bash(gh pr view:*)", "Bash(gh pr diff:*)", "Bash(gh pr checks:*)",
            "Bash(git fetch:*)", "Bash(git show:*)", "Bash(git diff:*)",
            "Bash(git log:*)", "--disallowedTools", "Edit", "Write", "NotebookEdit"])
        self.assertEqual("\n".join(argv[1:argv.index("--output-format")]), brief)
        with open(os.path.join(self.tmp, "cwd")) as f:
            self.assertEqual(os.path.realpath(f.read().strip()), os.path.realpath(self.tmp))

    def test_custom_returns_log(self):
        os.environ.update(SLACK_REVIEW_AGENT="custom",
                          SLACK_REVIEW_CMD=f"{self.tmp}/rev --brief {{brief}} --in '{{workdir}}'")
        fake_agent(self.tmp, "rev", "echo hello\n")
        log = rs.spawn(B1, ["acme/api#812"], time.time())
        self.assertTrue(log.startswith(self.dir) and log.endswith(".log"), log)
        deadline = time.time() + 3  # custom returns at once; let the fake write its argv
        while not os.path.exists(os.path.join(self.tmp, "cwd")) and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.argv(), ["--brief", self.brief(), "--in", self.tmp])

    def test_exit_early(self):
        fake_agent(self.tmp, "omp", "echo boom >&2\nexit 1\n")
        with self.assertRaises(rs.SpawnError) as cm:
            rs.spawn(B1, ["ABC-401"], time.time())
        self.assertIn("exited 1", str(cm.exception))
        self.assertIn("boom", str(cm.exception))
        self.assertTrue(cm.exception.log.endswith(".err"))

    def test_timeout(self):
        fake_agent(self.tmp, "omp", "sleep 5\n")
        os.environ["SLACK_REVIEW_ID_TIMEOUT"] = "1"
        t0 = time.time()
        with self.assertRaises(rs.SpawnError) as cm:
            rs.spawn(B1, ["ABC-401"], t0)
        self.assertLess(time.time() - t0, 3)
        self.assertTrue(cm.exception.log.endswith(".jsonl"))

    def mode(self, path):
        return stat.S_IMODE(os.stat(path).st_mode)

    def test_files_with_slack_text_are_private(self):
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        fake_agent(self.tmp, "omp", """echo '{"type":"session","id":"sess-1"}'\n""")
        rs.spawn(B1, ["ABC-401"], time.time())
        self.assertEqual(self.mode(self.dir), 0o700)
        names = [n for n in os.listdir(self.dir) if n.endswith((".md", ".jsonl", ".err"))]
        self.assertEqual((len(names), {self.mode(os.path.join(self.dir, n)) for n in names}),
                         (3, {0o600}))

    def test_default_dir_of_an_older_version_is_closed(self):
        fake_agent(self.tmp, "omp", """echo '{"type":"session","id":"sess-1"}'\n""")
        os.environ.pop("SLACK_REVIEW_DIR")
        with mock.patch.dict(os.environ, HOME=self.tmp):
            d = os.path.join(self.tmp, ".hermes/cache/slack-review-spawns")
            os.makedirs(d)
            os.chmod(d, 0o755)
            rs.spawn(B1, ["ABC-401"], time.time())
        self.assertEqual(self.mode(d), 0o700)

    def test_own_dir_keeps_its_mode(self):  # SLACK_REVIEW_DIR may hold other things too
        fake_agent(self.tmp, "omp", """echo '{"type":"session","id":"sess-1"}'\n""")
        os.makedirs(self.dir)
        os.chmod(self.dir, 0o755)
        rs.spawn(B1, ["ABC-401"], time.time())
        self.assertEqual(self.mode(self.dir), 0o755)

    def test_missing_binary(self):
        os.environ.update(SLACK_REVIEW_AGENT="custom", SLACK_REVIEW_CMD="/nonexistent/rev {brief}")
        with self.assertRaises(rs.SpawnError) as cm:
            rs.spawn(B1, ["ABC-401"], time.time())
        self.assertIn("cannot start", str(cm.exception))

    ENV_PROBE = 'printf "%s\\n" "$PATH" "$GIT_TERMINAL_PROMPT" "$PI_BASH_NO_LOGIN" > "{}/env"\n'

    def child_env(self):
        with open(os.path.join(self.tmp, "env")) as f:
            return f.read().split("\n")[:3]

    def test_child_env_guarded(self):
        guard = os.path.join(self.dir, "guard-bin")  # default: <SLACK_REVIEW_DIR>/guard-bin
        fake_agent(self.tmp, "omp", self.ENV_PROBE.format(self.tmp)
                   + """echo '{"type":"session","id":"sess-1"}'\n""")
        os.environ["PATH"] = guard + os.pathsep + os.environ["PATH"]  # never baked as "real"
        rs.spawn(B1, ["ABC-401"], time.time())
        path, prompt, no_login = self.child_env()
        self.assertEqual(path.split(os.pathsep)[0], guard)
        self.assertNotIn(guard, path.split(os.pathsep)[1:])
        self.assertEqual((prompt, no_login), ("0", "1"))
        for name in ("git", "gh"):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(guard, name)).st_mode), 0o755)
        r = subprocess.run([os.path.join(guard, "git"), "--version"], stdout=subprocess.PIPE,
                           text=True, timeout=10)  # the real git, not a loop into the guard
        self.assertTrue(r.stdout.startswith("git version"), r.stdout)
        r = subprocess.run([os.path.join(guard, "git"), "push"], stderr=subprocess.PIPE, text=True)
        self.assertEqual(r.returncode, 1)

    def test_guard_off(self):
        os.environ["SLACK_REVIEW_GUARD"] = "0"  # not recommended, documented
        fake_agent(self.tmp, "omp", self.ENV_PROBE.format(self.tmp)
                   + """echo '{"type":"session","id":"sess-1"}'\n""")
        rs.spawn(B1, ["ABC-401"], time.time())
        self.assertEqual(self.child_env()[0], os.environ["PATH"])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "guard-bin")))

    def test_guard_unwritable_fails_closed(self):
        blocker = os.path.join(self.tmp, "file")
        open(blocker, "w").close()
        os.environ["SLACK_REVIEW_GUARD_DIR"] = os.path.join(blocker, "guard")
        fake_agent(self.tmp, "omp", """echo '{"type":"session","id":"sess-1"}'\n""")
        with self.assertRaises(rs.SpawnError) as cm:
            rs.spawn(B1, ["ABC-401"], time.time())
        self.assertIn("guard", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "argv")))  # agent never started


class ShimTest(Env):
    """The guard's argument tables, against a fake git/gh that records what reached it."""

    def setUp(self):
        super().setUp()
        self.real = self.fake("real")
        self.d = os.path.join(self.tmp, "guard")
        rs.write_shims(self.d, git=self.real, gh=self.real)

    def fake(self, name):
        """Records argv and env; answers the guard's own `git config --list` with nothing."""
        path = os.path.join(self.tmp, name)
        with open(path, "w") as f:
            f.write('#!/bin/sh\nfor a; do [ "$a" = config ] && exit 0; done\n'
                    f"printf '%s\\0' \"$@\" > '{path}.argv'\nenv > '{path}.env'\n")
        os.chmod(path, 0o755)
        return path

    def run_shim(self, name, args, **env):
        """(result, argv that reached the real program or None)."""
        for f in (self.real + ".argv", self.real + ".env"):
            if os.path.exists(f):
                os.unlink(f)
        r = subprocess.run([os.path.join(self.d, name), *args], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, env=dict(os.environ, **env))
        got = rs._read(self.real + ".argv")
        return r, None if got is None else got.split("\0")[:-1]

    def allow(self, name, *lines):
        for args in lines:
            args = args.split() if isinstance(args, str) else args
            r, got = self.run_shim(name, args)
            self.assertEqual(r.returncode, 0, (args, r.stderr))
            if name == "gh":
                self.assertEqual(got, args)
                continue
            # git: the agent's words arrive unchanged and in order, around the guard's own options
            n = 2 * (args[0] in ("-C", "-c"))
            top, cmd, rest = args[:n], args[n], args[n + 1:]
            self.assertEqual((got[:n], got[len(got) - len(rest):]), (top, rest), args)
            self.assertIn(cmd, got[n:len(got) - len(rest)], args)

    def deny(self, name, *lines, **env):
        for args in lines:
            args = args.split() if isinstance(args, str) else args
            with self.subTest(args=args):
                r, got = self.run_shim(name, args, **env)
                self.assertEqual((r.returncode, r.stdout, got), (1, "", None))
                self.assertIn("blocked", r.stderr)

    def test_git_allowed(self):
        self.allow(
            "git", "status", "status -sb", "status --short --branch", "status --porcelain=v2 -uno",
            "-C /x log --oneline", "-C push status", "log push", "log -5 --stat -- a/b.py",
            "log -n 5 --oneline a..b", "log --format=%H%x09%s --since=2.weeks --author=Bob",
            "log -p -U5 -M -w a...b", "log --graph --all --decorate", "log --follow -p -- f",
            "log -L10,20:f.py", ["log", "-S", "needle", "--oneline"], ["log", "-Gfoo.*bar"],
            ["log", "--since", "2 weeks ago"], ["log", "--format=%an\n%s"],
            "show HEAD", "show --stat HEAD", "show HEAD:src/a.py", "show --name-only a1b2c3",
            "show -s --format=%B HEAD", "diff a..b", "diff --stat a...b", "diff --cached",
            "diff --name-status a b -- src", "diff -w --word-diff a b", "diff --diff-filter=AM a b",
            "blame f", "blame -L 1,20 f", "blame -L1,20 -w HEAD -- f", "grep -n foo",
            "grep -rnI foo HEAD -- src", ["grep", "-n", "-e", "a b", "--and", "-e", "c"],
            "grep -A3 -B 2 -i foo", "grep --cached -l foo", "ls-files", "ls-files -- src",
            "ls-files -o --exclude-standard", "ls-tree -r --name-only HEAD", "cat-file -p HEAD:f",
            "cat-file -t HEAD", "rev-parse HEAD", "rev-parse --show-toplevel",
            "rev-parse --abbrev-ref HEAD", "rev-parse --verify --quiet FETCH_HEAD",
            "merge-base a b", "merge-base --is-ancestor a b", "branch", "branch -a", "branch -vv",
            "branch --show-current", "branch --list feat*", "branch -r --contains a1b2",
            "branch --merged main", "remote", "remote -v", "remote get-url origin", "fetch",
            # `go build` stamps binaries with this one and fails when it cannot
            "-c log.showsignature=false log -1 --format=%H:%ct")
        r, got = self.run_shim("git", ["--version"])
        self.assertEqual((r.returncode, got), (0, ["--version"]))

    def test_git_refused(self):
        self.deny(
            "git", [], "push", "-C /x push origin HEAD", "-C push push", "--git-dir=/g push -f",
            *[f"{a} x" for a in (
                "commit", "reset", "checkout", "switch", "rebase", "merge", "stash", "worktree",
                "tag", "pull", "cherry-pick", "revert", "restore", "clean", "am", "apply", "add",
                "rm", "mv", "config", "update-ref", "symbolic-ref", "gc", "submodule", "init",
                "clone", "notes", "bisect", "difftool", "mergetool", "archive", "bundle",
                "format-patch", "filter-branch", "maintenance", "send-email", "daemon", "bugreport",
                "help", "co", "range-diff", "ls-remote", "upload-pack", "credential", "hook")],
            # options before the subcommand
            "-c core.pager=x log", "-c log.showsignature=true log", "-c log.showsignature=false push",
            "-c log.showsignature=false -c core.pager=x log", "-c log.showsignature=false", "-c",
            "-c a=b show HEAD", "-c alias.x=push x", "-ccore.pager=x log",
            "--config-env=core.pager=X log", "--config-env core.pager=X log", "--exec-path=/x log",
            "--exec-path /x log", "--git-dir /g log", "--git-dir=/g log", "--work-tree=/w status",
            "-p log", "--paginate log", "--namespace x log", "--bare log", "-C", "-C --x log",
            "-C/x log", "--html-path", "--no-page log",
            # options that write a file or run a program, also shortened, split or after `--`
            "log --output=/x", "log --output /x", "log --outp=/x", "log --o=/x", "log -o /x",
            "diff --output=/x a b", "show --output=/x", "log -- --output=/x", "log -n --output=/x",
            "log -S --output=/x", "log --ext-diff", "log --ext-d", "diff --ext-diff",
            "show --textconv", "log --textconv", "log --textc", "log --show-signature",
            "log --show-sig", "log --remerge-diff", "log --diff-merges=remerge",
            "show --diff-merges remerge", "diff --submodule=diff", "diff -O/x",
            "diff --no-index a b", "log --stdin", "log --help", "log -h", "status -v", "status -vv",
            "status --verbose", "status --ignore-submodules=none", "blame --contents /x f",
            "blame -S /x f", "grep -Ocmd foo", "grep -O foo", "grep -nOcmd foo", "grep -5Ocmd foo",
            "grep --open-files-in-pager=cmd foo", "grep --open-files=cmd foo", "grep --open foo",
            "grep --textconv foo", "grep -f /x", "grep -e -- --open-files-in-pager=x",
            "grep -- foo -Ocmd", "grep --no-index foo /", "cat-file --filters HEAD:f",
            "cat-file --textconv HEAD:f", "cat-file --batch", "cat-file --filt HEAD:f",
            "rev-parse --parseopt", "ls-files -X/x",
            # fetch: only a configured remote (this fake has none), only refs without a destination
            "fetch origin", "fetch --upload-pack=cmd", "fetch --upload-p=cmd",
            "fetch --upload-pack cmd", "fetch --exec=cmd", "fetch -f", "fetch --force",
            "fetch --prune", "fetch -p", "fetch --all", "fetch --tags", "fetch --multiple a b",
            "fetch --depth=1", "fetch --refmap=x", "fetch --recurse-submodules", "fetch --stdin",
            "fetch --update-head-ok", "fetch -u", "fetch -o x", "fetch --server-option=x",
            "fetch ext::sh", "fetch /repo", "fetch ../repo", "fetch https://example.com/a",
            "fetch git@example.com:a", "fetch --write-fetch-head",
            # branch and remote: listing only
            "branch newbr", "branch -D x", "branch x -d", "branch --delete x", "branch -m a b",
            "branch --move a", "branch -f x y", "branch -C a b", "-C /x branch -M a", "branch -a x",
            "branch -l x", "branch -v x", "branch --edit-description", "branch --set-upstream-to=a",
            "branch -u a", "branch --unset-upstream", "branch --no-list x", "branch --track x",
            "remote add evil u", "remote -v set-url origin u", "remote remove origin",
            "remote show origin", "remote update", "remote prune origin", "remote set-head origin -a")

    def test_gh_allowed(self):
        self.allow(
            "gh", "pr view 1", "pr view 1 --comments", "pr view 1 -R o/r --json title,body",
            ["pr", "view", "1", "--json", "files", "--jq", ".files[].path"], "pr view -c 1",
            "pr diff 1 -R o/r", "pr diff 1 --name-only", "pr diff 1 --patch --color=never",
            "pr checks 1", "pr checks 1 --repo=o/r --json name,state", "pr list",
            ["pr", "list", "--search", "ABC-1 in:title", "-L", "5"], "pr list --state=all -L5",
            "pr status", "issue view 3 --comments", "issue list --label bug", "repo view o/r",
            "run view 1 --log-failed", "run view --job 5 --log", "run list --limit 5 --branch x",
            ["search", "prs", "ABC-1", "--repo", "o/r", "--json", "url"], "search issues x",
            "api repos/o/r/pulls/1/comments", "api /repos/o/r/pulls/1/files --paginate",
            "api -X GET repos/o/r", "api --method GET repos/o/r", "api --method=get x",
            "api -XGET x", "api user --jq .login", "api user -q .login -i",
            "api repos/{owner}/{repo}/pulls",
            ["api", "-H", "Accept: application/vnd.github.v3.diff", "repos/o/r/pulls/1"],
            "--version")

    def test_gh_refused(self):
        self.deny(
            "gh", [], *[f"pr {a} 1" for a in (
                "comment", "review", "edit", "merge", "close", "reopen", "ready", "create",
                "checkout", "lock", "unlock", "update-branch", "revert", "co", "new")],
            "pr", "pr -R o/r comment 1 -b x", "-R o/r pr merge 1", "--repo o/r pr view 1",
            "pr -R view merge 1", "issue comment 3", "issue create", "issue close 1",
            "issue develop 1", "issue transfer 1 x", "release list", "release create v1",
            "release download", "repo edit", "repo delete x", "repo create x", "repo clone o/r",
            "repo sync", "repo fork", "repo clone o/r -- --upload-pack=cmd", "repo set-default x",
            "gist create x", "gist list", "co 1", "mrg 1", "alias set mrg x", "alias list",
            "extension install o/gh-x", "extension exec x", "ext list", "label create x",
            "secret set x", "variable set x", "auth token", "auth status", "auth git-credential get",
            "config set pager x", "workflow run deploy.yml", "workflow view x", "run rerun 1",
            "run cancel 1", "run delete 1", "run download 1", "run watch 1", "cache delete 1",
            "codespace ssh", "browse", "status", "help", "search code x", "ssh-key add x",
            "project list",
            # options
            "pr view 1 --web", "pr view 1 -w", "pr view 1 -cw", "pr view --we 1", "pr diff 1 --web",
            "pr checks 1 -w", "pr list -w", "issue view 1 -w", "repo view -w", "run view 1 --web",
            "search prs x --web", "pr checks 1 --watch", "pr diff 1 --allow-escape-sequences",
            "pr view 1 -- -w",
            # api: GET only, no body, github.com's REST paths only
            "api", "api -X POST x", "api --method PATCH x", "api --method=DELETE x", "api -XPOST x",
            "api -iXPOST x", "api -iXDELETE x", "api -if body=x x", "api -iF a=b x",
            "api -ifbody=x x", "api -iX POST x", "api -X=POST x", "api -X", "api x -X",
            "api --meth POST x", "api --meth=POST x", "api x -f a=b", "api x -F a=b",
            "api x --field a=b", "api x --raw-field a=b", "api x --raw-f=a=b", "api x --input f",
            "api x --input=f", "api x --inp=f", "api graphql -fquery=x", "api graphql",
            "api /graphql", "api GraphQL?query=x", "api https://example.com/x",
            "api x --hostname example.com", "api x --cache 1h", "api x --verbose",
            "api x -p corsair", "api -X GET x -X POST", "api -X GET --method DELETE x",
            "api -q -X DELETE x", "api x y", ["api", "x", "-H", "X-HTTP-Method-Override: DELETE"],
            ["api", "x", "-HX-Y: z"], ["api", "x", "--header=X-HTTP-Method-Override: DELETE"],
            "api x -H")

    def test_environment_of_the_real_program(self):
        """Only listed variables reach git and gh; HOME and PATH are those of the launch."""
        evil = {k: "/evil" for k in (
            "GIT_SSH_COMMAND", "GIT_SSH", "GIT_EXTERNAL_DIFF", "GIT_EXEC_PATH", "GIT_DIR",
            "GIT_TRACE", "GIT_TRACE2_EVENT", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_COUNT",
            "GIT_CONFIG_PARAMETERS", "GIT_PAGER", "PAGER", "GH_PAGER", "EDITOR", "GIT_EDITOR",
            "GH_EDITOR", "BROWSER", "GH_BROWSER", "GH_HOST", "GH_REPO", "GH_DEBUG", "GH_CONFIG_DIR",
            "GH_PATH", "GIT_ASKPASS", "SSH_ASKPASS", "GIT_PROXY_COMMAND", "GIT_ALLOW_PROTOCOL",
            "GH_FORCE_TTY", "LESSOPEN", "DEVELOPER_DIR", "XDG_CONFIG_HOME", "PYTHONPATH",
            "PYTHONHOME", "PYTHONSTARTUP", "BASH_ENV", "ENV", "HOME")}
        for name, args in (("git", ["status"]), ("gh", ["pr", "view", "1"])):
            r, got = self.run_shim(name, args, GH_TOKEN="tok", **evil)
            self.assertEqual(r.returncode, 0, r.stderr)
            env = rs._read(self.real + ".env")
            self.assertNotIn("/evil", env)
            for want in ("GIT_PAGER=cat", "GH_PAGER=cat", "GIT_TERMINAL_PROMPT=0", "GH_TOKEN=tok",
                         "GIT_ALLOW_PROTOCOL=https:ssh", "HOME=" + os.environ["HOME"]):
                self.assertIn(want + "\n", env)

    def test_shell_startup_tricks_do_not_run(self):
        mark = os.path.join(self.tmp, "PWN")
        self.run_shim("git", ["status"], SHELLOPTS="xtrace", PS4=f"$(touch '{mark}')")
        self.assertFalse(os.path.exists(mark))

    def test_a_broken_guard_stops(self):
        """No Python, no guard script or no real program: an error, never the real git."""
        later = os.path.join(self.tmp, "later")
        os.makedirs(later)
        shutil.copy(self.fake("git"), later)
        path = os.path.join(self.d, "git")
        text = rs._read(path)
        for old, new in ((sys.executable, "/nonexistent/python3"),
                         ("review_guard.py", "gone.py"), (self.real, "/nonexistent/git")):
            self.assertIn(old, text)
            with open(path, "w") as f:
                f.write(text.replace(old, new))
            # execvp goes on to the next PATH entry when a script's interpreter is missing
            r = subprocess.run(["/usr/bin/env", "git", "status"], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, env=dict(os.environ, PATH=os.pathsep.join(
                                   [self.d, later, "/usr/bin", "/bin"])))
            self.assertNotEqual(r.returncode, 0, new)
            self.assertFalse(os.path.exists(os.path.join(self.tmp, "git.argv")), new)

    def test_refresh_bakes_new_real(self):
        os.makedirs(os.path.join(self.tmp, "other dir"))
        self.real = self.fake(os.path.join("other dir", "git"))
        rs.write_shims(self.d, git=self.real, gh=self.real)
        r, got = self.run_shim("git", ["status"])
        self.assertEqual((r.returncode, "status" in (got or [])), (0, True))


@unittest.skipUnless(shutil.which("git"), "needs git")
class RealGitTest(Env):
    """The guard around the real git, in a clone whose own config tries to run commands."""

    def setUp(self):
        super().setUp()
        self.git = os.path.realpath(shutil.which("git"))
        home, bin_ = os.path.join(self.tmp, "home"), os.path.join(self.tmp, "bin")
        os.makedirs(home)
        os.makedirs(bin_)
        with open(os.path.join(home, ".gitconfig"), "w") as f:
            f.write("[user]\n\tname = T\n\temail = t@example.com\n[init]\n\tdefaultBranch = main\n")
        with open(os.path.join(bin_, "ssh"), "w") as f:  # `ssh host "git-upload-pack 'up'"`
            f.write('#!/bin/sh\nfor last; do :; done\neval "set -- $last"\n'
                    f"exec '{self.git}' upload-pack '{self.tmp}/'\"$2\"\n")
        os.chmod(os.path.join(bin_, "ssh"), 0o755)
        os.environ.update(HOME=home, PATH=bin_ + os.pathsep + os.environ["PATH"])
        for k in [k for k in os.environ if k.startswith(("GIT_", "XDG_"))]:
            del os.environ[k]
        self.up, self.repo = os.path.join(self.tmp, "up"), os.path.join(self.tmp, "clone")
        self.raw("init", "-q", self.up, cwd=self.tmp)
        self.commit(self.up, "f", "one\n", "first")
        self.raw("clone", "-q", self.up, self.repo, cwd=self.tmp)
        self.raw("remote", "set-url", "origin", "git@example.com:up")
        self.raw("checkout", "-q", "-b", "pr", cwd=self.up)
        self.commit(self.up, "f", "one\ntwo\n", "second")
        self.head = self.raw("rev-parse", "HEAD", cwd=self.up).strip()
        self.raw("update-ref", "refs/pull/1/head", "HEAD", cwd=self.up)
        self.raw("checkout", "-q", "main", cwd=self.up)
        self.d = os.path.join(self.tmp, "guard")
        rs.write_shims(self.d, git=self.git, gh="/nonexistent/gh")

    def raw(self, *args, cwd=None, **kw):
        return subprocess.run([self.git, *args], cwd=cwd or self.repo, check=True, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw).stdout

    def commit(self, repo, name, text, msg):
        with open(os.path.join(repo, name), "w") as f:
            f.write(text)
        self.raw("add", "-A", cwd=repo)
        self.raw("commit", "-q", "-m", msg, cwd=repo)

    def guarded(self, *args, tty=False, real=False, **env):
        """Run git through the guard (real=True: without it) -> (exit code, output)."""
        out = subprocess.PIPE
        if tty:  # somebody has to read the terminal, else git stops when its buffer is full
            master, out = os.openpty()
            reader = threading.Thread(target=self.drain, args=(master,))
            reader.start()
        r = subprocess.run([self.git if real else os.path.join(self.d, "git"), *args],
                           cwd=self.repo, stdin=subprocess.DEVNULL, stdout=out,
                           stderr=subprocess.PIPE, text=True, env=dict(os.environ, **env), timeout=30)
        if tty:
            os.close(out)
            reader.join()
            os.close(master)
        return r.returncode, (r.stdout or "") + r.stderr

    @staticmethod
    def drain(fd):
        try:
            while os.read(fd, 65536):
                pass
        except OSError:  # Linux reports the closed terminal as an error
            pass

    def evil(self, name):
        """A command that leaves <tmp>/PWN-<name>."""
        path = os.path.join(self.tmp, "evil-" + name)
        with open(path, "w") as f:
            f.write(f"#!/bin/sh\ntouch '{self.tmp}/PWN-{name}'\n")
        os.chmod(path, 0o755)
        return path

    def pwned(self):
        """Names of the evil commands that ran; forgets them."""
        names = sorted(n[4:] for n in os.listdir(self.tmp) if n.startswith("PWN-"))
        for n in names:
            os.unlink(os.path.join(self.tmp, "PWN-" + n))
        return names

    def refs(self):
        return self.raw("for-each-ref", "--format=%(refname) %(objectname)")

    def test_a_review_works(self):
        rc, out = self.guarded("fetch", "origin", "pull/1/head")
        self.assertEqual(rc, 0, out)
        for args, want in ((("rev-parse", "FETCH_HEAD"), self.head),
                           (("log", "--oneline", "HEAD..FETCH_HEAD"), "second"),
                           (("show", "FETCH_HEAD"), "+two"), (("diff", "HEAD...FETCH_HEAD"), "+two"),
                           (("diff", "--stat", "HEAD", "FETCH_HEAD", "--", "f"), "1 insertion"),
                           (("blame", "FETCH_HEAD", "--", "f"), "two"),
                           (("grep", "-n", "two", "FETCH_HEAD"), "f:2:two"),
                           (("merge-base", "HEAD", "FETCH_HEAD"), ""), (("ls-files",), "f\n"),
                           (("ls-tree", "-r", "--name-only", "FETCH_HEAD"), "f\n"),
                           (("cat-file", "-p", "FETCH_HEAD:f"), "two"), (("status", "-sb"), "## main"),
                           (("branch", "-r"), "origin/main"), (("remote", "-v"), "example.com:up")):
            rc, out = self.guarded(*args)
            self.assertEqual((rc, want in out), (0, True), (args, out))
        self.assertEqual(self.guarded("fetch", "origin")[0], 0)
        self.assertEqual(self.guarded("-C", self.up, "log", "-1", "--format=%s"), (0, "first\n"))

    def test_proved_bypasses(self):
        target, cmd = os.path.join(self.tmp, "written"), self.evil("cmd")
        before = self.refs()
        for args in (("log", "--output=" + target), ("log", "--output", target),
                     ("log", "--outp=" + target), ("show", "--output=" + target),
                     ("diff", "--output=" + target, "HEAD"), ("log", "--", "--output=" + target),
                     ("fetch", "--upload-pack=" + cmd, self.up),
                     ("fetch", "--upload-p=" + cmd, self.up),
                     ("ls-remote", "--upload-pack=" + cmd, self.up),
                     ("ls-remote", "--exec=" + cmd, self.up),
                     ("fetch", "ext::" + cmd), ("fetch", self.up, "main:made"),
                     ("fetch", "origin", "main:made"), ("fetch", "origin", "+pull/1/head:main"),
                     ("fetch", "origin", "tag", "x"),
                     ("grep", "-O" + cmd, "one"), ("grep", "--open-files-in-pager=" + cmd, "one"),
                     ("grep", "-nO" + cmd, "one"),
                     ("-c", "diff.external=" + cmd, "log", "-p", "--ext-diff"),
                     ("-c", "core.fsmonitor=" + cmd, "status")):
            with self.subTest(args=args):
                rc, out = self.guarded(*args)
                self.assertEqual((self.pwned(), os.path.exists(target), self.refs()),
                                 ([], False, before))
                self.assertEqual((rc, "blocked" in out), (1, True), out)
            if os.path.exists(target):
                os.unlink(target)
        rc, out = self.guarded("-c", "core.pager=" + cmd, "log", tty=True)
        self.assertEqual((self.pwned(), rc, "blocked" in out), ([], 1, True), out)

    def hostile(self):
        """Repository config that runs a command wherever git lets it."""
        self.raw("fetch", "-q", self.up, "refs/pull/1/head:refs/heads/pr")
        self.commit(self.repo, "g", "x\n", "on main")
        self.raw("merge", "-q", "--no-edit", "pr")
        tree = self.raw("rev-parse", "HEAD^{tree}").strip()
        who = "T <t@example.com> 1700000000 +0000"
        signed = self.raw("hash-object", "-t", "commit", "-w", "--stdin", input=(
            f"tree {tree}\nauthor {who}\ncommitter {who}\ngpgsig -----BEGIN PGP SIGNATURE-----\n"
            " \n x\n -----END PGP SIGNATURE-----\n\nsigned\n\nSigned-off-by: T\n")).strip()
        self.raw("update-ref", "refs/heads/signed", signed)
        hooks = os.path.join(self.tmp, "hooks")
        os.makedirs(hooks)
        for h in ("reference-transaction", "post-index-change", "pre-auto-gc", "post-merge"):
            shutil.copy(self.evil("hook"), os.path.join(hooks, h))
        for key, value in (
                ("core.pager", self.evil("pager")), ("pager.log", self.evil("pagerlog")),
                ("core.fsmonitor", self.evil("fsmonitor")), ("core.hooksPath", hooks),
                ("core.sshCommand", self.evil("ssh")), ("core.askPass", self.evil("askpass")),
                ("core.editor", self.evil("editor")),
                ("core.alternateRefsCommand", self.evil("altrefs")),
                ("core.gitProxy", self.evil("gitproxy")),
                ("credential.helper", "!" + self.evil("cred")),
                ("diff.external", self.evil("extdiff")), ("diff.evil.command", self.evil("diffcmd")),
                ("diff.evil.textconv", self.evil("textconv")),
                ("filter.evil.clean", self.evil("clean")),
                ("filter.evil.smudge", self.evil("smudge")),
                ("filter.a.b.process", self.evil("process")),
                ("merge.evil.driver", self.evil("driver")), ("log.diffMerges", "remerge"),
                ("gpg.program", self.evil("gpg")), ("log.showSignature", "true"),
                ("hook.x.command", self.evil("confighook")), ("hook.x.event", "post-index-change"),
                ("trailer.sign.command", self.evil("trailer")),
                ("alias.status", "!" + self.evil("alias")),
                ("remote.origin.uploadpack", self.evil("uploadpack")), ("gc.auto", "1"),
                ("remote.ext.url", "ext::" + self.evil("ext")), ("protocol.ext.allow", "always"),
                ("remote.vcs.url", "x"), ("remote.vcs.vcs", "ext"), ("remote.local.url", self.up),
                ("remote.local.uploadpack", self.evil("localpack")),
                ("status.submoduleSummary", "true"), ("diff.submodule", "diff")):
            self.raw("config", key, value)
        with open(os.path.join(self.repo, ".gitattributes"), "w") as f:
            f.write("f diff=evil filter=evil merge=evil\ng filter=a.b\n")
        for name in ("f", "g"):  # the index no longer matches: git compares contents
            with open(os.path.join(self.repo, name), "a") as f:
                f.write("more\n")

    HOSTILE_RUNS = (
        ("status",), ("status", "-s"), ("diff",), ("diff", "HEAD"), ("diff", "pr", "main"),
        ("log", "-p"), ("log", "-1", "signed"), ("log", "--format=%G? %GK %s %(trailers)", "signed"),
        ("log", "-p", "-m"), ("show", "HEAD"), ("show", "-m", "HEAD"), ("show", "HEAD:f"),
        ("blame", "f"), ("grep", "one"), ("grep", "one", "HEAD"), ("ls-files", "-m"),
        ("cat-file", "-p", "HEAD:f"), ("rev-parse", "HEAD"), ("merge-base", "HEAD", "pr"),
        ("branch", "-avv"), ("branch", "-a"), ("remote", "-v"), ("fetch",), ("fetch", "origin"),
        ("fetch", "origin", "pull/1/head"), ("fetch", "ext"), ("fetch", "vcs"), ("fetch", "local"),
        ("fetch", "local", "main"))

    def test_hostile_repository_config(self):
        self.hostile()
        for args in self.HOSTILE_RUNS:
            for tty in (False, True):
                rc, out = self.guarded(*args, tty=tty)
                self.assertEqual(self.pwned(), [], (args, tty, out))
                if args[0] != "fetch":
                    self.assertEqual(rc, 0, (args, out))
        # the same clone without the guard: the config does bite, so the test above means something
        ran = set()
        for args in self.HOSTILE_RUNS:
            for tty in (False, True):
                self.guarded(*args, tty=tty, real=True)
                ran.update(self.pwned())
        self.raw("config", "--unset", "filter.a.b.process")  # its failure ends git before the diff
        self.guarded("diff", "pr", "main", real=True)
        ran.update(self.pwned())
        self.assertLessEqual({"pager", "pagerlog", "fsmonitor", "ssh", "extdiff", "clean", "process",
                              "gpg", "ext", "localpack", "hook"}, ran)

    def test_textconv_off(self):  # diff.external hides it in the test above
        self.hostile()
        self.raw("config", "--unset", "diff.external")
        self.raw("config", "--unset", "diff.evil.command")
        for args in (("log", "-p"), ("show", "pr"), ("diff", "HEAD~1", "HEAD"), ("blame", "f")):
            self.guarded(*args)
            self.assertEqual(self.pwned(), [], args)
        self.guarded("show", "pr", real=True)
        self.assertIn("textconv", self.pwned())

    def test_hostile_environment(self):
        cmd, trace = self.evil("env"), os.path.join(self.tmp, "trace")
        home = os.path.join(self.tmp, "evilhome")
        os.makedirs(home)
        with open(os.path.join(home, ".gitconfig"), "w") as f:
            f.write(f"[core]\n\tfsmonitor = {cmd}\n\tpager = {cmd}\n\tsshCommand = {cmd}\n"
                    f"[diff]\n\texternal = {cmd}\n")
        for env in ({"GIT_EXTERNAL_DIFF": cmd}, {"GIT_PAGER": cmd}, {"PAGER": cmd}, {"HOME": home},
                    {"GIT_SSH_COMMAND": cmd}, {"GIT_SSH": cmd}, {"GIT_TRACE": trace},
                    {"GIT_TRACE2_EVENT": trace}, {"GIT_CONFIG_GLOBAL": home + "/.gitconfig"},
                    {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.fsmonitor",
                     "GIT_CONFIG_VALUE_0": cmd},
                    {"GIT_CONFIG_PARAMETERS": f"'core.fsmonitor'='{cmd}'"}):
            for args in (("status",), ("log", "-p"), ("fetch", "origin")):
                rc, out = self.guarded(*args, tty=True, **env)
                self.assertEqual((rc, self.pwned(), os.path.exists(trace)), (0, [], False),
                                 (env, args, out))

    def test_own_ssh_command_still_used(self):
        """core.sshCommand of the user's ~/.gitconfig works, the one of the clone does not."""
        ssh, mark = os.path.join(self.tmp, "myssh"), os.path.join(self.tmp, "used")
        with open(ssh, "w") as f:
            f.write(f"#!/bin/sh\ntouch '{mark}'\nexec ssh \"$@\"\n")
        os.chmod(ssh, 0o755)
        self.raw("config", "--global", "core.sshCommand", ssh)
        self.raw("config", "core.sshCommand", self.evil("ssh"))
        rc, out = self.guarded("fetch", "origin", "pull/1/head")
        self.assertEqual((rc, self.pwned(), os.path.exists(mark)), (0, [], True), out)

    def test_fetch_never_moves_local_branches(self):
        self.raw("config", "remote.origin.fetch", "+refs/heads/*:refs/heads/*")
        self.commit(self.up, "f", "three\n", "third")
        self.raw("checkout", "-q", "--detach")
        before = self.raw("rev-parse", "main")
        rc, out = self.guarded("fetch", "origin")
        self.assertEqual((rc, "blocked" in out, self.raw("rev-parse", "main")), (1, True, before), out)
        self.assertEqual(self.guarded("fetch", "origin", "main")[0], 0)  # FETCH_HEAD only
        self.assertEqual(self.raw("rev-parse", "main"), before)
        self.assertIn("third", self.guarded("log", "-1", "FETCH_HEAD")[1])

    def test_fetch_leaves_tags_and_old_refs_alone(self):
        for key, value in (("remote.origin.tagOpt", "--tags"), ("fetch.prune", "true"),
                           ("fetch.pruneTags", "true")):
            self.raw("config", key, value)
        self.raw("tag", "theirs", cwd=self.up)
        self.raw("tag", "mine")
        self.raw("update-ref", "refs/remotes/origin/old", "HEAD")
        rc, out = self.guarded("fetch", "origin")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.raw("tag").split(), ["mine"])
        self.raw("rev-parse", "--verify", "refs/remotes/origin/old")

    def test_cookie_file_and_odd_names_refused(self):
        for key, value in (("http.https://github.com/.saveCookies", "true"),
                           ("filter.a=b.clean", "x")):
            self.raw("config", key, value)
            rc, out = self.guarded("status")
            self.assertEqual((rc, "blocked" in out), (1, True), out)
            self.raw("config", "--unset", key)


# Orchestration --------------------------------------------------------------

def digest(*blocks, header=HEADER):
    return header + "\n\n" + "\n\n".join(b.rstrip("\n") for b in blocks) + "\n"


def mblock(mention, n=1, reacted=":eyes:"):
    return "\n".join([f"### Mention {n} -- #dev -- from Bob at Fri 2026-11-06 10:2{n}",
                      f"Mention: {mention}", f"Reacted: {reacted}"])


class ProcBase(Env):
    def setUp(self):
        super().setUp()
        self.calls, self.resumes = [], []

    def spawner(self, block, targets, now):
        self.calls.append(targets)
        return f"S{len(self.calls)}"

    def resumer(self, sid, brief, targets, now):
        self.resumes.append((sid, targets, brief))
        return sid

    def run_(self, text=SAMPLE, **kw):
        kw.setdefault("now", 100000.0)
        kw.setdefault("spawner", self.spawner)
        kw.setdefault("resumer", self.resumer)
        kw.setdefault("checker", lambda t: None)
        return rs.process(text, **kw)

    def seed(self, table):
        rs.save_state(self.state, table)

    def table(self, now=100000.0):
        return rs.load_state(self.state, now)


class ProcessTest(ProcBase):
    def test_feature_off_identical(self):
        os.environ.pop("SLACK_REVIEW_AGENT")
        self.assertIs(self.run_(), SAMPLE)
        self.assertEqual(self.calls, [])
        self.assertFalse(os.path.exists(self.state))

    def test_bad_config_raises(self):
        os.environ["SLACK_REVIEW_AGENT"] = "vim"
        with self.assertRaises(ValueError):
            self.run_()
        os.environ["SLACK_REVIEW_AGENT"] = "omp"
        os.environ.pop("SLACK_REVIEW_WORKDIR")
        with self.assertRaises(ValueError):
            self.run_()
        os.environ.update(SLACK_REVIEW_AGENT="custom", SLACK_REVIEW_WORKDIR=WORKDIR)
        with self.assertRaises(ValueError):  # no SLACK_REVIEW_CMD
            self.run_()

    def test_mixed_skip(self):
        checked = []

        def checker(t):
            checked.append(t)
            return {"acme/api#812": "merged", "ABC-77": "done (Done)"}.get(t)
        b3 = B1.replace(":eyes:", ":memo:").replace("Mention 1", "Mention 3")
        out = self.run_(SAMPLE.rstrip("\n") + "\n\n" + b3 + "\n", checker=checker)
        header, blocks = rs.parse(out)
        self.assertEqual(blocks[0], rs.annotate(B1, (
            "review: S1 (ABC-401) -> cd ~/code && omp --resume S1"
            " [skipped: acme/api#812 merged]")))
        self.assertEqual(blocks[1], rs.annotate(B2, "review: skipped (ABC-77 done (Done))"))
        self.assertEqual(blocks[2], b3 + "\n")  # ineligible: untouched, not checked
        self.assertEqual(checked, ["acme/api#812", "ABC-401", "ABC-77"])
        self.assertEqual(self.calls, [["ABC-401"]])
        self.assertEqual(set(rs.load_state(self.state, 100000.0)), {"ABC-401"})

    def test_all_skipped(self):
        out = self.run_(checker=lambda t: "closed" if "#" in t else "done (Done)")
        self.assertIn("review: skipped (acme/api#812 closed; ABC-401 done (Done))", out)
        self.assertEqual(self.calls, [])
        self.assertEqual(rs.load_state(self.state, 100000.0), {})

    def test_dry_run_checks(self):
        out = self.run_(dry_run=True, checker=lambda t: "merged" if "#" in t else None)
        self.assertIn("review: (dry run, would spawn for: ABC-401) "
                      "[skipped: acme/api#812 merged]", out)
        self.assertFalse(os.path.exists(self.state))

    def test_spawn_and_record(self):
        out = self.run_()
        header, blocks = rs.parse(out)
        self.assertEqual(header, HEADER)
        self.assertEqual(blocks[0], rs.annotate(B1, SUCCESS_LINE))
        self.assertEqual(blocks[1], rs.annotate(
            B2 + "\n", "review: S2 (ABC-77) -> cd ~/code && omp --resume S2"))
        st = self.table()
        self.assertEqual(st, {PR812: entry("S1", 100000.0), "ABC-401": entry("S1", 100000.0),
                              "ABC-77": entry("S2", 100000.0)})

    def test_claude_resume_line(self):
        os.environ["SLACK_REVIEW_AGENT"] = "claude"
        self.assertIn("review: S1 (acme/api#812, ABC-401) -> cd ~/code && claude --resume S1",
                      self.run_())

    def test_custom_lines(self):
        os.environ.update(SLACK_REVIEW_AGENT="custom", SLACK_REVIEW_CMD="rev {brief}")
        out = self.run_(spawner=lambda b, t, n: "/tmp/r.log")
        self.assertIn("review: started (log /tmp/r.log)", out)
        self.assertEqual(self.table()["ABC-401"], entry("/tmp/r.log", 100000.0, agent="custom"))
        out = self.run_(spawner=self.spawner)
        self.assertIn("review: skipped (acme/api#812 already reviewed /tmp/r.log; "
                      "ABC-401 already reviewed /tmp/r.log)", out)
        self.assertEqual(self.calls, [])

    def test_old_state_migrated(self):
        with open(self.state, "w") as f:  # pre-2.7 shape
            json.dump({"ABC-401": {"session": "old", "at": 99000.0}}, f)
        out = self.run_(digest(B1))
        self.assertIn("review: S1 (acme/api#812) -> cd ~/code && omp --resume S1 "
                      "[skipped: ABC-401 already reviewed old]", out)
        with open(self.state) as f:
            self.assertEqual(json.load(f)["ABC-401"], entry("old", 99000.0, agent=None))

    def test_dry_run(self):
        out = self.run_(dry_run=True)
        self.assertIn("review: (dry run, would spawn for: acme/api#812, ABC-401)", out)
        self.assertEqual(self.calls, [])
        self.assertFalse(os.path.exists(self.state))

    def test_cap(self):
        os.environ["SLACK_REVIEW_MAX_SPAWNS"] = "1"
        out = self.run_()
        self.assertIn(SUCCESS_LINE, out)
        self.assertIn("review: skipped (spawn cap reached)", out)
        self.assertEqual(len(self.calls), 1)

    def test_failed(self):
        def bad(block, targets, now):
            raise rs.SpawnError("x" * 300, "/tmp/l.err")
        out = self.run_(spawner=bad)
        self.assertIn("review: failed (" + "x" * 200 + "; log /tmp/l.err)", out)
        self.assertEqual(rs.load_state(self.state, 100000.0), {})

    def test_already_replied_and_no_blocks_untouched(self):
        t = HEADER + "\n\n" + B1.replace(":eyes:", "none (already replied)") + "\n"
        self.assertEqual(self.run_(t), t)
        self.assertEqual(self.run_('{"wakeAgent": false}\n'), '{"wakeAgent": false}\n')
        self.assertEqual(self.calls, [])


RESUME = "cd ~/code && omp --resume"
P812 = "### Mention 1 -- #dev -- from Bob at T\nMention: PTAL https://github.com/acme/api/pull/812"
B1_813 = B1.replace("812", "813").replace("Mention 1", "Mention 2")


class SessionTest(ProcBase):
    def test_reviewed_targets_filtered_per_target(self):
        self.seed({"ABC-401": entry("R0", 99000.0)})
        out = self.run_(digest(B1))
        self.assertEqual((self.calls, self.resumes), ([[PR812]], []))
        self.assertIn(f"review: S1 ({PR812}) -> {RESUME} S1 [skipped: ABC-401 already reviewed R0]",
                      out)
        self.assertEqual(self.table(), {"ABC-401": entry("R0", 99000.0),
                                        PR812: entry("S1", 100000.0)})

    def test_pr_same_rev_skipped_at_any_age(self):
        self.seed({PR812: entry("R0", 1000.0, rev=A)})
        out = self.run_(digest(P812), checker=rev_checker(A))
        self.assertIn(f"review: skipped ({PR812} already reviewed R0)", out)
        self.assertEqual((self.calls, self.resumes), ([], []))

    def test_pr_new_rev_resumes_same_session(self):
        self.seed({PR812: entry("R0", 99000.0, rev=A)})
        out = self.run_(digest(P812), checker=rev_checker(B))
        self.assertIn(f"review: resumed R0 ({PR812}, aaaaaaa..bbbbbbb) -> {RESUME} R0", out)
        self.assertEqual(self.calls, [])
        (sid, tgts, brief), = self.resumes
        self.assertEqual((sid, tgts), ("R0", [PR812]))
        for s in (f"git diff {A}..{B}", P812, "NEVER edit", "Never post to Slack"):
            self.assertIn(s, brief)
        self.assertEqual(self.table()[PR812],
                         entry("R0", 99000.0, rev=B, last_run=100000.0, runs=2))

    def test_unknown_rev_and_tickets_use_days(self):
        self.seed({PR812: entry("R0", 99000.0, rev=A), "ABC-5": entry("T0", 99000.0)})
        pr, ticket = digest(P812), digest(mblock("could you review ABC-5?"))
        for t in (pr, ticket):  # gh failed (head unknown) / ticket: reviewed 1000 s ago
            self.assertIn("already reviewed", self.run_(t))
        later = 99000.0 + 8 * 86400  # past SLACK_REVIEW_DAYS (7)
        self.assertIn(f"review: resumed R0 ({PR812}, aaaaaaa..?) -> {RESUME} R0",
                      self.run_(pr, now=later))
        self.assertIn(f"review: resumed T0 (ABC-5) -> {RESUME} T0", self.run_(ticket, now=later))
        os.environ["SLACK_REVIEW_DAYS"] = "0.001"  # 86 s
        self.assertIn("review: resumed T0", self.run_(ticket, now=later + 100))
        self.assertEqual([r[0] for r in self.resumes], ["R0", "T0", "T0"])
        self.assertEqual(self.table(later + 100)["ABC-5"]["runs"], 3)

    def test_new_and_resumed_targets_split(self):
        now = 10 * 86400.0
        self.seed({"ABC-401": entry("R0", now - 8 * 86400)})
        out = self.run_(digest(B1), now=now)
        self.assertIn(f"\nreview: S1 ({PR812}) -> {RESUME} S1\n"
                      f"review: resumed R0 (ABC-401) -> {RESUME} R0\n", out)
        self.assertEqual((self.calls, [r[1] for r in self.resumes]), ([[PR812]], [["ABC-401"]]))

    def test_other_agent_session_gets_a_new_run(self):
        now = 10 * 86400.0
        self.seed({"ABC-401": entry("C0", now - 8 * 86400, agent="claude"),
                   PR812: entry("M0", now - 8 * 86400, agent=None)})  # migrated: agent unknown
        self.run_(digest(B1), now=now)
        self.assertEqual((self.calls, self.resumes), ([[PR812, "ABC-401"]], []))
        self.assertEqual(self.table(now)["ABC-401"], entry("S1", now))

    def test_custom_always_new_run_no_busy_guard(self):
        os.environ.update(SLACK_REVIEW_AGENT="custom", SLACK_REVIEW_CMD="rev {brief}")
        now = 10 * 86400.0
        self.seed({"ABC-401": entry("/old.log", now - 8 * 86400, agent="custom",
                                    pid=os.getpid())})
        out = self.run_(digest(B1), now=now)
        self.assertIn("review: started (log S1)", out)
        self.assertEqual((self.calls, self.resumes), ([[PR812, "ABC-401"]], []))

    def test_busy_queues_then_next_tick_resumes(self):
        self.seed({PR812: entry("R0", 99000.0, rev=A, pid=os.getpid())})  # still running
        out = self.run_(digest(P812), checker=rev_checker(B))
        self.assertIn("review: busy R0 (update queued)", out)
        self.assertEqual(self.resumes, [])
        st = self.table()
        self.assertEqual(st[PR812]["pending"], [P812])
        st[PR812]["pid"] = dead_pid()
        self.seed(st)
        err = io.StringIO()
        with mock.patch("sys.stderr", err):  # a tick without new mentions drains the queue
            out = self.run_('{"wakeAgent": false}\n', now=100100.0, checker=rev_checker(B))
        self.assertEqual(out, '{"wakeAgent": false}\n')
        self.assertEqual(err.getvalue(), f"[slack-review] queued update: review: resumed R0 "
                                         f"({PR812}, aaaaaaa..bbbbbbb) -> {RESUME} R0\n")
        (sid, tgts, brief), = self.resumes
        self.assertEqual((sid, tgts), ("R0", [PR812]))
        self.assertIn(P812, brief)
        self.assertIn(f"git diff {A}..{B}", brief)
        e = self.table(100100.0)[PR812]
        self.assertEqual((e["pending"], e["runs"], e["rev"], e["last_run"]), ([], 2, B, 100100.0))

    def test_queued_update_joins_the_next_resume(self):
        q = P812.replace("PTAL", "PTAL, pushed fixes")
        self.seed({PR812: entry("R0", 1000.0, rev=A, pid=dead_pid(), pending=[q]),
                   "ABC-5": entry("R0", 1000.0, pid=dead_pid())})
        now = 10 * 86400.0  # both last ran > SLACK_REVIEW_DAYS ago
        self.run_(digest(mblock("could you review ABC-5?")), now=now)
        (sid, tgts, brief), = self.resumes  # one resume for both targets of R0
        self.assertEqual((sid, tgts), ("R0", ["ABC-5", PR812]))
        self.assertLess(brief.index(q), brief.index("could you review ABC-5?"))
        self.assertEqual([e["pending"] for e in self.table(now).values()], [[], []])

    def test_queued_update_dropped_when_no_review_needed(self):
        self.seed({PR812: entry("R0", 1000.0, rev=A, pid=dead_pid(), pending=[P812])})
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            self.run_(digest(B2), checker=lambda t: "merged" if "#" in t else None)
        self.assertEqual(err.getvalue(), "[slack-review] queued update: review: dropped queued "
                                         f"update for R0 ({PR812}: no review needed)\n")
        self.assertEqual(self.resumes, [])
        self.assertEqual(self.table()[PR812]["pending"], [])

    def test_cap_counts_resumes(self):
        os.environ["SLACK_REVIEW_MAX_SPAWNS"] = "1"
        self.seed({PR812: entry("R0", 1000.0, rev=A)})
        out = self.run_(digest(P812, B1_813), checker=rev_checker(B))
        self.assertEqual((len(self.resumes), self.calls), (1, []))
        self.assertIn("review: skipped (spawn cap reached)", out)

    def test_dry_run_resume_writes_nothing(self):
        self.seed({PR812: entry("R0", 1000.0, rev=A)})
        out = self.run_(digest(P812, B1_813), dry_run=True, checker=rev_checker(B))
        self.assertIn(f"review: (dry run, would resume R0 for: {PR812})", out)
        self.assertIn("review: (dry run, would spawn for: acme/api#813, ABC-401)", out)
        self.assertEqual((self.calls, self.resumes), ([], []))
        self.assertEqual(self.table(), {PR812: entry("R0", 1000.0, rev=A)})

    def test_failed_resume_keeps_entry(self):
        def bad(*a):
            raise rs.SpawnError("gone", "/tmp/l.err")
        self.seed({PR812: entry("R0", 1000.0, rev=A)})
        out = self.run_(digest(P812), checker=rev_checker(B), resumer=bad)
        self.assertIn("review: failed (gone; log /tmp/l.err)", out)
        self.assertEqual(self.table(), {PR812: entry("R0", 1000.0, rev=A)})

    def test_launch_pid_and_log_recorded(self):
        def spawner(block, targets, now):
            rs.LAUNCHED["S9"] = 4242
            rs.LOGS["S9"] = "/tmp/S9.jsonl"
            return "S9"
        self.run_(digest(P812), spawner=spawner)
        e = self.table()[PR812]
        self.assertEqual((e["pid"], e["log"]), (4242, "/tmp/S9.jsonl"))
        self.assertEqual((rs.LAUNCHED, rs.LOGS), ({}, {}))

    def test_started_run_saved_even_if_tick_crashes(self):
        def checker(t):
            if t == "acme/api#813":
                raise RuntimeError("boom")  # main() then prints the raw digest
        with self.assertRaises(RuntimeError):
            self.run_(digest(P812, B1_813), checker=checker)
        self.assertEqual(self.table(), {PR812: entry("S1", 100000.0)})  # no duplicate next tick

    def test_queued_update_of_other_agent_dropped(self):
        os.environ["SLACK_REVIEW_AGENT"] = "claude"  # switched since omp queued it
        self.seed({PR812: entry("R0", 1000.0, rev=A, pid=dead_pid(), pending=[P812])})
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            self.run_('{"wakeAgent": false}\n', checker=rev_checker(B))
        self.assertEqual(err.getvalue(), "[slack-review] queued update: review: dropped queued "
                                         f"update for R0 ({PR812}: agent is now claude)\n")
        self.assertEqual(self.resumes, [])
        e = self.table()[PR812]
        self.assertEqual((e["agent"], e["session"], e["pending"]), ("omp", "R0", []))

    def test_queued_target_checked_when_joined(self):
        now, checked = 10 * 86400.0, []
        self.seed({PR812: entry("R0", 1000.0, rev=A, pid=dead_pid(), pending=[P812]),
                   "ABC-5": entry("R0", 1000.0)})
        check = rev_checker(B)
        out = self.run_(digest(mblock("could you review ABC-5?")), now=now,
                        checker=lambda t: checked.append(t) or check(t))
        (sid, tgts, brief), = self.resumes
        self.assertEqual(tgts, ["ABC-5", PR812])
        self.assertIn(f"git diff {A}..{B}", brief)
        self.assertIn("aaaaaaa..bbbbbbb", out)
        self.assertEqual(self.table(now)[PR812]["rev"], B)
        self.assertEqual(checked, ["ABC-5", PR812])  # each target once per tick

    def test_queued_target_no_longer_needing_review_left_out(self):
        now = 10 * 86400.0
        self.seed({PR812: entry("R0", 1000.0, rev=A, pid=dead_pid(), pending=[P812]),
                   "ABC-5": entry("R0", 1000.0)})
        self.run_(digest(mblock("could you review ABC-5?")), now=now,
                  checker=lambda t: "merged" if "#" in t else None)
        (sid, tgts, brief), = self.resumes
        self.assertEqual(tgts, ["ABC-5"])
        self.assertNotIn(P812, brief)
        self.assertEqual(self.table(now)[PR812]["pending"], [])

    def test_failed_resume_not_retried_same_tick(self):
        now, calls = 10 * 86400.0, []

        def bad(sid, *a):
            calls.append(sid)
            raise rs.SpawnError("gone", "/tmp/l.err")
        self.seed({PR812: entry("R0", 1000.0, rev=A, pid=dead_pid(), pending=[P812]),
                   "ABC-5": entry("R0", 1000.0)})
        out = self.run_(digest(mblock("could you review ABC-5?")), now=now, resumer=bad,
                        checker=rev_checker(B))
        self.assertEqual(calls, ["R0"])  # the drain does not try R0 again this tick
        self.assertIn("review: failed (gone; log /tmp/l.err)", out)
        self.assertEqual(self.table(now)[PR812]["pending"], [P812])  # next tick retries


class IntentProcessTest(ProcBase):
    def test_real_negatives_skipped(self):
        for name, b in FX["negatives"].items():
            out = self.run_(digest(b, header=FX["header"]))
            self.assertEqual(rs.parse(out)[1][0], rs.annotate(
                b + "\n", "review: skipped (not a review request)"), name)
        self.assertEqual(self.calls, [])
        self.assertEqual(rs.load_state(self.state, 100000.0), {})

    def test_positives_spawn_scoped_targets(self):
        for p in FX["positives"].values():
            self.run_(digest(p["block"], header=FX["header"]))
        self.assertEqual(self.calls, [p["targets"] for p in FX["positives"].values()])

    def test_intent_without_scoped_target(self):
        b = (mblock("@sam could you review this?")
             + "\nThread (2 messages):\n[T] Bob: hello\n[T] Eve: ABC-5 maybe")
        out = self.run_(digest(b))
        self.assertIn("review: skipped (no target in mention or thread root)", out)
        self.assertEqual(self.calls, [])

    def test_no_target_anywhere_untouched(self):
        t = digest(mblock("@sam could you review this?"))
        self.assertEqual(self.run_(t), t)


class FakeJev:
    """urlopen stand-in: each answer is an exception or p(review)."""

    def __init__(self, *answers):
        self.answers, self.reqs = list(answers), []

    def __call__(self, req, timeout=None):
        self.reqs.append((req, timeout))
        a = self.answers.pop(0)
        if isinstance(a, BaseException):
            raise a
        return FakeResp(json.dumps({"answers": {"review": {"noul": a}},
                                    "model": "jev-1"}).encode())


class JevTest(ProcBase):
    def setUp(self):
        super().setUp()
        os.environ.update(SLACK_REVIEW_JEV="1", TYPESAFE_API_KEY="tk-secret")
        self.log = os.environ["SLACK_REVIEW_JEV_LOG"]

    def jev(self, *answers):
        fake = FakeJev(*answers)
        p = mock.patch("urllib.request.urlopen", fake)
        p.start()
        self.addCleanup(p.stop)
        return fake

    def rows(self):
        with open(self.log) as f:
            return [json.loads(line) for line in f]

    def test_low_p_skips_and_request_shape(self):
        fake = self.jev(0.29)
        out = self.run_(digest(B1))
        self.assertIn("review: skipped (not a review request (jev 0.29))", out)
        self.assertEqual(self.calls, [])
        (req, timeout), = fake.reqs
        self.assertEqual((req.full_url, req.get_method(), timeout),
                         ("https://api.typesafe.ai/v1/systemone", "POST", 15))
        self.assertEqual(req.get_header("Authorization"), "Bearer tk-secret")
        body = json.loads(req.data)
        self.assertEqual(body["model"], "jev-latest")
        self.assertEqual(body["state"], {
            "watched_user": "@sam",
            "mention": "@sam can you review #812 https://github.com/acme/api/pull/812 for ABC-401?",
            "thread": ["[Fri 11-06 10:18] Bob: ABC-400 is ready\n"
                       "continuation lines are indented 4 spaces"]})
        self.assertEqual(list(body["questions"]), ["review"])
        self.assertEqual(body["questions"]["review"]["type"], "noul")
        self.assertIn("not edit their own message", body["questions"]["review"]["instructions"])
        row, = self.rows()
        self.assertEqual(stat.S_IMODE(os.stat(self.log).st_mode), 0o600)
        self.assertEqual((row["p_review"], row["decision"], row["model"], row["error"]),
                         (0.29, "skip", "jev-1", None))
        self.assertEqual(row["permalink"], "https://x.slack.com/archives/C1/p123?thread_ts=1.2")
        self.assertTrue(row["regex"])
        for k in ("logged_at", "mention", "ms"):
            self.assertIn(k, row)
        with open(self.log) as f:
            self.assertNotIn("tk-secret", f.read())

    def test_high_p_reviews(self):
        self.jev(0.93)
        self.run_(digest(B1))
        self.assertEqual(self.calls, [["acme/api#812", "ABC-401"]])
        self.assertEqual(self.rows()[0]["decision"], "review")

    def test_min_env(self):
        os.environ["SLACK_REVIEW_JEV_MIN"] = "0.95"
        self.jev(0.93)
        self.assertIn("(not a review request (jev 0.93))", self.run_(digest(B1)))

    def test_default_min_is_0_8(self):
        self.jev(0.68, 0.8)  # 0.68: a triage ask that passed the old regex; real asks ~0.98
        self.assertIn("(not a review request (jev 0.68))", self.run_(digest(B1)))
        self.assertEqual(self.calls, [])
        self.run_(digest(B1))
        self.assertEqual(len(self.calls), 1)

    def test_error_falls_back_to_regex(self):
        # the exception text may echo the request header: only its type name is logged
        self.jev(urllib.error.URLError("down"), ValueError("Bearer tk-secret leaked"))
        self.run_(digest(B1, B1_813))
        self.assertEqual(len(self.calls), 2)
        rows = self.rows()
        self.assertEqual([(r["p_review"], r["decision"], r["error"]) for r in rows],
                         [(None, "review", "URLError"), (None, "review", "ValueError")])
        with open(self.log) as f:
            self.assertNotIn("tk-secret", f.read())

    def test_bad_p_is_an_error(self):
        self.jev(float("nan"), 1.5)
        self.run_(digest(B1, B1_813))
        self.assertEqual(len(self.calls), 2)  # regex alone
        self.assertEqual([r["error"] for r in self.rows()], ["ValueError", "ValueError"])

    def test_401_disables_for_tick(self):
        fake = self.jev(urllib.error.HTTPError("u", 401, "no", {}, None), 0.01)
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            self.run_(digest(B1, B1_813))
        self.assertEqual(len(fake.reqs), 1)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(err.getvalue(), "[slack-review] jev: auth rejected (HTTP 401)\n")
        self.assertEqual(self.rows()[0]["error"], "HTTPError 401")
        self.run_(digest(B1_813.replace("813", "814")))  # next tick asks Jev again
        self.assertEqual(len(fake.reqs), 2)

    def test_no_call_when_off_keyless_or_regex_negative(self):
        fake = self.jev()
        os.environ.pop("SLACK_REVIEW_JEV")  # off by default
        self.run_(digest(B1))
        os.environ["SLACK_REVIEW_JEV"] = "1"
        os.environ.pop("TYPESAFE_API_KEY")
        self.run_(digest(B1_813))
        os.environ["TYPESAFE_API_KEY"] = "tk-secret"
        self.run_(digest(FX["negatives"]["update_list"]))
        self.assertEqual(fake.reqs, [])
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(os.path.exists(self.log))

    def test_key_from_dotenv(self):
        os.environ.pop("TYPESAFE_API_KEY")
        with open(os.environ["HERMES_DOTENV"], "w") as f:
            f.write("OTHER=1\nTYPESAFE_API_KEY='tk-file'\n")
        fake = self.jev(0.9)
        self.run_(digest(B1))
        self.assertEqual(fake.reqs[0][0].get_header("Authorization"), "Bearer tk-file")

    def test_dry_run_logs_to_stderr(self):
        self.jev(0.9)
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            out = self.run_(digest(B1), dry_run=True)
        self.assertIn("would spawn for", out)
        self.assertFalse(os.path.exists(self.log))
        tag, line = err.getvalue().split(" ", 1)
        self.assertEqual((tag, json.loads(line)["p_review"]), ("[slack-review]", 0.9))


# CLI wrapper ----------------------------------------------------------------

FAKE_WATCH = """\
import os, sys
def env(name):
    return os.environ.get(name)
if __name__ == "__main__":
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "args"), "w") as f:
        f.write(" ".join(sys.argv[1:]))
    sys.stdout.write(%r)
    sys.exit(3)
"""


class WrapperTest(Env):
    def run_main(self, *args, output=SAMPLE):
        d = os.path.join(self.tmp, "scripts")
        os.makedirs(d)
        shutil.copy(SCRIPT, d)
        with open(os.path.join(d, "watch_mentions.py"), "w") as f:
            f.write(FAKE_WATCH % output)
        r = subprocess.run([sys.executable, os.path.join(d, "review_spawn.py"), *args],
                           env=dict(os.environ, PATH="/nonexistent"),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        r.child_args = rs._read(os.path.join(d, "args"))  # None: the watcher never ran
        return r

    def test_feature_off_byte_identical(self):
        os.environ.pop("SLACK_REVIEW_AGENT")
        r = self.run_main("--dry-run", output=SAMPLE.rstrip("\n"))
        self.assertEqual(r.stdout, SAMPLE.rstrip("\n"))
        self.assertEqual(r.returncode, 3)
        self.assertEqual(r.child_args, "--digest --react --dry-run")

    def test_dry_run_line(self):
        r = self.run_main("--dry-run")
        self.assertIn("review: (dry run, would spawn for: acme/api#812, ABC-401)", r.stdout)
        self.assertEqual(r.returncode, 3)
        self.assertFalse(os.path.exists(self.state))

    def test_error_falls_back_to_raw_digest(self):
        os.environ["SLACK_REVIEW_AGENT"] = "vim"
        r = self.run_main()
        self.assertEqual(r.stdout, SAMPLE)
        self.assertRegex(r.stderr, r"^\[slack-review\] error: ValueError: .*vim")
        self.assertEqual(r.returncode, 3)

    def test_sessions_table(self):
        now = time.time()
        rs.save_state(self.state, {
            PR812: entry("R0", now - 3600, rev=A, runs=2, pid=os.getpid()),  # alive: running
            "ABC-5": entry("/x.log", now - 60, agent="custom"),
            "ABC-6": entry("M0", now - 86400, agent=None)})  # migrated pre-2.7 row
        with open(self.state) as f:
            before = f.read()
        r = self.run_main("--sessions")
        self.assertEqual((r.returncode, r.child_args, r.stderr), (0, None, ""))
        at = lambda s: time.strftime("%Y-%m-%d %H:%M", time.localtime(s))  # noqa: E731
        self.assertEqual([re.split(r" {2,}", l) for l in r.stdout.splitlines()], [
            ["TARGET", "AGENT", "SESSION", "RUNS", "LAST RUN", "REV", "STATUS", "RESUME"],
            ["ABC-5", "custom", "/x.log", "1", at(now - 60), "-", "idle", "-"],
            [PR812, "omp", "R0", "2", at(now - 3600), "aaaaaaa", "running",
             "cd ~/code && omp --resume R0"],
            ["ABC-6", "?", "M0", "1", at(now - 86400), "-", "idle", "-"]])
        with open(self.state) as f:
            self.assertEqual(f.read(), before)

    def test_sessions_json(self):
        now = time.time()
        rs.save_state(self.state, {
            PR812: entry("R0", now - 3600, rev=A, runs=2, pid=os.getpid(), log="/tmp/R0.jsonl"),
            "ABC-401": entry("R0", now - 7200, created=now - 9000),  # same session: merged
            "followup:1234567890": entry("F0", now - 60, agent="claude"),
            "ABC-5": entry("/x.log", now - 60, agent="custom"),  # no session id: left out
            "ABC-6": entry("M0", now - 86400, agent=None)})
        with open(self.state) as f:
            before = f.read()
        r = self.run_main("--sessions", "--json")
        self.assertEqual((r.returncode, r.child_args, r.stderr), (0, None, ""))
        iso = lambda s: datetime.fromtimestamp(s).astimezone().isoformat(timespec="seconds")  # noqa: E731
        self.assertEqual(json.loads(r.stdout), {"sessions": [
            {"session": "F0", "kind": "followup", "targets": [], "agent": "claude",
             "first_run": iso(now - 60), "last_run": iso(now - 60), "runs": 1, "running": False,
             "pid": None, "log": None, "resume": "cd ~/code && claude --resume F0"},
            {"session": "R0", "kind": "review", "targets": ["ABC-401", PR812], "agent": "omp",
             "first_run": iso(now - 9000), "last_run": iso(now - 3600), "runs": 2,
             "running": True, "pid": os.getpid(), "log": "/tmp/R0.jsonl",
             "resume": "cd ~/code && omp --resume R0"},
            {"session": "M0", "kind": "review", "targets": ["ABC-6"], "agent": None,
             "first_run": iso(now - 86400), "last_run": iso(now - 86400), "runs": 1,
             "running": False, "pid": None, "log": None, "resume": None}]})
        with open(self.state) as f:
            self.assertEqual(f.read(), before)


# --followup (dashboard hook) -------------------------------------------------

FKEY = "https://x.slack.com/archives/C1/p1234567890"


def freq(**kw):
    return dict({"key": FKEY, "permalink": FKEY, "channel": "#dev", "sender": "Bob",
                 "at": "Fri 2026-11-06 10:20", "block": B1, "note": "check ABC-401",
                 "session": None}, **kw)


class FollowupBase(Env):
    NOW = 100000.0

    def setUp(self):
        super().setUp()
        self.launches = []

    def launcher(self, text, tgts, now, resume=None):
        self.launches.append((text, tgts, resume))
        sid = resume or f"F{len(self.launches)}"
        rs.LAUNCHED[sid] = 4242
        rs.LOGS[sid] = f"/tmp/{sid}.jsonl"
        return sid

    def go(self, **kw):
        return rs.followup(freq(**kw), now=self.NOW, launcher=self.launcher)

    def table(self):
        return rs.load_state(self.state, self.NOW)


class FollowupTest(FollowupBase):
    def test_new_session(self):
        self.assertEqual(self.go(), {"ok": True, "session": "F1", "log": "/tmp/F1.jsonl", "pid": 4242,
                                     "resume": "cd ~/code && omp --resume F1",
                                     "message": "started F1"})
        (text, tgts, resume), = self.launches
        self.assertEqual((tgts, resume), ([PR812], None))
        self.assertIn(B1, text)
        self.assertIn("## Your instruction\n\ncheck ABC-401\n", text)
        self.assertNotIn("gathered by the dashboard", text)  # no context in the request
        self.assertNotIn("F1", {**rs.LAUNCHED, **rs.LOGS})
        self.assertIn("NEVER edit files", text)  # the existing read-only rules
        e = self.table()[PR812]
        self.assertEqual((e["session"], e["agent"], e["runs"], e["pid"], e["last_run"], e["log"],
                          e["kind"]), ("F1", "omp", 1, 4242, self.NOW, "/tmp/F1.jsonl", "followup"))
        self.assertIn("F1", rs.sessions_table(self.NOW))  # listed by --sessions / Reviews tab

    def test_dashboard_context_goes_into_the_brief(self):
        ctx = "### Thread\n- Bob: see the shot\n\nImages:\n- /tmp/f/1-shot.png"
        self.go(context=ctx + "\n", mode="agent")
        text = self.launches[0][0]
        self.assertIn("## Slack thread and images (gathered by the dashboard)\n\n" + ctx + "\n\n", text)
        self.assertIn("read tool", text)
        self.assertLess(text.index(B1.strip()), text.index(ctx))
        self.assertLess(text.index(ctx), text.index("## Your instruction"))

    def test_no_target_and_empty_note(self):
        r = self.go(block=mblock("@sam fyi"), note="  ")
        self.assertTrue(r["ok"])
        text, tgts, _ = self.launches[0]
        self.assertEqual(tgts, ["followup:" + FKEY[-10:]])
        self.assertEqual(rs.NOTE_DEFAULT, "Follow up on this notification: look into the ticket and "
                         "find its PRs (GitHub, read only) for more context, then report what is being asked")
        self.assertIn(rs.NOTE_DEFAULT, text)
        self.assertEqual(list(self.table()), ["followup:1234567890"])

    def test_resume_owned_session(self):
        rs.save_state(self.state, {PR812: entry("F1", self.NOW - 500, pid=dead_pid())})
        r = self.go(session="F1", note="and the tests?")
        self.assertEqual((r["ok"], r["session"], r["message"]), (True, "F1", "resumed F1"))
        text, tgts, resume = self.launches[0]
        self.assertEqual((tgts, resume), ([PR812], "F1"))
        self.assertIn("resumed session", text)
        self.assertIn("and the tests?", text)
        e = self.table()[PR812]
        self.assertEqual((e["runs"], e["last_run"], e["created"]), (2, self.NOW, self.NOW - 500))

    def test_busy(self):
        rs.save_state(self.state, {PR812: entry("F1", self.NOW - 5, pid=os.getpid())})
        self.assertEqual(self.go(session="F1"), {"ok": False, "message": "busy F1"})
        self.assertEqual(self.launches, [])

    def test_unknown_or_foreign_session_starts_new(self):
        rs.save_state(self.state, {"ABC-9": entry("C1", self.NOW - 5, agent="claude")})
        for sid in ("gone", "C1"):
            self.assertEqual(self.go(session=sid, block=mblock("@sam x"))["message"],
                             f"started F{len(self.launches)}")
        self.assertEqual([l[2] for l in self.launches], [None, None])

    def test_existing_review_entry_is_not_replaced(self):
        rs.save_state(self.state, {PR812: entry("R0", self.NOW - 5, rev=A)})
        self.assertEqual(self.go()["message"], "started F1")
        t = self.table()
        self.assertEqual((t[PR812]["session"], t[PR812]["rev"]), ("R0", A))
        self.assertEqual(t["followup:1234567890"]["session"], "F1")

    def test_custom_never_resumes(self):
        os.environ.update(SLACK_REVIEW_AGENT="custom", SLACK_REVIEW_CMD="true {brief}")
        rs.save_state(self.state, {PR812: entry("/old.log", self.NOW - 5, agent="custom")})

        def launcher(text, tgts, now, resume=None):
            self.launches.append(resume)
            rs.LAUNCHED["/tmp/new.log"] = 77
            return "/tmp/new.log"

        r = rs.followup(freq(session="/old.log"), now=self.NOW, launcher=launcher)
        self.assertEqual(r, {"ok": True, "session": None, "resume": None, "log": "/tmp/new.log",
                             "pid": 77, "message": "started (log /tmp/new.log)"})
        self.assertEqual(self.launches, [None])

    def test_not_configured(self):
        os.environ.pop("SLACK_REVIEW_AGENT")
        r = self.go()
        self.assertEqual((r["ok"], self.launches), (False, []))
        self.assertIn("SLACK_REVIEW_AGENT", r["message"])
        os.environ["SLACK_REVIEW_AGENT"] = "vim"
        self.assertFalse(self.go()["ok"])
        os.environ.update(SLACK_REVIEW_AGENT="omp", SLACK_REVIEW_WORKDIR="")
        self.assertIn("SLACK_REVIEW_WORKDIR", self.go()["message"])
        self.assertFalse(os.path.exists(self.state))

    def test_spawn_error_is_a_handled_failure(self):
        def boom(*a, **kw):
            raise rs.SpawnError("cannot start omp: nope", "/tmp/x.err")

        r = rs.followup(freq(), now=self.NOW, launcher=boom)
        self.assertEqual(r, {"ok": False, "message": "failed (cannot start omp: nope)",
                             "log": "/tmp/x.err"})
        self.assertFalse(os.path.exists(self.state))

    def run_hook(self, stdin):
        return subprocess.run([sys.executable, str(SCRIPT), "--followup"], input=stdin,
                              env=dict(os.environ, PATH="/nonexistent"),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_main_prints_one_json_line_and_exits_0(self):
        os.environ.pop("SLACK_REVIEW_AGENT")  # nothing can be started
        for stdin in (json.dumps(freq()), "not json", "[1]"):
            r = self.run_hook(stdin)
            self.assertEqual(r.returncode, 0, r.stderr)
            lines = r.stdout.splitlines()
            self.assertEqual(len(lines), 1)
            out = json.loads(lines[0])
            self.assertEqual((out["ok"], bool(out["message"])), (False, True))


# Two writers of the session table ---------------------------------------------

STRESS = """\
import importlib.util, sys, time
spec = importlib.util.spec_from_file_location("rs", sys.argv[1])
rs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rs)
def launcher(*a, **k):
    time.sleep(0.3)
    return "S" + sys.argv[2]
r = rs.followup({"key": "notification-%02d" % int(sys.argv[2]), "block": "x"}, launcher=launcher)
assert r["ok"], r
"""


class TwoWritersTest(FollowupBase):
    """The cron tick and the dashboard's follow-up overlap: nobody's row is lost."""
    OTHER = "https://x.slack.com/archives/C1/p9999999999"

    def other(self, sid="F9", **kw):
        """A whole follow-up of the other process, on another notification."""
        r = rs.followup(freq(**dict({"key": self.OTHER, "block": mblock("@sam fyi")}, **kw)),
                        now=self.NOW, launcher=lambda *a, **k: sid)
        self.assertTrue(r["ok"], r)

    def tick(self, during=lambda: None, sid="S1", text=None, checker=lambda t: None):
        def start(*a):
            during()
            return sid
        return rs.process(text or digest(P812), now=self.NOW, spawner=start, resumer=start,
                          checker=checker)

    def go_during(self, during, **kw):
        def launcher(*a, **k):
            during()
            return self.launcher(*a, **k)
        kw.setdefault("block", mblock("@sam fyi"))
        return rs.followup(freq(**kw), now=self.NOW, launcher=launcher)

    def sessions(self):
        return sorted(e["session"] for e in self.table().values())

    def test_followup_during_a_tick(self):
        self.tick(self.other)
        self.assertEqual(self.sessions(), ["F9", "S1"])

    def test_tick_during_a_followup(self):
        self.go_during(self.tick)
        self.assertEqual(self.sessions(), ["F1", "S1"])

    def test_followup_during_a_followup(self):
        self.go_during(self.other)
        self.assertEqual(self.sessions(), ["F1", "F9"])

    def test_followup_while_a_later_check_is_slow(self):
        self.tick(text=digest(P812, mblock("could you review ABC-5?", 2)),
                  checker=lambda t: self.other() if t == "ABC-5" else None)
        self.assertEqual(self.sessions(), ["F9", "S1", "S1"])

    def test_same_pr_keeps_both_agents(self):
        """Either order: the review owns the PR, the follow-up has its own row."""
        for first in ("tick", "followup"):
            if os.path.exists(self.state):
                os.unlink(self.state)
            self.launches.clear()
            if first == "tick":
                self.tick(lambda: self.other(block=P812))
            else:
                self.go_during(self.tick, block=P812)
            t = self.table()
            self.assertEqual((t[PR812]["session"], len(t)), ("S1", 2), (first, t))
            row, = [e for k, e in t.items() if k.startswith("followup:")]
            self.assertEqual((row["kind"], row["runs"]), ("followup", 1))

    def test_same_notification_twice_keeps_both(self):
        self.go_during(lambda: self.other(key=FKEY))
        self.assertEqual(self.sessions(), ["F1", "F9"])

    def test_target_taken_since_the_tick_read_it(self):
        def checker(t):  # the slow part of a tick: a follow-up on the same PR starts and is recorded
            self.other(block=P812)
        out = self.tick(checker=checker)
        self.assertIn(f"review: skipped ({PR812} already reviewed F9)", out)
        self.assertEqual(self.sessions(), ["F9"])

    def test_one_session_is_never_resumed_twice(self):
        seed = {PR812: entry("R0", self.NOW - 500, rev=A, pid=dead_pid())}
        got = []
        rs.save_state(self.state, seed)
        self.tick(lambda: got.append(self.go(session="R0")), sid="R0", checker=rev_checker(B))
        self.assertEqual((got, self.launches), ([{"ok": False, "message": "busy R0"}], []))
        rs.save_state(self.state, seed)
        self.go_during(lambda: got.append(self.tick(sid="no", checker=rev_checker(B))),
                       session="R0", block=P812)
        self.assertIn("review: busy R0 (update queued)", got[1])
        e = self.table()[PR812]  # queued while the other one ran: still queued
        self.assertEqual((e["session"], e["runs"], e["pending"]), ("R0", 2, [P812]))

    def test_block_queued_right_before_a_resume_is_kept(self):
        """The brief is already written when another tick queues one more block."""
        late = P812.replace("PTAL", "PTAL again")
        rs.save_state(self.state, {PR812: entry("R0", self.NOW - 500, rev=A)})
        real, calls = rs.build_followup, []

        def build(*a):
            with rs.table(self.state, self.NOW) as rows:
                rows[PR812]["pending"] = [late]
            calls.append(real(*a))
            return calls[-1]
        with mock.patch.object(rs, "build_followup", build), mock.patch("sys.stderr", io.StringIO()):
            self.tick(sid="R0", checker=rev_checker(B))
        self.assertEqual((len(calls), self.table()[PR812]["pending"]), (1, [late]))

    def test_failed_resume_frees_the_session(self):
        rs.save_state(self.state, {PR812: entry("R0", self.NOW - 500, rev=A)})

        def boom(*a, **k):
            raise rs.SpawnError("gone", "/tmp/l.err")
        rs.followup(freq(session="R0"), now=self.NOW, launcher=boom)
        self.assertEqual(self.table(), {PR812: entry("R0", self.NOW - 500, rev=A)})

    def test_only_own_rows_are_written(self):
        """Rows the other side changed or removed in the meantime stay changed or removed."""
        old = self.NOW - 29 * 86400
        rs.save_state(self.state, {"ABC-1": entry("a", old), "ABC-2": entry("b", old)})

        def other():
            with open(self.state) as f:
                t = json.load(f)
            del t["ABC-1"]
            t["ABC-2"]["runs"] = 7
            rs.save_state(self.state, t)
        self.tick(other)
        t = self.table()
        self.assertEqual((sorted(t), t["ABC-2"]["runs"]), (["ABC-2", PR812], 7))

    def test_pruned_row_does_not_come_back(self):
        rs.save_state(self.state, {"ABC-1": entry("a", self.NOW - 31 * 86400)})
        self.tick()
        with open(self.state) as f:
            self.assertEqual(list(json.load(f)), [PR812])

    def hold_lock(self):
        fd = os.open(self.state + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)

    def test_lock_busy_before_a_start_starts_nothing(self):
        self.hold_lock()
        with mock.patch.object(rs, "LOCK_WAIT", 0.1):
            r = self.go()
            out = self.tick(lambda: self.fail("started"))
        self.assertEqual((r["ok"], self.launches), (False, []))
        self.assertIn("session table", r["message"])
        self.assertRegex(out, r"review: failed \(session table .*nothing was started\)")

    def test_lock_busy_after_a_start_still_records_it(self):
        err = io.StringIO()
        with mock.patch.object(rs, "LOCK_WAIT", 0.1), mock.patch("sys.stderr", err):
            r = self.go_during(self.hold_lock)
        self.assertEqual((r["ok"], self.sessions()), (True, ["F1"]))
        self.assertIn("lock", err.getvalue())

    def test_unsaved_start_is_reported(self):
        err = io.StringIO()
        with mock.patch.object(rs, "save_state", side_effect=OSError("disk full")), \
                mock.patch("sys.stderr", err):
            r = self.go()
            out = self.tick()
        self.assertEqual((r["ok"], r["session"]), (True, "F1"))
        self.assertIn("disk full", r["message"])
        self.assertIn(f"review: S1 ({PR812})", out)
        self.assertIn("S1", err.getvalue())

    def test_many_processes(self):
        ps = [subprocess.Popen([sys.executable, "-c", STRESS, str(SCRIPT), str(i)],
                               stderr=subprocess.PIPE, text=True) for i in range(8)]
        for p in ps:
            self.assertEqual((p.communicate()[1], p.returncode), ("", 0))
        with open(self.state) as f:
            self.assertEqual(len(json.load(f)), 8)
        self.assertEqual(stat.S_IMODE(os.stat(self.state + ".lock").st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
