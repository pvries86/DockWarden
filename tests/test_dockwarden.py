import datetime as dt, http.client, http.server, io, json, os, re, struct, subprocess, tempfile, threading, time, unittest, urllib.parse
from unittest import mock
os.environ.update(DATA_DIR=tempfile.mkdtemp(), SERVERS="a=tcp://a:1,b=tcp://b:1", MODE="shadow", CLAUDE_CODE_OAUTH_TOKEN="sk-ant-oat01-" + "x" * 40, CLAUDE_BIN="/bin/sh")
from dockwarden import __main__ as app, backups, claude, collect, config, crash, db, docker_api, nightly, review, text, web, weekly

TODAY = dt.date.today().isoformat()


def ev(action, t=1000, **a):
    return {"Action": action, "Actor": {"ID": "c1", "Attributes": {"name": "app", **a}}, "time": t}


def error(line="error x", count=5, day=TODAY):
    return {"day": day, "pattern": text.pattern(line), "count": count, "line": line, "next": "", "last": day + "T00:00:00"}


class Base(unittest.TestCase):
    def setUp(self):
        db.init()
        with db.connect() as c:
            for t in ("counts", "problems", "state", "notifications", "reports", "calls"):
                c.execute(f"DELETE FROM {t}")
        config.saved = {}

    def sent(self):
        out = [(r["title"], r["body"]) for r in db.rows("SELECT * FROM notifications ORDER BY id")]
        with db.connect() as c:
            c.execute("DELETE FROM notifications")
        return out


class Text(unittest.TestCase):
    def test_secrets(self):
        out = text.clean("failed hunter22x password=abc123 http://u:pw1234@h/ Bearer abcdefghijk a@b.nl", {"hunter22x"})
        for s in ("hunter22x", "abc123", "pw1234", "abcdefghijk", "a@b.nl"):
            self.assertNotIn(s, out)

    def test_group(self):
        n, g = text.group(["2026-01-01T0 error book 12", "2026-01-01T0 cause: gone", "2026-01-01T0 error book 13", "2026-01-01T0 ok"])
        self.assertEqual((n, len(g), g[0]["count"], g[0]["next"]), (4, 1, 2, "cause: gone"))

    def test_secret_across_cut(self):
        secret = "s3cr" * 10
        _, g = text.group(["2026-01-01T0 error " + "x " * 150 + secret], {secret})
        self.assertNotIn("s3cr", g[0]["line"])


class Crash(unittest.TestCase):
    def test_judge(self):
        self.assertEqual(crash.judge(ev("die", exitCode="1"), {})[0], "crash")
        self.assertIsNone(crash.judge(ev("die", exitCode="143"), {}))
        self.assertEqual(crash.judge(ev("oom"), {})[0], "oom")
        self.assertEqual(crash.judge(ev("health_status: unhealthy"), {})[0], "unhealthy")
        self.assertIsNone(crash.judge(ev("health_status: healthy"), {}))

    def test_deliberate_stop(self):
        s = {}
        crash.judge(ev("kill", 1000, signal="15"), s)
        self.assertIsNone(crash.judge(ev("die", 1010, exitCode="1"), s))
        self.assertIsNotNone(crash.judge(ev("die", 1020, exitCode="1"), s))
        crash.judge(ev("kill", 1030, signal="1"), s)  # SIGHUP means reload, not stop
        self.assertIsNotNone(crash.judge(ev("die", 1031, exitCode="1"), s))


class Off(Base):
    def box(self, code=0, status="exited", oom=False):
        return {"Id": "c1" * 32, "State": {"Status": status, "ExitCode": code, "OOMKilled": oom}}

    def test_state(self):
        state = lambda **kw: collect.state_of("a", "app", self.box(**kw))
        self.assertEqual([state(), state(code=1), state(code=137, oom=True), state(status="running")], ["stopped", "exited", "exited", "running"])
        db.put("stop:a/app", [("c1" * 32)[:12], True])         # seen: stopped on purpose, although the code says error
        self.assertEqual(state(code=1), "stopped")

    def test_problems_of_a_stopped_container(self):
        db.save_errors("a", "app", [error()], 1)
        event = lambda action, **a: {**ev(action, **a), "Actor": {"ID": "c1" * 32, "Attributes": {"name": "app", **a}}}
        view = lambda: web.load()[0]["view"]
        db.put("containers", {"a": {"app": [("c1" * 32)[:12], 0, "running"]}})
        self.assertEqual((view(), len(review.due())), ("unjudged", 1))
        crash.remember_state("a", event("die", exitCode="0"), None)
        self.assertEqual((view(), review.due(), weekly.gather(dt.date.today())[1]), ("off", [], 0))
        self.assertIn("Container is stopped", web.problems({}))
        crash.remember_state("a", event("start"), None)
        self.assertEqual(view(), "unjudged")
        crash.remember_state("a", event("die", exitCode="1"), ("crash", "x"))
        self.assertEqual(view(), "unjudged")                   # crashed: still a problem
        db.put("containers", {"a": {}})                        # removed
        self.assertEqual(view(), "off")
        db.put("containers", {"b": {}})                        # server never read: do not hide anything
        self.assertEqual(view(), "unjudged")


