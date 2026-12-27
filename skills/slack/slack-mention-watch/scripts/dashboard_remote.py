#!/usr/bin/env python3
"""Remote gate for the slack-mention-watch dashboard: phone access over Tailscale Serve.

    phone (Tailscale app) -> WireGuard -> tailscale serve (HTTPS, *.ts.net)
        -> this gate (127.0.0.1, own port) -> dashboard.py (127.0.0.1:8090, unchanged)

The dashboard trusts anything with a loopback Host, so remote traffic never reaches it directly.
The gate refuses every request that does not carry this Mac's own ts.net Host and the owner's
Tailscale login, refuses anything that came through Funnel (public), and forwards only a fixed
list of routes. It runs `tailscale serve` in the foreground as a child, so sharing ends with the
gate. It never runs `serve reset` or `funnel` and never changes serve config it did not create.

    dashboard_remote.py [--upstream-port 8090]      (normally started by dashboard_ctl.py remote start)

Settings (process env, then ~/.hermes/.env; none is required):
    SLACK_DASHBOARD_TAILSCALE_BIN    path of the tailscale CLI
    SLACK_DASHBOARD_REMOTE_PORT      HTTPS port of the share (default 443)
    SLACK_DASHBOARD_REMOTE_USERS     more allowed logins, comma separated, exact, no wildcards
    SLACK_DASHBOARD_REMOTE_ACTIONS   1 = also allow follow-ups and pause / resume (default off)
    SLACK_DASHBOARD_REMOTE_HOURS     stop by itself after this many hours (default: never)
"""
import argparse
import http.client
import ipaddress
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from dashboard import cfg, home  # noqa: E402  same settings lookup as the dashboard

APP_CLI = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
ICONS = frozenset({"/apple-touch-icon.png", "/favicon.ico"})
GET = ICONS | {"/", "/api/status", "/api/replies", "/api/mentions", "/api/activity",
               "/api/reviews", "/api/followups"}
POST = frozenset({"/api/triage", "/api/live", "/api/waiting"})
ACTIONS = frozenset({"/api/followup", "/api/control"})  # start agents, pause cron: off by default
BODY_MAX = 64 * 1024
CLIENT_TIMEOUT, UPSTREAM_TIMEOUT = 30, 130  # seconds; a live fetch may take 120 s
CLI_TIMEOUT, MAP_WAIT = 4, 6  # seconds: one tailscale call; for our mapping to show in the config
PORT_WAIT = 0.3  # seconds for one connect to an address of this Mac: it answers at once or not at all
OTHER_PORTS = (8443, 10443)  # suggested, in this order, when the HTTPS port is not free
CHECK_EVERY, CHECK_FAILS = 60, 3  # serve config recheck: seconds between; bad ones in a row that stop us
LOG_PER_MINUTE = 20  # refused requests written to the audit log per minute
TOKEN = re.compile(r"[A-Za-z0-9_-]{1,128}")
DNS = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?")
ACTIONS_OFF = ("Follow-ups and pause / resume are off for remote access. Use the dashboard on "
               "the Mac, or set SLACK_DASHBOARD_REMOTE_ACTIONS=1 and start remote access again.")
UPSTREAM_DOWN = ("The dashboard on the Mac is not answering. "
                 "Start it there with: dashboard_ctl.py start")


class Refuse(Exception):
    """Remote access cannot start; the message is the next step for the user."""


class CheckFailed(Exception):
    """The serve config could not be read."""


def state_path():
    return home() / "scripts" / ".slack-dashboard-remote.json"


def log_path():
    return home() / "logs" / "slack-dashboard-remote.log"


# --- audit log ---------------------------------------------------------------------------------

