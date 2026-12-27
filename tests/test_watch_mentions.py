#!/usr/bin/env python3
"""Tests for skills/slack/slack-mention-watch/scripts/watch_mentions.py (no network).

Run:  python3 -m unittest -v tests.test_watch_mentions
"""

import email.message
import importlib.util
import io
import json
import os
import re
import tempfile
import unittest
import urllib.error
import urllib.parse
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "skills/slack/slack-mention-watch/scripts/watch_mentions.py"
_spec = importlib.util.spec_from_file_location("watch_mentions_under_test", SCRIPT)
wm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wm)

UID = "U0TESTUSER"
BOT_UID = "U0HERMESBOT"


class FakeResp(io.BytesIO):
    def __init__(self, payload, headers=None):
        super().__init__(json.dumps(payload).encode())
        self.headers = email.message.Message()
        for k, v in (headers or {}).items():
            self.headers[k] = v

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class FakeSlack:
    """Routes requests by Slack method name; records every request."""

    def __init__(self, routes, headers=None):
        # auth.test answers per token: the user token's owner is UID, the bot token's is BOT_UID
        self.routes, self.requests = {"auth.test": self.whoami, **routes}, []
        self.headers = headers  # response headers, e.g. {"x-oauth-scopes": "..."}

    @staticmethod
    def whoami(req):
        bot = req.headers["Authorization"] == "Bearer xoxb-bot"
        return {"ok": True, "user_id": BOT_UID if bot else UID}

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        method = urllib.parse.urlparse(req.full_url).path.rsplit("/", 1)[1]
        r = self.routes[method]
        r = r(req) if callable(r) else r
        if isinstance(r, Exception):
            raise r
        return FakeResp(r, self.headers)

    def methods(self):
        return [urllib.parse.urlparse(r.full_url).path.rsplit("/", 1)[1] for r in self.requests]

    def auth_tokens(self):
        return [r.headers["Authorization"] for r in self.requests if "auth.test" in r.full_url]


def search_payload(*matches):
    return {"ok": True, "messages": {"matches": list(matches)}}


def match(ts, user="U1CAROL", text=f"hey <@{UID}> look", **kw):
    m = {"ts": ts, "user": user, "username": "carol", "text": text,
         "channel": {"id": "C1", "name": "general"}, "permalink": f"https://x/p{ts}"}
    m.update(kw)
    return m


def reacted(ts, *users, name="thumbsup", user="U1CAROL", text="re"):
    """A conversations.replies message carrying one reaction by `users`."""
    return {"ts": ts, "user": user, "text": text,
            "reactions": [{"name": name, "users": list(users), "count": len(users)}]}


def replies_route(msgs):
    """conversations.replies route that behaves like Slack: the thread root is the oldest
    message; a `ts` that is not the root returns only that message; `oldest`+`inclusive`
    returns the root plus every message with ts >= oldest."""
    def route(req):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query).items()}
        root = min(msgs, key=lambda r: float(r["ts"]))["ts"] if msgs else None
        if q["ts"] != root:
            return {"ok": True, "messages": [r for r in msgs if r["ts"] == q["ts"]]}
        if "oldest" in q and q.get("inclusive") == "true":
            return {"ok": True, "messages": [r for r in msgs if r["ts"] == root
                                             or float(r["ts"]) >= float(q["oldest"])]}
        return {"ok": True, "messages": list(msgs)}
    return route


def paged_route(n, page=None):
    """conversations.replies over a thread of n messages (msg1 = root), earliest first, `limit` per
    page. `page(cursor, answer)` can replace an answer."""
    def route(req):
        q = query_of(req)
        start, size = int(q.get("cursor", "c0")[1:]), int(q["limit"])
        end = start + size
        d = {"ok": True, "has_more": end < n,
             "messages": [{"ts": f"{1000 + i}.0", "user": "U2BOB", "text": f"msg{i}"}
                          for i in range(start + 1, min(end, n) + 1)],
             "response_metadata": {"next_cursor": f"c{end}" if end < n else ""}}
        return page(q.get("cursor"), d) if page else d
    return route


def http_429():
    hdrs = email.message.Message()
    hdrs["Retry-After"] = "1"
    return urllib.error.HTTPError("https://slack.com/api/x", 429, "Too Many", hdrs, None)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.state = d / "state.json"
        dotenv = d / ".env"
        dotenv.write_text(f"SLACK_ALLOWED_USERS={UID},U9OTHER\nSLACK_BOT_TOKEN=xoxb-bot\n")
        self.env = {"HERMES_DOTENV": str(dotenv), "SLACK_MENTION_STATE_FILE": str(self.state),
                    "SLACK_USER_READ_TOKEN": "xoxp-user", "TZ": "UTC",
                    # the fixtures use last_ts 1000: without this every tick is a catch-up tick
                    "SLACK_MENTION_CATCHUP_MINS": "0"}
        self.addCleanup(wm.time.tzset)  # runs after os.environ is restored
        patches = [mock.patch.dict(os.environ, self.env, clear=True),
                   mock.patch.object(wm.time, "sleep")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        wm.time.tzset()
        self.addCleanup(self.tmp.cleanup)
        # last_ts well in the past so test fixtures count as new
        self.write_state("1000.000000", [])

    def write_state(self, last_ts, seen):
        self.state.write_text(json.dumps({"last_ts": last_ts, "seen": seen}))

    def read_state(self):
        return json.loads(self.state.read_text())

    def run_main(self, fake, *argv):
        buf = io.StringIO()
        with mock.patch.object(wm, "urlopen", fake), redirect_stdout(buf):
            code = wm.main(list(argv))
        return code, buf.getvalue()


class ReadOnly(Base):
    def test_write_methods_rejected_before_any_request(self):
        fake = FakeSlack({})
        with mock.patch.object(wm, "urlopen", fake):
            for method in ("chat.postMessage", "reactions.add", "conversations.join",
                           "conversations.mark", "chat.delete"):
                with self.assertRaises(ValueError):
                    wm.api(method, "xoxp-user", channel="C1")
        self.assertEqual(fake.requests, [])

    def test_only_get_without_body(self):
        fake = FakeSlack({"search.messages": search_payload(match("2000.000100")),
                          "users.info": {"ok": True, "user": {"name": "alice"}}})
        self.run_main(fake)
        fake2 = FakeSlack({"auth.test": {"ok": True, "user": "alice"},
                           "search.messages": search_payload()})
        self.run_main(fake2, "--check")
        for req in fake.requests + fake2.requests:
            self.assertEqual(req.get_method(), "GET")
            self.assertIsNone(req.data)
            self.assertIn(urllib.parse.urlparse(req.full_url).path.rsplit("/", 1)[1], wm.READ_METHODS)


class Writes(Base):
    def add(self, fake, token="xoxp-user", **params):
        with mock.patch.object(wm, "urlopen", fake):
            return wm.api_write("reactions.add", token,
                                **{"channel": "C1", "timestamp": "2000.1", "name": "eyes", **params})

    def test_non_allowlisted_write_rejected_before_any_request(self):
        fake = FakeSlack({})
        with mock.patch.object(wm, "urlopen", fake):
            for method in ("chat.postMessage", "reactions.remove", "conversations.mark"):
                with self.assertRaises(ValueError):
                    wm.api_write(method, "xoxp-user", channel="C1")
        self.assertEqual(fake.requests, [])

    def test_reactions_add_posts_form_body_with_given_token(self):
        fake = FakeSlack({"reactions.add": {"ok": True}})
        self.add(fake, token="xoxp-react")
        req = fake.requests[0]
        self.assertEqual(req.get_method(), "POST")
        self.assertNotIn("?", req.full_url)
        self.assertEqual(req.headers["Content-type"], "application/x-www-form-urlencoded")
        self.assertEqual(req.headers["Authorization"], "Bearer xoxp-react")
        self.assertEqual(urllib.parse.parse_qs(req.data.decode()),
                         {"channel": ["C1"], "timestamp": ["2000.1"], "name": ["eyes"]})

    def test_already_reacted_counts_as_success(self):
        fake = FakeSlack({"reactions.add": {"ok": False, "error": "already_reacted"}})
        self.assertEqual(self.add(fake)["error"], "already_reacted")

    def test_slack_error_raises(self):
        fake = FakeSlack({"reactions.add": {"ok": False, "error": "missing_scope"}})
        with self.assertRaises(wm.SlackError) as e:
            self.add(fake)
        self.assertEqual(str(e.exception), "reactions.add: missing_scope")

    def test_api_still_refuses_the_write_method(self):
        self.assertEqual(wm.WRITE_METHODS, frozenset({"reactions.add"}))
        self.assertNotIn("reactions.add", wm.READ_METHODS)
        with self.assertRaises(ValueError):
            wm.api("reactions.add", "xoxp-user", channel="C1")


class Modes(Base):
    def test_user_token_uses_search(self):
        fake = FakeSlack({"search.messages": search_payload()})
        self.run_main(fake)
        self.assertEqual(fake.methods(), ["auth.test", "search.messages"])
        q = urllib.parse.parse_qs(urllib.parse.urlparse(fake.requests[1].full_url).query)
        self.assertEqual(q["query"], [f"<@{UID}>"])
        self.assertEqual(fake.requests[1].headers["Authorization"], "Bearer xoxp-user")

    def test_watched_user_precedence(self):
        def query(fake):
            req = [r for r in fake.requests if "search.messages" in r.full_url][0]
            return urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)["query"]
        # token owner beats SLACK_ALLOWED_USERS
        Path(os.environ["HERMES_DOTENV"]).write_text("SLACK_ALLOWED_USERS=U9OTHER\n")
        fake = FakeSlack({"search.messages": search_payload()})
        self.run_main(fake)
        self.assertEqual(query(fake), [f"<@{UID}>"])
        self.assertEqual(fake.auth_tokens(), ["Bearer xoxp-user"])
        # failed auth.test falls back to SLACK_ALLOWED_USERS
        fake = FakeSlack({"auth.test": {"ok": False, "error": "invalid_auth"},
                          "search.messages": search_payload()})
        self.run_main(fake)
        self.assertEqual(query(fake), ["<@U9OTHER>"])
        # explicit SLACK_MENTION_USER_ID beats both, no identity lookup
        os.environ["SLACK_MENTION_USER_ID"] = "U5EXPLICIT"
        fake = FakeSlack({"search.messages": search_payload()})
        self.run_main(fake)
        self.assertEqual(query(fake), ["<@U5EXPLICIT>"])
        self.assertNotIn("auth.test", fake.methods())

    def test_no_user_token_uses_history_with_bot_token(self):
        del os.environ["SLACK_USER_READ_TOKEN"]
        fake = FakeSlack({
            "conversations.list": {"ok": True, "channels": [
                {"id": "C1", "name": "general", "is_member": True},
                {"id": "C2", "name": "random", "is_member": False}]},
            "conversations.history": {"ok": True, "messages": [
                {"ts": "2000.1", "user": "U1CAROL", "text": f"<@{UID}> ping"},
                {"ts": "2000.2", "user": "U1CAROL", "text": "unrelated"}]},
            "users.info": {"ok": True, "user": {"profile": {"display_name": "carol"}}},
            "chat.getPermalink": {"ok": True, "permalink": "https://x/perm"},
        })
        code, out = self.run_main(fake)
        self.assertEqual(code, 0)
        self.assertNotIn("search.messages", fake.methods())
        hist = [r for r in fake.requests if "conversations.history" in r.full_url]
        self.assertEqual(len(hist), 1)  # non-member channel skipped
        self.assertIn("channel=C1", hist[0].full_url)
        self.assertEqual(hist[0].headers["Authorization"], "Bearer xoxb-bot")
        self.assertEqual(out.count("Slack mention"), 1)
        self.assertIn("https://x/perm", out)


