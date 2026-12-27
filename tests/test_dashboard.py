#!/usr/bin/env python3
"""Tests for skills/slack/slack-mention-watch/scripts/dashboard.py (no network, no real hermes).

Run:  python3 -m unittest -v tests.test_dashboard
"""

import hashlib
import http.client
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "skills/slack/slack-mention-watch/scripts/dashboard.py"
_spec = importlib.util.spec_from_file_location("dashboard_under_test", SCRIPT)
dash = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dash)

DIGEST, ALERTS, EXTRA = "aaa111", "bbb222", "ccc333"
P1 = "https://x.slack.com/archives/C1/p111?thread_ts=1.2"
P2 = "https://x.slack.com/archives/C2/p222"
P3 = "https://x.slack.com/archives/C3/p333"
INTRO = ("## Script Output\nThe following data was collected by a pre-run script. "
         "Use it as context for your analysis.\n\n```\n")
PROMPT = "\n```\n\nYou receive new Slack @mentions of the user.\n### Mention 9 -- not a block\n"
OUT1 = "\n".join([
    "NEW MENTIONS: 2   (watched user: @sam)   now: Fri 2026-11-06 10:30 +07",
    "",
    "### Mention 1 -- #dev -- from Bob at Fri 2026-11-06 10:20",
    f"Permalink: {P1}",
    "Mention: @sam can you review <https://github.com/acme/api/pull/812|#812>?",
    "    second line",
    "Reacted: :eyes:",
    "review: S1 (acme/api#812) -> cd ~/code && omp --resume S1",
    "Thread (2 messages):",
    "[Fri 11-06 10:18] Bob: the fix is ready",
    "[Fri 11-06 10:20] Bob: @sam can you review it?",
    "",
    "### Mention 2 -- DM -- from Eve at Fri 2026-11-06 10:25",
    f"Permalink: {P2}",
    "Mention: @sam thanks for the help",
    "(thread context unavailable: ratelimited)",
])
OUT2 = "\n".join([
    "NEW MENTIONS: 1   (watched user: @sam)   now: Fri 2026-11-06 09:30 +07",
    "",
    "### Mention 1 -- #dev -- from Bob at Fri 2026-11-06 10:20",
    f"Permalink: {P1}",
    "Mention: duplicate of the first one",
])
OUT_OLD = "\n".join([
    "NEW MENTIONS: 1   (watched user: @sam)   now: Mon 2026-10-26 09:30 +07",
    "",
    "### Mention 1 -- #old -- from Dan at Mon 2026-10-26 09:00",
    f"Permalink: {P3}",
    "Mention: ancient ping",
])


def job(id, name, script=None, **kw):
    return dict({"id": id, "name": name, "script": script, "enabled": True, "state": "scheduled",
                 "no_agent": False, "schedule": {"kind": "interval", "minutes": 5,
                                                 "display": "every 5m"},
                 "schedule_display": "every 5m", "next_run_at": "2026-11-22T10:05:00+07:00",
                 "last_run_at": "2026-11-22T10:00:00+07:00", "last_status": "ok",
                 "last_error": None, "paused_at": None}, **kw)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "hermes-home"
        (self.home / "cron").mkdir(parents=True)
        (self.home / "scripts").mkdir()
        self.log = Path(self.tmp.name) / "hermes.log"
        self.bin = self.fake_hermes("ok", 0)
        env = mock.patch.dict(os.environ, {
            "HERMES_HOME": str(self.home), "HERMES_BIN": str(self.bin),
            "HERMES_DOTENV": str(self.home / ".env"), "SLACK_DASHBOARD_RETENTION_DAYS": "0",
            "SLACK_REVIEW_STATE": str(self.home / "scripts" / "review.json")})
        env.start()
        self.addCleanup(env.stop)
        self.now = time.time()
        for k in ("SLACK_DASHBOARD_TRIAGE", "SLACK_DASHBOARD_FOLLOWUP_CMD", "SLACK_REVIEW_AGENT"):
            os.environ.pop(k, None)  # patch.dict above restores them
        self.write_jobs()
        self.write_dbs()

    def fake_hermes(self, name, code):
        p = Path(self.tmp.name) / f"hermes-{name}"
        p.write_text("#!/usr/bin/env python3\nimport json, sys\n"
                     f"open({str(self.log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                     + ("" if code == 0 else "sys.stderr.write('boom: job is locked\\n')\n")
                     + f"sys.exit({code})\n")
        p.chmod(0o755)
        return p

    def calls(self):
        return [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []

    def write_jobs(self):
        s = self.home / "scripts"
        (s / "resume_alerts.sh").write_text(f"#!/bin/bash\nhermes cron resume {ALERTS}\n")
        (s / "off.sh").write_text(f"hermes cron resume {DIGEST}\n")
        (s / "near.sh").write_text(f"hermes cron resume {DIGEST}2 x{DIGEST} {DIGEST}_b\n")
        self.jobs = [
            job(DIGEST, "slack-mention-digest", "slack_mention_digest_cron.py", model="m-1"),
            job(ALERTS, "my-alerts", "/abs/path/slack_mention_watch_cron.py", enabled=False,
                state="paused", paused_at="2026-11-22T09:00:00+07:00", no_agent=True),
            job(EXTRA, "slack-mention-extra"),
            job("hhh999", "resume-my-alerts", "resume_alerts.sh", no_agent=True,
                next_run_at="2026-11-25T08:00:00+07:00",
                schedule={"kind": "once", "display": "once at 2026-11-25 08:00"}),
            job("off000", "resume-off", "off.sh", no_agent=True, enabled=False),
            job("near00", "resume-near", "near.sh", no_agent=True),
            job("gone00", "resume-gone", "missing.sh", no_agent=True),
            job("zzz000", "daily-report", "report.py"),
        ]
        (self.home / "cron" / "jobs.json").write_text(json.dumps({"jobs": self.jobs}))

    def write_dbs(self):
        c = sqlite3.connect(self.home / "state.db")
        c.execute("CREATE TABLE sessions(id TEXT, source TEXT, title TEXT, model TEXT,"
                  " started_at REAL, message_count INTEGER)")
        c.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id TEXT, role TEXT,"
                  " content TEXT, timestamp REAL)")
        t = "slack-mention-digest \u00b7 Nov 06 10:30"
        n = self.now
        sessions = [("s1", "cron", t, "m-1", n - 3600, 2), ("s2", "cron", t, "m-1", n - 7200, 2),
                    ("gate", "cron", t, "m-1", n - 60, 0),
                    ("other", "cron", "slack-mention-digest-other \u00b7 Nov 06", "m-1", n - 50, 2),
                    ("cli", "cli", t, "m-1", n - 40, 2),
                    ("old", "cron", t, "m-0", n - 10 * 86400, 2)]
        c.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?)", sessions)
        msgs = [("s1", "user", INTRO + OUT1 + PROMPT), ("s1", "assistant", ""),
                ("s1", "assistant", "REVIEW\n- Bob asks for a review of #812 <b>now</b>"),
                ("s2", "user", INTRO + OUT2 + PROMPT), ("s2", "assistant", " [SILENT]\n"),
                ("gate", "user", INTRO + OUT1 + PROMPT),
                ("other", "user", INTRO + OUT1 + PROMPT), ("other", "assistant", "other job"),
                ("cli", "user", INTRO + OUT1 + PROMPT), ("cli", "assistant", "typed by hand"),
                ("old", "user", INTRO + OUT_OLD + PROMPT), ("old", "assistant", "NO ACTION old")]
        c.executemany("INSERT INTO messages(session_id, role, content, timestamp) VALUES (?,?,?,?)",
                      [(*m, n + i) for i, m in enumerate(msgs)])
        c.commit()
        c.close()
        c = sqlite3.connect(self.home / "cron" / "executions.db")
        c.execute("CREATE TABLE executions(id TEXT, job_id TEXT, status TEXT, claimed_at TEXT,"
                  " started_at TEXT, finished_at TEXT, error TEXT, delivery_outcome TEXT)")
        rows = [("e1", DIGEST, "completed", "suppressed", None),
                ("e2", DIGEST, "completed", "delivered", None),
                ("e3", DIGEST, "failed", "delivered", "provider 403"),
                ("e4", DIGEST, "missed", None, None),
                ("e5", DIGEST, "unknown", None, "lost"),
                ("e6", DIGEST, "running", None, None),
                ("e7", DIGEST, "completed", "suppressed", None),
                ("x1", "zzz000", "failed", None, "not ours")]
        c.executemany("INSERT INTO executions VALUES (?,?,?,?,?,?,?,?)",
                      [(i, j, s, f"2026-11-22T10:0{k}:00+07:00", None,
                        f"2026-11-22T10:0{k}:05+07:00", e, o)
                       for k, (i, j, s, o, e) in enumerate(rows)])
        c.commit()
        c.close()


class JobsTest(Base):
    def test_watched_detection(self):
        ids = lambda **kw: [j["id"] for j in dash.watched_jobs(dash.load_jobs(), **kw)]  # noqa: E731
        self.assertEqual(ids(), [DIGEST, ALERTS, EXTRA])
        self.assertEqual(ids(ids=["zzz000"]), ["zzz000"])
        self.assertEqual(ids(ids=["nope"]), [])

    def test_missing_or_corrupt_jobs_file(self):
        (self.home / "cron" / "jobs.json").write_text("{not json")
        self.assertEqual(dash.status()["jobs"], [])
        (self.home / "cron" / "jobs.json").unlink()
        self.assertEqual(dash.status()["jobs"], [])

    def test_helper_detection(self):
        by = {j["id"]: j for j in dash.status()["jobs"]}
        self.assertEqual(by[ALERTS]["scheduled_resume"],
                         {"job_id": "hhh999", "run_at": "2026-11-25T08:00:00+07:00"})
        # disabled helper, near-miss tokens and a helper whose script is gone do not count
        self.assertIsNone(by[DIGEST]["scheduled_resume"])
        self.assertIsNone(by[EXTRA]["scheduled_resume"])

    def test_status_shape(self):
        st = dash.status()
        self.assertEqual(sorted(st), ["ask_agent", "away", "followup_agent", "jobs", "now", "retention"])
        self.assertIsNone(st["away"])  # no watcher state file: no catch-up
        self.assertEqual(sorted(st["retention"]),
                         ["days", "error", "followups_deleted", "last_run", "sessions_deleted"])
        datetime.fromisoformat(st["now"])
        j = st["jobs"][1]
        self.assertEqual({k: j[k] for k in ("id", "name", "enabled", "state", "schedule", "paused_at")},
                         {"id": ALERTS, "name": "my-alerts", "enabled": False, "state": "paused",
                          "schedule": "every 5m", "paused_at": "2026-11-22T09:00:00+07:00"})
        for k in ("next_run_at", "last_run_at", "last_status", "last_error", "scheduled_resume"):
            self.assertIn(k, j)


class RepliesTest(Base):
    def test_parse_kind_line(self):  # a digest add-on's `Kind:` line (not a DM) becomes `kind`
        text = ("NEW MENTIONS: 1   now: Wed 2026-12-09 09:30 +07\n\n"
                "### Mention 1 -- Jira ABC-5 -- from Bob at Tue 2026-12-08 23:28\n"
                "Ticket: ABC-5 Access UX\nKind: Jira review on your ticket (assigned back to you)\n"
                "Mention: Review: two things to address before merge\nJira class: FIX\n```\n")
        m, = dash.parse_mentions(text)
        self.assertEqual((m["kind"], m["dm"], m["text"]),
                         ("Jira review on your ticket (assigned back to you)", 0,
                          "Review: two things to address before merge"))

    def test_parse_mentions(self):
        ms = dash.parse_mentions(INTRO + OUT1 + PROMPT)
        self.assertEqual(ms, [
            {"channel": "#dev", "sender": "Bob", "at": "Fri 2026-11-06 10:20", "permalink": P1,
             "text": "@sam can you review <https://github.com/acme/api/pull/812|#812>?\nsecond line",
             "reacted": ":eyes:",
             "review": "S1 (acme/api#812) -> cd ~/code && omp --resume S1", "dm": 0,
             "block": "\n".join(OUT1.split("\n")[2:11])},
            {"channel": "DM", "sender": "Eve", "at": "Fri 2026-11-06 10:25", "permalink": P2,
             "text": "@sam thanks for the help", "reacted": "", "review": "", "dm": 0,
             "block": "\n".join(OUT1.split("\n")[12:])}])
        self.assertEqual(dash.parse_mentions("no digest here\n### Mention 1 -- a -- from b at c"), [])
        self.assertEqual(dash.parse_mentions(None), [])

    def test_replies(self):
        r = dash.replies(DIGEST)
        self.assertEqual(r["total"], 3)
        self.assertEqual([i["session_id"] for i in r["items"]], ["s1", "s2", "old"])  # newest first
        s1, s2, _ = r["items"]
        self.assertEqual((s1["silent"], s1["model"], s1["reply"]),
                         (False, "m-1", "REVIEW\n- Bob asks for a review of #812 <b>now</b>"))
        self.assertEqual([m["permalink"] for m in s1["mentions"]], [P1, P2])
        self.assertAlmostEqual(datetime.fromisoformat(s1["started_at"]).timestamp(),
                               self.now - 3600, places=3)
        self.assertTrue(s2["silent"])

    def test_replies_filter_and_paging(self):
        self.assertEqual([i["session_id"] for i in dash.replies(DIGEST, q="BOB ASKS")["items"]], ["s1"])
        self.assertEqual([i["session_id"] for i in dash.replies(DIGEST, q="ancient")["items"]], ["old"])
        r = dash.replies(DIGEST, limit=1, offset=1)
        self.assertEqual((r["total"], [i["session_id"] for i in r["items"]]), (3, ["s2"]))
        self.assertEqual(dash.replies(EXTRA), {"items": [], "total": 0, "open": 0})
        hours = lambda h: [i["session_id"] for i in dash.replies(DIGEST, hours=h)["items"]]
        self.assertEqual((hours(1.5), hours(3), hours(24 * 30)), (["s1"], ["s1", "s2"], ["s1", "s2", "old"]))
        with self.assertRaises(dash.BadRequest):
            dash.replies("zzz000")

    def test_open_counts_the_replies_not_done(self):  # the Bot replies badge
        r = dash.replies(DIGEST, hours=3)
        self.assertEqual(r["open"], 1)  # s1; s2 is silent
        self.assertEqual(dash.replies(DIGEST, hours=3, q="no such text")["open"], 1)  # a search does not change it
        dash.set_triage(next(i["key"] for i in r["items"] if i["session_id"] == "s1"), done=True)
        self.assertEqual(dash.replies(DIGEST, hours=3)["open"], 0)

    def test_mentions_window_and_dedupe(self):
        ms = dash.mentions(DIGEST, hours=24)["items"]
        self.assertEqual([(m["permalink"], m["session_id"]) for m in ms], [(P2, "s1"), (P1, "s1")])
        self.assertEqual(ms[1]["reacted"], ":eyes:")
        self.assertEqual(dash.mentions(DIGEST, hours=0.5)["items"], [])
        self.assertEqual([m["permalink"] for m in dash.mentions(DIGEST, hours=24 * 30)["items"]],
                         [P2, P1, P3])

    def test_missing_state_db(self):
        (self.home / "state.db").unlink()
        self.assertEqual(dash.replies(DIGEST), {"items": [], "total": 0, "open": 0})
        self.assertEqual(dash.mentions(DIGEST)["items"], [])
        self.assertFalse((self.home / "state.db").exists())  # a read-only open creates nothing


