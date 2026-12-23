"""The web interface: plain HTML without JavaScript. There is no login, so put it behind a proxy that has one."""
import datetime as dt, http.server, json, os, re, time, urllib.parse
from html import escape as h
from . import collect, config, crash, db

VIEWS = {"action": "Needs action", "watch": "Keep an eye on", "unjudged": "Not judged", "harmless": "Harmless",
         "ignored": "Ignored", "resolved": "Resolved"}
EMPTY = {"action": "Nothing needs your attention.", "watch": "Nothing to keep an eye on.", "unjudged": "Everything has been judged.",
         "harmless": "No harmless errors.", "ignored": "You have not ignored anything.", "resolved": "Nothing resolved yet."}
DONE = {"resolve": "Resolved. If it happens again, it is judged and reported again.", "ignore": "Ignored. You will not hear about this again.",
        "reopen": "Reopened.", "judge": "Claude judges this again within a minute, if the daily limit allows it.",
        "review": "New errors are judged within a minute, if the daily limit allows it."}
ICONS = {"action": '<path d="M8 1.5 15 14H1z"/><path class="k" d="M8 6v4M8 11.6v.4"/>', "watch": '<circle cx="8" cy="8" r="6.5"/><path class="k" d="M8 4.5V8l2.5 1.5"/>',
         "harmless": '<circle cx="8" cy="8" r="6.5"/><path class="k" d="m5 8 2.2 2.2L11 6"/>', "unjudged": '<circle class="o" cx="8" cy="8" r="6"/>',
         "ignored": '<circle class="o" cx="8" cy="8" r="6"/><path class="l" d="M4 12 12 4"/>',
         "resolved": '<circle cx="8" cy="8" r="6.5"/><path class="k" d="m5 8 2.2 2.2L11 6"/>'}
STYLE = open(os.path.join(os.path.dirname(__file__), "style.css"), encoding="utf-8").read()


def status():
    now = time.time()
    calls = db.rows("SELECT count(*) n, coalesce(sum(input),0) i, coalesce(sum(output),0) o FROM calls WHERE time > ?", (now - 86400,))[0]
    d = {"servers": {s: crash.connected.get(s, False) for s in config.SERVERS},
         "nightly": now - db.get("nightly_ok", 0) < 36 * 3600, "scheduler": now - db.get("scheduler", 0) < 1800,
         "claude_24h": {"calls": calls["n"], "limit": config.MAX_CALLS_PER_DAY, "input_tokens": calls["i"], "output_tokens": calls["o"]}}
    return all(d["servers"].values()) and d["nightly"] and d["scheduler"], d


# ---------- data

def load():
    """All problems, with errors of the same cause below the problem they belong to."""
    skip, counts = collect.ignored(), {}
    for r in db.rows("SELECT * FROM counts"):
        counts.setdefault(r["problem_id"], {})[r["day"]] = r["count"]
    every = {r["id"]: {**dict(r), "days": counts.get(r["id"], {}), "related": []} for r in db.rows("SELECT * FROM problems")}
    top = []
    for p in every.values():
        p["view"] = "ignored" if skip(p["name"], p["line"]) else p["status"] if p["status"] != "open" else \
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


def last_days(days, n):
    today = dt.datetime.now(dt.timezone.utc).date()
    return [(d, days.get(d.isoformat(), 0)) for d in (today - dt.timedelta(days=i) for i in range(n - 1, -1, -1))]


# ---------- pieces of HTML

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


def button(pid, action, label, cls=""):
    return f'<form method="post" action="/problem/{pid}"><button name="do" value="{action}" class="{cls}">{label}</button></form>'


def url(**kw):
    return "/?" + urllib.parse.urlencode({k: v for k, v in kw.items() if v})