class Filtering(Base):
    def test_self_and_bot_messages_dropped(self):
        fake = FakeSlack({"search.messages": search_payload(
            match("2000.1", user=UID),
            match("2000.2", subtype="bot_message"),
            match("2000.3", bot_id="B1"),
            match("2000.4", text=f"real <@{UID}>"),
        ), "users.info": {"ok": True, "user": {"name": "alice"}}})
        _, out = self.run_main(fake)
        self.assertEqual(out.count("Slack mention"), 1)
        self.assertIn("real @alice", out)

    def test_dedupe_across_runs(self):
        routes = {"search.messages": search_payload(match("2000.1")),
                  "users.info": {"ok": True, "user": {"name": "alice"}}}
        _, first = self.run_main(FakeSlack(routes))
        self.assertIn("Slack mention", first)
        # second run: same message still in search results (overlap window)
        self.write_state("2000.1", self.read_state()["seen"])
        _, second = self.run_main(FakeSlack(routes))
        self.assertEqual(second, "")

    def test_nothing_new_prints_nothing(self):
        code, out = self.run_main(FakeSlack({"search.messages": search_payload()}))
        self.assertEqual((code, out), (0, ""))

    def test_older_than_window_ignored(self):
        self.write_state("5000.0", [])
        _, out = self.run_main(FakeSlack({"search.messages": search_payload(match("100.0"))}))
        self.assertEqual(out, "")


class State(Base):
    def test_dry_run_does_not_touch_state(self):
        before = self.state.read_text()
        fake = FakeSlack({"search.messages": search_payload(match("2000.1")),
                          "users.info": {"ok": True, "user": {"name": "alice"}}})
        _, out = self.run_main(fake, "--dry-run")
        self.assertIn("Slack mention", out)
        self.assertEqual(self.state.read_text(), before)

    def test_429_skips_tick_without_advancing(self):
        before = self.state.read_text()
        fake = FakeSlack({"search.messages": lambda req: http_429()})
        code, out = self.run_main(fake)
        self.assertEqual((code, out), (0, ""))
        self.assertEqual(fake.methods(), ["auth.test", "search.messages", "search.messages"])  # one retry
        wm.time.sleep.assert_called_once_with(1)
        self.assertEqual(self.state.read_text(), before)

    def test_successful_run_advances_and_is_private(self):
        self.run_main(FakeSlack({"search.messages": search_payload()}))
        self.assertGreater(float(self.read_state()["last_ts"]), 1000.0)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)

    def test_auth_error_prints_one_line_and_exits_1(self):
        before = self.state.read_text()
        code, out = self.run_main(FakeSlack({"search.messages": {"ok": False, "error": "invalid_auth"}}))
        self.assertEqual(code, 1)
        self.assertEqual(out, "[slack-mention-watch] ERROR: search.messages: invalid_auth\n")
        self.assertEqual(self.state.read_text(), before)


class Formatting(Base):
    def test_mentions_resolved_and_truncated(self):
        names = {UID: "alice", "U2BOB": "bob"}
        name = lambda uid: names[uid]
        self.assertEqual(wm.render_text(f"hi <@{UID}> and <@U2BOB|bobby> in <#C1|general> <!here>", name),
                         "hi @alice and @bobby in #general @here")
        self.assertEqual(wm.render_text(f"<@U2BOB> " + "x" * 1000, name)[:5], "@bob ")
        self.assertEqual(len(wm.render_text("x" * 1000, name)), wm.TEXT_MAX)

    def test_users_info_resolves_display_name(self):
        fake = FakeSlack({"search.messages": search_payload(match("2000.1", text=f"<@{UID}> yo")),
                          "users.info": {"ok": True, "user": {"name": "a", "profile": {"display_name": "alice"}}}})
        _, out = self.run_main(fake)
        self.assertIn("> @alice yo", out)
        self.assertIn("#general from carol", out)
        self.assertIn("https://x/p2000.1", out)
        self.assertIn("at Thu 1970-01-01 00:33", out)


class SelfAlertLoop(Base):
    NAMES = {"ok": True, "user": {"profile": {"display_name": "alice"}}}

    def test_home_channel_matches_dropped(self):
        os.environ["SLACK_HOME_CHANNEL"] = "D0HOME"
        fake = FakeSlack({"search.messages": search_payload(
            match("2000.1", user="U1CAROL", channel={"id": "D0HOME", "is_im": True}),
            match("2000.2")), "users.info": self.NAMES})
        _, out = self.run_main(fake)
        self.assertEqual(out.count("Slack mention"), 1)
        self.assertIn("p2000.2", out)
        self.assertNotIn("D0HOME", self.read_state()["seen"][0])

    def test_home_channel_read_from_dotenv(self):
        dotenv = Path(os.environ["HERMES_DOTENV"])
        dotenv.write_text(dotenv.read_text() + "SLACK_HOME_CHANNEL=C1\n")
        _, out = self.run_main(FakeSlack({"search.messages": search_payload(match("2000.1"))}))
        self.assertEqual(out, "")

    def test_bot_and_ignored_authors_dropped(self):
        os.environ["SLACK_MENTION_IGNORE_USERS"] = "U7HOOK, U8OTHER"
        fake = FakeSlack({"search.messages": search_payload(
            match("2000.1", user=BOT_UID, username="hermes"),  # no bot_id in search matches
            match("2000.2", user="U7HOOK"),
            match("2000.3", user="U8OTHER"),
            match("2000.4")), "users.info": self.NAMES})
        _, out = self.run_main(fake)
        self.assertEqual(out.count("Slack mention"), 1)
        self.assertIn("p2000.4", out)
        self.assertEqual(fake.auth_tokens().count("Bearer xoxb-bot"), 1)

    def test_no_bot_token_skips_bot_check(self):
        Path(os.environ["HERMES_DOTENV"]).write_text(f"SLACK_ALLOWED_USERS={UID}\n")
        fake = FakeSlack({"search.messages": search_payload(match("2000.1")),
                          "users.info": self.NAMES})
        _, out = self.run_main(fake)
        self.assertNotIn("Bearer xoxb-bot", fake.auth_tokens())
        self.assertIn("Slack mention", out)

    def test_rendered_alert_has_no_mention_markup(self):
        for users_info in (self.NAMES, {"ok": False, "error": "missing_scope"}):
            self.write_state("1000.000000", [])
            fake = FakeSlack({"search.messages": search_payload(
                match("2000.1", text=f"<@{UID}> and <@U2BOB> see <@{UID}|alice>")),
                "users.info": users_info})
            _, out = self.run_main(fake)
            self.assertIn("Slack mention", out)
            self.assertNotIn("<@", out)
            self.assertNotIn(UID, out)

    def test_users_info_uses_bot_token(self):
        fake = FakeSlack({"search.messages": search_payload(match("2000.1", text=f"<@{UID}> yo")),
                          "users.info": self.NAMES})
        self.run_main(fake)
        infos = [r for r in fake.requests if "users.info" in r.full_url]
        self.assertTrue(infos)
        self.assertTrue(all(r.headers["Authorization"] == "Bearer xoxb-bot" for r in infos))
        search = [r for r in fake.requests if "search.messages" in r.full_url]
        self.assertEqual(search[0].headers["Authorization"], "Bearer xoxp-user")