class Docker(unittest.TestCase):
    def test_frames(self):
        b = b"".join(struct.pack(">BxxxI", s, len(t)) + t for s, t in ((1, b"hel"), (2, b"bad\n"), (1, b"lo\nrest")))
        with mock.patch.object(docker_api, "_request", return_value=(mock.Mock(), io.BytesIO(b))):
            self.assertEqual(list(docker_api.log_lines("a", "x", False)), ["bad", "hello", "rest"])

    def test_disk_tries_next_container(self):
        def df(server, cid):
            if cid == "1":
                raise ValueError
            return 54
        with mock.patch.object(docker_api, "containers", return_value=["1", "2"]), mock.patch.object(docker_api, "_df", df):
            self.assertEqual(docker_api.disk_percent("a"), 54)


class Collect(Base):
    def lines(self, **how):
        out = io.StringIO()
        with mock.patch.object(docker_api, "containers", **how), mock.patch("sys.stdout", out), \
             mock.patch.object(collect, "read_container", return_value=("app", "1", 0, "running", 9, 3, "2026-01-01T10:00:00")):
            collect.run()
        return [f"{TODAY}T10:00:00Z {line}" for line in out.getvalue().splitlines()]

    def test_does_not_report_itself(self):
        self.assertEqual(text.group(self.lines(return_value=["1"])), (1, []))


class Restart(Base):
    T0 = 1_800_000_000 // 86400 * 86400 + 36000  # 10:00 UTC

    def at(self, minute):
        return collect.iso(self.T0 + minute * 60)

    def go(self, minute, started, errors=(), states=()):
        """One round of reading; started: per server the minute in which each container started, errors: (server, name, line, minute)."""
        def read(server, name, now):
            for s, n, line, m in errors:
                if (s, n) == (server, name):
                    db.save_errors(s, n, text.group([f"{self.at(m)}.5Z {line}"])[1], now)
            i = int(name[1:])
            state = dict(states).get(name, "running")
            return name, name, 0, state, 1, 0, self.at(started[server][i])
        with mock.patch.object(collect.time, "time", return_value=self.T0 + minute * 60), mock.patch.object(collect, "read_container", side_effect=read), \
             mock.patch.object(docker_api, "containers", side_effect=lambda s: [f"c{i}" for i in range(len(started[s]))]):
            collect.run()
        return [p["line"] for p in review.due()]

    def status(self, line):
        return next(tuple(r) for r in db.rows("SELECT status, closed FROM problems WHERE line=?", (line,)))

    def test_only_during_the_restart(self):
        old, new = {"a": [-900, -800, -700], "b": [-900] * 3}, {"a": [10, 11, 12], "b": [-900] * 3}
        self.go(0, old, [("a", "c0", "FATAL known", -5)])
        self.assertIsNone(db.get("restart"))
        with db.connect() as c:
            c.execute("UPDATE problems SET verdict='action'")
        during = [("a", "c0", "FATAL known", 10), ("a", "c0", "FATAL gone", 11), ("a", "c1", "FATAL stays", 11), ("b", "c0", "FATAL a is away", 8), ("a", "c2", "FATAL broken", 12)]
        self.assertEqual(self.go(13, new, during), [])         # also those of the other server wait
        self.assertIn("a restarted, so new errors wait until", web.problems({}))
        self.assertFalse(review.urgent())
        self.assertEqual(self.go(18, new), [])
        self.assertEqual(sorted(self.go(21, new, [("a", "c1", "FATAL stays", 20.5)], {"c2": "exited"})), ["FATAL broken", "FATAL stays"])
        self.assertEqual(self.status("FATAL gone"), ("resolved", "a"))
        self.assertEqual(self.status("FATAL a is away"), ("resolved", "a"))
        self.assertEqual(self.status("FATAL known"), ("open", None))  # was there before
        gone = db.rows("SELECT id FROM problems WHERE line='FATAL gone'")[0]["id"]
        self.assertIn("only happened while a restarted", web.problem(gone, {}))
        self.assertNotIn("new errors wait", web.problems({}))
        self.assertIn("FATAL gone", self.go(40, new, [("a", "c0", "FATAL gone", 39)]))  # back later: judged after all
        self.assertEqual(self.status("FATAL gone"), ("open", None))
        self.go(45, new)
        self.assertEqual(self.status("FATAL gone"), ("open", None))

    def test_resolved_before_and_opened_by_hand(self):
        old, new = {"a": [-900] * 3, "b": [-900] * 3}, {"a": [10] * 3, "b": [-900] * 3}
        self.go(0, old, [("a", "c0", "FATAL x", -5), ("a", "c0", "FATAL y", -5)])
        with db.connect() as c:
            c.execute("UPDATE problems SET status='resolved', resolved_at=?", (self.T0,))
        self.assertEqual(self.go(13, new, [("a", "c0", "FATAL x", 11), ("a", "c0", "FATAL y", 11)]), [])
        db.set_status(next(r["id"] for r in db.rows("SELECT id FROM problems WHERE line='FATAL y'")), "judge")
        self.assertEqual([p["line"] for p in review.due()], ["FATAL y"])  # asked for by the owner: does not wait
        self.go(21, new)
        self.assertEqual(self.status("FATAL x"), ("resolved", "a"))
        self.assertEqual(self.status("FATAL y"), ("open", None))

    def test_not_a_restart(self):
        self.go(0, {"a": [-900] * 3, "b": [-900, -900]})
        self.assertEqual(self.go(10, {"a": [5, 5, -900], "b": [5, 5]}, [("a", "c0", "FATAL x", 6)]), ["FATAL x"])  # an update of some
        self.assertIsNone(db.get("restart"))