class ActivityTest(Base):
    def test_classification_and_counts(self):
        a = dash.activity(DIGEST)
        self.assertEqual(a["counts"], {"nothing_new": 2, "sent": 1, "error": 2, "missed": 1})
        self.assertEqual([(i["id"], i["outcome"]) for i in a["items"]], [
            ("e7", "nothing_new"), ("e6", "running"), ("e5", "error"), ("e4", "missed"),
            ("e3", "error"), ("e2", "sent"), ("e1", "nothing_new")])
        self.assertEqual(a["items"][4]["error"], "provider 403")
        self.assertEqual(sorted(a["items"][0]), ["away", "claimed_at", "error", "finished_at", "id",
                                                 "outcome", "status"])
        self.assertEqual(len(dash.activity(DIGEST, limit=2)["items"]), 2)

    def test_total_and_errors(self):  # the bar's "N of total" and the Activity badge
        a = dash.activity(DIGEST, limit=2)
        self.assertEqual((len(a["items"]), a["total"], a["errors"]), (2, 7, 2))
        self.assertEqual(dash.activity(DIGEST, hours=24 * 3650)["errors"], 2)
        self.assertEqual(dash.activity(DIGEST, hours=1e-6)["errors"], 0)  # none ended in the last instant

    def test_missing_db(self):
        (self.home / "cron" / "executions.db").unlink()
        self.assertEqual(dash.activity(DIGEST)["items"], [])


class ReviewsTest(Base):
    def test_empty_state(self):
        r = dash.reviews()
        self.assertEqual((r["rows"], r["running"], r["setup"]), ([], 0, True))
        self.assertTrue(r["note"])

    def test_rows(self):
        Path(os.environ["SLACK_REVIEW_STATE"]).write_text(json.dumps({"acme/api#812": {
            "session": "R0", "agent": "omp", "created": self.now, "last_run": self.now,
            "runs": 2, "rev": "a" * 40, "pid": None, "pending": []}}))
        r = dash.reviews()
        rows = r["rows"]
        self.assertEqual(r["running"], 0)  # the Reviews badge counts STATUS "running"
        self.assertEqual(len(rows), 1)
        self.assertEqual({k: rows[0][k] for k in ("TARGET", "AGENT", "SESSION", "RUNS", "REV", "STATUS")},
                         {"TARGET": "acme/api#812", "AGENT": "omp", "SESSION": "R0", "RUNS": "2",
                          "REV": "aaaaaaa", "STATUS": "idle"})


class ControlTest(Base):
    def test_pause(self):
        r = dash.control(DIGEST, "pause")
        self.assertTrue(r["ok"])
        self.assertEqual(r["status"]["id"], DIGEST)
        self.assertEqual(self.calls(), [["cron", "pause", DIGEST]])

    def test_resume_removes_helper_first(self):
        self.assertTrue(dash.control(ALERTS, "resume")["ok"])
        self.assertEqual(self.calls(), [["cron", "remove", "hhh999"], ["cron", "resume", ALERTS]])

    def test_resume_without_helper(self):
        dash.control(DIGEST, "resume")
        self.assertEqual(self.calls(), [["cron", "resume", DIGEST]])

    def test_pause_until(self):
        until = (datetime.now() + timedelta(days=2)).replace(microsecond=0)
        r = dash.control(ALERTS, "pause_until", until.isoformat())
        self.assertTrue(r["ok"], r)
        iso = until.astimezone().isoformat()
        name = f"slack_dashboard_resume_{ALERTS}.sh"
        self.assertEqual(self.calls(), [
            ["cron", "pause", ALERTS], ["cron", "remove", "hhh999"],
            ["cron", "create", iso, "--name", "resume-my-alerts", "--script", name, "--no-agent",
             "--deliver", "local", "--catch-up", "on"]])
        helper = self.home / "scripts" / name
        self.assertEqual(stat.S_IMODE(helper.stat().st_mode), 0o700)
        body = helper.read_text()
        self.assertTrue(body.startswith("#!/bin/bash\n"))
        self.assertIn(f"{self.bin} cron resume {ALERTS}", body)
        self.assertIn("resumed my-alerts", body)
        self.assertIn("FAILED", body)
        self.assertIn(f"hermes cron resume {ALERTS}", body)

    def test_pause_until_accepts_an_offset(self):
        until = (datetime.now().astimezone() + timedelta(hours=3)).replace(microsecond=0)
        self.assertTrue(dash.control(DIGEST, "pause_until", until.isoformat())["ok"])
        self.assertEqual(self.calls()[-1][2], until.isoformat())

    def test_pause_until_rejects_bad_times(self):
        past = (datetime.now() - timedelta(minutes=1)).isoformat()
        for until in (past, "next tuesday", "", None, 5):
            with self.assertRaises(dash.BadRequest, msg=repr(until)):
                dash.control(DIGEST, "pause_until", until)
        self.assertEqual(self.calls(), [])
        self.assertEqual(list((self.home / "scripts").glob("slack_dashboard_resume_*")), [])

    def test_cancel_resume(self):
        self.assertTrue(dash.control(ALERTS, "cancel_resume")["ok"])
        self.assertEqual(self.calls(), [["cron", "remove", "hhh999"]])
        with self.assertRaises(dash.BadRequest):
            dash.control(DIGEST, "cancel_resume")

    def test_rejects_unknown_job_and_action(self):
        for j, a in (("zzz000", "pause"), ("hhh999", "resume"), ("nope", "pause"),
                     (DIGEST, "remove"), (DIGEST, ""), (None, "pause")):
            with self.assertRaises(dash.BadRequest, msg=(j, a)):
                dash.control(j, a)
        self.assertEqual(self.calls(), [])

    def test_shell_unsafe_job_fields(self):
        evil = "x; touch /tmp/pwned"
        self.jobs.append(job(evil, "slack-mention-evil"))
        self.jobs[0]["name"] = "slack-mention-digest'; rm -rf ~ #"
        (self.home / "cron" / "jobs.json").write_text(json.dumps({"jobs": self.jobs}))
        with self.assertRaises(dash.BadRequest):
            dash.control(evil, "pause_until", (datetime.now() + timedelta(days=1)).isoformat())
        dash.control(DIGEST, "pause_until", (datetime.now() + timedelta(days=1)).isoformat())
        body = (self.home / "scripts" / f"slack_dashboard_resume_{DIGEST}.sh").read_text()
        self.assertIn("'\"'\"'", body)  # the quote in the name is shell-escaped

    def test_failure_surfaces_stderr(self):
        with mock.patch.dict(os.environ, {"HERMES_BIN": str(self.fake_hermes("fail", 1))}):
            r = dash.control(DIGEST, "pause")
            self.assertEqual((r["ok"], r["status"]["id"]), (False, DIGEST))
            self.assertIn("boom: job is locked", r["message"])
            until = (datetime.now() + timedelta(days=1)).isoformat()
            self.assertFalse(dash.control(DIGEST, "pause_until", until)["ok"])
        # a failed pause stops the sequence: nothing is created
        self.assertEqual(self.calls(), [["cron", "pause", DIGEST]] * 2)

    def test_missing_binary(self):
        with mock.patch.dict(os.environ, {"HERMES_BIN": str(self.home / "no-such-hermes")}):
            r = dash.control(DIGEST, "pause")
        self.assertFalse(r["ok"])
        self.assertTrue(r["message"])


class LiveTest(Base):
    def test_runs_recent_and_returns_output(self):
        done = mock.Mock(stdout="No @sam mentions in the last 2 h.\n", stderr="", returncode=0)
        with mock.patch.object(dash.subprocess, "run", return_value=done) as run:
            self.assertEqual(dash.live("2"), {"output": done.stdout, "exit": 0})
        argv = run.call_args.args[0]
        self.assertEqual((os.path.basename(argv[1]), argv[2:]), ("watch_mentions.py", ["--recent", "2"]))
        self.assertEqual(run.call_args.kwargs["timeout"], 120)
        self.assertFalse(run.call_args.kwargs.get("shell"))
        for bad in ("abc", "-1", "0", "nan", "99999", "1; ls"):
            with self.assertRaises(dash.BadRequest, msg=bad):
                dash.live(bad)


