"""Checks the backups of Kopia with fixed rules: late, never made, files that failed, or suddenly much smaller.
Asks the Kopia container itself, so no password or extra access is needed. Does not use Claude."""
import datetime as dt, json, statistics, time
from . import config, db, docker_api, notify

DAY = 86400
KOPIA = ["timeout", "100", "kopia"]
HISTORY = 10


def schedule(policies, source):
    """The schedule that applies to a source; a more specific policy wins, just like in Kopia."""
    host, user, path = source
    fits = []
    for p in policies:
        t = p.get("target") or {}
        h, u, d = t.get("host") or "", t.get("userName") or "", t.get("path") or ""
        if h in ("", host) and u in ("", user) and (d in ("", path) or path.startswith(d.rstrip("/") + "/")):
            fits.append(((bool(h), bool(u), len(d)), p.get("scheduling") or {}))
    out = {}
    for _, s in sorted(fits, key=lambda f: f[0]):
        out |= {k: v for k, v in s.items() if v}
    return out


def interval(plan, times):
    """The number of seconds between two backups according to the schedule, or None without one."""
    if plan.get("manual"):
        return None
    options = [plan["intervalSeconds"]] if plan.get("intervalSeconds") else []
    if plan.get("timeOfDay"):
        options.append(DAY)
    if plan.get("cron"):  # derived from the past instead of understanding cron
        gaps = [b - a for a, b in zip(times, times[1:])]
        options.append(statistics.median(gaps) if gaps else 7 * DAY)
    return int(min(options)) if options else None


def _unix(t):
    return int(dt.datetime.fromisoformat(t[:19]).replace(tzinfo=dt.timezone.utc).timestamp())


def parse(snapshots, policies):
    found = {}
    for s in snapshots:
        key = tuple(s["source"].get(k) or "" for k in ("host", "userName", "path"))
        if not s.get("incomplete"):
            found.setdefault(key, []).append(s)
    for p in policies:  # scheduled, but never made
        t, plan = p.get("target") or {}, p.get("scheduling") or {}
        if t.get("path") and any(plan.get(k) for k in ("intervalSeconds", "timeOfDay", "cron")):
            found.setdefault((t.get("host") or "", t.get("userName") or "", t["path"]), [])
    out = []
    for key, list_ in sorted(found.items(), key=lambda f: f[0][::-1]):
        list_.sort(key=lambda s: s["startTime"])
        sums = [(s.get("rootEntry") or {}).get("summ") or {} for s in list_]
        row = {"id": "@".join(filter(None, (key[1], key[0]))) + ":" + key[2], "path": key[2], "last": None,
               "every": interval(schedule(policies, key), [_unix(s["startTime"]) for s in list_])}
        if list_:
            row |= {"last": _unix(list_[-1]["startTime"]), "files": sums[-1].get("files") or 0, "size": sums[-1].get("size") or 0,
                    "failed": max((list_[-1].get("stats") or {}).get("errorCount") or 0, sums[-1].get("numFailed") or 0)}
            if sums[:-1]:
                row |= {"usual_files": int(statistics.median(s.get("files") or 0 for s in sums[:-1])),
                        "usual_size": int(statistics.median(s.get("size") or 0 for s in sums[:-1]))}
        out.append(row)
    return out


def hours(seconds):
    n, unit = (round(seconds / DAY), "day") if seconds >= 2 * DAY else (max(1, round(seconds / 3600)), "hour")
    return f"{n} {unit}{'' if n == 1 else 's'}"


def faults(row, now):
    """What is wrong with a source: {kind: explanation}."""
    out = {}
    if row["last"] is None:
        return {"never": "Scheduled, but there is no backup yet."}
    if row["every"] and now - row["last"] > row["every"] + config.BACKUP_GRACE * 3600:
        out["late"] = f"The last backup is {hours(now - row['last'])} old, while it should run every {hours(row['every'])}."
    if row["failed"]:
        out["failed"] = f"{row['failed']} file{'' if row['failed'] == 1 else 's'} or folders could not be backed up."
    # an empty mount or a deleted folder still gives a "successful" backup
    for k, least, text in (("files", 10, lambda n: f"{n:,} files"), ("size", 10**9, lambda n: f"{n / 10**9:.1f} GB")):
        usual = row.get("usual_" + k, 0)
        if usual >= least and row[k] < usual / 2:
            out["smaller"] = f"Much smaller than usual: {text(row[k])} instead of about {text(usual)}. Check whether the folder is still complete."
            break
    return out


