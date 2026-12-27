#!/usr/bin/env python3
"""Tests for skills/slack/slack-mention-watch/scripts/dashboard_remote.py: the Tailscale gate in
front of a real local dashboard on synthetic data. No network, no Slack, no real tailscale: the
CLI is a fake script in a temp dir.

Run:  python3 -m unittest -v tests.test_dashboard_remote
"""

import contextlib
import http.client
import importlib.util
import io
import json
import os
import queue
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import tests.test_dashboard as td  # as a module: its test classes are not collected twice

SCRIPT = Path(__file__).resolve().parent.parent / "skills/slack/slack-mention-watch/scripts/dashboard_remote.py"
_spec = importlib.util.spec_from_file_location("dashboard_remote_under_test", SCRIPT)
remote = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(remote)

NAME = "mac.tail1234.ts.net"
LOGIN = "me@example.com"
ORIGIN = "https://" + NAME
ROUTES = ([("GET", p) for p in sorted(remote.GET)] + [("POST", p) for p in sorted(remote.POST)]
          + [("POST", p) for p in sorted(remote.ACTIONS)])
SLACK_TEXT = ("can you review", "the fix is ready", "thanks for the help")  # from td.OUT1


class GateBase(td.TriageBase, td.HttpBase):
    actions = False

    def setUp(self):
        super().setUp()
        for k in list(os.environ):  # nothing of the real setup; Base's patch.dict restores it
            if k.startswith("SLACK_") and k not in ("SLACK_DASHBOARD_RETENTION_DAYS", "SLACK_REVIEW_STATE"):
                os.environ.pop(k)
        self.seen = []  # (method, path, headers) of every request that reached the dashboard
        allowed = td.dash.Handler._allowed

        def spy(handler, post):
            self.seen.append((handler.command, handler.path, handler.headers.items()))
            return allowed(handler, post)

        p = mock.patch.object(td.dash.Handler, "_allowed", spy)
        p.start()
        self.addCleanup(p.stop)
        self.audit = self.home / "logs" / "slack-dashboard-remote.log"
        self.gate = self.start_gate()

    def start_gate(self, **kw):
        kw.setdefault("actions", self.actions)
        gate = remote.make_gate(NAME, [LOGIN], self.port, **kw)
        threading.Thread(target=gate.serve_forever, daemon=True).start()
        self.addCleanup(gate.server_close)
        self.addCleanup(gate.shutdown)
        return gate

    def raw(self, data, gate=None):
        """Send bytes to the gate; (status, [(header, value)], body)."""
        s = socket.create_connection(("127.0.0.1", (gate or self.gate).server_address[1]), timeout=10)
        self.addCleanup(s.close)
        s.sendall(data)
        s.shutdown(socket.SHUT_WR)
        r = http.client.HTTPResponse(s)
        r.begin()
        return r.status, r.getheaders(), r.read()

    def rq(self, method, path, body=None, host=NAME, login=LOGIN, origin=ORIGIN, token=None,
           extra=(), length=True, gate=None):
        """One request as tailscale serve would send it; None drops a header, a list repeats it."""
        data = b"" if body is None else json.dumps(body).encode()
        heads = [("Host", host), ("Tailscale-User-Login", login)]
        if method == "POST":
            heads += [("Origin", origin), ("X-CSRF-Token", self.srv.token if token is None else token)]
            if length:
                heads.append(("Content-Length", str(len(data))))
        lines = [f"{method} {path} HTTP/1.1"]
        for k, v in [*heads, *extra]:
            lines += [f"{k}: {x}" for x in (v if isinstance(v, list) else [v]) if x is not None]
        return self.raw("\r\n".join(lines).encode() + b"\r\n\r\n" + data, gate)

    def every_route_refused(self, code=403, **kw):
        for method, path in ROUTES:
            with self.subTest(method=method, path=path):
                status, heads, body = self.rq(method, path, {"key": td.P1, "done": True}
                                              if method == "POST" else None, **kw)
                self.assertEqual(status, code)
                self.assertEqual(json.loads(body), {"error": "forbidden"})
        self.assertEqual(self.seen, [])  # nothing reached the dashboard
        self.assertFalse(self.store.exists())


class IdentityTest(GateBase):
    def test_owner_gets_the_page_and_the_api(self):
        status, heads, body = self.rq("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Slack mention watch", body)
        status, _, body = self.rq("GET", "/api/status?x=1")
        self.assertEqual((status, len(json.loads(body)["jobs"])), (200, 3))

    def test_wrong_host(self):
        for host in ("evil.example", f"127.0.0.1:{self.port}", "localhost", NAME + ":443",
                     NAME + ":8443", NAME.upper(), NAME + ".", "x" + NAME, None, [NAME, NAME],
                     [NAME, "evil.example"]):
            with self.subTest(host=host):
                self.assertEqual(self.rq("GET", "/api/status", host=host)[0], 403)
        self.every_route_refused(host="evil.example")

    def test_host_carries_the_port_when_not_443(self):
        gate = self.start_gate(https_port=8443)
        self.assertEqual(self.rq("GET", "/api/status", gate=gate)[0], 403)
        self.assertEqual(self.rq("GET", "/api/status", host=NAME + ":8443", gate=gate)[0], 200)
        body = {"key": td.P1, "done": True}
        self.assertEqual(self.rq("POST", "/api/triage", body, host=NAME + ":8443", gate=gate)[0], 403)
        self.assertEqual(self.rq("POST", "/api/triage", body, host=NAME + ":8443",
                                 origin=ORIGIN + ":8443", gate=gate)[0], 200)

    def test_missing_login(self):
        self.every_route_refused(login=None)
        self.assertEqual(self.rq("GET", "/", login="")[0], 403)

    def test_foreign_login(self):
        self.every_route_refused(login="eve@example.com")
        for login in (LOGIN + " ", "x" + LOGIN, LOGIN + ", eve@example.com", "*", "example.com"):
            self.assertEqual(self.rq("GET", "/", login=login)[0], 403, login)

    def test_duplicate_login(self):
        self.every_route_refused(login=[LOGIN, LOGIN])
        self.assertEqual(self.rq("GET", "/", login=[LOGIN, "eve@example.com"])[0], 403)
        self.assertEqual(self.rq("GET", "/", login=["eve@example.com", LOGIN])[0], 403)

    def test_differently_cased_login(self):
        self.every_route_refused(login="Me@Example.com")  # the value is compared exactly
        # header names are case-insensitive: a second copy under another case is a duplicate
        self.every_route_refused(extra=[("tailscale-user-login", LOGIN)])
        self.every_route_refused(login=None, extra=[("TAILSCALE-USER-LOGIN", "eve@example.com")])
        # and one lowercase header with the right value is the owner (HTTP/2 sends lowercase)
        self.assertEqual(self.rq("GET", "/api/status", login=None,
                                 extra=[("tailscale-user-login", LOGIN)])[0], 200)

    def test_funnel_header_present(self):
        self.every_route_refused(extra=[("Tailscale-Funnel-Request", "?1")])
        for name, value in (("tailscale-funnel-request", "?1"), ("Tailscale-Funnel-Request", ""),
                            ("Tailscale-Funnel-Request", "?0")):
            self.assertEqual(self.rq("GET", "/", extra=[(name, value)])[0], 403, (name, value))

    def test_more_allowed_users_are_exact(self):
        gate = remote.make_gate(NAME, [LOGIN, "ann@example.com"], self.port)
        threading.Thread(target=gate.serve_forever, daemon=True).start()
        self.addCleanup(gate.server_close)
        self.addCleanup(gate.shutdown)
        self.assertEqual(self.rq("GET", "/api/status", login="ann@example.com", gate=gate)[0], 200)
        self.assertEqual(self.rq("GET", "/api/status", login="bob@example.com", gate=gate)[0], 403)


