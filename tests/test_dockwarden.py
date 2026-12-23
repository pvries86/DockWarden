import datetime as dt, io, json, os, struct, subprocess, tempfile, time, unittest
from unittest import mock
os.environ.update(DATA_DIR=tempfile.mkdtemp(), SERVERS="a=tcp://a:1,b=tcp://b:1", MODE="shadow")
from dockwarden import __main__ as app, claude, collect, crash, db, docker_api, nightly, review, text, weekly

TODAY = dt.date.today().isoformat()


def ev(action, t=1000, **a):
    return {"Action": action, "Actor": {"ID": "c1", "Attributes": {"name": "app", **a}}, "time": t}


def error(line="error x", count=5, day=TODAY):
    return {"day": day, "pattern": text.pattern(line), "count": count, "line": line, "next": ""}


class Base(unittest.TestCase):
    def setUp(self):
        db.init()
        with db.connect() as c:
            for t in ("counts", "problems", "state", "notifications", "reports", "calls"):
                c.execute(f"DELETE FROM {t}")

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


class Schedule(unittest.TestCase):
    def test_moment(self):
        sun = dt.datetime(2026, 12, 27, 9, 59)
        self.assertEqual(app.last_moment("weekly", sun), dt.datetime(2026, 12, 20, 10))
        self.assertEqual(app.last_moment("weekly", sun.replace(hour=10)), dt.datetime(2026, 12, 27, 10))
        self.assertEqual(app.last_moment("nightly", sun.replace(hour=0)), dt.datetime(2026, 12, 26, 1))


if __name__ == "__main__":
    unittest.main()