class Recent(Base):
    NAMES = {"ok": True, "user": {"profile": {"display_name": "alice"}}}

    def ts(self, hours_ago):
        return f"{wm.time.time() - hours_ago * 3600:.6f}"

    def test_ignores_seen_state_and_never_writes_it(self):
        new, old = self.ts(1), self.ts(2)
        self.write_state(f"{wm.time.time():.6f}", [f"C1:{new}", f"C1:{old}"])
        before = (self.state.read_text(), self.state.stat().st_mtime_ns)
        fake = FakeSlack({"search.messages": search_payload(match(new), match(old)),
                          "users.info": self.NAMES})
        code, out = self.run_main(fake, "--recent", "3")
        self.assertEqual(code, 0)
        self.assertEqual(out.count("Slack mention"), 2)
        self.assertLess(out.index(f"p{new}"), out.index(f"p{old}"))  # newest first
        self.assertEqual((self.state.read_text(), self.state.stat().st_mtime_ns), before)

    def test_no_state_file_is_not_created(self):
        self.state.unlink()
        self.run_main(FakeSlack({"search.messages": search_payload(match(self.ts(1))),
                                 "users.info": self.NAMES}), "--recent")
        self.assertFalse(self.state.exists())

    def test_cutoff_and_filters(self):
        os.environ["SLACK_HOME_CHANNEL"] = "D0HOME"
        fake = FakeSlack({"search.messages": search_payload(
            match(self.ts(1)),
            match(self.ts(1.1), channel={"id": "D0HOME", "is_im": True}),
            match(self.ts(1.2), user=BOT_UID),
            match(self.ts(5))), "users.info": self.NAMES})
        _, out = self.run_main(fake, "--recent", "2.5")
        self.assertEqual(out.count("Slack mention"), 1)

    def test_empty_prints_no_mentions_line(self):
        fake = FakeSlack({"search.messages": search_payload(match(self.ts(30))),
                          "users.info": self.NAMES})
        code, out = self.run_main(fake, "--recent", "1.5")
        self.assertEqual((code, out), (0, "No @alice mentions in the last 1.5 h.\n"))

    def test_pagination_stops_at_cutoff(self):
        pages = {"1": [match(self.ts(1)), match(self.ts(2))],
                 "2": [match(self.ts(3)), match(self.ts(30))],
                 "3": [match(self.ts(40))]}

        def route(req):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
            self.assertEqual(q["count"], ["100"])
            return {"ok": True, "messages": {"matches": pages[q["page"][0]],
                                             "paging": {"pages": 3}}}
        fake = FakeSlack({"search.messages": route, "users.info": self.NAMES})
        _, out = self.run_main(fake, "--recent", "24")
        self.assertEqual(fake.methods().count("search.messages"), 2)
        self.assertEqual(out.count("Slack mention"), 3)

    def test_pagination_caps_at_three_pages(self):
        fake = FakeSlack({"search.messages": lambda req: {"ok": True, "messages": {
            "matches": [match(self.ts(0.1))], "paging": {"pages": 9}}},
            "users.info": self.NAMES})
        self.run_main(fake, "--recent")
        self.assertEqual(fake.methods().count("search.messages"), 3)

    def test_history_mode_uses_cutoff_as_oldest(self):
        del os.environ["SLACK_USER_READ_TOKEN"]
        fake = FakeSlack({
            "conversations.list": {"ok": True, "channels": [{"id": "C1", "name": "g", "is_member": True}]},
            "conversations.history": {"ok": True, "messages": []}, "users.info": self.NAMES})
        before = wm.time.time()
        _, out = self.run_main(fake, "--recent", "6")
        hist = [r for r in fake.requests if "conversations.history" in r.full_url][0]
        oldest = float(urllib.parse.parse_qs(urllib.parse.urlparse(hist.full_url).query)["oldest"][0])
        self.assertAlmostEqual(oldest, before - 6 * 3600, delta=5)
        self.assertEqual(out, "No @alice mentions in the last 6 h.\n")


class Digest(Base):
    NAMES = {"ok": True, "user": {"profile": {"display_name": "alice"}}}

    def replies(self, *msgs):
        return {"ok": True, "messages": [{"ts": ts, "user": u, "text": t} for ts, u, t in msgs]}

    def test_nothing_new_prints_only_wake_false(self):
        _, out = self.run_main(FakeSlack({"search.messages": search_payload()}), "--digest")
        self.assertEqual(out, '{"wakeAgent": false}\n')

    def test_skipped_tick_does_not_wake_agent(self):
        _, out = self.run_main(FakeSlack({"search.messages": lambda req: http_429()}), "--digest")
        self.assertEqual(out, '{"wakeAgent": false}\n')

    def test_thread_fetched_with_user_token_oldest_first(self):
        m = match("2000.3", permalink="https://x/p2000.3?thread_ts=2000.1")
        fake = FakeSlack({"search.messages": search_payload(m), "users.info": self.NAMES,
                          "conversations.replies": self.replies(
                              ("2000.3", "U1CAROL", f"<@{UID}> can you?"),
                              ("2000.1", "U2BOB", "root: file is 700mb &amp; slow"))})
        code, out = self.run_main(fake, "--digest")
        self.assertEqual(code, 0)
        req = [r for r in fake.requests if "conversations.replies" in r.full_url][0]
        self.assertEqual(req.headers["Authorization"], "Bearer xoxp-user")
        q = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
        self.assertEqual((q["channel"], q["ts"]), (["C1"], ["2000.1"]))
        self.assertRegex(out.splitlines()[0], r"^NEW MENTIONS: 1   \(watched user: @alice\)"
                                              r"   now: \w{3} \d{4}-\d\d-\d\d \d\d:\d\d \+00$")
        self.assertIn("Permalink: https://x/p2000.3?thread_ts=2000.1", out)
        self.assertIn("Thread (2 messages):", out)
        self.assertLess(out.index("700mb & slow"), out.index("can you?"))
        self.assertNotIn("<@", out)

    def test_thread_lines_show_weekday_across_midnight(self):
        # Sun 2025-10-12 23:58 UTC root, Mon 2025-10-13 00:02 UTC mention reply
        m = match("1760313720.0", permalink="https://x/p?thread_ts=1760313480.0")
        fake = FakeSlack({"search.messages": search_payload(m), "users.info": self.NAMES,
                          "conversations.replies": self.replies(
                              ("1760313480.0", "U2BOB", "root"),
                              ("1760313720.0", "U1CAROL", "reply"))})
        _, out = self.run_main(fake, "--digest")
        self.assertIn("from carol at Mon 2025-10-13 00:02", out)
        self.assertIn("[Sun 10-12 23:58] alice: root", out)
        self.assertIn("[Mon 10-13 00:02] alice: reply", out)

    def test_thread_error_degrades_to_note(self):
        fake = FakeSlack({"search.messages": search_payload(match("2000.1")), "users.info": self.NAMES,
                          "conversations.replies": {"ok": False, "error": "missing_scope"}})
        code, out = self.run_main(fake, "--digest")
        self.assertEqual(code, 0)
        self.assertIn("Mention: hey @alice look", out)
        self.assertIn("(thread context unavailable: conversations.replies: missing_scope)", out)
        self.assertGreater(float(self.read_state()["last_ts"]), 1000.0)

    def test_truncation_drops_old_thread_lines_keeps_mention(self):
        many = [(f"1990.{i:03d}", "U2BOB", f"line{i:03d} " + "x" * 700) for i in range(1, 60)]
        fake = FakeSlack({"search.messages": search_payload(match("2000.1", text=f"<@{UID}> KEEPME")),
                          "users.info": self.NAMES, "conversations.replies": self.replies(*many)})
        _, out = self.run_main(fake, "--digest")
        self.assertLessEqual(len(out), wm.DIGEST_MAX + 1)
        self.assertIn("Mention: @alice KEEPME", out)
        self.assertIn("line059", out)       # newest reply kept
        self.assertNotIn("line001", out)    # root dropped first (oldest)
        self.assertNotIn("x" * 600, out)    # per-message cap

    def long_thread(self, n, page=None):
        """Digest of a mention in an n-message thread -> (stdout, the conversations.replies queries)."""
        self.write_state("1000.0", [])
        fake = FakeSlack({"search.messages": search_payload(match("9000.1", permalink="https://x/p?thread_ts=1001.0")),
                          "users.info": self.NAMES, "conversations.replies": paged_route(n, page)})
        code, out = self.run_main(fake, "--digest")
        self.assertEqual(code, 0)
        return out, [query_of(r) for r in fake.requests if "conversations.replies" in r.full_url]

    def test_long_thread_gives_the_root_and_the_latest_replies(self):
        out, calls = self.long_thread(450)
        self.assertEqual(re.findall(r"msg(\d+)", out), ["1", *map(str, range(432, 451))])
        self.assertIn(f"Thread ({wm.THREAD_MAX} messages):", out)
        self.assertNotIn("may be missing", out)
        self.assertEqual([c.get("cursor") for c in calls], [None, "c200", "c400"])

    def test_short_thread_costs_one_call(self):
        for n in (1, 20, 200):
            out, calls = self.long_thread(n)
            self.assertEqual(len(calls), 1)
            self.assertIn(f"msg{n}\n", out)
            self.assertNotIn("may be missing", out)

    def test_page_cap_says_newer_replies_may_be_missing(self):
        out, calls = self.long_thread(3000)
        self.assertEqual(len(calls), wm.REPLY_PAGES)
        self.assertIn(f"msg{200 * wm.REPLY_PAGES}\n    (newer replies may be missing: ", out)
        self.assertIn(f"Thread ({wm.THREAD_MAX} messages):", out)

    def test_failed_later_page_keeps_what_is_there(self):
        for fail in ({"ok": False, "error": "fatal_error"}, {"ok": False, "error": "ratelimited"},
                     http_429(), urllib.error.URLError("down"), TimeoutError("slow")):
            with self.subTest(fail=fail):
                out, _ = self.long_thread(450, lambda cursor, d: fail if cursor else d)
                self.assertIn("msg1\n", out)
                self.assertIn("msg200\n    (newer replies may be missing: page 2 failed", out)

    def test_repeated_or_missing_cursor_does_not_loop(self):
        def repeated(cursor, d):
            return {**d, "response_metadata": {"next_cursor": "c200"}}

        def missing(cursor, d):
            return {**d, "response_metadata": {}}

        for page, n in ((repeated, 2), (missing, 1)):
            with self.subTest(page=page.__name__):
                out, calls = self.long_thread(450, page)
                self.assertEqual(len(calls), n)
                self.assertIn("(newer replies may be missing: ", out)

    def test_state_advanced_but_not_on_dry_run(self):
        routes = {"search.messages": search_payload(match("2000.1")), "users.info": self.NAMES,
                  "conversations.replies": self.replies(("2000.1", "U1CAROL", "hi"))}
        before = self.state.read_text()
        self.run_main(FakeSlack(routes), "--digest", "--dry-run")
        self.assertEqual(self.state.read_text(), before)
        self.run_main(FakeSlack(routes), "--digest")
        self.assertEqual(self.read_state()["seen"], ["C1:2000.1"])
        _, out = self.run_main(FakeSlack(routes), "--digest")
        self.assertEqual(out, '{"wakeAgent": false}\n')

    def test_allowlist_has_replies_and_rejects_writes(self):
        self.assertIn("conversations.replies", wm.READ_METHODS)
        with self.assertRaises(ValueError):
            wm.api("chat.postMessage", "xoxp-user", channel="C1")


