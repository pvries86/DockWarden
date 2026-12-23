"""Counts new error lines of all containers. Runs every few minutes and does not use Claude."""
import os, time
from . import config, db, docker_api, text


def read_container(server, cid, now):
    c = docker_api.inspect(server, cid)
    name = c["Name"].lstrip("/")
    since = max(db.get(f"read:{server}/{name}", 0), now - 7 * 86400)
    lines, errors = text.group(docker_api.log_lines(server, cid, c["Config"].get("Tty"), since=since, until=now),
                               text.secrets_from(c["Config"].get("Env")))
    db.save_errors(server, name, errors, now)
    return name, c["Id"][:12], c.get("RestartCount", 0), c["State"]["Status"], lines, sum(e["count"] for e in errors)


def run():
    """Returns (restarts per server, issues). A server that cannot be reached is missing from the first."""
    now, restarts, issues, n, lines, errors = int(time.time()), {}, [], 0, 0, 0
    for server in config.SERVERS:
        try:
            ids = docker_api.containers(server)
        except Exception as e:
            issues.append(f"{server}: Docker not reachable ({type(e).__name__})")
            continue
        found, seen_now = {}, {}
        for cid in ids:
            try:
                name, short, count, state, seen, bad = read_container(server, cid, now)
            except Exception as e:
                if getattr(e, "status", 0) != 404:  # 404: just removed
                    issues.append(f"{server}/{cid[:12]}: log not read ({type(e).__name__})")
                continue
            found[name], seen_now[name] = [short, count], [short, count, state]
            n, lines, errors = n + 1, lines + seen, errors + bad
        restarts[server] = found
        db.put("containers", {**db.get("containers", {}), server: seen_now})
    db.put("collected", now)
    print(f"collect: {n} containers, {lines} log lines, {errors} error lines, {time.time() - now:.0f} s, issues {issues}", flush=True)
    return restarts, issues


def ignored():
    """ignore.txt: one 'container: part of the error line' per line."""
    try:
        with open(os.path.join(config.DATA_DIR, "ignore.txt")) as f:
            lines = [r.strip() for r in f if r.strip() and not r.startswith("#")]
    except FileNotFoundError:
        lines = []
    rules = [(n.strip().lower(), t.strip().lower()) for n, _, t in (r.partition(":") for r in lines) if t.strip()]
    return lambda name, line: any(name.lower() == n and t in line.lower() for n, t in rules)