class HttpBase(Base):
    def setUp(self):
        super().setUp()
        self.start()

    def start(self, job_ids=None):
        self.srv = dash.make_server(0, job_ids)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def req(self, method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(c.close)
        data = None if body is None else json.dumps(body).encode()
        c.request(method, path, body=data, headers={k.replace("_", "-"): v for k, v in headers.items()})
        r = c.getresponse()
        raw = r.read().decode()
        return r.status, r.getheader("Content-Type"), raw

    def post(self, body, token=None, path="/api/control", **headers):
        headers.setdefault("X_CSRF_Token", self.srv.token if token is None else token)
        return self.req("POST", path, body, **headers)


def burst(test, srv):
    """100 connections at once to a server that has not accepted any yet: all must get a place."""
    held = []
    try:
        for i in range(100):
            try:
                held.append(socket.create_connection(srv.server_address, timeout=2))
            except OSError as e:
                test.fail(f"connection {i + 1} of 100: {e!r}")
    finally:
        for s in held:
            s.close()


def png_size(data):
    """(width, height, colour type) of a PNG; type 2 has no alpha channel."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR", data[:16]
    return (*struct.unpack(">II", data[16:24]), data[25])


class IconTest(HttpBase):
    def get(self, path, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(c.close)
        c.request("GET", path, headers={k.replace("_", "-"): v for k, v in headers.items()})
        r = c.getresponse()
        return r.status, r.headers, r.read()

    def test_icons(self):
        for path, size in (("/apple-touch-icon.png", (180, 180, 2)), ("/favicon.ico", (32, 32, 6))):
            for site in ({}, {"Sec_Fetch_Site": "cross-site"}):  # a browser's own icon fetch may say so
                status, heads, body = self.get(path, **site)
                self.assertEqual((status, heads["Content-Type"], heads["X-Content-Type-Options"]),
                                 (200, "image/png", "nosniff"), path)
                self.assertEqual(png_size(body), size)
                self.assertEqual(int(heads["Content-Length"]), len(body))
                self.assertLess(len(body), 8192)
            self.assertEqual(self.get(path, Host="evil.example")[0], 403)
            self.assertEqual(self.post({}, path=path)[0], 404)
        for path in ("/favicon.png", "/favicon.svg", "/dashboard.py", "/apple-touch-icon.png/",
                     "/../scripts/favicon.png"):
            self.assertEqual(self.get(path)[0], 404, path)

    def test_page_links_the_icons_and_csp_allows_only_our_own(self):
        _, heads, page = self.get("/")
        head = page.decode().partition("</head>")[0]
        self.assertIn('<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">', head)
        self.assertIn('<link rel="icon" type="image/png" sizes="32x32" href="/favicon.ico">', head)
        self.assertEqual(heads["Content-Security-Policy"],
                         "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; "
                         f"connect-src 'self'; script-src 'nonce-{self.srv.nonce}'; base-uri 'none'; "
                         "form-action 'none'; frame-ancestors 'none'")


class HttpTest(HttpBase):
    def test_page_and_api(self):
        code, ctype, page = self.req("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        self.assertIn(f'<meta name="csrf" content="{self.srv.token}">', page)
        self.assertNotRegex(page, r"(?i)max-width\s*:")  # full-width rule; media queries excepted
        self.assertNotRegex(page, r"(?i)(src|href)=[\"']?(https?:)?//")  # no external assets
        code, ctype, raw = self.req("GET", "/api/status")
        self.assertEqual((code, ctype), (200, "application/json"))
        self.assertEqual([j["id"] for j in json.loads(raw)["jobs"]], [DIGEST, ALERTS, EXTRA])
        for path, key in ((f"/api/replies?job={DIGEST}&q=bob&limit=5", "items"),
                          (f"/api/mentions?job={DIGEST}&hours=24", "items"),
                          (f"/api/activity?job={DIGEST}&limit=3", "items"), ("/api/reviews", "rows")):
            code, _, raw = self.req("GET", path)
            self.assertEqual(code, 200, path)
            self.assertIn(key, json.loads(raw))
        self.assertEqual(self.req("GET", "/api/replies?job=zzz000")[0], 400)
        self.assertEqual(self.req("GET", "/api/replies?limit=x")[0], 400)
        self.assertEqual(self.req("GET", "/nope")[0], 404)

    def test_host_guard(self):
        self.assertEqual(self.req("GET", "/api/status", Host="evil.example")[0], 403)
        self.assertEqual(self.req("GET", "/", Host=f"evil.example:{self.port}")[0], 403)
        self.assertEqual(self.req("GET", "/api/status", Host=f"localhost:{self.port}")[0], 200)
        self.assertEqual(self.post({"job": DIGEST, "action": "pause"}, Host="evil.example")[0], 403)
        self.assertEqual(self.calls(), [])

    def test_csrf_and_origin(self):
        body = {"job": DIGEST, "action": "pause"}
        self.assertEqual(self.req("POST", "/api/control", body)[0], 403)
        self.assertEqual(self.post(body, token="wrong")[0], 403)
        self.assertEqual(self.post(body, Origin="http://evil.example")[0], 403)
        self.assertEqual(self.post(body, Origin=f"http://127.0.0.1:{self.port + 1}")[0], 403)
        self.assertEqual(self.req("POST", "/api/live?hours=1")[0], 403)
        self.assertEqual(self.calls(), [])

    def test_other_sites_cannot_call_the_api(self):
        with mock.patch.object(dash.subprocess, "run") as run:
            for site in ("cross-site", "same-site"):
                for path in ("status", "replies", "mentions", "activity", "reviews", "followups"):
                    self.assertEqual(self.req("GET", "/api/" + path, Sec_Fetch_Site=site)[0], 403, path)
                self.assertEqual(self.post(None, path="/api/live?hours=1", Sec_Fetch_Site=site)[0], 403)
            self.assertEqual(run.call_count, 0)  # /api/reviews runs the review session table
        self.assertEqual(self.req("GET", "/", Sec_Fetch_Site="cross-site")[0], 200)  # a link to the page
        for own in ({"Sec_Fetch_Site": "same-origin"}, {"Sec_Fetch_Site": "none"}, {}):
            self.assertEqual(self.req("GET", "/api/status", **own)[0], 200, own)

    def test_burst_of_connections_is_not_refused(self):
        srv = dash.make_server(0)
        self.addCleanup(srv.server_close)
        burst(self, srv)

    def test_control(self):
        self.assertEqual(self.post({"job": "zzz000", "action": "pause"})[0], 400)
        self.assertEqual(self.post({"job": DIGEST, "action": "explode"})[0], 400)
        self.assertEqual(self.post({"job": DIGEST, "action": "pause_until", "until": "x"})[0], 400)
        self.assertEqual(self.post([1])[0], 400)
        self.assertEqual(self.req("POST", "/api/control", None, X_CSRF_Token=self.srv.token)[0], 400)
        self.assertEqual(self.calls(), [])
        code, ctype, raw = self.post({"job": DIGEST, "action": "pause"},
                                     Origin=f"http://localhost:{self.port}")
        self.assertEqual((code, ctype), (200, "application/json"))
        r = json.loads(raw)
        self.assertEqual((r["ok"], r["status"]["id"]), (True, DIGEST))
        self.assertEqual(self.calls(), [["cron", "pause", DIGEST]])

    def test_job_override(self):
        self.start(["zzz000"])
        self.assertEqual([j["id"] for j in json.loads(self.req("GET", "/api/status")[2])["jobs"]],
                         ["zzz000"])
        self.assertEqual(self.post({"job": DIGEST, "action": "pause"})[0], 400)
        self.assertEqual(self.post({"job": "zzz000", "action": "pause"})[0], 200)


class ReadOnlyTest(Base):
    def test_databases_are_never_modified(self):
        dbs = [self.home / "state.db", self.home / "cron" / "executions.db"]
        before = [(digest(p), p.stat().st_mtime_ns) for p in dbs]
        listing = sorted(p.name for d in (self.home, self.home / "cron") for p in d.iterdir())
        dash.replies(DIGEST, q="bob")
        dash.mentions(DIGEST, hours=720)
        dash.activity(DIGEST)
        dash.status()
        dash.reviews()
        self.assertEqual([(digest(p), p.stat().st_mtime_ns) for p in dbs], before)
        self.assertEqual(sorted(p.name for d in (self.home, self.home / "cron") for p in d.iterdir()),
                         listing)  # no journal/wal files left behind
        with self.assertRaises(sqlite3.OperationalError):
            with dash.ro(dbs[0]) as c:
                c.execute("DELETE FROM sessions")

    def test_ro_retries_immutable_when_plain_open_fails(self):
        real, calls = sqlite3.connect, []

        def connect(target, **kw):
            calls.append(target)
            if len(calls) == 1:
                raise sqlite3.OperationalError("unable to open database file")
            return real(target, **kw)

        with mock.patch.object(dash.sqlite3, "connect", side_effect=connect):
            c = dash.ro(self.home / "cron" / "executions.db")
            try:
                self.assertGreater(c.execute("SELECT count(*) FROM sqlite_master").fetchone()[0], 0)
            finally:
                c.close()
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0].endswith("?mode=ro"))
        self.assertTrue(calls[1].endswith("?mode=ro&immutable=1"))


class CliTest(Base):
    def test_check(self):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(dash.main(["--check"]), 0)
        out = buf.getvalue()
        for want in (DIGEST, ALERTS, "jobs.json", "executions.db", "state.db"):
            self.assertIn(want, out)
        self.assertNotIn("zzz000", out)

    def test_refuses_non_loopback_host(self):
        import contextlib
        import io
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            dash.main(["--host", "0.0.0.0", "--check"])


# Follow-up hook stub: logs its stdin request, then answers as argv[1] says.
HOOK = """\
import json, os, sys
req = json.load(sys.stdin)
with open(%r, "a") as f:
    f.write(json.dumps(req) + "\\n")
mode = sys.argv[1]
if mode == "ok":
    print("progress noise")
    print(json.dumps({"ok": True, "session": "S1", "resume": "cd ~/code && omp --resume S1",
                      "log": os.environ.get("HOOK_LOG"), "pid": int(os.environ.get("HOOK_PID", 0)) or None,
                      "message": ("resumed" if req["session"] else "started") + " S1"}))
elif mode == "text":
    print("this is not json")
else:
    sys.stderr.write("boom: hook crashed\\n")
    sys.exit(2)
"""
# Ask command stub: logs its stdin prompt and cwd, then answers as argv[1] says.
ASK = """\
import json, os, sys
prompt = sys.stdin.read()
with open(%r, "a") as f:
    f.write(json.dumps({"prompt": prompt, "cwd": os.getcwd()}) + "\\n")
if sys.argv[1] == "ok":
    print("**Answer**: yes\\n\\n- point")
else:
    sys.stderr.write("boom: model unavailable\\n")
    sys.exit(3)
"""
IMG = {"name": "shot 1.png", "mimetype": "image/png",
       "url_private_download": "https://files.slack.com/files-pri/T1-F1/download/shot.png",
       "permalink": "https://x.slack.com/files/U2/F1/shot.png"}


class FakeOpener:
    """Stands in for dash.OPENER: answers every download with (body, content type) or raises."""

    def __init__(self, answer):
        self.answer, self.reqs = answer, []

    def open(self, req, timeout=None):
        self.reqs.append(req)
        if isinstance(self.answer, Exception):
            raise self.answer
        resp = io.BytesIO(self.answer[0])
        resp.headers = {"Content-Type": self.answer[1]}
        return resp


class TriageBase(Base):
    def setUp(self):
        super().setUp()
        self.store = self.home / "scripts" / ".slack-dashboard-triage.json"
        self.hook_log = Path(self.tmp.name) / "hook.jsonl"
        self.ask_log = Path(self.tmp.name) / "ask.jsonl"
        self.files = self.home / "cache" / "slack-followup-files"
        for k in ("SLACK_DASHBOARD_ASK_CMD", "SLACK_USER_READ_TOKEN", "HOOK_PID", "HOOK_LOG"):
            os.environ.pop(k, None)  # Base's patch.dict restores them
        which = mock.patch.object(dash.shutil, "which", return_value=None)  # no real claude
        which.start()
        self.addCleanup(which.stop)

    def _stub(self, env, name, body, mode):
        script = Path(self.tmp.name) / name
        script.write_text(body)
        os.environ[env] = " ".join(shlex.quote(a) for a in (sys.executable, str(script), mode))

    def hook(self, mode):
        self._stub("SLACK_DASHBOARD_FOLLOWUP_CMD", "hook.py", HOOK % str(self.hook_log), mode)

    def ask(self, mode):
        self._stub("SLACK_DASHBOARD_ASK_CMD", "ask.py", ASK % str(self.ask_log), mode)

    def hook_calls(self):
        return [json.loads(l) for l in self.hook_log.read_text().splitlines()]

    def ask_calls(self):
        return [json.loads(l) for l in self.ask_log.read_text().splitlines()]

    def slack(self, files=(), fail=None, n=2):
        """Mock watch_mentions.api (the only Slack HTTP code) and set a token; returns the calls."""
        calls = []

        def api(method, token, **params):
            calls.append((method, token, params))
            if method == "users.info":
                return {"user": {"real_name": {"U1": "Bob", "U2": "Eve"}[params["user"]]}}
            if fail:
                raise dash._wm().SlackError(f"{method}: {fail}")
            return {"messages": [{"ts": "5.0", "user": "U2", "text": "see screenshot",
                                  "files": list(files)},
                                 {"ts": "1.2", "user": "U1", "text": "the fix is ready <@U2>"},
                                 *({"ts": f"{9 + i}.0", "user": "U1", "text": f"more {i}"}
                                   for i in range(n - 2))]}

        p = mock.patch.object(dash._wm(), "api", side_effect=api)
        p.start()
        self.addCleanup(p.stop)
        os.environ["SLACK_USER_READ_TOKEN"] = "xoxp-secret"
        return calls

    def opener(self, answer):
        fake = FakeOpener(answer)
        p = mock.patch.object(dash, "OPENER", fake)
        p.start()
        self.addCleanup(p.stop)
        return fake

    def go(self, key=P1, question="check the PR", mode="agent", thread=True):
        return dash.start_followup(key, question, mode, thread, wait=True)["followup"]


class TriageTest(TriageBase):
    def test_key(self):
        self.assertEqual(dash.mention_key({"permalink": P1}), P1)
        m = {"permalink": "", "channel": "DM", "sender": "Eve", "at": "Fri 2026-11-06 10:25",
             "text": "hi"}
        k = dash.mention_key(m)
        self.assertRegex(k, r"^h:[0-9a-f]{16}$")
        self.assertEqual(k, dash.mention_key(dict(m)))
        self.assertNotEqual(k, dash.mention_key({**m, "text": "ho"}))
        self.assertTrue(dash.mention_key({**m, "permalink": "javascript:x"}).startswith("h:"))

    def test_mentions_carry_key_triage_block(self):
        ms = dash.mentions(DIGEST, hours=24)["items"]
        self.assertEqual([(m["key"], m["triage"]) for m in ms], [(P2, None), (P1, None)])
        self.assertTrue(ms[1]["block"].startswith("### Mention 1 -- #dev -- from Bob"))
        self.assertIn("[Fri 11-06 10:20] Bob: @sam can you review it?", ms[1]["block"])
        self.assertFalse(self.store.exists())  # reading never creates the store
        dash.set_triage(P1, done=True)
        ms = dash.mentions(DIGEST, hours=24)["items"]
        self.assertTrue(ms[1]["triage"]["done"])
        self.assertIsNone(ms[0]["triage"])

    def test_set_is_atomic_and_private(self):
        r = dash.set_triage(P1, done=True, note="ask Bob", followup=True)
        self.assertEqual((r["ok"], r["key"]), (True, P1))
        t = r["triage"]
        self.assertEqual((t["done"], t["note"], t["followup"], t["runs"]), (True, "ask Bob", True, []))
        datetime.fromisoformat(t["done_at"])
        datetime.fromisoformat(t["updated_at"])
        self.assertEqual(stat.S_IMODE(self.store.stat().st_mode), 0o600)
        self.assertEqual(json.loads(self.store.read_text()),
                         {"version": 1, "items": {P1: t}, "followups": {}})
        self.assertEqual([p.name for p in self.store.parent.glob(".slack-dashboard-triage*")],
                         [self.store.name])  # the temp file was renamed, not left behind
        t = dash.set_triage(P1, done=False)["triage"]  # untouched fields stay
        self.assertEqual((t["done"], t["done_at"], t["note"], t["followup"]),
                         (False, None, "ask Bob", True))

    def test_store_path_from_env(self):
        other = Path(self.tmp.name) / "elsewhere" / "t.json"
        with mock.patch.dict(os.environ, {"SLACK_DASHBOARD_TRIAGE": str(other)}):
            dash.set_triage(P2, followup=True)
        self.assertTrue(other.exists())
        self.assertFalse(self.store.exists())

    def test_corrupt_or_odd_store_is_empty(self):
        for body in ("{not json", "[1, 2]", '{"version": 1, "items": {"k": 5}}', ""):
            self.store.write_text(body)
            self.assertEqual(dash.load_triage(), {}, body)
            self.assertEqual(len(dash.mentions(DIGEST, hours=24)["items"]), 2)
        self.assertTrue(dash.set_triage(P1, done=True)["ok"])
        self.assertEqual(list(dash.load_triage()), [P1])

    def test_store_symlink_is_replaced_not_followed(self):
        victim = Path(self.tmp.name) / "victim.txt"
        victim.write_text("keep me")
        self.store.symlink_to(victim)
        dash.set_triage(P1, done=True)
        self.assertEqual(victim.read_text(), "keep me")
        self.assertFalse(self.store.is_symlink())

    def test_retention_off_keeps_old_entries(self):
        ago = lambda d: (datetime.now().astimezone() - timedelta(days=d)).isoformat()  # noqa: E731
        item = lambda done, d: {"done": done, "done_at": None, "note": "", "followup": False,  # noqa: E731
                                "updated_at": ago(d), "runs": []}
        self.store.write_text(json.dumps({"version": 1, "items": {
            "old-done": item(True, 61), "old-open": item(False, 400)}}))
        dash.set_triage(P1, followup=True)  # SLACK_DASHBOARD_RETENTION_DAYS=0 in Base: no age rule
        self.assertEqual(sorted(dash.load_triage()), sorted(["old-done", "old-open", P1]))

    def test_rejects_bad_input(self):
        for kw in ({"done": "yes"}, {"done": 1}, {"note": 5}, {"followup": "1"}, {},
                   {"note": "x" * (dash.NOTE_MAX + 1)}):
            with self.assertRaises(dash.BadRequest, msg=kw):
                dash.set_triage(P1, **kw)
        for key in (None, 5, "", "https://x.slack.com/archives/C9/p999", "h:0000000000000000"):
            with self.assertRaises(dash.BadRequest, msg=key):
                dash.set_triage(key, done=True)
        self.assertFalse(self.store.exists())
        self.assertTrue(dash.set_triage(P1, note="x" * dash.NOTE_MAX)["ok"])

    def test_key_already_in_store_stays_editable(self):
        dash.set_triage(P3, done=True)  # P3 is 10 days old: inside MAX_HOURS
        (self.home / "state.db").unlink()  # its mention is gone
        self.assertFalse(dash.set_triage(P3, done=False)["triage"]["done"])


def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


class StoreTest(TriageBase):
    RUNS = [{"at": "2026-12-01T08:00:00+07:00", "ok": True, "session": "S1",
             "resume": "cd ~/code && omp --resume S1", "log": None, "message": "started S1"},
            {"at": "2026-12-01T09:00:00+07:00", "ok": False, "session": None, "resume": None,
             "log": None, "message": "boom"}]

    def old_store(self):
        self.store.write_text(json.dumps({"version": 1, "items": {P1: {
            "done": False, "done_at": None, "note": "check the PR", "followup": True,
            "updated_at": "2026-12-01T09:00:00+07:00", "runs": self.RUNS}}}))

    def test_old_runs_migrate_lazily(self):
        self.old_store()
        before = self.store.read_text()
        items, fus = dash.load_store()
        self.assertEqual(self.store.read_text(), before)  # reading never writes
        self.assertEqual(items[P1]["runs"], self.RUNS)  # the old fields stay readable
        failed, started = sorted(fus.values(), key=lambda f: f["at"], reverse=True)
        self.assertRegex(started["id"], r"^[0-9a-f]{12}$")
        self.assertEqual({k: started[k] for k in ("source_key", "mode", "question", "status",
                                                  "session", "resume", "done", "at")},
                         {"source_key": P1, "mode": "agent", "question": "check the PR",
                          "status": "started", "session": "S1", "done": False,
                          "resume": "cd ~/code && omp --resume S1", "at": self.RUNS[0]["at"]})
        self.assertEqual((failed["status"], failed["message"], failed["session"]),
                         ("failed", "boom", None))
        self.assertEqual(dash.load_store()[1], fus)  # same ids on every load
        dash.set_triage(P2, done=True)  # any save persists them, once
        saved = json.loads(self.store.read_text())
        self.assertEqual(saved["followups"], fus)
        self.assertEqual(saved["items"][P1]["runs"], self.RUNS)
        self.assertEqual(dash.load_store()[1], fus)
        self.assertEqual(dash.followups()["open"], 2)

    def test_an_agent_follow_up_resumes_a_migrated_session(self):
        self.old_store()
        self.hook("ok")
        self.assertEqual(self.go(thread=False)["message"], "resumed S1")
        self.assertEqual(self.hook_calls()[0]["session"], "S1")

    def test_keeps_the_300_newest(self):
        fu = lambda i: {"id": f"{i:012x}", "source_key": P1, "mode": "ask", "question": "q",  # noqa: E731
                        "status": "answered", "at": f"2026-01-01T00:00:00.{i:06d}+00:00"}
        self.store.write_text(json.dumps({"version": 1, "items": {}, "followups": {
            f"{i:012x}": fu(i) for i in range(dash.FOLLOWUPS_MAX + 5)}}))
        gone = self.files / f"{0:012x}"
        gone.mkdir(parents=True)
        dash.set_triage(P1, done=True)
        fus = dash.load_store()[1]
        self.assertEqual(len(fus), dash.FOLLOWUPS_MAX)
        self.assertNotIn(f"{4:012x}", fus)
        self.assertIn(f"{5:012x}", fus)
        self.assertFalse(gone.exists())  # its downloaded images go with it

    def test_odd_followups_section_is_empty(self):
        for odd in ([1], {"a": 5}, "x"):
            self.store.write_text(json.dumps({"version": 1, "items": {}, "followups": odd}))
            self.assertEqual(dash.load_store(), ({}, {}))
            self.assertEqual(dash.followups(), {"items": [], "open": 0})


class RetentionTest(TriageBase):
    def setUp(self):
        super().setUp()
        os.environ["SLACK_DASHBOARD_RETENTION_DAYS"] = "14"
        state = mock.patch.dict(dash.RETENTION, clear=False)
        state.start()
        self.addCleanup(state.stop)
        self.argvs = []

    def runner(self, out="Pruned 2 session(s).\n", code=0):
        def run(argv, **kw):
            self.assertEqual(kw.get("timeout"), 120)
            self.assertFalse(kw.get("shell"))
            self.argvs.append(argv)
            return subprocess.CompletedProcess(argv, code, out, "")
        return run

    def argv(self, name, days=14):
        return [str(self.bin), "sessions", "prune", "--older-than", f"{days}d", "--source", "cron",
                "--title", f"{name} \u00b7 ", "--yes"]

    def test_days_from_env(self):
        for raw, want in (("14", 14), ("0", 0), ("3", 3), ("x", 14), ("-2", 14), ("", 14)):
            os.environ["SLACK_DASHBOARD_RETENTION_DAYS"] = raw
            self.assertEqual(dash.retention_days(), want, raw)
        del os.environ["SLACK_DASHBOARD_RETENTION_DAYS"]
        self.assertEqual(dash.retention_days(), 14)

    def test_nothing_older_than_retention_is_returned(self):
        os.environ["SLACK_DASHBOARD_RETENTION_DAYS"] = "5"  # session "old" is 10 days old
        self.assertEqual([i["session_id"] for i in dash.replies(DIGEST)["items"]], ["s1", "s2"])
        self.assertEqual([m["permalink"] for m in dash.mentions(DIGEST, hours=336)["items"]], [P2, P1])
        os.environ["SLACK_DASHBOARD_RETENTION_DAYS"] = "14"
        self.assertEqual(len(dash.replies(DIGEST, hours=336)["items"]), 3)

    def write_old_store(self):
        ago = lambda d: (datetime.now().astimezone() - timedelta(days=d)).isoformat()  # noqa: E731
        entry = lambda d: {"done": False, "done_at": None, "note": "", "updated_at": ago(d)}  # noqa: E731
        fu = lambda fid, at, upd: {"id": fid, "source_key": P2, "mode": "ask", "question": "q",  # noqa: E731
                                   "status": "answered", "at": ago(at), "updated_at": ago(upd)}
        old, revived, new = "a" * 12, "b" * 12, "c" * 12
        self.store.write_text(json.dumps({"version": 1, "items": {
            "old-open": entry(15), "run:s9": entry(20), "s:" + "d" * 12: entry(30), "fresh": entry(13)},
            "followups": {old: fu(old, 20, 15), revived: fu(revived, 20, 1), new: fu(new, 1, 1)}}))
        for fid in (old, revived):
            (self.files / fid).mkdir(parents=True)
        return old, revived, new

    def test_store_drops_what_retention_outlived(self):
        old, revived, new = self.write_old_store()
        self.assertEqual([f["id"] for f in dash.followups()["items"]], [new, revived])  # before any save
        dash.set_triage(P1, done=True)
        items, fus = dash.load_store()
        self.assertEqual(sorted(items), sorted(["fresh", P1]))
        self.assertEqual(sorted(fus), [revived, new])
        self.assertFalse((self.files / old).exists())  # its downloaded images go with it
        self.assertTrue((self.files / revived).exists())

    def test_prune_sessions_of_watched_jobs_only(self):
        self.assertEqual(dash.prune_sessions(14, run=self.runner()), (6, None))
        self.assertEqual(self.argvs, [self.argv(n) for n in
                                      ("slack-mention-digest", "my-alerts", "slack-mention-extra")])
        self.argvs.clear()
        self.assertEqual(dash.prune_sessions(3, ids=["zzz000"], run=self.runner("No sessions match.")), (0, None))
        self.assertEqual(self.argvs, [self.argv("daily-report", 3)])  # --job override: that job only
        self.argvs.clear()
        self.assertEqual(dash.prune_sessions(0, run=self.runner()), (0, None))
        self.assertEqual(self.argvs, [])

    def test_prune_sessions_errors(self):
        n, err = dash.prune_sessions(14, run=self.runner("Error: locked", 1))
        self.assertEqual((n, len(self.argvs)), (0, 3))  # one failing job does not stop the others
        self.assertIn("slack-mention-digest: Error: locked", err)

        def boom(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 120)
        n, err = dash.prune_sessions(14, ids=[DIGEST], run=boom)
        self.assertEqual(n, 0)
        self.assertIn("slack-mention-digest: ", err)

    def test_run_retention_reports(self):
        self.write_old_store()
        r = dash.run_retention(run=self.runner())
        self.assertEqual({k: r[k] for k in ("days", "sessions_deleted", "followups_deleted", "error")},
                         {"days": 14, "sessions_deleted": 6, "followups_deleted": 1, "error": None})
        datetime.fromisoformat(r["last_run"])
        self.assertEqual(dash.status()["retention"], r)
        self.assertEqual(sorted(dash.load_store()[1]), ["b" * 12, "c" * 12])

    def test_run_retention_off_or_no_store_writes_nothing(self):
        r = dash.run_retention(run=self.runner())
        self.assertEqual((r["followups_deleted"], self.store.exists()), (0, False))
        os.environ["SLACK_DASHBOARD_RETENTION_DAYS"] = "0"
        self.argvs.clear()
        self.write_old_store()
        before = self.store.read_text()
        r = dash.run_retention(run=self.runner())
        self.assertEqual((r["days"], r["sessions_deleted"], r["followups_deleted"], self.argvs), (0, 0, 0, []))
        self.assertEqual(self.store.read_text(), before)

    def test_retention_thread_runs_at_start(self):
        stop = threading.Event()
        self.addCleanup(stop.set)
        t = dash.start_retention(stop, run=self.runner())
        for _ in range(100):
            if dash.RETENTION.get("last_run"):
                break
            time.sleep(0.05)
        self.assertTrue(t.daemon)
        self.assertEqual(dash.RETENTION["sessions_deleted"], 6)
        stop.set()
        t.join(5)
        self.assertFalse(t.is_alive())


class FollowupTest(TriageBase):
    def test_agent_resolution(self):
        self.assertEqual(dash.status()["followup_agent"], {"configured": False, "label": ""})
        self.assertIsNone(dash.followup_cmd())
        with mock.patch.dict(os.environ, {"SLACK_REVIEW_AGENT": "omp"}):
            self.assertEqual(dash.status()["followup_agent"], {"configured": True, "label": "omp"})
            argv = dash.followup_cmd()
            self.assertEqual((os.path.basename(argv[1]), argv[2:]), ("review_spawn.py", ["--followup"]))
            self.hook("ok")  # the explicit command wins
            self.assertEqual(dash.status()["followup_agent"], {"configured": True, "label": "hook.py"})
            self.assertEqual(dash.followup_cmd()[-1], "ok")
        os.environ.pop("SLACK_DASHBOARD_FOLLOWUP_CMD", None)
        (self.home / ".env").write_text("OTHER=1\nSLACK_DASHBOARD_FOLLOWUP_CMD=/opt/bin/myhook --x\n")
        self.assertEqual(dash.followup_cmd(), ["/opt/bin/myhook", "--x"])
        self.assertEqual(dash.status()["followup_agent"], {"configured": True, "label": "myhook"})

    def test_ask_resolution(self):
        self.assertIsNone(dash.ask_cmd())  # no claude on PATH, no command set
        self.assertEqual(dash.status()["ask_agent"], {"configured": False, "label": ""})
        dash.shutil.which.return_value = "/usr/local/bin/claude"
        self.assertEqual(dash.ask_cmd(), ["/usr/local/bin/claude", "-p", "--model", "haiku",
                                          "--allowedTools", "Read"])
        self.assertEqual(dash.status()["ask_agent"], {"configured": True, "label": "claude"})
        os.environ["SLACK_DASHBOARD_ASK_CMD"] = "/opt/bin/llm --fast 'a b'"
        self.assertEqual(dash.ask_cmd(), ["/opt/bin/llm", "--fast", "a b"])

    def test_rejects_bad_input_and_saves_nothing(self):
        bad = lambda *a: self.assertRaises(dash.BadRequest, dash.start_followup, *a, wait=True)  # noqa: E731
        bad(P1, "do it", "agent")  # no hook configured
        bad(P1, "why?", "ask")  # no ask command
        self.hook("ok")
        self.ask("ok")
        for args in (("https://x.slack.com/archives/C9/p999", "n", "agent"), (None, "n", "agent"),
                     ("f:nope", "n", "ask"), (P1, 5, "agent"), (P1, "n", "save"), (P1, "n", None),
                     (P1, "x" * (dash.NOTE_MAX + 1), "agent"), (P1, "  ", "ask"),
                     (P1, "n", "agent", "yes")):
            bad(*args)
        self.assertFalse(self.store.exists())
        self.assertFalse(self.hook_log.exists())
        self.assertFalse(self.ask_log.exists())

    def test_ask(self):
        self.ask("ok")
        calls = self.slack()
        f = self.go(question=" is it urgent? ", mode="ask")
        self.assertRegex(f["id"], r"^[0-9a-f]{12}$")
        datetime.fromisoformat(f["at"])
        self.assertEqual({k: f[k] for k in ("source_key", "source_label", "mode", "question",
                                            "status", "answer", "context", "done", "session")},
                         {"source_key": P1, "source_label": "Bob, #dev", "mode": "ask",
                          "question": "is it urgent?", "status": "answered",
                          "answer": "**Answer**: yes\n\n- point", "done": False, "session": None,
                          "context": {"thread": 2, "images": 0, "note": ""}})
        self.assertEqual(dash.load_store()[1], {f["id"]: f})
        self.assertIn(("conversations.replies", "xoxp-secret",
                       {"channel": "C1", "ts": "1.2", "limit": 200}), calls)
        call, = self.ask_calls()
        prompt = call["prompt"]
        self.assertTrue(prompt.startswith("Answer the user's follow-up about this Slack"))
        self.assertIn("### Mention 1 -- #dev -- from Bob", prompt)
        self.assertRegex(prompt, r"Bob \(\w{3} \d{4}-\d\d-\d\d \d\d:\d\d\): the fix is ready @Eve\n"
                                 r"Eve \([^)]+\): see screenshot")
        self.assertTrue(prompt.rstrip().endswith("is it urgent?"))
        self.assertNotIn("xoxp-secret", prompt)
        self.assertFalse(Path(call["cwd"]).exists())  # no images: a temp dir, removed afterwards
        self.assertFalse(self.hook_log.exists())

    def test_ask_failure_and_no_thread(self):
        self.ask("fail")
        calls = self.slack()
        f = self.go(question="why?", mode="ask", thread=False)
        self.assertEqual((f["status"], f["answer"], f["context"]),
                         ("failed", "", {"thread": None, "images": 0, "note": ""}))
        self.assertIn("boom: model unavailable", f["message"])
        self.assertEqual(calls, [])  # the thread box was off: Slack is never asked

    def test_ask_times_out(self):
        os.environ["SLACK_DASHBOARD_ASK_CMD"] = "/bin/llm"
        boom = subprocess.TimeoutExpired("/bin/llm", 180)
        with mock.patch.object(dash.subprocess, "run", side_effect=boom) as run:
            f = self.go(question="why?", mode="ask", thread=False)
        self.assertEqual((f["status"], run.call_args.kwargs["timeout"]), ("failed", 180))
        self.assertIn("timed out", f["message"])

    def test_agent_then_the_session_is_resumed(self):
        self.hook("ok")
        self.slack()
        f = self.go()
        self.assertEqual({k: f[k] for k in ("mode", "question", "status", "session", "resume",
                                            "message", "answer", "pid", "log")},
                         {"mode": "agent", "question": "check the PR", "status": "started",
                          "session": "S1", "resume": "cd ~/code && omp --resume S1",
                          "message": "started S1", "answer": "", "pid": None, "log": None})
        self.assertEqual(self.go(question="and the ticket")["message"], "resumed S1")
        first, second = self.hook_calls()
        self.assertEqual(sorted(first), ["at", "block", "channel", "context", "key", "mode", "note",
                                         "permalink", "sender", "session"])  # the hook contract
        self.assertEqual({k: first[k] for k in ("key", "permalink", "channel", "sender", "at",
                                                "note", "session", "mode")},
                         {"key": P1, "permalink": P1, "channel": "#dev", "sender": "Bob",
                          "at": "Fri 2026-11-06 10:20", "note": "check the PR", "session": None,
                          "mode": "agent"})
        self.assertTrue(first["block"].startswith("### Mention 1 -- #dev -- from Bob"))
        self.assertIn("Slack thread (2 messages):", first["context"])
        self.assertIn("the fix is ready @Eve", first["context"])
        self.assertEqual((second["note"], second["session"]), ("and the ticket", "S1"))
        self.assertEqual(len(dash.load_store()[1]), 2)
        self.assertFalse(dash.load_triage())  # per-key runs are no longer written

    def test_empty_question_is_fine_for_the_agent(self):
        self.hook("ok")
        self.assertEqual(self.go(question="", thread=False)["status"], "started")
        self.assertEqual((self.hook_calls()[0]["note"], self.hook_calls()[0]["context"]), ("", ""))

    def test_follow_up_of_a_follow_up(self):
        self.hook("ok")
        self.ask("ok")
        agent = self.go(thread=False)
        ask = self.go("f:" + agent["id"], "what did it find?", "ask", False)
        self.assertEqual(ask["source_key"], "f:" + agent["id"])
        self.assertEqual(ask["source_label"], "follow-up: check the PR")
        prompt = self.ask_calls()[0]["prompt"]
        self.assertIn("### Mention 1 -- #dev -- from Bob", prompt)  # the root source
        self.assertIn("Earlier follow-up (agent): check the PR", prompt)
        again = self.go("f:" + agent["id"], "go deeper", "agent", False)
        self.assertEqual((again["message"], self.hook_calls()[-1]["session"]), ("resumed S1", "S1"))
        nested = self.go("f:" + ask["id"], "start fresh", "agent", False)  # parent has no session
        self.assertEqual(nested["message"], "started S1")
        self.assertIn("Earlier follow-up (ask): what did it find?\nAnswer:\n**Answer**: yes",
                      self.hook_calls()[-1]["block"])
        # what the page groups threads by: the session, else the source_key chain
        by_id = {f["id"]: (f["session"], f["source_key"]) for f in dash.followups()["items"]}
        self.assertEqual(by_id[agent["id"]], ("S1", P1))
        self.assertEqual(by_id[ask["id"]], (None, "f:" + agent["id"]))
        self.assertEqual(by_id[again["id"]], ("S1", "f:" + agent["id"]))

    def test_hook_failures_are_failed_follow_ups(self):
        self.hook("text")
        f = self.go(thread=False)
        self.assertEqual((f["status"], f["session"], f["resume"]), ("failed", None, None))
        self.assertIn("this is not json", f["message"])
        self.hook("crash")
        f = self.go(thread=False)
        self.assertIn("boom: hook crashed", f["message"])
        self.assertLessEqual(len(f["message"]), 500)
        os.environ["SLACK_DASHBOARD_FOLLOWUP_CMD"] = str(self.home / "no-such-hook")
        self.assertEqual(self.go(thread=False)["status"], "failed")
        self.hook("ok")  # a failed follow-up has no session to resume
        self.assertEqual(self.go(thread=False)["message"], "started S1")
        self.assertIsNone(self.hook_calls()[-1]["session"])

    def test_one_agent_start_per_source_at_a_time(self):
        self.hook("ok")
        f = self.go(thread=False)
        dash._set_followup(f["id"], status="running")
        with self.assertRaises(dash.BadRequest):
            self.go(thread=False)
        self.ask("ok")
        self.assertEqual(self.go(question="q", mode="ask", thread=False)["status"], "answered")

    def test_hook_runs_without_a_shell(self):
        done = mock.Mock(stdout='{"ok": true, "message": "started", "pid": 77}\n', stderr="",
                         returncode=0)
        os.environ["SLACK_DASHBOARD_FOLLOWUP_CMD"] = "/bin/hook --flag 'a b'"
        with mock.patch.object(dash.subprocess, "run", return_value=done) as run:
            f = self.go(thread=False)
        self.assertEqual((f["status"], f["pid"]), ("started", 77))
        self.assertEqual(run.call_args.args[0], ["/bin/hook", "--flag", "a b"])
        self.assertEqual(run.call_args.kwargs["timeout"], 90)
        self.assertFalse(run.call_args.kwargs.get("shell"))


class ContextTest(TriageBase):
    """Slack thread + images for a follow-up: watch_mentions.api and the image opener are faked."""

    def test_thread_ok_but_images_need_a_scope(self):
        for answer in ((b"<html>sign in</html>", "text/html; charset=utf-8"),
                       urllib.error.HTTPError(IMG["url_private_download"], 403, "Forbidden", {}, None)):
            self.slack(files=[IMG, {"name": "notes.pdf", "mimetype": "application/pdf"}])
            fake = self.opener(answer)
            ctx, text = dash.gather([P1], "0123456789ab")
            self.assertEqual(ctx, {"thread": 2, "images": 0, "note": dash.SCOPE_NOTE})
            self.assertEqual(dash.SCOPE_NOTE, "images need the files:read user scope")
            self.assertIn("- shot 1.png: https://x.slack.com/files/U2/F1/shot.png", text)
            self.assertNotIn("notes.pdf", text)
            self.assertNotIn("xoxp-secret", text)
            self.assertEqual(fake.reqs[0].get_header("Authorization"), "Bearer xoxp-secret")
            self.assertFalse(self.files.exists())

    def test_image_download(self):
        evil = {**IMG, "name": "evil.png", "url_private_download": "https://evil.example/x.png"}
        big = {**IMG, "name": "../../big.png"}
        self.slack(files=[IMG, evil, big])
        fake = self.opener((b"\x89PNG data", "image/png"))
        with mock.patch.object(dash, "IMAGE_BYTES", 9):
            ctx, text = dash.gather([P1], "0123456789ab")
        self.assertEqual(ctx, {"thread": 2, "images": 2, "note": ""})
        saved = sorted(p.name for p in (self.files / "0123456789ab").iterdir())
        self.assertEqual(saved, ["1-shot_1.png", "3-.._.._big.png"])  # never outside its folder
        self.assertEqual([r.full_url for r in fake.reqs], [IMG["url_private_download"]] * 2)
        self.assertIn(f"Images saved locally:\n- {self.files / '0123456789ab' / '1-shot_1.png'}", text)
        self.assertIn("- evil.png: ", text)  # not a files.slack.com host: listed, never fetched
        with mock.patch.object(dash, "IMAGE_BYTES", 8):  # over the size cap: listed, not saved
            ctx, _ = dash.gather([P1], "ba9876543210")
        self.assertEqual((ctx["images"], (self.files / "ba9876543210").exists()), (0, False))

    def test_ask_runs_in_the_image_folder(self):
        self.ask("ok")
        self.slack(files=[IMG])
        self.opener((b"\x89PNG", "image/png"))
        f = self.go(question="what is in the screenshot?", mode="ask")
        self.assertEqual(f["context"], {"thread": 2, "images": 1, "note": ""})
        call, = self.ask_calls()
        self.assertEqual(os.path.realpath(call["cwd"]), os.path.realpath(self.files / f["id"]))
        self.assertIn("1-shot_1.png", call["prompt"])

    def test_thread_unavailable_never_fails_the_follow_up(self):
        self.assertEqual(dash.gather([P1], "0123456789ab")[0]["note"],
                         "thread unavailable: SLACK_USER_READ_TOKEN is not set")
        self.slack(fail="missing_scope")
        ctx, text = dash.gather([P1], "0123456789ab")
        self.assertEqual((ctx, text), ({"thread": None, "images": 0, "note":
                                        "thread unavailable: conversations.replies: missing_scope"}, ""))
        self.assertEqual(dash.gather([], "0123456789ab")[0]["note"],
                         "thread unavailable: no Slack permalink")
        with mock.patch.object(dash._wm(), "api", side_effect=RuntimeError("xoxp-secret leaked")):
            note = dash.gather([P1], "0123456789ab")[0]["note"]
        self.assertTrue(note.startswith("thread unavailable: "))
        self.assertNotIn("xoxp-secret", note)
        self.hook("ok")
        f = self.go()
        self.assertEqual((f["status"], f["context"]["thread"]), ("started", None))

    def test_caps(self):
        self.slack(n=40)
        ctx, text = dash.gather([P1], "0123456789ab")
        self.assertEqual(ctx["thread"], dash.MSGS_MAX)
        self.assertIn("more 37", text)  # the newest are kept
        self.assertIn("the fix is ready", text)  # and the root
        self.assertNotIn("more 8\n", text)
        with mock.patch.object(dash, "CONTEXT_MAX", 200):
            self.assertLessEqual(len(dash.gather([P1], "0123456789ab")[1]), 260)

    def long_thread(self, n, page=None):
        """gather() on an n-message thread (msg1 = root) served in pages, earliest first ->
        (context, text, the cursors asked for)."""
        cursors = []

        def api(method, token, **p):
            if method == "users.info":
                return {"user": {"real_name": "Bob"}}
            cursors.append(p.get("cursor"))
            start = int(p.get("cursor", "c0")[1:])
            end = start + p["limit"]
            d = {"has_more": end < n,
                 "messages": [{"ts": f"{i}.0", "user": "U1", "text": f"msg{i}"}
                              for i in range(start + 1, min(end, n) + 1)],
                 "response_metadata": {"next_cursor": f"c{end}" if end < n else ""}}
            return page(p.get("cursor"), d) if page else d

        os.environ["SLACK_USER_READ_TOKEN"] = "xoxp-secret"
        with mock.patch.object(dash._wm(), "api", side_effect=api):
            return (*dash.gather([P1], "0123456789ab"), cursors)

    def test_long_thread_gives_the_root_and_the_latest_replies(self):
        ctx, text, cursors = self.long_thread(450)
        self.assertEqual(re.findall(r"msg(\d+)", text), ["1", *map(str, range(422, 451))])
        self.assertEqual(ctx, {"thread": dash.MSGS_MAX, "images": 0, "note": ""})
        self.assertEqual(cursors, [None, "c200", "c400"])
        self.assertEqual(self.long_thread(200)[2], [None])  # a short thread: one call

    def test_an_incomplete_thread_says_so(self):
        wm = dash._wm()

        def failing(e):
            def page(cursor, d):
                if cursor:
                    raise e
                return d
            return page

        def repeated(cursor, d):
            return {**d, "response_metadata": {"next_cursor": "c200"}}

        for n, page, last, calls in (
                (3000, None, 200 * wm.REPLY_PAGES, wm.REPLY_PAGES),
                (450, failing(wm.SlackError("xoxp-secret")), 200, 2),
                (450, failing(wm.RateLimited("conversations.replies")), 200, 2),
                (450, repeated, 400, 2)):
            with self.subTest(n=n, last=last):
                ctx, text, cursors = self.long_thread(n, page)
                self.assertEqual((ctx["thread"], len(cursors)), (dash.MSGS_MAX, calls))
                self.assertIn("msg1\n", text)
                self.assertIn(f"msg{last}\n    (newer replies may be missing: ", text)
                self.assertIn("newer replies may be missing: ", ctx["note"])
                self.assertNotIn("xoxp-secret", text + ctx["note"])

    def test_a_run_gathers_the_threads_of_its_mentions(self):
        self.hook("ok")
        calls = self.slack()
        f = self.go("run:s1", "why REVIEW?")
        self.assertRegex(f["source_label"], r"^bot reply, \w{3} \d{1,2} \w{3} \d\d:\d\d$")
        self.assertEqual(f["context"]["thread"], 4)
        self.assertEqual([(p["channel"], p["ts"]) for m, _, p in calls if m == "conversations.replies"],
                         [("C1", "1.2"), ("C2", "0.000222")])
        req, = self.hook_calls()
        at = dash.replies(DIGEST)["items"][0]["started_at"]
        self.assertEqual({k: req[k] for k in ("key", "permalink", "channel", "sender", "at", "note")},
                         {"key": "run:s1", "permalink": P1, "channel": "bot reply",
                          "sender": "slack-mention-digest", "at": at, "note": "why REVIEW?"})
        head, _, blocks = req["block"].partition("\n\nMentions given to this run:\n\n")
        self.assertEqual(head, f"Bot reply ({at}):\nREVIEW\n- Bob asks for a review of #812 <b>now</b>")
        self.assertEqual(blocks, "\n\n".join(m["block"] for m in dash.parse_mentions(INTRO + OUT1 + PROMPT)))


class ReportTest(TriageBase):
    """An agent follow-up's final report: the last assistant text of the omp --mode json log."""

    def json_log(self, end=True):
        msg = lambda role, *parts: json.dumps({"type": "message_end", "message": {  # noqa: E731
            "role": role, "content": list(parts)}})
        text = lambda t: {"type": "text", "text": t}  # noqa: E731
        log = Path(self.tmp.name) / "run.jsonl"
        log.write_text("\n".join([
            json.dumps({"type": "session", "version": 3, "id": "S1"}),
            msg("user", text("the brief")), msg("assistant", text("first thoughts")),
            "not json at all", json.dumps({"type": "tool_execution_end", "result": "message_end"}),
            msg("assistant", {"type": "thinking", "thinking": "hmm"}, text("Final **report**"),
                text("\n- one finding")),
            msg("assistant", {"type": "toolCall", "name": "read"}),
            *([json.dumps({"type": "agent_end", "messages": []})] if end else [])]) + "\n")
        return log

    def test_final_report(self):
        self.assertEqual(dash.final_report(self.json_log()), ("Final **report**\n- one finding", True))
        self.assertEqual(dash.final_report(self.json_log(end=False))[1], False)
        self.assertEqual(dash.final_report(self.home / "nope.jsonl"), ("", False))

    def test_running_while_the_pid_is_alive_then_the_report_is_cached(self):
        self.hook("ok")
        os.environ.update(HOOK_PID=str(os.getpid()), HOOK_LOG=str(self.json_log()))
        f = self.go(thread=False)
        self.assertEqual((f["pid"], f["log"]), (os.getpid(), os.environ["HOOK_LOG"]))
        item, = dash.followups()["items"]
        self.assertEqual((item["running"], item["status"], item["answer"]), (True, "started", ""))
        dash._set_followup(f["id"], pid=dead_pid())
        item, = dash.followups()["items"]
        self.assertEqual((item["running"], item["status"], item["answer"]),
                         (False, "answered", "Final **report**\n- one finding"))
        self.assertEqual(dash.load_store()[1][f["id"]]["answer"], item["answer"])  # cached
        with mock.patch.object(dash, "final_report", side_effect=AssertionError("parsed twice")):
            dash.followups()

    def test_without_a_pid_the_log_must_have_ended(self):
        self.hook("ok")
        os.environ["HOOK_LOG"] = str(self.json_log(end=False))
        self.go(thread=False)
        self.assertEqual(dash.followups()["items"][0]["status"], "started")
        self.json_log()
        self.assertEqual(dash.followups()["items"][0]["status"], "answered")

    def test_a_follow_up_left_running_by_a_dead_dashboard_fails(self):
        self.hook("ok")
        f = self.go(thread=False)
        dash._set_followup(f["id"], status="running")
        self.assertTrue(dash.followups()["items"][0]["running"])
        with mock.patch.object(dash.time, "time", return_value=time.time() + dash.STALE + 5):
            item, = dash.followups()["items"]
        self.assertEqual((item["status"], item["running"]), ("failed", False))
        self.assertIn("interrupted", item["message"])

    def test_done_toggles_and_open_count(self):
        self.hook("ok")
        a, b = self.go(thread=False), self.go("run:s1", thread=False)
        d = dash.followups()
        self.assertEqual((sorted(i["id"] for i in d["items"]), d["open"]),
                         (sorted([a["id"], b["id"]]), 2))
        r = dash.set_triage("f:" + a["id"], done=True)
        self.assertEqual((r["key"], r["triage"]["done"]), ("f:" + a["id"], True))
        datetime.fromisoformat(r["triage"]["done_at"])
        self.assertEqual(dash.followups()["open"], 1)
        self.assertEqual(dash.set_triage("f:" + a["id"], done=False)["triage"]["done_at"], None)
        for key, kw in (("f:nope", {"done": True}), ("f:", {"done": True}),
                        ("f:" + a["id"], {"note": "n"}), ("f:" + a["id"], {"done": "yes"})):
            with self.assertRaises(dash.BadRequest, msg=key):
                dash.set_triage(key, **kw)
        self.assertNotIn("f:" + a["id"], dash.load_triage())


class DoneSyncTest(TriageBase):
    def setUp(self):
        super().setUp()
        self.hook("ok")
        self.ask("ok")

    def done(self):
        return {"f:" + f["id"] for f in dash.load_store()[1].values() if f.get("done")} | {
            k for k, e in dash.load_triage().items() if e.get("done")}

    def test_followup_tick_marks_the_source_once_all_are_done(self):
        a, b = self.go("run:s1", thread=False), self.go("run:s1", "second", thread=False)
        chained = self.go("f:" + a["id"], "and then?", "ask", False)  # root is still run:s1
        other = self.go(P1, thread=False)
        ka, kb, kc = ("f:" + f["id"] for f in (a, b, chained))
        self.assertEqual(dash.set_triage(ka, done=True)["changed"], [ka])
        self.assertEqual(dash.set_triage(kb, done=True)["changed"], [kb])
        self.assertEqual(self.done(), {ka, kb})  # the chained one is still open
        r = dash.set_triage(kc, done=True)
        self.assertEqual((r["key"], r["triage"]["done"], r["changed"]), (kc, True, [kc, "run:s1"]))
        self.assertEqual(self.done(), {ka, kb, kc, "run:s1"})
        self.assertEqual(dash.set_triage(kb, done=False)["changed"], [kb])  # the source stays done
        self.assertEqual(self.done(), {ka, kc, "run:s1"})
        self.assertFalse(dash.load_store()[1][other["id"]]["done"])

    def test_source_tick_marks_its_followups(self):
        a = self.go(P1, thread=False)
        chained = self.go("f:" + a["id"], "and then?", "ask", False)
        other = self.go("run:s1", thread=False)
        ka, kc = "f:" + a["id"], "f:" + chained["id"]
        r = dash.set_triage(P1, done=True)
        self.assertEqual((r["changed"][0], sorted(r["changed"][1:])), (P1, sorted([ka, kc])))
        self.assertEqual(self.done(), {P1, ka, kc})
        self.assertEqual(dash.set_triage(P1, done=True)["changed"], [])  # nothing left to change
        self.assertEqual(dash.set_triage(P1, done=False)["changed"], [P1])  # follow-ups stay done
        self.assertEqual(self.done(), {ka, kc})
        self.assertEqual(dash.set_triage(P1, note="n")["changed"], [])
        self.assertFalse(dash.load_store()[1][other["id"]]["done"])

    def test_root_survives_a_cycle(self):
        fus = {"a": {"source_key": "f:b"}, "b": {"source_key": "f:a"}, "c": {"source_key": P1}}
        self.assertTrue(dash.root_key("f:a", fus).startswith("f:"))
        self.assertEqual(dash.root_key("f:c", fus), P1)
        self.assertEqual(dash.root_key("f:gone", fus), "f:gone")


class RunTriageTest(TriageBase):
    """Bot replies tab: mentions inside a run share the mention keys; a run is keyed run:<id>."""

    def test_replies_carry_keys_and_triage(self):
        s1, s2, old = dash.replies(DIGEST)["items"]
        self.assertEqual([(r["key"], r["triage"]) for r in (s1, s2, old)],
                         [("run:s1", None), ("run:s2", None), ("run:old", None)])
        self.assertEqual([(m["key"], m["triage"]) for m in s1["mentions"]], [(P1, None), (P2, None)])
        self.assertFalse(self.store.exists())  # reading never creates the store
        dash.set_triage(P1, done=True)
        dash.set_triage("run:s2", done=True, note="n")
        s1, s2, _ = dash.replies(DIGEST)["items"]
        self.assertTrue(s1["mentions"][0]["triage"]["done"])  # same key as on Notifications
        self.assertTrue(s2["mentions"][0]["triage"]["done"])  # P1 again, in the older run
        self.assertIsNone(s1["mentions"][1]["triage"])
        self.assertEqual((s1["triage"], s2["triage"]["done"], s2["triage"]["note"]), (None, True, "n"))
        self.assertTrue(dash.mentions(DIGEST, hours=24)["items"][1]["triage"]["done"])

    def test_run_key_must_name_a_run(self):
        # gate: never woke the model; cli/other: not a cron run of a watched job
        for key in ("run:nope", "run:", "run:gate", "run:cli", "run:other", "run"):
            with self.assertRaises(dash.BadRequest, msg=key):
                dash.set_triage(key, done=True)
        self.assertFalse(self.store.exists())
        self.assertTrue(dash.set_triage("run:old", done=True)["ok"])  # no time window for runs
        self.hook("ok")
        with self.assertRaises(dash.BadRequest):
            self.go("run:nope")
        self.assertFalse(self.hook_log.exists())

    def test_followup_on_a_run_without_mentions(self):
        c = sqlite3.connect(self.home / "state.db")
        c.execute("INSERT INTO sessions VALUES ('bare', 'cron', 'slack-mention-digest \u00b7 x',"
                  " 'm-1', ?, 2)", (self.now,))
        c.executemany("INSERT INTO messages(session_id, role, content, timestamp) VALUES (?,?,?,?)",
                      [("bare", "user", "no digest", self.now), ("bare", "assistant", "[SILENT]", self.now)])
        c.commit()
        c.close()
        self.hook("ok")
        self.slack()
        self.assertTrue(dash.set_triage("run:bare", done=True)["ok"])  # a silent run can be done
        f = self.go("run:bare", "")
        self.assertEqual((f["status"], f["context"]["note"]),
                         ("started", "thread unavailable: no Slack permalink"))
        req = self.hook_calls()[0]
        self.assertEqual(req["permalink"], "")
        self.assertTrue(req["block"].endswith("):\n[SILENT]\n\nMentions given to this run:\n\n(none)"))


class TriageHttpTest(TriageBase, HttpBase):
    def tri(self, body, **kw):
        code, _, raw = self.post(body, path="/api/triage", **kw)
        return code, json.loads(raw)

    def fu(self, body):
        code, _, raw = self.post(body, path="/api/followup")
        return code, json.loads(raw)

    def settled(self):
        """GET /api/followups once nothing is running any more (the worker thread is done)."""
        for _ in range(200):
            d = json.loads(self.req("GET", "/api/followups")[2])
            if not any(f["running"] for f in d["items"]):
                return d
            time.sleep(0.05)
        self.fail("follow-up still running")

    def test_triage(self):
        code, r = self.tri({"key": P1, "done": True, "note": "n"})
        self.assertEqual((code, r["ok"], r["key"], r["triage"]["done"], r["triage"]["note"]),
                         (200, True, P1, True, "n"))
        items = json.loads(self.req("GET", f"/api/mentions?job={DIGEST}&hours=24")[2])["items"]
        self.assertEqual([(m["key"], bool(m["triage"])) for m in items], [(P2, False), (P1, True)])
        for body in ({"key": P1, "done": "yes"}, {"key": P1, "note": 5}, {"key": P1},
                     {"key": "https://x.slack.com/archives/C9/p999", "done": True},
                     {"done": True}, [1], {"key": P1, "note": "x" * 4001}):
            self.assertEqual(self.tri(body)[0], 400, body)
        code, r = self.tri({"key": "run:s1", "done": True})
        self.assertEqual((code, r["key"], r["triage"]["done"]), (200, "run:s1", True))
        self.assertEqual(self.tri({"key": "run:nope", "done": True})[0], 400)

    def test_new_posts_keep_the_guards(self):
        self.hook("ok")
        for path, body in (("/api/triage", {"key": P1, "done": True}),
                           ("/api/followup", {"key": P1, "question": "x", "mode": "agent"})):
            self.assertEqual(self.req("POST", path, body)[0], 403, path)  # no CSRF token
            self.assertEqual(self.post(body, path=path, token="wrong")[0], 403)
            self.assertEqual(self.post(body, path=path, Origin="http://evil.example")[0], 403)
            self.assertEqual(self.post(body, path=path, Host="evil.example")[0], 403)
        self.assertEqual(self.req("GET", "/api/followups", Host="evil.example")[0], 403)
        self.assertFalse(self.store.exists())
        self.assertFalse(self.hook_log.exists())

    def test_send_to_agent(self):
        body = {"key": P1, "question": "check the PR", "mode": "agent", "thread": False}
        code, r = self.fu(body)
        self.assertEqual(code, 400)  # no hook configured
        self.assertIn("SLACK_DASHBOARD_FOLLOWUP_CMD", r["error"])
        self.hook("ok")
        for bad in ({**body, "key": "nope"}, {**body, "key": "run:nope"}, {**body, "mode": "x"},
                    {**body, "thread": "yes"}, {"key": P1}):
            self.assertEqual(self.fu(bad)[0], 400, bad)
        self.assertEqual(json.loads(self.req("GET", "/api/followups")[2]), {"items": [], "open": 0})
        code, r = self.fu(body)
        f = r["followup"]
        self.assertEqual((code, r["ok"], f["status"], f["source_key"], f["mode"]),
                         (200, True, "running", P1, "agent"))  # answered at once: a thread works on
        d = self.settled()
        item, = d["items"]
        self.assertEqual((item["id"], item["status"], item["session"], item["resume"], d["open"]),
                         (f["id"], "started", "S1", "cd ~/code && omp --resume S1", 1))
        code, r = self.tri({"key": "f:" + f["id"], "done": True})
        self.assertEqual((code, r["triage"]["done"]), (200, True))
        self.assertEqual(self.tri({"key": "f:nope", "done": True})[0], 400)
        d = json.loads(self.req("GET", "/api/followups")[2])
        self.assertEqual((d["open"], d["items"][0]["done"]), (0, True))
        code, r = self.fu({**body, "key": "run:s1", "question": ""})
        self.assertEqual((code, r["followup"]["source_key"]), (200, "run:s1"))
        self.assertEqual(len(self.settled()["items"]), 2)
        self.assertEqual(self.hook_calls()[-1]["channel"], "bot reply")
        st = json.loads(self.req("GET", "/api/status")[2])
        self.assertEqual(st["followup_agent"], {"configured": True, "label": "hook.py"})

    def test_ask(self):
        body = {"key": "run:s1", "question": "why REVIEW?", "mode": "ask", "thread": False}
        code, r = self.fu(body)
        self.assertEqual(code, 400)
        self.assertIn("SLACK_DASHBOARD_ASK_CMD", r["error"])
        self.ask("ok")
        self.assertEqual(self.fu({**body, "question": ""})[0], 400)
        code, r = self.fu(body)
        self.assertEqual((code, r["followup"]["status"]), (200, "running"))
        item, = self.settled()["items"]
        self.assertEqual((item["status"], item["answer"], item["mode"]),
                         ("answered", "**Answer**: yes\n\n- point", "ask"))
        self.assertIn("Bob asks for a review of #812", self.ask_calls()[0]["prompt"])
        st = json.loads(self.req("GET", "/api/status")[2])
        self.assertEqual(st["ask_agent"], {"configured": True, "label": "ask.py"})

    def test_page_has_the_follow_up_ui_and_no_innerhtml(self):
        page = self.req("GET", "/")[2]
        for want in ("/api/triage", "/api/followup", "/api/followups", "'Done: ' + label", "Follow up",
                     "Your follow-up", "Ask a question, or tell the agent what to do",
                     "Include Slack thread and images", "'Ask'", "'Send to agent'",
                     "Ask answers here in about a minute.", "Open in Follow-ups",
                     'id="tab-followups"', "'run-' + ", "'m-' + ", "SLACK_DASHBOARD_FOLLOWUP_CMD",
                     "SLACK_DASHBOARD_ASK_CMD", "'bot reply, '", "prefers-reduced-motion",
                     "'Show more'", "'Show less'", "aria-expanded", "'Page refreshed '"):
            self.assertIn(want, page)
        for gone in ("Start agent", "Resume agent", "'Save'", "'Clear'"):
            self.assertNotIn(gone, page)
        tabs = [page.index(f'id="tab-{t}"') for t in ("replies", "followups", "activity")]
        self.assertEqual(tabs, sorted(tabs))
        self.assertNotRegex(page, r"\.(inner|outer)HTML\b|insertAdjacentHTML|document\.write")

    def test_row_controls_follow_up_first_done_last(self):
        page = self.req("GET", "/")[2]
        # the controls: an outlined Follow up button, and a real label around the checkbox and "Done"
        for want in ("class: isFollow(items) ? 'fu on' : 'fu', id: 'fu-' + id",
                     "el('label', {class: 'tick'}, cb, 'Done')", "id: 'cb-' + id, 'aria-label': 'Done: ' + label",
                     "button.fu {",
                     ".run-head .tick { margin-left: auto;"):
            self.assertIn(want, page)
        self.assertNotIn("Dealt with: ", page)
        row = page[page.index("function mentionRow("):page.index("function mentionGroups(")]
        self.assertLess(row.index("c.more,"), row.index("class: 'who'"))  # Follow up leads the row
        self.assertLess(row.index("class: 'at num'}, stamp("), row.index("sep(), c.tick)"))  # Done ends the time line
        self.assertEqual(row.count("c.tick"), 1)
        for fn in ("function runCard(", "function fuThread("):  # head lines: Follow up left, Done right
            head = page[page.index(fn):]
            head = head[head.index("class: 'run-head'"):head.index("c.panel")]
            self.assertRegex(head, r"^class: 'run-head'[^}]*\}, c\.more,", fn)
            self.assertLess(head.index("stamp("), head.index("c.tick"), fn)
            self.assertRegex(head, r"c\.tick\),\s+(r\.silent|el\('p')", fn)  # the last child of the head

    def test_follow_up_field_starts_with_the_default_instruction(self):
        page = self.req("GET", "/")[2]
        for want in ("const DEFAULT_MSG = 'Look into the ticket and find its PRs for more context.';",
                     "const DEFAULT_Q = 'Default instruction: look into the ticket and find its PRs for more context';",
                     # only without a draft: one the owner typed, or cleared on purpose, is kept
                     "const draftOf = key => drafts.has(key) ? drafts.get(key) : DEFAULT_MSG;",
                     "ta.value = draftOf(key);", "question: draftOf(key),"):
            self.assertIn(want, page)
        self.assertNotIn("work out what is being asked", page)

    def test_css_colour_tokens_match_design_md(self):
        design = (SCRIPT.parent.parent / "DESIGN.md").read_text()
        front = design.split("---")[1]
        want = {t: dict(re.findall(r'^    ([a-z0-9-]+): "(#[0-9a-f]{6})"$', block, re.M))
                for t, block in re.findall(r"^  (light|dark):\n((?:    .+\n)+)", front, re.M)}
        self.assertEqual((len(want["light"]), len(want["dark"])), (28, 28))
        css = self.req("GET", "/")[2]
        css = css[css.index("<style"):css.index("</style>")]
        got = {}
        for theme, block in zip(("light", "dark"), re.findall(r":root \{(.*?)\}", css, re.S)):
            raw = {**got.get("light", {}), **dict(re.findall(r"--([a-z0-9-]+): ([^;]+);", block))}
            resolve = lambda v: resolve(raw[v[6:-1]]) if v.startswith("var(--") else v  # noqa: E731
            got[theme] = {k: resolve(raw[k]) for k in want[theme]}
        self.assertEqual(got, want)
        # no colour outside the two token blocks, and never pure black or white
        self.assertEqual(sorted(set(re.findall(r"#[0-9a-f]{6}\b", css))),
                         sorted(set(want["light"].values()) | set(want["dark"].values())))
        self.assertNotRegex(css, r"#(000|fff)\b|#(000000|ffffff)\b")

    def test_page_has_the_filter_bar_and_the_colour_tokens(self):
        page = self.req("GET", "/")[2]
        for want in ("role: 'radiogroup'", "role: 'radio'", "'aria-checked'", "'aria-pressed'",  # segmented, toggles
                     "['24h', '24h'], ['3d', '3d'], ['7d', '7d'], ['2w', '2w']",
                     "scoped: true", "'in the last ' + SPAN[SCOPE]",
                     "'Asks you only'", "'Hide done'", "'Show silent'", "'Has follow-up'", "'Running only'",
                     "'Agent only'", "'Errors only'", "'Clear all'", "'Remove filter: '", "'Filters ('",
                     "'Search sender, source or text'", "'Search replies and mentions'", "e.key !== '/'",
                     'id="filters-notifications"', 'id="filters-replies"', 'id="filters-followups"',
                     'id="filters-activity"', "position: sticky", "' of '", "'Nothing matches '",
                     # storage: v3, one scope for the list tabs; v2 and v1 migrated; old scopes mapped
                     "localStorage.setItem('smw-filters'", "{v: 3, tab, scope: SCOPE, ...F}",
                     "if (s.v === 1) s = migrate(s)", "out.scope = scopeOf(used)", "'&hours=' + HOURS[scope]",
                     "'Keeps ' + plural(r.days, 'day')",
                     # colour: every role has an ink and a tint; chips, pills, avatars
                     "--ask:", "--follow:", "--ok:", "--err:", "--info:", "--accent-t:", "--ask-t:",
                     "--follow-t:", "--ok-t:", "--err-t:", "--info-t:", "--mute-t:", "--follow-fill:",
                     ".chip", ".pill", ".av ", "@keyframes pulse", ".live::before { animation: none; }",
                     "'aria-hidden': 'true'}, initials", "'primary agent'", "createElementNS"):
            self.assertIn(want, page)
        for gone in ('id="win"', "Today only", "smw-today", "Reset filters", "Show silent runs", "<select",
                     "'Today'", "'30 days'", "'All'", "isToday", "time scope.",
                     "--hold"):
            self.assertNotIn(gone, page)
        self.assertNotRegex(page, r"#000\b|#fff\b|gradient\(|backdrop-filter")
        code, _, raw = self.req("GET", "/api/replies?hours=1.5")
        self.assertEqual((code, [i["session_id"] for i in json.loads(raw)["items"]]), (200, ["s1"]))
        self.assertEqual(self.req("GET", "/api/replies?hours=0")[0], 400)
        for h in (24, 72, 168, 336):
            self.assertEqual(self.req("GET", f"/api/mentions?hours={h}")[0], 200)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_saved_scopes_migrate(self):
        page = self.req("GET", "/")[2]
        start = page.index("const HOURS = ")
        src = page[start:page.index("\n}\n", page.index("function scopeOf")) + 3]
        cases = {"24h": "24h", "3d": "3d", "2w": "2w", "today": "24h", "30d": "2w", "all": "2w",
                 "7 days": "7d", "720h": "2w", "1h": "24h", "2 weeks": "2w", "4d": "3d",
                 "constructor": "2w", "": "2w"}
        js = src + f"console.log(JSON.stringify({json.dumps(list(cases))}.map(scopeOf)))"
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(json.loads(out.stdout), list(cases.values()), out.stderr)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_pure_helpers(self):
        """Badge counts, the shared scope's storage migration, reply sections, source pills, the
        clamp's ellipsis rule: the page's own functions, run in node."""
        page = self.req("GET", "/")[2]
        src = page[page.index("// --- pure:"):page.index("// --- end pure")]
        js = src + r"""
const assert = require('assert');
const eq = assert.deepStrictEqual;
// badges
const m = o => ({sender: 'Bob', channel: '#dev', text: 'fyi', at: 'Fri 2026-11-20 15:11', ...o});
eq(askCount([m({text: 'can you?'}), m({text: 'can you?'}), m({text: 'ok?', triage: {done: true}}), m({})]), 2);
eq(askCount([m({})]), 0);
const now = Date.parse('2026-12-17T10:00:00Z'), iso = h => new Date(now - h * 3600000).toISOString();
const fus = [{id: '1', session: 'A', at: iso(1)}, {id: '2', session: 'B', at: iso(100)},
  {id: '3', session: 'C', at: iso(1), triage: {done: true}}, {id: '4', session: 'A', at: iso(90)}];
eq(openThreads(fus, now - 24 * 3600000), 1);
eq(openThreads(fus, now - 336 * 3600000), 2);
// storage: one scope; a v2 state keeps the scope of the tab that was open
eq(restore(null).scope, '24h');
eq(restore({v: 9, scope: '7d'}).scope, '24h');
const v2 = {v: 2, tab: 'replies', notifications: {scope: '3d', asks: true},
  replies: {scope: '7d', q: 'x', silent: true, hasfu: 'yes'}, followups: {scope: '2w'}};
const r = restore(v2);
eq([r.scope, r.tab, r.notifications.asks, r.replies.q, r.replies.silent, r.replies.hasfu, 'scope' in r.replies],
  ['7d', 'replies', true, 'x', true, false, false]);
eq(restore({...v2, tab: 'activity'}).scope, '3d');
eq(restore({...v2, tab: 'notifications', notifications: {scope: 'away'}}).scope, '7d');
eq(restore({v: 2, tab: 'followups', followups: {scope: 'all'}}).scope, '2w');
const v1 = restore({v: 1, win: 72, silent: true, 'hidedone-f': true});
eq([v1.scope, v1.replies.silent, v1.followups.hidedone], ['3d', true, true]);
eq(restore({v: 1, win: 72, today: true}).scope, '24h');
const v3 = restore({v: 3, tab: 'followups', scope: '2w', followups: {hidedone: true}, activity: {erronly: true}});
eq([v3.scope, v3.tab, v3.followups.hidedone, v3.activity.erronly], ['2w', 'followups', true, true]);
// reply sections
const s = sections('ACTION PLAN\n- do x\n\n2. Review:\nNone.\n\n**REPLY**\n- None\n\nNO ACTION\n- Bob: fyi');
eq(s.parts, [{label: 'Action plan', body: '- do x'}, {label: 'No action', body: '- Bob: fyi'}]);
eq(noneLine(s.none), 'Review, Reply: none');
eq(sections('Reply to Bob today.\nReview it.'), {parts: [{label: null, body: 'Reply to Bob today.\nReview it.'}], none: []});
eq(sections('intro\nREVIEW\n- a'), {parts: [{label: null, body: 'intro'}, {label: 'Review', body: '- a'}], none: []});
eq(noneLine([]), '');
// source pills: one per label
eq(pillLabels({sender: 'Jira', channel: 'Jira OPS-12', text: 'OPS-12 moved, see OPS-1 and UTF-8'}),
  [['t-ok', 'Jira OPS-12'], ['t-ok', 'Jira OPS-1']]);
eq(pillLabels({channel: '#dev', text: 'acme/api#12 and acme/api#12'}), [['t-accent', '#dev'], ['t-mute', 'PR api#12']]);
eq(pillLabels({channel: 'DM', text: 'AB-1 BC-2 CD-3 DE-4'}).length, 4);  // the source, then at most three
// the ellipsis: only for a cut mid-sentence
eq([midSentence('It ends here.', false), midSentence('She said "stop."', false), midSentence('cut in the mid', false),
  midSentence('cut in the mid', true)], [false, false, true, false]);
eq([statusNote({outcome: 'sent', status: 'completed'}), statusNote({outcome: 'error', status: 'timeout'})],
  ['', 'status timeout']);
eq([awayShown(null), awayShown({dismissed: false, retired: false}), awayShown({retired: true}),
  awayShown({dismissed: true})], [false, true, false, false]);
console.log('ok');
"""
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.stdout.strip(), "ok", out.stderr)