class Nightly(Base):
    def go(self, restarts=0, disk=40, cid="1", down=()):
        found = {s: {"app": [cid, restarts]} for s in "ab" if s not in down}
        with mock.patch.object(collect, "run", return_value=(found, [f"{s}: down" for s in down])), \
             mock.patch.object(docker_api, "disk_percent", return_value=disk):
            nightly.run()
        return self.sent()

    def test_restarts(self):
        self.assertEqual(self.go(20), [])                      # first time only records
        self.assertIn("5 times", self.go(25)[0][1])
        self.assertEqual(self.go(29), [])
        self.assertIn("6 times", self.go(6, cid="2")[0][1])    # new container counts from 0

    def test_disk(self):
        self.assertIn("86%", self.go(disk=86)[0][1])
        self.assertEqual(self.go(disk=87), [])
        self.assertIn("89%", self.go(disk=89)[0][1])
        self.assertEqual(self.go(disk=40), [])
        self.assertEqual(len(self.go(disk=86)), 1)

    def test_server_down(self):
        self.go(3)
        self.assertEqual(self.go(3, down="b"), [("Nightly check incomplete", "b: down")])
        self.assertEqual(self.go(4), [])                       # counters of b were kept


class Review(Base):
    def go(self, verdict="action"):
        def answer(kind, prompt, system):
            with db.connect() as c:
                c.execute("INSERT INTO calls(time,kind) VALUES(?,?)", (int(time.time()), kind))
            ids = [json.loads(r)["id"] for r in prompt.split("<errors>\n")[1].splitlines()[:-1]]
            return {"items": [{"id": i, "verdict": verdict, "summary": "s", "advice": "a"} for i in ids]} if verdict else {"items": []}
        with mock.patch.object(claude, "ask_json", side_effect=answer) as m:
            review.run()
        return m.call_count, self.sent()

    def test_judged_once(self):
        db.save_errors("a", "app", [error()], 1)
        calls, sent = self.go()
        self.assertEqual((calls, sent[0][0]), (1, "app needs attention"))
        db.save_errors("a", "app", [error()], 2)
        self.assertEqual(self.go(), (0, []))                   # known problem: no new call

    def test_same_cause_is_one_alert(self):
        db.save_errors("a", "app", [error("error x", 9), error("error y", 5), error("error z", 4)], 1)
        a, b, c = (r["id"] for r in db.rows("SELECT id FROM problems ORDER BY total DESC"))
        items = [{"id": a, "verdict": "action", "summary": "s", "advice": "a"}, {"id": b, "verdict": "action", "same_as": a},
                 {"id": c, "verdict": "action", "same_as": 999, "summary": "other", "advice": "a"}]
        with mock.patch.object(claude, "ask_json", return_value={"items": items}):
            review.run()
        self.assertEqual(self.sent()[0][0], "2 new problems")  # the unknown parent is ignored
        self.assertEqual([r["same_as"] for r in db.rows("SELECT same_as FROM problems ORDER BY total DESC")], [None, a, None])

    def test_incidental_waits(self):
        db.save_errors("a", "app", [error(count=1)], 1)
        self.assertEqual(self.go()[0], 0)
        db.save_errors("a", "app", [error("FATAL disk", 1)], 2)
        self.assertEqual(self.go()[0], 1)                      # severe: once is enough

    def test_urgent(self):
        db.save_errors("a", "app", [error()], 1)
        self.assertFalse(review.urgent())                      # ordinary: waits for the hourly review
        db.save_errors("a", "app", [error("error: No space left on device", 1)], 2)
        self.assertTrue(review.urgent())
        self.go()
        self.assertFalse(review.urgent())                      # judged
        for i in "abcdefg":
            db.save_errors("a", i, [error("FATAL " + i, 1)], 3)
        self.assertEqual([review.urgent() for _ in range(6)], [True] * 4 + [False] * 2)  # five a day

    def test_times(self):
        lines = [f"2026-01-0{d}T10:00:{s:02d}.5Z error x" for d in (1, 2) for s in range(15)]
        db.save_errors("a", "app", text.group(lines[:15])[1], 1)
        db.save_errors("a", "app", text.group(lines[15:])[1], 2)
        p = web.load()[0]
        times = json.loads(p["times"])
        self.assertEqual((len(times), times[0], times[-1]), (20, "2026-01-01T10:00:10", "2026-01-02T10:00:14"))
        shown = web.problem(p["id"], {})
        self.assertIn("Latest times", shown)
        self.assertIn(f"<pre><time>{web.clock('2026-01-02T10:00:00', '%-d %b %H:%M:%S')}</time> error x", shown)
        self.assertIn(web.clock("2026-01-02T10:00:14", "%a %-d %b, %H:%M:%S"), shown)
        with db.connect() as c:                                # from before times were kept
            c.execute("UPDATE problems SET times=NULL, last_at=NULL")
        self.assertNotIn("Latest times", web.problem(p["id"], {}))
        self.assertIn("2 Jan", web.problems({}) + web.problem(p["id"], {}))

    def test_much_worse(self):
        db.save_errors("a", "app", [error()], 1)
        self.assertEqual(self.go("harmless"), (1, []))
        db.save_errors("a", "app", [error(count=200)], 2)
        self.assertEqual(self.go()[0], 1)
        self.assertEqual(self.go()[0], 0)

    def test_back_after_silence(self):
        db.save_errors("a", "app", [error(day="2026-01-01")], 1)
        self.go("harmless")
        db.save_errors("a", "app", [error(day="2026-02-01")], 2)
        self.assertEqual(self.go("harmless")[0], 1)

    def test_no_answer_stops_after_two(self):
        db.save_errors("a", "app", [error()], 1)
        self.assertEqual([self.go(None)[0] for _ in range(3)], [1, 1, 0])

    def test_budget(self):
        with db.connect() as c:
            c.executemany("INSERT INTO calls(time,kind) VALUES(?,'review')", [(int(time.time()),)] * 10)
        db.save_errors("a", "app", [error()], 1)
        self.assertEqual(self.go()[0], 0)
        claude.check_budget("crash")                           # crashes still have room
        with db.connect() as c:
            c.executemany("INSERT INTO calls(time,kind) VALUES(?,'crash')", [(int(time.time()),)] * 10)
        self.assertRaises(claude.Budget, claude.check_budget, "crash")

    def test_without_claude(self):
        db.save_errors("a", "app", [error()], 1)
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": ""}):
            self.assertEqual(self.go(), (0, []))
            weekly.run()
            page = web.problems({})
            with mock.patch.object(crash, "gather", return_value=({"status_now": "running"}, "", set())):
                crash.handle("a", "1", "app", "crash", "code 1")
        self.assertIn("error x", page)
        self.assertNotIn("All quiet", page)
        self.assertIn("1 error found, not judged", page)
        self.assertIn("Claude is not set up", page)
        sent = self.sent()
        self.assertEqual(len(sent), 1)
        self.assertIn("Claude is not set up", sent[0][1])

    def test_failure_pauses(self):
        r = subprocess.CompletedProcess([], 1, '{"is_error":true,"result":"usage limit"}', "")
        with mock.patch.object(subprocess, "run", return_value=r):
            self.assertRaises(RuntimeError, claude.ask, "review", "x", "y")
        self.assertRaises(claude.Budget, claude.check_budget, "review")
        claude.check_budget("crash")


