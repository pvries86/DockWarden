"""Nightly check with fixed rules: full disks and restarts. Does not use Claude."""
import time
from . import collect, config, db, docker_api, notify


def new_restarts(old, cid, count):
    """old = [container id, count] or None. After an update Docker counts from 0 again."""
    return count - (old[1] if old and old[0] == cid else 0)


def disk_alert(last, percent, now):
    return percent >= config.DISK_LIMIT and (not last or percent >= last[0] + 3 or now - last[1] > 7 * 86400)


def run():
    now, points, disks = int(time.time()), [], {}
    known, alerted = db.get("restarts", {}), db.get("disk_alerted", {})
    restarts, issues = collect.run()
    for server, found in restarts.items():
        if server in known:  # the first time only record the starting point
            for name, (cid, count) in found.items():
                extra = new_restarts(known[server].get(name), cid, count)
                if extra >= config.RESTART_LIMIT:
                    points.append(f"{name} ({server}) restarted {extra} times since the last check.")
        try:
            percent = disks[server] = docker_api.disk_percent(server)
        except Exception as e:
            issues.append(f"{server}: disk space not read ({type(e).__name__})")
            continue
        if percent < config.DISK_LIMIT:
            alerted.pop(server, None)
        elif disk_alert(alerted.get(server), percent, now):
            points.append(f"The disk of {server} is {percent}% full.")
            alerted[server] = [percent, now]
    print(f"nightly: disks {disks}, issues {issues}, points {points}", flush=True)
    db.put("restarts", {**known, **restarts})
    db.put("disk_alerted", alerted)
    db.put("disks", disks)
    db.put("nightly_ok", now)
    db.cleanup()
    if points:
        notify.send("nightly", "Homelab: check needed", "\n".join(points), priority=4, tags=["warning"], deliver_at=notify.morning())
    if issues:
        notify.send("nightly", "Nightly check incomplete", "\n".join(issues[:10]), tags=["grey_question"], deliver_at=notify.morning())
