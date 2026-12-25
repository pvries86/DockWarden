"""The web interface: plain HTML; only the dock, the problem page and the settings page have a little JavaScript. There is no login, so put it behind a proxy that has one."""
import datetime as dt, http.server, json, os, re, threading, time, urllib.parse
from html import escape as h
from . import backups, claude, collect, config, crash, db, notify, text

VIEWS = {"action": "Needs action", "watch": "Keep an eye on", "unjudged": "Not judged", "harmless": "Harmless",
         "off": "Container is stopped", "ignored": "Ignored", "resolved": "Resolved"}
EMPTY = {"action": "Nothing needs your attention.", "watch": "Nothing to keep an eye on.", "unjudged": "Everything has been judged.",
         "harmless": "No harmless errors.", "off": "No problems of stopped containers.", "ignored": "You have not ignored anything.", "resolved": "Nothing resolved yet."}
DONE = {"resolve": "Resolved. If it happens again, it is judged and reported again.", "ignore": "Ignored. You will not hear about this again.",
        "reopen": "Reopened.", "judge": "Claude judges this again within a minute, if the daily limit allows it.",
        "review": "New errors are judged within a minute, if the daily limit allows it.", "backups": "The backups are checked within a minute.",
        "settings": "Settings saved. They apply from now on.", "rules": "Rules saved.",
        "test": "Test sent. It should arrive on your phone within a few seconds.",
        "test-failed": "The test could not be sent. Check the address, topic and access token of ntfy.",
        "claude": "Claude answered, so the token works."}
ICONS = {"action": '<path d="M8 1.5 15 14H1z"/><path class="k" d="M8 6v4M8 11.6v.4"/>', "watch": '<circle cx="8" cy="8" r="6.5"/><path class="k" d="M8 4.5V8l2.5 1.5"/>'}
STYLE = open(os.path.join(os.path.dirname(__file__), "style.css"), encoding="utf-8").read()
SCRIPT = open(os.path.join(os.path.dirname(__file__), "settings.js"), encoding="utf-8").read()
KEYS = open(os.path.join(os.path.dirname(__file__), "problem.js"), encoding="utf-8").read()
YARD = open(os.path.join(os.path.dirname(__file__), "yard.js"), encoding="utf-8").read()
AREAS = {"attention": "Needs attention", "running": "Running", "off": "Not running"}
_saving = threading.Lock()


def status():
    now = time.time()
    calls = db.rows("SELECT count(*) n, coalesce(sum(input),0) i, coalesce(sum(output),0) o FROM calls WHERE time > ?", (now - 86400,))[0]
    last = db.rows("SELECT time, result FROM notifications ORDER BY id DESC LIMIT 1")
    tries = db.rows("SELECT ok FROM calls ORDER BY id DESC LIMIT 3")
    d = {"servers": {s: crash.connected.get(s, False) for s in config.SERVERS},
         "nightly": now - db.get("nightly_ok", 0) < 36 * 3600, "scheduler": now - db.get("scheduler", 0) < 1800,
         "logs": now - db.get("collected", 0) < 1800 + 60 * int(config.COLLECT_MINUTES),
         "ntfy": not (last and last[0]["result"].startswith("failed") and now - last[0]["time"] < 86400),
         "claude": len(tries) < 3 or any(r["ok"] for r in tries),
         "claude_24h": {"calls": calls["n"], "limit": config.MAX_CALLS_PER_DAY, "input_tokens": calls["i"], "output_tokens": calls["o"]}}
    return all(d["servers"].values()) and all(d[k] for k in ("nightly", "scheduler", "logs", "ntfy", "claude")), d


# ---------- data

def load():
    """All problems, with errors of the same cause below the problem they belong to."""
    skip, off, counts = collect.ignored(), collect.switched_off(), {}
    for r in db.rows("SELECT * FROM counts"):
        counts.setdefault(r["problem_id"], {})[r["day"]] = r["count"]
    every = {r["id"]: {**dict(r), "days": counts.get(r["id"], {}), "related": []} for r in db.rows("SELECT * FROM problems")}
    top = []
    for p in every.values():
        p["view"] = "ignored" if skip(p["name"], p["line"]) else p["status"] if p["status"] != "open" else \
            "off" if off(p["server"], p["name"]) else \
            p["verdict"] if p["verdict"] in ("action", "watch", "harmless") else "unjudged"
        parent = every.get(p["same_as"])
        if parent and parent["status"] == p["status"]:
            parent["related"].append(p)
        else:
            top.append(p)
    for p in top:
        p["all_days"] = dict(p["days"])
        for r in p["related"]:
            for day, n in r["days"].items():
                p["all_days"][day] = p["all_days"].get(day, 0) + n
        p["seen"] = max([p["last_at"] or p["last_seen"]] + [r["last_at"] or r["last_seen"] for r in p["related"]])
    return top