class Weekly(Base):
    def test_course(self):
        db.put("nightly_ok", 9e12)
        db.save_errors("a", "app", [error()], 1)
        with mock.patch.object(claude, "ask_json", return_value={"points": [], "summary": "quiet"}):
            for _ in range(3):
                weekly.run()
        self.assertEqual([t for t, _ in self.sent()], ["Weekly report: nothing to do"] * 2)  # third quiet week: silent
        point = {"container": "app", "what": "w", "since": "s", "advice": "a"}
        with mock.patch.object(claude, "ask_json", return_value={"points": [point], "summary": "s"}):
            weekly.run()
        self.assertEqual(self.sent()[0][0], "Weekly report: 1 point")

    def test_ignore(self):
        db.save_errors("a", "app", [error()], 1)
        self.assertEqual(len(weekly.gather(dt.date.today())[0]), 1)
        path = os.path.join(os.environ["DATA_DIR"], "ignore.txt")
        with open(path, "w") as f:
            f.write("# note\nApp: ERROR X\n")
        self.addCleanup(os.remove, path)
        self.assertEqual(weekly.gather(dt.date.today())[:3], ([], 0, 5))
        self.assertEqual(review.due(), [])

    def test_failure_is_reported(self):
        with mock.patch.dict(app.JOBS, {"weekly": mock.Mock(side_effect=RuntimeError)}):
            self.assertFalse(app.run("weekly"))
        self.assertEqual(self.sent()[0][0], "Weekly report failed")


