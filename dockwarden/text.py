"""Recognise error lines, merge similar ones and hide secrets."""
import re

ERROR = re.compile(r"\b(error|err|fatal|panic|critical|crit|failed|failure|exception|denied|timeout|timed out|no space|expired|corrupt(?:ed|ion)?)\b", re.I)
SEVERE = re.compile(r"\b(fatal|panic|enospc|disk(?: is)? full|image is malformed|unrecoverable|critical|corrupt(?:ed|ion)?|no space|out of memory|read-only file system|i/o error|data loss)\b", re.I)
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
SECRET_NAME = re.compile(r"pass|secret|token|key|auth|cred|dsn|_url$|_uri$", re.I)


def secrets_from(env):
    pairs = (r.partition("=") for r in env or [])
    return {v for k, _, v in pairs if SECRET_NAME.search(k) and len(v) >= 6}


def pattern(s):
    """The same error with other numbers or ids gets the same pattern."""
    s = re.sub(r"[0-9a-f]{8,}(-[0-9a-f]{4,})*|\b(?=[A-Z]*\d)[A-Z0-9]{8,}\b", "H", s)
    return re.sub(r"\d+", "#", s)[:200]


def clean(t, secrets=()):
    for s in sorted(secrets, key=len, reverse=True):
        t = t.replace(s, "<hidden>")
    t = ANSI.sub("", t)
    t = re.sub(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9+/_.=-]{8,}", r"\1 <hidden>", t)
    t = re.sub(r"(?i)([\w-]*(?:passw(?:or)?d|passphrase|secret|token|api[_-]?key|authorization|cookie)[\w-]*[\"']?\s*[=:]\s*[\"']?)[^\s\"',;&}]+",
               r"\1<hidden>", t)
    t = re.sub(r"(\w+://)[^/\s:@]*:[^/\s@]+@", r"\1<hidden>@", t)
    t = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "<email>", t)
    t = re.sub(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_.-]+", "<hidden>", t)
    return re.sub(r"\b(?=[A-Za-z0-9+_-]*\d)(?=[A-Za-z0-9+_-]*[A-Za-z])[A-Za-z0-9+_-]{32,}\b", "<hidden>", t)


KEEP_TIMES = 20  # of every error the latest times are kept


def group(lines, secrets=()):
    """Counts error lines per day and pattern, with the first line below it: that often holds the cause."""
    groups, total, open_ = {}, 0, None
    for raw in lines:
        total += 1
        time, _, t = raw.partition(" ")
        t = ANSI.sub("", t)
        if open_ is not None and t.strip():
            if not t.lstrip().startswith("at "):
                open_["next"] = clean(t.strip()[:600], secrets)[:200]
            open_ = None
        if not ERROR.search(t):
            continue
        raw_key = (time[:10], pattern(t))
        if raw_key not in groups:
            line = clean(t[:1000], secrets)[:330]
            open_ = groups[raw_key] = {"day": time[:10], "count": 0, "line": line, "at": time[:19], "next": "", "pattern": pattern(line)}
        groups[raw_key]["count"] += 1
        groups[raw_key]["last"] = time[:19]
        groups[raw_key]["times"] = (groups[raw_key].get("times", []) + [time[:19]])[-KEEP_TIMES:]
    merged = {}
    for g in groups.values():
        if (m := merged.setdefault((g["day"], g["pattern"]), g)) is not g:
            m["count"] += g["count"]
            m["last"] = max(m["last"], g["last"])
            m["times"] = sorted(m["times"] + g["times"])[-KEEP_TIMES:]
    return total, list(merged.values())
