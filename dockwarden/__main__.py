"""python -m dockwarden                                   the service
   python -m dockwarden collect|review|nightly|weekly     run one part once
   python -m dockwarden healthy                           check for Docker"""
import datetime as dt, http.server, json, sys, threading, time, urllib.request
from . import collect, config, crash, db, nightly, notify, review, weekly

JOBS = {"collect": collect.run, "review": review.run, "nightly": nightly.run, "weekly": weekly.run}
FAILED = {"nightly": "Nightly check failed", "weekly": "Weekly report failed"}
EVERY = {"collect": config.COLLECT_MINUTES * 60, "review": config.REVIEW_MINUTES * 60}


def last_moment(job, now):
    """The last scheduled time before 'now', so a missed run is made up for after a restart."""
    h, m = map(int, (config.NIGHTLY_AT if job == "nightly" else config.WEEKLY_AT).split(":"))
    t = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if job == "weekly":
        t -= dt.timedelta(days=(now.isoweekday() - config.WEEKLY_DAY) % 7)
        return t if t <= now else t - dt.timedelta(days=7)
    return t if t <= now else t - dt.timedelta(days=1)


def run(job):
    try:
        JOBS[job]()
        return True
    except Exception as e:
        print(f"{job} failed: {type(e).__name__} {e}", flush=True)
        if job in FAILED:
            try:
                notify.send(job, FAILED[job], f"{type(e).__name__}. See the log of dockwarden.", tags=["grey_question"], deliver_at=notify.morning())
            except Exception as e2:
                print("notification not sent:", type(e2).__name__, flush=True)
        return False


def is_due(job, now):
    last = db.get(f"started:{job}", 0)
    return now - last >= EVERY[job] if job in EVERY else last < last_moment(job, dt.datetime.fromtimestamp(now)).timestamp()


def scheduler():
    if db.get("started:weekly") is None:
        db.put("started:weekly", time.time())  # collect data first, so no report right away
    while True:
        try:
            for job in ("nightly", "collect", "review", "weekly"):
                if is_due(job, time.time()):
                    db.put(f"started:{job}", time.time())
                    run(job)
            db.put("scheduler", time.time())
        except Exception as e:
            print("scheduler error:", type(e).__name__, e, flush=True)
        time.sleep(20)


def status():
    now = time.time()
    calls = db.rows("SELECT count(*) n, coalesce(sum(input),0) i, coalesce(sum(output),0) o FROM calls WHERE time > ?", (now - 86400,))[0]
    d = {"servers": {s: crash.connected.get(s, False) for s in config.SERVERS},
         "nightly": now - db.get("nightly_ok", 0) < 36 * 3600, "scheduler": now - db.get("scheduler", 0) < 1800,
         "claude_24h": {"calls": calls["n"], "limit": config.MAX_CALLS_PER_DAY, "input_tokens": calls["i"], "output_tokens": calls["o"]}}
    return all(d["servers"].values()) and d["nightly"] and d["scheduler"], d


class Web(http.server.BaseHTTPRequestHandler):
    """/healthy: this process runs (Docker). /status: everything works, servers included (for a monitor such as Uptime Kuma)."""
    def do_GET(self):
        if self.path == "/healthy":
            code, d = 200, {"ok": True}
        elif self.path == "/status":
            ok, d = status()
            code = 200 if ok else 503
        else:
            code, d = 404, {"error": "not found"}
        b = json.dumps(d).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "healthy":
        urllib.request.urlopen(f"http://127.0.0.1:{config.PORT}/healthy", timeout=5).read()
        return
    if command and command not in JOBS:
        sys.exit(__doc__)
    db.init()
    if command:
        sys.exit(0 if run(command) else 1)
    print(f"dockwarden started, servers: {', '.join(config.SERVERS)}{', shadow mode' if config.SHADOW else ''}", flush=True)
    crash.start()
    threading.Thread(target=scheduler, daemon=True).start()
    http.server.ThreadingHTTPServer(("", config.PORT), Web).serve_forever()


if __name__ == "__main__":
    main()