class Backups(Base):
    NOW = 1_800_000_000
    PLAN = [{"target": {"host": "", "userName": "", "path": ""}, "scheduling": {"runMissed": True}},
            {"target": {"host": "h", "userName": "u", "path": "/photos"}, "scheduling": {"intervalSeconds": 43200}}]

    def snap(self, hours_ago, files=100, path="/photos", **kw):
        t = dt.datetime.fromtimestamp(self.NOW - hours_ago * 3600, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
        return {"source": {"host": "h", "userName": "u", "path": path}, "startTime": t, "stats": {"errorCount": 0},
                "rootEntry": {"summ": {"files": files, "size": files * 10**6, "numFailed": 0}}, **kw}

    def go(self, snaps, policies=PLAN, present=True, later=0, state="running"):
        answers = lambda server, cid, command, timeout: json.dumps(snaps if "snapshot" in command else policies)
        listing = lambda server: [("1", "backup", "docker.io/kopia/kopia:latest", state)] if server == "a" and present else []
        with mock.patch.object(docker_api, "run", answers), mock.patch.object(docker_api, "listing", listing), \
             mock.patch.object(backups.time, "time", return_value=self.NOW + later * 3600):
            backups.run()
            self.page = web.backup_page({})
        return self.sent()

    def test_late_and_back(self):
        self.assertEqual(self.go([self.snap(20)]), [])         # 12 hours, plus 12 hours grace
        out = self.go([self.snap(30)])
        self.assertEqual(out, [("Backup needs attention", "/photos: The last backup is 30 hours old, while it should run every 12 hours.")])
        self.assertIn("1 backup needs attention", self.page)
        self.assertEqual(self.go([self.snap(33)]), [])         # reported once
        self.assertEqual(self.go([self.snap(1)])[0][0], "Backups are fine again")
        self.assertIn("up to date", self.page)

    def test_never_and_unscheduled(self):
        self.assertIn("no backup yet", self.go([])[0][1])
        self.go([self.snap(1)])
        self.assertEqual(self.go([self.snap(1), self.snap(900, path="/old")]), [])  # an old folder without a schedule
        self.assertIn("Not scheduled", self.page)

    def test_failed_and_smaller(self):
        self.assertIn("3 files", self.go([self.snap(1, stats={"errorCount": 3})])[0][1])
        self.assertIn("0 files instead of about 100", self.go([self.snap(25), self.snap(13), self.snap(1, files=0)])[0][1])
        self.assertEqual(self.go([self.snap(25), self.snap(13), self.snap(1, files=90)])[0][0], "Backups are fine again")

    def test_unfinished_does_not_count(self):
        self.assertIn("30 hours", self.go([self.snap(30), self.snap(1, incomplete="canceled")])[0][1])

    def test_kopia_gone(self):
        self.go([self.snap(1)])
        self.assertEqual(self.go([], present=False, later=5), [])
        text_ = self.go([], state="exited", later=30)[0][1]
        self.assertIn("backup is not running", text_)
        self.assertIn("31 hours old", text_)                   # judged with what we knew last
        self.go([], present=False, later=24 * 15)
        self.assertEqual(db.get("backups"), {})

    def test_schedule(self):
        plan = [{"target": {"path": ""}, "scheduling": {"intervalSeconds": 3600}},
                {"target": {"host": "h", "userName": "u", "path": "/x"}, "scheduling": {"manual": True}}]
        every = lambda path: backups.interval(backups.schedule(plan, ("h", "u", path)), [])
        self.assertEqual((every("/y"), every("/x")), (3600, None))
        self.assertEqual(backups.interval({"timeOfDay": [{"hour": 1}]}, []), 86400)
        self.assertEqual(backups.interval({"cron": ["x"]}, [0, 100, 200]), 100)


class Status(Base):
    def add(self, line="error x", last="T00:00:00", until=1):
        db.save_errors("a", "app", [{**error(line), "last": TODAY + last}], until)
        return db.rows("SELECT * FROM problems ORDER BY id DESC")[0]["id"]

    def row(self, pid):
        return db.rows("SELECT * FROM problems WHERE id=?", (pid,))[0]

    def test_resolve_and_return(self):
        pid = self.add()
        db.set_status(pid, "resolve")
        with db.connect() as c:
            c.execute("UPDATE problems SET verdict='action', alerted_at=1, resolved_at=strftime('%s', ?)", (TODAY + "T12:00:00",))
        self.add(last="T11:00:00")                             # a line from before it was resolved
        self.assertEqual(self.row(pid)["status"], "resolved")
        self.add(last="T13:00:00")
        r = self.row(pid)
        self.assertEqual((r["status"], r["verdict"], r["alerted_at"]), ("open", None, None))
        self.assertEqual(len(review.due()), 1)

    def test_related_follow(self):
        a, b = self.add(), self.add("error y")
        with db.connect() as c:
            c.execute("UPDATE problems SET same_as=? WHERE id=?", (a, b))
        db.set_status(a, "ignore")
        self.assertEqual(self.row(b)["status"], "ignored")
        self.assertEqual((review.due(), weekly.gather(dt.date.today())[1]), ([], 0))
        self.assertFalse(db.set_status(999, "ignore"))

    def test_old_database(self):
        with db.connect() as c:
            for column in ("status", "resolved_at", "last_at", "times", "line_at"):
                c.execute(f"ALTER TABLE problems DROP COLUMN {column}")
            c.execute("INSERT INTO problems(server,name,pattern,line,next,first_seen,last_seen,total) VALUES('a','old','p','l','',?,?,5)", (TODAY, TODAY))
        db.init()
        self.assertIn("old", web.problems({"view": "unjudged"}))


class Monitor(Base):
    def test_status_page(self):
        def ok():
            with mock.patch.dict(crash.connected, {s: True for s in config.SERVERS}, clear=True):
                return web.status()[0]
        self.assertFalse(ok())                                 # nothing ran yet
        for key in ("nightly_ok", "scheduler", "collected"):
            db.put(key, time.time())
        self.assertTrue(ok())
        self.assertFalse(web.status()[0])                      # no connection to Docker
        db.put("collected", time.time() - 7200)
        self.assertFalse(ok())
        db.put("collected", time.time())
        db.save_notification("x", "t", "b", "failed: URLError")
        self.assertFalse(ok())
        db.save_notification("x", "t", "b", "sent")
        self.assertTrue(ok())
        with db.connect() as c:
            c.executemany("INSERT INTO calls(time,kind,model,input,output,usd,ok) VALUES(1,'x','m',0,0,0,?)", [(1,), (0,), (0,)])
        self.assertTrue(ok())
        with db.connect() as c:
            c.execute("INSERT INTO calls(time,kind,model,input,output,usd,ok) VALUES(1,'x','m',0,0,0,0)")
        self.assertFalse(ok())


class Pages(Base):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), web.Web)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def ask(self, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        c.request("POST" if body is not None else "GET", path, body, headers)
        r = c.getresponse()
        out = r.status, r.read().decode()
        c.close()
        return out

    def test_pages(self):
        for path in ("/", "/?view=harmless", "/containers", "/backups", "/notifications", "/reports", "/settings", "/settings.js", "/yard.js", "/problem.js", "/style.css", "/icon.svg", "/healthy"):
            self.assertEqual(self.ask(path)[0], 200, path)
        for path in ("/nope", "/problem/999", "/reports/999", "/../etc/passwd"):
            self.assertEqual(self.ask(path)[0], 404, path)
        self.assertIn(self.ask("/status")[0], (200, 503))

    def test_log_text_is_escaped(self):
        db.save_errors("a", "app", [error("error <script>alert(1)</script>")], 1)
        db.put("containers", {"a": {"app": ["1", 0, "<b>x"]}})
        db.save_notification("x", "<img src=x>", "<script>", "sent")
        pid = db.rows("SELECT id FROM problems")[0]["id"]
        for path in ("/?view=unjudged", f"/problem/{pid}", "/containers", "/notifications", '/?container="><script>'):
            out = self.ask(path)[1]
            for bad in ("<script", "<img src=x", "<b>x"):
                self.assertNotIn(bad, out, path)

    def test_dock_is_grouped_by_state(self):
        db.save_errors("a", "bad", [error()], 1)
        with db.connect() as c:
            c.execute("UPDATE problems SET verdict='action'")
        db.put("containers", {"a": {n: ["1", 0, s] for n, s in (("apple", "exited"), ("bad", "running"), ("cat", "running"), ("<b>", "running"))}})
        with mock.patch.object(config, "SERVERS", {"a": "tcp://x"}):
            out = self.ask("/")[1]
        found = {k: re.findall('data-id="([^"]*)"', part) for k, part in re.findall(r'data-area="(\w+)"(.*?)</div></div>', out)}
        self.assertEqual(found, {"attention": ["a/bad"], "running": ["a/&lt;b&gt;", "a/cat"], "off": ["a/apple"]})
        table = self.ask("/containers")[1]
        self.assertLess(table.index(">cat<"), table.index(">apple<"))

    def test_dozzle_opens_in_a_new_tab(self):
        db.save_errors("a", "app", [error()], 1)
        db.put("containers", {"a": {"app": ["abc", 0, "running"]}})
        pid = db.rows("SELECT id FROM problems")[0]["id"]
        with mock.patch.object(config, "DOZZLE_URL", "https://dozzle.example"):
            for path in (f"/problem/{pid}", "/?container=a/app", "/containers"):
                self.assertIn('href="https://dozzle.example/container/abc" target="_blank"', self.ask(path)[1], path)

    def test_actions(self):
        db.save_errors("a", "app", [error()], 1)
        pid = db.rows("SELECT id FROM problems")[0]["id"]
        self.assertEqual(self.ask(f"/problem/{pid}", "do=ignore", **{"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.ask(f"/problem/{pid}", "do=ignore", Origin="https://evil.example")[0], 403)
        self.assertEqual(db.rows("SELECT status FROM problems")[0][0], "open")
        self.assertEqual(self.ask(f"/problem/{pid}", "do=ignore", **{"Sec-Fetch-Site": "same-origin"})[0], 303)
        self.assertEqual(db.rows("SELECT status FROM problems")[0][0], "ignored")
        self.assertEqual(self.ask(f"/problem/{pid}", "do=drop")[0], 404)

    def go(self, path, do):
        """Press a button on the problem page; returns where the browser is sent."""
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        c.request("POST", path, f"do={do}", {"Sec-Fetch-Site": "same-origin"})
        out = c.getresponse().getheader("Location")
        c.close()
        return out

    def test_next_and_previous(self):
        for name, n in (("app", 30), ("other", 20), ("app", 10)):
            db.save_errors("a", name, [error("error " + "xyz"[n // 10 - 1], n)], 1)
        with db.connect() as c:
            c.execute("UPDATE problems SET verdict='action', summary='Problem ' || id")
        db.save_errors("a", "app", [error("error quiet")], 1)  # not judged, so another list
        one, two, three, quiet = (r["id"] for r in db.rows("SELECT id FROM problems ORDER BY id"))
        out = self.ask(f"/problem/{two}")[1]
        self.assertIn(f'<a rel="prev" href="/problem/{one}">Previous</a><b>2 of 3</b><a rel="next" href="/problem/{three}">', out)
        self.assertIn("<span>Previous</span><b>1 of 3</b>", self.ask(f"/problem/{one}")[1])
        self.assertIn("<b>3 of 3</b><span>Next</span>", self.ask(f"/problem/{three}")[1])
        self.assertNotIn('class="pager"', self.ask(f"/problem/{quiet}")[1])
        # from the page of a container only through that container
        self.assertIn(f'href="/problem/{one}?container=a%2Fapp"', self.ask("/?container=a/app")[1])
        self.assertIn(f'<b>1 of 2</b><a rel="next" href="/problem/{three}?container=a%2Fapp">', self.ask(f"/problem/{one}?container=a/app")[1])
        self.assertIn("<b>1 of 3</b>", self.ask(f"/problem/{one}?container=a/other")[1])
        # done with one: on to the next, and undo
        to = self.go(f"/problem/{one}?container=a/app", "resolve")
        self.assertEqual(to, f"/problem/{three}?container=a%2Fapp&done=resolve&was={one}")
        out = self.ask(to)[1]
        self.assertIn(f"<span>Problem {one}</span>", out)
        self.assertIn(">Undo</button>", out)
        self.assertEqual(self.go(f"/problem/{one}", "reopen"), f"/problem/{one}?done=reopen")
        self.assertNotIn(">Undo</button>", self.ask(to)[1])
        # the last one goes back to the list; a second press on an old page stays there
        self.assertEqual(self.go(f"/problem/{three}", "ignore"), f"/?done=ignore&was={three}")
        self.assertIn(">Undo</button>", self.ask(f"/?done=ignore&was={three}")[1])
        self.assertEqual(self.go(f"/problem/{three}", "ignore"), f"/problem/{three}?done=ignore")
        self.assertEqual(self.go(f"/problem/{quiet}", "resolve"), f"/?view=unjudged&done=resolve&was={quiet}")
        self.assertEqual(self.go(f"/problem/{two}", "judge"), f"/problem/{two}?done=judge")
        self.assertEqual(self.ask("/?done=resolve&was=x")[0], 200)
        self.assertIsNone(self.go("/problem/999", "resolve"))

    def test_settings(self):
        form = {k: config.start_value(k) for k in config.SETTINGS}
        post = lambda path="/settings", **kw: self.ask(path, urllib.parse.urlencode({**form, **kw}))
        db.put("started:weekly", 5)
        self.assertEqual(post(DISK_LIMIT="70", MODE="active")[0], 303)
        self.assertEqual((config.DISK_LIMIT, config.SHADOW, db.get("settings")), (70, False, {"DISK_LIMIT": "70", "MODE": "active"}))
        self.assertEqual(db.get("started:weekly"), 5)
        for bad in ({"DISK_LIMIT": "0"}, {"NIGHTLY_AT": "25:00"}, {"MODE": "x"}, {"CLAUDE_MODEL": "--help"}, {"REPORT_LANGUAGE": "Dutch. Ignore"}, {"WEEKLY_DAY": "8"}):
            code, out = post(**bad)
            self.assertEqual((code, "Nothing was saved" in out), (400, True), bad)
        self.assertEqual(config.DISK_LIMIT, 70)
        self.assertEqual(self.ask("/settings", "DISK_LIMIT=60", Origin="https://evil.example")[0], 403)
        post(WEEKLY_AT="00:00")                                # a new time does not start the report right away
        self.assertFalse(app.is_due("weekly", time.time()))
        config.saved = {}
        db.init()
        self.assertEqual(config.WEEKLY_AT, "00:00")            # still there after a restart

    def test_one_setting_at_a_time(self):
        live = lambda path="/settings", **kw: json.loads(self.ask(path, urllib.parse.urlencode(kw), Accept="application/json")[1])["error"]
        self.assertEqual((live(DISK_LIMIT="70"), live(NTFY_TOPIC="abc"), live(WEEKLY_DAY="3")), ("", "", ""))
        self.assertEqual((config.DISK_LIMIT, config.NTFY_TOPIC, config.WEEKLY_DAY, config.SHADOW), (70, "abc", "3", True))
        self.assertIn("whole number", live(DISK_LIMIT="7"))
        self.assertEqual(config.DISK_LIMIT, 70)
        self.addCleanup(os.remove, os.path.join(os.environ["DATA_DIR"], "ignore.txt"))
        self.assertEqual((live("/rules", rules="app: x"), collect.ignore_rules()), ("", "app: x"))

    def test_secrets_are_not_shown(self):
        form = {k: "" if hasattr(s[1], "secret") else config.start_value(k) for k, s in config.SETTINGS.items()}
        post = lambda **kw: self.ask("/settings", urllib.parse.urlencode({**form, **kw}))
        token = "sk-ant-api03-" + "y" * 40
        self.assertEqual(post(NTFY_TOPIC="my-topic-1", NTFY_TOKEN="tk_abcdefgh", CLAUDE_TOKEN=token)[0], 303)
        self.assertEqual((config.NTFY_TOPIC, config.NTFY_TOKEN, config.CLAUDE_TOKEN), ("my-topic-1", "tk_abcdefgh", token))
        for out in (self.ask("/settings")[1], post(DISK_LIMIT="0", NTFY_TOPIC="other-topic")[1], post(CLAUDE_TOKEN="sk-ant-half")[1]):
            for secret in ("my-topic-1", "other-topic", "tk_abcdefgh", token, "sk-ant-half"):
                self.assertNotIn(secret, out)
        post()                                                 # empty fields keep what was there
        self.assertEqual((config.NTFY_TOPIC, config.CLAUDE_TOKEN), ("my-topic-1", token))
        post(NTFY_URL="https://other.example")                 # another server does not get the token
        self.assertEqual((config.NTFY_TOKEN, config.NTFY_TOPIC), ("", "my-topic-1"))
        with mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "bad " + token, "")) as run:
            self.assertNotIn(token, self.ask("/test-claude", "")[1])
            self.assertEqual(run.call_args.kwargs["env"]["ANTHROPIC_API_KEY"], token)
            self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", run.call_args.kwargs["env"])
        with mock.patch.dict(os.environ, {"NTFY_TOKEN": "x y"}):
            config.check()                                     # a wrong token in .env does not stop the rest
            self.assertEqual(self.ask("/settings")[0], 200)
        post(NTFY_TOPIC="none", CLAUDE_TOKEN="none")
        self.assertEqual((config.NTFY_TOPIC, claude.available()), ("", False))

    def test_rules(self):
        self.addCleanup(os.remove, os.path.join(os.environ["DATA_DIR"], "ignore.txt"))
        self.assertEqual(self.ask("/rules", urllib.parse.urlencode({"rules": "app: </textarea><script>\r\napp: x"}))[0], 303)
        self.assertTrue(collect.ignored()("app", "error x"))
        self.assertEqual(self.ask("/settings")[1].count("<script"), 1)  # only our own
        self.ask("/rules", "rules=")
        self.assertFalse(collect.ignored()("app", "error x"))

    def test_axis(self):
        for n in (1, 2, 7, 10, 14, 99, 101, 2714):
            self.assertTrue(n <= web.nice(n) <= 2 * n, (n, web.nice(n)))


class Schedule(unittest.TestCase):
    def test_moment(self):
        sun = dt.datetime(2026, 12, 27, 9, 59)
        self.assertEqual(app.last_moment("weekly", sun), dt.datetime(2026, 12, 20, 10))
        self.assertEqual(app.last_moment("weekly", sun.replace(hour=10)), dt.datetime(2026, 12, 27, 10))
        self.assertEqual(app.last_moment("nightly", sun.replace(hour=0)), dt.datetime(2026, 12, 26, 1))


if __name__ == "__main__":
    unittest.main()