# --- sessions named in notifications / bot replies: row chips and auto threads -------------------

A1, A2 = "01a2374c-1111-4222-8333-444455556666", "feedbeef-aaaa-4bbb-8ccc-ddddeeeeffff"
P4 = "https://x.slack.com/archives/C4/p444"
OUT_S = "\n".join([
    "NEW MENTIONS: 1   (watched user: @sam)   now: Fri 2026-11-06 11:05 +07",
    "",
    "### Mention 1 -- #ops -- from Kim at Fri 2026-11-06 11:00",
    f"Permalink: {P4}",
    "Mention: @sam please review acme/api#12",
    f"review: {A1} (acme/api#12) -> cd ~/code && omp --resume {A1}",
])
REPLY_S = (f"Started a fix.\nomp fix: {A2} (acme/api#13) -> cd ~/code && omp --resume {A2}\n"
           f"The review is `omp --resume {A1}`.")
# Sessions hook stub: logs each call, then prints the file / garbage / fails as argv[1] says.
SESS = """\
import sys
with open(%r, "a") as f:
    f.write("call\\n")
mode = sys.argv[1]
if mode == "ok":
    print(open(%r).read())
elif mode == "text":
    print("this is not json")
else:
    sys.stderr.write("boom: no table\\n")
    sys.exit(3)
"""


