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
from files.slack.com). Every SQLite open is read-only. When a notification or a bot reply names an
agent session, the read-only sessions hook (SLACK_DASHBOARD_SESSIONS_CMD, default
`review_spawn.py --sessions --json`) is run for the status of those sessions. The watcher's state
file (SLACK_MENTION_STATE_FILE) is only read, for its catch-up records ("While you were away");
"What's waiting?" on a paused job runs the read-only `watch_mentions.py --since <paused at> --dms`,
on a click only.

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
ICONS = {"/apple-touch-icon.png": "apple-touch-icon.png",  # route -> file here, drawn by make_icons.py
         "/favicon.ico": "favicon.png"}  # browsers ask for this name on their own; a PNG is fine
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")  # ids end up in a file name and a bash script
HEAD = re.compile(r"### Mention \d+ -- (.*) -- from (.*) at (\w{3} \d{4}-\d\d-\d\d \d\d:\d\d)$")
AWAY = re.compile(r"AWAY: (.+?) -> (.+?) \((.+?)\)$")  # line 2 of a catch-up digest
KIND_DM = re.compile(r"Kind: direct message \((\d+) unanswered\)$")
# any other `Kind: <what>` line (e.g. `Kind: Jira review on your ticket`, from a digest add-on)
KIND = re.compile(r"Kind: (.{1,80})$")
MAX_HOURS = 24 * 90
NOTE_MAX, HOOK_TIMEOUT, ASK_TIMEOUT = 4000, 90, 180  # chars, seconds, seconds
RETENTION_DAYS, RETENTION_EVERY, PRUNE_TIMEOUT = 14, 6 * 3600, 120  # days, seconds, seconds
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


def watcher_state_path():
    """The watcher's state file; the dashboard only ever reads it."""
    return Path(os.path.expanduser(
        cfg("SLACK_MENTION_STATE_FILE") or home() / "scripts" / ".slack-mention-watch.json"))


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
            "retention": {**RETENTION, "days": retention_days()},
            "away": away_status(ids),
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

# An agent session named in a notification block or a bot reply: the resume command (canonical,
# anywhere on the line), else a spawn line "review: <id> (...)" / "omp fix: resumed <id> (...)".
RESUME_RE = re.compile(r"--resume ([A-Za-z0-9_-]{8,})")
SPAWN_RE = re.compile(r"(?:omp )?(review|fix|support|followup): (?:resumed |busy )?"
                      r"([0-9a-f]{8}-[0-9a-f-]{20,}|[A-Za-z0-9_-]{8,}(?= \())")
SESSIONS_TIMEOUT, SESSIONS_TTL = 20, 25  # seconds: the sessions hook; its answer is kept that long
LOG_BYTES = 64 * 2 ** 20  # a session log above this is not read for its final report


def find_sessions(text):
    """[{id, kind}] of the sessions a text names, in order, one per id. One session per line: the
    id after `--resume`, else the one of a spawn line. kind: the word before the colon of a
    spawn line, "agent" when only resume commands name the session. Skipped / failed / dry-run
    lines carry no id."""
    out = {}
    for line in str(text or "").splitlines():
        spawn, resume = SPAWN_RE.match(line), RESUME_RE.search(line)
        sid = resume[1] if resume else spawn[2] if spawn else None
        if sid and out.get(sid, "agent") == "agent":
            out[sid] = spawn[1] if spawn else "agent"
    return [{"id": sid, "kind": kind} for sid, kind in out.items()]


def kind_label(kind):
    return "agent" if kind == "agent" else f"omp {kind}"


def reply_label(started_at):
    at = datetime.fromisoformat(started_at)
    return f"bot reply, {at:%a} {at.day} {at:%b %H:%M}"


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
                   "reacted": "", "review": "", "dm": 0, "block": line}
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
            elif KIND_DM.match(line):  # a DM conversation: how many messages wait for an answer
                cur["dm"] = int(KIND_DM.match(line)[1])
            elif k := KIND.match(line):  # shown as a chip; a review of the owner's work asks them
                cur["kind"] = k[1].strip()
    for cur in out:
        cur["block"] = cur["block"].rstrip()
    return out


def retention_days():
    """SLACK_DASHBOARD_RETENTION_DAYS: days of notifications, bot replies and follow-ups kept;
    0 = off. Unset or not a whole number >= 0: the default."""
    raw = str(cfg("SLACK_DASHBOARD_RETENTION_DAYS") or "").strip()
    return int(raw) if raw.isdigit() else RETENTION_DAYS


def retention_cutoff():
    """Epoch seconds before which nothing is shown or kept, 0 when retention is off."""
    days = retention_days()
    return time.time() - days * 86400 if days else 0


# --- away catch-up: what the watcher recorded on its first tick after a pause ------------------