def grouped(top, box=""):
    """The problems per view, in the order of the list; box limits them to one container ("server/name")."""
    mine = [p for p in top if not box or f"{p['server']}/{p['name']}" == box]
    return {v: sorted((p for p in mine if p["view"] == v), key=lambda p: (p["seen"][:10], sum(p["all_days"].values())), reverse=True) for v in VIEWS}


def find(top, pid):
    return next((p for p in top if p["id"] == pid or any(r["id"] == pid for r in p["related"])), None)


def around(top, p, box=""):
    """The list that p is in, its place in there, and box if p really is of that container."""
    box = box if box == f"{p['server']}/{p['name']}" else ""
    items = grouped(top, box)[p["view"]]
    return items, items.index(p), box


def last_days(days, n):
    today = dt.datetime.now(dt.timezone.utc).date()
    return [(d, days.get(d.isoformat(), 0)) for d in (today - dt.timedelta(days=i) for i in range(n - 1, -1, -1))]


# ---------- pieces of HTML

def stamp(p):
    """The time of the log line that is shown, in front of it as in a log."""
    return f'<time>{clock(p["line_at"], "%-d %b %H:%M:%S")}</time> ' if p["line_at"] else ""


def icon(view):
    return f'<svg class="i {view}" viewBox="0 0 16 16" aria-hidden="true">{ICONS[view]}</svg>'


def num(n):
    return f"{n:,}"


def plural(n, word):
    return f"{num(n)} {word}{'' if n == 1 else 's'}"