def page(title, body, tab="", done=""):
    tabs = "".join(f'<a href="{u}"{" aria-current=page" if t == tab else ""}>{t}</a>' for u, t in
                   (("/", "Problems"), ("/containers", "Containers"), ("/notifications", "Notifications"), ("/reports", "Reports")))
    note = f'<p class="done" role="status">{DONE[done]}</p>' if done in DONE else ""
    shadow = '<p class="shadow"><b>Shadow mode.</b> Notifications are stored here, not sent.</p>' if config.SHADOW else ""
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{h(title)} · DockWarden</title><link rel="stylesheet" href="/style.css"><link rel="icon" href="/icon.svg"></head><body>
<header><a class="brand" href="/"><img src="/icon.svg" alt="" width="24" height="24">DockWarden</a><nav aria-label="Main">{tabs}</nav></header>
<main>{shadow}{note}{body}</main></body></html>"""


# ---------- pages

def system():
    _, d = status()
    disks, items = db.get("disks", {}), []
    for s, up in d["servers"].items():
        full = disks.get(s)
        disk = f'<meter min="0" max="100" value="{full}" aria-label="Disk of {h(s)}"></meter> disk {full}% full' if full is not None else "disk unknown"
        items.append(f'<div><dt>{h(s)}<dd>{icon("harmless" if up else "action")} {"Connected" if up else "Not reachable"}<small>{disk}</small></div>')
    c = d["claude_24h"]
    items.append(f'<div><dt>Claude, last 24 hours<dd>{c["calls"]} of {c["limit"]} calls<small>{num(c["input_tokens"] + c["output_tokens"])} tokens</small></div>')
    t = db.get("collected")
    items.append(f'<div><dt>Logs read<dd>{ago(t) if t else "not yet"}<small>{"nightly check done" if d["nightly"] else "nightly check is overdue"}</small></div>')
    return f'<dl class="system">{"".join(items)}</dl>'


def problems(q):
    view = q.get("view") if q.get("view") in VIEWS else "action"
    box = q.get("container", "")
    everything = load()
    if box:
        everything = [p for p in everything if f"{p['server']}/{p['name']}" == box]
    groups = {v: [p for p in everything if p["view"] == v] for v in VIEWS}
    n, w = len(groups["action"]), len(groups["watch"])
    head = f"{plural(n, 'problem')} need{'s' if n == 1 else ''} action" if n else "All quiet"
    where = f' in {h(box)} <a href="{h(url(view=view))}">Show all containers</a>' if box else ""
    tabs = "".join(f'<a href="{h(url(view=v, container=box))}"{" aria-current=page" if v == view else ""}>{t} <b>{len(groups[v])}</b></a>' for v, t in VIEWS.items())
    rows = ""
    for p in sorted(groups[view], key=lambda p: (p["seen"][:10], sum(p["all_days"].values())), reverse=True)[:300]:
        week = sum(n for _, n in last_days(p["all_days"], 7))
        more = f' · {plural(len(p["related"]), "related error")}' if p["related"] else ""
        text = f'<a href="/problem/{p["id"]}">{h(p["summary"])}</a>' if p["summary"] else f'<a class="log" href="/problem/{p["id"]}">{h(p["line"][:160])}</a>'
        rows += (f'<li>{icon(view)}<div class="what">{text}<small>{h(p["name"])} on {h(p["server"])}{more}</small></div>'
                 f'{spark(p["all_days"])}<div class="count"><b>{num(week)}</b><small>in 7 days</small></div><div class="seen">{ago(p["seen"])}</div></li>')
    waiting = '<form method="post" action="/review"><button>Judge new errors now</button></form>' if view == "unjudged" and groups[view] else ""
    note = '<p class="hint">Errors that happened only once or twice are not judged, unless they look severe.</p>' if view == "unjudged" else ""
    body = f"""<div class="title"><div><h1>{head}</h1><p>{plural(w, 'other')} to keep an eye on{where}</p></div>{waiting}</div>
{'' if box else system()}<nav class="views" aria-label="Filter">{tabs}</nav>{note}
{f'<ul class="problems">{rows}</ul>' if rows else f'<p class="empty">{EMPTY[view]}</p>'}"""
    return page(head, body, "Problems", q.get("done"))


def problem(pid, q):
    p = next((p for p in load() if p["id"] == pid or any(r["id"] == pid for r in p["related"])), None)
    if not p:
        return None
    view, acts = p["view"], []
    if p["status"] == "open":
        acts = [button(p["id"], "resolve", "Mark as resolved", "main"), button(p["id"], "ignore", "Ignore"), button(p["id"], "judge", "Judge again")]
    else:
        acts = [button(p["id"], "reopen", "Reopen", "main")]
    if link := dozzle(p["server"], p["name"]):
        acts.append(f'<a class="button" href="{h(link)}">Open in Dozzle</a>')
    total = p["total"] + sum(r["total"] for r in p["related"])
    lines = "".join(f'<li><a class="log" id="p{r["id"]}">{h(r["line"])}</a><small>{plural(r["total"], "time")}, last {ago(r["last_at"] or r["last_seen"])}</small></li>' for r in
                    sorted(p["related"], key=lambda r: -r["total"]))
    judged = f'Judged by Claude {ago(p["judged_at"])}. It can be wrong: check the log line.' if p["judged_at"] and p["verdict"] else "Not judged by Claude yet."
    first = min([p["first_seen"]] + [r["first_seen"] for r in p["related"]])
    body = f"""<p class="crumb"><a href="{h(url(view=view))}">{VIEWS[view]}</a></p>