class Audit:
    """Append-only log, mode 600. Only fixed words, known route paths and numbers are written:
    never request text, CSRF tokens or login names.
    ponytail: never rotated; the rate limit caps it near 2 MB a day under constant probing."""

    def __init__(self, path):
        self.path, self.lock = str(path), threading.Lock()
        self.minute, self.count, self.dropped = 0, 0, 0

    def write(self, event, **fields):
        line = " ".join([time.strftime("%Y-%m-%dT%H:%M:%S%z"), event,
                         *(f"{k}={v}" for k, v in fields.items())])
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, (line + "\n").encode())
        finally:
            os.close(fd)

    def refused(self, reason, path):
        with self.lock:
            minute = int(time.time() // 60)
            if minute != self.minute:
                if self.dropped:
                    self.write("refused-not-logged", count=self.dropped)
                self.minute, self.count, self.dropped = minute, 0, 0
            self.count += 1
            if self.count > LOG_PER_MINUTE:
                self.dropped += 1
                return
            # an unlisted path is caller-chosen text: it is not written
            known = path in GET or path in POST or path in ACTIONS
            self.write("refused", reason=reason, path=path if known else "(unlisted)")


# --- the gate ----------------------------------------------------------------------------------

class Gate(BaseHTTPRequestHandler):
    server_version, sys_version = "slack-mention-remote", ""
    timeout = CLIENT_TIMEOUT  # socket timeout of one client connection

    def log_message(self, *args):
        pass

    def __getattr__(self, name):  # every method, known or not, goes through the same checks
        if name.startswith("do_"):
            return self._handle
        raise AttributeError(name)

    def send_error(self, code, message=None, explain=None):  # the parser's own refusals
        self.close_connection = True
        self._send(code, {"error": "bad request"})

    def _send(self, code, body, ctype="application/json", extra=()):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        for k, v in (("Content-Type", ctype), ("Content-Length", str(len(data))),
                     ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                     ("Referrer-Policy", "no-referrer"), *extra):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _target(self):
        """The request target as sent. Not self.path: http.server rewrites a leading `//`."""
        words = self.requestline.split()
        return words[1] if len(words) > 1 else ""

    def _refuse(self, code, reason, message, extra=()):
        self.server.audit.refused(reason, self._target().partition("?")[0])
        self._send(code, {"error": message}, extra=extra)

    def _handle(self):
        g, h = self.server, self.headers
        # 1. who is asking, in this order; nothing else is looked at before these pass
        if h.get_all("Host") != [g.host]:
            return self._refuse(403, "host", "forbidden")
        if h.get_all("Tailscale-Funnel-Request"):
            return self._refuse(403, "funnel", "forbidden")
        logins = h.get_all("Tailscale-User-Login") or []
        if len(logins) != 1 or logins[0] not in g.logins:
            return self._refuse(403, "identity", "forbidden")
        # 2. framing: one plain Content-Length or none
        lengths = h.get_all("Content-Length") or []
        if h.get_all("Transfer-Encoding") or len(lengths) > 1 or (
                lengths and not re.fullmatch(r"[0-9]{1,9}", lengths[0])):
            return self._refuse(400, "framing", "bad request")
        n = int(lengths[0]) if lengths else 0
        # 3. default deny routing on the raw path: no decoding, no dot segments
        target = self._target()
        path, _, query = target.partition("?")
        if path not in GET and path not in POST and path not in ACTIONS:
            return self._refuse(404, "not-found", "not found")
        # a page of another site may link to our page, not call the api; only browsers send this.
        # Icons are exempt: Safari fetches them itself, outside the page, for bookmarks and the home
        # screen, so the value is not ours to rely on. They are fixed files: no data, no process.
        if path != "/" and path not in ICONS and any(v not in ("same-origin", "none")
                                                     for v in h.get_all("Sec-Fetch-Site") or ()):
            return self._refuse(403, "cross-site", "forbidden")
        if any(not "!" <= c <= "~" for c in query):
            return self._refuse(400, "framing", "bad request")
        want = "GET" if path in GET else "POST"
        if self.command != want:
            return self._refuse(405, "method", "method not allowed", (("Allow", want),))
        body = b""
        if want == "POST":
            if h.get_all("Origin") != [g.origin]:
                return self._refuse(403, "origin", "forbidden")
            if path in ACTIONS and not g.actions:
                return self._refuse(403, "actions-off", ACTIONS_OFF)
            if n > BODY_MAX:
                return self._refuse(413, "too-large", "request too large")
            body = self.rfile.read(n)
            if len(body) != n:
                return self._refuse(400, "framing", "bad request")
        # 4. forward: request headers from scratch, response headers by allowlist
        up = http.client.HTTPConnection("127.0.0.1", g.upstream, timeout=UPSTREAM_TIMEOUT)
        try:
            up.putrequest(want, target, skip_host=True, skip_accept_encoding=True)
            up.putheader("Host", f"127.0.0.1:{g.upstream}")
            up.putheader("X-Dashboard-Remote", "full" if g.actions else "view")
            if want == "POST":
                up.putheader("Content-Type", "application/json")
                up.putheader("Content-Length", str(n))
                tokens = h.get_all("X-CSRF-Token") or []
                if len(tokens) == 1 and TOKEN.fullmatch(tokens[0]):
                    up.putheader("X-CSRF-Token", tokens[0])  # checked by the dashboard
            up.endheaders(body)
            r = up.getresponse()
            data = r.read()
        except (OSError, http.client.HTTPException):
            return self._refuse(502, "upstream-down", UPSTREAM_DOWN)
        finally:
            up.close()
        csp = r.getheader("Content-Security-Policy")
        self._send(r.status, data, r.getheader("Content-Type") or "application/octet-stream",
                   (("Content-Security-Policy", csp),) if csp else ())


class GateServer(ThreadingHTTPServer):
    request_queue_size = 256  # the default of 5 turns a burst of requests into 502s

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], OSError):  # a client that went away is no news
            super().handle_error(request, client_address)


