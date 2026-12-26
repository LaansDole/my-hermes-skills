#!/usr/bin/env python3
"""Tests for skills/slack/slack-mention-watch/scripts/dashboard_ctl.py (real local server, temp HERMES_HOME).

Run:  python3 -m unittest -v tests.test_dashboard_ctl
"""

import http.client
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import tests.test_dashboard_remote as tr  # as a module: its test classes are not collected twice

CTL = Path(__file__).resolve().parent.parent / "skills/slack/slack-mention-watch/scripts/dashboard_ctl.py"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class DashboardCtlTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.home, "cron"))
        self.env = dict(os.environ, HERMES_HOME=self.home)
        self.port = str(free_port())

    def run_ctl(self, *args):
        return subprocess.run([sys.executable, str(CTL), *args, "--port", self.port],
                              env=self.env, capture_output=True, text=True, timeout=30)

    def tearDown(self):
        self.run_ctl("stop")

    def test_lifecycle(self):
        self.assertEqual(self.run_ctl("status").returncode, 3)
        r = self.run_ctl("start")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("started: http://127.0.0.1:" + self.port, r.stdout)
        r = self.run_ctl("start")  # idempotent
        self.assertIn("already running", r.stdout)
        self.assertEqual(self.run_ctl("status").returncode, 0)
        r = self.run_ctl("stop")
        self.assertIn("stopped", r.stdout)
        self.assertEqual(self.run_ctl("status").returncode, 3)

    def test_foreign_port_refused(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", int(self.port)))
            s.listen()
            r = self.run_ctl("start")
        self.assertEqual(r.returncode, 1)
        self.assertIn("in use by something else", r.stdout)


class RemoteCtlTest(tr.FakeTailscale, unittest.TestCase):
    """`dashboard_ctl.py remote start|status|stop` with a fake tailscale CLI."""

    def setUp(self):
        self.setup_fake()
        self.addCleanup(self.never_reset_or_funnel)
        self.home = self.ts / "home"
        (self.home / "cron").mkdir(parents=True)
        self.state = self.home / "scripts" / ".slack-dashboard-remote.json"
        self.env = self.clean_env(self.home)
        self.port = str(free_port())
        self.addCleanup(self.ctl, "stop")

    def ctl(self, *args, **env):
        return subprocess.run([sys.executable, str(CTL), *args, "--port", self.port],
                              env={**self.env, **env}, capture_output=True, text=True, timeout=40)

    def gone(self, pid):
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except OSError:
                return True
            time.sleep(0.1)
        return False

    def mappings(self):
        return [k for s in tr.remote._sections(self.world()["serve"]) for k in s.get("Web", {})]

    def test_remote_lifecycle(self):
        r = self.ctl("remote", "status")
        self.assertEqual((r.returncode, r.stdout.strip()), (3, "remote access off"))
        t = time.time()
        r = self.ctl("remote", "start")
        self.assertLess(time.time() - t, 25)  # a Hermes quick command is killed after 30 s
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("remote access on: " + tr.ORIGIN, r.stdout)
        self.assertIn("Mode: view + Done", r.stdout)
        self.assertNotIn("Loopback only", r.stdout)
        st = json.loads(self.state.read_text())
        self.assertEqual(self.mappings(), [tr.NAME + ":443"])
        self.assertEqual(self.ctl("status").returncode, 0)  # start also started the dashboard
        # phone -> (tailscale serve) -> gate -> dashboard
        c = http.client.HTTPConnection("127.0.0.1", st["gate_port"], timeout=10)
        c.request("GET", "/", headers={"Host": tr.NAME, "Tailscale-User-Login": tr.LOGIN})
        resp = c.getresponse()
        page = resp.read()
        c.close()
        self.assertEqual(resp.status, 200)
        self.assertIn(b"Slack mention watch", page)
        self.assertIn(b'data-remote="view"', page)
        token = re.search(rb'name="?csrf"? content="([^"]+)"', page)[1].decode()
        for origin, want in ((tr.ORIGIN, 400), ("https://evil.example", 403)):  # 400: unknown key
            c = http.client.HTTPConnection("127.0.0.1", st["gate_port"], timeout=10)
            c.request("POST", "/api/triage", body=json.dumps({"key": "nope", "note": "slack words"}),
                      headers={"Host": tr.NAME, "Tailscale-User-Login": tr.LOGIN, "Origin": origin,
                               "X-CSRF-Token": token})
            self.assertEqual(c.getresponse().status, want)
            c.close()
        r = self.ctl("remote", "start")  # idempotent: no second gate, no second serve
        self.assertEqual(r.returncode, 0)
        self.assertIn("already on: " + tr.ORIGIN, r.stdout)
        self.assertEqual(json.loads(self.state.read_text())["pid"], st["pid"])
        r = self.ctl("remote", "status")
        self.assertEqual(r.returncode, 0)
        self.assertIn(tr.ORIGIN, r.stdout)
        self.assertIn("since " + st["started"], r.stdout)
        self.assertIn("view + Done", r.stdout)
        # nothing the control or the gate wrote holds the login, the CSRF token or request text
        for f in (self.state, self.home / "logs" / "slack-dashboard-remote.log",
                  self.home / "logs" / "slack-dashboard-remote.out"):
            for secret in (tr.LOGIN, token, "slack words"):
                self.assertNotIn(secret, f.read_text(), f)
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600, f)
        r = self.ctl("remote", "stop")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "remote access stopped"))
        self.assertTrue(self.gone(st["pid"]) and self.gone(st["child_pid"]))
        self.assertEqual(self.mappings(), [])
        self.assertFalse(self.state.exists())
        self.assertEqual(self.ctl("remote", "status").returncode, 3)
        self.assertEqual(self.ctl("status").returncode, 0)  # the dashboard itself keeps running
        self.assertEqual(self.ctl("remote", "stop").stdout.strip(), "remote access off")

    def test_full_mode_is_named(self):
        r = self.ctl("remote", "start", SLACK_DASHBOARD_REMOTE_ACTIONS="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Mode: full", r.stdout)

    def test_failure_prints_one_next_step(self):
        self.world(status={**tr.status_json(), "BackendState": "Stopped"})
        r = self.ctl("remote", "start")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.strip(), "ERROR: Tailscale is stopped. Open the Tailscale app and "
                         "switch it on (or run: tailscale up), then run this again.")
        self.assertFalse(self.state.exists())
        self.assertEqual(self.ctl("remote", "status").returncode, 3)

    def test_orphaned_tailscale_child(self):
        """A SIGKILLed gate cannot stop its tailscale child: `remote stop` (and a new start) does."""
        self.assertEqual(self.ctl("remote", "start").returncode, 0)
        st = json.loads(self.state.read_text())
        os.kill(st["pid"], signal.SIGKILL)
        self.assertTrue(self.gone(st["pid"]))
        self.assertEqual(self.mappings(), [tr.NAME + ":443"])  # still shared, to a dead port
        r = self.ctl("remote", "status")
        self.assertEqual(r.returncode, 3)
        self.assertIn("left behind", r.stdout)
        r = self.ctl("remote", "stop")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "remote access stopped"))
        self.assertTrue(self.gone(st["child_pid"]))
        self.assertEqual(self.mappings(), [])
        self.assertFalse(self.state.exists())
        # and a new start after another kill clears the old child before it shares again
        self.assertEqual(self.ctl("remote", "start").returncode, 0)
        st = json.loads(self.state.read_text())
        os.kill(st["pid"], signal.SIGKILL)
        self.assertTrue(self.gone(st["pid"]))
        r = self.ctl("remote", "start")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.gone(st["child_pid"]))
        self.assertEqual(self.mappings(), [tr.NAME + ":443"])

    def test_plain_stop_also_stops_remote(self):
        self.assertEqual(self.ctl("remote", "start").returncode, 0)
        st = json.loads(self.state.read_text())
        r = self.ctl("stop")
        self.assertIn("remote access stopped", r.stdout)
        self.assertIn("slack-mention dashboard stopped", r.stdout)
        self.assertTrue(self.gone(st["pid"]) and self.gone(st["child_pid"]))
        self.assertEqual(self.mappings(), [])
        self.assertEqual(self.ctl("status").returncode, 3)

    def test_recycled_pid_is_not_signalled(self):
        """The state file names pids of processes that are not ours: left alone."""
        other = subprocess.Popen(["/bin/sleep", "30"])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        self.state.parent.mkdir(parents=True)
        self.state.write_text(json.dumps({"pid": other.pid, "child_pid": other.pid, "https_port": 443,
                                          "gate_port": 1, "url": tr.ORIGIN, "mode": "view"}))
        self.assertEqual(self.ctl("remote", "status").returncode, 3)
        r = self.ctl("remote", "stop")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "remote access off"))
        self.assertIsNone(other.poll())
        self.assertFalse(self.state.exists())
        for junk in ("[]", '{"pid": "1", "child_pid": true}', '{"pid": -1, "child_pid": 0}', "{"):
            self.state.write_text(junk)
            self.assertEqual(self.ctl("remote", "stop").stdout.strip(), "remote access off", junk)


if __name__ == "__main__":
    unittest.main()
