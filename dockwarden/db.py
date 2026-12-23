import contextlib, json, os, sqlite3, time
from . import config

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


def get(key, default=None):
    with connect() as c:
        r = c.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return json.loads(r[0]) if r else default


def _put(c, key, value):
    c.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (key, json.dumps(value)))


def put(key, value):
    with connect() as c:
        _put(c, key, value)


def rows(sql, args=()):
    with connect() as c:
        return c.execute(sql, args).fetchall()


def save_errors(server, name, errors, until):
    """Errors and the point up to which we have read are saved together, so nothing is counted twice or lost."""
    with connect() as c:
        for e in errors:
            old = c.execute("SELECT id, last_seen, verdict FROM problems WHERE server=? AND name=? AND pattern=?",
                            (server, name, e["pattern"])).fetchone()
            if old:
                pid = old["id"]
                c.execute("UPDATE problems SET total=total+?, line=?, next=?, first_seen=min(first_seen,?), last_seen=max(last_seen,?) "
                          "WHERE id=?", (e["count"], e["line"], e["next"], e["day"], e["day"], pid))
                gap = c.execute("SELECT julianday(?)-julianday(?)", (e["day"], old["last_seen"])).fetchone()[0]
                if old["verdict"] and gap > 14:  # back after a long silence: look again
                    c.execute("UPDATE problems SET verdict=NULL, attempts=0 WHERE id=?", (pid,))
            else:
                pid = c.execute("INSERT INTO problems(server,name,pattern,line,next,first_seen,last_seen,total) VALUES(?,?,?,?,?,?,?,?)",
                                (server, name, e["pattern"], e["line"], e["next"], e["day"], e["day"], e["count"])).lastrowid
            c.execute("INSERT INTO counts VALUES(?,?,?) ON CONFLICT DO UPDATE SET count=count+excluded.count", (pid, e["day"], e["count"]))
        _put(c, f"read:{server}/{name}", until)


def save_notification(kind, title, body, result):
    with connect() as c:
        c.execute("INSERT INTO notifications(time,kind,title,body,result) VALUES(?,?,?,?,?)", (int(time.time()), kind, title, body, result))


def cleanup():
    limit = time.time() - config.KEEP_DAYS * 86400
    day = time.strftime("%Y-%m-%d", time.gmtime(limit))
    with connect() as c:
        c.execute("DELETE FROM problems WHERE last_seen < ?", (day,))
        c.execute("DELETE FROM counts WHERE day < ?", (day,))
        c.execute("DELETE FROM notifications WHERE time < ?", (limit,))
        c.execute("DELETE FROM calls WHERE time < ?", (limit,))
        c.execute("DELETE FROM state WHERE key LIKE 'read:%' AND CAST(value AS INTEGER) < ?", (limit,))
