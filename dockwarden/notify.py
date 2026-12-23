import datetime as dt, json, urllib.request
from . import config, db


def morning():
    """Findings at night are delivered in the morning."""
    now = dt.datetime.now()
    h, m = map(int, config.QUIET_UNTIL.split(":"))
    target = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return int(target.timestamp()) if now < target else None


def send(kind, title, body, cid=None, priority=3, tags=(), deliver_at=None, test=False):
    body = body[:3500]
    if config.SHADOW and not test or not config.NTFY_TOPIC:
        db.save_notification(kind, title, body, "shadow" if config.SHADOW and not test else "ntfy not configured")
        return print(f"[not sent] {title}", flush=True)
    d = {"topic": config.NTFY_TOPIC, "title": title, "message": body, "priority": priority, "tags": list(tags)}
    if cid and config.DOZZLE_URL:
        d["actions"] = [{"action": "view", "label": "Open in Dozzle", "url": f"{config.DOZZLE_URL}/container/{cid}"}]
    if deliver_at:
        d["delay"] = str(deliver_at)
    headers = {"Content-Type": "application/json"}
    if config.NTFY_TOKEN:
        headers["Authorization"] = "Bearer " + config.NTFY_TOKEN
    try:
        urllib.request.urlopen(urllib.request.Request(config.NTFY_URL, json.dumps(d).encode(), headers), timeout=20).read()
    except Exception as e:
        db.save_notification(kind, title, body, f"failed: {type(e).__name__}")
        raise
    db.save_notification(kind, title, body, "sent")
    print(f"[sent] {title}", flush=True)
