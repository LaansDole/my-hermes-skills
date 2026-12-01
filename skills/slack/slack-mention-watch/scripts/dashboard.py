#!/usr/bin/env python3
"""Local dashboard for slack-mention-watch: mentions, bot replies, follow-ups, run activity, review
sessions, pause / resume of the cron job, and triage of every notification and bot reply ("dealt
with", plus follow-ups: a quick "Ask" or a background agent session). Python stdlib only, bound to
127.0.0.1.

Writes are limited to `hermes cron pause|resume|create|remove`, one helper script under
$HERMES_HOME/scripts/ ("Pause until"), the triage file (SLACK_DASHBOARD_TRIAGE, default
$HERMES_HOME/scripts/.slack-dashboard-triage.json) and, for a follow-up only, one run of the ask
command or the follow-up hook plus the images of that Slack thread under
$HERMES_HOME/cache/slack-followup-files/. Slack is only read, only for a follow-up with "Include
Slack thread and images" on (conversations.replies through watch_mentions.api, image downloads
from files.slack.com). Every SQLite open is read-only.

Run:  python3 dashboard.py [--port 8090] [--job ID ...] [--open]      (--check: inspect and exit)
"""

import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import secrets
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

HERE = Path(__file__).resolve().parent
WATCH_SCRIPTS = {"slack_mention_digest_cron.py", "slack_mention_watch_cron.py"}
ACTIONS = ("pause", "resume", "pause_until", "cancel_resume")
HOSTS = ("127.0.0.1", "localhost")
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")  # ids end up in a file name and a bash script
HEAD = re.compile(r"### Mention \d+ -- (.*) -- from (.*) at (\w{3} \d{4}-\d\d-\d\d \d\d:\d\d)$")
MAX_HOURS = 24 * 90
NOTE_MAX, DONE_DAYS, HOOK_TIMEOUT, ASK_TIMEOUT = 4000, 60, 90, 180  # chars, days, seconds, seconds
FOLLOWUPS_MAX, ANSWER_MAX, STALE = 300, 20000, 900  # follow-ups kept, chars, seconds "running"
THREADS_MAX, MSGS_MAX, CONTEXT_MAX = 5, 30, 12000  # Slack context of one follow-up
IMAGES_MAX, IMAGE_BYTES = 6, 10 * 2 ** 20
SCOPE_NOTE = "images need the files:read user scope"
PERMALINK = re.compile(r"https://[^/]+/archives/([A-Z0-9]+)/p(\d+)")
FID = re.compile(r"[0-9a-f]{12}")  # follow-up ids name a folder of downloaded images
HOOK_KEYS = ("permalink", "channel", "sender", "at", "block")
ASK_BRIEF = ("Answer the user's follow-up about this Slack notification / bot reply. Be concise,"
             " plain markdown. Read the listed image files if relevant.")


class BadRequest(ValueError):
    """Invalid caller input: HTTP 400."""


# --- paths -------------------------------------------------------------------------------------

def home():
    return Path(os.path.expanduser(os.environ.get("HERMES_HOME") or "~/.hermes"))


def hermes_bin():
    return os.path.abspath(os.path.expanduser(
        os.environ.get("HERMES_BIN") or shutil.which("hermes") or "~/.local/bin/hermes"))


def sources():
    h = home()
    return {"jobs.json": h / "cron" / "jobs.json", "executions.db": h / "cron" / "executions.db",
            "state.db": h / "state.db", "scripts dir": h / "scripts"}


def dotenv_path():
    return Path(os.path.expanduser(os.environ.get("HERMES_DOTENV") or home() / ".env"))


def cfg(name):
    """Process env first, then <HERMES_HOME>/.env (same parsing as watch_mentions.env)."""
    if os.environ.get(name):
        return os.environ[name]
    try:
        with open(dotenv_path()) as f:
            for line in f:
                line = line.strip()
                if line.startswith(name + "="):
                    return line.split("=", 1)[1].strip().strip("'\"") or None
    except OSError:
        pass
    return None


def triage_path():
    return Path(os.path.expanduser(
        cfg("SLACK_DASHBOARD_TRIAGE") or home() / "scripts" / ".slack-dashboard-triage.json"))


def ro(path):
    """The only SQLite open in this file: read-only, so it can never create or change a DB.

    A WAL database whose -wal/-shm sidecars are absent (gateway idle) cannot be opened mode=ro by
    some SQLite builds ("unable to open database file"): read-only cannot create the -shm. Then we
    retry once with immutable=1, which skips locking and the WAL. Safe here: the sidecars are only
    absent when no writer has the DB open, so there is nothing in flight to miss."""
    uri = f"file:{quote(str(path))}?mode=ro"
    try:
        c = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            c.execute("PRAGMA schema_version")  # the open is lazy; force it so failure lands here
        except sqlite3.OperationalError:
            c.close()
            raise
        return c
    except sqlite3.OperationalError:
        return sqlite3.connect(uri + "&immutable=1", uri=True, timeout=5)


@contextlib.contextmanager
def _db(name):
    """Read-only connection to a data source, or None when the file does not exist."""
    path = sources()[name]
    if not path.exists():
        yield None
        return
    with contextlib.closing(ro(path)) as c:
        yield c


# --- jobs --------------------------------------------------------------------------------------

def load_jobs():
    try:
        data = json.loads(sources()["jobs.json"].read_text())
    except (OSError, ValueError):
        return []
    jobs = data.get("jobs") if isinstance(data, dict) else data
    return [j for j in jobs if isinstance(j, dict) and j.get("id")] if isinstance(jobs, list) else []


def watched_jobs(jobs, ids=None):
    if ids:
        return [j for j in jobs if j["id"] in ids]
    return [j for j in jobs
            if os.path.basename(str(j.get("script") or "")) in WATCH_SCRIPTS
            or str(j.get("name") or "").startswith("slack-mention")]


def find_helper(jobs, job_id):
    """The enabled no-agent job whose script names `job_id` as a whole token, i.e. a scheduled
    resume (made here or by hand)."""
    token = re.compile(rf"(?<![\w-]){re.escape(str(job_id))}(?![\w-])")
    for j in jobs:
        if j["id"] == job_id or not (j.get("no_agent") and j.get("enabled") and j.get("script")):
            continue
        try:  # basename only: never read outside the scripts dir
            body = (sources()["scripts dir"] / os.path.basename(str(j["script"]))).read_text(
                errors="replace")
        except OSError:
            continue
        if token.search(body):
            return j
    return None


def job_status(job, jobs):
    schedule = job.get("schedule")
    helper = find_helper(jobs, job["id"])
    return {
        "id": job["id"], "name": str(job.get("name") or job["id"]),
        "enabled": bool(job.get("enabled")), "state": job.get("state"),
        "schedule": job.get("schedule_display")
        or (schedule.get("display") if isinstance(schedule, dict) else None),
        "next_run_at": job.get("next_run_at"), "last_run_at": job.get("last_run_at"),
        "last_status": job.get("last_status"), "last_error": job.get("last_error"),
        "paused_at": job.get("paused_at"),
        "scheduled_resume": {"job_id": helper["id"], "run_at": helper.get("next_run_at")}
        if helper else None,
    }


def status(ids=None):
    jobs = load_jobs()
    return {"jobs": [job_status(j, jobs) for j in watched_jobs(jobs, ids)],
            "followup_agent": followup_agent(),
            "ask_agent": ask_agent(),
            "now": _now()}


def _pick(job_id, ids):
    """Watched jobs, or just `job_id`; anything outside the watched set is a 400."""
    jobs = watched_jobs(load_jobs(), ids)
    if job_id is None:
        return jobs
    jobs = [j for j in jobs if j["id"] == job_id]
    if not jobs:
        raise BadRequest("unknown job")
    return jobs


# --- bot replies and the mentions they were given ---------------------------------------------

def parse_mentions(text):
    """Mention blocks of a `watch_mentions.py --digest` output embedded in a cron prompt. Hermes
    fences the script output, so parsing runs from the `NEW MENTIONS:` header to the closing
    fence and never reads the prompt after it. `block` is the raw text of the block (header
    line to the next header or the fence, thread lines included)."""
    out, cur, in_text, started = [], None, False, False
    for line in str(text or "").splitlines():
        if not started:
            started = line.startswith("NEW MENTIONS:")
            continue
        if line.strip() == "```":
            break
        m = HEAD.match(line)
        if m:
            cur = {"channel": m[1], "sender": m[2], "at": m[3], "permalink": "", "text": "",
                   "reacted": "", "review": "", "block": line}
            out.append(cur)
            in_text = False
            continue
        if cur is None:
            continue
        cur["block"] += "\n" + line
        if line.startswith("Mention: "):
            cur["text"], in_text = line[9:], True
        elif in_text and line.startswith("    "):
            cur["text"] += "\n" + line[4:]
        else:
            in_text = False
            if line.startswith("Permalink: "):
                cur["permalink"] = line[11:].strip()
            elif line.startswith("Reacted: "):
                cur["reacted"] = line[9:]
            elif line.startswith("review: "):
                cur["review"] = (cur["review"] + "\n" + line[8:]).strip()
    for cur in out:
        cur["block"] = cur["block"].rstrip()
    return out


def _runs(job_id, ids, since=0):
    """Cron sessions that woke the LLM for the picked job(s), newest first."""
    prefixes = tuple(f"{j['name']} \u00b7 " for j in _pick(job_id, ids) if j.get("name"))
    out = []
    with _db("state.db") as c:
        if c is None or not prefixes:
            return out
        # ponytail: every call re-reads and re-parses the matching sessions (a few hundred rows);
        # cache by max(started_at) if the page ever feels slow.
        for sid, title, model, started in c.execute(
                "SELECT id, title, model, started_at FROM sessions WHERE source = 'cron'"
                " AND message_count > 0 AND started_at >= ? ORDER BY started_at DESC", (since,)):
            job = next((p[:-3] for p in prefixes if str(title or "").startswith(p)), None)
            if job is None:
                continue
            user, reply = None, ""
            for role, content in c.execute(
                    "SELECT role, content FROM messages WHERE session_id = ?"
                    " AND role IN ('user', 'assistant') ORDER BY timestamp, id", (sid,)):
                content = content if isinstance(content, str) else ""
                if role == "user":
                    user = content if user is None else user
                elif content.strip():
                    reply = content.strip()
            out.append({"session_id": sid, "job": job, "model": model,
                        "started_at": datetime.fromtimestamp(float(started or 0)).astimezone()
                        .isoformat(),
                        "silent": reply == "[SILENT]", "reply": reply,
                        "mentions": parse_mentions(user)})
    return out


def replies(job_id=None, q="", limit=50, offset=0, ids=None):
    runs = _runs(job_id, ids)
    q = (q or "").strip().lower()
    if q:
        runs = [r for r in runs
                if q in "\n".join([r["reply"], *(m["text"] for m in r["mentions"])]).lower()]
    store = load_triage()
    items = runs[offset:offset + limit]
    for r in items:  # a run is keyed "run:<session id>"; its mentions as on Notifications
        r["key"] = "run:" + r["session_id"]
        r["triage"] = store.get(r["key"])
        for m in r["mentions"]:
            m["key"] = mention_key(m)
            m["triage"] = store.get(m["key"])
    return {"items": items, "total": len(runs)}


def _when(at):
    try:
        return datetime.strptime(at[4:], "%Y-%m-%d %H:%M")
    except ValueError:
        return datetime.min


def mentions(job_id=None, hours=24, ids=None, now=None):
    since = (time.time() if now is None else now) - float(hours) * 3600
    seen, items, store = set(), [], load_triage()
    for run in _runs(job_id, ids, since):
        for m in run["mentions"]:
            key = mention_key(m)
            if key not in seen:  # newest run wins: it carries the latest Reacted/review lines
                seen.add(key)
                items.append({**m, "session_id": run["session_id"], "key": key,
                              "triage": store.get(key)})
    items.sort(key=lambda m: _when(m["at"]), reverse=True)
    return {"items": items}


# --- triage: "dealt with" and follow-up, the dashboard's own store -----------------------------

TRIAGE_LOCK = threading.Lock()  # around every read-modify-write of the store


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def mention_key(m):
    """The mention's https permalink, else a hash of what identifies it."""
    link = str(m.get("permalink") or "")
    if link.startswith("https://"):
        return link
    raw = "|".join(str(m.get(k) or "") for k in ("channel", "sender", "at", "text"))
    return "h:" + hashlib.sha1(raw.encode()).hexdigest()[:16]


def load_store():
    """({key: entry}, {id: follow-up}). A missing, unreadable or malformed file is an empty
    store: the page never fails on it. Per-key "runs" written before 2.12.0 also show up as agent
    follow-ups (same ids on every load; the old fields stay in the file)."""
    try:
        data = json.loads(triage_path().read_text())
        items = data["items"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}, {}
    if not (isinstance(items, dict) and all(
            isinstance(e, dict) and isinstance(e.get("runs", []), list) for e in items.values())):
        return {}, {}
    fus = data.get("followups")
    if not (isinstance(fus, dict) and all(isinstance(f, dict) for f in fus.values())):
        fus = {}
    for key, e in items.items():
        for r in e.get("runs", []):
            if isinstance(r, dict):
                fid = hashlib.sha1(f"{key}|{r.get('at')}".encode()).hexdigest()[:12]
                fus.setdefault(fid, {
                    "id": fid, "source_key": key, "at": r.get("at"), "mode": "agent",
                    "source_label": "bot reply" if key.startswith("run:") else "notification",
                    "question": str(e.get("note") or ""), "context": None,
                    "status": "started" if r.get("ok") else "failed", "answer": "",
                    "message": str(r.get("message") or ""), "session": r.get("session"),
                    "resume": r.get("resume"), "log": r.get("log"), "pid": None, "done": False,
                    "done_at": None, "updated_at": r.get("at")})
    return items, fus


def load_triage():
    return load_store()[0]


def files_dir():
    return home() / "cache" / "slack-followup-files"