def overview(now=None):
    """[(server/container, problem with reading or None, [(source, faults)])]"""
    now, out = now or time.time(), []
    for key, box in sorted(db.get("backups", {}).items()):
        unread = None
        if now - (box["read"] or box["found"]) > DAY:
            unread = f"The backups could not be checked for {hours(now - (box['read'] or box['found']))}: {box['error']}."
        out.append((key, unread, [(r, faults(r, now)) for r in box["sources"]]))
    return out


def count_faults():
    return sum(bool(unread) + sum(bool(f) for _, f in sources) for _, unread, sources in overview())


def refresh(now):
    boxes = db.get("backups", {})
    for server in config.SERVERS:
        known = {k.partition("/")[2] for k in boxes if k.startswith(server + "/")}
        try:
            present = docker_api.listing(server)
        except Exception as e:
            for name in known:
                boxes[f"{server}/{name}"]["error"] = f"{server} cannot be reached ({type(e).__name__})"
            continue
        found = {name: (cid, state) for cid, name, image, state in present
                 if name in known or name == "kopia" or image.split("@")[0].split("/")[-1].split(":")[0] == "kopia"}
        for name in known - set(found):
            box = boxes[f"{server}/{name}"]
            box["error"] = f"the container {name} does not exist any more"
            if now - (box["read"] or box["found"]) > 14 * DAY:  # removed on purpose, it seems
                del boxes[f"{server}/{name}"]
        for name, (cid, state) in found.items():
            box = boxes.setdefault(f"{server}/{name}", {"read": None, "found": now, "error": "", "sources": []})
            if state != "running":
                box["error"] = f"the container {name} is not running"
                continue
            try:
                snapshots, policies = (json.loads(docker_api.run(server, cid, KOPIA + c, timeout=120) or "null") or [] for c in
                                       (["snapshot", "list", "--all", "--json", "-n", str(HISTORY)], ["policy", "list", "--json"]))
                box |= {"sources": parse(snapshots, policies), "read": now, "error": ""}
            except Exception as e:
                box["error"] = f"Kopia gave no usable answer ({type(e).__name__})"
                print(f"backups: {server}/{name}: {type(e).__name__} {str(e)[:200]}", flush=True)
    db.put("backups", boxes)
    return boxes


def run():
    now = int(time.time())
    boxes = refresh(now)
    current = {}
    for key, unread, sources in overview(now):
        if unread:
            current[key] = f"{key}: {unread}"
        for row, wrong in sources:
            for kind, explanation in wrong.items():
                current[f"{key} {row['id']} {kind}"] = f"{row['path']}: {explanation}"
    print(f"backups: {sum(len(b['sources']) for b in boxes.values())} folders in {len(boxes)} Kopia containers, {len(current)} faults"
          + "".join(f", {k}: {b['error']}" for k, b in boxes.items() if b["error"]), flush=True)
    alerted = db.get("backup_alerts", {})
    new = [k for k in current if now - alerted.get(k, 0) > 7 * DAY]
    solved = [k for k in alerted if k not in current]
    if new:
        notify.send("backups", "Backup needs attention", "\n".join(current[k] for k in new), priority=4, tags=["floppy_disk"],
                    deliver_at=notify.morning())
        db.put("backup_alerts", alerted := {**alerted, **{k: now for k in new}})
    if solved:
        if not current:
            notify.send("backups", "Backups are fine again", "All backups are up to date.", priority=2, tags=["white_check_mark"],
                        deliver_at=notify.morning())
        db.put("backup_alerts", {k: t for k, t in alerted.items() if k in current})