class OriginTest(GateBase):
    BODY = {"key": td.P1, "done": True}

    def test_missing_origin(self):
        for path in sorted(remote.POST | remote.ACTIONS):
            self.assertEqual(self.rq("POST", path, self.BODY, origin=None)[0], 403, path)
        self.assertEqual(self.seen, [])

    def test_foreign_origin(self):
        for origin in ("https://evil.example", "http://" + NAME, ORIGIN + ":444", ORIGIN + "/",
                       "null", ORIGIN.upper(), f"http://127.0.0.1:{self.port}", [ORIGIN, ORIGIN],
                       [ORIGIN, "https://evil.example"]):
            with self.subTest(origin=origin):
                self.assertEqual(self.rq("POST", "/api/triage", self.BODY, origin=origin)[0], 403)
        self.assertEqual(self.seen, [])
        self.assertFalse(self.store.exists())

    def test_own_origin_and_csrf_token(self):
        for token in ("wrong", "", [self.srv.token, self.srv.token], "a b"):
            self.assertEqual(self.rq("POST", "/api/triage", self.BODY, token=token)[0], 403, token)
        self.assertFalse(self.store.exists())  # the dashboard checked the forwarded token
        status, _, body = self.rq("POST", "/api/triage", self.BODY)
        self.assertEqual((status, json.loads(body)["triage"]["done"]), (200, True))


class CrossSiteTest(GateBase):
    """Browsers name the site a request comes from in Sec-Fetch-Site; other clients send none."""

    def test_other_sites_cannot_call_the_api(self):
        for site in ("cross-site", "same-site", "", ["same-origin", "cross-site"]):
            for method, path in ROUTES:
                if not path.startswith("/api/"):  # the page and its icons
                    continue
                with self.subTest(site=site, path=path):
                    status, _, body = self.rq(method, path, {"key": td.P1, "done": True}
                                              if method == "POST" else None,
                                              extra=[("Sec-Fetch-Site", site)])
                    self.assertEqual((status, json.loads(body)), (403, {"error": "forbidden"}))
        self.assertEqual(self.seen, [])  # so nothing was started for them
        self.assertIn("refused reason=cross-site path=/api/activity", self.audit.read_text())

    def test_page_opens_from_a_link_and_can_call_the_api(self):
        status, _, body = self.rq("GET", "/", extra=[  # a tap on the link in Slack
            ("Sec-Fetch-Site", "cross-site"), ("Sec-Fetch-Mode", "navigate"), ("Sec-Fetch-Dest", "document")])
        self.assertEqual(status, 200)
        self.assertIn(b"Slack mention watch", body)
        for site in ("same-origin", "none", None):  # the page itself, a typed address, curl
            with self.subTest(site=site):
                extra = [("Sec-Fetch-Site", site)]
                self.assertEqual(self.rq("GET", "/api/status", extra=extra)[0], 200)
                self.assertEqual(self.rq("POST", "/api/triage", {"key": td.P1, "done": True},
                                         extra=extra)[0], 200)


class IconTest(GateBase):
    ICONS = {"/apple-touch-icon.png": ("apple-touch-icon.png", (180, 180, 2)),
             "/favicon.ico": ("favicon.png", (32, 32, 6))}

    def test_icons_come_through_unchanged(self):
        for path, (name, size) in self.ICONS.items():
            for site in (None, "none", "same-origin", "same-site", "cross-site"):
                with self.subTest(path=path, site=site):
                    status, heads, body = self.rq("GET", path, extra=[("Sec-Fetch-Site", site)])
                    got = dict(heads)
                    self.assertEqual((status, got["Content-Type"], got["X-Content-Type-Options"]),
                                     (200, "image/png", "nosniff"))
                    self.assertEqual(body, (SCRIPT.parent / name).read_bytes())
                    self.assertEqual(td.png_size(body), size)

    def test_icons_need_the_owner(self):
        for path in self.ICONS:
            for kw in ({"login": None}, {"login": "eve@example.com"}, {"login": [LOGIN, LOGIN]},
                       {"host": "evil.example"}, {"extra": [("Tailscale-Funnel-Request", "?1")]}):
                with self.subTest(path=path, **kw):
                    status, _, body = self.rq("GET", path, **kw)
                    self.assertEqual((status, json.loads(body)), (403, {"error": "forbidden"}))
            self.assertEqual(self.rq("POST", path, {})[0], 405)
        for path in ("/apple-touch-icon-precomposed.png", "/favicon.png", "/apple-touch-icon.png/"):
            self.assertEqual(self.rq("GET", path)[0], 404, path)
        self.assertEqual(self.seen, [])


class ServerTest(GateBase):
    def left(self, data, before_reset=lambda: None):
        """What the gate prints when a client sends this and drops the connection."""
        done, end = queue.Queue(), self.gate.shutdown_request
        self.gate.shutdown_request = lambda request: (end(request), done.put(True))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            s = socket.create_connection(self.gate.server_address, timeout=10)
            s.sendall(data)
            before_reset()
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            s.close()  # a reset, as from a phone that lost its network
            self.answer.set()
            done.get(timeout=10)  # the handler is through, its error handling too
        return err.getvalue()

    def test_client_that_leaves_early_is_not_written_to_the_out_file(self):
        self.answer = threading.Event()

        def asked():
            for _ in range(200):
                if self.seen:
                    return
                time.sleep(0.05)
            self.fail("the request did not reach the dashboard")

        request = f"GET /api/status HTTP/1.1\r\nHost: {NAME}\r\nTailscale-User-Login: {LOGIN}\r\n"
        with mock.patch.object(td.dash, "status", side_effect=lambda ids: self.answer.wait(10) and {}):
            self.assertEqual(self.left(request.encode() + b"\r\n", asked), "")  # before its answer
        self.assertEqual(self.left(request.encode()), "")  # in the middle of its request

    def test_handler_bug_still_leaves_its_traceback(self):
        self.answer = threading.Event()
        with mock.patch.object(remote.Gate, "_handle", side_effect=ValueError("a real bug")):
            self.assertIn("ValueError: a real bug", self.left(b"GET / HTTP/1.1\r\n\r\n",
                                                              lambda: time.sleep(0.3)))

    def test_burst_of_connections_is_not_refused(self):
        srv = remote.make_gate(NAME, [LOGIN], self.port)
        self.addCleanup(srv.server_close)
        td.burst(self, srv)