def ago(t):
    """t = unix time, or a UTC day or time as text."""
    if isinstance(t, str):
        if len(t) == 10:
            back = (dt.datetime.now(dt.timezone.utc).date() - dt.date.fromisoformat(t)).days
            return "today" if back <= 0 else "yesterday" if back == 1 else f"{back} days ago"
        t = dt.datetime.fromisoformat(t).replace(tzinfo=dt.timezone.utc).timestamp()
    s = max(0, time.time() - t)
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if s >= size:
            return plural(int(s // size), unit) + " ago"
    return "just now"


def when(t):
    return dt.datetime.fromtimestamp(t).strftime("%-d %b %Y, %H:%M")


def clock(t, form="%-d %b, %H:%M"):
    """A UTC time as text, in local time. Of old problems only the day is known."""
    if len(t) == 10:
        return f"{dt.date.fromisoformat(t):%-d %b}"
    return dt.datetime.fromisoformat(t).replace(tzinfo=dt.timezone.utc).astimezone().strftime(form)


def spark(days):
    data = last_days(days, 14)
    top = max(n for _, n in data) or 1
    bars = "".join(f'<rect x="{i * 6}" y="{24 - max(2, round(24 * n / top))}" width="4" height="{max(2, round(24 * n / top))}" rx="1"/>'
                   for i, (_, n) in enumerate(data) if n)
    label = f"Last 14 days, at most {num(top)} on one day" if bars else "Not seen in the last 14 days"
    return f'<svg class="spark" viewBox="0 0 82 24" role="img" aria-label="{label}"><title>{label}</title><path d="M0 24H82"/>{bars}</svg>'


def nice(n):
    """A round axis maximum."""
    step = 10 ** (len(str(n)) - 1)
    return next(m * step // 2 for m in range(2, 21) if m * step // 2 >= n and (m * step) % 2 == 0)


def chart(days):
    data = last_days(days, 30)
    top = nice(max(max(n for _, n in data), 1))
    bars = "".join(f'<div class="slot" data-tip="{d:%-d %b}: {num(n)}"><i style="height:{100 * n / top:.1f}%"></i></div>' for d, n in data)
    table = "".join(f"<tr><td>{d:%-d %b %Y}<td class=n>{num(n)}" for d, n in reversed(data) if n)
    return f"""<div class="chart" role="img" aria-label="Errors per day over the last 30 days, axis up to {num(top)}">
<div class="axis"><span>{num(top)}</span><span>0</span></div><div class="plot">{bars}</div>
<div class="dates"><span>{data[0][0]:%-d %b}</span><span>{data[15][0]:%-d %b}</span><span>Today</span></div></div>
<details><summary>Show as table</summary><table class="small"><tr><th>Day (UTC)<th class=n>Errors{table}</table></details>"""


def dozzle(server, name):
    c = db.get("containers", {}).get(server, {}).get(name)
    return f"{config.DOZZLE_URL}/container/{c[0]}" if c and config.DOZZLE_URL else None


def link_to(pid, box="", **kw):
    query = urllib.parse.urlencode({k: v for k, v in {"container": box, **kw}.items() if v})
    return f"/problem/{pid}" + (f"?{query}" if query else "")


def button(pid, action, label, cls="", box=""):
    return f'<form method="post" action="{h(link_to(pid, box))}"><button name="do" value="{action}" class="{cls}">{label}</button></form>'


def url(**kw):
    return "/?" + urllib.parse.urlencode({k: v for k, v in kw.items() if v})


def undo(top, q):
    """After resolve or ignore you are on another page: say which problem it was, with a way back."""
    p = find(top, int(q["was"])) if re.fullmatch(r"\d{1,12}", q.get("was", "")) else None
    if not p or p["status"] != {"resolve": "resolved", "ignore": "ignored"}.get(q.get("done")):
        return ""
    return f'<span>{h((p["summary"] or p["line"])[:160])}</span>{button(p["id"], "reopen", "Undo", box=q.get("container", ""))}'


def page(title, band, body, tab="", done="", more=""):
    tabs = "".join(f'<a href="{u}"{" aria-current=page" if t == tab else ""}>{t}</a>' for u, t in
                   (("/", "Problems"), ("/containers", "Containers"), ("/backups", "Backups"), ("/notifications", "Notifications"), ("/reports", "Reports"),
                    ("/settings", "Settings")))
    note = f'<div class="done" role="status">{DONE[done]}{more}</div>' if done in DONE else ""
    shadow = '<span class="shadow" title="Notifications are stored here, not sent">Shadow mode</span>' if config.SHADOW else ""
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{h(title)} · DockWarden</title><link rel="stylesheet" href="/style.css"><link rel="icon" href="/icon.svg"></head><body>
<header><div class="in"><div class="top"><a class="brand" href="/"><img src="/icon.svg" alt="" width="28" height="28">DockWarden</a>
{shadow}<button type="button" class="menu" popovertarget="menu" aria-label="Menu"><svg viewBox="0 0 20 16" width="20" height="16" aria-hidden="true"><path d="M0 2h20M0 8h20M0 14h20"/></svg></button>
<nav id="menu" popover aria-label="Main">{tabs}</nav></div>{band}</div></header><main class="in">{note}{body}</main></body></html>"""


# ---------- pages

def yard(top):
    """Every container as a block on the quay, per server and grouped by state. Those with a problem are lit. yard.js adds the crane."""
    worst = {}
    for p in top:
        if p["view"] in ("action", "watch"):
            worst.setdefault((p["server"], p["name"]), {"action": 0, "watch": 0})[p["view"]] += 1
    known, disks, out = db.get("containers", {}), db.get("disks", {}), ""
    for server in config.SERVERS:
        areas = {a: [] for a in AREAS}
        for name, (_, _, state) in sorted(known.get(server, {}).items(), key=lambda c: c[0].lower()):
            w = worst.get((server, name), {"action": 0, "watch": 0})
            view = next((v for v in ("action", "watch") if w[v]), "")
            say = f'{name}: ' + (f'{w[view]} {"to fix" if view == "action" else "to watch"}' if view else state if state != "running" else "nothing to report")
            key = server + "/" + name
            areas["attention" if view else "running" if state == "running" else "off"].append((view != "action", (
                f'<span class="cell"><a class="{view or ("off" if state != "running" else "")}" href="{h(url(container=key))}" data-id="{h(key)}" data-name="{h(name)}" '
                f'aria-label="{h(say)}" data-tip="{h(say)}">{"!" if view == "action" else ""}</a></span>')))
        # one free place among the running ones, so that the crane has room to move
        ground = "".join(f'<div class="area" data-area="{a}"{"" if areas[a] else " hidden"}><small>{t}</small><div class="blocks">'
                         f'{"".join(b for _, b in sorted(areas[a], key=lambda b: b[0]))}{"<span class=cell></span>" if a == "running" else ""}</div></div>' for a, t in AREAS.items())
        full = disks.get(server)
        facts = "Docker cannot be reached" if not crash.connected.get(server) else plural(len(known.get(server, {})), "container") + \
            (f", disk {full}% full" if full is not None else "")
        out += f'<section class="quay"><h2>{h(server)} <small>{facts}</small></h2><div class="ground">{ground}</div></section>'
    return f"""<div class="yard">{out}</div>
<p class="key"><span><i class="action">!</i> Needs action</span><span><i class="watch"></i> Keep an eye on</span><span class="tools" hidden><button type="button">Shuffle</button><button type="button">Pause crane</button></span></p>
<p class="news" role="status" hidden></p><script src="/yard.js" defer></script>"""


def entry(p, box=""):
    week = sum(n for _, n in last_days(p["all_days"], 7))
    more = f'<br>{plural(len(p["related"]), "related error")}' if p["related"] else ""
    to = h(link_to(p["id"], box))
    text = f'<a href="{to}">{h(p["summary"])}</a>' if p["summary"] else f'<a class="log" href="{to}">{h(p["line"][:160])}</a>'
    advice = f'<p>{h(p["advice"])}</p>' if p["advice"] and p["view"] == "action" else ""
    return (f'<li class="{p["view"]}"><div class="name">{h(p["name"])}<small>{h(p["server"])}, {ago(p["seen"])}</small><small>{clock(p["seen"])}</small></div>'
            f'<div class="what">{text}{advice}</div><div class="size">{spark(p["all_days"])}<small><b>{num(week)}</b> in 7 days{more}</small></div></li>')


def problems(q):
    box, view, top = q.get("container", ""), q.get("view"), load()
    groups = grouped(top, box)
    n, w = len(groups["action"]), len(groups["watch"])
    head = f"{plural(n, 'problem')} need{'s' if n == 1 else ''} action" if n else "All quiet on the dock"
    if not n and groups["unjudged"] and not claude.available():
        head = f"{plural(len(groups['unjudged']), 'error')} found, not judged"
    if box:
        head = box.partition("/")[2] or box
    if view in VIEWS:
        shown = [view]
        head = f"{VIEWS[view]}: {head}" if box else VIEWS[view]
    else:
        shown = ["action", "watch"] + ["unjudged"] * (not claude.available()) if not box else [v for v in VIEWS if groups[v]] or ["action"]
    _, d = status()
    t, c = db.get("collected"), d["claude_24h"]
    facts = (f'Logs read {ago(t) if t else "not yet"}. Nightly check {"done" if d["nightly"] else "overdue"}. '
             + (f'Claude used {c["calls"]} of {c["limit"]} calls in 24 hours.' if claude.available() else
                "Claude is not set up, so errors are not judged."))
    if (w := db.get("restart")) and not w["done"]:
        facts += f' {h(" and ".join(w["servers"]))} restarted, so new errors wait until {clock(w["until"], "%H:%M")}.'
    if box:
        facts = f'On {h(box.partition("/")[0])}. <a href="/">Back to all containers</a>'
        if link := dozzle(*box.split("/", 1)) if "/" in box else None:
            facts += f' <a href="{h(link)}" target="_blank" rel="noopener">Open in Dozzle</a>'
    elif view in VIEWS:
        facts = '<a href="/">Back to the dock</a>'
    band = f'<h1>{h(head)}</h1><p class="facts">{facts}</p>' + ("" if box or view in VIEWS else yard(top))
    body = ""
    if (bad := backups.count_faults()) and not box and view not in VIEWS:
        body = f'<p class="warn">{icon("action")} <a href="/backups">{plural(bad, "backup")} need{"s" if bad == 1 else ""} attention</a></p>'
    for v in shown:
        items = groups[v]
        if v == "unjudged" and items:
            extra = '<p class="hint">Errors that happened only once or twice are not judged, unless they look severe.</p>'
            extra += '<form method="post" action="/review"><button>Judge new errors now</button></form>' if not box and claude.available() else ""
        else:
            extra = ""
        rows = "".join(entry(p, box) for p in items[:300])
        title = f'<h2>{VIEWS[v]} <b>{len(items)}</b></h2>' if view not in VIEWS else ""
        body += f'<section class="book">{title}{extra}{f"<ul>{rows}</ul>" if rows else f"""<p class="empty">{EMPTY[v]}</p>"""}</section>'
    if not box:
        rest = "".join(f'<a href="{h(url(view=v))}"{" aria-current=page" if v == view else ""}><b>{len(groups[v])}</b> {t}</a>' for v, t in VIEWS.items() if v not in shown)
        body += f'<nav class="rest" aria-label="Other errors">{rest}</nav>'
    return page(head, band, body, "Problems", q.get("done"), undo(top, q))


def problem(pid, q):
    top = load()
    p = find(top, pid)
    if not p:
        return None
    view = p["view"]
    items, i, box = around(top, p, q.get("container", ""))
    pager = ""
    if len(items) > 1:
        step = lambda j, rel, label: f'<a rel="{rel}" href="{h(link_to(items[j]["id"], box))}">{label}</a>' if 0 <= j < len(items) else f"<span>{label}</span>"
        pager = (f'<nav class="pager" aria-label="{VIEWS[view]}">{step(i - 1, "prev", "Previous")}<b>{i + 1} of {len(items)}</b>'
                 f'{step(i + 1, "next", "Next")}</nav><script src="/problem.js" defer></script>')
    if p["status"] == "open":
        acts = [button(p["id"], "resolve", "Mark as resolved", "main", box=box), button(p["id"], "ignore", "Ignore", box=box), button(p["id"], "judge", "Judge again", box=box)]
    else:
        acts = [button(p["id"], "reopen", "Reopen", "main", box=box)]
    if link := dozzle(p["server"], p["name"]):
        acts.append(f'<a class="button" href="{h(link)}" target="_blank" rel="noopener">Open in Dozzle</a>')
    total = p["total"] + sum(r["total"] for r in p["related"])
    lines = "".join(f'<li><span class="log">{stamp(r)}{h(r["line"])}</span><small>{plural(r["total"], "time")}, last {ago(r["last_at"] or r["last_seen"])}, {clock(r["last_at"] or r["last_seen"])}</small></li>' for r in
                    sorted(p["related"], key=lambda r: -r["total"]))
    judged = f'Judged by Claude {ago(p["judged_at"])}. It can be wrong: check the log line.' if p["judged_at"] and p["verdict"] else "Not judged by Claude yet."
    if p["closed"] and view == "resolved":
        judged = f'Resolved by itself: this only happened while {h(p["closed"])} restarted. If it happens again, it is judged and reported.'
    times = sorted((t for r in [p, *p["related"]] for t in json.loads(r["times"] or "[]")), reverse=True)[:text.KEEP_TIMES]
    latest = "".join(f"<li>{clock(t, '%a %-d %b, %H:%M:%S')}</li>" for t in times)
    latest = latest and f'<section><h2>Latest times</h2><ul class="times">{latest}</ul></section>'
    first = min([p["first_seen"]] + [r["first_seen"] for r in p["related"]])
    band = f"""{pager}<p class="facts"><span class="tag {view}">{VIEWS[view]}</span> <a href="{h(url(container=p["server"] + "/" + p["name"]))}">{h(p["name"])}</a> on {h(p["server"])}</p>
<h1 class="long">{h(p["summary"] or "Error in " + p["name"])}</h1>{f'<p class="advice">{h(p["advice"])}</p>' if p["advice"] else ''}<div class="acts">{"".join(acts)}</div>"""
    body = f"""<p class="hint">{judged}</p>
<section><h2>Log line</h2><pre>{stamp(p)}{h(p["line"])}{chr(10) + h(p["next"]) if p["next"] else ""}</pre></section>
<section><h2>Errors per day</h2><p>{plural(total, "time")} since {dt.date.fromisoformat(first):%-d %b %Y}, last {ago(p["seen"])}, {clock(p["seen"])}</p>{chart(p["all_days"])}</section>
{latest}
{f'<section><h2>Related errors</h2><p>Claude thinks these have the same cause.</p><ul class="plain">{lines}</ul></section>' if lines else ''}"""
    return page(p["summary"] or p["name"], band, body, "Problems", q.get("done"), undo(top, q))


def after(pid, action, box=""):
    """Where to go after a button on the problem page: the next problem if this one is done, the list if it was the last."""
    top = load()
    p = find(top, pid)
    if not p:
        return None
    items, i, box = around(top, p, box)
    if action not in ("resolve", "ignore") or p["status"] != "open":
        return link_to(pid, box, done=action)
    if i + 1 < len(items):
        return link_to(items[i + 1]["id"], box, done=action, was=p["id"])
    return url(container=box, view="" if box or p["view"] in ("action", "watch") else p["view"], done=action, was=p["id"])


def containers(q):
    stats, rows = {}, ""
    for p in load():
        s = stats.setdefault((p["server"], p["name"]), {"action": 0, "watch": 0, "week": 0})
        if p["view"] in s:
            s[p["view"]] += 1
        if p["view"] not in ("off", "ignored", "resolved"):
            s["week"] += sum(n for _, n in last_days(p["all_days"], 7))
    known = db.get("containers", {})
    everything = [(server, name, *c) for server, found in known.items() for name, c in found.items()]
    none = {"action": 0, "watch": 0, "week": 0}
    for server, name, cid, restarts, state in sorted(everything, key=lambda c: (-stats.get(c[:2], none)["action"], -stats.get(c[:2], none)["watch"], c[4] != "running",
                                                                                 -stats.get(c[:2], none)["week"], c[1])):
        s = stats.get((server, name), none)
        view = next((v for v in ("action", "watch") if s[v]), None)
        link = f'<a href="{h(url(container=server + "/" + name))}">{h(name)}</a>'
        what = f'{icon(view)} {" · ".join(t for t in (f"{s["action"]} to fix" if s["action"] else "", f"{s["watch"]} to watch" if s["watch"] else "") if t)}' if view else "–"
        log = dozzle(server, name)
        rows += (f'<tr><td>{link}<small>{h(server)}</small><td>{h(state)}<td>{what}<td class=n>{num(s["week"])}<td class=n>{restarts}'
                 f'<td>{f"""<a href="{h(log)}" target="_blank" rel="noopener" aria-label="Log of {h(name)} in Dozzle">Log</a>""" if log else ""}')
    band = f'<h1>{plural(len(everything), "container")}</h1><p class="facts">On {plural(len(known), "server")}, those with problems first.</p>'
    body = f"""<div class="wide"><table><tr><th>Container<th>State<th>Problems<th class=n>Errors in 7 days<th class=n>Restarts<th>{rows}</table></div>"""
    return page("Containers", band, body, "Containers")


def size(n):
    for unit in ("bytes", "kB", "MB", "GB"):
        if n < 1000:
            break
        n, unit = n / 1000, {"bytes": "kB", "kB": "MB", "MB": "GB", "GB": "TB"}[unit]
    return f"{n:.0f} {unit}" if n >= 10 or unit == "bytes" else f"{n:.1f} {unit}"


def backup_page(q):
    boxes, n, body = backups.overview(), backups.count_faults(), ""
    for key, unread, sources in boxes:
        rows = ""
        for r, wrong in sources:
            state = f'{icon("action")} Needs attention' if wrong else "Up to date" if r["every"] else "Not scheduled"
            why = "".join(f"<p>{h(w)}</p>" for w in wrong.values())
            facts = f'<td>{ago(r["last"])}<small>{when(r["last"])}</small>' if r["last"] else "<td>Never"
            rows += (f'<tr><td class="path">{h(r["path"])}{why}<td>{state}{facts}<td>{"every " + backups.hours(r["every"]) if r["every"] else "–"}'
                     f'<td class=n>{num(r["files"]) if r["last"] else "–"}<td class=n>{size(r["size"]) if r["last"] else "–"}')
        read = db.get("backups")[key]["read"]
        body += f"""<section><h2>{h(key.partition("/")[2])} <small>on {h(key.partition("/")[0])}, checked {ago(read) if read else "not yet"}</small></h2>
{f'<p class="warn">{icon("action")} {h(unread)}</p>' if unread else ""}{f'<div class="wide"><table><tr><th>Folder<th>State<th>Last backup<th>Schedule<th class=n>Files<th class=n>Size{rows}</table></div>' if rows else ""}</section>"""
    if boxes:
        head = f"{plural(n, 'backup')} need{'s' if n == 1 else ''} attention" if n else "Your backups are up to date"
        body += '<p class="hint">This shows that backups are made, not that they can be restored. Try a restore now and then.</p>'
    else:
        head = "No backups found"
        body = '<p class="empty">DockWarden looks for a running Kopia container on your servers and found none.</p>'
    band = f"""<h1>{head}</h1><p class="facts">DockWarden asks Kopia every three hours.</p>
<div class="acts"><form method="post" action="/backups"><button>Check now</button></form></div>"""
    return page("Backups", band, body, "Backups", q.get("done"))


def field(name, value, error):
    _, parse, label, hint = config.SETTINGS[name]
    describe = f' aria-describedby="{name}-hint"' if hint or error else ""
    if hasattr(parse, "options"):
        options = "".join(f'<option value="{h(k)}"{" selected" if k == value.lower() else ""}>{h(t)}</option>' for k, t in parse.options.items())
        control = f'<select id="{name}" name="{name}"{describe}>{options}</select>'
    elif hasattr(parse, "secret"):
        known = "filled in, not shown" if getattr(config, name) else "empty"
        control = (f'<input id="{name}" name="{name}" type="password" autocomplete="off" maxlength="300" placeholder="{known}"{describe}'
                   f'{" aria-invalid=true" if error else ""}>')
        hint += " Leave empty to keep it, or type none to remove it." if getattr(config, name) else ""
    else:
        control = f'<input id="{name}" name="{name}" value="{h(value)}" {parse.html}{describe}{" aria-invalid=true" if error else ""}>'
    note = (f'<strong>{h(error)}</strong> ' if error else "") + h(hint)
    return f'<div class="field"><label for="{name}">{h(label)}</label><span class="ctl">{control}</span>{f"""<small id="{name}-hint">{note}</small>""" if note else ""}</div>'


def settings(q, values=None, errors=None, notice=""):
    values = values or {k: config.saved.get(k, config.start_value(k)) for k in config.SETTINGS}
    groups = "".join(f'<fieldset><legend>{g}</legend>{"".join(field(k, values[k], (errors or {}).get(k)) for k in names)}</fieldset>'
                     for g, names in config.GROUPS.items())
    known = {"Servers": ", ".join(config.SERVERS), "Dozzle": config.DOZZLE_URL or "not set", "Version": config.VERSION}
    facts = "".join(f"<tr><th>{k}<td>{h(v)}" for k, v in known.items())
    tests = "".join(f'<form method="post" action="{u}"><button>{t}</button></form>' for ok, u, t in (
        (config.NTFY_TOPIC, "/test", "Send a test notification"), (claude.available(), "/test-claude", "Test Claude")) if ok)
    missing = "".join(f"<p>{t}</p>" for ok, t in ((config.NTFY_TOPIC, "No topic for ntfy is filled in, so nothing can be sent."),
                                                  (claude.available(), "No token for Claude is filled in, so errors are counted but not judged.")) if not ok)
    wrong = f'<p class="warn">{icon("action")} Nothing was saved. Correct the {plural(len(errors), "field")} marked below.</p>' if errors else f'<p class="warn">{icon("action")} {h(notice)}</p>' if notice else ""
    band = '<h1>Settings</h1><p class="facts">Every change is saved right away.</p>'
    body = f"""{wrong}<form method="post" action="/settings" class="settings live">{groups}
<datalist id="models"><option value="haiku"><option value="sonnet"><option value="opus"></datalist><noscript><button>Save settings</button></noscript></form>
<section id="try"><h2>Try it out</h2>{missing}<div class="tests">{tests}</div></section>
<section><h2>Errors to ignore</h2><p>One per line: <span class="log">container name: part of the error line</span>. The Ignore button of a problem is easier;
use this for errors that keep changing.</p>
<form method="post" action="/rules" class="live rules"><span class="ctl"><textarea name="rules" rows="6" maxlength="15000" aria-label="Errors to ignore" spellcheck="false">
{h(collect.ignore_rules())}</textarea></span><noscript><button>Save rules</button></noscript></form></section>
<section><h2>Set in .env</h2><p>Access to servers can only be changed there.</p><table class="small">{facts}</table></section><script src="/settings.js"></script>"""
    return page("Settings", band, body, "Settings", q.get("done"))


def save_settings(form):
    """Saves the settings in the form, one or more. Returns (values, errors); with an error nothing is saved."""
    values, errors = {}, {}
    for name, (_, parse, _, _) in config.SETTINGS.items():
        if name not in form:
            values[name] = str(getattr(config, name))
            continue
        values[name] = form[name][0].strip()
        if hasattr(parse, "secret"):  # empty: keep, none: remove
            values[name] = getattr(config, name) if not values[name] else "" if values[name].lower() == "none" else values[name]
        try:
            values[name] = str(parse(values[name]))
        except ValueError as e:
            errors[name] = str(e)
    if errors:
        return values, errors
    if values["NTFY_URL"] != config.NTFY_URL and not form.get("NTFY_TOKEN", [""])[0].strip():
        values["NTFY_TOKEN"] = ""  # never send the token to another server
    # a new time counts from the next moment on, otherwise a report could start right after saving
    for job, names in (("nightly", ("NIGHTLY_AT",)), ("weekly", ("WEEKLY_DAY", "WEEKLY_AT"))):
        if any(values[n] != getattr(config, n) for n in names):
            db.put(f"started:{job}", time.time())
    db.save_settings(values)
    return values, errors


def notifications(q):
    label = {"sent": "Sent", "shadow": "Not sent, shadow mode", "ntfy not configured": "Not sent, ntfy is not set up"}
    rows = "".join(f'<li><h2>{h(r["title"])}</h2><small>{when(r["time"])} · {h(label.get(r["result"], r["result"]))}</small><p>{h(r["body"])}</p></li>'
                   for r in db.rows("SELECT * FROM notifications ORDER BY id DESC LIMIT 100"))
    band = '<h1>Notifications</h1><p class="facts">The last 100, newest first.</p>'
    body = f'<ul class="plain said">{rows}</ul>' if rows else '<p class="empty">No notifications yet.</p>'
    return page("Notifications", band, body, "Notifications")


def reports(q):
    rows = "".join(f'<li><a href="/reports/{r["id"]}">Week up to {r["day"]}</a><small>{when(r["time"])}</small></li>'
                   for r in db.rows("SELECT id, day, time FROM reports ORDER BY id DESC"))
    band = '<h1>Weekly reports</h1><p class="facts">Written by Claude from all errors of the week.</p>'
    body = f'<ul class="plain">{rows}</ul>' if rows else '<p class="empty">The first report appears after the first full week.</p>'
    return page("Reports", band, body, "Reports")


def report(rid):
    r = db.rows("SELECT * FROM reports WHERE id=?", (rid,))
    if not r:
        return None
    parts = re.split(r"^## (.+)$", r[0]["body"].partition("\n")[2], flags=re.M)
    band = f'<h1>Week up to {r[0]["day"]}</h1><p class="facts"><a href="/reports">Back to all reports</a></p>'
    body = f'<p class="text">{h(parts[0].strip())}</p>'
    for head, text in zip(parts[1::2], parts[2::2]):
        if head == "All errors":
            body += f'<details><summary>{head}</summary><pre>{h(text.strip())}</pre></details>'
        else:
            body += f'<section><h2>{h(head)}</h2><p class="text">{h(text.strip())}</p></section>'
    return page("Weekly report", band, body, "Reports")


class Web(http.server.BaseHTTPRequestHandler):
    """/healthy: this process runs (Docker). /status: everything works, servers included (for a monitor such as Uptime Kuma)."""
    timeout = 30

    def reply(self, code, body, kind="text/html; charset=utf-8", **headers):
        b = body.encode()
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Content-Length": len(b), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                     "Referrer-Policy": "same-origin", "Content-Security-Policy": "default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
                     "img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'", **headers}.items():
            self.send_header(k, str(v))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(b)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        q = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
        try:
            if path == "/healthy":
                return self.reply(200, '{"ok": true}', "application/json")
            if path == "/status":
                ok, d = status()
                return self.reply(200 if ok else 503, json.dumps(d), "application/json")
            if path == "/style.css":
                return self.reply(200, STYLE, "text/css")
            if path == "/settings.js":
                return self.reply(200, SCRIPT, "text/javascript")
            if path == "/problem.js":
                return self.reply(200, KEYS, "text/javascript")
            if path == "/yard.js":
                return self.reply(200, YARD, "text/javascript")
            if path == "/icon.svg":
                return self.reply(200, LOGO, "image/svg+xml")
            pages = {"/": problems, "/containers": containers, "/backups": backup_page, "/notifications": notifications,
                     "/reports": reports, "/settings": settings}
            if path in pages:
                out = pages[path](q)
            elif m := re.fullmatch(r"/problem/(\d{1,12})", path):
                out = problem(int(m[1]), q)
            elif m := re.fullmatch(r"/reports/(\d{1,12})", path):
                out = report(int(m[1]))
            else:
                out = None
        except Exception as e:
            print(f"web: {path} failed: {type(e).__name__} {e}", flush=True)
            return self.reply(500, page("Error", "<h1>This page could not be shown</h1>", "<p>See the log of dockwarden.</p>"))
        if out:
            return self.reply(200, out)
        self.reply(404, page("Not found", '<h1>This page does not exist</h1>', '<p>It may have been cleaned up. <a href="/">Go to the problems</a></p>'))

    do_HEAD = do_GET

    def same_site(self):
        """Refuse forms that another website sends through the browser of the owner."""
        site, origin = self.headers.get("Sec-Fetch-Site"), self.headers.get("Origin")
        if site:
            return site == "same-origin"
        return not origin or urllib.parse.urlsplit(origin).netloc == self.headers.get("Host")

    def do_POST(self):
        size = self.headers.get("Content-Length", "")
        if not self.same_site() or not size.isdigit() or int(size) > 60000:
            self.close_connection = True
            return self.reply(403, page("Refused", "<h1>Request refused</h1>", ""))
        form = urllib.parse.parse_qs(self.rfile.read(int(size)).decode(errors="replace"), keep_blank_values=True)
        path, _, query = self.path.partition("?")
        action, m = form.get("do", [""])[0], re.fullmatch(r"/problem/(\d{1,12})", path)
        live = self.headers.get("Accept") == "application/json"
        if self.path == "/review":
            db.put("started:review", 0)  # the scheduler picks it up; the daily limits still apply
            return self.reply(303, "", Location="/?view=unjudged&done=review")
        if self.path == "/backups":
            db.put("started:backups", 0)
            return self.reply(303, "", Location="/backups?done=backups")
        if self.path == "/settings":
            with _saving:
                values, errors = save_settings(form)
            if live:
                return self.reply(200, json.dumps({"error": " ".join(errors.values())}), "application/json")
            if errors:
                return self.reply(400, settings({}, values, errors))
            return self.reply(303, "", Location="/settings?done=settings")
        if self.path == "/rules" and "rules" in form:
            collect.save_ignore_rules(form["rules"][0][:20000].replace("\r\n", "\n"))
            if live:
                return self.reply(200, '{"error": ""}', "application/json")
            return self.reply(303, "", Location="/settings?done=rules")
        if self.path == "/test" and config.NTFY_TOPIC:
            try:
                notify.send("test", "Test from DockWarden", "Notifications work.", tags=["wave"], test=True)
                return self.reply(303, "", Location="/settings?done=test")
            except Exception:
                return self.reply(303, "", Location="/settings?done=test-failed")
        if self.path == "/test-claude" and claude.available():
            try:
                claude.ask("test", "Answer with the word OK.", "You only answer with the word OK.", timeout=60)
                return self.reply(303, "", Location="/settings?done=claude")
            except Exception as e:
                return self.reply(200, settings({}, notice=f"Claude cannot be used. {e}"))
        if m and action in ("resolve", "ignore", "reopen", "judge") and (to := after(int(m[1]), action, urllib.parse.parse_qs(query).get("container", [""])[0])) and db.set_status(int(m[1]), action):
            if action == "judge":
                db.put("started:review", 0)
            return self.reply(303, "", Location=to)
        self.reply(404, page("Not found", "<h1>This problem does not exist</h1>", ""))

    def log_message(self, *a):
        pass


# a stack of containers, of which one is lit
LOGO = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><rect width="24" height="24" rx="5" fill="#0c2029"/>
<g fill="#5f8b9b"><rect x="4" y="14" width="7" height="5" rx="1"/><rect x="13" y="14" width="7" height="5" rx="1"/></g>
<rect x="8.5" y="6" width="7" height="6" rx="1" fill="#fbb315"/></svg>"""
