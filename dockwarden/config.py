"""Servers and folders come from environment variables (.env.example). The rest (SETTINGS) can be changed in the web interface;
an environment variable with the same name then only is the starting value."""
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
VERSION = _get("DOCKWARDEN_VERSION", "development")
PORT = int(_get("PORT", "8080"))
DOZZLE_URL = _get("DOZZLE_URL").rstrip("/")
CLAUDE_HOME = _get("CLAUDE_HOME", os.path.join(DATA_DIR, "home"))
CLAUDE_BIN = _get("CLAUDE_BIN", os.path.join(CLAUDE_HOME, ".local/bin/claude"))
CRASH_DELAY = int(_get("CRASH_DELAY", "25"))                 # seconds, so an automatic restart becomes visible
CRASH_COOLDOWN = int(_get("CRASH_COOLDOWN", "21600"))        # seconds, per container and kind


# ---------- settings: each kind turns text into a value, or raises ValueError with an explanation

def _number(low, high):
    def parse(text):
        if not re.fullmatch(r"\d{1,6}", text) or not low <= int(text) <= high:
            raise ValueError(f"Fill in a whole number from {low} to {high}.")
        return int(text)
    parse.html = f'type="number" min="{low}" max="{high}" required'
    return parse


def _pattern(regex, html, message):
    def parse(text):
        if not re.fullmatch(regex, text):
            raise ValueError(message)
        return text
    parse.html = html
    return parse


def _choice(options):
    def parse(text):
        if text.lower() not in options:
            raise ValueError("Choose one of: " + ", ".join(options) + ".")
        return text.lower()
    parse.options = options
    return parse


def _codes(text):
    codes = text.replace(" ", "")
    if not re.fullmatch(r"(\d{1,3}(,\d{1,3})*)?", codes):
        raise ValueError("Fill in numbers separated by commas.")
    return codes


def _secret(regex, message):
    """Never shown in the web interface: an empty field keeps the current value, 'none' removes it."""
    def parse(text):
        if text and not re.fullmatch(regex, text):
            raise ValueError(message)
        return text
    parse.secret = True
    return parse


def _address(text):
    if not re.fullmatch(r"https?://[^\s/?#@]+[^\s?#@]*", text):
        raise ValueError("Fill in an address such as https://ntfy.sh.")
    return text.rstrip("/")


_address.html = 'type="url" maxlength="200" required'
_codes.html = 'type="text" maxlength="200"'
_time = _pattern(r"([01]\d|2[0-3]):[0-5]\d", 'type="time" required', "Fill in a time such as 08:30.")
_model = _pattern(r"[a-z][a-zA-Z0-9.\-\[\]]{1,60}", 'type="text" list="models" maxlength="60" required', "Fill in haiku, sonnet, opus or a full model name.")
_days = _choice({str(i): d for i, d in enumerate(("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"), 1)})

# group -> name: (default, parse, label, explanation)
GROUPS = {
    "Notifications": {
        "MODE": ("active", _choice({"active": "Send notifications", "shadow": "Shadow mode (store only)"}), "Mode", ""),
        "NTFY_URL": ("https://ntfy.sh", _address, "Address of ntfy", "If you change this, the access token is removed."),
        "NTFY_TOPIC": ("", _secret(r"[A-Za-z0-9_-]{1,64}", "Only letters, numbers, - and _, at most 64."), "Topic",
                       "Anyone who knows the topic can read your notifications, so choose a long, random one."),
        "NTFY_TOKEN": ("", _secret(r"[!-~]{8,300}", "This is not a complete token."), "Access token of ntfy", "Only for a server or topic that needs one."),
        "QUIET_UNTIL": ("08:30", _time, "Quiet until", "Findings that can wait are delivered at this time. Crashes are always sent right away."),
        "IGNORE_EXIT_CODES": ("0,130,137,143", _codes, "Ignored exit codes", "A container that stops with one of these did not crash."),
    },
    "Claude": {
        "CLAUDE_TOKEN": ("", _secret(r"sk-ant-[!-~]{30,300}", "This is not a complete token; it starts with sk-ant-."), "Token",
                         "Create it with: claude setup-token. An API key works too."),
        "REPORT_LANGUAGE": ("English", _pattern(r"[^\W\d_][^\W\d_ ()-]{0,29}", 'type="text" maxlength="30" required', "Fill in the name of a language."),
                            "Language", "For analyses and reports."),
        "CLAUDE_MODEL": ("sonnet", _model, "Model for crashes and the weekly report", ""),
        "REVIEW_MODEL": ("haiku", _model, "Model for new errors", "Used most often, so a small model saves a lot."),
        "MAX_CALLS_PER_DAY": ("20", _number(0, 500), "Most calls in 24 hours", "Hard limit for everything together."),
        "MAX_REVIEWS_PER_DAY": ("10", _number(0, 500), "Of which for new errors", "Keep this lower, so there is always room for crashes."),
        "REVIEW_MINUTES": ("60", _number(15, 1440), "Minutes between reviews", "Nothing is asked if there are no new errors."),
    },
    "Checks": {
        "COLLECT_MINUTES": ("5", _number(1, 1440), "Minutes between reading the logs", "Does not use Claude, unless a new error looks severe."),
        "DISK_LIMIT": ("85", _number(10, 99), "Warn when a disk is this full (%)", ""),
        "RESTART_LIMIT": ("5", _number(1, 1000), "Warn after this many restarts in a day", ""),
        "BACKUP_GRACE": ("12", _number(1, 720), "Hours a backup may be late", "On top of its own schedule in Kopia."),
        "KEEP_DAYS": ("90", _number(30, 3650), "Days to keep errors and notifications", ""),
    },
    "Schedule": {
        "NIGHTLY_AT": ("01:00", _time, "Nightly check", ""),
        "WEEKLY_DAY": ("7", _days, "Day of the weekly report", ""),
        "WEEKLY_AT": ("10:00", _time, "Time of the weekly report", ""),
    },
}
SETTINGS = {name: spec for group in GROUPS.values() for name, spec in group.items()}
saved = {}  # what was changed in the web interface, as text; filled by db.init


def start_value(name):
    if name == "CLAUDE_TOKEN":
        return _get("CLAUDE_CODE_OAUTH_TOKEN") or _get("ANTHROPIC_API_KEY")
    return _get(name, SETTINGS[name][0])


def __getattr__(name):
    """config.DISK_LIMIT and the like: always the current value."""
    if name == "SHADOW":  # do everything, but store notifications instead of sending them
        return __getattr__("MODE") == "shadow"
    if name not in SETTINGS:
        raise AttributeError(name)
    value, parse = saved.get(name, start_value(name)), SETTINGS[name][1]
    return value if hasattr(parse, "secret") else parse(value)  # a wrong token should not stop everything else


def check():
    for name in SETTINGS:
        try:
            __getattr__(name)
        except ValueError as e:
            raise SystemExit(f"{name} is invalid. {e}")