class RoutingTest(GateBase):
    def test_followup_and_control_refused_by_default(self):
        self.hook("ok")
        self.ask("ok")
        for path, body in (("/api/followup", {"key": td.P1, "question": "x", "mode": "agent"}),
                           ("/api/followup", {"key": td.P1, "question": "x", "mode": "ask"}),
                           ("/api/control", {"job": td.DIGEST, "action": "pause"})):
            status, _, raw = self.rq("POST", path, body)
            self.assertEqual(status, 403, path)
            self.assertIn("SLACK_DASHBOARD_REMOTE_ACTIONS=1", json.loads(raw)["error"])
        time.sleep(0.3)
        self.assertEqual(self.seen, [])
        self.assertFalse(self.hook_log.exists() or self.ask_log.exists())
        self.assertEqual(self.calls(), [])  # hermes cron pause never ran
        self.assertIn(b'data-remote="view"', self.rq("GET", "/")[2])

    def test_triage_body_cannot_start_a_process(self):
        """View mode forwards /api/triage: no field of its body may start the hook, the ask
        command or hermes. (It cannot: set_triage only writes the triage store.)"""
        self.hook("ok")
        self.ask("ok")
        with mock.patch.object(td.dash.subprocess, "run", wraps=td.dash.subprocess.run) as run, \
                mock.patch.object(td.dash.subprocess, "Popen", wraps=td.dash.subprocess.Popen) as popen:
            for body in ({"key": td.P1, "followup": True},
                         {"key": td.P1, "done": True, "note": "n", "followup": True,
                          "question": "run it", "mode": "agent", "thread": True,
                          "action": "pause", "job": td.DIGEST, "until": "2030-01-01T00:00"},
                         {"key": "run:s1", "done": True, "mode": "ask", "question": "q"},
                         {"key": td.P2, "followup": True, "mode": "agent", "question": "q"}):
                status, _, raw = self.rq("POST", "/api/triage", body)
                self.assertEqual(status, 200, raw)
            time.sleep(0.3)
            self.assertEqual((run.call_count, popen.call_count), (0, 0))
        self.assertFalse(self.hook_log.exists() or self.ask_log.exists())
        self.assertEqual(self.calls(), [])
        self.assertEqual(json.loads(self.rq("GET", "/api/followups")[2])["items"], [])

    def test_path_tricks(self):
        for path in ("//api/status", "/api/%73tatus", "/api/../api/status", "/api/../", "/api/./status",
                     "/./", "/api/status/", "/API/STATUS", "/api/status;x", "/api/status%00",
                     "/api/status%3Fx", f"http://{NAME}/api/status", "/api/followups/../control",
                     "/%2e%2e/api/status", "/api", "/favicon.svg", "/api/triage/", "*"):
            with self.subTest(path=path):
                self.assertEqual(self.rq("GET", path)[0], 404)
                self.assertEqual(self.rq("POST", path, {"key": td.P1, "done": True})[0], 404)
        self.assertEqual(self.rq("GET", "/api/status?job=a\x7fb")[0], 400)
        self.assertEqual(self.seen, [])

    def test_other_methods(self):
        for method, path in (("POST", "/"), ("POST", "/api/status"), ("GET", "/api/triage"),
                             ("GET", "/api/live"), ("HEAD", "/"), ("PUT", "/api/triage"),
                             ("DELETE", "/api/status"), ("OPTIONS", "/api/triage"),
                             ("PATCH", "/api/control"), ("BREW", "/"), ("GET", "/api/followup")):
            with self.subTest(method=method, path=path):
                self.assertEqual(self.rq(method, path)[0], 405)
        self.assertEqual(self.seen, [])

    def test_transfer_encoding_and_content_length(self):
        body = {"key": td.P1, "done": True}
        data = json.dumps(body).encode()
        n = str(len(data))
        for extra in ([("Transfer-Encoding", "chunked")], [("transfer-encoding", "identity")],
                      [("Content-Length", n), ("Content-Length", n)],
                      [("Content-Length", n), ("content-length", "0")],
                      [("Content-Length", "abc")], [("Content-Length", "-1")],
                      [("Content-Length", "+" + n)], [("Content-Length", f"{n}, {n}")],
                      [("Content-Length", "0x10")], [("Content-Length", "")]):
            with self.subTest(extra=extra):
                self.assertEqual(self.rq("POST", "/api/triage", body, length=False, extra=extra)[0], 400)
        self.assertEqual(self.rq("GET", "/api/status", extra=[("Transfer-Encoding", "chunked")])[0], 400)
        self.assertEqual(self.rq("POST", "/api/triage", {"key": td.P1, "note": "x" * 70000})[0], 413)
        # a body shorter than its Content-Length: refused, not forwarded
        self.assertEqual(self.rq("POST", "/api/triage", None, length=False,
                                 extra=[("Content-Length", "50")])[0], 400)
        self.assertEqual(self.seen, [])
        self.assertFalse(self.store.exists())

    def test_request_headers_are_built_from_scratch(self):
        status, _, body = self.rq("GET", "/", extra=[
            ("X-Dashboard-Remote", "full"), ("Cookie", "a=b"), ("Authorization", "Bearer x"),
            ("X-Forwarded-For", "1.2.3.4"), ("X-Forwarded-Host", "evil.example")])
        self.assertEqual(status, 200)
        self.assertIn(b'data-remote="view"', body)  # the client's X-Dashboard-Remote is ignored
        self.assertNotIn(b'data-remote="full"', body)
        self.rq("POST", "/api/triage", {"key": td.P1, "done": True},
                extra=[("X-Dashboard-Remote", "full"), ("Content-Type", "text/evil")])
        (_, _, get), (_, _, post) = self.seen
        self.assertEqual(sorted(get), [("Host", f"127.0.0.1:{self.port}"), ("X-Dashboard-Remote", "view")])
        self.assertEqual(dict(post), {"Host": f"127.0.0.1:{self.port}", "X-Dashboard-Remote": "view",
                                      "Content-Type": "application/json", "X-CSRF-Token": self.srv.token,
                                      "Content-Length": str(len(json.dumps({"key": td.P1, "done": True})))})
        self.assertEqual(len(post), 5)

    def test_response_headers(self):
        for method, path in (("GET", "/"), ("GET", "/api/status"), ("GET", "/nope"),
                             ("PUT", "/"), ("POST", "/api/control")):
            status, heads, _ = self.rq(method, path, {} if method == "POST" else None)
            got = {k.lower(): v for k, v in heads}
            self.assertEqual((got["cache-control"], got["x-content-type-options"],
                              got["referrer-policy"]), ("no-store", "nosniff", "no-referrer"), path)
            self.assertLessEqual(set(got), {"server", "date", "content-type", "content-length",
                                            "cache-control", "x-content-type-options",
                                            "referrer-policy", "content-security-policy", "allow"})
        csp = dict(self.rq("GET", "/")[1])["Content-Security-Policy"]  # the dashboard's own
        self.assertIn("default-src 'none'", csp)
        self.assertIn(f"script-src 'nonce-{self.srv.nonce}'", csp)

    def test_dashboard_down_is_a_readable_502(self):
        self.srv.shutdown()
        self.srv.server_close()
        status, _, body = self.rq("GET", "/api/status")
        self.assertEqual(status, 502)
        self.assertIn("not answering", json.loads(body)["error"])

    def test_local_page_unchanged_without_the_header(self):
        for extra in ({}, {"X_Dashboard_Remote": "admin"}, {"X_Dashboard_Remote": "VIEW"}):
            status, _, body = self.req("GET", "/", **extra)  # straight to the dashboard
            self.assertEqual(status, 200)
            self.assertNotIn("data-remote=", body)
        self.assertIn('data-remote="full"', self.req("GET", "/", X_Dashboard_Remote="full")[2])


