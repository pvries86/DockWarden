"""All settings come from environment variables; see .env.example."""
import os, re


def _servers(text):
    """'home=tcp://1.2.3.4:2375, cloud=tcp://...' -> {'home': 'tcp://...'}"""
    out = {}
    for part in filter(None, (p.strip() for p in text.split(","))):
        name, eq, address = part.partition("=")
        if not eq or not re.match(r"^(tcp|unix)://.+", address.strip()):
            raise SystemExit(f"SERVERS is invalid near '{name.strip()}': expected name=tcp://host:port or name=unix:///path")
        out[name.strip()] = address.strip()
    return out


def _get(name, default=""):
    return os.environ.get(name) or default  # an empty value in .env means: use the default


SERVERS = _servers(_get("SERVERS", "local=unix:///var/run/docker.sock"))
DATA_DIR = _get("DATA_DIR", "/data")
PORT = int(_get("PORT", "8080"))
NTFY_URL = _get("NTFY_URL", "https://ntfy.sh").rstrip("/")
NTFY_TOPIC = _get("NTFY_TOPIC")
NTFY_TOKEN = _get("NTFY_TOKEN")
DOZZLE_URL = _get("DOZZLE_URL").rstrip("/")
SHADOW = _get("MODE", "active").lower() == "shadow"          # do everything, but store notifications instead of sending them
CLAUDE_HOME = _get("CLAUDE_HOME", os.path.join(DATA_DIR, "home"))
CLAUDE_BIN = _get("CLAUDE_BIN", os.path.join(CLAUDE_HOME, ".local/bin/claude"))
CLAUDE_MODEL = _get("CLAUDE_MODEL", "sonnet")                # crashes and the weekly report
REVIEW_MODEL = _get("REVIEW_MODEL", "haiku")                 # new kinds of errors during the day
REPORT_LANGUAGE = _get("REPORT_LANGUAGE", "English")
MAX_CALLS_PER_DAY = int(_get("MAX_CALLS_PER_DAY", "20"))     # all Claude calls together, over 24 hours
MAX_REVIEWS_PER_DAY = int(_get("MAX_REVIEWS_PER_DAY", "10")) # part of the total, so crashes always keep room
COLLECT_MINUTES = int(_get("COLLECT_MINUTES", "15"))
REVIEW_MINUTES = int(_get("REVIEW_MINUTES", "60"))
IGNORE_EXIT_CODES = set(filter(None, _get("IGNORE_EXIT_CODES", "0,130,137,143").replace(" ", "").split(",")))
CRASH_DELAY = int(_get("CRASH_DELAY", "25"))                 # seconds, so an automatic restart becomes visible
CRASH_COOLDOWN = int(_get("CRASH_COOLDOWN", "21600"))        # seconds, per container and kind
DISK_LIMIT = int(_get("DISK_LIMIT", "85"))
RESTART_LIMIT = int(_get("RESTART_LIMIT", "5"))
KEEP_DAYS = int(_get("KEEP_DAYS", "90"))
NIGHTLY_AT = _get("NIGHTLY_AT", "01:00")
WEEKLY_DAY = int(_get("WEEKLY_DAY", "7"))                    # 1 = Monday, 7 = Sunday
WEEKLY_AT = _get("WEEKLY_AT", "10:00")
QUIET_UNTIL = _get("QUIET_UNTIL", "08:30")                   # non-urgent findings at night are delivered at this time
