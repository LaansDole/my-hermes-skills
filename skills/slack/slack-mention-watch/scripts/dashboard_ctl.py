#!/usr/bin/env python3
"""Start / stop / status for the slack-mention-watch dashboard as a detached background server.

Built for one-shot callers (a Hermes quick command, a Slack request, cron): `start` returns at
once, the server keeps running after the caller exits. Idempotent: a running dashboard is reused.

    dashboard_ctl.py start [--port 8090] [--open]
    dashboard_ctl.py status
    dashboard_ctl.py stop                    (also stops remote access)

Remote access from a phone over Tailscale Serve (tailnet only, see dashboard_remote.py):

    dashboard_ctl.py remote start [--port N]     (default: the running dashboard, else 8090)
    dashboard_ctl.py remote status
    dashboard_ctl.py remote stop
"""
import argparse
import fcntl
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
DASHBOARD = os.path.join(HERE, "dashboard.py")
REMOTE = os.path.join(HERE, "dashboard_remote.py")
HOME = os.path.expanduser(os.environ.get("HERMES_HOME", "~/.hermes"))
STATE = os.path.join(HOME, "scripts", ".slack-dashboard.json")
LOG = os.path.join(HOME, "logs", "slack-dashboard.log")
REMOTE_STATE = os.path.join(HOME, "scripts", ".slack-dashboard-remote.json")  # written by the gate
REMOTE_OUT = os.path.join(HOME, "logs", "slack-dashboard-remote.out")  # the gate's start-up words
# Seconds; a Hermes quick command is killed after 30. LOCK_WAIT: for another command to finish.
# REMOTE_WAIT: all of `remote start`, that wait included; ending a gate and a tailscale child that
# both hang takes up to 9 more.
LOCK_WAIT, REMOTE_WAIT = 10, 18


