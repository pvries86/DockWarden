import contextlib, json, os, sqlite3, time
from . import config, text

SCHEMA = """
CREATE TABLE IF NOT EXISTS problems(id INTEGER PRIMARY KEY, server TEXT, name TEXT, pattern TEXT, line TEXT, next TEXT,
  first_seen TEXT, last_seen TEXT, total INTEGER DEFAULT 0, verdict TEXT, summary TEXT, advice TEXT,
  judged_at INTEGER, judged_peak INTEGER, attempts INTEGER DEFAULT 0, alerted_at INTEGER,
  same_as INTEGER REFERENCES problems(id) ON DELETE SET NULL, UNIQUE(server, name, pattern));
CREATE TABLE IF NOT EXISTS counts(problem_id INTEGER REFERENCES problems(id) ON DELETE CASCADE, day TEXT, count INTEGER,
  PRIMARY KEY(problem_id, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY, time INTEGER, kind TEXT, title TEXT, body TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS reports(id INTEGER PRIMARY KEY, time INTEGER, day TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS calls(id INTEGER PRIMARY KEY, time INTEGER, kind TEXT, model TEXT, input INTEGER, output INTEGER,
  usd REAL, ok INTEGER);
"""


@contextlib.contextmanager
def connect():
    os.makedirs(config.DATA_DIR, exist_ok=True)
    c = sqlite3.connect(os.path.join(config.DATA_DIR, "dockwarden.db"), timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        with c:
            yield c
    finally:
        c.close()


def init():
    os.umask(0o077)
    with connect() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
        have = {r["name"] for r in c.execute("PRAGMA table_info(problems)")}
        for column, kind in (("status", "TEXT DEFAULT 'open'"), ("resolved_at", "INTEGER"), ("last_at", "TEXT"), ("times", "TEXT"), ("line_at", "TEXT"),
                             ("since", "TEXT"), ("closed", "TEXT")):  # first time since it is new or back; servers whose restart caused it
            if column not in have:
                c.execute(f"ALTER TABLE problems ADD COLUMN {column} {kind}")
    config.saved = get("settings", {})


def get(key, default=None):
    with connect() as c:
        r = c.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return json.loads(r[0]) if r else default


def _put(c, key, value):
    c.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (key, json.dumps(value)))


def put(key, value):
    with connect() as c:
        _put(c, key, value)


def save_settings(values):
    """Only what differs from the starting value is stored."""
    config.saved = {k: v for k, v in values.items() if v != config.start_value(k)}
    put("settings", config.saved)


def rows(sql, args=()):
    with connect() as c:
        return c.execute(sql, args).fetchall()


def save_errors(server, name, errors, until):
    """Errors and the point up to which we have read are saved together, so nothing is counted twice or lost."""
    with connect() as c:
        for e in errors:
            old = c.execute("SELECT id, last_seen, verdict, status, resolved_at, times FROM problems WHERE server=? AND name=? AND pattern=?",
                            (server, name, e["pattern"])).fetchone()
            if old:
                pid = old["id"]
                c.execute("UPDATE problems SET total=total+?, line=?, next=?, first_seen=min(first_seen,?), last_seen=max(last_seen,?), "
                          "last_at=max(coalesce(last_at,''),?) WHERE id=?", (e["count"], e["line"], e["next"], e["day"], e["day"], e["last"], pid))
                gap = c.execute("SELECT julianday(?)-julianday(?)", (e["day"], old["last_seen"])).fetchone()[0]
                resolved = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(old["resolved_at"] or 0))
                if old["status"] == "resolved" and e["last"] > resolved:  # back after it was resolved: judge and report again
                    c.execute("UPDATE problems SET status='open', verdict=NULL, attempts=-1, alerted_at=NULL, same_as=NULL, closed=NULL, "
                              "since=? WHERE id=?", (e.get("at") or e["last"], pid))
                elif old["verdict"] and gap > 14:  # back after a long silence: look again
                    c.execute("UPDATE problems SET verdict=NULL, attempts=0 WHERE id=?", (pid,))
            else:
                pid = c.execute("INSERT INTO problems(server,name,pattern,line,next,first_seen,last_seen,total,last_at,since) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                (server, name, e["pattern"], e["line"], e["next"], e["day"], e["day"], e["count"], e["last"],
                                 e.get("at") or e["last"])).lastrowid
            times = sorted((json.loads(old["times"] or "[]") if old else []) + e.get("times", [e["last"]]))[-text.KEEP_TIMES:]
            c.execute("UPDATE problems SET times=?, line_at=? WHERE id=?", (json.dumps(times), e.get("at"), pid))
            c.execute("INSERT INTO counts VALUES(?,?,?) ON CONFLICT DO UPDATE SET count=count+excluded.count", (pid, e["day"], e["count"]))
        _put(c, f"read:{server}/{name}", until)


def save_notification(kind, title, body, result):
    with connect() as c:
        c.execute("INSERT INTO notifications(time,kind,title,body,result) VALUES(?,?,?,?,?)", (int(time.time()), kind, title, body, result))


def set_status(pid, action):
    """Resolve, ignore or reopen a problem together with everything that has the same cause. Returns False if it does not exist."""
    with connect() as c:
        if not c.execute("SELECT 1 FROM problems WHERE id=?", (pid,)).fetchone():
            return False
        if action == "judge":  # attempts=-1 means: judge this, even if it happened only once
            c.execute("UPDATE problems SET status='open', verdict=NULL, same_as=NULL, attempts=-1, since=NULL, closed=NULL WHERE id=?", (pid,))
            c.execute("UPDATE problems SET verdict=NULL, same_as=NULL, attempts=-1, since=NULL WHERE same_as=?", (pid,))
        else:
            status = {"resolve": "resolved", "ignore": "ignored", "reopen": "open"}[action]
            c.execute("UPDATE problems SET status=?, resolved_at=?, since=NULL, closed=NULL WHERE id=? OR same_as=?",
                      (status, int(time.time()) if status == "resolved" else None, pid, pid))
        return True


def cleanup():
    limit = time.time() - config.KEEP_DAYS * 86400
    day = time.strftime("%Y-%m-%d", time.gmtime(limit))
    with connect() as c:
        quiet = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 14 * 86400))
        c.execute("UPDATE problems SET status='resolved', resolved_at=? WHERE status='open' AND last_seen < ?", (int(time.time()), quiet))
        c.execute("DELETE FROM problems WHERE last_seen < ?", (day,))
        c.execute("DELETE FROM counts WHERE day < ?", (day,))
        c.execute("DELETE FROM notifications WHERE time < ?", (limit,))
        c.execute("DELETE FROM calls WHERE time < ?", (limit,))
        c.execute("DELETE FROM state WHERE key LIKE 'read:%' AND CAST(value AS INTEGER) < ?", (limit,))