def catchups():
    """The watcher's catch-up records inside the retention window, oldest first. A missing or
    malformed state file is no catch-up: the page never fails on it."""
    try:
        recs = json.loads(watcher_state_path().read_text())["catchups"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    cutoff = retention_cutoff()

    def num(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

    return [r for r in recs if isinstance(r, dict) and num(r.get("from")) and num(r.get("to"))
            and r["to"] >= cutoff] if isinstance(recs, list) else []


def away_key(rec):
    """The triage key that dismisses the banner of one catch-up."""
    return f"away:{rec['to']!r}"


def _iso(ts):
    return datetime.fromtimestamp(float(ts)).astimezone().isoformat(timespec="seconds")


def window(rec):
    return {"from": _iso(rec["from"]), "to": _iso(rec["to"]),
            "duration": _wm().duration(rec["to"] - rec["from"])}


def away_line(text):
    """(from, to, duration) of the AWAY line under the header of a catch-up digest, as printed;
    None for an ordinary run. Like parse_mentions it never reads past the script output."""
    started = False
    for line in str(text or "").splitlines():
        if not started:
            started = line.startswith("NEW MENTIONS:")
            continue
        m = AWAY.match(line)
        if m or line.startswith("### ") or line.strip() == "```":
            return m and m.groups()
    return None


def slack_key(link):
    """`<channel id>:<ts>` of a permalink: how the watcher keys the items of a catch-up."""
    m = PERMALINK.match(str(link or ""))
    return m and f"{m[1]}:{int(m[2]) // 10 ** 6}.{int(m[2]) % 10 ** 6:06d}"


AWAY_SHOWN = 24 * 3600  # seconds after its window ended that the header still names a catch-up


def away_status(ids=None):
    """The newest catch-up for /api/status, None when there is none. `notifications`: what the
    dashboard has of it (see mentions(away=True)); `open`: those not done. `retired`: the header
    no longer names it, because every notification of it is done or its window ended more than
    AWAY_SHOWN seconds ago (the "Away" scope and the "While away" chips stay)."""
    recs = catchups()
    if not recs:
        return None
    rec, key = recs[-1], away_key(recs[-1])
    items = mentions(None, ids=ids, away=True)["items"]
    open_ = sum(1 for m in items if not (m["triage"] or {}).get("done"))
    return {**window(rec), "key": key,
            **{k: rec[k] if isinstance(rec.get(k), int) else 0 for k in ("mentions", "dms")},
            "notifications": len(items), "open": open_,
            "dismissed": bool(load_triage().get(key, {}).get("done")),
            "retired": bool(items and not open_) or time.time() - rec["to"] > AWAY_SHOWN}


def _runs(job_id, ids, since=0):
    """Cron sessions that woke the LLM for the picked job(s), newest first; never older than the
    retention window. A run whose input has an AWAY line is a catch-up run (`away`: its window);
    a mention is `away` when it belongs to the newest catch-up: its run carried the AWAY line of
    that window, or the watcher recorded its key."""
    recs = catchups()
    newest = _wm().when(recs[-1]["to"]) if recs else None
    keys = recs[-1].get("keys") if recs else None
    keys = set(keys) if isinstance(keys, list) else set()
    since = max(since, retention_cutoff())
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
            mentions_, away = parse_mentions(user), away_line(user)
            for m in mentions_:
                m["sessions"] = find_sessions(m["block"])
                m["away"] = bool(away and away[1] == newest) or slack_key(m["permalink"]) in keys
            out.append({"session_id": sid, "job": job, "model": model,
                        "started_at": datetime.fromtimestamp(float(started or 0)).astimezone()
                        .isoformat(),
                        "silent": reply == "[SILENT]", "reply": reply,
                        "away": away and {"from": _at_iso(away[0]), "to": _at_iso(away[1]),
                                          "duration": away[2]},
                        "sessions": find_sessions(reply), "mentions": mentions_})
    return out


def replies(job_id=None, q="", limit=50, offset=0, ids=None, hours=None):
    """One page of the runs in the scope. `total`: the runs that match `q`; `open`: the tab badge,
    the runs of the scope that said something and are not done, whatever the search."""
    runs = _runs(job_id, ids, time.time() - float(hours) * 3600 if hours else 0)
    store = load_triage()
    open_ = sum(1 for r in runs if not r["silent"]
                and not (store.get("run:" + r["session_id"]) or {}).get("done"))
    q = (q or "").strip().lower()
    if q:
        runs = [r for r in runs
                if q in "\n".join([r["reply"], *(m["text"] for m in r["mentions"])]).lower()]
    items = runs[offset:offset + limit]
    for r in items:  # a run is keyed "run:<session id>"; its mentions as on Notifications
        r["key"] = "run:" + r["session_id"]
        r["triage"] = store.get(r["key"])
        for m in r["mentions"]:
            m["key"] = mention_key(m)
            m["triage"] = store.get(m["key"])
    return {"items": items, "total": len(runs), "open": open_}


def _when(at):
    try:
        return datetime.strptime(at[4:], "%Y-%m-%d %H:%M")
    except ValueError:
        return datetime.min


def _at_iso(at):
    """A digest time ("Fri 2026-11-06 10:20", local) as ISO-8601; unparsable text stays as is."""
    d = _when(at)
    return at if d == datetime.min else d.astimezone().isoformat(timespec="seconds")


def mentions(job_id=None, hours=24, ids=None, now=None, away=False):
    """The mentions the bot was given in the last `hours`, newest first. away: only those of the
    newest catch-up, whatever the hours."""
    since = (time.time() if now is None else now) - float(hours) * 3600
    if away:
        recs = catchups()
        if not recs:
            return {"items": []}
        since = recs[-1]["to"] - 60  # its tick started at `to`; the run that got it, after that
    seen, items, store = set(), [], load_triage()
    for run in _runs(job_id, ids, since):
        for m in run["mentions"]:
            key = mention_key(m)
            if key not in seen:  # newest run wins: it carries the latest Reacted/review lines
                seen.add(key)
                if m["away"] or not away:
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


def newest(e):
    """Epoch seconds of the latest activity on a triage entry or follow-up, None if undated."""
    stamps = []
    for k in ("at", "updated_at", "done_at"):
        try:
            stamps.append(datetime.fromisoformat(e[k]).timestamp())
        except (KeyError, TypeError, ValueError):
            pass
    return max(stamps, default=None)


def save_store(items, fus):
    """Atomic (temp file + os.replace), mode 600, never through a symlink. Drops entries and
    follow-ups with no activity inside the retention window and all but the FOLLOWUPS_MAX newest
    follow-ups; a dropped follow-up's downloaded images go with it. Returns how many follow-ups
    were dropped."""
    cutoff = retention_cutoff()

    def keep(e):
        t = newest(e)
        return t is None or t >= cutoff

    newest_first = sorted((fid for fid in fus if keep(fus[fid])),
                          key=lambda fid: str(fus[fid].get("at")), reverse=True)
    kept = set(newest_first[:FOLLOWUPS_MAX])
    for fid in fus:
        if fid not in kept and FID.fullmatch(fid):
            shutil.rmtree(files_dir() / fid, ignore_errors=True)
    path = triage_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")  # one writer at a time (TRIAGE_LOCK)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        os.fchmod(fd, 0o600)
        json.dump({"version": 1, "items": {k: e for k, e in items.items() if keep(e)},
                   "followups": {fid: fus[fid] for fid in newest_first[:FOLLOWUPS_MAX]}}, f, indent=1)
    os.replace(tmp, path)
    return len(fus) - len(kept)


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
    answer appended to the block; for "s:<agent session id>" (an auto thread) the first source
    that names the session. None when nothing carries the key."""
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
    if key.startswith("s:"):
        d = detect(ids).get(key[2:])
        t = d and next(filter(None, (_target(k, ids, fus) for k in d["sources"])), None)
        return t and {**t, "label": f"{kind_label(d['kind'])} {key[2:10]}"}
    if key.startswith("run:"):
        r = next((r for r in _runs(None, ids) if r["session_id"] == key[4:]), None)
        if r is None:
            return None
        links = [m["permalink"] for m in r["mentions"] if m["permalink"].startswith("https://")]
        return {"permalink": links[0] if links else "", "channel": "bot reply",
                "sender": r["job"] or "bot", "at": r["started_at"], "links": links,
                "label": reply_label(r["started_at"]),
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
    its threads (follow-ups, and auto threads "s:<session id>"): ticking a source ticks every
    thread under it; ticking the last open thread of a source ticks the source. An auto thread
    is itself the source of the follow-ups sent on it. Unticking only unticks the key itself.
    `changed` lists every key whose done value this call flipped. "away:<to>" dismisses the
    banner of a recorded catch-up: only "dealt with", nothing hangs under it."""
    if any(v is not None and not isinstance(v, bool) for v in (done, followup)):
        raise BadRequest("done and followup must be true or false")
    _check_note(note)
    if done is None and note is None and followup is None:
        raise BadRequest("nothing to change")
    is_fu = isinstance(key, str) and key.startswith("f:")
    is_auto = isinstance(key, str) and key.startswith("s:")
    is_away = isinstance(key, str) and key.startswith("away:")
    # a follow-up, an auto thread or a catch-up banner: only "dealt with"
    if (is_fu or is_auto or is_away) and (done is None or note is not None or followup is not None):
        raise BadRequest("unknown key")
    if is_away and key not in map(away_key, catchups()):
        raise BadRequest("unknown key")
    found = detect(ids) if (done or is_auto) and not is_away else {}
    autos = {"s:" + sid: d["sources"] for sid, d in found.items()}
    # a key is accepted only if the store has it or a mention / bot reply / current auto thread
    # carries it: no arbitrary key spam
    if is_auto and key not in autos or not (is_fu or is_auto or is_away) and not (
            isinstance(key, str) and key in load_triage()) and _target(key, ids) is None:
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
            def under(root):
                return [fid for fid in fus if root_key("f:" + fid, fus) == root]

            def tick(k):  # a source or an auto thread takes along what hangs under it
                changed.extend("f:" + fid for fid in under(k) if _mark(fus[fid], True))
                for a, srcs in autos.items():
                    if k in srcs:
                        if _mark(entry(a), True):
                            changed.append(a)
                        tick(a)

            def closed(src):  # every follow-up and auto thread of a source is done
                return all(fus[fid].get("done") for fid in under(src)) and all(
                    items.get(a, {}).get("done") for a, srcs in autos.items() if src in srcs)

            top = key
            if is_fu:  # the last open follow-up of a source (or of an auto thread) ticks it
                top = root_key(key, fus)
                if isinstance(top, str) and top and not top.startswith("f:") and closed(top) \
                        and _mark(entry(top), True):
                    changed.append(top)
                else:
                    top = None
            else:
                tick(key)
            for src in autos.get(top, ()):  # the last open auto thread of a source ticks it
                if closed(src) and _mark(entry(src), True):
                    changed.append(src)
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
    lines, images, errors, gaps, seen = [], [], [], [], set()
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
            msgs, gap = wm.replies(token, m[1], root)
            images += [f for r in msgs for f in r.get("files") or [] if isinstance(f, dict)
                       and str(f.get("mimetype") or "").startswith("image/")]
            for r in wm.root_and_latest(msgs, MSGS_MAX):
                who = (r.get("user") and name(r["user"])) or r.get("username") \
                    or (r.get("bot_profile") or {}).get("name") or "bot"
                text = wm.render_text(r.get("text") or "", name, 2000, unescape=True)
                lines.append(f"{who} ({wm.when(r['ts'])}): {text}")
            if gap and msgs:  # on the last message: the cuts below drop the oldest text first
                lines[-1] += f"\n    ({gap})"
                gaps.append(gap)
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
             "note": "; ".join(notes + gaps[:1] + [SCOPE_NOTE] * refused)}, "\n\n".join(parts))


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
        # resume: the session of an auto thread; else the newest agent session on this source;
        # a follow-up of an agent follow-up continues that one
        session = key[2:] if key.startswith("s:") else next(
            (f["session"] for f in [fus.get(key[2:], {}) if key.startswith("f:") else {}, *mine]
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


# --- sessions named in notifications and bot replies: auto threads -----------------------------

def detect(ids=None):
    """{agent session id: {"kind", "sources": [triage keys], "labels": [how each source reads],
    "at": newest naming run}} over every mention block and bot reply the watched jobs have."""
    out = {}
    try:
        runs = _runs(None, ids)
    except BadRequest:  # no watched job
        return out
    for r in reversed(runs):  # oldest first: sources in the order they named the session
        named = [(mention_key(m), f"{m['sender']}, {m['channel']}", m["sessions"])
                 for m in r["mentions"]]
        named.append(("run:" + r["session_id"], reply_label(r["started_at"]), r["sessions"]))
        for key, label, found in named:
            for s in found:
                d = out.setdefault(s["id"], {"kind": "agent", "sources": [], "labels": []})
                d["at"] = r["started_at"]
                if d["kind"] == "agent":
                    d["kind"] = s["kind"]
                if key not in d["sources"]:
                    d["sources"].append(key)
                    d["labels"].append(label)
    return out


def sessions_cmd():
    """argv of the sessions hook: SLACK_DASHBOARD_SESSIONS_CMD, else the bundled session table."""
    return _argv("SLACK_DASHBOARD_SESSIONS_CMD") or [
        sys.executable, str(HERE / "review_spawn.py"), "--sessions", "--json"]


SESSIONS = {}  # "last": (argv, time, answer) of the newest sessions hook call
REPORTS = {}  # log path -> ((size, mtime), final report). ponytail: never pruned, one per session


def hook_sessions():
    """({session id: its entry}, "" or why the hook failed). One run of the sessions hook (argv
    list, no shell, no stdin; stdout is one JSON object {"sessions": [...]}), kept for
    SESSIONS_TTL seconds: one call per page refresh at most."""
    argv, now = sessions_cmd(), time.time()
    last = SESSIONS.get("last")
    if last and last[0] == argv and 0 <= now - last[1] < SESSIONS_TTL:
        return last[2]
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=SESSIONS_TIMEOUT,
                           env={**os.environ, "HERMES_DOTENV": str(dotenv_path())})
        if r.returncode != 0:
            raise OSError((r.stderr.strip() or f"exit {r.returncode}")[-200:])
        try:
            rows = json.loads(r.stdout)["sessions"]
            out = ({s["session"]: s for s in rows
                    if isinstance(s, dict) and isinstance(s.get("session"), str)}, "")
        except (ValueError, KeyError, TypeError):
            raise OSError("bad JSON") from None
    except subprocess.TimeoutExpired:
        out = ({}, f"sessions hook failed: no answer in {SESSIONS_TIMEOUT} s")
    except OSError as e:
        out = ({}, f"sessions hook failed: {e}")
    SESSIONS["last"] = (argv, now, out)
    return out


def _report(path):
    """The final report in a log the sessions hook names: an absolute path to a regular file of
    at most LOG_BYTES, else "". Parsed once per (size, mtime)."""
    try:
        if not (isinstance(path, str) and os.path.isabs(path) and os.path.isfile(path)):
            return ""
        st = os.stat(path)
    except OSError:
        return ""
    if st.st_size > LOG_BYTES:
        return ""
    sig = (st.st_size, st.st_mtime_ns)
    if REPORTS.get(path, (None,))[0] != sig:
        REPORTS[path] = (sig, final_report(path)[0][:ANSWER_MAX])
    return REPORTS[path][1]


def auto_threads(ids=None, store=None):
    """(one "auto" item per session named in a notification or bot reply, "" or the hook's
    failure). Status, targets, resume command and final report come from the sessions hook; a
    session it does not know (or a failed hook) is built from the text alone, status "unknown".
    The hook only runs when the text names a session."""
    found = detect(ids)
    if not found:
        return [], ""
    known, note = hook_sessions()
    store = load_triage() if store is None else store
    out = []
    for sid, d in found.items():
        h = known.get(sid) or {}

        def text(k):
            return h[k] if isinstance(h.get(k), str) and h[k] else None

        try:
            at = datetime.fromisoformat(text("last_run") or "").isoformat()
        except ValueError:
            at = d["at"]
        running, e = h.get("running") is True, store.get("s:" + sid) or {}
        targets, runs = h.get("targets"), h.get("runs")
        out.append({
            "id": "s:" + sid, "kind": "auto", "mode": "auto", "session": sid, "at": at,
            "auto_kind": d["kind"] if d["kind"] != "agent" else text("kind") or "agent",
            "agent": text("agent"), "runs": runs if type(runs) is int else None,
            "targets": [t for t in targets if isinstance(t, str)] if isinstance(targets, list) else [],
            "sources": d["sources"], "source_labels": d["labels"], "source_key": d["sources"][0],
            "source_label": d["labels"][0], "question": "", "context": None, "message": "",
            "status": "running" if running else "idle" if h else "unknown", "running": running,
            "resume": text("resume"), "answer": "" if running else _report(h.get("log")),
            "done": bool(e.get("done")), "done_at": e.get("done_at")})
    return out, note


def followups(ids=None):
    """{items: every follow-up (`kind` "followup") and every auto thread (`kind` "auto", id
    "s:<session id>") newest first, each with `running`; open: how many are not done; note: only
    when the sessions hook failed}. Settles what has finished since the last call: a follow-up
    left "running" by a dashboard that stopped fails; an agent whose process is gone gets its
    final report, cached in the store."""
    (store, fus), now, fixes = load_store(), time.time(), {}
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
    autos, note = auto_threads(ids, store)
    mine = [{**f, "kind": "followup", "running": f.get("status") == "running" or (
        f.get("mode") == "agent" and f.get("status") == "started" and _alive(f.get("pid")))}
        for f in fus.values()]
    # reversed first: two follow-ups in the same second keep the later one on top (stable sort);
    # nothing with its newest activity before the retention window, saved or not
    cutoff = retention_cutoff()
    items = sorted((f for f in reversed(mine + autos) if (newest(f) or cutoff) >= cutoff),
                   key=lambda f: str(f.get("at")), reverse=True)
    return {"items": items, "open": sum(not f.get("done") for f in items),
            **({"note": note} if note else {})}


# --- run activity ------------------------------------------------------------------------------

def classify(status_, outcome):
    if status_ in ("failed", "unknown"):
        return "error"
    if status_ == "missed":
        return "missed"
    if status_ == "completed" and outcome in ("delivered", "suppressed"):
        return "sent" if outcome == "delivered" else "nothing_new"
    return status_


def activity(job_id=None, limit=200, ids=None, hours=None):
    """The newest `limit` runs and the counts by outcome. `total`: every run on record (the tally
    names it: "200 of 987"); `errors`: the tab badge, the runs that ended in an error in the last
    `hours` (None: ever)."""
    job_ids = [j["id"] for j in _pick(job_id, ids)]
    where = f"job_id IN ({','.join('?' * len(job_ids))})"
    counts = {"nothing_new": 0, "sent": 0, "error": 0, "missed": 0}
    items, recs, total, errors = [], catchups(), 0, 0
    since = time.time() - float(hours) * 3600 if hours else 0

    def away(claimed, finished):
        """The window of the catch-up whose tick started inside this run, else None.
        ponytail: by time only; two watched jobs ticking in the same second both get it."""
        try:
            a = datetime.fromisoformat(claimed).timestamp()
            b = datetime.fromisoformat(finished).timestamp() if finished else a + STALE
        except (TypeError, ValueError):
            return None
        return next((window(r) for r in reversed(recs) if a - 1 <= r["to"] <= b), None)

    with _db("executions.db") as c:
        if c is not None and job_ids:
            for st, outcome, n in c.execute(
                    f"SELECT status, delivery_outcome, COUNT(*) FROM executions WHERE {where}"
                    " GROUP BY status, delivery_outcome", job_ids):
                kind = classify(st, outcome)
                total += n
                if kind in counts:
                    counts[kind] += n
            for (claimed,) in c.execute(f"SELECT claimed_at FROM executions WHERE {where}"
                                        " AND status IN ('failed', 'unknown')", job_ids):
                try:
                    errors += datetime.fromisoformat(claimed).timestamp() >= since
                except (TypeError, ValueError):  # undated: counted only without a scope
                    errors += not since
            items = [{"id": i, "status": st, "claimed_at": claimed, "finished_at": finished,
                      "outcome": classify(st, outcome), "error": error,
                      "away": away(claimed, finished) if recs else None}
                     for i, st, claimed, finished, error, outcome in c.execute(
                         "SELECT id, status, claimed_at, finished_at, error, delivery_outcome"
                         f" FROM executions WHERE {where} ORDER BY claimed_at DESC LIMIT ?",
                         [*job_ids, limit])]
    return {"items": items, "counts": counts, "total": total, "errors": errors}


# --- review sessions and live fetch (sibling scripts, as subprocesses) -------------------------

def reviews():
    """The review session table as rows. `running`: the tab badge; `setup`: nothing recorded yet,
    the page says how to switch the review agent on."""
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
        return {"rows": [], "running": 0, "setup": True,
                "note": "No review sessions recorded. The background review agent is"
                        " opt-in (SLACK_REVIEW_AGENT)."}
    return {"rows": rows, "running": sum(r.get("STATUS") == "running" for r in rows)}


def _hours(value, default=None):
    try:
        h = float(default if value is None else value)
    except (TypeError, ValueError):
        raise BadRequest("hours must be a number") from None
    if not (math.isfinite(h) and 0 < h <= MAX_HOURS):
        raise BadRequest(f"hours must be above 0 and at most {MAX_HOURS}")
    return h


def _watcher(*args):
    """One read-only run of watch_mentions.py (argv list, no shell, never the watcher state)."""
    argv = [sys.executable, str(HERE / "watch_mentions.py"), *args]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return {"output": "Timed out after 120 s.", "exit": -1}
    return {"output": r.stdout or r.stderr, "exit": r.returncode}


def live(hours):
    """Ask Slack directly: `watch_mentions.py --recent N`."""
    return _watcher("--recent", f"{_hours(hours):g}")


def waiting(job_id, ids=None):
    """What is waiting while a job is paused: `watch_mentions.py --since <paused_at> --dms`."""
    if not job_id:
        raise BadRequest("unknown job")
    try:
        since = datetime.fromisoformat(str(_pick(job_id, ids)[0].get("paused_at"))).timestamp()
    except ValueError:
        raise BadRequest("this job is not paused") from None
    return _watcher("--since", f"{since:.0f}", "--dms")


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


# --- retention: nothing older than SLACK_DASHBOARD_RETENTION_DAYS is shown or kept --------------

RETENTION = {"last_run": None, "sessions_deleted": None, "followups_deleted": None, "error": None}
PRUNED = re.compile(r"Pruned (\d+) session")


def prune_sessions(days, ids=None, run=None):
    """Delete the watched jobs' cron sessions older than `days` through the Hermes CLI (the
    dashboard itself opens state.db read-only): one `hermes sessions prune` per watched job name,
    argv list, no shell. The title filter is "<job name> · ", the prefix Hermes gives a cron
    session, so no other job matches. `run` replaces subprocess.run (tests). Returns (sessions
    deleted, None or the errors); one failing job does not stop the others."""
    deleted, errors = 0, []
    names = dict.fromkeys(str(j["name"]) for j in watched_jobs(load_jobs(), ids) if j.get("name"))
    for name in names if days else ():
        argv = [hermes_bin(), "sessions", "prune", "--older-than", f"{days}d", "--source", "cron",
                "--title", f"{name} \u00b7 ", "--yes"]
        try:
            r = (run or subprocess.run)(argv, capture_output=True, text=True, timeout=PRUNE_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as e:
            errors.append(f"{name}: {e}")
            continue
        out = f"{r.stdout or ''}{r.stderr or ''}".strip()
        m = PRUNED.search(out)
        if r.returncode == 0 and (m or out.startswith("No sessions match")):
            deleted += int(m.group(1)) if m else 0
        else:
            errors.append(f"{name}: {out[:300] or f'exit {r.returncode}'}")
    return deleted, "; ".join(errors) or None


def run_retention(ids=None, run=None):
    """One clean-up: the watched jobs' old sessions, then the triage store (only when it exists).
    Records the result in RETENTION (shown by /api/status) and the dashboard log."""
    days, sessions, dropped, error = retention_days(), 0, 0, None
    if days:
        sessions, error = prune_sessions(days, ids, run)
        try:
            with TRIAGE_LOCK:
                if triage_path().exists():
                    dropped = save_store(*load_store())
        except OSError as e:
            error = "; ".join(filter(None, [error, f"triage store: {e}"]))
    RETENTION.update(last_run=_now(), sessions_deleted=sessions, followups_deleted=dropped, error=error)
    print((f"retention ({days} days): {sessions} sessions and {dropped} follow-ups deleted"
           if days else "retention off") + (f"; error: {error}" if error else ""), flush=True)
    return {**RETENTION, "days": days}


def start_retention(stop, ids=None, run=None):
    """run_retention now and then every RETENTION_EVERY seconds until `stop` is set, in a daemon
    thread: the page never waits on it."""
    def loop():
        while True:
            try:
                run_retention(ids, run)
            except Exception as e:  # the next round still runs
                RETENTION.update(last_run=_now(), error=f"{type(e).__name__}: {e}")
                print(f"retention failed: {RETENTION['error']}", flush=True)
            if stop.wait(RETENTION_EVERY):
                return
    t = threading.Thread(target=loop, name="retention", daemon=True)
    t.start()
    return t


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
        data = (body if isinstance(body, bytes) else
                body.encode() if isinstance(body, str) else json.dumps(body).encode())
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
        # a page of another site may link to our page, not call the api (a GET can start a
        # process); only browsers send this header
        if url.path.startswith("/api/") and any(v not in ("same-origin", "none")
                                                for v in self.headers.get_all("Sec-Fetch-Site") or ()):
            return self._send(403, {"error": "forbidden"})
        q = parse_qs(url.query)
        ids = self.server.job_ids
        job = q.get("job", [None])[0]
        try:
            if post:
                return self._post(url.path, q, ids)
            if url.path == "/":
                csp = ("default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; "
                       f"connect-src 'self'; script-src 'nonce-{self.server.nonce}'; base-uri 'none'; "
                       "form-action 'none'; frame-ancestors 'none'")
                page = PAGE.replace("__CSRF__", self.server.token).replace(
                    "__NONCE__", self.server.nonce)
                # the phone gate (dashboard_remote.py) names its mode here. It only hides controls on
                # the page; what a mode may do is enforced by the gate.
                mode = self.headers.get("X-Dashboard-Remote")
                if mode in ("view", "full"):
                    page = page.replace('<html lang="en">', f'<html lang="en" data-remote="{mode}">', 1)
                return self._send(200, page, "text/html; charset=utf-8",
                                  (("Content-Security-Policy", csp),
                                   ("Referrer-Policy", "no-referrer")))
            if url.path in ICONS:
                return self._send(200, (HERE / ICONS[url.path]).read_bytes(), "image/png")
            if url.path == "/api/status":
                return self._send(200, status(ids))
            if url.path == "/api/replies":
                hours = q.get("hours", [None])[0]
                return self._send(200, replies(job, q.get("q", [""])[0],
                                               _int(q, "limit", 50, 1, 500),
                                               _int(q, "offset", 0, 0, 10 ** 9), ids,
                                               None if hours is None else _hours(hours)))
            if url.path == "/api/mentions":
                return self._send(200, mentions(job, _hours(q.get("hours", [None])[0], 24), ids,
                                                away=q.get("away", [""])[0] == "1"))
            if url.path == "/api/activity":
                hours = q.get("hours", [None])[0]
                return self._send(200, activity(job, _int(q, "limit", 200, 1, 2000), ids,
                                                None if hours is None else _hours(hours)))
            if url.path == "/api/reviews":
                return self._send(200, reviews())
            if url.path == "/api/followups":
                return self._send(200, followups(ids))
            return self._send(404, {"error": "not found"})
        except BadRequest as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:  # shown by the page as an explicit error state
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})

    def _post(self, path, q, ids):
        if path == "/api/live":
            return self._send(200, live(q.get("hours", [None])[0]))
        if path == "/api/waiting":
            return self._send(200, waiting(q.get("job", [None])[0], ids))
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


class Server(ThreadingHTTPServer):
    request_queue_size = 256  # the default of 5 drops connections in a burst


def make_server(port=8090, job_ids=None):
    srv = Server(("127.0.0.1", port), Handler)  # loopback only, by design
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
    wstate = watcher_state_path()
    lines.append(f"watcher state:  {_tilde(wstate)} ({'found' if wstate.exists() else 'MISSING'})")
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
    start_retention(threading.Event(), args.job)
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
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="csrf" content="__CSRF__">
<meta name="color-scheme" content="light dark">
<title>Slack mention watch</title>
<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">
<link rel="icon" type="image/png" sizes="32x32" href="/favicon.ico">
<style>
/* Indigo dusk: cool matte grounds, inked in colour. The grounds stay cool grey / slate graphite; colour encodes meaning
   (state, source, sender) through small tinted chips, pills and avatars, never through large fills.
   A role is an ink (--x: text, outline) and a soft tint (--x-t: background). Every ink is WCAG AA
   (>= 4.5:1) on its own tint and on paper, band and wash; --ink is >= 4.5:1 on every tint and
   --ink-2 on --mute-t. --edge (control outlines) and --track (pause rule) are >= 3:1 on the band.
   The filled controls (--fill, --follow-fill) are deliberately deep in dark mode so a button is
   never the brightest area of the page. DESIGN.md lists the computed ratios: re-check them when
   changing a value. */
