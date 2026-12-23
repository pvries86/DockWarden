"""python -m dockwarden                                           the service
   python -m dockwarden collect|review|backups|nightly|weekly     run one part once
   python -m dockwarden healthy                                   check for Docker"""
import datetime as dt, http.server, sys, threading, time, urllib.request
from . import backups, claude, collect, config, crash, db, nightly, notify, review, web, weekly

JOBS = {"collect": collect.run, "review": review.run, "backups": backups.run, "nightly": nightly.run, "weekly": weekly.run}
FAILED = {"nightly": "Nightly check failed", "weekly": "Weekly report failed"}


def every(job):
    """Seconds between two runs, or None for a job with a fixed time."""
    return {"collect": config.COLLECT_MINUTES * 60, "review": config.REVIEW_MINUTES * 60, "backups": 3 * 3600}.get(job)


def last_moment(job, now):
    """The last scheduled time before 'now', so a missed run is made up for after a restart."""
    h, m = map(int, (config.NIGHTLY_AT if job == "nightly" else config.WEEKLY_AT).split(":"))
    t = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if job == "weekly":
        t -= dt.timedelta(days=(now.isoweekday() - int(config.WEEKLY_DAY)) % 7)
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
    return now - last >= every(job) if every(job) else last < last_moment(job, dt.datetime.fromtimestamp(now)).timestamp()


def scheduler():
    if db.get("started:weekly") is None:
        db.put("started:weekly", time.time())  # collect data first, so no report right away
    while True:
        try:
            collected = False
            for job in ("nightly", "collect", "review", "backups", "weekly"):
                if is_due(job, time.time()) or job == "review" and collected and review.urgent():
                    db.put(f"started:{job}", time.time())
                    done = run(job)
                    collected = collected or job == "collect" and done
            db.put("scheduler", time.time())
        except Exception as e:
            print("scheduler error:", type(e).__name__, e, flush=True)
        time.sleep(20)


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "healthy":
        urllib.request.urlopen(f"http://127.0.0.1:{config.PORT}/healthy", timeout=5).read()
        return
    if command and command not in JOBS:
        sys.exit(__doc__)
    db.init()
    config.check()
    if command:
        sys.exit(0 if run(command) else 1)
    print(f"dockwarden started, servers: {', '.join(config.SERVERS)}{', shadow mode' if config.SHADOW else ''}", flush=True)
    crash.start()
    threading.Thread(target=claude.keep_installed, daemon=True).start()
    threading.Thread(target=scheduler, daemon=True).start()
    http.server.ThreadingHTTPServer(("", config.PORT), web.Web).serve_forever()


if __name__ == "__main__":
    main()
