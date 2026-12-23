"""Asks Claude for a verdict. Claude only gets text and no tools: it cannot run or change anything."""
import json, os, re, subprocess, tempfile, time
from . import config, db

PASS_ON = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "LANG", "TZ")
PAUSE = 3600  # after a failed call (not logged in, usage limit) background work waits this long


class Budget(Exception):
    pass


def available():
    """Without Claude everything else keeps working; errors are then counted, but not judged."""
    return bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")
                or os.path.exists(os.path.join(config.CLAUDE_HOME, ".claude", ".credentials.json")))


def check_budget(kind):
    if not available():
        raise Budget("Claude is not set up")
    since = time.time() - 86400
    used = dict(db.rows("SELECT kind, count(*) FROM calls WHERE time > ? GROUP BY kind", (since,)))
    if sum(used.values()) >= config.MAX_CALLS_PER_DAY:
        raise Budget("daily limit for Claude reached")
    if kind == "review":
        if used.get("review", 0) >= config.MAX_REVIEWS_PER_DAY:
            raise Budget("daily limit for reviews reached")
        if time.time() < db.get("claude_pause", 0):
            raise Budget("paused after a failed call")


def ask(kind, prompt, system, timeout=300):
    check_budget(kind)
    model = config.REVIEW_MODEL if kind == "review" else config.CLAUDE_MODEL
    env = {k: os.environ[k] for k in PASS_ON if os.environ.get(k)}
    env |= {"HOME": config.CLAUDE_HOME, "PATH": os.path.dirname(config.CLAUDE_BIN) + ":/usr/local/bin:/usr/bin:/bin"}
    d, error = {}, None
    try:
        with tempfile.TemporaryDirectory() as empty:
            r = subprocess.run([config.CLAUDE_BIN, "-p", "--model", model, "--tools", "", "--strict-mcp-config",
                                "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
                                "--output-format", "json", "--system-prompt", system],
                               input=prompt, capture_output=True, text=True, timeout=timeout, cwd=empty, env=env)
        try:
            d = json.loads(r.stdout)
        except ValueError:
            error = (r.stderr or r.stdout).strip()[:200] or "no answer"
        if d.get("is_error") or not d.get("result"):
            error = error or str(d.get("result"))[:200]
    except (OSError, subprocess.TimeoutExpired) as e:
        error = type(e).__name__
    u = d.get("usage") or {}
    tokens_in = sum(u.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    with db.connect() as c:
        c.execute("INSERT INTO calls(time,kind,model,input,output,usd,ok) VALUES(?,?,?,?,?,?,?)",
                  (int(time.time()), kind, model, tokens_in, u.get("output_tokens") or 0, d.get("total_cost_usd") or 0, int(not error)))
    if error:
        db.put("claude_pause", time.time() + PAUSE)
        raise RuntimeError("Claude: " + error)
    return d["result"].strip()


def ask_json(*a, **kw):
    m = re.search(r"\{.*\}", ask(*a, **kw), re.S)
    if not m:
        raise RuntimeError("Claude gave no readable answer")
    return json.loads(m.group(0))