:root {
  color-scheme: light dark;
  --paper: #ebedf1; --band: #e2e4e9; --wash: #dadde2; --rule: #cccfd5; --edge: #787c84;
  --ink: #23262e; --ink-2: #535660; --accent: #4149a8; --accent-hi: #363c93; --on-accent: #f0f2f7;
  --fill: var(--accent); --fill-hi: var(--accent-hi); --on-fill: var(--on-accent); --track: #757981;
  --ask: #764c12; --follow: #873460; --ok: #246540; --err: #91312f; --info: #116171;
  --accent-t: #d3daf7; --ask-t: #edd7c0; --follow-t: #f1d1df; --ok-t: #c8e4d0; --err-t: #f5d2ce;
  --info-t: #bfe3ec; --mute-t: #d2d5db;
  --follow-fill: var(--follow); --follow-fill-hi: #742952;
  --pad: max(48px, env(safe-area-inset-left), env(safe-area-inset-right));
  --ui: -apple-system, BlinkMacSystemFont, "Helvetica Neue", sans-serif;
  --read: Charter, "Iowan Old Style", Georgia, serif;
  --mono: ui-monospace, Menlo, Consolas, monospace;
}
@media (prefers-color-scheme: dark) {
  :root {
    --paper: #24262c; --band: #2b2e35; --wash: #31343c; --rule: #3e4149; --edge: #7e818c;
    --ink: #d5d7de; --ink-2: #a9acb6; --accent: #acb9fb; --accent-hi: #c1ccff; --on-accent: #1d1f25;
    --fill: #3d468c; --fill-hi: #414a92; --on-fill: var(--ink); --track: #7c808a;
    --ask: #e1b581; --follow: #e8a8c5; --ok: #91cea6; --err: #f0a9a2; --info: #7acce0;
    --accent-t: #373c52; --ask-t: #4b3926; --follow-t: #4d3440; --ok-t: #2c4334; --err-t: #503532;
    --info-t: #22434a; --mute-t: #3c3e45;
    --follow-fill: #753556; --follow-fill-hi: #7b385a;
  }
}
@media (width <= 640px) {
  :root { --pad: max(16px, env(safe-area-inset-left), env(safe-area-inset-right)); }
}
* { box-sizing: border-box; }
/* scroll-padding: a row scrolled to (keyboard focus, a jump) clears the sticky filter bar */
html { scrollbar-color: var(--edge) var(--paper); scroll-padding: 128px 0 64px; }
@media (width <= 640px) { html { scroll-padding-top: 188px; } }  /* the bar is three rows there */
/* overflow-wrap is inherited: no long name, model or command can widen the page past the viewport */
body { margin: 0; padding: 0 0 calc(96px + env(safe-area-inset-bottom)); background: var(--paper); color: var(--ink);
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
/* --dim / --dim-t are set inside a done row or run only: there every marker, link, chip, pill and
   avatar recedes to the secondary ink on the grey tint, so open work stands out */
.hold { color: var(--dim, var(--ask)); } .ok { color: var(--dim, var(--ok)); }
.err { color: var(--dim, var(--err)); }
/* tones: a tint and its ink. Chips (status words), pills (sources), avatars (senders), counts and
   toggle chips take one; without a tone they are the grey tint with the secondary ink */
.t-accent { --t: var(--accent-t); --i: var(--accent); } .t-ask { --t: var(--ask-t); --i: var(--ask); }
.t-follow { --t: var(--follow-t); --i: var(--follow); } .t-ok { --t: var(--ok-t); --i: var(--ok); }
.t-err { --t: var(--err-t); --i: var(--err); } .t-info { --t: var(--info-t); --i: var(--info); }
.chip, .pill, .av, .count { background: var(--dim-t, var(--t, var(--mute-t)));
                            color: var(--dim, var(--i, var(--ink-2))); }
.chip, .pill, .count { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 0.75rem;
                       font-weight: 600; line-height: 1.5; white-space: nowrap; }
.chip { display: inline-flex; align-items: center; gap: 5px; letter-spacing: 0.04em;
        text-transform: uppercase; }
/* AUTO: a session the watcher started on its own. The follow rose with a 1px ring in its ink,
   so it reads apart from AGENT without a new colour. A session link is a chip that keeps its case. */
.t-auto { --t: var(--follow-t); --i: var(--follow); }
.chip.t-auto { box-shadow: inset 0 0 0 1px currentColor; }
a.chip { letter-spacing: 0; text-transform: none; }
.links { margin-top: 6px; }
.extra a { color: var(--dim, var(--accent)); text-decoration: underline; }
.pill { min-width: 0; overflow: hidden; text-overflow: ellipsis; }  /* a long channel name is cut */
.count { min-width: 1.75em; margin-left: 2px; text-align: center; }
.count:empty { display: none; }
.av { display: inline-grid; flex: none; place-items: center; width: 24px; height: 24px;
      border-radius: 50%; font-size: 0.6875rem; font-weight: 600; line-height: 1; vertical-align: middle; }
summary .av { margin: 0 4px 0 6px; }
/* a drawn dot before a state: 6px in a chip, 10px in the header sentence; .live pulses */
.live::before, .state::before { content: ""; display: inline-block; flex: none; width: 6px; height: 6px;
                                border-radius: 50%; background: currentColor; }
.state::before { width: 10px; height: 10px; margin-right: 10px; }
.live::before { animation: pulse 1.6s ease-in-out infinite; }
svg.ic { flex: none; width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 1.5;
         stroke-linecap: round; stroke-linejoin: round; }
a { color: var(--accent); text-decoration: none; text-underline-offset: 3px; }
a:hover, a:focus-visible { text-decoration: underline; }

button, input, textarea { font: inherit; color: var(--ink); }
button, input[type=datetime-local], input[type=search] {
  min-height: 36px; padding: 6px 14px; background: var(--paper); border: 1px solid var(--edge);
  border-radius: 6px; transition: background-color 150ms ease-out, border-color 150ms ease-out,
                                  color 150ms ease-out, box-shadow 150ms ease-out; }
button { cursor: pointer; }
/* hover and press take the tint of the control's role: accent unless the control says otherwise */
button:hover:not(:disabled), button:active:not(:disabled) { background: var(--accent-t);
                                                            border-color: var(--accent); }
input:hover { background: var(--wash); }
button:disabled { opacity: 0.55; cursor: not-allowed; }
button[aria-busy=true] { cursor: progress; }
button.primary { background: var(--fill); border-color: var(--fill); color: var(--on-fill);
                 font-weight: 600; }
button.primary:hover:not(:disabled), button.primary:active:not(:disabled) {
  background: var(--fill-hi); border-color: var(--fill-hi); }
/* the follow-up panel: "Ask" is an outline on the info tint; "Send to agent" starts an agent
   session, so it is the rose fill and the panel's one filled control */
button.outline, button.outline:hover:not(:disabled), button.outline:active:not(:disabled) {
  background: var(--info-t); border-color: var(--info); color: var(--info); font-weight: 600; }
button.outline:hover:not(:disabled), button.outline:active:not(:disabled) {
  box-shadow: inset 0 0 0 1px var(--info); }
button.agent { background: var(--follow-fill); border-color: var(--follow-fill); }
button.agent:hover:not(:disabled), button.agent:active:not(:disabled) {
  background: var(--follow-fill-hi); border-color: var(--follow-fill-hi); }
input::placeholder { color: var(--ink-2); opacity: 1; }
input[type=checkbox] { width: 16px; height: 16px; margin: 0; }
textarea { display: block; width: 100%; min-height: 5.5em; padding: 8px 12px; background: var(--paper);
           border: 1px solid var(--edge); border-radius: 6px; resize: vertical; }
button.link { min-height: 0; padding: 4px 0; background: none; border: 0; border-radius: 0;
              color: var(--accent); text-align: inherit; }
button.link:hover:not(:disabled), button.link:active:not(:disabled) {
  background: none; text-decoration: underline; text-underline-offset: 3px; }
/* "Follow up" leads a row or a head line: a small quiet outline, in the follow tint while the row
   has an open follow-up (the word stays, so it is never colour alone) */
button.fu { min-height: 28px; padding: 2px 10px; align-self: start; justify-self: start;
            color: var(--fg, var(--ink)); font-size: 0.8125rem; white-space: nowrap; }
button.fu.on, button.fu.on:hover:not(:disabled), button.fu.on:active:not(:disabled) {
  background: var(--follow-t); border-color: var(--follow); color: var(--follow); }
button.fu.on:hover:not(:disabled), button.fu.on:active:not(:disabled) {
  box-shadow: inset 0 0 0 1px var(--follow); }
label { display: inline-flex; align-items: center; gap: 8px; }

/* header band: one block per watched job */
header { padding-top: env(safe-area-inset-top); background: var(--band); border-bottom: 1px solid var(--rule); }
/* opened through the phone gate: a quiet "Remote" chip above the jobs */
.remote { padding: 12px var(--pad) 0; line-height: 1; }
html[data-remote] #jobs > :first-child { padding-top: 12px; }
.job { padding: 22px var(--pad) 0; }
.job.plain { padding-bottom: 22px; }
.job + .job { border-top: 1px solid var(--rule); }
.head { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: start; gap: 16px 24px; }
h2 { font-size: 0.9375rem; font-weight: 600; overflow-wrap: anywhere; }
h2 span { font-weight: 400; color: var(--ink-2); }
.sentence { margin-top: 8px; font-size: 1.375rem; line-height: 1.3; font-weight: 600; }
.meta { margin-top: 4px; color: var(--ink-2); overflow-wrap: anywhere; }
.nw { white-space: nowrap; }  /* "(4h 52m)" never breaks */
.actions { display: flex; flex-wrap: wrap; justify-content: flex-end; align-items: center; gap: 10px; }
/* the date and its "Pause until" button are one group: they wrap together */
.grp { display: inline-flex; gap: 6px; min-width: 0; }
.grp input { flex: 1 1 auto; min-width: 0; }
/* the track is its own tone (>= 3:1 on the band); a 2x9px tick marks "now", so 0% and 100% read */
.progress { height: 3px; margin: 22px calc(-1 * var(--pad)) 0; background: var(--track); }
.progress i { position: relative; display: block; height: 100%; min-width: 2px; background: var(--ask);
              transition: width 200ms ease-out; }
.progress i::after { content: ""; position: absolute; right: 0; top: -3px; width: 2px; height: 9px;
                     background: var(--ask); }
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
/* the status line ("Marked done. Undo") sticks to the bottom of the window, so it shows wherever
   the list is scrolled: a flat band under a rule, no shadow. Above it, while the server does not
   answer, the one line that says so. The lower of the two clears the phone's home indicator. */
#foot { position: sticky; bottom: 0; z-index: 3; }
#flash, #offline { padding: 0 var(--pad); background: var(--band); font-weight: 600; }
#flash:not(:empty), #offline { padding-block: 12px calc(12px + env(safe-area-inset-bottom));
                               border-top: 1px solid var(--edge); }
#offline { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; }
#offline:has(+ #flash:not(:empty)) { padding-bottom: 12px; }
#flash button { margin-left: 8px; font-weight: 600; text-decoration: underline; }
/* away line: one quiet sentence at the foot of the header band, until its items are done or a day
   has passed */
.awayline { padding: 10px var(--pad); border-top: 1px solid var(--rule); color: var(--ink-2); }
.awayline .num { color: var(--ink); }
.seg button[hidden] { display: none; }
#waiting { border-bottom: 1px solid var(--rule); padding-bottom: 12px; }

.tabs { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
        gap: 0 24px; padding: 0 var(--pad); border-bottom: 1px solid var(--rule); }
[role=tablist] { display: flex; flex-wrap: wrap; gap: 0 28px; }
@media (width <= 640px) {  /* four tabs with counts do not fit 390px: the strip scrolls sideways */
  [role=tablist] { flex-wrap: nowrap; gap: 0; min-width: 0; padding: 2px; overflow-x: auto;
                   scrollbar-width: thin; }
  .tabs [role=tab] { flex: none; padding-inline: 10px; }  /* room for the inset focus ring */
}
[role=tab] { position: relative;  /* holds its hidden "what the badge counts" text inside the strip */
             min-height: 44px; padding: 10px 0; background: none; border: 0; border-radius: 0;
             color: var(--ink-2); transition: color 150ms ease-out, box-shadow 150ms ease-out; }
[role=tab]:hover:not(:disabled), [role=tab]:active:not(:disabled) { background: none; color: var(--ink); }
[role=tab][aria-selected=true] { color: var(--ink); font-weight: 600;
                                 box-shadow: inset 0 -2px 0 var(--accent); }

/* filter bar: sticky under the tabs on the band tint. Search, the time scope as a segmented
   control, boolean filters as toggle chips, then the result count and the tab's action flush
   right; under them, only when something is on, the active filters as removable chips. */
.filters { position: sticky; top: 0; z-index: 2; display: flex; flex-wrap: wrap; align-items: center;
           gap: 8px 12px; padding: max(8px, env(safe-area-inset-top)) var(--pad) 8px; background: var(--band);
           border-bottom: 1px solid var(--rule); }
.search { position: relative; flex: 0 1 340px; min-width: 0; }
.search > svg { position: absolute; left: 11px; top: 50%; translate: 0 -50%; color: var(--ink-2);
                pointer-events: none; }
.search input { width: 100%; padding-inline: 34px 38px; }
.search input::-webkit-search-cancel-button { display: none; }
.search .clear { position: absolute; right: 0; top: 50%; translate: 0 -50%; display: grid;
                 place-items: center; width: 36px; min-height: 36px; padding: 0; background: none;
                 border: 0; color: var(--ink-2); }
.search .clear:hover:not(:disabled) { background: none; color: var(--ink); }
.seg { display: inline-flex; min-width: 0; padding: 2px; background: var(--paper);
       border: 1px solid var(--edge); border-radius: 6px; overflow-x: auto; scrollbar-width: none; }
.seg button { flex: none; min-height: 30px; padding: 3px 12px; background: none; border: 0;
              border-radius: 4px; color: var(--ink-2); white-space: nowrap; }
.seg button:focus-visible { outline-offset: -2px; }
.seg button:hover:not(:disabled) { background: var(--wash); color: var(--ink); }
.seg button[aria-checked=true], .seg button[aria-checked=true]:hover:not(:disabled) {
  background: var(--accent-t); color: var(--accent); }
.toggles { display: flex; flex-wrap: wrap; gap: 8px; }
.tog, .more { display: inline-flex; align-items: center; gap: 6px; min-height: 36px;
              border-radius: 999px; white-space: nowrap; }
.tog svg { display: none; }
.tog[aria-pressed=true] svg { display: block; }  /* the check mark is drawn, not a glyph */
.tog[aria-pressed=true], .tog:hover:not(:disabled), .tog:active:not(:disabled) {
  background: var(--t); border-color: var(--i); }
.tog[aria-pressed=true] { color: var(--i); }
.more { display: none; }
.tally { margin-left: auto; color: var(--ink-2); font-size: 0.8125rem; white-space: nowrap; }
.active { display: flex; flex: 1 1 100%; flex-wrap: wrap; align-items: center; gap: 6px 10px;
          min-width: 0; color: var(--ink-2); font-size: 0.8125rem; }
.xchip { display: inline-flex; align-items: center; gap: 4px; min-width: 0; min-height: 28px;
         padding: 2px 6px 2px 10px; background: var(--accent-t); border-color: var(--accent-t);
         border-radius: 999px; color: var(--accent); font-size: 0.8125rem; font-weight: 600;
         text-align: left; }
.xchip svg { width: 14px; height: 14px; }
.older { margin-left: auto; }
.note { padding: 20px var(--pad); color: var(--ink-2); }
.note.err { color: var(--err); font-weight: 600; }
.note button { margin-left: 8px; }
@media (width <= 640px) {  /* rows: search; scope; "Filters (n)" (opens the toggle chips) and the tally */
  .filters { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 8px; }
  .search, .seg, .toggles, .act { grid-column: 1 / -1; }
  .toggles:first-child { grid-column: 1; }  /* Activity: only a chip and the tally, on one line */
  .seg button { flex: 1 0 auto; }
  .more { display: inline-flex; justify-self: start; }
  .more ~ .toggles, .more ~ .act, .more ~ .active { order: 1; grid-column: 1 / -1; }
  .more ~ .tally { order: 0; }
  .more ~ .toggles, .more ~ .act { display: none; }
  .filters.open .toggles { display: flex; }
  .filters.open .act { display: block; }
  .active { order: 1; grid-column: 1; }
  .tally { order: 2; grid-column: 2; align-self: center; }
  .older { margin-left: 0; }
}

/* Divider hierarchy, strongest first: a group heading (edge rule, more space above than below),
   an item (rule plus 20px of air on both sides; runs and threads also start on a band), then the
   hairlines inside an item, which sit in tight spacing so the item reads as one unit.
   notifications: every row is a grid with the same tracks: the Follow up button (--lead), the
   sender cell (avatar and name, the source pills under the name), the text taking all the rest,
   then "time · Open · Done" flush right. --inset is where the text starts. A bot reply or
   follow-up body has no sender cell, so it starts at --inset-run, right after the Follow up column.
   --fg is the text colour of a row or run: a done one recedes to ink-2 as a whole (never struck
   through), a row inside a run sets its own. */
:root { --lead: 88px; --sender: clamp(12rem, 18vw, 16rem); --gap: 24px;
        --inset: calc(var(--lead) + var(--sender) + 2 * var(--gap));
        --inset-run: calc(var(--lead) + var(--gap)); }
