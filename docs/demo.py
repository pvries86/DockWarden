"""Fills an empty data folder with made-up data and shows the web interface, for screenshots and for trying out changes.
Usage: DATA_DIR=/tmp/demo python docs/demo.py"""
import datetime as dt, http.server, os, random, sys, time
os.environ.update(SERVERS="home=tcp://192.0.2.10:2375,cloud=tcp://192.0.2.20:2375", MODE="active", NTFY_TOPIC="demo",
                  CLAUDE_CODE_OAUTH_TOKEN="demo", PORT=os.environ.get("PORT", "8080"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dockwarden import config, crash, db, text, web

random.seed(4)
NOW = int(time.time())
HOME = """audiobookshelf bazarr caddy calibre-web changedetection cloudflared dozzle freshrss gitea grafana home-assistant homepage immich
immich-db immich-redis jellyfin kopia linkding loki mealie miniflux mosquitto n8n navidrome nextcloud nextcloud-db nextcloud-redis node-red
paperless paperless-db pihole prometheus prowlarr qbittorrent radarr sonarr stirling-pdf syncthing traefik vaultwarden wallabag zigbee2mqtt""".split()
CLOUD = "caddy gatus ntfy pihole umami umami-db wireguard".split()
# server, container, verdict, line, summary, advice, errors on the last days
PROBLEMS = [
    ("home", "paperless-db", "action", "ERROR: could not extend file \"base/16384/2619\": No space left on device",
     "The Paperless database cannot write, because its disk is full. New documents are not saved.", "Free up space on the data disk, then restart paperless-db.", [212, 340, 365]),
    ("home", "sonarr", "action", "[Error] DownloadedEpisodesImportService: Import failed, path does not exist: /downloads/complete/tv",
     "Sonarr cannot find the download folder, so finished episodes are not imported.", "Check that /downloads is mounted in both Sonarr and qBittorrent.", [18, 24, 22, 31, 27, 19]),
    ("home", "zigbee2mqtt", "watch", "error: z2m: Publish 'set' 'state' to 'hallway lamp' failed: 'Error: Timeout after 10000ms'",
     "The hallway lamp often does not respond. It may be out of range or switched off at the wall.", "", [4, 0, 6, 9, 3, 0, 5, 8, 2]),
    ("cloud", "umami", "watch", "Error: P1001: Can't reach database server at `umami-db:5432`",
     "Umami briefly lost its database, probably during a restart.", "", [0, 0, 11, 0, 0]),
    ("home", "traefik", "harmless", "ERR error=\"client disconnected\" entryPointName=websecure", "", "", [3, 8, 2, 7, 9, 4]),
    ("home", "vaultwarden", "harmless", "[ERROR] Username or password is incorrect. Try again. IP: 203.0.113.7", "", "", [1, 2, 0, 3]),
    ("home", "n8n", None, "Error: The webhook timed out", "", "", [1]),
]


def fill():
    today = dt.datetime.now(dt.timezone.utc).date()
    for server, name, verdict, line, summary, advice, days in PROBLEMS:
        for back, n in enumerate(reversed(days)):
            if n:
                day = (today - dt.timedelta(days=back)).isoformat()
                db.save_errors(server, name, [{"day": day, "pattern": text.pattern(line), "count": n, "line": line, "next": "", "last": day + "T00:01:00", "at": day + "T00:01:00"}], NOW)
        with db.connect() as c:
            c.execute("UPDATE problems SET verdict=?, summary=?, advice=?, judged_at=? WHERE server=? AND name=?",
                      (verdict, summary, advice, NOW - 7200, server, name))
    boxes = lambda names: {n: [f"{random.randrange(16**12):012x}", random.choice([0] * 9 + [2]), "stopped" if n == "stirling-pdf" else "running"] for n in names}
    db.put("containers", {"home": boxes(HOME), "cloud": boxes(CLOUD)})
    db.put("disks", {"home": 71, "cloud": 38})
    source = lambda path, every, ago, files, size, **kw: {"id": "root@nas:" + path, "path": path, "every": every * 3600, "last": NOW - int(ago * 3600), "files": files,
                                                          "size": size, "failed": 0, "usual_files": files, "usual_size": size, **kw}
    db.put("backups", {"home/kopia": {"read": NOW - 1500, "found": NOW, "error": "", "sources": [
        source("/data/documents", 12, 5, 18204, 41 * 10**9), source("/data/photos", 24, 61, 90312, 612 * 10**9), source("/opt/docker", 12, 5.1, 7120, 9 * 10**9)]}})
    for key in ("collected", "nightly_ok", "scheduler"):
        db.put(key, NOW - 300)
    db.save_notification("crash", "gitea crashed", "Server: home\nFailure: the app stopped with an error (code 1)\n\nCause: gitea could not reach its database while starting."
                         "\nNow: running again since 14:02.\nAdvice: nothing to do", "sent")
    db.save_notification("review", "paperless-db needs attention", "paperless-db (home): The Paperless database cannot write, because its disk is full."
                         "\nAdvice: Free up space on the data disk, then restart paperless-db.", "sent")
    with db.connect() as c:
        c.executemany("INSERT INTO calls(time,kind,model,input,output,usd,ok) VALUES(?,'review','haiku',9000,700,0,1)", [(NOW - 7200,), (NOW - 40000,)])


db.init()
if not db.rows("SELECT 1 FROM problems"):
    fill()
crash.connected.update({s: True for s in config.SERVERS})
print(f"demo on http://127.0.0.1:{config.PORT}", flush=True)
http.server.ThreadingHTTPServer(("127.0.0.1", config.PORT), web.Web).serve_forever()
