"""Counts new error lines of all containers. Runs every few minutes and does not use Claude."""
import calendar, os, time
from . import config, db, docker_api, text

SETTLE = 600  # seconds after the restart of a server in which containers may complain that others are not there yet


def state_of(server, name, c):
    """Docker calls every ended container 'exited'; here one that was stopped on purpose is 'stopped'."""
    st = c["State"]
    if st["Status"] != "exited" or st.get("OOMKilled"):
        return st["Status"]
    cid, meant = db.get(f"stop:{server}/{name}", ["", False])
    if cid != c["Id"][:12]:  # it stopped while we were not looking
        meant = str(st.get("ExitCode")) in config.IGNORE_EXIT_CODES.split(",")
    return "stopped" if meant else "exited"


def switched_off():
    """Tells whether a container was stopped on purpose or removed; its problems then do not matter for now."""
    known = db.get("containers", {})
    return lambda server, name: server in known and known[server].get(name, ["", 0, "stopped"])[2] == "stopped"


def read_container(server, cid, now):
    c = docker_api.inspect(server, cid)
    name = c["Name"].lstrip("/")
    since = max(db.get(f"read:{server}/{name}", 0), now - 7 * 86400)
    lines, errors = text.group(docker_api.log_lines(server, cid, c["Config"].get("Tty"), since=since, until=now),
                               text.secrets_from(c["Config"].get("Env")))
    db.save_errors(server, name, errors, now)
    return name, c["Id"][:12], c.get("RestartCount", 0), state_of(server, name, c), lines, sum(e["count"] for e in errors), c["State"]["StartedAt"][:19]


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t))


def notice_restart(server, started, now):
    """If every running container started after the last time we looked, the whole server was restarted. From just before that until
    SETTLE after it, new errors of all servers wait: they often only say that something else was away."""
    if len(started) < 3:  # too few to tell, or still starting
        return
    before, first = db.get(f"up:{server}"), calendar.timegm(time.strptime(min(started), "%Y-%m-%dT%H:%M:%S"))
    db.put(f"up:{server}", now)
    if not before or first <= before:
        return
    old, w = db.get("restart"), {"servers": [server], "from": iso(max(before, first - 3600)), "until": iso(first + SETTLE), "done": False}
    if old and not old["done"]:
        w.update(servers=sorted({server, *old["servers"]}), **{"from": min(old["from"], w["from"]), "until": max(old["until"], w["until"])})
    db.put("restart", w)
    print(f"collect: {server} was restarted, new errors wait until {w['until']} UTC", flush=True)


def waiting():
    """Tells whether a problem is new since a restart that is not over yet."""
    w = db.get("restart")
    return lambda p: bool(w and not w["done"] and (p["since"] or "") >= w["from"])


def settle(now):
    """After a restart: resolve what only happened then. A container that is not back keeps its problems. Repeated for an hour, for a server
    that could not be read at first."""
    w = db.get("restart")
    if not w or iso(now) < w["until"] or iso(now - 3600) > w["until"]:
        return
    known, n = db.get("containers", {}), 0
    with db.connect() as c:
        for p in c.execute("SELECT id, server, name FROM problems WHERE status='open' AND since >= ? AND last_at <= ?", (w["from"], w["until"])).fetchall():
            if known.get(p["server"], {}).get(p["name"], ["", 0, "running"])[2] in ("running", "stopped"):
                c.execute("UPDATE problems SET status='resolved', resolved_at=?, closed=? WHERE id=?", (int(now), ", ".join(w["servers"]), p["id"]))
                n += 1
    db.put("restart", {**w, "done": True})
    if n:
        print(f"collect: {n} only seen during the restart of {', '.join(w['servers'])}, resolved", flush=True)


def run():
    """Returns (restarts per server, issues). A server that cannot be reached is missing from the first."""
    now, restarts, issues, n, lines, errors = int(time.time()), {}, [], 0, 0, 0
    for server in config.SERVERS:
        try:
            ids = docker_api.containers(server)
        except Exception as e:
            issues.append(f"{server}: Docker not reachable ({type(e).__name__})")
            continue
        found, seen_now, started = {}, {}, []
        for cid in ids:
            try:
                name, short, count, state, seen, bad, start = read_container(server, cid, now)
            except Exception as e:
                if getattr(e, "status", 0) != 404:  # 404: just removed
                    issues.append(f"{server}/{cid[:12]}: log not read ({type(e).__name__})")
                continue
            found[name], seen_now[name] = [short, count], [short, count, state]
            started += [start] * (state == "running")
            n, lines, errors = n + 1, lines + seen, errors + bad
        restarts[server] = found
        db.put("containers", {**db.get("containers", {}), server: seen_now})
        notice_restart(server, started, now)
    settle(now)
    db.put("collected", now)
    # this container reads its own log too, so a normal line must not look like an error
    print(f"collect: {n} containers, {lines} log lines, {errors} to look at, {time.time() - now:.0f} s, issues {issues}", flush=True)
    return restarts, issues


def ignore_rules():
    try:
        with open(os.path.join(config.DATA_DIR, "ignore.txt"), encoding="utf-8", errors="replace") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def save_ignore_rules(rules):
    path = os.path.join(config.DATA_DIR, "ignore.txt")
    with open(path + ".new", "w", encoding="utf-8") as f:
        f.write(rules)
    os.replace(path + ".new", path)


def ignored():
    """ignore.txt: one 'container: part of the error line' per line."""
    lines = [r.strip() for r in ignore_rules().splitlines() if r.strip() and not r.startswith("#")]
    rules = [(n.strip().lower(), t.strip().lower()) for n, _, t in (r.partition(":") for r in lines) if t.strip()]
    return lambda name, line: any(name.lower() == n and t in line.lower() for n, t in rules)