class SessionsBase(TriageBase):
    def setUp(self):
        super().setUp()
        c = sqlite3.connect(self.home / "state.db")
        c.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?)",
                  ("s3", "cron", "slack-mention-digest \u00b7 Nov 06 11:05", "m-1", self.now - 1800, 2))
        c.executemany("INSERT INTO messages(session_id, role, content, timestamp) VALUES (?,?,?,?)",
                      [("s3", "user", INTRO + OUT_S + PROMPT, self.now), ("s3", "assistant", REPLY_S, self.now + 1)])
        c.commit()
        c.close()
        self.sess_log = Path(self.tmp.name) / "sess.calls"
        self.sess_data = Path(self.tmp.name) / "sess.json"
        dash.SESSIONS.clear()
        dash.REPORTS.clear()
        self.sessions()

    def sessions(self, mode="ok", rows=()):
        """Point the sessions hook at a stub that prints `rows`; forget the cached answer."""
        self.sess_data.write_text(json.dumps({"sessions": list(rows)}))
        self._stub("SLACK_DASHBOARD_SESSIONS_CMD", "sess.py", SESS % (str(self.sess_log), str(self.sess_data)), mode)
        dash.SESSIONS.clear()

    def row(self, sid, **kw):
        return dict({"session": sid, "kind": "review", "targets": ["acme/api#12"], "agent": "omp",
                     "first_run": "2026-11-06T11:00:00+07:00", "last_run": "2026-11-06T11:02:00+07:00",
                     "runs": 2, "running": False, "pid": None, "log": None,
                     "resume": f"cd ~/code && omp --resume {sid}"}, **kw)

    def autos(self):
        d = dash.followups()
        return {f["session"]: f for f in d["items"] if f["mode"] == "auto"}, d