<div class="title"><div><h1>{h(p["summary"] or "Error in " + p["name"])}</h1>
<p>{icon(view)} {VIEWS[view]} · <a href="{h(url(view=view, container=p["server"] + "/" + p["name"]))}">{h(p["name"])} on {h(p["server"])}</a></p></div></div>
{f'<section class="advice"><h2>Advice</h2><p>{h(p["advice"])}</p></section>' if p["advice"] else ''}
<div class="acts">{"".join(acts)}</div><p class="hint">{judged}</p>
<section><h2>Errors per day</h2><p>{plural(total, "time")} since {dt.date.fromisoformat(first):%-d %b %Y}, last {ago(p["seen"])}</p>{chart(p["all_days"])}</section>
<section><h2>Log line</h2><pre>{h(p["line"])}{chr(10) + h(p["next"]) if p["next"] else ""}</pre></section>
{f'<section><h2>Related errors</h2><p>Claude thinks these have the same cause.</p><ul class="related">{lines}</ul></section>' if lines else ''}"""
    return page(p["summary"] or p["name"], body, "Problems", q.get("done"))


def containers(q):
    stats, rows = {}, ""
    for p in load():
        s = stats.setdefault((p["server"], p["name"]), {"action": 0, "watch": 0, "week": 0})
        if p["view"] in s:
            s[p["view"]] += 1
        if p["view"] not in ("ignored", "resolved"):
            s["week"] += sum(n for _, n in last_days(p["all_days"], 7))
    known = db.get("containers", {})
    everything = [(server, name, *c) for server, found in known.items() for name, c in found.items()]
    none = {"action": 0, "watch": 0, "week": 0}
    for server, name, cid, restarts, state in sorted(everything, key=lambda c: (-stats.get(c[:2], none)["action"], -stats.get(c[:2], none)["watch"],
                                                                                 -stats.get(c[:2], none)["week"], c[1])):
        s = stats.get((server, name), none)
        view = next((v for v in ("action", "watch") if s[v]), None)
        link = f'<a href="{h(url(view=view or "harmless", container=server + "/" + name))}">{h(name)}</a>' if s["week"] or view else h(name)
        what = f'{icon(view)} {" · ".join(t for t in (f"{s["action"]} to fix" if s["action"] else "", f"{s["watch"]} to watch" if s["watch"] else "") if t)}' if view else "–"
        log = dozzle(server, name)
        rows += (f'<tr><td>{link}<small>{h(server)}</small><td>{h(state)}<td>{what}<td class=n>{num(s["week"])}<td class=n>{restarts}'
                 f'<td>{f"""<a href="{h(log)}" aria-label="Log of {h(name)} in Dozzle">Log</a>""" if log else ""}')
    body = f"""<div class="title"><div><h1>{plural(len(everything), "container")}</h1><p>On {plural(len(known), "server")}, those with problems first</p></div></div>