class Classify(unittest.TestCase):
    CASES = [
        (f"<@{UID}> can you review this?", "eyes"),
        (f"<@{UID}> PTAL", "eyes"),
        (f"<@{UID}> any update on the deploy", "eyes"),
        (f"<@{UID}> thanks a lot", "raised_hands"),
        (f"<@{UID}> c\u1ea3m \u01a1n anh", "raised_hands"),
        (f"<@{UID}> thanks, can you check X", "eyes"),   # request beats thanks
        (f"<@{UID}> FYI deployed", "memo"),
        (f"<@{UID}> see <https://x.com/a?b=1|link>", "eyes"),  # "?" in a URL ignored; default
        (f"<@{UID}> checked in", "eyes"),                # not "check", but a ping defaults to eyes
    ]
    P = f"<@{UID}> "
    TABLE = [
        (P + "one UX question. After I add more evidence I expected to go back to the summary page.",
         "eyes"),
        ("*Alex Doe* mentioned you in a comment on <https://linear.app/x#c-1|feat(auth)>  "
         f"Let's separate the email flow also, use the job client <@{UID}>", "eyes"),
        (P + "Could you please create deployment PRs?", "eyes"),
        (P + "see <https://x.com/a?b=1|link> about the signup flow", "eyes"),
        (f"<@{UID}>", "eyes"),
        (P + "thanks, can you also check?", "eyes"),
        (P + "done. can you review?", "eyes"),
        (P + "thx this is less confusing with the counters removed. "
         "I'm happy with these new changes", "raised_hands"),
        (P + "merged, thanks", "raised_hands"),
        (P + "c\u1ea3m \u01a1n anh", "raised_hands"),
        (P + "I've commented in the sign in/sign up", "memo"),
        (P + "FYI the release is out", "memo"),
        (P + "deployed v2 to prod", "memo"),
        (P + "lgtm", "memo"),
        (P + "*Alex Doe* approved <https://github.com/x/pull/1|feat: done>", "memo"),
        (P + "a couple of questions about the signup flow", "eyes"),  # question* prefix
        # apostrophe variants
        (P + "let\u2019s ship the email flow", "eyes"),
        (P + "lets ship the email flow", "eyes"),
        (P + "lets ship it after lunch", "eyes"),
        (P + "let\u2019s sync later", "eyes"),
        (P + "I\u2019ve commented on the PR", "memo"),
    ]

    def test_rules(self):
        for text, emoji in self.CASES + self.TABLE:
            with self.subTest(text=text):
                self.assertEqual(wm.classify(text), emoji)