class SessionsTest(SessionsBase):
    def test_find_sessions(self):
        f = dash.find_sessions
        self.assertEqual(f(OUT_S), [{"id": A1, "kind": "review"}])
        self.assertEqual(f(f"omp fix: resumed {A2} (acme/api#13, aaa..bbb) -> cd ~/c && omp --resume {A2}\n"
                           f"then run claude --resume {A1}.\nreview: busy {A1} (update queued)"),
                         [{"id": A2, "kind": "fix"}, {"id": A1, "kind": "review"}])
        self.assertEqual(f("support: sess_12345 (OPS-1)"), [{"id": "sess_12345", "kind": "support"}])
        self.assertEqual(f(f"open it: omp --resume {A1}"), [{"id": A1, "kind": "agent"}])
        for text in ("review: skipped (not a review request)", "review: failed (boom; log /tmp/x.err)",
                     f"review: (dry run, would resume {A1} for: acme/api#12)",
                     "    fix: database (prod) is down", "omp --resume S1", "review: started (log /tmp/a.log)",
                     "", None):
            self.assertEqual(f(text), [], text)

    def test_rows_name_their_sessions(self):
        by_key = {m["key"]: m["sessions"] for m in dash.mentions(DIGEST)["items"]}
        self.assertEqual((by_key[P4], by_key[P1]), ([{"id": A1, "kind": "review"}], []))
        r = next(r for r in dash.replies(DIGEST)["items"] if r["session_id"] == "s3")
        self.assertEqual(r["sessions"], [{"id": A2, "kind": "fix"}, {"id": A1, "kind": "agent"}])
        self.assertEqual(r["mentions"][0]["sessions"], [{"id": A1, "kind": "review"}])

    def test_auto_threads_with_hook_status(self):
        self.sessions(rows=[self.row(A1, running=True, pid=os.getpid(), log="/nope.jsonl")])
        autos, d = self.autos()
        a, b = autos[A1], autos[A2]
        self.assertEqual(
            (a["id"], a["kind"], a["auto_kind"], a["targets"], a["running"], a["status"], a["sources"],
             a["resume"], a["at"], a["answer"], a["done"]),
            ("s:" + A1, "auto", "review", ["acme/api#12"], True, "running", [P4, "run:s3"],
             f"cd ~/code && omp --resume {A1}", "2026-11-06T11:02:00+07:00", "", False))
        self.assertEqual(a["source_labels"][0], "Kim, #ops")
        self.assertTrue(a["source_labels"][1].startswith("bot reply, "))
        # the hook does not know A2: built from the text alone
        self.assertEqual((b["auto_kind"], b["status"], b["running"], b["targets"], b["resume"], b["sources"]),
                         ("fix", "unknown", False, [], None, ["run:s3"]))
        datetime.fromisoformat(b["at"])
        self.assertEqual((d["open"], "note" in d), (2, False))
        dash.followups()
        self.assertEqual(self.sess_log.read_text(), "call\n")  # cached: one hook call per refresh

    def test_final_report_from_the_hook_log(self):
        log = ReportTest.json_log(self)
        self.sessions(rows=[self.row(A1, log=str(log))])
        a = self.autos()[0][A1]
        self.assertEqual((a["status"], a["answer"]), ("idle", "Final **report**\n- one finding"))
        with mock.patch.object(dash, "final_report", side_effect=AssertionError("parsed twice")):
            self.assertEqual(self.autos()[0][A1]["answer"], a["answer"])  # unchanged file: cached
        (Path(self.tmp.name) / "dir.jsonl").mkdir()
        with mock.patch.object(dash, "final_report", side_effect=AssertionError("must not be read")):
            for bad in (os.path.relpath(log), str(Path(self.tmp.name) / "dir.jsonl"), 5, None):
                self.sessions(rows=[self.row(A1, log=bad)])
                self.assertEqual(self.autos()[0][A1]["answer"], "", bad)
            with mock.patch.object(dash, "LOG_BYTES", 10):
                dash.REPORTS.clear()
                self.sessions(rows=[self.row(A1, log=str(log))])
                self.assertEqual(self.autos()[0][A1]["answer"], "")

    def test_hook_failure_still_builds_the_threads(self):
        for mode, why in (("fail", "boom: no table"), ("text", "bad JSON")):
            self.sessions(mode)
            autos, d = self.autos()
            self.assertEqual({(f["status"], f["running"], f["answer"]) for f in autos.values()},
                             {("unknown", False, "")})
            self.assertEqual((sorted(autos), d["open"]), (sorted([A1, A2]), 2))
            self.assertEqual(d["note"], "sessions hook failed: " + why)
        os.environ["SLACK_DASHBOARD_SESSIONS_CMD"] = "/nonexistent/sessions-hook"
        dash.SESSIONS.clear()
        self.assertTrue(dash.followups()["note"].startswith("sessions hook failed: "))

    def test_default_hook_is_the_bundled_script(self):
        os.environ.pop("SLACK_DASHBOARD_SESSIONS_CMD")
        argv = dash.sessions_cmd()
        self.assertEqual((os.path.basename(argv[1]), argv[2:]), ("review_spawn.py", ["--sessions", "--json"]))
        (self.home / ".env").write_text("SLACK_DASHBOARD_SESSIONS_CMD=/opt/bin/sess 'a b' --json\n")
        self.assertEqual(dash.sessions_cmd(), ["/opt/bin/sess", "a b", "--json"])

    def test_done_is_kept_in_step_with_the_sources(self):
        k1, k2 = "s:" + A1, "s:" + A2
        # P4 has one thread (A1): ticking it ticks P4; run:s3 still has A2 open
        self.assertEqual(dash.set_triage(k1, done=True)["changed"], [k1, P4])
        self.assertEqual(self.autos()[1]["open"], 1)
        self.assertEqual(dash.set_triage("run:s3", done=True)["changed"], ["run:s3", k2])
        autos, d = self.autos()
        self.assertEqual(([autos[A1]["done"], autos[A2]["done"]], d["open"]), ([True, True], 0))
        datetime.fromisoformat(autos[A2]["done_at"])
        self.assertEqual(dash.set_triage(k2, done=False)["changed"], [k2])  # the source stays done
        self.assertEqual(dash.set_triage(k2, done=True)["changed"], [k2])
        for key, kw in (("s:" + "0" * 12, {"done": True}), ("s:", {"done": True}), (k1, {"note": "n"}),
                        (k1, {"followup": True})):
            with self.assertRaises(dash.BadRequest, msg=key):
                dash.set_triage(key, **kw)

    def test_last_open_followup_closes_the_auto_thread_and_its_source(self):
        self.hook("ok")
        f = self.go("s:" + A2, "and now?", thread=False)
        kf = "f:" + f["id"]
        self.assertEqual(dash.set_triage("s:" + A1, done=True)["changed"], ["s:" + A1, P4])
        self.assertEqual(dash.set_triage(kf, done=True)["changed"], [kf, "s:" + A2, "run:s3"])
        g = self.go("s:" + A2, "once more", thread=False)
        dash.set_triage("s:" + A2, done=False)
        r = dash.set_triage("s:" + A2, done=True)  # ticking an auto thread ticks what hangs under it
        self.assertEqual(r["changed"], ["s:" + A2, "f:" + g["id"]])

    def test_follow_up_on_an_auto_thread_resumes_that_session(self):
        self.hook("ok")
        f = self.go("s:" + A2, "push the fix", thread=False)
        req, = self.hook_calls()
        self.assertEqual((req["key"], req["session"], req["note"]), ("s:" + A2, A2, "push the fix"))
        self.assertIn(REPLY_S, req["block"])
        self.assertEqual((f["source_key"], f["source_label"]), ("s:" + A2, "omp fix feedbeef"))
        with self.assertRaises(dash.BadRequest):
            self.go("s:" + "0" * 12)
        self.assertEqual(len(self.hook_calls()), 1)