def make_gate(dns, logins, upstream, https_port=443, actions=False, audit=None):
    """The gate on 127.0.0.1, port 0. dns: this Mac's ts.net name; logins: who may use it."""
    srv = GateServer(("127.0.0.1", 0), Gate)  # reached only through tailscale serve
    srv.daemon_threads = True
    srv.host = dns if https_port == 443 else f"{dns}:{https_port}"
    srv.origin = "https://" + srv.host
    srv.logins = frozenset(logins)
    srv.upstream, srv.actions = upstream, actions
    srv.audit = audit or Audit(log_path())
    return srv


# --- settings ----------------------------------------------------------------------------------

def settings():
    """{port, users, actions, hours} from the environment / .env; a bad value refuses to start."""
    port = cfg("SLACK_DASHBOARD_REMOTE_PORT") or "443"
    if not port.isdigit() or not 0 < int(port) < 65536:
        raise Refuse("SLACK_DASHBOARD_REMOTE_PORT must be a port number, for example 8443.")
    users = [u.strip() for u in (cfg("SLACK_DASHBOARD_REMOTE_USERS") or "").split(",") if u.strip()]
    if any(not re.fullmatch(r"[^\s*?@]+@[^\s*?@]+", u) for u in users):
        raise Refuse("SLACK_DASHBOARD_REMOTE_USERS must be exact logins like ann@example.com, "
                     "comma separated, no wildcards.")
    hours = cfg("SLACK_DASHBOARD_REMOTE_HOURS")
    if hours:
        try:
            hours = float(hours)
        except ValueError:
            hours = -1
        if not (math.isfinite(hours) and hours > 0):
            raise Refuse("SLACK_DASHBOARD_REMOTE_HOURS must be a number of hours above 0.")
    return {"port": int(port), "users": users, "hours": hours or None,
            "actions": cfg("SLACK_DASHBOARD_REMOTE_ACTIONS") == "1"}


# --- tailscale ---------------------------------------------------------------------------------

def find_cli():
    """SLACK_DASHBOARD_TAILSCALE_BIN (no fallback when set), `tailscale` on PATH, the Mac app."""
    named = cfg("SLACK_DASHBOARD_TAILSCALE_BIN")
    if named:
        named = os.path.expanduser(named)
        if not (os.path.isfile(named) and os.access(named, os.X_OK)):
            raise Refuse("SLACK_DASHBOARD_TAILSCALE_BIN does not name a program. "
                         "Fix or remove that setting, then run this again.")
        return named
    found = shutil.which("tailscale") or (APP_CLI if os.access(APP_CLI, os.X_OK) else None)
    if not found:
        raise Refuse("Tailscale is not installed on this Mac. Install it from "
                     "https://tailscale.com/download, sign in, then run this again.")
    return found