class React(Base):
    NAMES = {"ok": True, "user": {"profile": {"display_name": "alice"}}}
    ASK = f"<@{UID}> can you review this?"

    def fake(self, text=None, replies=(), add=None, ts="2000.1", msgs=None, **kw):
        return FakeSlack({
            "search.messages": search_payload(match(ts, text=text or self.ASK, **kw)),
            "users.info": self.NAMES,
            "conversations.replies": replies_route(msgs if msgs is not None else [
                {"ts": t, "user": u, "text": "re"} for t, u in replies]),
            "reactions.add": add or {"ok": True},
        })

    def adds(self, fake):
        return [r for r in fake.requests if "reactions.add" in r.full_url]

    def body(self, req):
        return urllib.parse.parse_qs(req.data.decode())

    def replies_params(self, fake):
        req = [r for r in fake.requests if "conversations.replies" in r.full_url][0]
        return urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)

    THREAD_LINK = "https://x.slack.com/archives/C1/p2000100000?thread_ts=1999.0"

    def thread_reply_fake(self, reply_ts):
        """Search match for a thread reply: no thread_ts field, only the permalink has it."""
        return self.fake(permalink=self.THREAD_LINK,
                         replies=[("1999.0", "U1CAROL"), ("2000.1", "U1CAROL"), (reply_ts, UID)])

    def test_thread_reply_mention_already_replied_reads_from_the_root(self):
        fake = self.thread_reply_fake("2000.9")
        _, out = self.run_main(fake, "--react")
        self.assertEqual(self.adds(fake), [])
        self.assertIn("Reacted: none (already replied)", out)
        q = self.replies_params(fake)
        self.assertEqual((q["ts"], q["oldest"], q["inclusive"]), (["1999.0"], ["2000.1"], ["true"]))

    def test_thread_reply_before_the_mention_does_not_block(self):
        fake = self.thread_reply_fake("1999.5")
        self.run_main(fake, "--react")
        self.assertEqual(len(self.adds(fake)), 1)

    def test_top_level_mention_reads_its_own_thread(self):
        fake = self.fake()
        self.run_main(fake, "--react")
        q = self.replies_params(fake)
        self.assertEqual((q["ts"], q["oldest"]), (["2000.1"], ["2000.1"]))

    def test_off_by_default(self):
        fake = self.fake()
        _, out = self.run_main(fake)
        self.assertEqual(self.adds(fake), [])
        self.assertIn("Slack mention", out)
        self.assertNotIn("Reacted:", out)

    def test_flag_reacts_eyes_with_the_user_token(self):
        fake = self.fake()
        code, out = self.run_main(fake, "--react")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.adds(fake)), 1)
        self.assertEqual(self.body(self.adds(fake)[0]),
                         {"channel": ["C1"], "timestamp": ["2000.1"], "name": ["eyes"]})
        self.assertEqual(self.adds(fake)[0].headers["Authorization"], "Bearer xoxp-user")
        self.assertTrue(out.rstrip().endswith("Reacted: :eyes:"), out)

    def test_env_enables_react(self):
        os.environ["SLACK_MENTION_REACT"] = "yes"
        fake = self.fake()
        _, out = self.run_main(fake)
        self.assertEqual(len(self.adds(fake)), 1)
        self.assertIn("Reacted: :eyes:", out)

    def test_react_token_overrides_read_token(self):
        os.environ["SLACK_USER_REACT_TOKEN"] = "xoxp-react"
        fake = self.fake()
        self.run_main(fake, "--react")
        self.assertEqual(self.adds(fake)[0].headers["Authorization"], "Bearer xoxp-react")
        search = [r for r in fake.requests if "search.messages" in r.full_url][0]
        self.assertEqual(search.headers["Authorization"], "Bearer xoxp-user")

    def test_thanks_gets_raised_hands(self):
        fake = self.fake(text=f"<@{UID}> thanks a lot")
        _, out = self.run_main(fake, "--react")
        self.assertEqual(self.body(self.adds(fake)[0])["name"], ["raised_hands"])
        self.assertIn("Reacted: :raised_hands:", out)

    def test_fyi_gets_memo(self):
        fake = self.fake(text=f"<@{UID}> FYI deployed")
        _, out = self.run_main(fake, "--react")
        self.assertEqual(self.body(self.adds(fake)[0])["name"], ["memo"])
        self.assertIn("Reacted: :memo:", out)

    def test_seen_mention_is_not_reacted_twice(self):
        self.run_main(self.fake(), "--react")
        self.write_state("2000.1", self.read_state()["seen"])
        fake = self.fake()
        _, out = self.run_main(fake, "--react")
        self.assertEqual((self.adds(fake), out), ([], ""))

    def test_dry_run_previews_without_writing(self):
        before = self.state.read_text()
        fake = self.fake()
        _, out = self.run_main(fake, "--react", "--dry-run")
        self.assertEqual(self.adds(fake), [])
        self.assertIn("Reacted: :eyes: (dry run, not sent)", out)
        self.assertEqual(self.state.read_text(), before)

    def test_user_already_replied_in_thread(self):
        fake = self.fake(replies=[("2000.1", "U1CAROL"), ("2000.9", UID)])
        _, out = self.run_main(fake, "--react")
        self.assertEqual(self.adds(fake), [])
        self.assertIn("Reacted: none (already replied)", out)
        req = [r for r in fake.requests if "conversations.replies" in r.full_url][0]
        self.assertIn("ts=2000.1", req.full_url)

    def test_user_already_reacted_is_skipped(self):
        fake = self.fake(msgs=[reacted("2000.1", UID)])
        _, out = self.run_main(fake, "--react")
        self.assertEqual(self.adds(fake), [])
        self.assertIn("Reacted: none (already reacted)", out)

    def test_someone_elses_reaction_does_not_block(self):
        fake = self.fake(msgs=[reacted("2000.1", "U9OTHER")])
        self.run_main(fake, "--react")
        self.assertEqual(len(self.adds(fake)), 1)

    def test_reaction_on_the_mention_reply_is_skipped(self):
        fake = self.fake(thread_ts="1999.0",
                         msgs=[{"ts": "1999.0", "user": "U1CAROL", "text": "root"},
                               reacted("2000.1", UID)])
        _, out = self.run_main(fake, "--react")
        self.assertEqual(self.adds(fake), [])
        self.assertIn("Reacted: none (already reacted)", out)
        req = [r for r in fake.requests if "conversations.replies" in r.full_url][0]
        self.assertIn("ts=1999.0", req.full_url)

    def test_reaction_on_the_thread_root_only_still_reacts(self):
        fake = self.fake(thread_ts="1999.0",
                         msgs=[reacted("1999.0", UID),
                               {"ts": "2000.1", "user": "U1CAROL", "text": self.ASK}])
        self.run_main(fake, "--react")
        self.assertEqual(len(self.adds(fake)), 1)

    def test_dry_run_reports_the_skip(self):
        fake = self.fake(msgs=[reacted("2000.1", UID)])
        _, out = self.run_main(fake, "--react", "--dry-run")
        self.assertEqual(self.adds(fake), [])
        self.assertIn("Reacted: none (already reacted)", out)

    def test_write_failure_logs_and_tick_continues(self):
        fake = self.fake(add={"ok": False, "error": "missing_scope"})
        err = io.StringIO()
        with redirect_stderr(err):
            code, out = self.run_main(fake, "--react")
        self.assertEqual(code, 0)
        self.assertIn("[slack-mention-watch] react failed on C1:2000.1: "
                      "reactions.add: missing_scope", err.getvalue())
        self.assertIn("Reacted: failed (reactions.add: missing_scope)", out)
        self.assertEqual(self.read_state()["seen"], ["C1:2000.1"])
        self.assertGreater(float(self.read_state()["last_ts"]), 1000.0)

    def test_digest_shows_reacted_line(self):
        fake = self.fake()
        _, out = self.run_main(fake, "--digest", "--react")
        self.assertEqual(len(self.adds(fake)), 1)
        self.assertLess(out.index("Mention: "), out.index("Reacted: :eyes:"))
        _, empty = self.run_main(FakeSlack({"search.messages": search_payload()}),
                                 "--digest", "--react")
        self.assertEqual(empty, '{"wakeAgent": false}\n')

    def test_recent_never_reacts(self):
        fake = self.fake(ts=f"{wm.time.time() - 3600:.6f}")
        _, out = self.run_main(fake, "--recent", "24", "--react")
        self.assertEqual(self.adds(fake), [])
        self.assertIn("Slack mention", out)

    def test_history_mode_never_reacts(self):
        del os.environ["SLACK_USER_READ_TOKEN"]
        fake = FakeSlack({
            "conversations.list": {"ok": True, "channels": [
                {"id": "C1", "name": "general", "is_member": True}]},
            "conversations.history": {"ok": True, "messages": [
                {"ts": "2000.1", "user": "U1CAROL", "text": self.ASK}]},
            "users.info": self.NAMES, "reactions.add": {"ok": True},
            "chat.getPermalink": {"ok": True, "permalink": "https://x/perm"}})
        _, out = self.run_main(fake, "--react")
        self.assertEqual(self.adds(fake), [])
        self.assertIn("Slack mention", out)
        self.assertNotIn("Reacted:", out)

    def test_check_reports_react_scope(self):
        routes = {"auth.test": {"ok": True, "user": "alice", "user_id": UID},
                  "search.messages": search_payload()}
        _, out = self.run_main(FakeSlack(routes), "--check")
        self.assertIn("react scope: no", out)
        _, out = self.run_main(FakeSlack(
            routes, {"x-oauth-scopes": "search:read,reactions:write"}), "--check")
        self.assertIn("react scope: yes", out)

    def test_check_uses_the_react_token_scopes(self):
        os.environ["SLACK_USER_REACT_TOKEN"] = "xoxp-react"
        fake = FakeSlack({"search.messages": search_payload()})
        _, out = self.run_main(fake, "--check")
        self.assertEqual(fake.auth_tokens()[-1], "Bearer xoxp-react")  # scopes of the react token
        self.assertIn("react scope: no", out)


class ReactDelay(Base):
    """A reaction never lands sooner than SLACK_MENTION_REACT_DELAY_SECS after the mention."""

    NOW = 1_700_000_000.0

    def setUp(self):
        super().setUp()
        self.clock = [self.NOW]  # wm.time.time(); every mocked sleep advances it
        self.sleeps = wm.time.sleep
        self.sleeps.side_effect = lambda s: self.clock.__setitem__(0, self.clock[0] + s)
        p = mock.patch.object(wm.time, "time", lambda: self.clock[0])
        p.start()
        self.addCleanup(p.stop)

    def fake(self, *ages, text=React.ASK):
        return FakeSlack({
            "search.messages": search_payload(
                *(match(f"{self.NOW - age:.6f}", text=text) for age in ages)),
            "users.info": React.NAMES,
            "conversations.replies": {"ok": True, "messages": []},
            "reactions.add": {"ok": True},
        })

    def react(self, fake, *argv):
        """Run a --react tick; returns the clock reading at each reactions.add."""
        at = []

        def urlopen(req, timeout=None):
            if "reactions.add" in req.full_url:
                at.append(self.clock[0])
            return fake(req, timeout)

        self.run_main(urlopen, "--react", *argv)
        return at

    def slept(self):
        return [c.args[0] for c in self.sleeps.call_args_list]

    def test_fresh_mention_waits_out_the_minute(self):
        at = self.react(self.fake(10))
        self.assertEqual(len(self.slept()), 1)
        self.assertAlmostEqual(self.slept()[0], 50, places=3)
        self.assertEqual(len(at), 1)
        self.assertAlmostEqual(at[0], self.NOW + 50, places=3)

    def test_mention_older_than_the_delay_reacts_at_once(self):
        at = self.react(self.fake(300))
        self.assertEqual((len(at), self.slept()), (1, []))

    def test_two_fresh_mentions_sleep_at_most_the_delay(self):
        at = self.react(self.fake(30, 20))  # oldest first: due at +30, then +40
        self.assertEqual(len(at), 2)
        self.assertLessEqual(sum(self.slept()), 60)
        self.assertAlmostEqual(at[0], self.NOW + 30, places=3)
        self.assertAlmostEqual(at[1], self.NOW + 40, places=3)

    def test_zero_disables_the_delay(self):
        os.environ["SLACK_MENTION_REACT_DELAY_SECS"] = "0"
        at = self.react(self.fake(10))
        self.assertEqual((len(at), self.slept()), (1, []))

    def test_negative_or_invalid_delay_falls_back_to_the_default(self):
        for value in ("-5", "soon"):
            with self.subTest(value=value):
                self.sleeps.reset_mock()
                self.clock[0] = self.NOW
                self.write_state("1000.000000", [])
                os.environ["SLACK_MENTION_REACT_DELAY_SECS"] = value
                self.assertEqual(len(self.react(self.fake(10))), 1)
                self.assertAlmostEqual(self.slept()[0], 50, places=3)

    def test_reaction_added_during_the_wait_is_seen(self):
        fake = self.fake(10)
        slept_at_lookup = []

        def replies(req):
            slept_at_lookup.append(self.sleeps.call_count)  # 0 = read before the wait
            return {"ok": True,
                    "messages": [reacted(f"{self.NOW - 10:.6f}", UID)] if self.sleeps.called
                    else []}

        fake.routes["conversations.replies"] = replies
        _, out = self.run_main(fake, "--react")
        self.assertEqual(slept_at_lookup, [1])  # the thread is read after the wait, once
        self.assertEqual([r for r in fake.requests if "reactions.add" in r.full_url], [])
        self.assertIn("Reacted: none (already reacted)", out)

    def test_dry_run_checks_the_thread_but_never_sleeps(self):
        fake = self.fake(10)
        _, out = self.run_main(fake, "--react", "--dry-run")
        self.assertEqual(self.slept(), [])
        self.assertIn("conversations.replies", fake.methods())
        self.assertIn("Reacted: :eyes: (dry run, not sent)", out)