def save_store(items, fus):
    """Atomic (temp file + os.replace), mode 600, never through a symlink. Drops done items
    that were not touched for DONE_DAYS and all but the FOLLOWUPS_MAX newest follow-ups (with
    their downloaded images)."""
    cutoff = time.time() - DONE_DAYS * 86400

    def keep(e):
        try:
            return not e.get("done") or datetime.fromisoformat(e["updated_at"]).timestamp() >= cutoff
        except (KeyError, TypeError, ValueError):
            return True

    newest = sorted(fus, key=lambda fid: str(fus[fid].get("at")), reverse=True)
    for fid in newest[FOLLOWUPS_MAX:]:
        if FID.fullmatch(fid):
            shutil.rmtree(files_dir() / fid, ignore_errors=True)
    path = triage_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")  # one writer at a time (TRIAGE_LOCK)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        os.fchmod(fd, 0o600)
        json.dump({"version": 1, "items": {k: e for k, e in items.items() if keep(e)},
                   "followups": {fid: fus[fid] for fid in newest[:FOLLOWUPS_MAX]}}, f, indent=1)
    os.replace(tmp, path)


def _edit(change):
    """Read-modify-write of the store under the lock; returns what change(items, followups)
    returns. A BadRequest from `change` saves nothing."""
    with TRIAGE_LOCK:
        items, fus = load_store()
        out = change(items, fus)
        save_store(items, fus)
        return out


def root_key(key, fus):
    """The source a key hangs on: follows a follow-up's source_key while it is "f:<id>". A
    missing follow-up or a cycle (bad store) ends on an "f:" key, which is no source."""
    for _ in range(50):
        f = fus.get(key[2:]) if isinstance(key, str) and key.startswith("f:") else None
        if f is None:
            break
        key = f.get("source_key")
    return key


def _mark(e, done):
    """Set done on a triage entry or a follow-up; True when that changed it."""
    if done == bool(e.get("done")):
        return False
    e.update(done=done, done_at=_now() if done else None, updated_at=_now())
    return True


def _set_followup(fid, **fields):
    """Update one follow-up; returns it, or None when the store no longer has it."""
    def go(items, fus):
        f = fus.get(fid)
        if f is not None:
            f.update(fields, updated_at=_now())
        return f

    return _edit(go)


def _target(key, ids, fus=None):
    """What a key stands for, as the hook's {permalink, channel, sender, at, block} plus `label`
    (how a follow-up names its source) and `links` (the Slack permalinks whose threads are its
    context): a mention the bot was given in MAX_HOURS; for "run:<session id>" that bot reply
    with the mentions it was given; for "f:<id>" the source of that follow-up, its question and
    answer appended to the block. None when nothing carries the key."""
    if not isinstance(key, str) or not key:
        return None
    if key.startswith("f:"):
        fus = load_store()[1] if fus is None else fus
        f = fus.get(key[2:])
        t = f and _target(f.get("source_key"), ids, fus)
        if not t:
            return None
        q = str(f.get("question") or "")
        earlier = (f"\n\nEarlier follow-up ({f.get('mode')}): {q or '(default instruction)'}"
                   + (f"\nAnswer:\n{f['answer']}" if f.get("answer") else ""))
        return {**t, "block": t["block"] + earlier,
                "label": "follow-up: " + (q[:60] or str(f.get("mode")))}
    if key.startswith("run:"):
        r = next((r for r in _runs(None, ids) if r["session_id"] == key[4:]), None)
        if r is None:
            return None
        links = [m["permalink"] for m in r["mentions"] if m["permalink"].startswith("https://")]
        at = datetime.fromisoformat(r["started_at"])
        return {"permalink": links[0] if links else "", "channel": "bot reply",
                "sender": r["job"] or "bot", "at": r["started_at"], "links": links,
                "label": f"bot reply, {at:%a} {at.day} {at:%b %H:%M}",
                "block": f"Bot reply ({r['started_at']}):\n{r['reply']}\n\nMentions given to this"
                         " run:\n\n" + ("\n\n".join(m["block"] for m in r["mentions"]) or "(none)")}
    m = next((m for m in mentions(None, MAX_HOURS, ids)["items"] if m["key"] == key), None)
    return m and {**{k: m[k] for k in HOOK_KEYS}, "label": f"{m['sender']}, {m['channel']}",
                  "links": [m["permalink"]] if m["permalink"].startswith("https://") else []}


def _check_note(note):
    if note is not None and (not isinstance(note, str) or len(note) > NOTE_MAX):
        raise BadRequest(f"note must be text of at most {NOTE_MAX} characters")


def set_triage(key, done=None, note=None, followup=None, ids=None):
    """Change one key. "Dealt with" is kept in step between a source (mention or bot reply) and
    its follow-ups: ticking a source ticks every follow-up under it; ticking the last open
    follow-up of a source ticks the source. Unticking only unticks the key itself. `changed`
    lists every key whose done value this call flipped."""
    if any(v is not None and not isinstance(v, bool) for v in (done, followup)):
        raise BadRequest("done and followup must be true or false")
    _check_note(note)
    if done is None and note is None and followup is None:
        raise BadRequest("nothing to change")
    is_fu = isinstance(key, str) and key.startswith("f:")  # a follow-up: only "dealt with"
    if is_fu and (done is None or note is not None or followup is not None):
        raise BadRequest("unknown key")
    # a key is accepted only if the store has it or a mention / bot reply carries it: no
    # arbitrary key spam
    if not is_fu and not (isinstance(key, str) and key in load_triage()) \
            and _target(key, ids) is None:
        raise BadRequest("unknown key")

    def go(items, fus):
        def entry(k):
            items[k] = {"done": False, "done_at": None, "note": "", "followup": False,
                        "updated_at": None, "runs": [], **items.get(k, {})}
            return items[k]

        changed = []
        if is_fu:
            e = fus.get(key[2:])
            if e is None:
                raise BadRequest("unknown key")
        else:
            e = entry(key)
            if note is not None:
                e["note"] = note
            if followup is not None:
                e["followup"] = followup
        if done is not None and _mark(e, done):
            changed.append(key)
        e["updated_at"] = _now()
        if done:
            root = root_key(key, fus)
            under = [fid for fid in fus if root_key("f:" + fid, fus) == root]
            if not is_fu:
                changed += ["f:" + fid for fid in under if _mark(fus[fid], True)]
            elif isinstance(root, str) and root and not root.startswith("f:") \
                    and all(fus[fid].get("done") for fid in under) and _mark(entry(root), True):
                changed.append(root)
        return {"ok": True, "key": key, "triage": e, "changed": changed}

    return _edit(go)


def _argv(name):
    try:
        return shlex.split(cfg(name) or "")  # split like a shell would, run without one
    except ValueError:  # unbalanced quote: as if unset
        return []


def _label(argv):
    script = len(argv) > 1 and os.path.basename(argv[0]).startswith("python") \
        and not argv[1].startswith("-")
    return os.path.basename(argv[1 if script else 0])


def _hook():
    """(argv, label) of the follow-up hook ("Send to agent"), or (None, ""):
    SLACK_DASHBOARD_FOLLOWUP_CMD, else the bundled spawner when SLACK_REVIEW_AGENT is set."""
    argv = _argv("SLACK_DASHBOARD_FOLLOWUP_CMD")
    if argv:
        return argv, _label(argv)
    agent = cfg("SLACK_REVIEW_AGENT")
    if agent:
        return [sys.executable, str(HERE / "review_spawn.py"), "--followup"], agent
    return None, ""


def followup_cmd():
    return _hook()[0]


def followup_agent():
    argv, label = _hook()
    return {"configured": bool(argv), "label": label}


def ask_cmd():
    """argv of the "Ask" command (prompt on stdin, answer on stdout), or None:
    SLACK_DASHBOARD_ASK_CMD, else `claude -p` on a small model when claude is on PATH."""
    claude = shutil.which("claude")
    return _argv("SLACK_DASHBOARD_ASK_CMD") or (
        [claude, "-p", "--model", "haiku", "--allowedTools", "Read"] if claude else None)


def ask_agent():
    argv = ask_cmd()
    return {"configured": bool(argv), "label": _label(argv) if argv else ""}


def _run_hook(argv, req):
    """One hook run (argv list, no shell, request as JSON on stdin) -> the fields of a run. The
    last non-empty stdout line must be a JSON object; anything else, or a non-zero exit, is a
    failed run whose message is the tail of stderr/stdout."""
    run = {"ok": False, "session": None, "resume": None, "log": None, "pid": None}
    try:
        r = subprocess.run(argv, input=json.dumps(req), capture_output=True, text=True,
                           timeout=HOOK_TIMEOUT,
                           env={**os.environ, "HERMES_DOTENV": str(dotenv_path())})
    except (OSError, subprocess.TimeoutExpired) as e:
        return {**run, "message": f"follow-up hook: {e}"[:500]}
    try:
        out = json.loads(next((l for l in reversed(r.stdout.splitlines()) if l.strip()), ""))
    except ValueError:
        out = None
    if r.returncode != 0 or not isinstance(out, dict):
        return {**run, "message": (r.stderr.strip() or r.stdout.strip()
                                   or f"exit {r.returncode}")[-500:]}
    text = {k: out[k] if isinstance(out.get(k), str) and out[k] else None
            for k in ("session", "resume", "log", "message")}
    ok, pid = out.get("ok") is True, out.get("pid")
    return {**run, **text, "ok": ok, "pid": pid if type(pid) is int and pid > 0 else None,
            "message": (text["message"] or ("started" if ok else "failed"))[:500]}


# --- follow-ups: Slack context, "Ask" and "Send to agent" --------------------------------------