<div class="wide"><table><tr><th>Container<th>State<th>Problems<th class=n>Errors in 7 days<th class=n>Restarts<th>{rows}</table></div>"""
    return page("Containers", body, "Containers")


def notifications(q):
    label = {"sent": "Sent", "shadow": "Not sent, shadow mode", "ntfy not configured": "Not sent, ntfy is not set up"}
    rows = "".join(f'<li><h2>{h(r["title"])}</h2><small>{when(r["time"])} · {h(label.get(r["result"], r["result"]))}</small><p>{h(r["body"])}</p></li>'
                   for r in db.rows("SELECT * FROM notifications ORDER BY id DESC LIMIT 100"))
    body = f'<div class="title"><div><h1>Notifications</h1><p>The last 100, newest first</p></div></div>' + \
           (f'<ul class="cards">{rows}</ul>' if rows else '<p class="empty">No notifications yet.</p>')
    return page("Notifications", body, "Notifications")


def reports(q):
    rows = "".join(f'<li><a href="/reports/{r["id"]}">Week up to {r["day"]}</a><small>{when(r["time"])}</small></li>'
                   for r in db.rows("SELECT id, day, time FROM reports ORDER BY id DESC"))
    body = '<div class="title"><div><h1>Weekly reports</h1><p>Written by Claude from all errors of the week</p></div></div>' + \
           (f'<ul class="list">{rows}</ul>' if rows else '<p class="empty">The first report appears after the first full week.</p>')
    return page("Reports", body, "Reports")


def report(rid):
    r = db.rows("SELECT * FROM reports WHERE id=?", (rid,))
    if not r:
        return None
    parts = re.split(r"^## (.+)$", r[0]["body"].partition("\n")[2], flags=re.M)
    body = f'<p class="crumb"><a href="/reports">Weekly reports</a></p><div class="title"><h1>Week up to {r[0]["day"]}</h1></div><p class="text">{h(parts[0].strip())}</p>'
    for head, text in zip(parts[1::2], parts[2::2]):
        if head == "All errors":
            body += f'<details><summary>{head}</summary><pre>{h(text.strip())}</pre></details>'
        else:
            body += f'<section><h2>{h(head)}</h2><p class="text">{h(text.strip())}</p></section>'
    return page("Weekly report", body, "Reports")


class Web(http.server.BaseHTTPRequestHandler):
    """/healthy: this process runs (Docker). /status: everything works, servers included (for a monitor such as Uptime Kuma)."""
    timeout = 30

    def reply(self, code, body, kind="text/html; charset=utf-8", **headers):
        b = body.encode()
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Content-Length": len(b), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                     "Referrer-Policy": "same-origin", "Content-Security-Policy": "default-src 'none'; style-src 'self' 'unsafe-inline'; "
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
            if path == "/icon.svg":
                return self.reply(200, LOGO, "image/svg+xml")
            pages = {"/": problems, "/containers": containers, "/notifications": notifications, "/reports": reports}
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
            return self.reply(500, page("Error", "<h1>This page could not be shown</h1><p>See the log of dockwarden.</p>"))
        if out:
            return self.reply(200, out)
        self.reply(404, page("Not found", '<h1>This page does not exist</h1><p>It may have been cleaned up. <a href="/">Go to the problems</a></p>'))

    do_HEAD = do_GET

    def same_site(self):
        """Refuse forms that another website sends through the browser of the owner."""
        site, origin = self.headers.get("Sec-Fetch-Site"), self.headers.get("Origin")
        if site:
            return site == "same-origin"
        return not origin or urllib.parse.urlsplit(origin).netloc == self.headers.get("Host")

    def do_POST(self):
        size = self.headers.get("Content-Length", "")
        if not self.same_site() or not size.isdigit() or int(size) > 1000:
            self.close_connection = True
            return self.reply(403, page("Refused", "<h1>Request refused</h1>"))
        form = urllib.parse.parse_qs(self.rfile.read(int(size)).decode(errors="replace"))
        action, m = form.get("do", [""])[0], re.fullmatch(r"/problem/(\d{1,12})", self.path)
        if self.path == "/review":
            db.put("started:review", 0)  # the scheduler picks it up; the daily limits still apply
            return self.reply(303, "", Location="/?view=unjudged&done=review")
        if m and action in ("resolve", "ignore", "reopen", "judge") and db.set_status(int(m[1]), action):
            if action == "judge":
                db.put("started:review", 0)
            return self.reply(303, "", Location=f"/problem/{m[1]}?done={action}")
        self.reply(404, page("Not found", "<h1>This problem does not exist</h1>"))

    def log_message(self, *a):
        pass


# a stack of containers, of which one is lit
LOGO = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><rect width="24" height="24" rx="5" fill="#16323d"/>
<g fill="#6f97a5"><rect x="4" y="14" width="7" height="5" rx="1"/><rect x="13" y="14" width="7" height="5" rx="1"/></g>
<rect x="8.5" y="6" width="7" height="6" rx="1" fill="#fbb315"/></svg>"""