class ActionsTest(GateBase):
    actions = True  # SLACK_DASHBOARD_REMOTE_ACTIONS=1

    def test_followup_and_control_allowed_with_actions(self):
        self.hook("ok")
        self.assertIn(b'data-remote="full"', self.rq("GET", "/")[2])
        status, _, raw = self.rq("POST", "/api/followup",
                                 {"key": td.P1, "question": "x", "mode": "agent", "thread": False})
        self.assertEqual((status, json.loads(raw)["ok"]), (200, True))
        for _ in range(100):
            if self.hook_log.exists():
                break
            time.sleep(0.05)
        self.assertEqual(len(self.hook_calls()), 1)
        status, _, raw = self.rq("POST", "/api/control", {"job": td.DIGEST, "action": "pause"})
        self.assertEqual((status, json.loads(raw)["ok"]), (200, True))
        self.assertEqual(self.calls(), [["cron", "pause", td.DIGEST]])

    def test_actions_keep_every_other_check(self):
        body = {"job": td.DIGEST, "action": "pause"}
        self.every_route_refused(login="eve@example.com")
        self.every_route_refused(extra=[("Tailscale-Funnel-Request", "?1")])
        self.assertEqual(self.rq("POST", "/api/control", body, origin=None)[0], 403)
        self.assertEqual(self.rq("POST", "/api/control", body, token="wrong")[0], 403)
        self.assertEqual(self.calls(), [])


class AuditTest(GateBase):
    def test_refusals_are_logged_without_secrets(self):
        self.rq("GET", "/api/status?q=can+you+review", login="eve@example.com")
        self.rq("GET", "/api/status", host="evil.example")
        self.rq("GET", "/", extra=[("Tailscale-Funnel-Request", "?1")])
        self.rq("POST", "/api/triage", {"key": td.P1, "note": "the fix is ready"}, origin=None)
        self.rq("POST", "/api/followup", {"key": td.P1, "question": "thanks for the help"})
        self.rq("GET", "/thanks-for-the-help/" + LOGIN + "/" + self.srv.token)
        self.rq("POST", "/api/triage", {"key": td.P1, "done": True})  # allowed: not logged
        self.rq("GET", "/")
        log = self.audit.read_text()
        lines = log.splitlines()
        self.assertEqual([l.split(" ", 1)[1] for l in lines], [
            "refused reason=identity path=/api/status", "refused reason=host path=/api/status",
            "refused reason=funnel path=/", "refused reason=origin path=/api/triage",
            "refused reason=actions-off path=/api/followup",
            "refused reason=not-found path=(unlisted)"])
        for secret in (LOGIN, "eve@", "example.com", self.srv.token, "thanks", *SLACK_TEXT):
            self.assertNotIn(secret, log)
        self.assertEqual(stat.S_IMODE(self.audit.stat().st_mode), 0o600)

    def test_refusals_are_rate_limited(self):
        with mock.patch.object(remote.time, "time", return_value=1e9):
            for _ in range(remote.LOG_PER_MINUTE + 30):
                self.rq("GET", "/", login=None)
        self.assertEqual(len(self.audit.read_text().splitlines()), remote.LOG_PER_MINUTE)
        with mock.patch.object(remote.time, "time", return_value=1e9 + 61):
            self.rq("GET", "/", login=None)
        lines = self.audit.read_text().splitlines()
        self.assertEqual(len(lines), remote.LOG_PER_MINUTE + 2)
        self.assertTrue(lines[-2].endswith("refused-not-logged count=30"), lines[-2])


# --- tailscale: a fake CLI ---------------------------------------------------------------------

# Reads its answers from world.json, appends its argv to calls.jsonl. A foreground `serve` adds
# its mapping to the serve config (under Foreground, or at the top with "flat") and takes only
# that mapping away on SIGTERM / SIGINT ("slow_bye": after that many seconds). With "mac_app" it
# is the binary inside Tailscale.app: the CLI only with TAILSCALE_BE_CLI or signs of a shell.
# "slow_status": `status --json` takes that many seconds. "hide": the next so many answers of
# `serve status` are empty. "no_mapping" with "serve_says": serve prints that and waits.
FAKE_TS = "#!" + sys.executable + r'''
import json, os, signal, sys, time
D = %r
def world():
    with open(os.path.join(D, "world.json")) as f:
        return json.load(f)
def put(w):
    tmp = os.path.join(D, "world.%%d" %% os.getpid())
    with open(tmp, "w") as f:
        json.dump(w, f)
    os.replace(tmp, os.path.join(D, "world.json"))
a = sys.argv[1:]
with open(os.path.join(D, "calls.jsonl"), "a") as f:
    f.write(json.dumps(a) + "\n")
w = world()
if w.get("mac_app") and not {"TAILSCALE_BE_CLI", "SHLVL", "TERM", "TERM_PROGRAM", "PS1"} & set(os.environ):
    sys.stderr.write("The Tailscale GUI failed to start\n")
    sys.exit(1)
if a == ["status", "--json"]:
    time.sleep(w.get("slow_status", 0))
    sys.stdout.write(w["status"] if isinstance(w["status"], str) else json.dumps(w["status"]))
    sys.exit(w.get("status_exit", 0))
if a == ["serve", "status", "--json"]:
    if w.get("hide"):
        put({**w, "hide": w["hide"] - 1})
        w["serve"] = {}
    print(json.dumps(w["serve"]))
    sys.exit(w.get("serve_status_exit", 0))
if len(a) == 3 and a[0] == "serve" and a[1].startswith("--https=") and a[2].startswith("http://127.0.0.1:"):
    if w.get("serve_exit") is not None:
        sys.stderr.write(w.get("serve_says", ""))
        sys.exit(w["serve_exit"])
    key = w["status"]["Self"]["DNSName"].rstrip(".") + ":" + a[1][8:]
    sid = "sess%%d" %% os.getpid()
    def section(w):
        return w["serve"] if w.get("flat") else w["serve"].setdefault("Foreground", {}).setdefault(sid, {})
    if not w.get("no_mapping"):
        s = section(w)
        s.setdefault("TCP", {})[a[1][8:]] = {"HTTPS": True}
        s.setdefault("Web", {})[key] = {"Handlers": {"/": {"Proxy": a[2]}}}
        put(w)
    def bye(*_):
        time.sleep(world().get("slow_bye", 0))
        w = world()
        if w.get("flat"):
            w["serve"].get("TCP", {}).pop(a[1][8:], None)
            w["serve"].get("Web", {}).pop(key, None)
        else:
            w["serve"].get("Foreground", {}).pop(sid, None)
        put(w)
        sys.exit(0)
    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)
    print(w.get("serve_says") or "Available within your tailnet:\nhttps://" + key
          + "/\nPress Ctrl+C to exit.", flush=True)
    while True:
        time.sleep(0.1)
sys.stderr.write("fake tailscale: unexpected " + repr(a) + "\n")
sys.exit(64)
'''
FAKE_CAFFEINATE = ("#!" + sys.executable + "\nimport json, os, sys, time\n"
                   "open(%r, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                   "while True:  # like -w: until the watched pid is gone\n"
                   "    os.kill(int(sys.argv[-1]), 0)\n    time.sleep(0.2)\n")