JEV_P = {"request": 0.95, "thanks": 0.01, "fyi": 0.02, "handled": 0.3, "review": 0.9}


def jev_payload(**p):
    return {"model": "jev-1.13.0", "answers": {k: {"noul": v} for k, v in {**JEV_P, **p}.items()}}


class JevShadow(Base):
    def setUp(self):
        super().setUp()
        self.log = Path(self.tmp.name) / "jev.jsonl"
        os.environ["SLACK_MENTION_JEV_LOG"] = str(self.log)

    def on(self):
        os.environ.update(SLACK_MENTION_JEV_SHADOW="1", TYPESAFE_API_KEY="ts-secret")

    def fake(self, jev=None, n=1):
        return FakeSlack({
            "search.messages": search_payload(*[match(f"{2000 + i}.1", text=React.ASK)
                                                for i in range(n)]),
            "users.info": React.NAMES,
            "conversations.replies": replies_route([{"ts": "2000.1", "user": "U1CAROL",
                                                     "text": "re"}]),
            "reactions.add": {"ok": True},
            "systemone": jev_payload() if jev is None else jev,
        })

    def jev_reqs(self, fake):
        return [r for r in fake.requests if "api.typesafe.ai" in r.full_url]

    def tick(self, fake, *argv):
        self.write_state("1000.000000", [])
        err = io.StringIO()
        with redirect_stderr(err):
            _, out = self.run_main(fake, *argv)
        return out, err.getvalue()

    def rows(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_inactive_without_flag_or_key(self):
        for env in ({"TYPESAFE_API_KEY": "ts-secret"}, {"SLACK_MENTION_JEV_SHADOW": "1"}):
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                fake = self.fake()
                _, err = self.tick(fake, "--react")
                self.assertEqual(self.jev_reqs(fake), [])
                self.assertFalse(self.log.exists())
                self.assertEqual(err, "")

    def test_active_logs_one_row_per_mention_and_keeps_stdout(self):
        plain, _ = self.tick(self.fake(), "--react")
        self.on()
        fake = self.fake()
        out, _ = self.tick(fake, "--react")
        self.assertEqual(out, plain)
        [req] = self.jev_reqs(fake)
        self.assertEqual(req.full_url, "https://api.typesafe.ai/v1/systemone")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.headers["Authorization"], "Bearer ts-secret")
        body = json.loads(req.data)
        self.assertEqual(body["model"], "jev-latest")
        self.assertEqual(set(body["questions"]), {"request", "thanks", "fyi", "handled", "review"})
        self.assertIn("not edit their own message", body["questions"]["review"]["instructions"])
        self.assertTrue(all(q["type"] == "noul" for q in body["questions"].values()))
        self.assertEqual(body["state"]["watched_user"], "@alice")
        self.assertEqual(body["state"]["mention"], "can you review this?")
        self.assertIsInstance(body["state"]["thread"], list)
        [row] = self.rows()
        self.assertEqual(row["key"], "C1:2000.1")
        self.assertEqual((row["regex_emoji"], row["react_status"]), ("eyes", ":eyes:"))
        self.assertEqual((row["p"], row["jev_emoji"], row["jev_model"], row["error"]),
                         (JEV_P, "eyes", "jev-1.13.0", None))
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("ts-secret", self.log.read_text())

    def test_digest_tick_without_react_logs_none_status(self):
        self.on()
        self.tick(self.fake(), "--digest")
        [row] = self.rows()
        self.assertIsNone(row["react_status"])

    def test_policy(self):
        for (r, t, f), want in (((0.95, 0, 0), "eyes"), ((0.5, 0.95, 0), "raised_hands"),
                                ((0.1, 0.1, 0.92), "memo"), ((0.6, 0.3, 0.5), None),
                                ((0.9, 0, 0), "eyes"), ((0, 0, 0.9), "memo"),
                                ((0.95, 0.95, 0), "eyes"), ((0.89, 0, 0), None)):
            with self.subTest(p=(r, t, f)):
                self.assertEqual(wm.jev_emoji({"request": r, "thanks": t, "fyi": f,
                                               "handled": 0.5}), want)

    def test_policy_uses_raw_scores_and_logs_rounded(self):
        self.on()
        self.tick(self.fake(jev=jev_payload(request=0.89996)))
        [row] = self.rows()
        self.assertEqual((row["p"]["request"], row["jev_emoji"]), (0.9, None))

    def test_nan_score_is_an_error_row(self):
        self.on()
        self.tick(self.fake(jev=jev_payload(request=float("nan"))))
        [row] = self.rows()
        self.assertTrue(row["error"])
        self.assertEqual((row["p"], row["jev_model"], row["jev_emoji"]), (None,) * 3)

    def test_error_row_never_contains_the_key(self):
        os.environ.update(SLACK_MENTION_JEV_SHADOW="1", TYPESAFE_API_KEY="ts-se\ncret")
        # what http.client raises for a header value with a newline
        fake = self.fake(jev=lambda req: ValueError(
            f"Invalid header value {req.headers['Authorization']!r}"))
        _, err = self.tick(fake)
        [row] = self.rows()
        self.assertEqual(row["error"], "ValueError")
        self.assertNotIn("ts-se", self.log.read_text())
        self.assertNotIn("ts-se", err)

    def test_shadow_crash_never_breaks_the_tick(self):
        plain, _ = self.tick(self.fake())
        self.on()
        self.write_state("1000.000000", [])
        err = io.StringIO()
        with mock.patch.object(wm, "thread", side_effect=OSError("boom")), redirect_stderr(err):
            code, out = self.run_main(self.fake())
        self.assertEqual((code, out), (0, plain))
        self.assertEqual(self.read_state()["seen"], ["C1:2000.1"])
        self.assertEqual(err.getvalue().splitlines(),
                         ["[slack-mention-watch] jev shadow failed: OSError"])

    def test_digest_reuses_the_shadow_thread(self):
        self.on()
        fake = self.fake(n=2)
        out, _ = self.tick(fake, "--digest")
        self.assertEqual(fake.methods().count("conversations.replies"), 2)
        self.assertEqual(out.count("Thread ("), 2)
        self.assertEqual(len(self.rows()), 2)

    def test_jev_failure_logs_error_row_and_tick_continues(self):
        for err in (urllib.error.HTTPError("u", 500, "boom", None, None),
                    urllib.error.URLError("down")):
            with self.subTest(err=err):
                self.log.unlink(missing_ok=True)
                plain, _ = self.tick(self.fake())
                self.on()
                out, _ = self.tick(self.fake(jev=err))
                del os.environ["SLACK_MENTION_JEV_SHADOW"]
                self.assertEqual(out, plain)
                self.assertEqual(self.read_state()["seen"], ["C1:2000.1"])
                [row] = self.rows()
                self.assertTrue(row["error"])
                self.assertEqual((row["p"], row["jev_model"], row["jev_emoji"]), (None,) * 3)

    def test_auth_rejected_stops_calling_jev(self):
        for code in (401, 403):
            with self.subTest(code=code):
                self.on()
                fake = self.fake(jev=urllib.error.HTTPError("u", code, "no", None, None), n=2)
                _, err = self.tick(fake)
                self.assertEqual(len(self.jev_reqs(fake)), 1)
                self.assertEqual(err.strip().splitlines(),
                                 [f"[slack-mention-watch] jev shadow: auth rejected (HTTP {code})"])
                self.assertFalse(self.log.exists())

    def test_dry_run_rows_go_to_stderr(self):
        self.on()
        _, err = self.tick(self.fake(), "--dry-run")
        self.assertFalse(self.log.exists())
        [line] = err.splitlines()
        self.assertTrue(line.startswith("[slack-mention-watch] {"), line)
        self.assertEqual(json.loads(line.split(" ", 1)[1])["jev_emoji"], "eyes")


def query_of(req):
    return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query).items()}


def dm(ts, user="U1CAROL", text="ping", cid="D1CAROL", **kw):
    """A search match in a DM, as `is:dm` returns it."""
    return match(ts, user=user, text=text, channel={"id": cid, "is_im": True, "name": user},
                 permalink=f"https://x/archives/{cid}/p{ts}", **kw)


class CatchUpBase(Base):
    NAMES = {"ok": True, "user": {"profile": {"display_name": "alice"}}}
    AWAY_RE = r"^AWAY: (.+?) -> (.+?) \((.+?)\)$"

    def setUp(self):
        super().setUp()
        del os.environ["SLACK_MENTION_CATCHUP_MINS"]  # default: 240
        self.now = wm.time.time()
        self.write_state(f"{self.now - 5 * 3600:.6f}", [])

    def ts(self, hours_ago):
        return f"{self.now - hours_ago * 3600:.6f}"

    def routes(self, mentions=(), dms=(), **more):
        def search(req):
            q = query_of(req)["query"]
            hits = dms if q.startswith("is:dm") else mentions
            return search_payload(*hits)
        return {"search.messages": search, "users.info": self.NAMES,
                "conversations.replies": {"ok": True, "messages": []}, **more}

    def run_err(self, fake, *argv):
        err = io.StringIO()
        with redirect_stderr(err):
            code, out = self.run_main(fake, *argv)
        return code, out, err.getvalue()