def listening(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def is_dashboard(port):
    """True if the server on this port answers like our dashboard."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as r:
            return b"Slack mention watch" in r.read(4096)
    except Exception:
        return False


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, TypeError):
        return False


def load(path=STATE):
    try:
        with open(path) as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save(d):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w") as f:
        json.dump(d, f)
    os.chmod(STATE, 0o600)


def start(port, open_browser, quiet=False):
    say = (lambda *a: None) if quiet else print
    url = f"http://127.0.0.1:{port}"
    if listening(port):
        if not is_dashboard(port):
            print(f"ERROR: port {port} is in use by something else; try --port {port + 1}")
            return 1
        say(f"slack-mention dashboard already running: {url}")
    else:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        log = open(LOG, "ab")
        p = subprocess.Popen([sys.executable, DASHBOARD, "--port", str(port)],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             start_new_session=True, close_fds=True)
        for _ in range(50):
            if listening(port):
                break
            if p.poll() is not None:
                print(f"ERROR: dashboard exited with {p.returncode}; see {LOG}")
                return 1
            time.sleep(0.1)
        else:
            print(f"ERROR: dashboard did not start listening on {port} in 5 s; see {LOG}")
            return 1
        save({"pid": p.pid, "port": port, "started": time.strftime("%Y-%m-%d %H:%M:%S")})
        say(f"slack-mention dashboard started: {url} (pid {p.pid}, log {LOG})")
    say("Loopback only: open it on this Mac. For a phone: dashboard_ctl.py remote start")
    if open_browser:
        webbrowser.open(url)
    return 0


def status(port):
    st = load()
    port = st.get("port", port)
    if listening(port) and is_dashboard(port):
        pid = st.get("pid")
        extra = f" (pid {pid}, since {st.get('started')})" if pid_alive(pid) else ""
        print(f"slack-mention dashboard running: http://127.0.0.1:{port}{extra}")
        return 0
    print("slack-mention dashboard not running")
    return 3


def stop(port):
    failed = remote_stop(quiet=True)
    st = load()
    pid = st.get("pid")
    if _is(pid, "dashboard.py"):
        _end(lambda: [pid] if pid_alive(pid) else [], 3)
        try:
            os.remove(STATE)
        except OSError:
            pass
        print(f"slack-mention dashboard stopped (pid {pid})")
        return failed
    if listening(st.get("port", port)) and is_dashboard(st.get("port", port)):
        print("dashboard is running but was not started by dashboard_ctl.py (no pid); "
              "stop it where it was started")
        return 1
    print("slack-mention dashboard not running")
    return failed


# --- remote access: the Tailscale gate (dashboard_remote.py) -----------------------------------

def _is(pid, *words):
    """The pid is alive and each word ends one argument of its command line (a script path, an
    exact flag): a recycled pid is never signalled."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
        return False
    try:
        r = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True,
                           text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    args = r.stdout.split()
    return r.returncode == 0 and all(any(a.endswith(w) for a in args) for w in words)


def _gate(st):
    return _is(st.get("pid"), "/dashboard_remote.py")


def _serve_pids(st):
    """Every live process of the gate's `tailscale serve`: it can outlive a SIGKILLed gate, and
    when `tailscale` is a wrapper script the real program can outlive the script. Found by their
    arguments, which name the gate's own port; the pid of the script would not be enough."""
    try:
        r = subprocess.run(["ps", "-Aww", "-o", "pid=", "-o", "command="], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):  # never answer "off" without having looked
        sys.exit("ERROR: could not list the running processes, so remote access may still be on. "
                 "Run this again.")
    args = f" serve --https={st.get('https_port')} http://127.0.0.1:{st.get('gate_port')} "
    return [int(line.split()[0]) for line in r.stdout.splitlines() if args in line + " "]


def _end(pids, seconds):
    """SIGTERM to all of pids(), then SIGKILL to what is still there. Returns what is left."""
    for sig, wait in ((signal.SIGTERM, seconds), (signal.SIGKILL, 2)):
        for pid in pids():
            try:
                os.kill(pid, sig)
            except OSError:
                pass  # it just went away, or it is not ours to signal
        until = time.monotonic() + wait
        while pids():
            if time.monotonic() >= until:
                break
            time.sleep(0.1)
        else:
            return []
    return pids()


def _mode(st):
    return ("full (follow-ups and pause / resume are on)" if st.get("mode") == "full"
            else "view + Done (follow-ups and pause / resume stay on the Mac)")


def _one_at_a_time(fn):
    """Run fn alone: two starts, or a stop during a start, would lose track of a gate. The kernel
    drops the lock with this process, and the processes started here do not inherit it."""
    os.makedirs(os.path.dirname(REMOTE_STATE), exist_ok=True)
    fd = os.open(REMOTE_STATE + ".lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    until = time.monotonic() + LOCK_WAIT
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    print("ERROR: another `remote start`, `remote stop` or `stop` is still working "
                          f"after {LOCK_WAIT} s. This command did nothing, so remote access may be "
                          "on. Wait a few seconds, then run it again.")
                    return 1
                time.sleep(0.1)
        return fn()
    finally:
        os.close(fd)


def remote_start(port, until):
    """port: None = the dashboard on record if it answers, else 8090. until: when to give up."""
    st = load(REMOTE_STATE)
    if _gate(st) and st.get("url"):
        if start(st.get("upstream_port"), False, quiet=True):  # it may have crashed since
            return 1
        print(f"remote access already on: {st.get('url')}\nMode: {_mode(st)}")
        return 0
    if remote_stop(quiet=True):  # a tailscale child left behind by a killed gate
        return 1
    if port is None:
        port = load().get("port")
        if not is_dashboard(port):
            port = 8090
    if start(port, False, quiet=True):
        return 1
    os.makedirs(os.path.dirname(REMOTE_OUT), exist_ok=True)
    out = os.open(REMOTE_OUT, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        p = subprocess.Popen([sys.executable, REMOTE, "--upstream-port", str(port)],
                             stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                             start_new_session=True, close_fds=True)
    finally:
        os.close(out)
    while time.monotonic() < until:
        st = load(REMOTE_STATE)
        if st.get("pid") == p.pid and st.get("url"):  # the gate writes the url once it shares
            print(f"remote access on: {st.get('url')}\nMode: {_mode(st)}\n"
                  "Open it on a phone that is signed in to your tailnet with Tailscale on.\n"
                  "Stop: dashboard_ctl.py remote stop")
            return 0
        if p.poll() is not None:
            with open(REMOTE_OUT, errors="replace") as f:
                print(f.read().strip() or f"ERROR: the remote gate exited with {p.returncode}")
            return 1
        time.sleep(0.1)
    _end(lambda: [p.pid] if p.poll() is None else [], 3)
    remote_stop(quiet=True)  # a tailscale child, if the gate had to be killed
    print(f"ERROR: remote access did not start in {REMOTE_WAIT} s. Check that the Tailscale app "
          "says Connected, then run this again.")
    return 1


def remote_status():
    st = load(REMOTE_STATE)
    if _gate(st) and st.get("url"):
        print(f"remote access on: {st.get('url')} (since {st.get('started')})\nMode: {_mode(st)}")
        return 0
    print("remote access off" + ("; a tailscale serve child was left behind, run: "
                                 "dashboard_ctl.py remote stop" if _serve_pids(st) else ""))
    return 3


def remote_stop(quiet=False):
    st = load(REMOTE_STATE)
    was, left = False, []
    # the gate first: it stops its tailscale child and removes the state file; then whatever a
    # SIGKILLed gate or a wrapper script left behind
    for pids, seconds in ((lambda: [st["pid"]] if _gate(st) else [], 8), (lambda: _serve_pids(st), 5)):
        if pids():
            was = True
            left += _end(pids, seconds)
    if left:  # the state file stays: the next `remote stop` finds them again
        print(f"ERROR: could not end pid {', pid '.join(map(str, left))}, so remote access may still "
              f"be on. End it yourself (sudo kill {' '.join(map(str, left))}), then run "
              "dashboard_ctl.py remote stop again.")
        return 1
    try:
        os.remove(REMOTE_STATE)
    except OSError:
        pass
    if not quiet or was:
        print("remote access stopped" if was else "remote access off")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Start/stop/status the slack-mention dashboard in the background.")
    ap.add_argument("action", nargs="?", default="start", choices=["start", "status", "stop", "remote"])
    ap.add_argument("sub", nargs="?", default="status", choices=["start", "status", "stop"],
                    help="with `remote`: phone access over Tailscale Serve")
    ap.add_argument("--port", type=int, help="default 8090; `remote start`: the running dashboard's")
    ap.add_argument("--open", action="store_true", help="also open the page in the browser")
    a = ap.parse_args(argv)
    if a.action == "remote":
        until = time.monotonic() + REMOTE_WAIT
        return {"start": lambda: _one_at_a_time(lambda: remote_start(a.port, until)),
                "status": remote_status, "stop": lambda: _one_at_a_time(remote_stop)}[a.sub]()
    port = 8090 if a.port is None else a.port
    return {"start": lambda: start(port, a.open), "status": lambda: status(port),
            "stop": lambda: _one_at_a_time(lambda: stop(port))}[a.action]()


if __name__ == "__main__":
    sys.exit(main())