def status_json(**self_fields):
    return {"BackendState": "Running",
            "Self": {"ID": "n1", "DNSName": NAME + ".", "UserID": 111, "Online": True, **self_fields},
            "User": {"111": {"ID": 111, "LoginName": LOGIN}, "222": {"ID": 222, "LoginName": "eve@example.com"}},
            "CertDomains": [NAME]}


class FakeTailscale:
    """A temp dir with the fake `tailscale` and `caffeinate` and the world they answer from."""

    def setup_fake(self):
        self.ts = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.ts, ignore_errors=True)
        self.bin = self.ts / "bin"
        self.bin.mkdir()
        for name, text in (("tailscale", FAKE_TS % str(self.ts)),
                           ("caffeinate", FAKE_CAFFEINATE % str(self.ts / "caffeinate.jsonl"))):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.cli = str(self.bin / "tailscale")
        self.world(status=status_json(), serve={})

    def clean_env(self, home):
        """For child processes: nothing of the real Slack / Hermes setup, only the fake CLI."""
        env = {k: v for k, v in os.environ.items() if not k.startswith(("SLACK_", "HERMES_"))}
        env.update(HERMES_HOME=str(home), HERMES_DOTENV=str(home / ".env"),
                   HERMES_BIN=str(self.ts / "no-hermes"), SLACK_DASHBOARD_RETENTION_DAYS="0",
                   SLACK_DASHBOARD_TAILSCALE_BIN=self.cli, PATH=f"{self.bin}:/usr/bin:/bin")
        return env

    def world(self, **change):
        path = self.ts / "world.json"
        w = {**(json.loads(path.read_text()) if path.exists() else {}), **change}
        tmp = self.ts / "world.test"
        tmp.write_text(json.dumps(w))
        os.replace(tmp, path)
        return w

    def ts_calls(self):
        path = self.ts / "calls.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []

    def never_reset_or_funnel(self):
        for call in self.ts_calls():
            self.assertNotIn("reset", call)
            self.assertNotIn("funnel", call)
            self.assertNotIn("--bg", call)
            self.assertTrue(call in (["status", "--json"], ["serve", "status", "--json"])
                            or len(call) == 3 and call[0] == "serve" and call[1].startswith("--https=")
                            and call[2].startswith("http://127.0.0.1:"), call)


class PreflightTest(FakeTailscale, unittest.TestCase):
    def setUp(self):
        self.setup_fake()
        self.addCleanup(self.never_reset_or_funnel)
        env = mock.patch.dict(os.environ, {"HERMES_HOME": str(self.ts / "home"),
                                           "HERMES_DOTENV": str(self.ts / "home" / ".env")})
        env.start()
        self.addCleanup(env.stop)
        for k in list(os.environ):
            if k.startswith("SLACK_"):
                os.environ.pop(k)

    def refused(self, *words, **change):
        self.world(**change)
        with self.assertRaises(remote.Refuse) as e:
            remote.preflight(self.cli)
        for word in words:
            self.assertIn(word, str(e.exception))
        self.assertIn("run this again", str(e.exception))

    def test_ok(self):
        self.assertEqual(remote.preflight(self.cli), (NAME, LOGIN, []))
        self.assertEqual(self.ts_calls(), [["status", "--json"]])

    def test_cli_lookup(self):
        with mock.patch.object(remote.shutil, "which", return_value=None), \
                mock.patch.object(remote, "APP_CLI", str(self.ts / "nope")):
            with self.assertRaises(remote.Refuse) as e:
                remote.find_cli()
            self.assertIn("not installed", str(e.exception))
            self.assertIn("https://tailscale.com/download", str(e.exception))
            with mock.patch.object(remote, "APP_CLI", self.cli):
                self.assertEqual(remote.find_cli(), self.cli)  # 3. the Mac app
        with mock.patch.object(remote.shutil, "which", return_value="/on/path/tailscale"), \
                mock.patch.object(remote, "APP_CLI", self.cli):
            self.assertEqual(remote.find_cli(), "/on/path/tailscale")  # 2. PATH
            os.environ["SLACK_DASHBOARD_TAILSCALE_BIN"] = self.cli
            self.assertEqual(remote.find_cli(), self.cli)  # 1. the setting
            os.environ["SLACK_DASHBOARD_TAILSCALE_BIN"] = str(self.ts / "nope")
            with self.assertRaises(remote.Refuse) as e:  # a wrong setting never falls back
                remote.find_cli()
            self.assertIn("SLACK_DASHBOARD_TAILSCALE_BIN", str(e.exception))

    def test_settings_come_from_dotenv_too(self):
        (self.ts / "home").mkdir()
        (self.ts / "home" / ".env").write_text(
            "SLACK_DASHBOARD_REMOTE_PORT=8443\nSLACK_DASHBOARD_REMOTE_USERS=ann@example.com, bob@example.com\n"
            "SLACK_DASHBOARD_REMOTE_ACTIONS=1\nSLACK_DASHBOARD_REMOTE_HOURS=2.5\n")
        self.assertEqual(remote.settings(), {"port": 8443, "users": ["ann@example.com", "bob@example.com"],
                                             "actions": True, "hours": 2.5})
        os.environ["SLACK_DASHBOARD_REMOTE_ACTIONS"] = "true"  # only exactly 1 turns actions on
        self.assertFalse(remote.settings()["actions"])

    def test_bad_settings_refuse(self):
        for name, bad in (("SLACK_DASHBOARD_REMOTE_USERS", "*@example.com"),
                          ("SLACK_DASHBOARD_REMOTE_USERS", "ann@example.com,*"),
                          ("SLACK_DASHBOARD_REMOTE_USERS", "ann"),
                          ("SLACK_DASHBOARD_REMOTE_PORT", "https"), ("SLACK_DASHBOARD_REMOTE_PORT", "0"),
                          ("SLACK_DASHBOARD_REMOTE_HOURS", "soon"), ("SLACK_DASHBOARD_REMOTE_HOURS", "-1"),
                          ("SLACK_DASHBOARD_REMOTE_HOURS", "nan"), ("SLACK_DASHBOARD_REMOTE_HOURS", "inf")):
            with self.subTest(name=name, bad=bad), mock.patch.dict(os.environ, {name: bad}):
                with self.assertRaises(remote.Refuse) as e:
                    remote.settings()
                self.assertIn(name, str(e.exception))

    def test_stopped(self):
        self.refused("Tailscale is stopped", "switch it on", status={**status_json(), "BackendState": "Stopped"})

    def test_signed_out(self):
        self.refused("signed out", "sign in", status={**status_json(), "BackendState": "NeedsLogin"})

    def test_not_ready_or_no_answer(self):
        self.refused("not connected yet", status={**status_json(), "BackendState": "Starting"})
        self.refused("did not answer", status="not json", status_exit=1)
        self.refused("did not answer", status=[])

    def test_tagged_node(self):
        self.refused("tagged", "admin console", status=status_json(Tags=["tag:server"]))

    def test_no_dns_name(self):
        self.refused("no Tailscale DNS name", "MagicDNS", status=status_json(DNSName=""))
        self.refused("no Tailscale DNS name", status=status_json(DNSName="bad name/x."))

    def test_https_certificates_off(self):
        for certs in (None, [], ["other.tail1234.ts.net"]):
            self.refused("HTTPS certificates are off", "admin console",
                         status={**status_json(), "CertDomains": certs})

    def test_login_unknown(self):
        self.refused("who is signed in", status=status_json(UserID=999))
        self.refused("who is signed in", status={**status_json(), "User": None})

    def test_serve_config_checks(self):
        key = NAME + ":443"
        ours = {"Web": {key: {"Handlers": {"/": {"Proxy": "http://127.0.0.1:5000"}}}}, "TCP": {"443": {"HTTPS": True}}}
        for conf in (ours, {"Foreground": {"s1": ours}}):
            self.assertTrue(remote.mapped(conf, NAME, 443, 5000))
            self.assertFalse(remote.mapped(conf, NAME, 443, 5001))
            self.assertFalse(remote.mapped(conf, NAME, 8443, 5000))
            self.assertTrue(remote.port_taken(conf, 443))
            self.assertFalse(remote.port_taken(conf, 8443))
            self.assertFalse(remote.funnel_on(conf, 443))
        for conf in ({"AllowFunnel": {key: True}}, {"Foreground": {"s1": {"AllowFunnel": {key: True}}}},
                     {"AllowFunnel": {"other.ts.net:443": True}}):
            self.assertTrue(remote.funnel_on(conf, 443), conf)
            self.assertFalse(remote.funnel_on(conf, 8443), conf)
        self.assertFalse(remote.funnel_on({"AllowFunnel": {key: False}}, 443))
        self.assertFalse(remote.mapped({"Web": {key: None}, "Foreground": [1]}, NAME, 443, 5000))
        self.world(serve="x")
        with self.assertRaises(remote.CheckFailed):
            remote.serve_config(self.cli)
        self.world(serve={}, serve_status_exit=1)
        with self.assertRaises(remote.CheckFailed):
            remote.serve_config(self.cli)
        self.world(serve=None, serve_status_exit=0)  # `null`: nothing served
        self.assertEqual(remote.serve_config(self.cli), {})