class StateKeys(Base):
    def test_unknown_keys_survive_a_tick(self):
        self.state.write_text(json.dumps({"last_ts": "1000.0", "seen": [], "catchups": [{"to": 1}],
                                          "other": {"a": 1}}))
        self.run_main(FakeSlack({"search.messages": search_payload()}))
        st = self.read_state()
        self.assertEqual((st["catchups"], st["other"]), ([{"to": 1}], {"a": 1}))
        self.assertGreater(float(st["last_ts"]), 1000.0)

    def test_state_that_is_not_an_object_falls_back(self):
        self.state.write_text("[1, 2]")
        code, _ = self.run_main(FakeSlack({"search.messages": search_payload()}))
        self.assertEqual(code, 0)
        self.assertEqual(self.read_state()["seen"], [])


class Paging(CatchUpBase):
    def paged(self, total_pages, ts_of):
        def route(req):
            q = query_of(req)
            if not q["query"].startswith("<@"):
                return search_payload()
            self.counts.add(q["count"])
            return {"ok": True, "messages": {"matches": [match(ts_of(int(q["page"])))],
                                             "paging": {"pages": total_pages}}}
        self.counts = set()
        return FakeSlack({"search.messages": route, "users.info": self.NAMES})

    def mention_calls(self, fake):
        return sum(1 for r in fake.requests if "search.messages" in r.full_url
                   and query_of(r)["query"].startswith("<@"))

    def test_normal_tick_reads_up_to_five_pages_of_fifty(self):
        self.write_state(f"{self.now - 600:.6f}", [])
        fake = self.paged(9, lambda page: self.ts(0.01 * page))
        _, out, err = self.run_err(fake)
        self.assertEqual((self.mention_calls(fake), self.counts), (5, {"50"}))
        self.assertEqual(out.count("Slack mention"), 5)
        self.assertIn("[slack-mention-watch] catch-up truncated at 5 results; older pings: use --since", err)
        self.assertGreater(float(self.read_state()["last_ts"]), self.now - 60)  # still advanced

    def test_normal_tick_stops_at_the_floor(self):
        self.write_state(f"{self.now - 600:.6f}", [])
        fake = self.paged(9, lambda page: self.ts(0.01 if page == 1 else 3))
        _, out, err = self.run_err(fake)
        self.assertEqual(self.mention_calls(fake), 2)
        self.assertEqual(err, "")

    def test_catchup_tick_reads_up_to_ten_pages_of_a_hundred(self):
        fake = self.paged(30, lambda page: self.ts(0.01 * page))
        _, out, err = self.run_err(fake)
        self.assertEqual((self.mention_calls(fake), self.counts), (10, {"100"}))
        self.assertIn("catch-up truncated at 10 results", err)

    def test_recent_stays_quiet_at_its_cap(self):
        fake = self.paged(9, lambda page: self.ts(0.01 * page))
        _, _, err = self.run_err(fake, "--recent")
        self.assertEqual((self.mention_calls(fake), err), (3, ""))


class CatchUp(CatchUpBase):
    def setUp(self):
        super().setUp()
        os.environ["SLACK_MENTION_DMS"] = "off"

    def test_digest_second_line_is_the_away_window(self):
        _, out = self.run_main(FakeSlack(self.routes([match(self.ts(1))])), "--digest")
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("NEW MENTIONS: 1"))
        m = re.search(self.AWAY_RE, out, re.M)
        self.assertEqual(m.group(0), lines[1])
        self.assertEqual(m.group(1), wm.when(self.now - 5 * 3600))
        self.assertEqual(m.group(3), "5h 0m")
        self.assertEqual(lines[2], "")
        self.assertTrue(lines[3].startswith("### Mention 1 -- #general"))

    def test_alert_mode_first_line_is_the_away_window(self):
        _, out = self.run_main(FakeSlack(self.routes([match(self.ts(1))])))
        self.assertRegex(out.splitlines()[0], self.AWAY_RE)
        self.assertIn("Slack mention in #general", out)

    def test_short_gap_is_no_catchup(self):
        self.write_state(f"{self.now - 239 * 60:.6f}", [])
        _, out = self.run_main(FakeSlack(self.routes([match(self.ts(1))])), "--digest")
        self.assertNotIn("AWAY:", out)
        self.assertNotIn("catchups", self.read_state())

    def test_zero_turns_it_off(self):
        os.environ["SLACK_MENTION_CATCHUP_MINS"] = "0"
        _, out = self.run_main(FakeSlack(self.routes([match(self.ts(1))])), "--digest")
        self.assertNotIn("AWAY:", out)

    def test_first_run_without_a_state_file_is_no_catchup(self):
        self.state.unlink()
        os.environ["SLACK_MENTION_LOOKBACK_MINS"] = "600"
        _, out = self.run_main(FakeSlack(self.routes([match(self.ts(1))])), "--digest")
        self.assertIn("NEW MENTIONS: 1", out)
        self.assertNotIn("AWAY:", out)

    def test_nothing_new_keeps_the_gate_but_records_the_catchup(self):
        _, out = self.run_main(FakeSlack(self.routes()), "--digest")
        self.assertEqual(out, '{"wakeAgent": false}\n')
        rec, = self.read_state()["catchups"]
        self.assertAlmostEqual(rec["from"], self.now - 5 * 3600, delta=1)
        self.assertAlmostEqual(rec["to"], self.now, delta=5)
        self.assertEqual((rec["mentions"], rec["dms"], rec["keys"]), (0, 0, []))

    def test_record_lists_the_new_keys_and_is_capped(self):
        old = [{"from": i, "to": i + 1, "mentions": 0, "dms": 0, "keys": []} for i in range(25)]
        self.state.write_text(json.dumps({"last_ts": self.ts(5), "seen": [], "catchups": old}))
        t = self.ts(1)
        self.run_main(FakeSlack(self.routes([match(t)])), "--digest")
        recs = self.read_state()["catchups"]
        self.assertEqual(len(recs), wm.CATCHUPS_MAX)
        self.assertEqual((recs[-1]["mentions"], recs[-1]["keys"]), (1, [f"C1:{t}"]))
        self.assertEqual(recs[0]["from"], 6)

    def test_dry_run_records_nothing(self):
        before = self.state.read_text()
        _, out = self.run_main(FakeSlack(self.routes([match(self.ts(1))])), "--digest", "--dry-run")
        self.assertIn("AWAY:", out)
        self.assertEqual(self.state.read_text(), before)

    def test_durations(self):
        for secs, text in ((45 * 60, "45m"), (5 * 3600 + 20 * 60, "5h 20m"),
                           (3 * 86400 + 3600 + 59, "3d 1h"), (86400, "1d 0h"), (20, "0m")):
            self.assertEqual(wm.duration(secs), text)

    def test_catchup_raises_the_thread_budget(self):
        many = [{"ts": self.ts(2 + i / 1000), "user": "U2BOB", "text": f"line{i:03d} " + "x" * 700}
                for i in range(1, 40)]
        routes = self.routes([match(self.ts(1))], **{"conversations.replies": {"ok": True, "messages": many}})
        _, out = self.run_main(FakeSlack(routes), "--digest")
        self.assertGreater(len(out), wm.DIGEST_MAX)
        self.assertLessEqual(len(out), wm.DIGEST_MAX_CATCHUP + 1)

    def test_check_prints_the_catchup_settings(self):
        fake = FakeSlack(self.routes(), headers={"x-oauth-scopes": "search:read"})
        _, out = self.run_main(fake, "--check")
        self.assertIn("catch-up after: 240 min\n", out)
        self.assertIn("dms: off\n", out)


def users(req):
    """users.info by id: one app user, one bot user, everyone else a person."""
    u = query_of(req)["user"]
    return {"ok": True, "user": {"profile": {"display_name": u.lower()},
                                 "is_app_user": u == "U0TICKETS", "is_bot": u == "U0CALBOT"}}


class DmBase(CatchUpBase):
    def routes(self, mentions=(), dms=(), **more):
        return super().routes(mentions, dms, **{"users.info": users, **more})

    def queries(self, fake):
        return [query_of(r)["query"] for r in fake.requests if "search.messages" in r.full_url]