class NoSessionsTest(TriageBase):
    def test_no_session_in_the_text_means_no_hook_call(self):
        marker = Path(self.tmp.name) / "called"
        self._stub("SLACK_DASHBOARD_SESSIONS_CMD", "sess.py", SESS % (str(marker), str(marker)), "fail")
        dash.SESSIONS.clear()
        self.assertEqual(dash.followups(), {"items": [], "open": 0})
        self.assertFalse(marker.exists())


class SessionsHttpTest(SessionsBase, HttpBase):
    def test_api(self):
        self.sessions(rows=[self.row(A1)])
        d = json.loads(self.req("GET", "/api/followups")[2])
        self.assertEqual(sorted((f["id"], f["mode"], f["status"]) for f in d["items"]),
                         sorted([("s:" + A1, "auto", "idle"), ("s:" + A2, "auto", "unknown")]))
        items = json.loads(self.req("GET", f"/api/mentions?job={DIGEST}&hours=24")[2])["items"]
        self.assertEqual({m["key"]: m["sessions"] for m in items}[P4], [{"id": A1, "kind": "review"}])
        r = json.loads(self.req("GET", "/api/replies")[2])["items"][0]
        self.assertEqual((r["session_id"], [s["id"] for s in r["sessions"]]), ("s3", [A2, A1]))
        post = lambda body: self.post(body, path="/api/triage")  # noqa: E731
        code, _, raw = post({"key": "s:" + A1, "done": True})
        self.assertEqual((code, json.loads(raw)["changed"]), (200, ["s:" + A1, P4]))
        self.assertEqual(post({"key": "s:" + "0" * 12, "done": True})[0], 400)
        self.assertEqual(self.post({"key": "s:" + A1, "done": False}, token="wrong", path="/api/triage")[0], 403)