# The gate as its own process, with the slow constants shortened; argv after -c is main()'s. Once
# the "slept" file exists the wall clock is 8 hours further and time.monotonic() is not: what a
# process sees after its Mac slept that long.
RUNNER = ("import importlib.util, os, sys, time\n"
          "real = time.time\n"
          "time.time = lambda: real() + 8 * 3600 * os.path.exists(%r)\n"
          "s = importlib.util.spec_from_file_location('gate', %r)\n"
          "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
          "m.CHECK_EVERY, m.MAP_WAIT = %r, %r\n"
          "m.OTHER_PORTS = %r or m.OTHER_PORTS\n"
          "sys.exit(m.main(sys.argv[1:]))\n")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def listener(test, address, port=0):
    """Another program that listens there until the test ends; returns its port."""
    s = socket.create_server((address, port), family=socket.AF_INET6 if ":" in address else socket.AF_INET)
    test.addCleanup(s.close)
    return s.getsockname()[1]


class LifecycleTest(FakeTailscale, unittest.TestCase):
    def setUp(self):
        self.setup_fake()
        self.addCleanup(self.never_reset_or_funnel)
        self.home = self.ts / "home"
        self.state = self.home / "scripts" / ".slack-dashboard-remote.json"
        self.log = self.home / "logs" / "slack-dashboard-remote.log"
        self.env = self.clean_env(self.home)

    def gate(self, check_every=60, map_wait=5, other_ports=None, **env):
        code = RUNNER % (str(self.ts / "slept"), str(SCRIPT), check_every, map_wait, other_ports)
        p = subprocess.Popen([sys.executable, "-c", code,
                              "--upstream-port", str(free_port())], env={**self.env, **env},
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(), p.stdout.close(), p.stderr.close()))
        return p

    def up(self, p):
        """Wait until the gate says it shares (a url in its state file); returns the state."""
        for _ in range(200):
            if self.state.exists():
                try:
                    st = json.loads(self.state.read_text())
                    if "url" in st:
                        return st
                except ValueError:
                    pass
            if p.poll() is not None:
                self.fail(f"gate exited with {p.returncode}: {p.stderr.read()}")
            time.sleep(0.05)
        self.fail("gate did not start")

    def ended(self, p, code, reason):
        self.assertEqual(p.wait(15), code, p.stderr.read())
        self.assertFalse(self.state.exists())
        last = self.log.read_text().splitlines()[-1]
        self.assertTrue(last.endswith("stop reason=" + reason), last)

    def serving(self):
        w = json.loads((self.ts / "world.json").read_text())
        return [k for s in remote._sections(w["serve"]) for k, v in s.get("Web", {}).items()
                if v["Handlers"]["/"]["Proxy"].startswith("http://127.0.0.1:")
                and v != OTHER["Web"].get(k)]

    def test_start_serve_and_sigterm(self):
        p = self.gate()
        st = self.up(p)
        self.assertEqual((st["pid"], st["url"], st["mode"], st["https_port"]), (p.pid, ORIGIN, "view", 443))
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o600)
        serve = [c for c in self.ts_calls() if c[0] == "serve" and c[1] != "status"]
        self.assertEqual(serve, [["serve", "--https=443", f"http://127.0.0.1:{st['gate_port']}"]])
        self.assertEqual(self.serving(), [NAME + ":443"])
        # the gate answers on its own loopback port, and only with the owner's headers
        c = http.client.HTTPConnection("127.0.0.1", st["gate_port"], timeout=5)
        c.request("GET", "/api/status", headers={"Host": NAME, "Tailscale-User-Login": LOGIN})
        self.assertEqual(c.getresponse().status, 502)  # no dashboard behind it in this test
        c.close()
        c = http.client.HTTPConnection("127.0.0.1", st["gate_port"], timeout=5)
        c.request("GET", "/api/status", headers={"Host": NAME, "Tailscale-User-Login": "eve@example.com"})
        self.assertEqual(c.getresponse().status, 403)
        c.close()
        for _ in range(40):  # caffeinate -s -w <gate pid>: no idle sleep while the gate runs
            if (self.ts / "caffeinate.jsonl").exists():
                break
            time.sleep(0.05)
        if sys.platform == "darwin":
            self.assertEqual(json.loads((self.ts / "caffeinate.jsonl").read_text()), ["-s", "-w", str(p.pid)])
        p.send_signal(signal.SIGTERM)
        self.ended(p, 0, "signal")
        self.assertEqual(self.serving(), [])  # the foreground child took its mapping down
        with self.assertRaises(OSError):
            os.kill(st["child_pid"], 0)
        log = self.log.read_text()
        self.assertIn(" start mode=view https_port=443", log)
        self.assertEqual(stat.S_IMODE(self.log.stat().st_mode), 0o600)
        for secret in (LOGIN, "example.com", NAME):
            self.assertNotIn(secret, log)
        self.assertNotIn(LOGIN, json.dumps(st))

    def test_mac_app_binary_works_without_a_shell(self):
        """launchd runs the Hermes gateway: no SHLVL or TERM tells the app binary to be the CLI."""
        self.world(mac_app=True)
        for k in ("TAILSCALE_BE_CLI", "SHLVL", "TERM", "TERM_PROGRAM", "PS1"):
            self.env.pop(k, None)
        p = self.gate()
        self.up(p)
        self.assertEqual(self.serving(), [NAME + ":443"])
        p.send_signal(signal.SIGTERM)
        self.ended(p, 0, "signal")

    def test_mapping_at_the_top_level_and_full_mode(self):
        self.world(flat=True)
        p = self.gate(SLACK_DASHBOARD_REMOTE_ACTIONS="1", SLACK_DASHBOARD_REMOTE_PORT="8443")
        st = self.up(p)
        self.assertEqual((st["url"], st["mode"]), (ORIGIN + ":8443", "full"))
        self.assertEqual(self.serving(), [NAME + ":8443"])
        p.send_signal(signal.SIGINT)
        self.ended(p, 0, "signal")

    def test_tailscale_child_exit_stops_the_gate(self):
        p = self.gate()
        st = self.up(p)
        os.kill(st["child_pid"], signal.SIGKILL)
        self.ended(p, 1, "serve-exited")

    def test_funnel_on_at_start_refused(self):
        for conf in ({"AllowFunnel": {NAME + ":443": True}},
                     {"Foreground": {"x": {"AllowFunnel": {NAME + ":443": True}}}}):
            self.world(serve=conf)
            p = self.gate()
            self.assertEqual(p.wait(15), 1)
            err = p.stderr.read()
            self.assertIn("Funnel", err)
            self.assertIn("public internet", err)
            self.assertEqual(self.world()["serve"], conf)
        self.assertEqual({tuple(c) for c in self.ts_calls()}, {("status", "--json"), ("serve", "status", "--json")})
        self.assertFalse(self.state.exists())

    def test_funnel_turned_on_later_stops_the_gate(self):
        p = self.gate(check_every=0.2)
        self.up(p)
        w = self.world()
        w["serve"]["AllowFunnel"] = {NAME + ":443": True}
        self.world(serve=w["serve"])
        self.ended(p, 1, "funnel")
        self.assertEqual(self.serving(), [])

    def test_funnel_seen_while_starting_is_refused(self):
        """Funnel for the port appears between the preflight and our mapping: no success."""
        self.world(no_mapping=True)
        p = self.gate(map_wait=10)
        for _ in range(100):
            if any(c[0] == "serve" and c[1] != "status" for c in self.ts_calls()):
                break
            time.sleep(0.05)
        self.world(serve={"AllowFunnel": {NAME + ":443": True}})
        self.assertEqual(p.wait(15), 1)
        self.assertIn("Funnel", p.stderr.read())
        self.assertFalse(self.state.exists())

    def test_serve_check_failing_three_times_stops_the_gate(self):
        p = self.gate(check_every=0.2)
        self.up(p)
        self.world(serve_status_exit=1)
        self.ended(p, 1, "check-failed")
        self.world(serve_status_exit=0)
        self.assertEqual(self.serving(), [])

    def test_mapping_gone_three_times_stops_the_gate(self):
        p = self.gate(check_every=0.2)
        st = self.up(p)
        self.world(serve={})  # dropped by Tailscale; the CLI process itself runs on
        self.ended(p, 1, "mapping-gone")
        with self.assertRaises(OSError):
            os.kill(st["child_pid"], 0)

    def test_mapping_gone_twice_is_no_reason_to_stop(self):
        p = self.gate(check_every=0.2)
        self.up(p)
        for _ in range(2):
            self.world(hide=2)
            seen = len(self.ts_calls())
            for _ in range(200):  # both empty answers, then at least one with the mapping
                if len(self.ts_calls()) >= seen + 4:
                    break
                time.sleep(0.05)
            self.assertEqual(self.world()["hide"], 0)
            self.assertIsNone(p.poll())
        p.send_signal(signal.SIGTERM)
        self.ended(p, 0, "signal")

    def test_existing_serve_config_left_untouched(self):
        # something else on our port: refused, nothing changed
        self.world(serve=OTHER)
        p = self.gate()
        self.assertEqual(p.wait(15), 1)
        err = p.stderr.read()
        self.assertIn("already serves something on HTTPS port 443", err)
        self.assertIn("SLACK_DASHBOARD_REMOTE_PORT", err)
        self.assertEqual(self.world()["serve"], OTHER)
        self.assertFalse(any(c[0] == "serve" and c[1] != "status" for c in self.ts_calls()))
        # another port is free: the other config is there while we run and after we stop
        p = self.gate(SLACK_DASHBOARD_REMOTE_PORT="8443")
        self.up(p)
        self.assertEqual(self.serving(), [NAME + ":8443"])
        self.assertEqual({k: v for k, v in self.world()["serve"].items() if k != "Foreground"}, OTHER)
        p.send_signal(signal.SIGTERM)
        self.ended(p, 0, "signal")
        self.assertEqual({k: v for k, v in self.world()["serve"].items() if v}, OTHER)

    # The node's "Tailscale addresses" are 127.0.0.1 and ::1 here: real sockets, no real tailnet.

    def refused_port(self, port, other_ports):
        p = self.gate(other_ports=other_ports, SLACK_DASHBOARD_REMOTE_PORT=str(port))
        self.assertEqual(p.wait(15), 1)
        self.assertFalse(any(c[0] == "serve" and c[1] != "status" for c in self.ts_calls()))
        self.assertFalse(self.state.exists())
        return p.stderr.read()

    def test_port_held_by_another_program_is_refused(self):
        self.world(status=status_json(TailscaleIPs=["127.0.0.1", "::1"]))
        free = free_port()
        for address in ("0.0.0.0", "::1"):  # every IPv4 address; only the node's IPv6 one
            with self.subTest(address=address):
                port = listener(self, address)
                err = self.refused_port(port, (free,))
                self.assertIn(f"nother program on this Mac already uses port {port}", err)
                self.assertIn(f"lsof -nP -iTCP:{port} -sTCP:LISTEN", err)
                self.assertIn(f"SLACK_DASHBOARD_REMOTE_PORT to a free port, for example {free},", err)

    def test_suggested_port_is_one_that_works(self):
        self.world(status=status_json(TailscaleIPs=["127.0.0.1"]))
        held, held_too, served, free = (listener(self, "127.0.0.1"), listener(self, "127.0.0.1"),
                                        free_port(), free_port())
        self.world(serve={"TCP": {str(served): {"HTTPS": True}}})
        for port in (held, served):  # another program has it; Tailscale serves something on it
            with self.subTest(port=port):
                self.assertIn(f"for example {free},", self.refused_port(port, (held_too, served, free)))
                err = self.refused_port(port, (held_too, served))
                self.assertIn("SLACK_DASHBOARD_REMOTE_PORT to a free port, then", err)
                self.assertNotIn("for example", err)
        self.world(serve={"AllowFunnel": {f"{NAME}:{served}": True}})
        self.assertIn(f"for example {free},", self.refused_port(served, (held_too, served, free)))

    def test_loopback_only_listener_is_no_conflict(self):
        self.world(status=status_json(TailscaleIPs=["::1"]))
        p = self.gate(SLACK_DASHBOARD_REMOTE_PORT=str(listener(self, "127.0.0.1")))
        self.up(p)
        p.send_signal(signal.SIGTERM)
        self.ended(p, 0, "signal")

    def test_missing_or_odd_tailscale_addresses_do_not_stop_a_start(self):
        for fields in ({}, {"TailscaleIPs": None}, {"TailscaleIPs": 7}, {"TailscaleIPs": {"a": 1}},
                       {"TailscaleIPs": [None, 5, [], "", "no address", "::1\0"]}):
            with self.subTest(fields=fields):
                self.world(status=status_json(**fields))
                p = self.gate()
                self.up(p)
                p.send_signal(signal.SIGTERM)
                self.ended(p, 0, "signal")

    def test_optional_expiry(self):
        p = self.gate(SLACK_DASHBOARD_REMOTE_HOURS="0.0003")  # about one second
        self.up(p)
        self.ended(p, 0, "expired")
        self.assertEqual(self.serving(), [])

    def test_hours_limit_counts_time_asleep(self):
        p = self.gate(SLACK_DASHBOARD_REMOTE_HOURS="8")
        self.up(p)
        (self.ts / "slept").touch()
        self.ended(p, 0, "expired")
        self.assertEqual(self.serving(), [])

    def test_first_use_link_is_shown_when_the_cli_waits(self):
        link = "https://login.tailscale.com/f/serve?node=n1"
        self.world(no_mapping=True, serve_says="Serve is not enabled on your tailnet.\n"
                                               f"To enable, visit:\n\n         {link}\n")
        p = self.gate(map_wait=1)
        self.assertEqual(p.wait(15), 1)
        err = p.stderr.read()
        self.assertIn("did not show the dashboard mapping", err)
        self.assertIn(link, err)
        self.assertIn("run this again", err)

    def test_login_is_kept_out_of_shown_child_output(self):
        for says in (LOGIN, LOGIN.upper(), "?user=me%40example.com",
                     LOGIN + " " + "x" * 580):  # only the end is shown: not half a login either
            for waits in (False, True):  # the CLI exits, or prints and waits
                with self.subTest(says=says[:30], waits=waits):
                    self.world(no_mapping=waits, serve_exit=None if waits else 1,
                               serve_says=f"Serve is not enabled ({says}) end\n")
                    p = self.gate(map_wait=1)
                    self.assertEqual(p.wait(15), 1)
                    err = p.stderr.read()
                    self.assertIn(") end", err)
                    self.assertNotIn("ample.com", err.lower())

    def test_serve_that_fails_at_once(self):
        self.world(serve_exit=1, serve_says=f"Serve is not enabled on your tailnet ({LOGIN}).\n")
        p = self.gate()
        self.assertEqual(p.wait(15), 1)
        err = p.stderr.read()
        self.assertIn("Serve is not enabled on your tailnet", err)
        self.assertNotIn(LOGIN, err)
        self.assertFalse(self.state.exists())
        self.assertTrue(self.log.read_text().splitlines()[-1].endswith("stop reason=serve-exited"))

    def test_mapping_that_never_shows_is_not_success(self):
        self.world(no_mapping=True)
        p = self.gate(map_wait=0.5)
        self.assertEqual(p.wait(15), 1)
        self.assertIn("did not show the dashboard mapping", p.stderr.read())
        self.assertFalse(self.state.exists())
        child = [c for c in self.ts_calls() if c[0] == "serve" and c[1] != "status"]
        self.assertEqual(len(child), 1)

    def test_gate_killed_while_starting_leaves_a_findable_child(self):
        """The child's pid is on file before the mapping shows: `remote stop` can still end it."""
        self.world(no_mapping=True)
        p = self.gate(map_wait=30)
        for _ in range(200):
            try:
                st = json.loads(self.state.read_text())
                break
            except (OSError, ValueError):
                time.sleep(0.05)
        self.assertNotIn("url", st)  # not sharing yet
        p.kill()
        p.wait()
        os.kill(st["child_pid"], 0)  # the tailscale child outlived the gate
        ctl = SCRIPT.with_name("dashboard_ctl.py")
        r = subprocess.run([sys.executable, str(ctl), "remote", "status"], env=self.env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 3)
        self.assertIn("left behind", r.stdout)
        r = subprocess.run([sys.executable, str(ctl), "remote", "stop"], env=self.env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.stdout.strip(), "remote access stopped")
        for _ in range(50):
            try:
                os.kill(st["child_pid"], 0)
            except OSError:
                break
            time.sleep(0.1)
        else:
            self.fail("the tailscale child is still running")
        self.assertFalse(self.state.exists())

    def test_preflight_refusals_start_nothing(self):
        for change, word in (({"status": {**status_json(), "BackendState": "Stopped"}}, "stopped"),
                             ({"status": status_json(Tags=["tag:x"])}, "tagged"),
                             ({"status": status_json(), "serve": {}, "serve_status_exit": 1}, "serve config")):
            self.world(**change)
            p = self.gate()
            self.assertEqual(p.wait(15), 1)
            self.assertIn(word, p.stderr.read())
        p = self.gate(SLACK_DASHBOARD_TAILSCALE_BIN=str(self.ts / "nope"))
        self.assertEqual(p.wait(15), 1)
        self.assertIn("SLACK_DASHBOARD_TAILSCALE_BIN", p.stderr.read())
        self.assertFalse(any(c[0] == "serve" and c[1] != "status" for c in self.ts_calls()))
        self.assertFalse(self.state.exists())


OTHER = {"TCP": {"443": {"HTTPS": True}},
         "Web": {NAME + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}


if __name__ == "__main__":
    unittest.main()
