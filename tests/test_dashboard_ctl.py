#!/usr/bin/env python3
"""Tests for skills/slack/slack-mention-watch/scripts/dashboard_ctl.py (real local server, temp HERMES_HOME).

Run:  python3 -m unittest -v tests.test_dashboard_ctl
"""

import contextlib
import fcntl
import http.client
import importlib.util
import io
import itertools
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
from unittest import mock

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
        self.addCleanup(self.kill_serves)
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

    def serves(self):
        """The pid of every live foreground `tailscale serve` of this test, wrapper scripts too."""
        r = subprocess.run(["ps", "-Aww", "-o", "pid=", "-o", "command="], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=10, check=True)
        return [int(l.split()[0]) for l in r.stdout.splitlines()
                if str(self.ts) in l and " serve --https=" in l]

    def kill_serves(self):
        for pid in self.serves():
            os.kill(pid, signal.SIGKILL)

    def wrap_cli(self):
        """`tailscale` becomes a shell script that runs the real program without `exec`."""
        real = self.bin / "tailscale-real"
        os.rename(self.cli, real)
        Path(self.cli).write_text(f'#!/bin/sh\n"{real}" "$@"\nexit $?\n')
        os.chmod(self.cli, 0o755)

    def ctl_module(self):
        """dashboard_ctl.py loaded into this process, on this test's HERMES_HOME."""
        spec = importlib.util.spec_from_file_location("dashboard_ctl_under_test", CTL)
        module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home)}):
            spec.loader.exec_module(module)
        return module

    def popen_ctl(self, *args):
        p = subprocess.Popen([sys.executable, str(CTL), *args, "--port", self.port], env=self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(), p.stdout.close()))
        return p

    def start_sharing(self):
        r = self.ctl("remote", "start")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def starting(self):
        """`remote start` in the background, caught in its preflight: not sharing yet."""
        self.world(slow_status=1.5)
        p = self.popen_ctl("remote", "start")
        for _ in range(200):
            if self.ts_calls():
                return p
            time.sleep(0.05)
        self.fail("the gate never asked tailscale")

    def through_the_gate(self, path="/"):
        c = http.client.HTTPConnection(
            "127.0.0.1", json.loads(self.state.read_text())["gate_port"], timeout=10)
        c.request("GET", path, headers={"Host": tr.NAME, "Tailscale-User-Login": tr.LOGIN})
        status = c.getresponse().status
        c.close()
        return status

    def dashboard(self):
        """{pid, port} of the dashboard on record."""
        return json.loads((self.home / "scripts" / ".slack-dashboard.json").read_text())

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

    def test_second_start_does_not_take_our_own_share_for_another_program(self):
        """While sharing is on, Tailscale itself answers on the node's address and port."""
        self.world(status=tr.status_json(TailscaleIPs=["127.0.0.1"]))
        port = free_port()
        self.env["SLACK_DASHBOARD_REMOTE_PORT"] = str(port)
        self.start_sharing()
        tr.listener(self, "127.0.0.1", port)
        r = self.ctl("remote", "start")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"already on: {tr.ORIGIN}:{port}", r.stdout)

    def test_port_held_by_another_program_is_explained(self):
        self.world(status=tr.status_json(TailscaleIPs=["127.0.0.1"]))
        port = tr.listener(self, "127.0.0.1")
        r = self.ctl("remote", "start", SLACK_DASHBOARD_REMOTE_PORT=str(port))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(f"nother program on this Mac already uses port {port}", r.stdout)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.serves(), [])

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
        self.start_sharing()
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
        self.start_sharing()
        st = json.loads(self.state.read_text())
        os.kill(st["pid"], signal.SIGKILL)
        self.assertTrue(self.gone(st["pid"]))
        r = self.ctl("remote", "start")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.gone(st["child_pid"]))
        self.assertEqual(self.mappings(), [tr.NAME + ":443"])

    def test_stop_ends_the_program_behind_a_wrapper_script(self):
        self.wrap_cli()
        self.world(slow_bye=1)  # the script is gone at once, the real program a second later
        self.start_sharing()
        self.assertEqual(len(self.serves()), 2)  # the script and the real program
        r = self.ctl("remote", "stop")
        self.assertEqual(self.serves(), [])  # looked up right after "stopped", without a wait
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "remote access stopped"))
        self.assertEqual(self.mappings(), [])
        self.start_sharing()  # the HTTPS port is free again

    def test_stop_after_sigkill_of_the_gate_behind_a_wrapper_script(self):
        self.wrap_cli()
        self.world(slow_bye=1)
        self.start_sharing()
        st = json.loads(self.state.read_text())
        os.kill(st["pid"], signal.SIGKILL)
        self.assertTrue(self.gone(st["pid"]))
        os.kill(st["child_pid"], signal.SIGKILL)  # the script too: only the real program is left
        self.assertTrue(self.gone(st["child_pid"]))
        self.assertEqual(len(self.serves()), 1)
        r = self.ctl("remote", "status")
        self.assertEqual(r.returncode, 3)
        self.assertIn("left behind", r.stdout)
        r = self.ctl("remote", "stop")
        self.assertEqual(self.serves(), [])
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "remote access stopped"))
        self.assertEqual(self.mappings(), [])

    def test_gate_ends_the_program_when_its_wrapper_script_dies(self):
        self.wrap_cli()
        self.start_sharing()
        st = json.loads(self.state.read_text())
        os.kill(st["child_pid"], signal.SIGKILL)
        self.assertTrue(self.gone(st["pid"]))  # the gate stops by itself
        self.assertEqual(self.serves(), [])
        self.assertEqual(self.mappings(), [])

    def test_stop_that_cannot_end_serve_says_so(self):
        """For example a wrapper that runs `sudo tailscale`: not ours to signal."""
        gate_port = free_port()  # its own: `remote stop` ends every process with these arguments
        left = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "serve",
                                 "--https=443", f"http://127.0.0.1:{gate_port}"])
        self.addCleanup(lambda: (left.kill(), left.wait()))
        self.state.parent.mkdir(parents=True)
        self.state.write_text(json.dumps({"pid": 0, "child_pid": left.pid, "https_port": 443,
                                          "gate_port": gate_port, "url": tr.ORIGIN, "mode": "view"}))
        ctl, out = self.ctl_module(), io.StringIO()
        for args in (["remote", "stop"], ["stop", "--port", self.port]):
            with mock.patch.object(ctl.os, "kill", side_effect=PermissionError), \
                    mock.patch.object(ctl.time, "monotonic", side_effect=itertools.count()), \
                    contextlib.redirect_stdout(out):
                self.assertNotEqual(ctl.main(args), 0, args)
            self.assertNotIn("remote access stopped", out.getvalue())
            self.assertNotIn("remote access off", out.getvalue())
            self.assertIn(f"pid {left.pid}", out.getvalue())
            self.assertTrue(self.state.exists())  # a later `remote stop` can still find it
        r = self.ctl("remote", "stop")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "remote access stopped"))
        self.assertIsNotNone(left.wait(5))
        self.assertFalse(self.state.exists())

    def test_stop_during_a_start_ends_with_sharing_off(self):
        p = self.starting()
        r = self.ctl("remote", "stop")
        out = p.communicate(timeout=40)[0]
        self.assertEqual(p.returncode, 0, out)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "remote access stopped"))
        self.assertEqual((self.serves(), self.mappings(), self.state.exists()), ([], [], False))

    def test_start_during_a_start_shares_once(self):
        p = self.starting()
        r = self.ctl("remote", "start")
        out = p.communicate(timeout=40)[0]
        self.assertEqual((p.returncode, r.returncode), (0, 0), out + r.stdout)
        self.assertIn("remote access on: " + tr.ORIGIN, out)
        self.assertIn("already on: " + tr.ORIGIN, r.stdout)
        self.assertEqual(len([c for c in self.ts_calls() if c[0] == "serve" and c[1] != "status"]), 1)
        self.assertEqual(self.ctl("remote", "stop").stdout.strip(), "remote access stopped")
        self.assertEqual((self.serves(), self.mappings()), ([], []))

    def test_waiting_for_another_command_is_bounded(self):
        """Hermes kills a quick command after 30 s without an answer to the user."""
        self.state.parent.mkdir(parents=True)
        with open(f"{self.state}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            t = time.time()
            for p in [self.popen_ctl(*a) for a in (("remote", "start"), ("remote", "stop"), ("stop",))]:
                out = p.communicate(timeout=40)[0]
                self.assertEqual(p.returncode, 1, out)
                self.assertIn("ERROR: another", out)
                self.assertIn("run it again", out)
                self.assertNotIn("remote access off", out)
            self.assertLess(time.time() - t, 20)  # and leaves time for the work after the wait
            self.assertEqual(self.ts_calls(), [])  # nothing was started
        self.assertEqual(self.ctl("remote", "stop").stdout.strip(), "remote access off")

    def test_detached_children_do_not_hold_the_lock(self):
        self.start_sharing()
        with open(f"{self.state}.lock") as lock:  # the gate, serve and the dashboard run on
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(self.through_the_gate(), 200)
        self.assertEqual(stat.S_IMODE(os.stat(f"{self.state}.lock").st_mode), 0o600)

    def test_start_brings_back_a_crashed_dashboard(self):
        self.start_sharing()
        gate, dead = json.loads(self.state.read_text())["pid"], self.dashboard()["pid"]
        os.kill(dead, signal.SIGKILL)
        self.assertTrue(self.gone(dead))
        self.assertEqual(self.through_the_gate(), 502)
        r = self.ctl("remote", "start")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("already on: " + tr.ORIGIN, r.stdout)
        self.assertEqual(self.through_the_gate(), 200)
        self.assertEqual(json.loads(self.state.read_text())["pid"], gate)  # sharing went on

    def test_start_without_a_port_uses_the_running_dashboard(self):
        self.assertEqual(self.ctl("start").returncode, 0)
        first = self.dashboard()
        self.addCleanup(lambda: self.gone(first["pid"]) or os.kill(first["pid"], signal.SIGKILL))
        # the documented command, with another free port as the default instead of the real 8090
        default = str(free_port())
        r = subprocess.run([sys.executable, "-c", "import sys\n__file__ = %r\nexec(compile(open(__file__)"
                            ".read().replace('8090', %r), __file__, 'exec'))" % (str(CTL), default),
                            "remote", "start"], env=self.env, capture_output=True, text=True, timeout=40)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(json.loads(self.state.read_text())["upstream_port"], int(self.port))
        self.assertEqual(self.dashboard(), first)  # no second one
        with socket.socket() as s:
            self.assertNotEqual(s.connect_ex(("127.0.0.1", int(default))), 0)

    def test_plain_stop_also_stops_remote(self):
        self.start_sharing()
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