.row, .run { --fg: var(--ink); --dim: initial; --dim-t: initial; }
.row.done, .run.done { --fg: var(--ink-2); --dim: var(--ink-2); --dim-t: var(--mute-t); }
.row { display: grid; grid-template-columns: var(--lead) var(--sender) minmax(0, 1fr) auto;
       gap: 4px var(--gap); padding: 20px var(--pad); border-bottom: 1px solid var(--rule);
       transition: background-color 150ms ease-out; }
.row:hover, .row:focus-within, .row:focus-visible { background: var(--wash); }
.row:focus-visible { outline-offset: -2px; }  /* j / k put the focus on the row itself */
.group { display: flex; align-items: baseline; gap: 16px; padding: 36px var(--pad) 8px;
         border-bottom: 1px solid var(--edge); }
.group h3 { display: flex; align-items: baseline; gap: 8px; font-size: 0.9375rem; font-weight: 600; }
.group button.link { color: var(--ink-2); font-size: 0.8125rem; text-decoration: underline;
                     text-underline-offset: 3px; }
.group button.link:hover:not(:disabled) { color: var(--ink); }
.fold { margin: 0; border-bottom: 1px solid var(--rule); }
.fold > summary { display: block; padding: 12px var(--pad); }
.fold[open] > summary { border-bottom: 1px solid var(--rule); }
.fold .row:last-child { border-bottom: 0; }
/* the "Done" checkbox and its word end the time line. The margin keeps it clear of "Open", which
   leaves the page; label and box are a 24px target */
.tick { gap: 6px; min-height: 24px; margin-left: 14px; color: var(--ink-2); white-space: nowrap;
        cursor: pointer; }
.who { display: flex; gap: 8px; min-width: 0; font-weight: 600; color: var(--fg); overflow-wrap: anywhere; }
.who > :last-child { min-width: 0; }
.whoc { display: flex; flex-direction: column; align-items: flex-start; gap: 4px; }
.src { display: flex; flex-wrap: wrap; gap: 4px 6px; min-width: 0; }
.txt, .reply { font-family: var(--read); font-size: 1rem; line-height: 1.5; color: var(--fg);
               white-space: pre-wrap; overflow-wrap: anywhere; }
.txt > *, .reply > * { margin: 0; }
.txt > * + *, .reply > * + * { margin-top: 0.75em; }
.txt a, .reply a, .from button.link { color: var(--dim, var(--accent)); text-decoration: underline; }
/* line-height 1: inline code never makes its line taller than the text's own (the clamp counts lines) */
.txt code, .reply code { padding: 0 3px; border-radius: 3px; background: var(--band);
                         font: 0.9375rem/1 var(--mono); }
.txt pre { margin-inline: 0; margin-bottom: 0; padding: 8px 12px; }
/* long mention text: four whole lines, then "Show more". While clamped, paragraphs lose their gap
   and a code block is one summary line ("Code block, 12 lines"), so the cut always falls between
   two lines of text. fit() adds .dots, the ellipsis, only when the cut is mid-sentence. */
.clamp { max-height: 6em; max-height: calc(4 * 1lh); overflow: hidden; }
.clamp.dots { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 4; }
.clamp > * + * { margin-top: 0; }
.codesum { color: var(--ink-2); font-family: var(--ui); }
.clamp pre, .txt:not(.clamp) .codesum { display: none; }
.flag { margin-bottom: 6px; line-height: 1; }
/* a small line of mixed parts (time, chips, an avatar, a link, a pill) */
.line { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; }
.extra { margin-top: 4px; color: var(--ink-2); font-size: 0.8125rem; overflow-wrap: anywhere; }
/* time and actions on one line, flush right: "14:19 · Open · [ ] Done" */
.at { display: flex; flex-wrap: wrap; justify-content: flex-end; align-items: center; align-self: start;
      color: var(--ink-2); }
.acts { display: flex; flex-wrap: wrap; justify-content: flex-end; align-items: center; }
.sep { white-space: pre; }
.at .when, .at a { white-space: nowrap; }
.panel { margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--rule); }
.panel .lab { display: block; margin-bottom: 6px; font-family: var(--ui); font-weight: 600; }
.panel .opt { margin-top: 10px; }
.btns { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 10px; }
.runs { margin: 12px 0 0; padding: 0; list-style: none; font-size: 0.8125rem; }
.runs li { padding: 8px 0; border-top: 1px solid var(--rule); overflow-wrap: anywhere; }
code.cmd { padding: 1px 4px; border-radius: 3px; background: var(--band); font: 0.8125rem var(--mono); }
/* the keys of the Notifications tab, one quiet line under the list */
kbd { padding: 0 5px; border: 1px solid var(--edge); border-radius: 3px; font: 0.75rem var(--mono); }
/* where a follow-up's source link lands: outlined for a moment (static, so reduced motion keeps it) */
.jump { outline: 2px solid var(--accent); outline-offset: -2px; }
@media (width <= 900px) {  /* stacked record: sender and time, Follow up and actions, then the text */
  :root { --inset: 0px; --inset-run: 0px; }
  .row { grid-template-columns: minmax(0, 1fr) auto; gap: 6px 12px; }
  .row .who { grid-area: 1 / 1; }
  .at { display: contents; }
  .at .when { grid-area: 1 / 2; align-self: start; }
  .row > .fu { grid-area: 2 / 1; align-self: center; }
  .acts { grid-area: 2 / 2; }
  .acts > .sep:first-child { display: none; }
  .row .body { grid-area: 3 / 1 / auto / -1; }
  .whoc .src { align-self: stretch; }  /* a long pill is cut at the cell's edge, not past the page */
}
@media (width <= 640px) {
  .at .when { justify-self: end; }
  .keys { display: none; }
}
/* html.view: the page behind the gate's "view" mode has no Follow up buttons, so no column for them */
@media (width > 900px) {
  html.view { --inset-run: 0px; }
  html.view .row { grid-template-columns: var(--sender) minmax(0, 1fr) auto; }
}
@media (width <= 900px) { html.view .row .who { grid-row: 1 / 3; } }  /* the actions sit under the time */

/* bot replies and follow-up threads: pages, not cards. The head line sits on a full-width band,
   so the start of each one shows when scrolling. */
.run { padding: 0 var(--pad) 24px; }
.run-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 14px;
            margin: 0 calc(-1 * var(--pad)) 6px; padding: 9px var(--pad); background: var(--band);
            border-top: 1px solid var(--rule); }
.run-head .fu { align-self: center; }
.run-head .tick { margin-left: auto; align-self: center; }
/* under the head line everything starts after the Follow up column (the time follows the button
   in the head line); the mentions of a run are rows with their own sender cell, so only their
   summary is inset */
.run > :not(.run-head, details), .run > details > summary { margin-left: var(--inset-run); }
.reply { margin-top: 8px; }
.reply ul, .reply ol { padding-left: 1.4em; white-space: normal; }
/* a digest section name ("Action plan", "Review"): a small sans label over its section */
.reply .sec { margin-top: 1.1em; font: 600 0.8125rem/1.5 var(--ui); }
.reply .sec:first-child { margin-top: 0; }
.reply .sec + * { margin-top: 2px; }
.reply .extra, .reply button.link { font-family: var(--ui); font-size: 0.8125rem; }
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
@media (width <= 640px) {  /* a row is a stacked record: every cell on its own line behind its label */
  table, tbody, tr, td { display: block; }
  thead { display: none; }
  tr { padding: 10px 0; border-bottom: 1px solid var(--rule); }
  td, td:not(:last-child) { position: relative; padding: 2px 0 2px 88px; border: 0; white-space: normal; }
  td::before { content: attr(data-label); position: absolute; left: 0; color: var(--ink-2);
               font: 0.8125rem/1.8 var(--ui); }
  td:empty { display: none; }
}

/* touch: every control is a 44px target, and a field is at least 16px so iOS does not zoom into it.
   Links inside a running text keep the height of their line. */
@media (width <= 640px), (pointer: coarse) {
  button, button.link, button.fu, .seg button, .tog, .more, .xchip, .search .clear, .tick, .panel .opt, summary,
  input[type=datetime-local], input[type=search], .acts a { min-width: 44px; min-height: 44px; }
  input, select, textarea { font-size: 1rem; }
  input[type=checkbox] { width: 20px; height: 20px; }
  .search input { padding-right: 46px; }
  summary { padding-block: 11px; }
  .acts a { display: inline-flex; align-items: center; justify-content: center; }
  .acts .tick { margin-left: 4px; }
  .grp button { white-space: nowrap; }
  .run-head { align-items: center; padding-block: 4px; }
  /* a session chip keeps its size: the target reaches 12px above and below it */
  a.chip { position: relative; }
  a.chip::after { content: ""; position: absolute; inset: -12px 0; }
  .links { gap: 24px 8px; margin-block: 14px; }
}

/* loading: skeleton lines in place of the content they stand for */
.skel { padding: 20px var(--pad); }
.skel i { display: block; height: 12px; margin: 0 0 14px; border-radius: 2px; background: var(--rule);
          animation: wait 1.4s ease-in-out infinite alternate; }
.skel i:nth-of-type(1) { width: 38%; } .skel i:nth-of-type(2) { width: 72%; }
.skel i:nth-of-type(3) { width: 55%; margin-bottom: 0; }
@keyframes wait { from { opacity: 1; } to { opacity: 0.45; } }
@keyframes pulse { 50% { opacity: 0.3; } }
@media (prefers-reduced-motion: reduce) {
  *, *::before, .progress i { transition: none !important; }
  .skel i, .live::before { animation: none; }
}
[hidden] { display: none !important; }
</style>
</head>
<body>
<h1 class="vh">Slack mention watch</h1>
<header aria-label="Bot status">
  <p id="remote" class="remote" hidden></p>
  <div id="jobs"><div class="skel" role="status"><span class="vh">Loading bot status…</span><i></i><i></i><i></i></div></div>
  <p id="away" class="awayline small" hidden></p>
</header>
<section id="waiting" aria-labelledby="waiting-head" hidden>
  <p class="note"><span id="waiting-head"></span><button type="button" id="waiting-close">Close</button></p>
  <pre id="waiting-out" aria-live="polite"></pre>
</section>

<div class="tabs">
  <div role="tablist" aria-label="Views">
    <button role="tab" id="tab-notifications" aria-controls="panel-notifications">Notifications <span class="count num" id="count-notifications" aria-hidden="true"></span><span class="vh" id="said-notifications"></span></button>
    <button role="tab" id="tab-replies" aria-controls="panel-replies">Bot replies <span class="count num" id="count-replies" aria-hidden="true"></span><span class="vh" id="said-replies"></span></button>
    <button role="tab" id="tab-followups" aria-controls="panel-followups">Follow-ups <span class="count num" id="count-followups" aria-hidden="true"></span><span class="vh" id="said-followups"></span></button>
    <button role="tab" id="tab-activity" aria-controls="panel-activity">Activity <span class="count num" id="count-activity" aria-hidden="true"></span><span class="vh" id="said-activity"></span></button>
    <button role="tab" id="tab-reviews" aria-controls="panel-reviews">Reviews <span class="count num" id="count-reviews" aria-hidden="true"></span><span class="vh" id="said-reviews"></span></button>
  </div>
  <span class="quiet small num" id="updated" aria-live="off">Loading…</span>
</div>

<section role="tabpanel" id="panel-notifications" aria-labelledby="tab-notifications" tabindex="0">
  <div class="filters" id="filters-notifications" role="group" aria-label="Filters"></div>
  <pre id="live-out" hidden></pre>
  <div id="mentions"><div class="skel" role="status"><span class="vh">Loading mentions…</span><i></i><i></i><i></i></div></div>
  <p class="note small keys">Keys: <kbd>j</kbd> <kbd>k</kbd> move between rows, <kbd>x</kbd> marks the row done, <span id="key-f"><kbd>f</kbd> opens Follow up, </span><kbd>/</kbd> searches.</p>
</section>

<section role="tabpanel" id="panel-replies" aria-labelledby="tab-replies" tabindex="0" hidden>
  <div class="filters" id="filters-replies" role="group" aria-label="Filters"></div>
  <div id="replies"><div class="skel" role="status"><span class="vh">Loading replies…</span><i></i><i></i><i></i></div></div>
</section>

<section role="tabpanel" id="panel-followups" aria-labelledby="tab-followups" tabindex="0" hidden>
  <div class="filters" id="filters-followups" role="group" aria-label="Filters"></div>
  <div id="followups"><div class="skel" role="status"><span class="vh">Loading follow-ups…</span><i></i><i></i><i></i></div></div>
</section>

<section role="tabpanel" id="panel-activity" aria-labelledby="tab-activity" tabindex="0" hidden>
  <div class="filters" id="filters-activity" role="group" aria-label="Filters"></div>
  <dl class="counts num" id="counts"></dl>
  <div id="activity"><div class="skel" role="status"><span class="vh">Loading activity…</span><i></i><i></i><i></i></div></div>
</section>

<section role="tabpanel" id="panel-reviews" aria-labelledby="tab-reviews" tabindex="0" hidden>
  <div id="reviews"><div class="skel" role="status"><span class="vh">Loading review sessions…</span><i></i><i></i><i></i></div></div>
</section>
<div id="foot">
  <div id="offline" hidden><p id="offline-msg" role="alert"></p><button type="button" id="retry">Try again</button></div>
  <p id="flash" role="status" aria-live="polite"></p>
</div>