class Dms(DmBase):

    def test_one_block_per_conversation_with_the_unanswered_messages(self):
        old, new = self.ts(3), self.ts(1)
        fake = FakeSlack(self.routes(dms=[dm(new, text="second &amp; last"), dm(old, text="first")]))
        _, out = self.run_main(fake, "--digest", "--react")
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("NEW MENTIONS: 1 "))
        self.assertRegex(lines[1], self.AWAY_RE)
        self.assertEqual(lines[3], f"### Mention 1 -- DM -- from carol at {wm.when(new)}")
        self.assertEqual(lines[4:8], [f"Permalink: https://x/archives/D1CAROL/p{new}",
                                      "Mention: second & last",
                                      "Kind: direct message (2 unanswered)", "Thread (2 messages):"])
        self.assertRegex(lines[8], r"^\[\w{3} \d\d-\d\d \d\d:\d\d\] carol: first$")
        self.assertTrue(lines[9].endswith("carol: second & last"))
        self.assertNotIn("Reacted:", out)
        # a DM is never reacted to and has no thread to fetch
        self.assertFalse({"reactions.add", "conversations.replies"} & set(fake.methods()))
        after = wm.datetime.fromtimestamp(self.now - 5 * 3600 - wm.OVERLAP_SECS - 86400)
        self.assertEqual(self.queries(fake), [f"<@{UID}>", f"is:dm after:{after:%Y-%m-%d}"])

    def test_own_reply_answers_what_came_before_it(self):
        fake = FakeSlack(self.routes(dms=[dm(self.ts(1), text="still there?"),
                                          dm(self.ts(2), user=UID, text="on it"),
                                          dm(self.ts(3), text="can you look")]))
        _, out = self.run_main(fake, "--digest")
        self.assertIn("Kind: direct message (1 unanswered)", out)
        self.assertNotIn("can you look", out)
        self.assertNotIn("on it", out)

    def test_answered_conversation_is_no_block(self):
        fake = FakeSlack(self.routes(dms=[dm(self.ts(1), user=UID, text="done"), dm(self.ts(2))]))
        _, out = self.run_main(fake, "--digest")
        self.assertEqual(out, '{"wakeAgent": false}\n')

    def test_apps_bots_home_channel_and_ignored_users_are_dropped(self):
        os.environ.update(SLACK_HOME_CHANNEL="D0HOME", SLACK_MENTION_IGNORE_USERS="U3IGNORED")
        fake = FakeSlack(self.routes(dms=[
            dm(self.ts(1.0), user="U0TICKETS", cid="D2", text="ticket assigned"),   # users.info: app
            dm(self.ts(1.1), user="U0CALBOT", cid="D3", text="meeting soon"),       # users.info: bot
            dm(self.ts(1.2), cid="D4", bot_id="B1", text="from a bot id"),
            dm(self.ts(1.3), cid="D5", subtype="bot_message", text="bot message"),
            dm(self.ts(1.4), cid="D0HOME", text="alert copy"),
            dm(self.ts(1.5), user="U3IGNORED", cid="D6", text="ignored"),
            dm(self.ts(1.6), user=BOT_UID, cid="D7", text="the bot itself"),
            dm(self.ts(1.7), cid="D8", text="a person")]))
        _, out = self.run_main(fake, "--digest")
        self.assertTrue(out.startswith("NEW MENTIONS: 1 "))
        self.assertIn("Mention: a person", out)

    def test_dm_that_mentions_is_only_the_mention(self):
        t = self.ts(1)
        both = dm(t, text=f"<@{UID}> hello")
        fake = FakeSlack(self.routes(mentions=[both], dms=[both]))
        _, out = self.run_main(fake, "--digest")
        self.assertTrue(out.startswith("NEW MENTIONS: 1 "))
        self.assertNotIn("Kind: direct message", out)

    def test_group_dm(self):
        for cid, ch in (("G1", {"name": "mpdm-carol--dave-1"}),
                        ("G2", {"name": "x", "is_mpim": True})):
            g = match(self.ts(1), text="lunch?", channel={"id": cid, **ch})
            _, out = self.run_main(FakeSlack(self.routes(dms=[g])), "--digest", "--dry-run")
            self.assertIn("### Mention 1 -- Group DM -- from carol at", out)
            self.assertIn("Kind: direct message (1 unanswered)", out)

    def test_channel_result_is_not_a_direct_message(self):
        c = match(self.ts(1), text="thread chatter", channel={
            "id": "C0GEN", "name": "general", "is_channel": True, "is_mpim": False})
        fake = FakeSlack(self.routes(dms=[c, dm(self.ts(2), text="real one")]))
        _, out = self.run_main(fake, "--digest")
        self.assertTrue(out.startswith("NEW MENTIONS: 1 "))
        self.assertIn("### Mention 1 -- DM -- from carol at", out)
        self.assertNotIn("thread chatter", out)
        self.assertNotIn("Group DM", out)

    def test_mentions_and_dms_are_ordered_by_time(self):
        fake = FakeSlack(self.routes(mentions=[match(self.ts(1))], dms=[dm(self.ts(2))]))
        _, out = self.run_main(fake, "--digest")
        self.assertLess(out.index("### Mention 1 -- DM"), out.index("### Mention 2 -- #general"))

    def test_seen_dedupe_and_the_catchup_record(self):
        old, new = self.ts(3), self.ts(1)
        routes = self.routes(mentions=[match(self.ts(2))], dms=[dm(new), dm(old)])
        self.run_main(FakeSlack(routes), "--digest")
        st = self.read_state()
        self.assertLessEqual({f"D1CAROL:{old}", f"D1CAROL:{new}"}, set(st["seen"]))
        rec = st["catchups"][-1]
        self.assertEqual((rec["mentions"], rec["dms"]), (1, 1))
        self.assertEqual(sorted(rec["keys"]), sorted([f"C1:{self.ts(2)}", f"D1CAROL:{new}"]))
        os.environ["SLACK_MENTION_DMS"] = "always"  # the next (normal) tick finds the same messages
        _, out = self.run_main(FakeSlack(routes), "--digest")
        self.assertEqual(out, '{"wakeAgent": false}\n')

    def test_alert_mode(self):
        _, out = self.run_main(FakeSlack(self.routes(dms=[dm(self.ts(1), text="two"), dm(self.ts(2))])))
        self.assertIn("Slack mention in DM from carol at", out)
        self.assertIn("> two\n", out)
        self.assertIn("Kind: direct message (2 unanswered)", out)

    def test_modes(self):
        recent_state = f"{self.now - 600:.6f}"
        for mode, last_ts, asked in (("off", self.ts(5), False), (None, recent_state, False),
                                     ("catchup", self.ts(5), True), ("always", recent_state, True),
                                     ("nonsense", recent_state, False)):
            with self.subTest(mode=mode, asked=asked):
                os.environ.pop("SLACK_MENTION_DMS", None)
                if mode:
                    os.environ["SLACK_MENTION_DMS"] = mode
                self.write_state(last_ts, [])
                fake = FakeSlack(self.routes())
                self.run_main(fake, "--digest")
                self.assertEqual(any(q.startswith("is:") for q in self.queries(fake)), asked)

    def test_history_mode_has_no_dms(self):
        del os.environ["SLACK_USER_READ_TOKEN"]
        fake = FakeSlack({"conversations.list": {"ok": True, "channels": []}})
        code, out = self.run_main(fake, "--digest")
        self.assertEqual((code, out), (0, '{"wakeAgent": false}\n'))
        self.assertNotIn("search.messages", fake.methods())


class Since(DmBase):
    def frozen(self):
        return (self.state.read_text(), self.state.stat().st_mtime_ns)

    def test_mentions_newest_first_and_no_state(self):
        before = self.frozen()
        floor = self.now - 50 * 3600
        fake = FakeSlack(self.routes(mentions=[match(self.ts(1)), match(self.ts(30)), match(self.ts(60))],
                                     dms=[dm(self.ts(2))]))
        code, out = self.run_main(fake, "--since", f"{floor:.3f}")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[0],
                         f"Since {wm.when(floor)}: 2 mentions, 0 direct-message conversations")
        self.assertEqual(out.count("Slack mention in"), 2)
        self.assertLess(out.index(f"p{self.ts(1)}"), out.index(f"p{self.ts(30)}"))
        self.assertNotIn("AWAY:", out)
        self.assertEqual(self.queries(fake), [f"<@{UID}>"])  # no --dms: no DM search
        self.assertEqual(self.frozen(), before)

    def test_dms_section(self):
        before = self.frozen()
        floor = self.now - 50 * 3600
        fake = FakeSlack(self.routes(mentions=[match(self.ts(1))],
                                     dms=[dm(self.ts(2), text="b"), dm(self.ts(3), text="a"),
                                          dm(self.ts(4), cid="D9", user="U2DAVE", username="dave")]))
        _, out = self.run_main(fake, "--since", f"{floor:.3f}", "--dms")
        self.assertEqual(out.splitlines()[0],
                         f"Since {wm.when(floor)}: 1 mentions, 2 direct-message conversations")
        self.assertLess(out.index("Slack mention in #general"), out.index("\nDirect messages\n"))
        tail = out[out.index("\nDirect messages\n"):]
        self.assertLess(tail.index("from carol"), tail.index("from dave"))  # newest first
        self.assertIn("Kind: direct message (2 unanswered)", tail)
        self.assertEqual(self.frozen(), before)

    def test_date_and_datetime_values(self):
        day = wm.datetime.fromtimestamp(self.now - 2 * 86400)
        for value, f in ((f"{day:%Y-%m-%d}", "%Y-%m-%d"), (f"{day:%Y-%m-%dT%H:%M}", "%Y-%m-%dT%H:%M")):
            _, out = self.run_main(FakeSlack(self.routes()), "--since", value)
            want = wm.datetime.strptime(value, f)
            self.assertEqual(out, f"Since {want:%a %Y-%m-%d %H:%M}: 0 mentions,"
                                  " 0 direct-message conversations\n")

    def test_bad_value_is_a_usage_error(self):
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            self.run_main(FakeSlack(self.routes()), "--since", "yesterday")

    def test_caps_at_two_hundred(self):
        many = [match(f"{self.now - 60 - i:.6f}") for i in range(230)]
        _, out = self.run_main(FakeSlack(self.routes(mentions=many)), "--since", f"{self.now - 3600:.0f}")
        self.assertEqual(out.count("Slack mention in"), wm.SINCE_MAX)

    def test_recent_takes_dms_too(self):
        fake = FakeSlack(self.routes(mentions=[match(self.ts(1))], dms=[dm(self.ts(2))]))
        _, out = self.run_main(fake, "--recent", "6", "--dms")
        self.assertLess(out.index("Slack mention in #general"), out.index("\nDirect messages\n"))
        self.assertIn("Kind: direct message (1 unanswered)", out)
        _, out = self.run_main(FakeSlack(self.routes(dms=[dm(self.ts(2))])), "--recent", "6")
        self.assertNotIn("Direct messages", out)



if __name__ == "__main__":
    unittest.main()