PA1 = "https://x.slack.com/archives/C7/p1700000001000100"
PA2 = "https://x.slack.com/archives/D7/p1700000002000200"
PA3 = "https://x.slack.com/archives/C8/p1700000003000300?thread_ts=1700000000.000001"


class AwayBase(TriageBase):
    """A catch-up recorded by the watcher (3 days away, ended 30 min ago), the run that carried
    its AWAY line (a mention and a DM block) and a later ordinary run with one more key of it."""

    def setUp(self):
        super().setUp()
        self.wstate = self.home / "scripts" / ".slack-mention-watch.json"
        self.rec = {"from": self.now - 3 * 86400 - 1800, "to": self.now - 1800, "mentions": 2,
                    "dms": 1, "keys": ["C7:1700000001.000100", "D7:1700000002.000200",
                                       "C8:1700000003.000300"]}
        self.write_state([{"from": self.now - 9 * 86400, "to": self.now - 8 * 86400, "mentions": 0,
                           "dms": 0, "keys": []}, self.rec])
        self.add_run("c1", self.now - 1790, self.away_out(self.rec), "WHILE YOU WERE AWAY: 2 items")
        self.add_run("c2", self.now - 600, "\n".join([
            "NEW MENTIONS: 1   (watched user: @sam)   now: Fri 2026-11-06 12:30 +07", "",
            "### Mention 1 -- #ops -- from Dan at Fri 2026-11-06 12:20",
            f"Permalink: {PA3}", "Mention: late one"]), "FYI")

    def when(self, ts):
        return datetime.fromtimestamp(ts).strftime("%a %Y-%m-%d %H:%M")

    def away_out(self, rec):
        return "\n".join([
            "NEW MENTIONS: 2   (watched user: @sam)   now: Fri 2026-11-06 12:00 +07",
            f"AWAY: {self.when(rec['from'])} -> {self.when(rec['to'])} (3d 0h)", "",
            "### Mention 1 -- #dev -- from Bob at Fri 2026-11-06 11:20",
            f"Permalink: {PA1}", "Mention: @sam ping while away", "Thread (1 messages):",
            "[Fri 11-06 11:20] Bob: @sam ping while away", "",
            "### Mention 2 -- DM -- from Eve at Fri 2026-11-06 11:40",
            f"Permalink: {PA2}", "Mention: are you back", "Kind: direct message (2 unanswered)",
            "Thread (2 messages):", "[Fri 11-06 11:30] Eve: hello", "[Fri 11-06 11:40] Eve: are you back"])

    def write_state(self, catchups, path=None):
        (path or self.wstate).write_text(json.dumps(
            {"last_ts": f"{self.now:.6f}", "seen": [], "catchups": catchups}))

    def add_run(self, sid, started, out, reply):
        c = sqlite3.connect(self.home / "state.db")
        c.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?)",
                  (sid, "cron", "slack-mention-digest \u00b7 x", "m-1", started, 2))
        c.executemany("INSERT INTO messages(session_id, role, content, timestamp) VALUES (?,?,?,?)",
                      [(sid, "user", INTRO + out + PROMPT, started), (sid, "assistant", reply, started + 1)])
        c.commit()
        c.close()


class AwayTest(AwayBase):
    def test_status_reports_the_newest_catchup(self):
        a = dash.status()["away"]
        self.assertEqual((a["mentions"], a["dms"], a["notifications"], a["open"], a["dismissed"]),
                         (2, 1, 3, 3, False))
        self.assertEqual(a["duration"], "3d 0h")
        self.assertAlmostEqual(datetime.fromisoformat(a["from"]).timestamp(), self.rec["from"], delta=1)
        self.assertAlmostEqual(datetime.fromisoformat(a["to"]).timestamp(), self.rec["to"], delta=1)
        dash.set_triage(PA1, done=True)
        self.assertEqual(dash.status()["away"]["open"], 2)

    def test_the_header_line_retires(self):  # all done, or 24 h after the window ended
        self.assertFalse(dash.status()["away"]["retired"])
        for key in (PA1, PA2, PA3):
            dash.set_triage(key, done=True)
        a = dash.status()["away"]
        self.assertEqual((a["open"], a["retired"], a["dismissed"]), (0, True, False))
        self.assertEqual(len(dash.mentions(away=True)["items"]), 3)  # the "Away" scope still lists them

    def test_the_header_line_retires_after_a_day(self):
        self.write_state([{**self.rec, "to": self.now - 25 * 3600}])
        a = dash.status()["away"]
        self.assertEqual((a["open"], a["retired"]), (3, True))

    def test_no_catchup_is_null(self):
        for content in (None, "{not json", json.dumps([1]), json.dumps({"last_ts": "1"}),
                        json.dumps({"catchups": "x"}), json.dumps({"catchups": [{"to": "soon"}, 3]})):
            with self.subTest(content=content):
                self.wstate.unlink(missing_ok=True)
                if content is not None:
                    self.wstate.write_text(content)
                self.assertIsNone(dash.status()["away"])
                self.assertEqual(dash.mentions(away=True)["items"], [])

    def test_state_file_is_read_only_and_follows_the_env(self):
        before = (digest(self.wstate), self.wstate.stat().st_mtime_ns)
        dash.status()
        dash.set_triage(dash.status()["away"]["key"], done=True)
        self.assertEqual((digest(self.wstate), self.wstate.stat().st_mtime_ns), before)
        other = Path(self.tmp.name) / "elsewhere.json"
        self.write_state([{**self.rec, "mentions": 7}], other)
        os.environ["SLACK_MENTION_STATE_FILE"] = str(other)
        self.assertEqual(dash.status()["away"]["mentions"], 7)

    def test_catchup_outside_retention_is_dropped(self):
        os.environ["SLACK_DASHBOARD_RETENTION_DAYS"] = "1"
        self.write_state([{**self.rec, "to": self.now - 2 * 86400}])
        self.assertIsNone(dash.status()["away"])

    def test_away_items_and_flags(self):
        items = dash.mentions(away=True)["items"]
        self.assertEqual(sorted(m["key"] for m in items), sorted([PA1, PA2, PA3]))
        self.assertTrue(all(m["away"] for m in items))
        every = {m["key"]: m for m in dash.mentions(hours=24)["items"]}
        self.assertEqual({k for k, m in every.items() if m["away"]}, {PA1, PA2, PA3})
        self.assertFalse(every[P1]["away"])
        self.assertEqual((every[PA2]["channel"], every[PA2]["dm"], every[PA2]["text"]),
                         ("DM", 2, "are you back"))
        self.assertEqual(every[PA1]["dm"], 0)

    def test_run_of_another_window_does_not_count(self):
        older = {"from": self.now - 20 * 86400, "to": self.now - 12 * 3600, "mentions": 1, "dms": 0,
                 "keys": []}
        self.add_run("c0", self.now - 12 * 3600 + 5, self.away_out(older).replace(PA1, P3).replace(PA2, P3),
                     "older catch-up")
        self.assertEqual(dash.status()["away"]["notifications"], 3)
        runs = {r["session_id"]: r for r in dash.replies(hours=24, limit=50)["items"]}
        self.assertEqual(runs["c0"]["away"]["duration"], "3d 0h")  # still a catch-up run

    def test_runs_carry_their_window(self):
        runs = {r["session_id"]: r for r in dash.replies(hours=24, limit=50)["items"]}
        w = runs["c1"]["away"]
        self.assertEqual(w["duration"], "3d 0h")
        self.assertAlmostEqual(datetime.fromisoformat(w["to"]).timestamp(), self.rec["to"], delta=60)
        self.assertIsNone(runs["c2"]["away"])
        self.assertIsNone(runs["s1"]["away"])
        self.assertEqual([m["away"] for m in runs["c2"]["mentions"]], [True])

    def test_dismiss(self):
        key = dash.status()["away"]["key"]
        self.assertEqual(key, f"away:{self.rec['to']!r}")
        for bad in ("away:123", "away:", f"away:{self.now - 8 * 86400!r}x"):
            with self.assertRaises(dash.BadRequest, msg=bad):
                dash.set_triage(bad, done=True)
        for kw in ({"note": "x"}, {"followup": True}, {"done": True, "note": "x"}):
            with self.assertRaises(dash.BadRequest, msg=kw):
                dash.set_triage(key, **kw)
        self.assertFalse(self.store.exists())
        self.assertEqual(dash.set_triage(key, done=True)["changed"], [key])
        self.assertTrue(dash.status()["away"]["dismissed"])
        dash.set_triage(key, done=False)
        self.assertFalse(dash.status()["away"]["dismissed"])

    def test_activity_labels_the_catchup_tick(self):
        iso = lambda t: datetime.fromtimestamp(t).astimezone().isoformat()  # noqa: E731
        c = sqlite3.connect(self.home / "cron" / "executions.db")
        c.execute("INSERT INTO executions VALUES (?,?,?,?,?,?,?,?)",
                  ("ec", DIGEST, "completed", iso(self.rec["to"] - 4), None, iso(self.rec["to"] + 40),
                   None, "delivered"))
        c.commit()
        c.close()
        items = {i["id"]: i for i in dash.activity(DIGEST)["items"]}
        self.assertEqual(items["ec"]["away"]["duration"], "3d 0h")
        self.assertEqual([i["away"] for k, i in items.items() if k != "ec"], [None] * 7)

    def test_waiting_runs_since_the_pause(self):
        done = mock.Mock(stdout="Since ...: 0 mentions, 0 direct-message conversations\n", stderr="",
                         returncode=0)
        with mock.patch.object(dash.subprocess, "run", return_value=done) as run:
            self.assertEqual(dash.waiting(ALERTS), {"output": done.stdout, "exit": 0})
            for bad in (DIGEST, "zzz000", None, ""):  # not paused, not watched, no job
                with self.assertRaises(dash.BadRequest, msg=bad):
                    dash.waiting(bad)
        self.assertEqual(run.call_count, 1)
        argv = run.call_args.args[0]
        paused = datetime.fromisoformat("2026-11-22T09:00:00+07:00").timestamp()
        self.assertEqual((os.path.basename(argv[1]), argv[2:]),
                         ("watch_mentions.py", ["--since", f"{paused:.0f}", "--dms"]))
        self.assertEqual(run.call_args.kwargs["timeout"], 120)
        self.assertFalse(run.call_args.kwargs.get("shell"))

    def test_check_lists_the_watcher_state(self):
        self.assertRegex(dash.check(), r"watcher state:\s+\S+\.slack-mention-watch\.json \(found\)")
        self.wstate.unlink()
        self.assertRegex(dash.check(), r"watcher state:.*\(MISSING\)")


class AwayHttpTest(AwayBase, HttpBase):
    def test_api(self):
        key = json.loads(self.req("GET", "/api/status")[2])["away"]["key"]
        code, _, raw = self.req("GET", "/api/mentions?away=1")
        self.assertEqual((code, len(json.loads(raw)["items"])), (200, 3))
        self.assertEqual(self.post({"key": key, "done": True}, path="/api/triage")[0], 200)
        self.assertTrue(json.loads(self.req("GET", "/api/status")[2])["away"]["dismissed"])
        self.assertEqual(self.post({"key": "away:1", "done": True}, path="/api/triage")[0], 400)

    def test_waiting_is_a_guarded_post(self):
        done = mock.Mock(stdout="Since x", stderr="", returncode=0)
        with mock.patch.object(dash.subprocess, "run", return_value=done) as run:
            self.assertEqual(self.req("GET", f"/api/waiting?job={ALERTS}")[0], 404)
            self.assertEqual(self.req("POST", f"/api/waiting?job={ALERTS}")[0], 403)
            self.assertEqual(self.post(None, path=f"/api/waiting?job={ALERTS}",
                                       Origin="http://evil.example")[0], 403)
            self.assertEqual(self.post(None, path=f"/api/waiting?job={ALERTS}", Host="evil.example")[0], 403)
            self.assertEqual(run.call_count, 0)
            self.assertEqual(self.post(None, path=f"/api/waiting?job={DIGEST}")[0], 400)
            code, _, raw = self.post(None, path=f"/api/waiting?job={ALERTS}")
            self.assertEqual((code, json.loads(raw)), (200, {"output": "Since x", "exit": 0}))
            self.assertEqual(run.call_count, 1)


class RemoteTest(TriageBase, HttpBase):
    """The phone gate (dashboard_remote.py) names its mode in X-Dashboard-Remote."""

    def test_header_marks_the_page(self):
        for mode in ("view", "full"):
            code, _, page = self.req("GET", "/", X_Dashboard_Remote=mode)
            self.assertEqual(code, 200)
            self.assertRegex(page, rf'<html [^>]*data-remote="{mode}"')

    def test_no_or_unknown_mode_leaves_the_page_local(self):
        local = self.req("GET", "/")[2]
        self.assertNotIn("data-remote=", local)
        for junk in ("admin", "", "View", 'view" onload="x'):
            self.assertEqual(self.req("GET", "/", X_Dashboard_Remote=junk)[2], local, junk)

    def test_header_only_hides_controls(self):  # what a mode may do is enforced by the gate
        self.ask("ok")
        body = {"key": "run:s1", "question": "why?", "mode": "ask", "thread": False}
        code, _, raw = self.post(body, path="/api/followup", X_Dashboard_Remote="view")
        self.assertEqual((code, json.loads(raw)["ok"]), (200, True))
        for _ in range(200):  # the worker is done before the temp home goes away
            if not any(f["running"] for f in json.loads(self.req("GET", "/api/followups")[2])["items"]):
                break
            time.sleep(0.05)
        code, _, raw = self.post({"job": DIGEST, "action": "pause"}, X_Dashboard_Remote="view")
        self.assertEqual((code, json.loads(raw)["ok"]), (200, True))
        self.assertEqual(self.calls(), [["cron", "pause", DIGEST]])

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_unreachable_is_told_apart_from_an_error_answer(self):
        page = self.req("GET", "/")[2]
        src = page[page.index("// --- reach:"):page.index("// --- end reach")]
        js = src + r"""
const seen = [];
function reached(ok) { seen.push(ok); }
const answer = (status, body) => async () => new Response(body, {status});
const cases = [async () => { throw new TypeError('Failed to fetch'); },
  async () => { throw new DOMException('timed out', 'TimeoutError'); },
  answer(502, '{"error": "dashboard is down"}'), answer(502, '<html>'),
  answer(500, '{"error": "boom"}'), answer(200, '{"items": []}')];
(async () => {
  const out = [];
  for (const f of cases) {
    globalThis.fetch = f;
    out.push(await api('/api/status').then(d => d, e => [!!e.offline, e.message]));
  }
  console.log(JSON.stringify([out, seen]));
})();
"""
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.stderr, "")
        gone = [True, "no answer"]
        self.assertEqual(json.loads(out.stdout), [
            [gone, gone, gone, gone, [False, "boom"], {"items": []}],
            [False, False, False, False, True, True]])


if __name__ == "__main__":
    unittest.main()