<script nonce="__NONCE__">
'use strict';
// All data reaches the DOM through textContent / text nodes, never as markup.
const $ = id => document.getElementById(id);
const csrf = document.querySelector('meta[name=csrf]').content;
// How the phone gate let this page in: 'view' or 'full'; undefined on the Mac itself. In view mode
// the controls the gate refuses (Follow up, Pause / Resume) are never built.
const REMOTE = document.documentElement.dataset.remote, VIEW = REMOTE === 'view';
if (REMOTE) {
  const chip = document.createElement('span'), more = document.createElement('span');
  const allows = VIEW ? 'view and mark done' : 'all actions';
  chip.className = 'chip';
  chip.title = 'Remote: ' + allows;
  more.className = 'vh';
  more.textContent = ': ' + allows;
  chip.append('Remote', more);
  $('remote').append(chip);
  $('remote').hidden = false;
}
if (VIEW) {
  document.documentElement.classList.add('view');
  $('key-f').remove();
}
const TABS = ['notifications', 'replies', 'followups', 'activity', 'reviews'];
const OUTCOME = {nothing_new: 'Nothing new', sent: 'Sent', error: 'Error', missed: 'Missed'};
const TONE = {sent: 't-ok', error: 't-err', missed: 't-ask', nothing_new: 't-mute'};
const DAY = new Intl.DateTimeFormat('en-GB', {weekday: 'short', day: 'numeric', month: 'short'});
const HM = new Intl.DateTimeFormat('en-GB', {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
const openRuns = new Set();
const shown = {};
let tab = 'notifications', replyLimit = 50, activityLimit = 200;
const midnight = () => new Date().setHours(0, 0, 0, 0);  // the browser's local day
// Triage state that must survive a repaint and the 30 s refresh: open follow-up panels and mention
// texts shown in full (by DOM id: a mention shows on both tabs), textarea drafts, sources with the
// thread box unticked and sources with a follow-up being sent (by triage key), open folds; uids
// gives DOM ids for keys.
const openPanels = new Set(), openTexts = new Set(), drafts = new Map(), noThread = new Set(), busy = new Set(),
  openFolds = new Set(), uids = new Map();
let mentionItems = null, replyData = null, followData = null;
let agent = {configured: false, label: ''}, asker = {configured: false, label: ''};
let away = null;  // the newest catch-up of the watcher, from /api/status

// --- pure: data in, data out, no DOM and no page state. tests/test_dashboard.py runs this block
// in node, so everything down to "end pure" stays free of `document`.
const plural = (k, word) => k + ' ' + word + (k === 1 ? '' : 's');
// Exact repeats (same sender, source, text and minute) become one row; every permalink stays.
function collapse(items) {
  const groups = new Map();
  for (const m of items) {
    const k = JSON.stringify([m.sender, m.channel, m.text, m.at]);
    if (groups.has(k)) groups.get(k).push(m); else groups.set(k, [m]);
  }
  return [...groups.values()];
}
const asksYou = g => g.some(x => /\?/.test(x.text || '') || !!x.review || /eyes/.test(x.reacted || '') || x.dm > 0
  || /\breview\b/i.test(x.kind || ''));
// A `Kind:` line other than a DM, as a chip: "Jira review on your ticket" -> "Review on your ticket".
const kindLabel = k => { const s = String(k || '').replace(/^(jira|linear|slack)\s+/i, ''); return s && s[0].toUpperCase() + s.slice(1); };
const BLANK = {done: false, done_at: null, followup: false};
const tri = m => m.triage || BLANK;
const isDone = g => g.every(x => tri(x).done);
// The Notifications badge: the notifications that ask the owner something and are not done.
const askCount = items => collapse(items).filter(g => !isDone(g) && asksYou(g)).reduce((a, g) => a + g.length, 0);
// The source pills of a row as [tone, label]: where it came from (a Slack channel "#name", a DM or
// a group DM), then what it refers to: GitHub pull requests ("PR repo#12") and ticket keys ("Jira
// OPS-12"; "Linear ENG-12" when the sender or a linear.app link says so), at most three. One pill
// per label: a source that is itself a ticket ("Jira OPS-12") and that key in the text are one.
// ponytail: wording heuristics on the text; a real type needs the digest script to name it.
const NOT_KEY = /^(UTF|SHA|ISO|RFC|CVE|GPT|COVID|HTTP|TLS|AES|RSA|MD|ES|UTC|GMT|WCAG|ISBN|PEP)-/;
function pillLabels(m) {
  const text = (m.text || '') + ' ' + (m.review || ''), ch = m.channel || '(no source)';
  const out = new Map([[ch.toLowerCase(), [ch === 'DM' || ch === 'Group DM' ? 't-info' : 't-accent', ch]]]);
  let refs = 0;
  const add = (tone, label) => {
    const k = label.toLowerCase();
    if (out.has(k)) out.get(k)[0] = tone;  // the source names the same thing: one pill, in the reference's tone
    else if (refs++ < 3) out.set(k, [tone, label]);
  };
  // bounded repeats: a long token without "/" must not make the scan quadratic
  for (const x of text.matchAll(/github\.com\/[\w.-]{1,100}\/([\w.-]{1,100})\/pull\/(\d{1,9})|[\w.-]{1,100}\/([\w.-]{1,100})#(\d{1,9})/g)) {
    add('t-mute', 'PR ' + (x[1] || x[3]) + '#' + (x[2] || x[4]));
  }
  const linear = /^linear\b/i.test(m.sender || '') || /linear\.app\//.test(text);
  for (const x of text.matchAll(/\b[A-Z][A-Z0-9]{1,9}-\d+\b/g)) {
    if (!NOT_KEY.test(x[0])) add(linear ? 't-follow' : 't-ok', (linear ? 'Linear ' : 'Jira ') + x[0]);
  }
  return [...out.values()];
}
// Follow-ups. Threads newest activity first, each a list of turns newest first. A thread is one
// session; a follow-up without a session joins its parent follow-up's thread (so Ask chains group
// too), or the auto thread it was asked on. An auto turn (the session as the watcher started it)
// is the oldest turn of its thread.
const parentOf = (f, byId) => String(f.source_key || '').startsWith('f:') ? byId.get(f.source_key.slice(2)) : null;
function fuThreads(items) {
  const byId = new Map(items.map(f => [f.id, f])), threads = new Map();
  const tid = (f, depth) => {
    if (f.session) return 's:' + f.session;
    if (String(f.source_key || '').startsWith('s:')) return f.source_key;
    const p = depth < 50 && parentOf(f, byId);  // the server only links to older ones; 50 guards a bad store
    return p ? tid(p, depth + 1) : 'r:' + f.id;
  };
  for (const f of items) {
    const t = tid(f, 0);
    if (!threads.has(t)) threads.set(t, []);
    threads.get(t).push(f);
  }
  for (const t of threads.values()) t.sort((a, b) => (a.mode === 'auto') - (b.mode === 'auto'));
  return {byId, threads: [...threads.values()]};
}
const inSpan = (t, since) => t.some(x => Date.parse(x.at) >= since);  // a thread with a turn in the scope
// The Follow-ups badge: the threads of the scope that are not done.
const openThreads = (items, since) => fuThreads(items).threads.filter(t => !isDone(t) && inSpan(t, since)).length;
// Time scopes, one for Notifications, Bot replies and Follow-ups (default 24h): hours back from
// now. 2w is the whole retention window (SLACK_DASHBOARD_RETENTION_DAYS, 14 by default); the
// server keeps nothing older.
const HOURS = {'24h': 24, '3d': 72, '7d': 168, '2w': 336};
const SPAN = {'24h': '24 hours', '3d': '3 days', '7d': '7 days', '2w': '2 weeks'};  // empty states, tooltips
// A scope saved by an older version: today -> 24h, a length ("30d", "7 days", "720h") -> the
// nearest scope, anything else ("all") -> 2w.
function scopeOf(v) {
  if (Object.hasOwn(HOURS, v)) return v;
  if (v === 'today') return '24h';
  const m = /^(\d+(?:\.\d+)?)\s*([hdw])/i.exec(String(v).trim());
  if (!m) return '2w';
  const h = m[1] * {h: 1, d: 24, w: 168}[m[2].toLowerCase()];
  return Object.keys(HOURS).reduce((a, b) => Math.abs(HOURS[b] - h) < Math.abs(HOURS[a] - h) ? b : a);
}
const SCOPES = [['24h', '24h'], ['3d', '3d'], ['7d', '7d'], ['2w', '2w']];
// The filter bars. scoped: the bar has the shared time scope; toggles: [key, label, tone];
// apply(key): what a change of a search or a toggle has to redo.
const BARS = {
  notifications: {noun: 'mentions', search: 'Search sender, source or text', scoped: true,
    toggles: [['asks', 'Asks you only', 't-ask'], ['hidedone', 'Hide done', 't-accent']],
    apply: () => paintMentions()},
  replies: {noun: 'runs', search: 'Search replies and mentions', scoped: true,
    toggles: [['silent', 'Show silent', 't-accent'], ['hidedone', 'Hide done', 't-accent'],
      ['hasfu', 'Has follow-up', 't-follow']],
    apply: key => { if (key !== 'q') return paintReplies();
      replyLimit = 50; loadReplies(true); }},  // a new search starts on its first page
  followups: {noun: 'threads', scoped: true,
    toggles: [['hidedone', 'Hide done', 't-accent'], ['running', 'Running only', 't-ok'],
      ['agent', 'Agent only', 't-follow']],
    apply: () => paintFollowups()},
  activity: {noun: 'runs', toggles: [['erronly', 'Errors only', 't-err']], apply: () => loadActivity()},
};
const defaults = name => ({...(BARS[name].search ? {q: ''} : {}),
  ...Object.fromEntries(BARS[name].toggles.map(t => [t[0], false]))});
// v1 (2.13.1) had one window dropdown (hours in `win`) and one `today` switch shared by three
// tabs: both are the time scope now (scopeOf maps them).
function migrate(s) {
  const today = s.today === true ? 'today' : undefined;
  return {v: 2, tab: s.tab,
    notifications: {scope: today || (s.win ? s.win + 'h' : undefined)},
    replies: {scope: today, silent: s.silent, hidedone: s.hidedone, q: s.q},
    followups: {scope: today, hidedone: s['hidedone-f']}, activity: {erronly: s.erronly}};
}
// What localStorage "smw-filters" holds -> {tab, scope, <tab>: {q, toggles}}: known keys only,
// each with a value of its kind. v3 keeps one scope for the three list tabs. v2 (2.14 to 2.18)
// kept one per tab: the scope of the tab that was open, the most recently used one, is kept.
function restore(s) {
  const out = {scope: '24h', ...Object.fromEntries(Object.keys(BARS).map(name => [name, defaults(name)]))};
  if (!s || typeof s !== 'object' || ![1, 2, 3].includes(s.v)) return out;
  if (s.v === 1) s = migrate(s);
  const used = s.v === 3 ? s.scope : [s.tab, 'notifications', 'replies', 'followups']
    .map(t => (Object.hasOwn(BARS, t) && s[t] || {}).scope).find(v => typeof v === 'string' && v !== 'away');
  if (typeof used === 'string') out.scope = scopeOf(used);
  if (typeof s.tab === 'string') out.tab = s.tab;
  for (const name of Object.keys(BARS)) {
    const got = s[name] || {};
    for (const k of Object.keys(out[name])) if (typeof got[k] === typeof out[name][k]) out[name][k] = got[k];
  }
  return out;
}
// A bot reply by the digest's section names. A line that is only one of them ("ACTION PLAN",
// "2. Review:", "**REPLY**") starts a section. parts: [{label, body}] in order, label null for
// what stands before the first name; none: the labels of the sections that only say "None.".
const SECTIONS = ['Action plan', 'Review', 'Reply', 'No action'];
const SECTION = /^\s*(?:#{1,6}\s+)?(?:\d+[.)]\s*)?\**\s*(action plan|review|reply|no action)\s*\**\s*:?\s*\**\s*$/i;
function sections(text) {
  const all = [{label: null, lines: []}];
  for (const line of String(text || '').split('\n')) {
    const m = SECTION.exec(line);
    if (m) all.push({label: SECTIONS.find(s => s.toLowerCase() === m[1].toLowerCase()), lines: []});
    else all[all.length - 1].lines.push(line);
  }
  const parts = all.map(p => ({label: p.label, body: p.lines.join('\n').trim()})).filter(p => p.label || p.body);
  const isNone = p => !!p.label && /^(?:[-*]\s*)?none\.?$/i.test(p.body);
  return {parts: parts.filter(p => !isNone(p)), none: parts.filter(isNone).map(p => p.label)};
}
const noneLine = labels => labels.length ? labels.join(', ') + ': none' : '';  // "Review, Reply: none"
// A clamped text gets an ellipsis only when the cut is mid-sentence. before: the text above the
// cut; blockStart: the cut falls between two paragraphs.
const midSentence = (before, blockStart) => !blockStart && !/[.!?\u2026:]["'\u201d\u2019)\]]*\s*$/.test(before);
// Activity: the run status, only when the outcome chip does not already say it.
const IMPLIED = {sent: 'completed', nothing_new: 'completed', error: 'failed', missed: 'missed'};
const statusNote = i => !i.status || i.status === i.outcome || IMPLIED[i.outcome] === i.status ? '' : 'status ' + i.status;
// The header names a catch-up until it is dismissed or retired (all done, or a day old).
const awayShown = a => !!a && !a.dismissed && !a.retired;
// --- end pure

// The filters of every tab (F: search and toggles) and the one time scope of the three list tabs
// (SCOPE) are kept across reloads in localStorage "smw-filters" and read here, before the first
// fetch. awayView: Notifications shows the newest catch-up instead of the scope ("Away").
let saved = restore(null);
try {
  saved = restore(JSON.parse(localStorage.getItem('smw-filters')));
} catch (e) { /* no storage or not JSON: defaults */ }
const F = Object.fromEntries(Object.keys(BARS).map(name => [name, saved[name]]));
let SCOPE = saved.scope, awayView = false;

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === 'class') e.className = v; else e.setAttribute(k, v);
  }
  e.append(...kids.filter(k => k !== null && k !== undefined && k !== ''));
  return e;
}
// Icons are authored SVG paths on a 16px grid, drawn with a 1.5px stroke in the text colour.
const ICONS = {search: 'M7 12.5a5.5 5.5 0 1 0 0-11 5.5 5.5 0 0 0 0 11ZM11 11l3.5 3.5',
  x: 'M4 4l8 8M12 4l-8 8', check: 'M3 8.5l3.2 3L13 4.5'};
function icon(name) {
  const NS = 'http://www.w3.org/2000/svg', s = document.createElementNS(NS, 'svg'),
    p = document.createElementNS(NS, 'path');
  for (const [k, v] of [['class', 'ic'], ['viewBox', '0 0 16 16'], ['aria-hidden', 'true'], ['focusable', 'false']]) {
    s.setAttribute(k, v);
  }
  p.setAttribute('d', ICONS[name]);
  s.append(p);
  return s;
}
// A status word as a tinted chip (live: with the pulsing dot) and a source as a tinted pill. The
// word or the prefix carries the meaning; the colour only repeats it.
const chip = (tone, text, live) => el('span', {class: 'chip ' + tone + (live ? ' live' : '')}, text);
const pill = (tone, text) => el('span', {class: 'pill ' + tone, title: text}, text);
// A sender's initials on one of six tints, picked by a hash of the normalised name: the same
// person has the same colour everywhere. Decorative: the name is always beside it as text.
const TONES = ['t-accent', 't-ask', 't-follow', 't-ok', 't-err', 't-info'];
function avatar(name) {
  const norm = String(name || '').trim().toLowerCase().replace(/\s+/g, ' ');
  let h = 0;
  for (const ch of norm) h = (h * 31 + ch.codePointAt(0)) >>> 0;
  const words = norm.split(/[^\p{L}\p{N}]+/u).filter(Boolean), first = w => [...w][0];
  const initials = words.length ? first(words[0]) + (words.length > 1 ? first(words[words.length - 1]) : '') : '?';
  return el('span', {class: 'av ' + TONES[h % TONES.length], 'aria-hidden': 'true'}, initials.toUpperCase());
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
const chanPill = ch => pill(ch === 'DM' || ch === 'Group DM' ? 't-info' : 't-accent', ch || '(no source)');
// --- reach: no answer (a network error, a timeout) or a 502 (the phone gate's answer while the
// dashboard is down) is an error with .offline set: the line at the bottom says it once for the page.
// Seconds to wait: calls that run a command on the server get longer than its own limit.
const WAIT = {live: 150, waiting: 150, control: 150, followup: 45, followups: 45, reviews: 45};
async function api(path, opts) {
  let r, text = '';
  try {
    r = await fetch(path, {...opts, signal: AbortSignal.timeout((WAIT[/\w+(?=\?|$)/.exec(path)[0]] || 20) * 1000)});
    text = await r.text();
  } catch (e) { r = null; }
  const ok = !!r && r.status !== 502;
  reached(ok);
  if (!ok) throw Object.assign(new Error('no answer'), {offline: true});
  let data = {};
  try { data = JSON.parse(text); } catch (e) { /* not JSON: the status says what went wrong */ }
  if (!r.ok) throw new Error(data.error || (r.status + ' ' + r.statusText));
  return data;
}
// --- end reach
let offline = false;
function reached(ok) {
  if (ok !== offline) return;  // no change
  offline = !ok;
  if (ok && $('offline').contains(document.activeElement)) $('panel-' + tab).focus({preventScroll: true});
  $('offline').hidden = ok;
  $('offline-msg').textContent = ok ? '' : REMOTE
    ? 'Cannot reach the Mac. It may be asleep, or Tailscale is off on this phone.'
    : 'Cannot reach the dashboard. Is it still running?';
}
const post = (path, body) => api(path, {method: 'POST', body: JSON.stringify(body || {}),
  headers: {'X-CSRF-Token': csrf, 'Content-Type': 'application/json'}});
// The status line, stuck to the bottom of the window. undo: what the "Undo" button behind the
// message does. A plain message leaves after 10 s (not while it is hovered or holds the focus);
// an error stays until the next message.
let flashTimer;
function flash(msg, bad, undo) {
  const f = $('flash');
  clearTimeout(flashTimer);
  f.className = bad ? 'err' : '';
  if (!msg) return f.replaceChildren();
  const b = undo ? el('button', {type: 'button', class: 'link'}, 'Undo') : null;
  if (b) b.addEventListener('click', () => { flash(''); undo(); });
  f.replaceChildren(msg, b || '');
  const leave = () => { if (f.matches(':hover, :focus-within')) flashTimer = setTimeout(leave, 3000); else flash(''); };
  if (!bad) flashTimer = setTimeout(leave, 10000);
}
// Re-render a region only when its data changed, so a refresh never collapses or scrolls it.
function paint(id, key, build) {
  if (shown[id] === key) return;
  shown[id] = key;
  $(id).replaceChildren(...[].concat(build()).filter(k => k !== null));  // a null child would print "null"
  fit();
}
// The text above the cut of a clamped box and whether the cut falls between two blocks, measured
// on the rendered lines; null when the box cannot be measured.
function cutOf(box) {
  const limit = box.getBoundingClientRect().bottom + 1, r = document.createRange();
  const w = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
  let seen = '', block = null;
  for (let n; (n = w.nextNode());) {
    let top = n.parentNode;
    while (top.parentNode !== box) top = top.parentNode;
    const first = top !== block;
    block = top;
    r.selectNodeContents(n);
    const rects = r.getClientRects();
    if (!rects.length) continue;  // not rendered: the code block behind its summary line
    if (rects[rects.length - 1].bottom <= limit) { seen += n.data; continue; }
    let lo = 0, hi = n.data.length;  // the first character under the cut
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      r.setStart(n, mid);
      r.setEnd(n, mid + 1);
      if (r.getBoundingClientRect().bottom <= limit) lo = mid + 1; else hi = mid;
    }
    return {before: seen + n.data.slice(0, lo), blockStart: first && lo === 0};
  }
  return null;
}
// "Show more" shows only where the four-line clamp really cuts a text, and the ellipsis only
// where it cuts mid-sentence (a hidden tab or a closed <details> has no height: its texts are
// measured when it opens). Three passes, so the page is laid out twice, not once per text.
function fit() {
  const boxes = [...document.querySelectorAll('.txt.clamp')].filter(t => t.clientHeight);
  for (const t of boxes) t.classList.remove('dots');
  const dots = boxes.map(t => {
    const cut = t.scrollHeight > t.clientHeight + 1, c = cut && cutOf(t);
    t.nextSibling.hidden = !cut;
    return !!c && midSentence(c.before, c.blockStart);
  });
  boxes.forEach((t, i) => t.classList.toggle('dots', dots[i]));
}
function fail(id, what, e) {
  if (e.offline) {  // what is loaded stays readable; what never loaded stops looking busy
    if ($(id).querySelector('.skel')) $(id).replaceChildren(empty('Not loaded yet.'));
    return fit();  // a tab opened just now: its "Show more" buttons still need measuring
  }
  shown[id] = null;
  $(id).replaceChildren(el('p', {class: 'note err', role: 'alert'},
    'Could not load ' + what + ': ' + e.message));
}
const empty = text => el('p', {class: 'note'}, text);
// A tab's badge: what needs the owner on that tab, in the tab's tint; no number when it is zero.
// said: what the number counts ("3 asks not done in the last 7 days"), as the tooltip and, for a
// screen reader, as part of the tab's name.
function count(name, n, tone, said) {
  const c = $('count-' + name), was = c.textContent;
  c.textContent = n ? Number(n).toLocaleString() : '';
  if (c.textContent !== was) centreTab();
  c.className = 'count num ' + (tone || '');
  c.title = n ? said : '';
  $('said-' + name).textContent = n ? said : '';
}

// --- header band: state sentence, controls, pause-progress rule
function left(ms) {
  const m = Math.floor(ms / 60000), d = Math.floor(m / 1440), h = Math.floor(m % 1440 / 60);
  if (m <= 0) return 'Resume is due';
  return (d ? d + (d === 1 ? ' day ' : ' days ') + h + ' h' : h ? h + ' h ' + m % 60 + ' min' : m + ' min')
    + ' left';
}
function dur(ms) {  // "3d 1h", "5h 20m", "45m": the form of the watcher's AWAY line
  const m = Math.max(0, Math.floor(ms / 60000)), d = Math.floor(m / 1440), h = Math.floor(m % 1440 / 60);
  return d ? d + 'd ' + h + 'h' : h ? h + 'h ' + m % 60 + 'm' : m + 'm';
}
const win = a => when(a.from) + ' \u2192 ' + when(a.to) + ' (' + a.duration + ')';  // a catch-up window
// The window of the header's away line: "Wed 03:45–08:37" on one day, else both dates.
const WD = new Intl.DateTimeFormat('en-GB', {weekday: 'short'});
function awaySpan(a) {
  const from = new Date(a.from), to = new Date(a.to);
  return from.toDateString() === to.toDateString() ? WD.format(from) + ' ' + HM.format(from) + '\u2013' + HM.format(to)
    : when(from) + ' \u2013 ' + when(to);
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
  for (const s of document.querySelectorAll('[data-since]')) s.textContent = dur(Date.now() - s.dataset.since);
}
function jobRow(j) {
  const paused = !j.enabled || j.state === 'paused';
  const resume = j.scheduled_resume;
  const sentence = paused
    ? el('p', {class: 'sentence'}, el('span', {class: 'hold state'}, 'Paused'),
        resume ? ' until ' + when(resume.run_at) : null)
    : el('p', {class: 'sentence'}, el('span', {class: 'ok state live'}, 'Running'),
        j.next_run_at ? ' \u00b7 next check ' + when(j.next_run_at, true) : null);  // never while paused
  const from = Date.parse(j.paused_at), to = resume ? Date.parse(resume.run_at) : NaN;
  const bar = paused && to > from;
  const since = paused && !isNaN(from);
  const meta = el('p', {class: 'meta num'},
    since ? 'Paused since ' + when(j.paused_at) + ' ' : null,
    since ? el('span', {class: 'nw'}, '(', el('span', {'data-since': from}, dur(Date.now() - from)), ')') : null,
    since ? ' \u00b7 ' : null,
    j.last_run_at ? 'Last check ' + when(j.last_run_at) + (j.last_status ? ' \u00b7 ' + j.last_status : '')
      : 'No check yet');
  const btn = (label, action, getUntil, cls) => {
    const b = el('button', {type: 'button', class: cls || ''}, label);
    b.addEventListener('click', () => control(j, action, getUntil && getUntil(), b));
    return b;
  };
  const until = el('input', {type: 'datetime-local', 'aria-label': 'Pause ' + j.name + ' until'});
  const wait = since ? el('button', {type: 'button'}, 'What\u2019s waiting?') : null;  // asks Slack: click only
  if (wait) wait.addEventListener('click', () => fetchWaiting(j, wait));
  // the date sits next to the button that reads it, as one group
  const actions = VIEW ? wait && el('div', {class: 'actions'}, wait) : el('div', {class: 'actions'},
    paused ? btn('Resume now', 'resume', null, 'primary') : btn('Pause', 'pause', null, 'primary'),
    wait, resume ? btn('Cancel scheduled resume', 'cancel_resume') : null,
    el('span', {class: 'grp'}, until, btn('Pause until', 'pause_until', () => until.value)));
  const head = el('div', {class: 'head'},
    el('div', null,
      el('h2', {title: 'Job id ' + j.id}, j.name, j.schedule ? el('span', null, ' \u00b7 ' + j.schedule) : null),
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
async function fetchWaiting(j, b) {  // read only: watch_mentions.py --since <paused at> --dms
  const out = $('waiting-out');
  b.disabled = true; b.setAttribute('aria-busy', 'true');
  $('waiting').hidden = false;
  $('waiting-head').textContent = 'What reached you since ' + j.name + ' was paused (' + when(j.paused_at) + ')';
  out.textContent = 'Asking Slack. This can take up to two minutes.';
  try {
    const r = await post('/api/waiting?job=' + encodeURIComponent(j.id));
    out.textContent = (r.exit ? 'exit ' + r.exit + '\n' : '') + (r.output || '(no output)');
  } catch (e) { out.textContent = 'Could not ask Slack: ' + e.message; }
  b.disabled = false; b.removeAttribute('aria-busy');
}
$('waiting-close').addEventListener('click', () => { $('waiting').hidden = true; });
function paintAway(a) {
  // the away line at the foot of the header band: "Away Wed 03:45–08:37 · 2 not done · Show · Dismiss"
  away = a || null;
  if (!away && awayView) setScope(SCOPE); else syncBar('notifications');
  const on = awayShown(away);  // the server retires it: all its items done, or 24 h after the window
  $('away').hidden = !on;
  if (!on) return;
  paint('away', JSON.stringify(away), () => {
    const n = away.notifications, found = away.mentions + away.dms;
    const what = n ? (away.open ? away.open + ' not done' : 'all done')
      : found ? found + ' found by the watcher, not reported by the bot yet' : 'nothing pinged you';
    const see = n ? el('button', {type: 'button', class: 'link', 'aria-label': 'Show what reached you while away'}, 'Show') : null;
    if (see) see.addEventListener('click', () => { setScope('away'); show('notifications', true); });
    const dis = el('button', {type: 'button', class: 'link', 'aria-label': 'Dismiss the away line'}, 'Dismiss');
    dis.addEventListener('click', async () => {
      dis.disabled = true;
      try { await post('/api/triage', {key: away.key, done: true}); }
      catch (e) { flash('Could not dismiss: ' + e.message, true); }
      loadStatus(true);
    });
    return ['Away ', el('span', {class: 'num', title: win(away)}, awaySpan(away)), sep(), what,
      see ? sep() : null, see, sep(), dis];
  });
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
    paintAway(s.away);
    const r = s.retention || {days: 0};  // the server's clean-up: "Keeps 14 days", its last run on hover
    $('updated').textContent = (r.days ? 'Keeps ' + plural(r.days, 'day') + ' \u00b7 ' : '')
      + 'Page refreshed ' + HM.format(new Date());
    $('updated').title = !r.days ? '' : !r.last_run ? 'Clean-up of older items has not run yet'
      : 'Last clean-up ' + when(r.last_run) + (r.error ? ', failed: ' + r.error : ': '
        + plural(r.sessions_deleted, 'session') + ' and ' + plural(r.followups_deleted, 'follow-up') + ' deleted');
  } catch (e) {
    fail('jobs', 'bot status', e);
    // unreachable: "Page refreshed 09:12" stays, it says how old the page is
    if (!e.offline) $('updated').textContent = 'Page refresh failed ' + HM.format(new Date());
    else if (!shown.jobs) $('updated').textContent = '';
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
// --- triage: the "Done" checkbox and the follow-up panel
const uid = k => uids.get(k) || uids.set(k, uids.size + 1).get(k);
// The follow-ups of these sources, newest first (the order /api/followups gives). Auto threads are
// not follow-ups of their sources: a row links to them with a session chip instead.
const fusOf = keys => followData ? followData.items.filter(f => f.mode !== 'auto' && keys.includes(f.source_key)) : [];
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
// Optimistic: the page changes at once; a failed save puts it back and says why. Ticking offers
// "Undo" in the status line: it unticks every key the call flipped (the server ticks the
// follow-ups of a source along with it), so it also works for a row that "Hide done" took away.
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
    flash(okMsg, false, change.done
      ? () => saveTriage([...new Set([...keys, ...flipped])], {done: false}, MARKED[0]) : null);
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
    await post('/api/followup', {key, mode, question: draftOf(key), thread: !noThread.has(key)});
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
// A resume command in mono on the band tint with its "Copy" button: on a follow-up thread, and
// wherever a bot reply or a mention spells one.
function cmdCopy(cmd) {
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
  return [code, ' ', copy];
}
const resumeLine = cmd => el('p', {class: 'extra'}, ...cmdCopy(cmd));
const STATUS = {running: 't-ok', answered: 't-ok', started: 't-ok', failed: 't-err'};
const statusOf = f => f.running ? 'running' : String(f.status || '');
const statusWord = f => chip(STATUS[statusOf(f)] || 't-mute', statusOf(f), statusOf(f) === 'running');
// Switch to the tab that holds a triage key, scroll to its row and outline it for a moment. An
// auto thread ("s:<session id>") is always shown: the Follow-ups filters that hide it are cleared.
async function jumpTo(key) {
  const auto = key.startsWith('s:');
  const [name, id] = key.startsWith('f:') ? ['followups', 'fup-' + key.slice(2)] : auto ? ['followups', 'fup-' + key]
    : key.startsWith('run:') ? ['replies', 'run-' + uid(key)] : ['notifications', 'm-' + uid(key)];
  await show(name, false, true);
  if (auto) {
    const t = followData && fuThreads(followData.items).threads.find(t => t.some(x => x.key === key));
    const off = t ? hiddenBy(t, F.followups) : [];
    for (const k of off) if (k !== 'scope') F.followups[k] = false;
    if (off.includes('scope')) setScope('2w');  // the widest: the whole retention window
    else if (off.length) { saveFilters(); syncBar('followups'); paintFollowups(); }
    history.replaceState(null, '', '#followups/' + key);  // the deep link of this thread
  }
  const turn = $(id), e = auto && turn ? turn.closest('.run') : turn;
  if (!e) {
    return flash(auto ? 'That session is not on the page: no loaded notification or bot reply names it.'
      : 'That source is not on the page: it is older than what is loaded, or a filter hides it.', true);
  }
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
// A session named in a notification or a bot reply links to its thread on Follow-ups. A real link:
// "#followups/s:<id>" also opens that thread when the page loads with it. The label takes the kind
// of the thread, so a reply that only quotes the resume command reads like the row that started it.
const sessLabel = kind => kind === 'agent' ? 'agent' : 'omp ' + kind;
const kindOf = s => ((followData ? followData.items : []).find(f => f.id === 's:' + s.id) || {}).auto_kind || s.kind;
function sessLink(s, text, cls) {
  const a = el('a', {href: '#followups/s:' + s.id, class: cls || '',
    'aria-label': 'Open in Follow-ups: ' + sessLabel(kindOf(s)) + ' session ' + s.id.slice(0, 8)}, text);
  a.addEventListener('click', e => { e.preventDefault(); jumpTo('s:' + s.id); });
  return a;
}
const sessChips = ss => (ss || []).map(s => sessLink(s, sessLabel(kindOf(s)) + ' ' + s.id.slice(0, 8), 'chip t-follow'));
// In a rendered text, the first place that spells a session id becomes that link.
function linkIds(root, ss) {
  for (const s of ss || []) {
    const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let n; (n = w.nextNode());) {
      const i = n.data.indexOf(s.id);
      if (i < 0 || n.parentElement.closest('a')) continue;
      const mid = n.splitText(i);
      mid.splitText(s.id.length);
      mid.replaceWith(sessLink(s, s.id));
      break;
    }
  }
  return root;
}
const DEFAULT_Q = 'Default instruction: look into the ticket and find its PRs for more context';
// What the follow-up field holds until the owner types: shown, editable, sent as it stands.
const DEFAULT_MSG = 'Look into the ticket and find its PRs for more context.';
const draftOf = key => drafts.has(key) ? drafts.get(key) : DEFAULT_MSG;  // a field cleared on purpose stays empty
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
  ta.value = draftOf(key);
  const thread = el('input', {type: 'checkbox', id: 'th-' + id});
  thread.checked = !noThread.has(key);
  thread.addEventListener('change', () => thread.checked ? noThread.delete(key) : noThread.add(key));
  const btn = (text, name, cls, mode) => {
    const b = el('button', {type: 'button', id: name + '-' + id, class: cls}, text);
    if (sending) b.setAttribute('aria-busy', 'true');
    b.addEventListener('click', () => send(key, mode));
    return b;
  };
  const ask = btn('Ask', 'fq', 'outline', 'ask'), go = btn('Send to agent', 'fa', 'primary agent', 'agent');
  // why Ask is off, in words: a dimmed button alone does not say it
  const hint = el('p', {class: 'extra', id: 'fh-' + id}, 'Type a question to Ask.');
  ask.setAttribute('aria-describedby', 'fh-' + id);
  const sync = () => {  // Ask needs a question; the agent has a default instruction for an empty one
    ask.disabled = sending || !asker.configured || !ta.value.trim();
    go.disabled = sending || !agent.configured;
    hint.hidden = sending || !asker.configured || !!ta.value.trim();
  };
  ta.addEventListener('input', () => { drafts.set(key, ta.value); sync(); });
  sync();
  const recent = fusOf(keys).slice(0, 3);
  const name = !agent.label || agent.label.includes('.') ? 'coding-agent' : agent.label;  // not a script file name
  const root = el('div', {class: 'panel', id: 'fp-' + id},
    el('label', {class: 'lab', for: 'ta-' + id}, 'Your follow-up'), ta,
    el('label', {class: 'opt'}, thread, 'Include Slack thread and images'),
    el('div', {class: 'btns'}, ask, go), hint,
    el('p', {class: 'extra'}, 'Ask answers here in about a minute. Send to agent starts a background ' + name
      + ' session you can resume.'),
    asker.configured ? null : el('p', {class: 'extra'},
      'Ask is off: put the claude CLI on PATH or set SLACK_DASHBOARD_ASK_CMD.'),
    agent.configured ? null : el('p', {class: 'extra'},
      'Send to agent is off: set SLACK_DASHBOARD_FOLLOWUP_CMD or SLACK_REVIEW_AGENT.'),
    recent.length ? el('ul', {class: 'runs', 'aria-label': 'Follow-ups on this, newest first'},
      ...recent.map(recentItem)) : null);
  root.addEventListener('keydown', e => {  // Escape closes the panel (the draft is kept) and goes back to its button
    if (e.key !== 'Escape') return;
    e.stopPropagation();
    openPanels.delete(id);
    repaint();
    $('fu-' + id).focus();
  });
  return root;
}
const MARKED = ['Marked not done.', 'Marked done.'];
// The triage controls of one row. items: what the row stands for (a collapsed mention group, one
// bot reply or a thread of follow-ups); id: unique per place on the page; okMsg: [unticked, ticked];
// target: the keys the follow-up panel is about (default: the row's own).
function controls(id, items, label, okMsg, target) {
  const keys = items.map(x => x.key), open = openPanels.has(id);
  const cb = el('input', {type: 'checkbox', id: 'cb-' + id, 'aria-label': 'Done: ' + label});
  cb.checked = isDone(items);  // a collapsed group ("sent twice") toggles every key in it
  cb.addEventListener('change', () => saveTriage(keys, {done: cb.checked}, okMsg[+cb.checked]));
  const more = VIEW ? null : el('button', {type: 'button', class: isFollow(items) ? 'fu on' : 'fu', id: 'fu-' + id,
    'aria-expanded': String(open)}, 'Follow up');
  if (more) more.addEventListener('click', () => {
    if (open) openPanels.delete(id); else openPanels.add(id);
    repaint();
    $(open ? 'fu-' + id : 'ta-' + id).focus();
  });
  // more: "Follow up", first in the row; tick: the checkbox and the word "Done", last on the time line
  return {tick: el('label', {class: 'tick'}, cb, 'Done'), more, panel: open ? panel(id, target || keys) : null};
}
// Slack message text as DOM nodes: blank lines (any number) are one paragraph break; a ``` fence
// is a mono block on the band tint, preceded by its one-line summary ("Code block, 12 lines"),
// which stands in for the block while the text is clamped; links and `code` come from inline().
function slack(text) {
  return String(text).split('```').flatMap((part, i) => {
    if (!(i % 2)) return part.split(/\n\s*\n/).map(p => p.trim()).filter(Boolean).map(p => el('p', null, ...inline(p)));
    const code = part.replace(/^\s*\n|\s+$/g, '');
    return code.trim() ? [el('p', {class: 'codesum'}, 'Code block, ' + plural(code.split('\n').length, 'line')),
      el('pre', null, code)] : [];
  });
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
  const sessions = [...new Map(g.flatMap(x => x.sessions || []).map(s => [s.id, s])).values()];
  const c = controls(id, g, label, MARKED);
  // tabindex -1: j / k (and a jump from a follow-up) put the focus on the row
  return el('article', {class: 'row' + (isDone(g) ? ' done' : ''), id: 'm-' + (scope === 'n' ? '' : scope) + uid(m.key),
    tabindex: '-1'},
    c.more,
    el('div', {class: 'who'}, avatar(m.sender), el('div', {class: 'whoc'}, el('span', null, m.sender),
      el('span', {class: 'src'}, ...pillLabels({...m, review}).map(([tone, text]) => pill(tone, text))))),
    el('div', {class: 'body'},
      asksYou(g) && !plain || m.dm || m.kind || g.some(x => x.away) ? el('p', {class: 'flag line'},
        asksYou(g) && !plain ? chip('t-ask', 'Asks you') : null, m.dm ? chip('t-info', 'Direct message') : null,
        m.kind ? chip('t-follow', kindLabel(m.kind)) : null,
        g.some(x => x.away) ? chip('t-mute', 'While away') : null) : null,
      ...mentionText(id, m.text),
      m.dm > 1 ? el('p', {class: 'extra'}, m.dm + ' unanswered messages, the newest is shown') : null,
      n > 1 ? el('p', {class: 'extra'}, n === 2 ? 'sent twice' : 'sent ' + n + ' times') : null,
      reacted ? el('p', {class: 'extra'}, 'Reacted: ' + reacted.replace(/:([\w+-]+):/g, '$1')) : null,
      review ? linkIds(el('p', {class: 'extra mono'}, 'review: ' + review), sessions) : null,
      sessions.length ? el('p', {class: 'line links'}, ...sessChips(sessions)) : null,
      c.panel),
    el('span', {class: 'at num'}, stamp(atDate(m.at) || m.at), el('span', {class: 'acts'},
      ...links.flatMap((x, i) => [sep(), el('a', {href: x.permalink,
        target: '_blank', rel: 'noopener noreferrer', 'aria-label': 'Open in Slack: ' + label
        + (links.length > 1 ? ' (' + (i + 1) + ' of ' + links.length + ')' : '')},
        links.length > 1 ? 'Open ' + (i + 1) : 'Open')]), sep(), c.tick)));
}
// Newest first in each group: "Follow up" (flagged, not done), what asks the owner something, the
// rest; bare "(no comment)" pings fold into one quiet line, dealt-with rows into "Done (n)".
function mentionGroups(items) {
  const sum = gs => gs.reduce((a, g) => a + g.length, 0);
  // a heading: its count and, when it has rows, a quiet "Mark all done" (undone from the status line)
  const head = (text, gs, tone) => {
    const n = sum(gs), all = n ? el('button', {type: 'button', class: 'link',
      'aria-label': 'Mark all done: ' + text + ', ' + n}, 'Mark all done') : null;
    if (all) all.addEventListener('click', () => {
      saveTriage(gs.flat().map(x => x.key), {done: true}, 'Marked ' + n + ' done.');
      const rows = rowsOf();  // the button went with its rows: the focus goes to the first row left
      if (rows.length) rows[0].focus({preventScroll: true});
    });
    return el('div', {class: 'group'},
      el('h3', null, text, el('span', {class: 'count num ' + (tone || '')}, n ? String(n) : '')), all);
  };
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
  const out = follow.length ? [head('Follow up', follow, 't-follow'), ...follow.map(row)] : [];
  out.push(head('Asks you', ask, 't-ask'));
  out.push(...(ask.length ? ask.map(g => mentionRow(g, 'n', true)) : [empty('Nothing is asking you ' + inScope('notifications') + '.')]));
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
  const f = F.notifications, q = f.q.trim().toLowerCase(), asks = askCount(mentionItems);
  count('notifications', asks, 't-ask', plural(asks, 'ask') + ' not done ' + inScope('notifications'));
  const items = mentionItems.filter(m => (!q || [m.sender, m.channel, m.text].join('\n').toLowerCase().includes(q))
    && (!f.asks || asksYou([m])) && !(f.hidedone && tri(m).done));
  result('notifications', items.length, mentionItems.length);
  keepFocus('mentions', () => paint('mentions', JSON.stringify([items, f, scopeFor('notifications'), midnight(), agent, asker, followData, [...openPanels], [...busy]]),
    () => items.length ? mentionGroups(items) : noMatch('notifications',
      'No mentions reached the bot ' + inScope('notifications') + '. "Fetch live from Slack" asks Slack directly.')));
}
async function loadMentions(force) {
  // the timed refresh never rebuilds the list under a note being typed
  if (!force && document.activeElement && document.activeElement.matches('#mentions textarea')) return;
  try {
    const scope = scopeFor('notifications');
    const d = await api(scope === 'away' ? '/api/mentions?away=1' : '/api/mentions?hours=' + HOURS[scope]);
    if (scope !== scopeFor('notifications')) return;  // an answer for a scope that was left
    mentionItems = d.items;
    paintMentions();
  } catch (e) { fail('mentions', 'mentions', e); }
}
async function fetchLive() {
  const b = $('live'), out = $('live-out');
  b.disabled = true; b.setAttribute('aria-busy', 'true'); b.textContent = 'Fetching from Slack…';
  out.hidden = false; out.textContent = 'Asking Slack. This can take up to two minutes.';
  try {
    const r = await post('/api/live?hours=' + Math.ceil(hoursOf()));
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
// A resume command an agent line or a reply spells: `cd <dir> && omp --resume <id>`, `claude --resume <id>`.
const CMD = /(?:cd [^\s`]+ && )?(?:omp|claude) --resume [A-Za-z0-9_-]{8,}/;
const isCmd = s => (CMD.exec(s) || [''])[0] === s;
const INLINE = new RegExp(/<(https:\/\/[^|>\s]+)(?:\|([^>\n]*))?>|`([^`\n]+)`|\*\*([^*\n]+)\*\*|(https:\/\/[^\s<>()|]*[^\s<>()|.,;:!?'"])/.source
  + '|(' + CMD.source + ')', 'g');
function inline(s) {
  const out = [], link = (href, text) => el('a', {href, target: '_blank', rel: 'noopener noreferrer'}, text);
  let i = 0, m;
  INLINE.lastIndex = 0;
  while ((m = INLINE.exec(s))) {
    out.push(s.slice(i, m.index), ...(m[1] ? [link(m[1], m[2] || m[1])]
      : m[3] !== undefined ? (isCmd(m[3]) ? cmdCopy(m[3]) : [el('code', null, m[3])])
      : m[4] !== undefined ? [el('strong', null, m[4])] : m[5] ? [link(m[5], m[5])] : cmdCopy(m[6])));
    i = INLINE.lastIndex;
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
// A bot reply: the digest's section names as small sentence-case labels over their sections; the
// sections that only say "None." as one quiet closing line.
function replyBody(text) {
  const s = sections(text), out = [];
  for (const p of s.parts) out.push(p.label ? el('h4', {class: 'sec'}, p.label) : null, ...markdown(p.body));
  if (s.none.length) out.push(el('p', {class: 'extra'}, noneLine(s.none)));
  return out.filter(Boolean);
}
// showModel: the model is named on the head line only where it differs from the run before
// (older) in the list; the head line's title always has it.
function runCard(r, showModel) {
  const n = r.mentions.length, id = 'r' + uid(r.key);
  const c = controls(id, [r], 'bot reply, ' + when(r.started_at), MARKED);
  const who = [...new Set(r.mentions.map(m => m.sender))];
  const d = el('details', null, el('summary', null, plural(n, 'mention') + ':',
    ...who.slice(0, 4).flatMap((w, i) => [avatar(w), w + (i < who.length - 1 && i < 3 ? ',' : '')]),
    who.length > 4 ? ' and ' + (who.length - 4) + ' more' : null),
    ...collapse(r.mentions).map(g => mentionRow(g, id + '-')));
  d.open = openRuns.has(r.session_id);
  d.addEventListener('toggle', () => {
    if (d.open) openRuns.add(r.session_id); else openRuns.delete(r.session_id);
    fit();
  });
  return el('article', {class: 'run' + (tri(r).done ? ' done' : ''), id: 'run-' + uid(r.key)},
    el('div', {class: 'run-head', title: 'Model: ' + (r.model || 'unknown')}, c.more,
      el('span', {class: 'who num'}, stamp(r.started_at)),
      showModel ? el('span', {class: 'quiet'}, r.model || 'model unknown') : null,
      r.silent ? chip('t-mute', 'Silent') : null,
      looksFailed(r.reply) ? chip('t-err', 'Error') : null,
      r.away ? chip('t-ask', 'Catch-up') : null, r.away ? el('span', {class: 'quiet num'}, win(r.away)) : null,
      ...sessChips(r.sessions), c.tick),
    r.silent ? null : linkIds(el('div', {class: 'reply'}, ...(r.reply ? replyBody(r.reply) : [el('p', null,
      '(no reply recorded for this run)')])), r.sessions),
    c.panel,
    n ? d : el('p', {class: 'extra'}, 'No mention blocks in this run.'));
}
function paintReplies() {
  if (!replyData) return;
  const d = replyData, f = F.replies;
  // ponytail: the toggles filter the loaded page only; "N older runs not loaded" says so.
  // Move them into /api/replies if 500 loaded runs ever fall short.
  const hasFu = r => fusOf([r.key, ...r.mentions.map(m => m.key)]).length > 0;
  const items = d.items.filter(r => (f.silent || !r.silent) && !(f.hidedone && tri(r).done) && (!f.hasfu || hasFu(r)));
  const older = d.total - d.items.length;
  result('replies', items.length, d.total, older > 0 && replyLimit < 500 && [plural(older, 'older run') + ' not loaded',
    () => { replyLimit = Math.min(500, replyLimit + 50); loadReplies(true); }]);
  keepFocus('replies', () => paint('replies', JSON.stringify([d, f, SCOPE, midnight(), agent, asker, followData, [...openPanels], [...busy]]),
    () => items.length ? items.map((r, i) => runCard(r, !items[i + 1] || items[i + 1].model !== r.model))
      : d.items.length && !activeOf('replies').length ? empty('Only silent runs ' + inScope('replies') + ' ('
        + d.items.length + '): the bot had nothing to say. "Show silent" lists them.')
      : noMatch('replies', 'The bot has not replied ' + inScope('replies') + ': no cron run has woken the model.')));
}
async function loadReplies(force) {
  // the timed refresh never rebuilds the list under a note being typed
  if (!force && document.activeElement && document.activeElement.matches('#replies textarea')) return;
  const q = F.replies.q.trim(), scope = SCOPE;
  try {
    const d = await api('/api/replies?limit=' + replyLimit + '&q=' + encodeURIComponent(q) + '&hours=' + HOURS[scope]);
    if (q !== F.replies.q.trim() || scope !== SCOPE) return;  // a stale answer
    count('replies', d.open, 't-accent', d.open + (d.open === 1 ? ' bot reply' : ' bot replies') + ' not done ' + inScope('replies'));
    replyData = {...d, q};
    paintReplies();
  } catch (e) { fail('replies', 'bot replies', e); }
}

// --- follow-ups: every Ask and every agent session, grouped into threads, each linked back to
// what it is about
// The follow-up a chain started from (the server's root_key): its source_key is the root source.
function rootOf(f, byId) {
  for (let p, i = 0; i < 50 && (p = parentOf(f, byId)); i++) f = p;  // 50 guards a bad store
  return f;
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
    head ? el('p', {class: 'extra num line'}, stamp(f.at), statusWord(f),
      mixed ? chip(f.mode === 'ask' ? 't-info' : 't-follow', f.mode === 'ask' ? 'Ask' : 'Agent') : null) : null,
    el('p', {class: f.question ? 'q' : 'q quiet'}, f.question || DEFAULT_Q),
    ctx ? el('p', {class: 'extra'}, ctxOf(f)) : null,
    f.status === 'failed' && f.message ? el('p', {class: 'extra err'}, f.message) : null,
    f.answer ? el('div', {class: 'reply'}, ...markdown(f.answer)) : null);
}
// The auto turn: what the sessions hook knows of the session. report: show its final report (not
// when a later turn of the thread already shows the same text).
function autoTurn(f, head, report) {
  return el('div', {class: 'turn', id: 'fup-' + f.id},
    head ? el('p', {class: 'extra num line'}, stamp(f.at), statusWord(f), chip('t-auto', 'Auto')) : null,
    el('p', {class: 'q quiet'}, 'Started by the watcher: ' + sessLabel(f.auto_kind) + ' session'),
    f.answer ? (report ? el('div', {class: 'reply'}, ...markdown(f.answer)) : null)
      : el('p', {class: 'extra'}, f.running ? 'Running. Its final report shows here when it ends.'
        : f.status === 'unknown' ? 'No status: the sessions hook does not list this session.'
        : 'No final report found for this session.'));
}
// "From" parts of one source. "Bob, #dev" (a notification): avatar, name, channel pill;
// "bot reply, Fri 6 Nov 10:20": pill, date
function fromOf(key, label) {
  const cut = label.lastIndexOf(', '), src = text => linkTo(key, text, 'Go to the source: ' + label);
  return label.startsWith('bot reply') ? [pill('t-mute', 'Bot reply'), src(label.slice(11) || label)]
    : cut > 0 && !label.startsWith('follow-up: ')
      ? [avatar(label.slice(0, cut)), src(label.slice(0, cut)), chanPill(label.slice(cut + 2))]
      : [src(label)];
}
function fuThread(turns, byId) {
  const newest = turns[0], oldest = turns[turns.length - 1];
  // panel state hangs on the oldest turn's id: it never changes while the thread grows
  const c = controls('f' + oldest.id, turns, 'follow-up thread, ' + when(newest.at), MARKED, [newest.key]);
  const root = rootOf(oldest, byId), auto = turns.find(f => f.mode === 'auto'), many = turns.length > 1;
  const ask = turns.some(f => f.mode === 'ask'), agentTurn = turns.some(f => f.mode === 'agent');
  const mixed = ask && agentTurn || !!auto && many;
  const session = (turns.find(f => f.session) || {}).session, resume = (turns.find(f => f.resume) || {}).resume;
  const ctxs = [...new Set(turns.filter(f => f !== auto).map(ctxOf))];
  // every notification and bot reply that names the session of an auto thread
  const from = root === auto ? auto.sources.flatMap((k, i) => fromOf(k, auto.source_labels[i] || 'its source'))
    : fromOf(root.source_key, root.source_label || 'its source');
  return el('article', {class: 'run' + (isDone(turns) ? ' done' : ''), id: 'fth-' + oldest.id},
    el('div', {class: 'run-head'}, c.more,
      auto ? chip('t-auto', 'Auto')
        : chip(ask && agentTurn ? 't-mute' : ask ? 't-info' : 't-follow', ask && agentTurn ? 'Mixed' : ask ? 'Ask' : 'Agent'),
      auto ? el('span', {class: 'quiet'}, sessLabel(auto.auto_kind)) : null,
      el('span', {class: 'who num'}, stamp(newest.at)),
      statusWord({running: turns.some(f => f.running), status: newest.status}),
      turns.length > 1 ? el('span', {class: 'quiet num'}, turns.length + ' turns') : null, c.tick),
    el('p', {class: 'extra from line'}, 'From', ...from,
      ctxs.length === 1 && ctxs[0] ? el('span', null, '\u00b7 ' + ctxs[0]) : null),
    auto && (auto.targets.length || auto.runs) ? el('p', {class: 'extra line'},
      ...auto.targets.map(t => pill('t-mute', t)),
      auto.runs ? el('span', {class: 'num'}, plural(auto.runs, 'run')) : null) : null,
    session && !resume ? el('p', {class: 'extra'}, 'Session ', el('span', {class: 'mono'}, session)) : null,
    resume ? resumeLine(resume) : null,
    ...[...turns].reverse().map(f => f === auto
      ? autoTurn(f, many, !turns.some(x => x !== auto && x.answer === auto.answer))
      : fuTurn(f, many, mixed, ctxs.length > 1)),
    c.panel);
}
// The Follow-ups filters (keys of F.followups) that hide a thread.
function hiddenBy(t, f) {
  const out = [];
  if (f.hidedone && isDone(t)) out.push('hidedone');
  if (!inSpan(t, Date.now() - HOURS[SCOPE] * 3600000)) out.push('scope');
  if (f.running && !t.some(x => x.running)) out.push('running');
  if (f.agent && !t.some(x => x.mode !== 'ask')) out.push('agent');
  return out;
}
function paintFollowups() {
  if (!followData) return;
  const all = followData.items, f = F.followups, {byId, threads} = fuThreads(all), note = followData.note;
  const list = threads.filter(t => !hiddenBy(t, f).length);
  const open = openThreads(all, Date.now() - HOURS[SCOPE] * 3600000);
  count('followups', open, 't-follow', plural(open, 'follow-up thread') + ' not done ' + inScope('followups'));
  result('followups', list.length, threads.length);
  keepFocus('followups', () => paint('followups', JSON.stringify([all, note, f, SCOPE, midnight(), agent, asker, [...openPanels], [...busy]]),
    () => [note ? el('p', {class: 'note err', role: 'status'}, note) : null, ...(list.length ? list.map(t => fuThread(t, byId))
      : [noMatch('followups', 'No follow-ups ' + inScope('followups') + '.'
        + (VIEW ? '' : ' "Follow up" on a notification or a bot reply starts one.'))])].filter(Boolean)));
}
async function loadFollowups(force) {
  // the timed refresh never rebuilds a list under a follow-up being typed
  if (!force && document.activeElement && document.activeElement.matches('textarea')) return;
  try {
    const d = await api('/api/followups');
    for (const f of d.items) {  // ticked like any row: key "f:<id>"; an auto thread's id is its key ("s:<session id>")
      f.key = f.mode === 'auto' ? f.id : 'f:' + f.id;
      f.triage = {done: !!f.done, done_at: f.done_at};
    }
    followData = d;
    repaint();  // panels on the other tabs list them too; paint() skips what did not change
  } catch (e) { fail('followups', 'follow-ups', e); }
}

// --- activity
async function loadActivity() {
  const errOnly = F.activity.erronly, scope = SCOPE;
  try {
    const d = await api('/api/activity?limit=' + activityLimit + '&hours=' + HOURS[scope]);
    count('activity', d.errors, 't-err', plural(d.errors, 'run') + ' ended in an error in the last ' + SPAN[scope]);
    paint('counts', JSON.stringify(d.counts), () => Object.keys(OUTCOME).map(k =>
      el('div', null, el('dt', null, OUTCOME[k]), el('dd', null, Number(d.counts[k] || 0).toLocaleString()))));
    const items = errOnly ? d.items.filter(i => i.outcome === 'error') : d.items;
    const older = d.total - d.items.length;  // the tally names every run on record, not the loaded page
    result('activity', items.length, d.total, older > 0 && activityLimit < 2000 && [plural(older, 'older run') + ' not loaded',
      () => { activityLimit = Math.min(2000, activityLimit + 200); loadActivity(); }]);
    paint('activity', JSON.stringify([items, errOnly]), () => {
      if (!items.length) return noMatch('activity', 'No runs recorded yet.');
      // no Status column: the outcome chip says it; a status the outcome does not imply is in Detail
      const row = i => {
        const note = statusNote(i), parts = [i.error ? el('span', {class: 'err'}, String(i.error)) : null,
          note ? el('span', {class: 'quiet'}, note) : null,
          i.away ? el('span', {class: 'quiet num'}, 'away ' + win(i.away)) : null].filter(Boolean);
        return el('tr', null, el('td', {class: 'num', 'data-label': 'Claimed'}, when(i.claimed_at)),
          el('td', {class: 'num', 'data-label': 'Finished'}, when(i.finished_at)),
          el('td', {'data-label': 'Outcome'}, chip(TONE[i.outcome] || 't-mute', OUTCOME[i.outcome] || String(i.outcome)),
            i.away ? ' ' : null, i.away ? chip('t-ask', 'Catch-up') : null),
          el('td', {'data-label': 'Detail'}, ...parts.flatMap((p, k) => k ? [sep(), p] : [p])));
      };
      return el('div', {class: 'scroll'}, el('table', null,
        el('thead', null, el('tr', null, ...['Claimed', 'Finished', 'Outcome', 'Detail'].map(
          h => el('th', {scope: 'col'}, h)))),
        el('tbody', null, ...items.map(row))));
    });
  } catch (e) { fail('activity', 'activity', e); }
}

// --- reviews
async function loadReviews() {
  try {
    const d = await api('/api/reviews');
    count('reviews', d.running, 't-ok', plural(d.running, 'review session') + ' running');
    paint('reviews', JSON.stringify(d), () => {
      if (!d.rows.length) {
        return d.setup ? el('p', {class: 'note'}, 'No review sessions recorded. The background review agent is opt-in: set ',
          el('code', {class: 'cmd'}, 'SLACK_REVIEW_AGENT'), ' in ', el('code', {class: 'cmd'}, '~/.hermes/.env'),
          ' (SKILL.md, "Background review agent").') : empty(d.note || 'No review sessions.');
      }
      const cols = Object.keys(d.rows[0]);
      return el('div', {class: 'scroll'}, el('table', null,
        el('thead', null, el('tr', null, ...cols.map(c => el('th', {scope: 'col'}, c)))),
        el('tbody', null, ...d.rows.map(r => el('tr', null, ...cols.map(
          c => el('td', {class: c === 'RESUME' || c === 'SESSION' ? 'mono' : '', 'data-label': c}, String(r[c] ?? ''))))))));
    });
  } catch (e) { fail('reviews', 'review sessions', e); }
}

// --- tabs (state in the URL hash, arrow keys move between them)
const LOAD = {notifications: loadMentions, replies: loadReplies, followups: loadFollowups, activity: loadActivity,
  reviews: loadReviews};
function centreTab() {  // on a phone the strip scrolls sideways: keep the open tab in view
  const on = $('tab-' + tab), strip = on.parentNode;
  strip.scrollLeft = on.offsetLeft - strip.offsetLeft - (strip.clientWidth - on.offsetWidth) / 2;
}
function show(name, focus, force) {
  tab = TABS.includes(name) ? name : 'notifications';
  for (const t of TABS) {
    const on = t === tab;
    $('tab-' + t).setAttribute('aria-selected', on);
    $('tab-' + t).tabIndex = on ? 0 : -1;
    $('panel-' + t).hidden = !on;
  }
  if (focus) $('tab-' + tab).focus();
  centreTab();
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
// "#followups/s:<session id>" is the deep link of that session's thread; else the hash names a tab
function route(fallback) {
  const hash = location.hash.slice(1), cut = hash.indexOf('/');
  return cut > 0 && hash.slice(cut + 1).startsWith('s:') ? jumpTo(hash.slice(cut + 1)) : show(hash || fallback);
}
addEventListener('hashchange', () => route());

// --- filter bar: one per tab, built from BARS (above, with the stored state)
// the hours the live fetch asks Slack for: the scope, or back to the start of the catch-up on "Away"
const hoursOf = () => awayView && away ? Math.min(2160, Math.max(1, (Date.now() - Date.parse(away.from)) / 3600000))
  : HOURS[SCOPE];
// what a tab's time control shows: the shared scope, or "away" on Notifications while that view is on
const scopeFor = name => name === 'notifications' && awayView ? 'away' : SCOPE;
const inScope = name => scopeFor(name) === 'away' ? 'while you were away' : 'in the last ' + SPAN[SCOPE];
function saveFilters() {
  try {
    localStorage.setItem('smw-filters', JSON.stringify({v: 3, tab, scope: SCOPE, ...F}));
  } catch (e) { /* this page only */ }
}
// One time scope for Notifications, Bot replies and Follow-ups (and the Activity badge): a change
// on one tab changes all. "away" (Notifications only) is a view of the newest catch-up; it leaves
// the scope of the other tabs as it is.
function setScope(value) {
  awayView = value === 'away';
  if (!awayView) SCOPE = value;
  saveFilters();
  for (const name of Object.keys(BARS)) syncBar(name);
  replyLimit = 50;  // a new scope starts on its first page
  loadMentions(true); loadReplies(true); paintFollowups(); loadActivity();
}
// What differs from the defaults on a tab, as [{key, label}]: the chips under the bar. The time
// scope has no chip: its control already shows it.
function activeOf(name) {
  const cfg = BARS[name], f = F[name], out = [];
  for (const [key, label] of cfg.toggles) if (f[key]) out.push({key, label});
  const q = (f.q || '').trim();
  if (q) out.push({key: 'q', label: 'Search: ' + (q.length > 28 ? q.slice(0, 27) + '\u2026' : q)});
  return out;
}
function setFilter(name, key, value) {
  F[name][key] = value;
  saveFilters();
  syncBar(name);
  BARS[name].apply(key);
}
function clearAll(name) {
  Object.assign(F[name], defaults(name));
  saveFilters();
  syncBar(name);
  // the button that was pressed is gone
  $('filters-' + name).querySelector('input, [aria-checked=true], button').focus();
  BARS[name].apply('q');
}
// Zero results: say which filters are on and offer the way out; `plain` when none is.
function noMatch(name, plain) {
  const on = activeOf(name);
  if (!on.length) return empty(plain);
  const clear = el('button', {type: 'button'}, 'Clear all');
  clear.addEventListener('click', () => clearAll(name));
  return el('p', {class: 'note'}, 'Nothing matches ' + on.map(a => a.label).join(' + ') + '.', clear);
}
const bars = {};
function buildBar(name) {
  const cfg = BARS[name], root = $('filters-' + name), ui = bars[name] = {seg: {}, tog: {}}, parts = [];
  if (cfg.search) {
    ui.q = el('input', {type: 'search', id: 'q-' + name, placeholder: cfg.search, 'aria-label': cfg.search,
      'aria-keyshortcuts': '/'});
    ui.clear = el('button', {type: 'button', class: 'clear', 'aria-label': 'Clear search'}, icon('x'));
    let typing;
    ui.q.addEventListener('input', () => {
      F[name].q = ui.q.value;
      saveFilters();
      syncBar(name);
      clearTimeout(typing);
      typing = setTimeout(() => cfg.apply('q'), 200);
    });
    ui.clear.addEventListener('click', () => { setFilter(name, 'q', ''); ui.q.focus(); });
    ui.q.addEventListener('keydown', e => { if (e.key === 'Escape' && ui.q.value) setFilter(name, 'q', ''); });
    parts.push(el('div', {class: 'search'}, icon('search'), ui.q, ui.clear));
  }
  if (cfg.scoped) {  // a radio group: one tab stop, the arrow keys move and select
    // "Away" (Notifications) shows only while a catch-up is recorded
    const all = name === 'notifications' ? [...SCOPES, ['away', 'Away']] : SCOPES;
    const seg = el('div', {class: 'seg', role: 'radiogroup', 'aria-label': 'Time scope'});
    all.forEach(([value, label]) => {
      const b = ui.seg[value] = el('button', {type: 'button', role: 'radio'}, label);
      b.addEventListener('click', () => setScope(value));
      b.addEventListener('keydown', e => {
        const opts = all.map(o => o[0]).filter(v => !ui.seg[v].hidden), n = opts.length, i = opts.indexOf(value);
        const to = {ArrowRight: i + 1, ArrowDown: i + 1, ArrowLeft: i - 1, ArrowUp: i - 1, Home: 0, End: n - 1}[e.key];
        if (to === undefined) return;
        e.preventDefault();
        const next = opts[(to + n) % n];
        setScope(next);
        ui.seg[next].focus();
      });
      seg.append(b);
    });
    // 640px and narrower: the toggle chips sit behind this button
    ui.more = el('button', {type: 'button', class: 'more', 'aria-expanded': 'false', 'aria-controls': 'tg-' + name});
    ui.more.addEventListener('click', () => ui.more.setAttribute('aria-expanded', String(root.classList.toggle('open'))));
    parts.push(seg, ui.more);
  }
  const toggles = el('div', {class: 'toggles', id: 'tg-' + name});
  for (const [key, label, tone] of cfg.toggles) {
    const b = ui.tog[key] = el('button', {type: 'button', class: 'tog ' + tone}, icon('check'), label);
    b.addEventListener('click', () => setFilter(name, key, !F[name][key]));
    toggles.append(b);
  }
  ui.count = el('span');
  parts.push(toggles, el('span', {class: 'tally num', role: 'status'}, el('span', {class: 'vh'}, 'Showing '),
    ui.count, el('span', {class: 'vh'}, ' ' + cfg.noun)));
  if (name === 'notifications') {
    const live = el('button', {type: 'button', id: 'live', class: 'act'}, 'Fetch live from Slack');
    live.addEventListener('click', fetchLive);
    parts.push(live);
  }
  ui.active = el('div', {class: 'active', hidden: ''});
  root.append(...parts, ui.active);
  syncBar(name);
}
// The controls of a bar follow F; then the chips under it.
function syncBar(name) {
  const f = F[name], ui = bars[name], scope = scopeFor(name);
  if (!ui) return;  // a bar that is not built yet draws itself from F and SCOPE
  if (ui.q) {
    if (ui.q.value !== f.q) ui.q.value = f.q;
    ui.clear.hidden = !f.q;
  }
  for (const [value, b] of Object.entries(ui.seg)) {
    b.setAttribute('aria-checked', String(value === scope));
    b.tabIndex = value === scope ? 0 : -1;
  }
  if (ui.seg.away) ui.seg.away.hidden = !away && !awayView;  // never hide the checked segment
  for (const [key, b] of Object.entries(ui.tog)) b.setAttribute('aria-pressed', String(f[key]));
  if (ui.more) ui.more.textContent = 'Filters (' + Object.keys(ui.tog).filter(key => f[key]).length + ')';
  drawActive(name);
}
// Under the bar, only when there is something to say: one removable chip per active filter and
// "Clear all"; what is older than the loaded page as a quiet suffix with "Show older".
function drawActive(name) {
  const ui = bars[name], on = activeOf(name), sig = JSON.stringify([on, ui.older && ui.older[0]]);
  if (ui.sig === sig) return;  // a refresh never replaces a focused chip
  ui.sig = sig;
  const had = ui.active.contains(document.activeElement), kids = on.map(a => {
    const b = el('button', {type: 'button', class: 'xchip', 'aria-label': 'Remove filter: ' + a.label}, a.label, icon('x'));
    b.addEventListener('click', () => setFilter(name, a.key, defaults(name)[a.key]));
    return b;
  });
  if (on.length) {
    const clear = el('button', {type: 'button', class: 'link'}, 'Clear all');
    clear.addEventListener('click', () => clearAll(name));
    kids.push(clear);
  }
  if (ui.older) {
    const more = el('button', {type: 'button', class: 'link'}, 'Show older');
    more.addEventListener('click', () => ui.older[1]());
    kids.push(el('span', {class: 'older'}, ui.older[0] + ' \u00b7 ', more));
  }
  ui.active.hidden = !kids.length;
  ui.active.replaceChildren(...kids);
  if (had) (ui.active.querySelector('button') || $('filters-' + name).querySelector('input, button')).focus();
}
// The count in the bar ("15 of 90"); older: [text, load more] when the server has more than is loaded.
function result(name, n, total, older) {
  const ui = bars[name], text = n.toLocaleString() + ' of ' + total.toLocaleString();
  if (ui.count.textContent !== text) ui.count.textContent = text;
  ui.older = older || null;
  drawActive(name);
}
Object.keys(BARS).forEach(buildBar);
// "/" puts the caret in the search field of the open tab, unless a field already has it
addEventListener('keydown', e => {
  const q = bars[tab] && bars[tab].q;
  if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey || !q || e.target.closest('input, textarea, [contenteditable]')) return;
  e.preventDefault();
  q.focus();
  q.select();
});
// Notifications from the keyboard: j / k walk the rows that show, x ticks "Done" on the focused
// row, f opens its follow-up panel. Never while a field has the caret.
const rowsOf = () => [...$('mentions').querySelectorAll('.row')].filter(r => r.offsetParent);
addEventListener('keydown', e => {
  if (tab !== 'notifications' || e.ctrlKey || e.metaKey || e.altKey || !(VIEW ? 'jkx' : 'jkxf').split('').includes(e.key)
      || e.target.closest('input:not([type=checkbox]), textarea, select, [contenteditable]')) return;
  const rows = rowsOf(), cur = document.activeElement.closest('#mentions .row'), i = rows.indexOf(cur);
  if (e.key === 'j' || e.key === 'k') {
    const to = rows[i < 0 ? 0 : Math.max(0, Math.min(rows.length - 1, i + (e.key === 'j' ? 1 : -1)))];
    if (!to) return;
    e.preventDefault();
    to.focus();  // scrolls it into view; scroll-padding clears the sticky bar and the status line
  } else if (cur) {
    e.preventDefault();
    if (e.key === 'f') return cur.querySelector(':scope > .fu').click();
    cur.querySelector('.tick input').click();
    const left = rowsOf();  // a ticked row moves to "Done": the focus stays at its place in the list
    if (left.length) left[Math.min(Math.max(i, 0), left.length - 1)].focus();
  }
});
addEventListener('resize', fit);

loadStatus();
route(saved.tab);  // the hash wins; filters are already applied
for (const t of TABS) if (t !== tab) LOAD[t]();  // once, for the tab counts
const loadAll = () => Promise.all([loadStatus(), ...TABS.map(t => LOAD[t]())]);
$('retry').addEventListener('click', async () => {
  const b = $('retry');
  if (b.getAttribute('aria-busy')) return;
  b.setAttribute('aria-busy', 'true');
  b.textContent = 'Trying\u2026';
  await loadAll();
  b.removeAttribute('aria-busy');
  b.textContent = 'Try again';
});
setInterval(() => {  // never the live fetch
  if (offline) return loadAll();  // back again: every tab catches up, also one that never loaded
  loadStatus(); LOAD[tab](); if (tab !== 'followups') loadFollowups();
}, 30000);
// ponytail: auto threads are left out, a session can run for an hour; the 30 s refresh shows its end
setInterval(() => { if (!offline && followData && followData.items.some(f => f.running && f.mode !== 'auto')) loadFollowups(); }, 3000);
</script>
</body>
</html>
"""


if __name__ == "__main__":
    sys.exit(main())