def _wm():
    """watch_mentions.py: its api() is the only Slack API code, so the dashboard imports it."""
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import watch_mentions
    return watch_mentions


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Slack answers a token without files:read with a redirect to its sign-in page. Never follow
    it: urllib would carry the Authorization header to the next host."""

    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(_NoRedirect)


def _download(url, token, path):
    """One Slack image -> its path; None = skipped (not a files.slack.com URL, too big, network
    error); False = Slack refused the token (HTTP error, redirect or an HTML page)."""
    u = urlsplit(url)
    if u.scheme != "https" or u.hostname != "files.slack.com":
        return None
    try:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        with OPENER.open(req, timeout=30) as resp:
            if not str(resp.headers.get("Content-Type") or "").startswith("image/"):
                return False
            data = resp.read(IMAGE_BYTES + 1)
    except urllib.error.HTTPError:
        return False
    except OSError:
        return None
    if len(data) > IMAGE_BYTES:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    path.write_bytes(data)
    return path


def _gather(links, token, fid):
    wm = _wm()
    name = wm.Names(token, "")
    lines, images, errors, seen = [], [], [], set()
    for link in links[:THREADS_MAX]:
        m = PERMALINK.match(link)
        if not m:
            continue
        ts = f"{int(m[2]) // 10 ** 6}.{int(m[2]) % 10 ** 6:06d}"
        root = parse_qs(urlsplit(link).query).get("thread_ts", [ts])[0]
        if (m[1], root) in seen:
            continue
        seen.add((m[1], root))
        try:
            msgs = wm.api("conversations.replies", token, channel=m[1], ts=root,
                          limit=200).get("messages", [])
            for r in sorted(msgs, key=lambda r: float(r["ts"])):
                who = (r.get("user") and name(r["user"])) or r.get("username") \
                    or (r.get("bot_profile") or {}).get("name") or "bot"
                text = wm.render_text(r.get("text") or "", name, 2000, unescape=True)
                lines.append(f"{who} ({wm.when(r['ts'])}): {text}")
                images += [f for f in r.get("files") or [] if isinstance(f, dict)
                           and str(f.get("mimetype") or "").startswith("image/")]
        except Exception as e:  # one thread that cannot be read is a note, never a failure
            errors.append(str(getattr(e, "reason", None) or e or type(e).__name__)[:200]
                          .replace(token, "***"))
    lines = lines[-MSGS_MAX:]  # the newest
    saved, listed, refused = [], [], False
    for i, f in enumerate(images[:IMAGES_MAX], 1):
        fname = re.sub(r"[^A-Za-z0-9._-]", "_", str(f.get("name") or "image"))[-80:]
        path = None if refused else _download(str(f.get("url_private_download") or ""), token,
                                              files_dir() / fid / f"{i}-{fname}")
        refused = refused or path is False
        if path:
            saved.append(f"- {path}")
        else:
            listed.append(f"- {f.get('name') or 'image'}: {f.get('permalink') or '(no link)'}")
    parts = []
    if lines:
        parts.append(f"Slack thread ({len(lines)} message{'s' if len(lines) != 1 else ''}):\n"
                     + "\n".join(lines)[-CONTEXT_MAX:])
    if saved:
        parts.append("Images saved locally:\n" + "\n".join(saved))
    if listed:
        parts.append(f"Images not downloaded{f' ({SCOPE_NOTE})' if refused else ''}:\n"
                     + "\n".join(listed))
    notes = [f"{'some threads' if lines else 'thread'} unavailable: {errors[0]}"] if errors \
        else [] if lines else ["thread unavailable: no Slack permalink"]
    return ({"thread": len(lines) or None, "images": len(saved),
             "note": "; ".join(notes + [SCOPE_NOTE] * refused)}, "\n\n".join(parts))


def gather(links, fid):
    """The Slack context of a follow-up: ({"thread": messages or None, "images": saved, "note"},
    text for the prompt). Threads of `links` through watch_mentions.api (conversations.replies),
    their images into <HERMES_HOME>/cache/slack-followup-files/<fid>/. Never raises and never
    puts the token in a note: a follow-up must not fail because of its context."""
    blank = {"thread": None, "images": 0, "note": ""}
    token = cfg("SLACK_USER_READ_TOKEN")
    if not links:
        return {**blank, "note": "thread unavailable: no Slack permalink"}, ""
    if not token:
        return {**blank, "note": "thread unavailable: SLACK_USER_READ_TOKEN is not set"}, ""
    try:
        return _gather(links, token, fid)
    except Exception as e:
        return {**blank, "note": f"thread unavailable: {type(e).__name__}"}, ""


def _ask(argv, fid, block, context, question):
    """One run of the ask command (argv list, no shell): prompt on stdin, stdout is the answer.
    It runs in the folder of the downloaded images, else in a temp folder."""
    prompt = "\n\n".join(filter(None, [
        ASK_BRIEF, "## Source\n\n" + block, context and "## Slack thread and images\n\n" + context,
        "## The user's follow-up\n\n" + question]))
    images = files_dir() / fid
    with contextlib.ExitStack() as stack:
        cwd = images if images.is_dir() else stack.enter_context(tempfile.TemporaryDirectory())
        try:
            r = subprocess.run(argv, input=prompt, capture_output=True, text=True,
                               timeout=ASK_TIMEOUT, cwd=cwd)
        except (OSError, subprocess.TimeoutExpired) as e:
            return {"status": "failed", "message": f"ask: {e}"[:500]}
    if r.returncode != 0 or not r.stdout.strip():
        return {"status": "failed", "message": (r.stderr.strip() or r.stdout.strip()
                                                or f"exit {r.returncode}")[-500:]}
    return {"status": "answered", "answer": r.stdout.strip()[:ANSWER_MAX]}


def _work(f, target, thread, argv):
    """The slow part of one follow-up (worker thread): context, then the ask command or the hook."""
    try:
        ctx, text = gather(target["links"], f["id"]) if thread else (
            {"thread": None, "images": 0, "note": ""}, "")
        _set_followup(f["id"], context=ctx)  # the page shows it while the answer is on its way
        if f["mode"] == "ask":
            out = _ask(argv, f["id"], target["block"], text, f["question"])
        else:
            run = _run_hook(argv, {"key": f["source_key"], **{k: target[k] for k in HOOK_KEYS},
                                   "note": f["question"], "session": f["session"],
                                   "context": text, "mode": "agent"})
            out = {"status": "started" if run.pop("ok") else "failed", **run}
    except Exception as e:  # never leave it "running"
        out = {"status": "failed", "message": f"{type(e).__name__}: {e}"[:500]}
    return _set_followup(f["id"], **out)


def start_followup(key, question=None, mode=None, thread=True, ids=None, wait=False):
    """Record a follow-up on `key` as running and hand it to a worker thread (wait=True: run it
    here). mode "ask": the ask command answers in the dashboard; "agent": the follow-up hook
    starts or resumes a background session."""
    if mode not in ("ask", "agent"):
        raise BadRequest("mode must be ask or agent")
    if not isinstance(thread, bool):
        raise BadRequest("thread must be true or false")
    _check_note(question)
    question = (question or "").strip()
    argv = ask_cmd() if mode == "ask" else followup_cmd()
    if not argv:
        raise BadRequest("Ask is not available: install the claude CLI or set"
                         " SLACK_DASHBOARD_ASK_CMD" if mode == "ask" else
                         "no follow-up agent configured: set SLACK_DASHBOARD_FOLLOWUP_CMD or"
                         " SLACK_REVIEW_AGENT")
    if mode == "ask" and not question:
        raise BadRequest("type a question first")
    target = _target(key, ids)
    if target is None:
        raise BadRequest("unknown key")

    def add(items, fus):
        mine = sorted((f for f in fus.values() if f.get("source_key") == key
                       and f.get("mode") == "agent"), key=lambda f: str(f.get("at")), reverse=True)
        if mode == "agent" and any(f.get("status") == "running" for f in mine):
            raise BadRequest("an agent follow-up for this is already starting")  # double click
        # resume: the newest agent session on this source; a follow-up of an agent follow-up
        # continues that one
        session = next((f["session"] for f in [fus.get(key[2:], {}) if key.startswith("f:")
                                               else {}, *mine]
                        if f.get("mode") == "agent" and f.get("session")), None)
        now = _now()
        f = {"id": uuid.uuid4().hex[:12], "source_key": key, "source_label": target["label"],
             "at": now, "mode": mode, "question": question, "context": None, "status": "running",
             "answer": "", "message": "", "session": session if mode == "agent" else None,
             "resume": None, "log": None, "pid": None, "done": False, "done_at": None,
             "updated_at": now}
        fus[f["id"]] = f
        return f

    f = _edit(add)
    if wait:
        return {"ok": True, "followup": _work(f, target, thread, argv)}
    threading.Thread(target=_work, args=(f, target, thread, argv), daemon=True).start()
    return {"ok": True, "followup": f}


def _alive(pid):
    """os.kill(pid, 0) liveness. ponytail: a recycled pid reads running until it exits."""
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError):
        return False
    return int(pid) > 0


def final_report(path):
    """(last assistant text, the agent ended) from an `omp --mode json` log: one JSON event per
    line; the report is the text parts of the last assistant `message_end`."""
    text, ended = "", False
    try:
        with open(path, errors="replace") as f:
            for line in f:
                if '"agent_end"' in line[:40]:
                    ended = True
                if '"message_end"' not in line[:40]:  # skip the big tool events unparsed
                    continue
                try:
                    msg = json.loads(line).get("message")
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("role") == "assistant":
                    parts = msg.get("content")
                    t = parts if isinstance(parts, str) else "".join(
                        p.get("text") or "" for p in parts or []
                        if isinstance(p, dict) and p.get("type") == "text")
                    text = t.strip() or text
    except OSError:
        pass
    return text, ended


def followups():
    """{items: every follow-up newest first, each with `running`; open: how many are not done}.
    Settles what has finished since the last call: a follow-up left "running" by a dashboard that
    stopped fails; an agent whose process is gone gets its final report, cached in the store."""
    fus, now, fixes = load_store()[1], time.time(), {}
    for fid, f in fus.items():
        if f.get("status") == "running":
            try:
                age = now - datetime.fromisoformat(f["updated_at"]).timestamp()
            except (KeyError, TypeError, ValueError):
                age = STALE + 1
            if age > STALE:
                fixes[fid] = {"status": "failed", "message": "interrupted: the dashboard stopped"
                                                             " while this was running"}
        elif f.get("mode") == "agent" and f.get("status") == "started" and f.get("log") \
                and not _alive(f.get("pid")):
            # ponytail: without a pid from the hook the log is re-read on every call until it
            # holds agent_end; keep a byte offset per log if that ever shows up in a profile
            text, ended = final_report(f["log"])
            if text and (f.get("pid") or ended):
                fixes[fid] = {"status": "answered", "answer": text[:ANSWER_MAX]}
    for fid, fix in fixes.items():
        fus[fid] = _set_followup(fid, **fix) or fus[fid]
    # reversed first: two follow-ups in the same second keep the later one on top (stable sort)
    items = sorted(reversed(list(fus.values())), key=lambda f: str(f.get("at")), reverse=True)
    return {"items": [{**f, "running": f.get("status") == "running" or (
                f.get("mode") == "agent" and f.get("status") == "started"
                and _alive(f.get("pid")))} for f in items],
            "open": sum(not f.get("done") for f in items)}


# --- run activity ------------------------------------------------------------------------------

def classify(status_, outcome):
    if status_ in ("failed", "unknown"):
        return "error"
    if status_ == "missed":
        return "missed"
    if status_ == "completed" and outcome in ("delivered", "suppressed"):
        return "sent" if outcome == "delivered" else "nothing_new"
    return status_


def activity(job_id=None, limit=200, ids=None):
    job_ids = [j["id"] for j in _pick(job_id, ids)]
    where = f"job_id IN ({','.join('?' * len(job_ids))})"
    counts = {"nothing_new": 0, "sent": 0, "error": 0, "missed": 0}
    items = []
    with _db("executions.db") as c:
        if c is not None and job_ids:
            for st, outcome, n in c.execute(
                    f"SELECT status, delivery_outcome, COUNT(*) FROM executions WHERE {where}"
                    " GROUP BY status, delivery_outcome", job_ids):
                kind = classify(st, outcome)
                if kind in counts:
                    counts[kind] += n
            items = [{"id": i, "status": st, "claimed_at": claimed, "finished_at": finished,
                      "outcome": classify(st, outcome), "error": error}
                     for i, st, claimed, finished, error, outcome in c.execute(
                         "SELECT id, status, claimed_at, finished_at, error, delivery_outcome"
                         f" FROM executions WHERE {where} ORDER BY claimed_at DESC LIMIT ?",
                         [*job_ids, limit])]
    return {"items": items, "counts": counts}


# --- review sessions and live fetch (sibling scripts, as subprocesses) -------------------------

def reviews():
    try:
        r = subprocess.run([sys.executable, str(HERE / "review_spawn.py"), "--sessions"],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"rows": [], "note": f"Could not read the review session table: {e}"}
    lines = r.stdout.splitlines()
    if r.returncode != 0 or not lines:
        return {"rows": [], "note": "Could not read the review session table: "
                + ((r.stderr or "").strip() or f"exit {r.returncode}")}
    cols = re.split(r" {2,}", lines[0].strip())
    rows = [dict(zip(cols, re.split(r" {2,}", l.strip(), maxsplit=len(cols) - 1)))
            for l in lines[1:] if l.strip()]
    if not rows:
        return {"rows": [], "note": "No review sessions recorded. The background review agent is"
                                    " opt-in (SLACK_REVIEW_AGENT)."}
    return {"rows": rows}


def _hours(value, default=None):
    try:
        h = float(default if value is None else value)
    except (TypeError, ValueError):
        raise BadRequest("hours must be a number") from None
    if not (math.isfinite(h) and 0 < h <= MAX_HOURS):
        raise BadRequest(f"hours must be above 0 and at most {MAX_HOURS}")
    return h


def live(hours):
    """Ask Slack directly: `watch_mentions.py --recent N` (read only, no watcher state)."""
    argv = [sys.executable, str(HERE / "watch_mentions.py"), "--recent", f"{_hours(hours):g}"]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return {"output": "Timed out after 120 s.", "exit": -1}
    return {"output": r.stdout or r.stderr, "exit": r.returncode}


# --- controls ----------------------------------------------------------------------------------

def _hermes(*args):
    try:
        r = subprocess.run([hermes_bin(), *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"hermes {' '.join(args[:2])}: {e}"
    return r.returncode == 0, (r.stderr or r.stdout).strip() or f"exit {r.returncode}"


def _until(value):
    if not isinstance(value, str) or not value.strip():
        raise BadRequest("until must be an ISO-8601 date and time")
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        raise BadRequest("until must be an ISO-8601 date and time") from None
    if dt.tzinfo is None:
        dt = dt.astimezone()  # naive = local time
    if dt.timestamp() <= time.time():
        raise BadRequest("until must be in the future")
    return dt.replace(microsecond=0).isoformat()


def helper_script(job_id, name):
    """Bash for the one-shot resume job. `hermes cron resume <id> --at` rejects recurring jobs
    (re-arm is one-shot-only), so a helper job is the only way to resume on a date."""
    q = shlex.quote
    return "\n".join([
        "#!/bin/bash",
        '# Written by the slack-mention-watch dashboard ("Pause until"): resumes one cron job.',
        f"if {q(hermes_bin())} cron resume {q(job_id)} >/dev/null 2>&1; then",
        f"  echo {q('resumed ' + name)}",
        "else",
        f"  echo {q(f'FAILED to resume {name}. Run: hermes cron resume {job_id}')}",
        "  exit 1",
        "fi", ""])


def _write_helper(job_id, name):
    path = sources()["scripts dir"] / f"slack_dashboard_resume_{job_id}.sh"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o700)
        with os.fdopen(fd, "w") as f:
            f.write(helper_script(job_id, name))
        os.chmod(path, 0o700)
    except OSError as e:
        return False, f"cannot write {path.name}: {e}"
    return True, ""


def control(job_id, action, until=None, ids=None):
    jobs = load_jobs()
    job = next((j for j in watched_jobs(jobs, ids) if j["id"] == job_id), None)
    if job is None or not SAFE_ID.fullmatch(str(job_id)):
        raise BadRequest("unknown job")
    if action not in ACTIONS:
        raise BadRequest("unknown action")
    name = str(job.get("name") or job_id)
    helper = find_helper(jobs, job_id)
    drop = [("cron", "remove", helper["id"])] if helper else []
    if action == "pause":
        steps, done = [("cron", "pause", job_id)], "Paused."
    elif action == "resume":
        steps, done = [*drop, ("cron", "resume", job_id)], "Resumed."
    elif action == "cancel_resume":
        if not helper:
            raise BadRequest("no scheduled resume for this job")
        steps, done = drop, "Scheduled resume cancelled. The job stays paused."
    else:
        when = _until(until)
        script = f"slack_dashboard_resume_{job_id}.sh"
        steps = [("cron", "pause", job_id), *drop, lambda: _write_helper(job_id, name),
                 ("cron", "create", when, "--name", f"resume-{name}", "--script", script,
                  "--no-agent", "--deliver", "local", "--catch-up", "on")]
        done = f"Paused until {when}."
    ok, message = True, done
    for step in steps:  # stop at the first failure and report it
        ok, err = step() if callable(step) else _hermes(*step)
        if not ok:
            message = err
            break
    fresh = next((j for j in status(ids)["jobs"] if j["id"] == job_id), None)
    return {"ok": ok, "message": message, "status": fresh}


# --- HTTP --------------------------------------------------------------------------------------

def _int(q, name, default, lo, hi):
    try:
        n = int(q.get(name, [default])[0])
    except ValueError:
        raise BadRequest(f"{name} must be an integer") from None
    if not lo <= n <= hi:
        raise BadRequest(f"{name} must be between {lo} and {hi}")
    return n


class Handler(BaseHTTPRequestHandler):
    server_version = "slack-mention-dashboard"

    def log_message(self, *args):  # quiet: request lines would bury the start-up URL
        pass

    def _send(self, code, body, ctype="application/json", extra=()):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        for k, v in (("Content-Type", ctype), ("Content-Length", str(len(data))),
                     ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"), *extra):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _allowed(self, post):
        """DNS-rebinding guard on every request; CSRF token + same-origin on every POST."""
        port = self.server.server_address[1]
        if self.headers.get("Host") not in {f"{h}:{port}" for h in HOSTS}:
            return False
        if not post:
            return True
        origin = self.headers.get("Origin")
        return (secrets.compare_digest(self.headers.get("X-CSRF-Token") or "", self.server.token)
                and (origin is None or origin in {f"http://{h}:{port}" for h in HOSTS}))

    def _handle(self, post):
        if not self._allowed(post):
            return self._send(403, {"error": "forbidden"})
        url = urlsplit(self.path)
        q = parse_qs(url.query)
        ids = self.server.job_ids
        job = q.get("job", [None])[0]
        try:
            if post:
                return self._post(url.path, q, ids)
            if url.path == "/":
                csp = ("default-src 'none'; style-src 'unsafe-inline'; connect-src 'self'; "
                       f"script-src 'nonce-{self.server.nonce}'; base-uri 'none'; "
                       "form-action 'none'; frame-ancestors 'none'")
                page = PAGE.replace("__CSRF__", self.server.token).replace(
                    "__NONCE__", self.server.nonce)
                return self._send(200, page, "text/html; charset=utf-8",
                                  (("Content-Security-Policy", csp),
                                   ("Referrer-Policy", "no-referrer")))
            if url.path == "/api/status":
                return self._send(200, status(ids))
            if url.path == "/api/replies":
                return self._send(200, replies(job, q.get("q", [""])[0],
                                               _int(q, "limit", 50, 1, 500),
                                               _int(q, "offset", 0, 0, 10 ** 9), ids))
            if url.path == "/api/mentions":
                return self._send(200, mentions(job, _hours(q.get("hours", [None])[0], 24), ids))
            if url.path == "/api/activity":
                return self._send(200, activity(job, _int(q, "limit", 200, 1, 2000), ids))
            if url.path == "/api/reviews":
                return self._send(200, reviews())
            if url.path == "/api/followups":
                return self._send(200, followups())
            return self._send(404, {"error": "not found"})
        except BadRequest as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:  # shown by the page as an explicit error state
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})

    def _post(self, path, q, ids):
        if path == "/api/live":
            return self._send(200, live(q.get("hours", [None])[0]))
        if path not in ("/api/control", "/api/triage", "/api/followup"):
            return self._send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n)) if 0 < n <= 65536 else None
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise BadRequest("body must be a JSON object")
        if path == "/api/triage":
            return self._send(200, set_triage(body.get("key"), body.get("done"), body.get("note"),
                                              body.get("followup"), ids))
        if path == "/api/followup":
            return self._send(200, start_followup(body.get("key"), body.get("question"),
                                                  body.get("mode"), body.get("thread", True), ids))
        return self._send(200, control(body.get("job"), body.get("action"), body.get("until"), ids))

    def do_GET(self):
        self._handle(False)

    def do_POST(self):
        self._handle(True)


def make_server(port=8090, job_ids=None):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)  # loopback only, by design
    srv.daemon_threads = True
    srv.token = secrets.token_urlsafe(32)  # per process; never logged
    srv.nonce = secrets.token_urlsafe(16)
    srv.job_ids = list(job_ids) if job_ids else None
    return srv


# --- CLI ---------------------------------------------------------------------------------------

def _tilde(path):
    s, h = str(path), os.path.expanduser("~")
    return "~" + s[len(h):] if s == h or s.startswith(h + os.sep) else s


def check(ids=None):
    lines = [f"hermes home:    {_tilde(home())}"]
    for name, path in sources().items():
        lines.append(f"{name + ':':15} {_tilde(path)} ({'found' if path.exists() else 'MISSING'})")
    hb = hermes_bin()
    lines.append(f"hermes bin:     {_tilde(hb)} ({'found' if os.path.exists(hb) else 'MISSING'})")
    lines.append(f"triage store:   {_tilde(triage_path())}"
                 f" ({'found' if triage_path().exists() else 'not written yet'})")
    agent = followup_agent()
    lines.append(f"follow-up:      {agent['label'] if agent['configured'] else 'no agent configured'}")
    lines.append(f"ask:            {ask_agent()['label'] or 'no ask command (claude not on PATH)'}")
    jobs = status(ids)["jobs"]
    lines.append(f"watched jobs:   {len(jobs)}")
    for j in jobs:
        paused = not j["enabled"] or j["state"] == "paused"
        resume = j["scheduled_resume"]
        lines.append(f"  {j['id']}  {j['name']}  {'paused' if paused else 'running'}"
                     f"  {j['schedule'] or '-'}"
                     + (f"  (resume scheduled: {resume['run_at']} by job {resume['job_id']})"
                        if resume else ""))
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Local dashboard for slack-mention-watch.")
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--host", default="127.0.0.1", help="loopback only (127.0.0.1 or localhost)")
    ap.add_argument("--job", action="append", metavar="ID",
                    help="watch this cron job id instead of auto-detecting (repeatable)")
    ap.add_argument("--open", action="store_true", help="open the page in the browser")
    ap.add_argument("--check", action="store_true",
                    help="print detected jobs and data sources, then exit")
    args = ap.parse_args(argv)
    if args.host not in HOSTS:
        ap.error("--host must be 127.0.0.1 or localhost: the dashboard is loopback only")
    if args.check:
        sys.stdout.write(check(args.job))
        return 0
    srv = make_server(args.port, args.job)
    url = f"http://{args.host}:{srv.server_address[1]}"
    print(f"slack-mention dashboard: {url}", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="csrf" content="__CSRF__">
<meta name="color-scheme" content="light dark">
<title>Slack mention watch</title>
<style>
/* Matte e-ink page. Every text/fill pair below is WCAG AA (>= 4.5:1) on paper, band and wash;
   --edge (control outlines) and --track (pause rule) are >= 3:1 on the band. --fill is the one
   filled control: dark fill 4.95:1 with its ink (hover 4.59:1), deliberately deep so the button is
   not the brightest area of the dark page. Re-check the ratios when changing a value. */
:root {
  color-scheme: light dark;
  --paper: #e9e6df; --band: #e1ddd4; --wash: #dcd7cc; --rule: #cdc8bd; --edge: #7d786d;
  --ink: #2e2c29; --ink-2: #5b574f; --accent: #3d5a80; --accent-hi: #334c6d; --on-accent: #f3f1ec;
  --fill: var(--accent); --fill-hi: var(--accent-hi); --on-fill: var(--on-accent); --track: #817b6f;
  --hold: #6f510f; --ok: #3f6247; --err: #8c3b2f;
  --pad: 48px;
  --ui: -apple-system, BlinkMacSystemFont, "Helvetica Neue", sans-serif;
  --read: Charter, "Iowan Old Style", Georgia, serif;
  --mono: ui-monospace, Menlo, Consolas, monospace;
}
@media (prefers-color-scheme: dark) {
  :root {
    --paper: #2b2a27; --band: #33322e; --wash: #3a3833; --rule: #47453f; --edge: #8a8579;
    --ink: #d9d4c9; --ink-2: #ada79b; --accent: #8fa9c9; --accent-hi: #a3b9d4; --on-accent: #23221f;
    --fill: #3e5878; --fill-hi: #425d7e; --on-fill: var(--ink); --track: #807c72;
    --hold: #d0a85a; --ok: #8db592; --err: #dc9585;
  }
}
@media (width <= 640px) { :root { --pad: 16px; } }
* { box-sizing: border-box; }
html { scrollbar-color: var(--edge) var(--paper); }
/* overflow-wrap is inherited: no long name, model or command can widen the page past the viewport */
body { margin: 0; padding: 0 0 96px; background: var(--paper); color: var(--ink);
       font: 0.9375rem/1.55 var(--ui); caret-color: var(--accent); accent-color: var(--accent);
       overflow-wrap: anywhere; }
::selection { background: var(--accent); color: var(--on-accent); }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
[role=tabpanel]:focus-visible, [role=tab]:focus-visible { outline-offset: -2px; }
h1, h2, h3, p { margin: 0; }
.vh { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%);
      white-space: nowrap; }
.num, time { font-variant-numeric: tabular-nums; }
.quiet { color: var(--ink-2); }
.small { font-size: 0.8125rem; }
.mono { font-family: var(--mono); font-size: 0.8125rem; }
.caps, th { font-size: 0.75rem; font-weight: 600; letter-spacing: 0.04em; text-transform: uppercase; }
/* --dim is set inside a done row or run only: there every marker and link recedes with the text */
.hold { color: var(--dim, var(--hold)); } .ok { color: var(--dim, var(--ok)); }
.err { color: var(--dim, var(--err)); }
a { color: var(--accent); text-decoration: none; text-underline-offset: 3px; }
a:hover, a:focus-visible { text-decoration: underline; }

button, input, select, textarea { font: inherit; color: var(--ink); }
button, select, input[type=datetime-local], input[type=search] {
  min-height: 36px; padding: 6px 14px; background: var(--paper); border: 1px solid var(--edge);
  border-radius: 6px; transition: background-color 150ms ease-out, border-color 150ms ease-out; }
button { cursor: pointer; }
button:hover:not(:disabled), select:hover, input:hover { background: var(--wash); }
button:active:not(:disabled) { background: var(--rule); }
button:disabled { opacity: 0.55; cursor: progress; }
button.primary { background: var(--fill); border-color: var(--fill); color: var(--on-fill);
                 font-weight: 600; }
button.primary:hover:not(:disabled), button.primary:active:not(:disabled) {
  background: var(--fill-hi); border-color: var(--fill-hi); }
button.outline { border-color: var(--accent); color: var(--accent); font-weight: 600; }
input::placeholder { color: var(--ink-2); opacity: 1; }
input[type=checkbox] { width: 16px; height: 16px; margin: 0; }
textarea { display: block; width: 100%; min-height: 5.5em; padding: 8px 12px; background: var(--paper);
           border: 1px solid var(--edge); border-radius: 6px; resize: vertical; }
button.link { min-height: 0; padding: 4px 0; background: none; border: 0; border-radius: 0;
              color: var(--accent); text-align: inherit; }
button.link:hover:not(:disabled), button.link:active:not(:disabled) {
  background: none; text-decoration: underline; text-underline-offset: 3px; }
label { display: inline-flex; align-items: center; gap: 8px; }
@media (width <= 640px) {
  button, select, input[type=datetime-local], input[type=search] { min-height: 44px; }
}

/* header band: one block per watched job */
header { background: var(--band); border-bottom: 1px solid var(--rule); }
.job { padding: 22px var(--pad) 0; }
.job.plain { padding-bottom: 22px; }
.job + .job { border-top: 1px solid var(--rule); }
.head { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: start; gap: 16px 24px; }
h2 { font-size: 0.9375rem; font-weight: 600; overflow-wrap: anywhere; }
h2 span { font-weight: 400; color: var(--ink-2); }
.sentence { margin-top: 8px; font-size: 1.375rem; line-height: 1.3; font-weight: 600; }
.meta { margin-top: 4px; color: var(--ink-2); overflow-wrap: anywhere; }
.actions { display: flex; flex-wrap: wrap; justify-content: flex-end; align-items: center; gap: 10px; }
/* the track is its own tone (>= 3:1 on the band); a 2x9px tick marks "now", so 0% and 100% read */
.progress { height: 3px; margin: 22px calc(-1 * var(--pad)) 0; background: var(--track); }
.progress i { position: relative; display: block; height: 100%; min-width: 2px; background: var(--hold);
              transition: width 200ms ease-out; }
.progress i::after { content: ""; position: absolute; right: 0; top: -3px; width: 2px; height: 9px;
                     background: var(--hold); }
.progress-l { display: grid; grid-template-columns: 1fr auto 1fr; gap: 0 16px; padding: 6px 0 12px;
              color: var(--ink-2); font-size: 0.8125rem; }
.progress-l span:last-child { text-align: right; }
@media (width <= 900px) {
  .head { grid-template-columns: minmax(0, 1fr); }
  .actions { justify-content: flex-start; }
}
@media (width <= 640px) {
  .progress-l { grid-template-columns: auto auto; justify-content: space-between; }
  .progress-l span:nth-child(2) { grid-row: 2; grid-column: 1 / -1; }
}
#flash { padding: 0 var(--pad); font-weight: 600; }
#flash:not(:empty) { padding-block: 12px; border-bottom: 1px solid var(--rule); }

.tabs { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
        gap: 0 24px; padding: 0 var(--pad); border-bottom: 1px solid var(--rule); }
[role=tablist] { display: flex; flex-wrap: wrap; gap: 0 28px; }
@media (width <= 640px) {  /* four tabs with counts do not fit 390px: the strip scrolls sideways */
  [role=tablist] { flex-wrap: nowrap; gap: 0; min-width: 0; padding: 2px; overflow-x: auto;
                   scrollbar-width: thin; }
  .tabs [role=tab] { flex: none; padding-inline: 10px; }  /* room for the inset focus ring */
}
[role=tab] { min-height: 44px; padding: 10px 0; background: none; border: 0; border-radius: 0;
             color: var(--ink-2); transition: color 150ms ease-out, box-shadow 150ms ease-out; }
[role=tab]:hover:not(:disabled), [role=tab]:active:not(:disabled) { background: none; color: var(--ink); }
[role=tab][aria-selected=true] { color: var(--ink); font-weight: 600;
                                 box-shadow: inset 0 -2px 0 var(--ink); }
.count { font-weight: 400; color: var(--ink-2); }

/* filter bar: one flat band under the tabs, the same on every tab. Groups in a fixed order
   (search, scope, state toggles) with a rule between them, the tab's action flush right; the
   result line under it says what is shown and what is applied. */
.bar { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 0; padding: 8px var(--pad);
       background: var(--band); border-bottom: 1px solid var(--rule); }
.fg { display: flex; flex-wrap: wrap; align-items: center; gap: 0 20px; }
.fg + .fg { margin-left: 20px; padding-left: 20px; border-left: 1px solid var(--rule); }
.fg.grow, .fg.grow input { flex: 1 1 280px; }
.bar label, .bar select, .bar input[type=search], .bar > button { min-height: 36px; }
.bar > button { margin-left: auto; }
.result { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0 16px; margin: 0;
          padding: 8px var(--pad); color: var(--ink-2); font-size: 0.8125rem; }
.note { padding: 20px var(--pad); color: var(--ink-2); }
.note.err { color: var(--err); font-weight: 600; }
@media (width <= 640px) {  /* one row per group */
  .fg { flex: 1 1 100%; }
  .fg + .fg { margin-left: 0; padding: 6px 0 0; border-left: 0; border-top: 1px solid var(--rule); }
  .bar label { min-height: 44px; }
  .bar > button { margin-left: 0; }
}

/* Divider hierarchy, strongest first: a group heading (edge rule, more space above than below),
   an item (rule plus 20px of air on both sides; runs and threads also start on a band), then the
   hairlines inside an item, which sit in tight spacing so the item reads as one unit.
   notifications: fixed columns, one size. --fg is the text colour of a row or run: a done one
   recedes to ink-2 as a whole (never struck through), a row inside a run sets its own. */
.row, .run { --fg: var(--ink); --dim: initial; }
.row.done, .run.done { --fg: var(--ink-2); --dim: var(--ink-2); }
.row { display: grid; grid-template-columns: 24px 160px 240px minmax(0, 1fr) 264px; gap: 4px 24px;
       padding: 20px var(--pad); border-bottom: 1px solid var(--rule);
       transition: background-color 150ms ease-out; }
.row:hover, .row:focus-within { background: var(--wash); }
.group { display: flex; align-items: baseline; gap: 8px; padding: 36px var(--pad) 8px;
         border-bottom: 1px solid var(--edge); font-size: 0.9375rem; font-weight: 600; }
.fold { margin: 0; border-bottom: 1px solid var(--rule); }
.fold > summary { display: block; padding: 12px var(--pad); }
.fold[open] > summary { border-bottom: 1px solid var(--rule); }
.fold .row:last-child { border-bottom: 0; }
.tick { align-self: start; padding: 4px 4px 4px 0; cursor: pointer; }
.who { font-weight: 600; color: var(--fg); overflow-wrap: anywhere; }
.src { color: var(--ink-2); overflow-wrap: anywhere; }
.txt, .reply { font-family: var(--read); font-size: 1rem; line-height: 1.5; color: var(--fg);
               white-space: pre-wrap; overflow-wrap: anywhere; }
.txt > *, .reply > * { margin: 0; }
.txt > * + *, .reply > * + * { margin-top: 0.75em; }
.txt a, .reply a, .from button.link { color: var(--dim, var(--accent)); text-decoration: underline; }
.txt code, .reply code { padding: 0 3px; border-radius: 3px; background: var(--band);
                         font: 0.9375rem var(--mono); }
.txt pre { margin-inline: 0; margin-bottom: 0; padding: 8px 12px; }
/* long mention text: four lines, then "Show more" */
.clamp { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 4; overflow: hidden; }
.ask { color: var(--dim, var(--accent)); }
.extra { margin-top: 4px; color: var(--ink-2); font-size: 0.8125rem; overflow-wrap: anywhere; }
/* time and actions on one line, flush right: "14:19 · Open · Follow up" */
.at { text-align: right; color: var(--ink-2); }
.at .when, .at a { white-space: nowrap; }
.at button.link { padding-block: 0; }
.panel { margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--rule); }
.panel .lab { display: block; margin-bottom: 6px; font-family: var(--ui); font-weight: 600; }
.panel .opt { margin-top: 10px; }
.btns { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 10px; }
.runs { margin: 12px 0 0; padding: 0; list-style: none; font-size: 0.8125rem; }
.runs li { padding: 8px 0; border-top: 1px solid var(--rule); overflow-wrap: anywhere; }
code.cmd { padding: 1px 4px; border-radius: 3px; background: var(--band); font: 0.8125rem var(--mono); }
/* where a follow-up's source link lands: outlined for a moment (static, so reduced motion keeps it) */
.jump { outline: 2px solid var(--accent); outline-offset: -2px; }
@media (width <= 1000px) { .row { grid-template-columns: 24px 110px 130px minmax(0, 1fr) 190px; } }
@media (width <= 640px) {  /* stacked record: sender and time, source and actions, then the text */
  .row { grid-template-columns: 24px minmax(0, 1fr) auto; gap: 2px 12px; }
  .row .tick { grid-area: 1 / 1; }
  .row .who { grid-area: 1 / 2; }
  .row .src { grid-area: 2 / 2; align-self: center; }
  .row .body { grid-area: 3 / 1 / auto / -1; }
  .at { display: contents; }
  .at .when { grid-area: 1 / 3; }
  .acts { grid-area: 2 / 3; }
  .acts > .sep:first-child { display: none; }
  .acts a, .at button.link { display: inline-block; padding-block: 8px; }
}

/* bot replies and follow-up threads: pages, not cards. The head line sits on a full-width band,
   so the start of each one shows when scrolling. */
.run { padding: 0 var(--pad) 24px; }
.run-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 14px;
            margin: 0 calc(-1 * var(--pad)) 6px; padding: 9px var(--pad); background: var(--band);
            border-top: 1px solid var(--rule); }
.run-head .tick { align-self: center; padding: 0; }
.run-head button.link { margin-left: auto; }
.reply { margin-top: 8px; }
.reply ul, .reply ol { padding-left: 1.4em; white-space: normal; }
.run > .panel { margin-top: 16px; }
/* follow-up turns read as a conversation: the question in the UI sans, the answer in the serif;
   a hairline between turns with more space above it than below */
.turn { margin-top: 8px; }
.turn + .turn { margin-top: 22px; padding-top: 10px; border-top: 1px solid var(--rule); }
.q { font-weight: 600; color: var(--fg); white-space: pre-wrap; overflow-wrap: anywhere; }
.q.quiet { font-weight: 400; color: var(--ink-2); }
details { margin-top: 8px; }
/* the disclosure marker is drawn (a border triangle that turns when open), not a glyph */
summary { display: inline-block; padding: 6px 0; color: var(--ink-2); cursor: pointer; list-style: none; }
summary::-webkit-details-marker { display: none; }
summary::before { content: ""; display: inline-block; margin-right: 8px; border-style: solid;
                  border-width: 4px 0 4px 6px; border-color: transparent transparent transparent currentColor;
                  transition: transform 150ms ease-out; }
details[open] > summary::before { transform: rotate(90deg); }
summary:hover { text-decoration: underline; text-underline-offset: 3px; }
.run details .row { padding: 12px 0; border-bottom: 0; border-top: 1px solid var(--rule); }
.run details .row:hover, .run details .row:focus-within { background: none; }
pre { margin: 0 var(--pad) 8px; padding: 14px 16px; background: var(--band); border-radius: 6px;
      font: 0.8125rem/1.55 var(--mono); white-space: pre-wrap; overflow-wrap: anywhere; }

/* activity: figures as text, table with hairline rows */
.counts { display: flex; flex-wrap: wrap; gap: 4px 32px; margin: 0; padding: 18px var(--pad) 0; }
.counts div { display: flex; align-items: baseline; gap: 6px; }
.counts dt { order: 2; color: var(--ink-2); }
.counts dd { margin: 0; font-weight: 600; }
.scroll { padding: 0 var(--pad); overflow-x: auto; }
table { width: 100%; border-collapse: collapse; }
th, td { padding: 9px 20px 9px 0; text-align: left; vertical-align: top;
         border-bottom: 1px solid var(--rule); }
th { color: var(--ink-2); white-space: nowrap; border-bottom-color: var(--edge); }
td:not(:last-child) { white-space: nowrap; }
th:last-child, td:last-child { width: 100%; overflow-wrap: anywhere; }
tbody tr { transition: background-color 150ms ease-out; }
tbody tr:hover { background: var(--wash); }

/* loading: skeleton lines in place of the content they stand for */
.skel { padding: 20px var(--pad); }
.skel i { display: block; height: 12px; margin: 0 0 14px; border-radius: 2px; background: var(--rule);
          animation: wait 1.4s ease-in-out infinite alternate; }
.skel i:nth-of-type(1) { width: 38%; } .skel i:nth-of-type(2) { width: 72%; }
.skel i:nth-of-type(3) { width: 55%; margin-bottom: 0; }
@keyframes wait { from { opacity: 1; } to { opacity: 0.45; } }
@media (prefers-reduced-motion: reduce) {
  *, *::before, .progress i { transition: none !important; }
  .skel i { animation: none; }
}
[hidden] { display: none !important; }
</style>
</head>
<body>
<h1 class="vh">Slack mention watch</h1>
<header id="jobs" aria-label="Bot status">
  <div class="skel" role="status"><span class="vh">Loading bot status…</span><i></i><i></i><i></i></div>
</header>
<p id="flash" role="status" aria-live="polite"></p>

<div class="tabs">
  <div role="tablist" aria-label="Views">
    <button role="tab" id="tab-notifications" aria-controls="panel-notifications">Notifications <span class="count num" id="count-notifications"></span></button>
    <button role="tab" id="tab-replies" aria-controls="panel-replies">Bot replies <span class="count num" id="count-replies"></span></button>
    <button role="tab" id="tab-followups" aria-controls="panel-followups">Follow-ups <span class="count num" id="count-followups"></span></button>
    <button role="tab" id="tab-activity" aria-controls="panel-activity">Activity <span class="count num" id="count-activity"></span></button>
    <button role="tab" id="tab-reviews" aria-controls="panel-reviews">Reviews <span class="count num" id="count-reviews"></span></button>
  </div>
  <span class="quiet small num" id="updated" aria-live="off">Loading…</span>
</div>

<section role="tabpanel" id="panel-notifications" aria-labelledby="tab-notifications" tabindex="0">
  <div class="bar" role="group" aria-label="Filters">
    <div class="fg">
      <label>Window
        <select id="win">
          <option value="1">Last hour</option><option value="24">Last 24 hours</option>
          <option value="168" selected>Last 7 days</option><option value="720">Last 30 days</option>
        </select>
      </label>
      <label><input type="checkbox" class="today"> Today only</label>
    </div>
    <button type="button" id="live">Fetch live from Slack</button>
  </div>
  <p class="result num"><span id="res-notifications" aria-live="polite"></span><button type="button" class="link reset" hidden>Reset filters</button></p>
  <pre id="live-out" hidden></pre>
  <div id="mentions"><div class="skel" role="status"><span class="vh">Loading mentions…</span><i></i><i></i><i></i></div></div>
</section>

<section role="tabpanel" id="panel-replies" aria-labelledby="tab-replies" tabindex="0" hidden>
  <div class="bar" role="group" aria-label="Filters">
    <div class="fg grow">
      <input type="search" id="q" placeholder="Search replies and mentions" aria-label="Search replies and mentions">
    </div>
    <div class="fg"><label><input type="checkbox" class="today"> Today only</label></div>
    <div class="fg">
      <label><input type="checkbox" id="silent"> Show silent runs</label>
      <label><input type="checkbox" id="hidedone"> Hide done</label>
    </div>
  </div>
  <p class="result num"><span id="res-replies" aria-live="polite"></span><button type="button" class="link reset" hidden>Reset filters</button></p>
  <div id="replies"><div class="skel" role="status"><span class="vh">Loading replies…</span><i></i><i></i><i></i></div></div>
</section>

<section role="tabpanel" id="panel-followups" aria-labelledby="tab-followups" tabindex="0" hidden>
  <div class="bar" role="group" aria-label="Filters">
    <div class="fg"><label><input type="checkbox" class="today"> Today only</label></div>
    <div class="fg"><label><input type="checkbox" id="hidedone-f"> Hide done</label></div>
  </div>
  <p class="result num"><span id="res-followups" aria-live="polite"></span><button type="button" class="link reset" hidden>Reset filters</button></p>
  <div id="followups"><div class="skel" role="status"><span class="vh">Loading follow-ups…</span><i></i><i></i><i></i></div></div>
</section>

<section role="tabpanel" id="panel-activity" aria-labelledby="tab-activity" tabindex="0" hidden>
  <div class="bar" role="group" aria-label="Filters">
    <div class="fg"><label><input type="checkbox" id="erronly"> Errors only</label></div>
  </div>
  <p class="result num"><span id="res-activity" aria-live="polite"></span><button type="button" class="link reset" hidden>Reset filters</button></p>
  <dl class="counts num" id="counts"></dl>
  <div id="activity"><div class="skel" role="status"><span class="vh">Loading activity…</span><i></i><i></i><i></i></div></div>
</section>

<section role="tabpanel" id="panel-reviews" aria-labelledby="tab-reviews" tabindex="0" hidden>
  <div id="reviews"><div class="skel" role="status"><span class="vh">Loading review sessions…</span><i></i><i></i><i></i></div></div>
</section>

<script nonce="__NONCE__">
'use strict';
// All data reaches the DOM through textContent / text nodes, never as markup.
const $ = id => document.getElementById(id);
const csrf = document.querySelector('meta[name=csrf]').content;
const TABS = ['notifications', 'replies', 'followups', 'activity', 'reviews'];
const OUTCOME = {nothing_new: 'Nothing new', sent: 'Sent', error: 'Error', missed: 'Missed'};
const TONE = {sent: 'ok', error: 'err', missed: 'hold', nothing_new: 'quiet'};
const DAY = new Intl.DateTimeFormat('en-GB', {weekday: 'short', day: 'numeric', month: 'short'});
const HM = new Intl.DateTimeFormat('en-GB', {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
const openRuns = new Set();
const shown = {};
let tab = 'notifications', replyLimit = 50;
// Every filter is kept across reloads in localStorage "smw-filters" (see the end of the script).
// "Today only" is one switch for Notifications, Bot replies and Follow-ups.
let todayOnly = false;
const midnight = () => new Date().setHours(0, 0, 0, 0);  // the browser's local day
const isToday = v => (v instanceof Date ? +v : Date.parse(v)) >= midnight();
// Triage state that must survive a repaint and the 30 s refresh: open follow-up panels and mention
// texts shown in full (by DOM id: a mention shows on both tabs), textarea drafts, sources with the
// thread box unticked and sources with a follow-up being sent (by triage key), open folds; uids
// gives DOM ids for keys.
const openPanels = new Set(), openTexts = new Set(), drafts = new Map(), noThread = new Set(), busy = new Set(),
  openFolds = new Set(), uids = new Map();
let mentionItems = null, replyData = null, followData = null;
let agent = {configured: false, label: ''}, asker = {configured: false, label: ''};

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === 'class') e.className = v; else e.setAttribute(k, v);
  }
  e.append(...kids.filter(k => k !== null && k !== undefined && k !== ''));
  return e;
}
// "Wed 25 Nov, 08:00" (the year only when it is not this year)
function when(v, timeOnlyToday) {
  if (!v) return '-';
  const d = v instanceof Date ? v : new Date(v), now = new Date();
  if (isNaN(d)) return String(v);
  if (timeOnlyToday && d.toDateString() === now.toDateString()) return HM.format(d);
  return DAY.format(d).replace(',', '') + (d.getFullYear() === now.getFullYear() ? '' : ' ' + d.getFullYear())
    + ', ' + HM.format(d);
}
// The date label of every row, run, follow-up and turn: "14:19" today, "Yesterday 14:19", else
// "Mon 30 Nov, 14:19". The full date and time stay in the title.
function stamp(v) {
  const d = v instanceof Date ? v : new Date(v || NaN);
  if (isNaN(d)) return el('span', {class: 'when'}, String(v || '-'));
  const days = Math.round((midnight() - new Date(d).setHours(0, 0, 0, 0)) / 86400000);
  return el('time', {class: 'when', datetime: d.toISOString(), title: when(d)},
    days === 0 ? HM.format(d) : days === 1 ? 'Yesterday ' + HM.format(d) : when(d));
}
const sep = () => el('span', {class: 'sep', 'aria-hidden': 'true'}, ' \u00b7 ');
const plural = (k, word) => k + ' ' + word + (k === 1 ? '' : 's');
async function api(path, opts) {
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || (r.status + ' ' + r.statusText));
  return data;
}
const post = (path, body) => api(path, {method: 'POST', body: JSON.stringify(body || {}),
  headers: {'X-CSRF-Token': csrf, 'Content-Type': 'application/json'}});
function flash(msg, bad) {
  $('flash').textContent = msg || '';
  $('flash').className = bad ? 'err' : '';
}
// Re-render a region only when its data changed, so a refresh never collapses or scrolls it.
function paint(id, key, build) {
  if (shown[id] === key) return;
  shown[id] = key;
  $(id).replaceChildren(...[].concat(build()));
  fit();
}
// "Show more" shows only where the four-line clamp really cuts a text (a hidden tab or a closed
// <details> has no height: its texts are measured when it opens).
function fit() {
  for (const t of document.querySelectorAll('.txt.clamp')) {
    if (t.clientHeight) t.nextSibling.hidden = t.scrollHeight <= t.clientHeight + 1;
  }
}
function fail(id, what, e) {
  shown[id] = null;
  $(id).replaceChildren(el('p', {class: 'note err', role: 'alert'},
    'Could not load ' + what + ': ' + e.message));
}
const empty = text => el('p', {class: 'note'}, text);
const count = (name, n) => { $('count-' + name).textContent = Number(n || 0).toLocaleString(); };

// --- header band: state sentence, controls, pause-progress rule
function left(ms) {
  const m = Math.floor(ms / 60000), d = Math.floor(m / 1440), h = Math.floor(m % 1440 / 60);
  if (m <= 0) return 'Resume is due';
  return (d ? d + (d === 1 ? ' day ' : ' days ') + h + ' h' : h ? h + ' h ' + m % 60 + ' min' : m + ' min')
    + ' left';
}
function tick() {  // elapsed share between paused-at and the scheduled resume
  for (const p of document.querySelectorAll('.progress')) {
    const from = +p.dataset.from, to = +p.dataset.to, now = Date.now();
    const pct = Math.max(0, Math.min(100, (now - from) / (to - from) * 100));
    p.firstChild.style.width = pct.toFixed(2) + '%';
    p.setAttribute('aria-valuenow', Math.round(pct));
    p.setAttribute('aria-valuetext', left(to - now));
    p.nextSibling.children[1].textContent = left(to - now);
  }
}
function jobRow(j) {
  const paused = !j.enabled || j.state === 'paused';
  const resume = j.scheduled_resume;
  const sentence = paused
    ? el('p', {class: 'sentence'}, el('span', {class: 'hold'}, 'Paused'),
        resume ? ' until ' + when(resume.run_at) : null)
    : el('p', {class: 'sentence'}, el('span', {class: 'ok'}, 'Running'),
        j.next_run_at ? ' \u00b7 next check ' + when(j.next_run_at, true) : null);  // never while paused
  const from = Date.parse(j.paused_at), to = resume ? Date.parse(resume.run_at) : NaN;
  const bar = paused && to > from;
  const meta = el('p', {class: 'meta num'},
    (paused && !bar && j.paused_at ? 'Paused since ' + when(j.paused_at) + ' \u00b7 ' : '')
    + (j.last_run_at ? 'Last check ' + when(j.last_run_at) + (j.last_status ? ' \u00b7 ' + j.last_status : '')
      : 'No check yet'));
  const btn = (label, action, getUntil, cls) => {
    const b = el('button', {type: 'button', class: cls || ''}, label);
    b.addEventListener('click', () => control(j, action, getUntil && getUntil(), b));
    return b;
  };
  const until = el('input', {type: 'datetime-local', 'aria-label': 'Pause ' + j.name + ' until'});
  const actions = el('div', {class: 'actions'},
    paused ? btn('Resume now', 'resume', null, 'primary') : btn('Pause', 'pause', null, 'primary'),
    until, btn('Pause until', 'pause_until', () => until.value),
    resume ? btn('Cancel scheduled resume', 'cancel_resume') : null);
  const head = el('div', {class: 'head'},
    el('div', null,
      el('h2', null, j.name, el('span', null, (j.schedule ? ' \u00b7 ' + j.schedule : '') + ' \u00b7 ' + j.id)),
      sentence, meta,
      j.last_error ? el('p', {class: 'meta err'}, 'Last error: ' + j.last_error) : null),
    actions);
  if (!bar) return el('div', {class: 'job plain'}, head);
  return el('div', {class: 'job'}, head,
    el('div', {class: 'progress', role: 'progressbar', 'aria-label': 'Pause elapsed', 'aria-valuemin': 0,
      'aria-valuemax': 100, 'data-from': from, 'data-to': to}, el('i')),
    el('div', {class: 'progress-l num'}, el('span', null, 'Paused ' + when(j.paused_at)), el('span'),
      el('span', null, 'Resumes ' + when(resume.run_at))));
}
async function control(j, action, until, button) {
  if (action === 'pause' && !confirm('Pause ' + j.name + '? New mentions are not triaged until it is resumed.')) return;
  if (action === 'pause_until') {
    if (!until) return flash('Pick a date and time first.', true);
    if (!confirm('Pause ' + j.name + ' until ' + when(until) + '?')) return;
  }
  button.disabled = true;
  try {
    const r = await post('/api/control', {job: j.id, action, until});
    flash(j.name + ': ' + r.message, !r.ok);
  } catch (e) {
    flash(j.name + ': ' + e.message, true);
  }
  button.disabled = false;
  loadStatus(true);
}
async function loadStatus(force) {
  // do not rebuild the row while the user is typing a date into it
  if (!force && document.activeElement && document.activeElement.matches('#jobs input')) return tick();
  try {
    const s = await api('/api/status');
    const a = s.followup_agent || {configured: false, label: ''}, q = s.ask_agent || {configured: false, label: ''};
    if (JSON.stringify([a, q]) !== JSON.stringify([agent, asker])) { agent = a; asker = q; repaint(); }
    paint('jobs', JSON.stringify(s.jobs), () => s.jobs.length ? s.jobs.map(jobRow) : empty(
      'No slack-mention cron job found. Create one (see SKILL.md) or start the dashboard with --job <id>.'));
    $('updated').textContent = 'Page refreshed ' + HM.format(new Date());
  } catch (e) {
    fail('jobs', 'bot status', e);
    $('updated').textContent = 'Page refresh failed ' + HM.format(new Date());
  }
  tick();
}

// --- notifications
function atDate(s) {  // "Fri 2026-11-20 15:11" as written by the digest script
  const m = /^\w{3} (\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d)$/.exec(s || '');
  return m ? new Date(+m[1], m[2] - 1, +m[3], +m[4], +m[5]) : null;
}
function at(s) {
  const d = atDate(s);
  return d ? when(d) : String(s || '-');
}
// Exact repeats (same sender, source, text and minute) become one row; every permalink stays.
function collapse(items) {
  const groups = new Map();
  for (const m of items) {
    const k = JSON.stringify([m.sender, m.channel, m.text, m.at]);
    if (groups.has(k)) groups.get(k).push(m); else groups.set(k, [m]);
  }
  return [...groups.values()];
}
const asksYou = g => g.some(x => /\?/.test(x.text || '') || !!x.review || /eyes/.test(x.reacted || ''));
// --- triage: the "dealt with" checkbox and the follow-up panel
const BLANK = {done: false, done_at: null, followup: false};
const tri = m => m.triage || BLANK;
const uid = k => uids.get(k) || uids.set(k, uids.size + 1).get(k);
const isDone = g => g.every(x => tri(x).done);
// The follow-ups of these sources, newest first (the order /api/followups gives).
const fusOf = keys => followData ? followData.items.filter(f => keys.includes(f.source_key)) : [];
const isFollow = g => !isDone(g) && (g.some(x => tri(x).followup) || fusOf(g.map(x => x.key)).some(f => !tri(f).done));
// Everything on the page that carries one of these triage keys: notifications, bot replies, the
// mentions inside them (a mention has the same key on both tabs) and follow-ups ("f:<id>").
const holders = keys => [...(mentionItems || []), ...(replyData ? replyData.items.flatMap(r => [r, ...r.mentions]) : []),
  ...(followData ? followData.items : [])].filter(x => keys.includes(x.key));
const repaint = () => { paintMentions(); paintReplies(); paintFollowups(); };
const reload = () => Promise.all([loadMentions(true), loadReplies(true), loadFollowups(true)]);
// A repaint replaces the focused control: put the focus (and a textarea's caret) back on its id.
function keepFocus(root, draw) {
  const a = document.activeElement, focus = a && $(root).contains(a) ? a.id : '';
  const caret = focus && a.matches('textarea') ? [a.selectionStart, a.selectionEnd] : null;
  draw();
  if (focus && $(focus) && document.activeElement !== $(focus)) {
    $(focus).focus();
    if (caret) $(focus).setSelectionRange(...caret);
  }
}
// Optimistic: the page changes at once; a failed save puts it back and says why.
async function saveTriage(keys, change, okMsg) {
  const old = new Map(holders(keys).map(x => [x, x.triage]));
  for (const x of old.keys()) x.triage = {...tri(x), ...change};
  repaint();
  let ok = true;
  try {
    const flipped = [];  // the server keeps a source and its follow-ups in step
    for (const key of keys) flipped.push(...((await post('/api/triage', {key, ...change})).changed || []));
    if ('done' in change) for (const x of holders(flipped)) x.triage = {...tri(x), done: change.done};
    repaint();
    flash(okMsg);
  } catch (e) {
    ok = false;
    for (const [x, t] of old) x.triage = t;
    repaint();
    flash('Could not save: ' + e.message, true);
  }
  await reload();
  return ok;
}
// One follow-up: "ask" is answered in the dashboard, "agent" starts or resumes a background session.
// The server answers at once; the result arrives through /api/followups.
async function send(key, mode) {
  if (busy.has(key)) return;
  busy.add(key);
  repaint();
  try {
    await post('/api/followup', {key, mode, question: drafts.get(key) || '', thread: !noThread.has(key)});
    drafts.delete(key);
    flash(mode === 'ask' ? 'Asked. The answer shows up under Follow-ups in about a minute.'
      : 'Sent to the agent. Its session shows up under Follow-ups.');
  } catch (e) {
    flash('Follow-up failed: ' + e.message, true);
  }
  busy.delete(key);
  await loadFollowups(true);
  repaint();
}
function resumeLine(cmd) {
  const code = el('code', {class: 'cmd'}, cmd);
  const copy = el('button', {type: 'button', class: 'link', 'aria-label': 'Copy resume command'}, 'Copy');
  copy.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(cmd);
      flash('Resume command copied.');
    } catch (e) {  // no clipboard access: select the command so one keystroke copies it
      getSelection().selectAllChildren(code);
      flash('Could not reach the clipboard. The command is selected: copy it with the keyboard.', true);
    }
  });
  return el('p', {class: 'extra'}, code, ' ', copy);
}
const STATUS = {running: 'quiet', answered: 'ok', started: 'ok', failed: 'err'};
const statusOf = f => f.running ? 'running' : String(f.status || '');
const statusWord = f => el('span', {class: 'caps ' + (STATUS[statusOf(f)] || 'quiet')}, statusOf(f));
// Switch to the tab that holds a triage key, scroll to its row and outline it for a moment.
async function jumpTo(key) {
  const [name, id] = key.startsWith('f:') ? ['followups', 'fup-' + key.slice(2)]
    : key.startsWith('run:') ? ['replies', 'run-' + uid(key)] : ['notifications', 'm-' + uid(key)];
  await show(name, false, true);
  const e = $(id);
  if (!e) return flash('That source is not on the page: it is older than what is loaded, or a filter hides it.', true);
  for (let d = e.closest('details'); d; d = d.parentElement.closest('details')) d.open = true;
  e.classList.add('jump');
  e.tabIndex = -1;
  e.focus({preventScroll: true});
  e.scrollIntoView({block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'});
  setTimeout(() => e.classList.remove('jump'), 2000);
}
function linkTo(key, text, label) {
  const b = el('button', {type: 'button', class: 'link', 'aria-label': label}, text);
  b.addEventListener('click', () => jumpTo(key));
  return b;
}
const DEFAULT_Q = 'Default instruction: work out what is being asked';
function recentItem(f) {
  const q = f.question || DEFAULT_Q;
  return el('li', null, el('span', {class: 'num'}, stamp(f.at)), ' \u00b7 ', statusWord(f), ' \u00b7 ',
    q.length > 80 ? q.slice(0, 79) + '\u2026' : q, ' \u00b7 ',
    linkTo(f.key, 'Open in Follow-ups', 'Open in Follow-ups: ' + q.slice(0, 60)));
}
// The follow-up panel, the same under a notification, a bot reply and a follow-up. key: the source.
function panel(id, keys) {
  const key = keys[0], sending = busy.has(key);
  const ta = el('textarea', {id: 'ta-' + id, rows: 3, maxlength: 4000,
    placeholder: 'Ask a question, or tell the agent what to do'});
  ta.value = drafts.get(key) || '';
  const thread = el('input', {type: 'checkbox', id: 'th-' + id});
  thread.checked = !noThread.has(key);
  thread.addEventListener('change', () => thread.checked ? noThread.delete(key) : noThread.add(key));
  const btn = (text, name, cls, mode) => {
    const b = el('button', {type: 'button', id: name + '-' + id, class: cls}, text);
    if (sending) b.setAttribute('aria-busy', 'true');
    b.addEventListener('click', () => send(key, mode));
    return b;
  };
  const ask = btn('Ask', 'fq', 'outline', 'ask'), go = btn('Send to agent', 'fa', 'primary', 'agent');
  const sync = () => {  // Ask needs a question; the agent has a default instruction for an empty one
    ask.disabled = sending || !asker.configured || !ta.value.trim();
    go.disabled = sending || !agent.configured;
  };
  ta.addEventListener('input', () => { drafts.set(key, ta.value); sync(); });
  sync();
  const recent = fusOf(keys).slice(0, 3);
  const name = !agent.label || agent.label.includes('.') ? 'coding-agent' : agent.label;  // not a script file name
  return el('div', {class: 'panel', id: 'fp-' + id},
    el('label', {class: 'lab', for: 'ta-' + id}, 'Your follow-up'), ta,
    el('label', {class: 'opt'}, thread, 'Include Slack thread and images'),
    el('div', {class: 'btns'}, ask, go),
    el('p', {class: 'extra'}, 'Ask answers here in about a minute. Send to agent starts a background ' + name
      + ' session you can resume.'),
    asker.configured ? null : el('p', {class: 'extra'},
      'Ask is off: put the claude CLI on PATH or set SLACK_DASHBOARD_ASK_CMD.'),
    agent.configured ? null : el('p', {class: 'extra'},
      'Send to agent is off: set SLACK_DASHBOARD_FOLLOWUP_CMD or SLACK_REVIEW_AGENT.'),
    recent.length ? el('ul', {class: 'runs', 'aria-label': 'Follow-ups on this, newest first'},
      ...recent.map(recentItem)) : null);
}
const MARKED = ['No longer marked as dealt with.', 'Marked as dealt with.'];
const MOVED = ['Moved back out of Done.', 'Marked as dealt with: moved to Done.'];
// The triage controls of one row. items: what the row stands for (a collapsed mention group, one
// bot reply or a thread of follow-ups); id: unique per place on the page; okMsg: [unticked, ticked];
// target: the keys the follow-up panel is about (default: the row's own).
function controls(id, items, label, okMsg, target) {
  const keys = items.map(x => x.key), open = openPanels.has(id);
  const cb = el('input', {type: 'checkbox', id: 'cb-' + id, 'aria-label': 'Dealt with: ' + label});
  cb.checked = isDone(items);  // a collapsed group ("sent twice") toggles every key in it
  cb.addEventListener('change', () => saveTriage(keys, {done: cb.checked}, okMsg[+cb.checked]));
  const more = el('button', {type: 'button', class: 'link', id: 'fu-' + id, 'aria-expanded': String(open)}, 'Follow up');
  more.addEventListener('click', () => {
    if (open) openPanels.delete(id); else openPanels.add(id);
    repaint();
    $(open ? 'fu-' + id : 'ta-' + id).focus();
  });
  return {tick: el('label', {class: 'tick'}, cb), more, panel: open ? panel(id, target || keys) : null};
}
// Slack message text as DOM nodes: ``` fences become mono blocks on the band tint, blank lines
// (any number) one paragraph break; links and `code` come from inline().
function slack(text) {
  return String(text).split('```').flatMap((part, i) => i % 2
    ? (part.trim() ? [el('pre', null, part.replace(/^\s*\n|\s+$/g, ''))] : [])
    : part.split(/\n\s*\n/).map(p => p.trim()).filter(Boolean).map(p => el('p', null, ...inline(p))));
}
// A mention's text, clamped to four lines until "Show more"; fit() hides the button on short texts.
function mentionText(id, text) {
  const open = openTexts.has(id);
  const txt = el('div', {class: 'txt' + (open ? '' : ' clamp'), id: 'tx-' + id}, ...slack(text || '(no text)'));
  const b = el('button', {type: 'button', class: 'link', id: 'sm-' + id, 'aria-controls': 'tx-' + id,
    'aria-expanded': String(open)}, open ? 'Show less' : 'Show more');
  b.hidden = !open;
  b.addEventListener('click', () => {
    const now = !openTexts.delete(id);
    if (now) openTexts.add(id);
    txt.classList.toggle('clamp', !now);
    b.setAttribute('aria-expanded', String(now));
    b.textContent = now ? 'Show less' : 'Show more';
  });
  return [txt, b];
}
// scope: 'n' on Notifications, the run's id prefix inside a bot reply (same keys, distinct DOM ids).
// plain: no "Asks you" marker (the row sits under the "Asks you" heading).
function mentionRow(g, scope, plain) {
  const m = g[0], n = g.length, label = m.sender + ', ' + at(m.at), id = scope + uid(m.key);
  const reacted = (g.find(x => x.reacted) || m).reacted, review = (g.find(x => x.review) || m).review;
  const links = g.filter(x => typeof x.permalink === 'string' && x.permalink.startsWith('https://'));
  const c = controls(id, g, label, scope === 'n' ? MOVED : MARKED);
  return el('article', {class: 'row' + (isDone(g) ? ' done' : ''), id: 'm-' + (scope === 'n' ? '' : scope) + uid(m.key)},
    c.tick,
    el('span', {class: 'who'}, m.sender), el('span', {class: 'src'}, m.channel),
    el('div', {class: 'body'},
      asksYou(g) && !plain ? el('p', {class: 'ask caps'}, 'Asks you') : null,
      ...mentionText(id, m.text),
      n > 1 ? el('p', {class: 'extra'}, n === 2 ? 'sent twice' : 'sent ' + n + ' times') : null,
      reacted ? el('p', {class: 'extra'}, 'Reacted: ' + reacted.replace(/:([\w+-]+):/g, '$1')) : null,
      review ? el('p', {class: 'extra mono'}, 'review: ' + review) : null,
      c.panel),
    el('span', {class: 'at num'}, stamp(atDate(m.at) || m.at), el('span', {class: 'acts'},
      ...links.flatMap((x, i) => [sep(), el('a', {href: x.permalink,
        target: '_blank', rel: 'noopener noreferrer', 'aria-label': 'Open in Slack: ' + label
        + (links.length > 1 ? ' (' + (i + 1) + ' of ' + links.length + ')' : '')},
        links.length > 1 ? 'Open ' + (i + 1) : 'Open')]), sep(), c.more)));
}
// Newest first in each group: "Follow up" (flagged, not done), what asks the owner something, the
// rest; bare "(no comment)" pings fold into one quiet line, dealt-with rows into "Done (n)".
function mentionGroups(items) {
  const sum = gs => gs.reduce((a, g) => a + g.length, 0);
  const head = (text, gs) => el('h3', {class: 'group'}, text, el('span', {class: 'count num'}, String(sum(gs))));
  const row = g => mentionRow(g, 'n');
  const fold = (name, text, gs) => {
    const d = el('details', {class: 'fold'}, el('summary', null, text), ...gs.map(row));
    d.open = openFolds.has(name);
    d.addEventListener('toggle', () => { if (d.open) openFolds.add(name); else openFolds.delete(name); fit(); });
    return d;
  };
  const groups = collapse(items).sort((a, b) => (b[0].at || '').slice(4).localeCompare((a[0].at || '').slice(4)));
  const done = groups.filter(isDone), follow = groups.filter(isFollow);
  const open = groups.filter(g => !isDone(g) && !isFollow(g));
  const ask = open.filter(asksYou), rest = open.filter(g => !asksYou(g));
  const bare = rest.filter(g => g[0].text === '(no comment)'), other = rest.filter(g => g[0].text !== '(no comment)');
  const out = follow.length ? [head('Follow up', follow), ...follow.map(row)] : [];
  out.push(head('Asks you', ask));
  out.push(...(ask.length ? ask.map(g => mentionRow(g, 'n', true)) : [empty('Nothing is asking you in this window.')]));
  if (rest.length) out.push(head('Everything else', rest), ...other.map(row));
  if (bare.length) {
    const n = sum(bare);
    out.push(fold('bare', n + (n === 1 ? ' notification' : ' notifications') + ' with no comment', bare));
  }
  if (done.length) out.push(fold('done', 'Done (' + sum(done) + ')', done));
  return out;
}
function paintMentions() {
  if (!mentionItems) return;
  count('notifications', mentionItems.length);
  const items = todayOnly ? mentionItems.filter(m => { const d = atDate(m.at); return d && isToday(d); }) : mentionItems;
  result('notifications', items.length, mentionItems.length, 'mention',
    [$('win').selectedOptions[0].textContent.toLowerCase(), todayOnly && 'today only']);
  keepFocus('mentions', () => paint('mentions', JSON.stringify([items, todayOnly, midnight(), agent, asker, followData, [...openPanels], [...busy]]),
    () => items.length ? mentionGroups(items)
      : todayOnly ? empty('Nothing today yet.')
      : empty('No mentions reached the bot in this window (' + $('win').selectedOptions[0].textContent.toLowerCase()
        + '). "Fetch live from Slack" asks Slack directly.')));
}
async function loadMentions(force) {
  // the timed refresh never rebuilds the list under a note being typed
  if (!force && document.activeElement && document.activeElement.matches('#mentions textarea')) return;
  try {
    // "Today only" keeps a window shorter than a day; a longer one always reaches back to midnight
    const win = +$('win').value;
    const hours = todayOnly && win >= 24 ? Math.max(win, Math.ceil((Date.now() - midnight()) / 3600000)) : win;
    mentionItems = (await api('/api/mentions?hours=' + hours)).items;
    paintMentions();
  } catch (e) { fail('mentions', 'mentions', e); }
}
async function fetchLive() {
  const b = $('live'), out = $('live-out');
  b.disabled = true; b.setAttribute('aria-busy', 'true'); b.textContent = 'Fetching from Slack…';
  out.hidden = false; out.textContent = 'Asking Slack. This can take up to two minutes.';
  try {
    const r = await post('/api/live?hours=' + $('win').value);
    out.textContent = (r.exit ? 'exit ' + r.exit + '\n' : '') + (r.output || '(no output)');
  } catch (e) {
    out.textContent = 'Live fetch failed: ' + e.message;
  }
  b.disabled = false; b.removeAttribute('aria-busy'); b.textContent = 'Fetch live from Slack';
}

// --- bot replies
// ponytail: wording heuristic on the first line only; a real flag needs the run status from the API
const looksFailed = s => /fail(ed|ure)|error|traceback|exception/i.test((s || '').trim().split('\n', 1)[0]);
// Light markdown for bot replies, built as DOM nodes (no innerHTML, so reply text can never become
// markup): blank-line paragraphs, "- "/"* "/"1. " lists, `code`, **bold**, bare https:// links. A
// leading "[CRON_FAILURE]"-style tag is dropped (looksFailed already flags it). Anything else is text.
function inline(s) {
  const out = [], link = (href, text) => el('a', {href, target: '_blank', rel: 'noopener noreferrer'}, text);
  const re = /<(https:\/\/[^|>\s]+)(?:\|([^>\n]*))?>|`([^`\n]+)`|\*\*([^*\n]+)\*\*|(https:\/\/[^\s<>()|]*[^\s<>()|.,;:!?'"])/g;
  let i = 0, m;
  while ((m = re.exec(s))) {
    out.push(s.slice(i, m.index), m[1] ? link(m[1], m[2] || m[1]) : m[3] !== undefined ? el('code', null, m[3])
      : m[4] !== undefined ? el('strong', null, m[4]) : link(m[5], m[5]));
    i = re.lastIndex;
  }
  out.push(s.slice(i));
  return out;
}
function markdown(text) {
  const blocks = [];
  for (const para of text.replace(/^\s*\[[A-Z][A-Z0-9_]*\]\s*/, '').split(/\n[ \t]*\n/)) {
    let list = null, lines = [];
    const flush = () => {
      const t = lines.join('\n').trim();
      if (t) blocks.push(el('p', null, ...inline(t)));
      lines = [];
    };
    for (const line of para.split('\n')) {
      const m = /^\s*(?:[-*]|(\d+)\.)\s+(.*)$/.exec(line), kind = m && (m[1] ? 'OL' : 'UL');
      if (m) {
        flush();
        if (!list || list.tagName !== kind) blocks.push(list = el(kind.toLowerCase()));
        list.append(el('li', null, ...inline(m[2])));
      } else if (list && /^\s+\S/.test(line)) {
        list.lastChild.append(' ', ...inline(line.trim()));  // wrapped list item
      } else {
        list = null;
        lines.push(line);
      }
    }
    flush();
  }
  return blocks;
}
function runCard(r) {
  const n = r.mentions.length, id = 'r' + uid(r.key);
  const c = controls(id, [r], 'bot reply, ' + when(r.started_at), MARKED);
  const who = [...new Set(r.mentions.map(m => m.sender))];
  const d = el('details', null, el('summary', null, plural(n, 'mention') + ': '
    + who.slice(0, 4).join(', ') + (who.length > 4 ? ' and ' + (who.length - 4) + ' more' : '')),
    ...collapse(r.mentions).map(g => mentionRow(g, id + '-')));
  d.open = openRuns.has(r.session_id);
  d.addEventListener('toggle', () => {
    if (d.open) openRuns.add(r.session_id); else openRuns.delete(r.session_id);
    fit();
  });
  return el('article', {class: 'run' + (tri(r).done ? ' done' : ''), id: 'run-' + uid(r.key)},
    el('div', {class: 'run-head'}, c.tick, el('span', {class: 'who num'}, stamp(r.started_at)),
      el('span', {class: 'quiet'}, r.model || 'model unknown'),
      r.silent ? el('span', {class: 'caps quiet'}, 'Silent') : null,
      looksFailed(r.reply) ? el('span', {class: 'caps err'}, 'Error') : null, c.more),
    r.silent ? null : el('div', {class: 'reply'}, ...(r.reply ? markdown(r.reply) : [el('p', null,
      '(no reply recorded for this run)')])),
    c.panel,
    n ? d : el('p', {class: 'extra'}, 'No mention blocks in this run.'));
}
function paintReplies() {
  if (!replyData) return;
  const d = replyData, silent = $('silent').checked, hide = $('hidedone').checked;
  const base = todayOnly ? d.items.filter(r => isToday(r.started_at)) : d.items;
  const items = base.filter(r => (silent || !r.silent) && !(hide && tri(r).done));
  const nSilent = silent ? 0 : base.filter(r => r.silent).length, nOlder = d.total - d.items.length;
  result('replies', items.length, d.total, 'run', [d.q && 'matching "' + d.q + '"', todayOnly && 'today only',
    nSilent && nSilent + ' silent hidden', hide && 'done hidden', nOlder && nOlder + ' older not loaded']);
  keepFocus('replies', () => paint('replies', JSON.stringify([d, silent, hide, todayOnly, midnight(), agent, asker, followData, [...openPanels], [...busy]]), () => {
    if (!d.total) return empty(d.q ? 'No run matches "' + d.q + '".' : 'The bot has not replied yet: no cron run has woken the model.');
    const more = el('button', {type: 'button'}, 'Show older runs');
    more.addEventListener('click', () => { replyLimit += 50; loadReplies(true); });
    return [...(items.length || !todayOnly ? items.map(runCard) : [empty('Nothing today yet.')]),
      d.total > d.items.length ? el('p', {class: 'note'}, more) : null]
      .filter(Boolean);
  }));
}
async function loadReplies(force) {
  // the timed refresh never rebuilds the list under a note being typed
  if (!force && document.activeElement && document.activeElement.matches('#replies textarea')) return;
  const q = $('q').value.trim();
  try {
    const d = await api('/api/replies?limit=' + replyLimit + '&q=' + encodeURIComponent(q));
    // "Today only": runs come newest first, so load until the oldest one is from before midnight
    const last = d.items[d.items.length - 1];
    if (todayOnly && last && isToday(last.started_at) && d.items.length < d.total && replyLimit < 500) {
      replyLimit = Math.min(500, replyLimit + 50);
      return loadReplies(force);
    }
    if (!q) count('replies', d.total);
    replyData = {...d, q};
    paintReplies();
  } catch (e) { fail('replies', 'bot replies', e); }
}

// --- follow-ups: every Ask and every agent session, grouped into threads, each linked back to
// what it is about
const parentOf = (f, byId) => String(f.source_key || '').startsWith('f:') ? byId.get(f.source_key.slice(2)) : null;
// The follow-up a chain started from (the server's root_key): its source_key is the root source.
function rootOf(f, byId) {
  for (let p, i = 0; i < 50 && (p = parentOf(f, byId)); i++) f = p;  // 50 guards a bad store
  return f;
}
// Threads newest activity first, each a list of turns newest first. A thread is one session; a
// follow-up without a session joins its parent follow-up's thread (so Ask chains group too).
function fuThreads(items) {
  const byId = new Map(items.map(f => [f.id, f])), threads = new Map();
  const tid = (f, depth) => {
    if (f.session) return 's:' + f.session;
    const p = depth < 50 && parentOf(f, byId);  // the server only links to older ones; 50 guards a bad store
    return p ? tid(p, depth + 1) : 'r:' + f.id;
  };
  for (const f of items) {
    const t = tid(f, 0);
    if (!threads.has(t)) threads.set(t, []);
    threads.get(t).push(f);
  }
  return {byId, threads: [...threads.values()]};
}
// What Slack context went along with a follow-up, as one line ('' when nothing is known yet).
function ctxOf(f) {
  const x = f.context;
  return !x ? '' : x.thread === null ? x.note || ''
    : 'thread: ' + plural(x.thread, 'message') + ', ' + plural(x.images, 'image') + (x.note ? ' \u00b7 ' + x.note : '');
}
// One turn. head: its own "14:22 · answered" line (threads of several turns; a single turn has it
// in the thread head). ctx: its own context line (when the turns of the thread differ in it).
function fuTurn(f, head, mixed, ctx) {
  return el('div', {class: 'turn', id: 'fup-' + f.id},
    head ? el('p', {class: 'extra num'}, stamp(f.at), ' \u00b7 ' + statusOf(f)
      + (mixed ? ' \u00b7 ' + (f.mode === 'ask' ? 'Ask' : 'Agent') : '')) : null,
    el('p', {class: f.question ? 'q' : 'q quiet'}, f.question || DEFAULT_Q),
    ctx ? el('p', {class: 'extra'}, ctxOf(f)) : null,
    f.status === 'failed' && f.message ? el('p', {class: 'extra err'}, f.message) : null,
    f.answer ? el('div', {class: 'reply'}, ...markdown(f.answer)) : null);
}
function fuThread(turns, byId) {
  const newest = turns[0], oldest = turns[turns.length - 1];
  // panel state hangs on the oldest turn's id: it never changes while the thread grows
  const c = controls('f' + oldest.id, turns, 'follow-up thread, ' + when(newest.at), MARKED, [newest.key]);
  const root = rootOf(oldest, byId);
  const ask = turns.some(f => f.mode === 'ask'), agentTurn = turns.some(f => f.mode !== 'ask');
  const session = (turns.find(f => f.session) || {}).session, resume = (turns.find(f => f.resume) || {}).resume;
  const ctxs = [...new Set(turns.map(ctxOf))], many = turns.length > 1;
  const label = root.source_label || 'its source';
  return el('article', {class: 'run' + (isDone(turns) ? ' done' : ''), id: 'fth-' + oldest.id},
    el('div', {class: 'run-head'}, c.tick,
      el('span', {class: 'caps ' + (ask && !agentTurn ? 'ask' : 'quiet')}, ask && agentTurn ? 'Mixed' : ask ? 'Ask' : 'Agent'),
      el('span', {class: 'who num'}, stamp(newest.at)),
      statusWord({running: turns.some(f => f.running), status: newest.status}),
      turns.length > 1 ? el('span', {class: 'quiet num'}, turns.length + ' turns') : null, c.more),
    el('p', {class: 'extra from'}, 'From ', linkTo(root.source_key, label, 'Go to the source: ' + label),
      ctxs.length === 1 && ctxs[0] ? ' \u00b7 ' + ctxs[0] : null),
    session && !resume ? el('p', {class: 'extra'}, 'Session ', el('span', {class: 'mono'}, session)) : null,
    resume ? resumeLine(resume) : null,
    ...[...turns].reverse().map(f => fuTurn(f, many, ask && agentTurn, ctxs.length > 1)),
    c.panel);
}
function paintFollowups() {
  if (!followData) return;
  const all = followData.items, hide = $('hidedone-f').checked, {byId, threads} = fuThreads(all);
  const shown = threads.filter(t => !(hide && isDone(t)) && (!todayOnly || t.some(f => isToday(f.at))));
  count('followups', threads.filter(t => !isDone(t)).length);
  result('followups', shown.length, threads.length, 'thread', [hide && 'done hidden', todayOnly && 'today only']);
  keepFocus('followups', () => paint('followups', JSON.stringify([all, hide, todayOnly, midnight(), agent, asker, [...openPanels], [...busy]]),
    () => !all.length ? empty('No follow-ups yet. "Follow up" on a notification or a bot reply starts one.')
      : shown.length ? shown.map(t => fuThread(t, byId)) : empty(todayOnly ? 'Nothing today yet.' : 'Every follow-up is done.')));
}
async function loadFollowups(force) {
  // the timed refresh never rebuilds a list under a follow-up being typed
  if (!force && document.activeElement && document.activeElement.matches('textarea')) return;
  try {
    const d = await api('/api/followups');
    for (const f of d.items) {  // a follow-up is ticked like any row: key "f:<id>"
      f.key = 'f:' + f.id;
      f.triage = {done: !!f.done, done_at: f.done_at};
    }
    followData = d;
    repaint();  // panels on the other tabs list them too; paint() skips what did not change
  } catch (e) { fail('followups', 'follow-ups', e); }
}

// --- activity
async function loadActivity() {
  const errOnly = $('erronly').checked;
  try {
    const d = await api('/api/activity');
    count('activity', Object.values(d.counts).reduce((a, b) => a + b, 0));
    paint('counts', JSON.stringify(d.counts), () => Object.keys(OUTCOME).map(k =>
      el('div', null, el('dt', null, OUTCOME[k]), el('dd', null, Number(d.counts[k] || 0).toLocaleString()))));
    const items = errOnly ? d.items.filter(i => i.outcome === 'error') : d.items;
    result('activity', items.length, d.items.length, 'run', [errOnly && 'errors only']);
    paint('activity', JSON.stringify([items, errOnly]), () => {
      if (!items.length) return empty(errOnly ? 'No errors in the last ' + d.items.length + ' runs.' : 'No runs recorded yet.');
      const row = i => el('tr', null, el('td', {class: 'num'}, when(i.claimed_at)),
        el('td', {class: 'num'}, when(i.finished_at)),
        el('td', {class: TONE[i.outcome] || ''}, OUTCOME[i.outcome] || String(i.outcome)),
        el('td', {class: 'quiet'}, String(i.status || '-')), el('td', {class: 'err'}, i.error ? String(i.error) : ''));
      return el('div', {class: 'scroll'}, el('table', null,
        el('thead', null, el('tr', null, ...['Claimed', 'Finished', 'Outcome', 'Status', 'Error'].map(
          h => el('th', {scope: 'col'}, h)))),
        el('tbody', null, ...items.map(row))));
    });
  } catch (e) { fail('activity', 'activity', e); }
}

// --- reviews
async function loadReviews() {
  try {
    const d = await api('/api/reviews');
    count('reviews', d.rows.length);
    paint('reviews', JSON.stringify(d), () => {
      if (!d.rows.length) return empty(d.note || 'No review sessions.');
      const cols = Object.keys(d.rows[0]);
      return el('div', {class: 'scroll'}, el('table', null,
        el('thead', null, el('tr', null, ...cols.map(c => el('th', {scope: 'col'}, c)))),
        el('tbody', null, ...d.rows.map(r => el('tr', null, ...cols.map(
          c => el('td', {class: c === 'RESUME' || c === 'SESSION' ? 'mono' : ''}, String(r[c] ?? ''))))))));
    });
  } catch (e) { fail('reviews', 'review sessions', e); }
}

// --- tabs (state in the URL hash, arrow keys move between them)
const LOAD = {notifications: loadMentions, replies: loadReplies, followups: loadFollowups, activity: loadActivity,
  reviews: loadReviews};
function show(name, focus, force) {
  tab = TABS.includes(name) ? name : 'notifications';
  for (const t of TABS) {
    const on = t === tab;
    $('tab-' + t).setAttribute('aria-selected', on);
    $('tab-' + t).tabIndex = on ? 0 : -1;
    $('panel-' + t).hidden = !on;
  }
  if (focus) $('tab-' + tab).focus();
  if (location.hash !== '#' + tab) history.replaceState(null, '', '#' + tab);
  saveFilters();
  shown.mentions = shown.replies = shown.followups = null;  // redraw: a draft typed on another tab shows here too
  return LOAD[tab](force);
}
TABS.forEach((t, i) => {
  $('tab-' + t).addEventListener('click', () => show(t));
  $('tab-' + t).addEventListener('keydown', e => {
    const to = {ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: TABS.length - 1}[e.key];
    if (to === undefined) return;
    e.preventDefault();
    show(TABS[(to + TABS.length) % TABS.length], true);
  });
});
addEventListener('hashchange', () => show(location.hash.slice(1)));
$('win').addEventListener('change', loadMentions);
$('live').addEventListener('click', fetchLive);
$('silent').addEventListener('change', loadReplies);
$('hidedone').addEventListener('change', paintReplies);
$('hidedone-f').addEventListener('change', paintFollowups);

// --- filters: every option survives a reload. One versioned JSON value; storage may be absent.
const DEFAULTS = {win: '168', silent: false, hidedone: false, 'hidedone-f': false, erronly: false, q: ''};
const FILTER_IDS = Object.keys(DEFAULTS);
const val = c => c.type === 'checkbox' ? c.checked : c.value;
const put = (c, v) => { if (c.type === 'checkbox') c.checked = v; else c.value = v; };
function saveFilters() {
  try {
    localStorage.setItem('smw-filters', JSON.stringify(
      {v: 1, tab, today: todayOnly, ...Object.fromEntries(FILTER_IDS.map(id => [id, val($(id))]))}));
    localStorage.removeItem('smw-today');
  } catch (e) { /* this page only */ }
}
function applyToday(on) {
  todayOnly = on;
  for (const c of document.querySelectorAll('.today')) c.checked = on;
}
// The line under the filter bar: how much is shown and what is applied, in words.
function result(name, n, total, noun, applied) {
  const text = 'Showing ' + n + ' of ' + plural(total, noun) + applied.filter(Boolean).map(a => ' · ' + a).join('');
  if ($('res-' + name).textContent !== text) $('res-' + name).textContent = text;
  const changed = todayOnly || FILTER_IDS.some(id => val($(id)) !== DEFAULTS[id]);
  for (const b of document.querySelectorAll('.reset')) b.hidden = !changed;
}
function resetFilters(e) {
  for (const id of FILTER_IDS) put($(id), DEFAULTS[id]);
  applyToday(false);
  try { localStorage.removeItem('smw-filters'); } catch (err) { /* nothing was kept */ }
  e.target.closest('section').querySelector('.bar input, .bar select').focus();  // the button hides
  loadMentions(true); loadReplies(true); paintFollowups(); loadActivity();
}
let saved = {};
try {
  const s = JSON.parse(localStorage.getItem('smw-filters'));
  if (s && s.v === 1) saved = s;
  else if (localStorage.getItem('smw-today') === '1') saved = {today: true};  // the key before 2.13.1
} catch (e) { /* no storage or not JSON: defaults */ }
for (const id of FILTER_IDS) put($(id), typeof saved[id] === typeof DEFAULTS[id] ? saved[id] : DEFAULTS[id]);
if ($('win').selectedIndex < 0) $('win').value = DEFAULTS.win;
applyToday(saved.today === true);
for (const c of document.querySelectorAll('.today')) {
  c.addEventListener('change', () => {
    applyToday(c.checked); saveFilters();
    loadMentions(true); loadReplies(true); paintFollowups();
  });
}
for (const b of document.querySelectorAll('.bar')) b.addEventListener('input', saveFilters);
for (const b of document.querySelectorAll('.reset')) b.addEventListener('click', resetFilters);
$('erronly').addEventListener('change', loadActivity);
addEventListener('resize', fit);
let typing;
$('q').addEventListener('input', () => { clearTimeout(typing); typing = setTimeout(loadReplies, 250); });

loadStatus();
show(location.hash.slice(1) || saved.tab);  // the hash wins; filters are already applied
for (const t of TABS) if (t !== tab) LOAD[t]();  // once, for the tab counts
setInterval(() => { loadStatus(); LOAD[tab](); if (tab !== 'followups') loadFollowups(); }, 30000);  // never the live fetch
setInterval(() => { if (followData && followData.items.some(f => f.running)) loadFollowups(); }, 3000);
</script>
</body>
</html>
"""


if __name__ == "__main__":
    sys.exit(main())