def _cli_env():
    """The binary inside Tailscale.app is the app, not the CLI, unless this is set or a shell
    started it; the Hermes gateway runs under launchd, without a shell."""
    return {**os.environ, "TAILSCALE_BE_CLI": "1"}


def _ts(cli, *args):
    return subprocess.run([cli, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=CLI_TIMEOUT, env=_cli_env())


def preflight(cli):
    """(this Mac's ts.net DNS name, its own login, its Tailscale addresses) from
    `tailscale status --json`, or Refuse. Unknown addresses are no reason to refuse."""
    again = " then run this again."
    try:
        st = json.loads(_ts(cli, "status", "--json").stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        st = None
    if not isinstance(st, dict):
        raise Refuse("Tailscale did not answer. Open the Tailscale app, wait until it says "
                     "Connected," + again)
    state = st.get("BackendState")
    if state == "NeedsLogin":
        raise Refuse("Tailscale is signed out. Open the Tailscale app and sign in," + again)
    if state == "Stopped":
        raise Refuse("Tailscale is stopped. Open the Tailscale app and switch it on "
                     "(or run: tailscale up)," + again)
    if state != "Running":
        raise Refuse("Tailscale is not connected yet. Open the Tailscale app, wait until it "
                     "says Connected," + again)
    me = st.get("Self") if isinstance(st.get("Self"), dict) else {}
    if me.get("Tags"):
        raise Refuse("This Mac is a tagged Tailscale device, so requests carry no user login. "
                     "Remove its tags in the Tailscale admin console (Machines)," + again)
    dns = str(me.get("DNSName") or "").rstrip(".").lower()
    if not DNS.fullmatch(dns):
        raise Refuse("This Mac has no Tailscale DNS name. Turn on MagicDNS in the Tailscale "
                     "admin console (DNS page)," + again)
    certs = st.get("CertDomains") if isinstance(st.get("CertDomains"), list) else []
    if dns not in [str(d).rstrip(".").lower() for d in certs]:
        raise Refuse("HTTPS certificates are off for this tailnet. Turn on HTTPS Certificates "
                     "in the Tailscale admin console (DNS page)," + again)
    users = st.get("User") if isinstance(st.get("User"), dict) else {}
    user = users.get(str(me.get("UserID")))
    login = user.get("LoginName") if isinstance(user, dict) else None
    if not isinstance(login, str) or "@" not in login:
        raise Refuse("Tailscale did not report who is signed in on this Mac. Sign in again in "
                     "the Tailscale app," + again)
    ips = me.get("TailscaleIPs")
    return dns, login, [ip for ip in (ips if isinstance(ips, list) else ()) if _is_ip(ip)]


def _is_ip(ip):
    try:
        return isinstance(ip, str) and bool(ipaddress.ip_address(ip))
    except ValueError:
        return False


def serve_config(cli):
    """`tailscale serve status --json` as a dict ({} when nothing is served), or CheckFailed."""
    try:
        r = _ts(cli, "serve", "status", "--json")
        conf = json.loads(r.stdout) if r.returncode == 0 else 0
    except (OSError, subprocess.SubprocessError, ValueError):
        conf = 0
    if conf is None:
        return {}
    if not isinstance(conf, dict):
        raise CheckFailed
    return conf


def _sections(conf):
    """The config and the per-session foreground configs inside it."""
    fg = conf.get("Foreground")
    return [conf, *(c for c in (fg.values() if isinstance(fg, dict) else ()) if isinstance(c, dict))]


def _map(section, name):
    return section.get(name) if isinstance(section.get(name), dict) else {}


def funnel_on(conf, port):
    """Funnel (public internet) is allowed for this HTTPS port, under any host name."""
    return any(on and str(k).endswith(f":{port}")
               for s in _sections(conf) for k, on in _map(s, "AllowFunnel").items())


def port_taken(conf, port):
    return any(str(port) in _map(s, "TCP") or any(str(k).endswith(f":{port}") for k in _map(s, "Web"))
               for s in _sections(conf))


def mapped(conf, dns, port, gate_port):
    """The config sends https://<dns>:<port>/ to our gate."""
    for s in _sections(conf):
        try:
            if _map(s, "Web")[f"{dns}:{port}"]["Handlers"]["/"]["Proxy"] == f"http://127.0.0.1:{gate_port}":
                return True
        except (KeyError, TypeError):
            pass
    return False


def port_held(ips, port):
    """A program listens on this port on one of the node's own addresses. `tailscale serve` starts
    all the same, but requests from this Mac then reach that program. A connect, not a bind: a
    port below 1024 needs rights to bind on one address. A listener on 127.0.0.1 is not seen."""
    for ip in ips:
        try:
            socket.create_connection((ip, port), timeout=PORT_WAIT).close()
            return True
        except OSError:
            pass
    return False


def _free_port(conf, ips):
    """The end of "set SLACK_DASHBOARD_REMOTE_PORT ...", with a port that would work now."""
    for p in OTHER_PORTS:
        if not (funnel_on(conf, p) or port_taken(conf, p) or port_held(ips, p)):
            return f"to a free port, for example {p}, then run this again."
    return "to a free port, then run this again."


def check_free(conf, port, ips):
    if funnel_on(conf, port):
        raise Refuse(f"Tailscale Funnel (public internet) is on for port {port}. Remote access "
                     f"will not share the dashboard there. Turn it off yourself "
                     f"(tailscale funnel --https={port} off), or set SLACK_DASHBOARD_REMOTE_PORT "
                     + _free_port(conf, ips))
    if port_taken(conf, port):
        raise Refuse(f"Tailscale already serves something on HTTPS port {port}; it is left as "
                     "it is. Set SLACK_DASHBOARD_REMOTE_PORT " + _free_port(conf, ips))
    if port_held(ips, port):
        raise Refuse(f"Another program on this Mac already uses port {port}, so the address would "
                     "not reliably open the dashboard. To see which program: "
                     f"lsof -nP -iTCP:{port} -sTCP:LISTEN\n"
                     "Set SLACK_DASHBOARD_REMOTE_PORT " + _free_port(conf, ips))


# --- lifetime ----------------------------------------------------------------------------------

def _write_state(d):
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        os.fchmod(fd, 0o600)
        json.dump(d, f)


def _drop_state():
    try:
        with open(state_path()) as f:
            ours = json.load(f).get("pid") == os.getpid()
    except (OSError, ValueError, AttributeError):
        ours = False
    if ours:
        os.remove(state_path())


def _stop(child):
    """End the child's process group: when `tailscale` is a wrapper script, the program it started
    is in there too and can outlive it. True when nothing of the group is left."""
    if not child:
        return True
    # a foreground `tailscale serve` takes its mapping down on SIGTERM
    for sig, seconds in ((signal.SIGTERM, 5), (signal.SIGKILL, 2)):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            child.poll()  # reaps it
            try:
                os.killpg(child.pid, sig)
            except ProcessLookupError:
                return True
            except PermissionError:
                pass  # not ours to signal; on macOS also: ended, not reaped yet
            sig = 0  # from now on only look
            time.sleep(0.05)
    return False


def _said(out, logins):
    """The end of what the tailscale child printed, for an error message, without login names."""
    fd = out.fileno()  # pread: the child may still be writing through the same file offset
    said = os.pread(fd, os.fstat(fd).st_size, 0).decode("utf-8", "replace")
    for login in logins:
        for form in (login, quote(login, safe="")):
            said = re.sub(re.escape(form), "<login>", said, flags=re.I)
    said = said.strip()[-600:]  # after the names are out: a cut could leave half of one
    return f" and said:\n{said}" if said else "."


def run(cli, dns, logins, conf, upstream):
    """Serve until a signal, the tailscale child's exit, Funnel, a lost mapping, or the optional
    expiry. Returns the exit code."""
    port, audit = conf["port"], Audit(log_path())
    gate = make_gate(dns, logins, upstream, port, conf["actions"], audit)
    gate_port = gate.server_address[1]
    threading.Thread(target=gate.serve_forever, daemon=True).start()
    stop, why = threading.Event(), []

    def on_signal(*_):
        why.append("signal")
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, on_signal)
    child = awake = None
    out = tempfile.TemporaryFile()  # the child's output: only shown when it fails, never kept
    try:
        child = subprocess.Popen([cli, "serve", f"--https={port}", f"http://127.0.0.1:{gate_port}"],
                                 stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                 env=_cli_env(), start_new_session=True)  # own group, for _stop
        # the child's pid first: `remote stop` can then find it even if we are killed right now
        state = {"pid": os.getpid(), "child_pid": child.pid, "https_port": port,
                 "gate_port": gate_port, "upstream_port": upstream}
        _write_state(state)
        deadline = time.monotonic() + MAP_WAIT
        while True:  # success only once the config shows our mapping and no Funnel
            if stop.wait(0.2):
                return 0
            if child.poll() is not None:
                why.append("serve-exited")
                raise Refuse("tailscale serve stopped at once" + _said(out, logins)
                             + "\nFix that, then run this again.")
            try:
                now = serve_config(cli)
            except CheckFailed:
                now = {}
            if funnel_on(now, port):
                why.append("funnel")
                raise Refuse(f"Tailscale Funnel (public internet) is on for port {port}; "
                             "remote access stays off.")
            if mapped(now, dns, port, gate_port):
                break
            if time.monotonic() > deadline:
                why.append("no-mapping")
                # on first use Tailscale prints a link to allow Serve and waits for it
                raise Refuse("tailscale serve did not show the dashboard mapping in time"
                             + _said(out, logins) + "\nIf there is a link, open it once; else check "
                             "`tailscale serve status`. Then run this again.")
        url = gate.origin
        mode = "full" if conf["actions"] else "view"
        _write_state({**state, "url": url, "mode": mode,  # a url in the file = sharing is on
                      "started": time.strftime("%Y-%m-%d %H:%M:%S")})
        audit.write("start", mode=mode, https_port=port, upstream_port=upstream,
                    hours=conf["hours"] or "none")
        print(f"remote access on: {url} ({mode})", flush=True)
        if sys.platform == "darwin" and shutil.which("caffeinate"):
            # no idle sleep on AC power while we run; a closed lid still sleeps
            awake = subprocess.Popen(["caffeinate", "-s", "-w", str(os.getpid())],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
        # the wall clock: time.monotonic() stands still while a Mac sleeps
        # ponytail: a clock set back by hand makes the limit that much longer
        ends = time.time() + conf["hours"] * 3600 if conf["hours"] else None
        check_at, fails = time.monotonic() + CHECK_EVERY, 0
        while not stop.wait(min(1, CHECK_EVERY)):
            if child.poll() is not None:
                why.append("serve-exited")
                return 1
            if ends and time.time() >= ends:
                why.append("expired")
                return 0
            if time.monotonic() >= check_at:
                check_at = time.monotonic() + CHECK_EVERY
                try:
                    now = serve_config(cli)
                    if funnel_on(now, port):
                        why.append("funnel")
                        return 1
                    bad = None if mapped(now, dns, port, gate_port) else "mapping-gone"
                except CheckFailed:
                    bad = "check-failed"
                fails = fails + 1 if bad else 0
                if fails >= CHECK_FAILS:
                    why.append(bad)
                    return 1
        return 0
    except Refuse as e:
        print(f"ERROR: {e}", file=sys.stderr, flush=True)
        return 1
    finally:
        if _stop(child):
            _drop_state()  # else it stays: `remote stop` needs it to find what is left
        _stop(awake)
        gate.shutdown()
        gate.server_close()
        audit.write("stop", reason=why[0] if why else "error")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Remote gate for the slack-mention dashboard "
                                             "(Tailscale Serve, tailnet only).")
    ap.add_argument("--upstream-port", type=int, default=8090, help="port of dashboard.py")
    a = ap.parse_args(argv)
    try:
        conf = settings()
        cli = find_cli()
        dns, login, ips = preflight(cli)
        try:
            check_free(serve_config(cli), conf["port"], ips)
        except CheckFailed:
            raise Refuse("Tailscale did not show its serve config (tailscale serve status "
                         "--json). Update Tailscale, then run this again.") from None
    except Refuse as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return run(cli, dns, [login, *conf["users"]], conf, a.upstream_port)


if __name__ == "__main__":
    sys.exit(main())
